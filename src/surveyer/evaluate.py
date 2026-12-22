"""Measure the LLM filter against hand labels and suggest a threshold."""

from __future__ import annotations

import csv
import math
import random
from pathlib import Path

import msgspec
import xlsxwriter
from openpyxl import load_workbook

from surveyer.dedup import normalize_title

LABEL_COLUMNS = ("key", "title", "abstract", "url", "label")
MIN_POSITIVES = 20  # below this, a recall estimate is mostly noise

_YES = {"1", "1.0", "y", "yes", "true", "include", "relevant"}
_NO = {"0", "0.0", "n", "no", "false", "exclude", "irrelevant"}


class Screened(msgspec.Struct, kw_only=True):
    """One paper that reached the LLM stage of a finished run."""

    key: str
    title: str
    abstract: str
    url: str
    score: float | None  # None: scoring failed, or never scored (stopping rule)
    kept: bool
    unscreened: bool


class Metrics(msgspec.Struct, kw_only=True):
    """Confusion counts of one operating point against the labels."""

    tp: int
    fp: int
    fn: int
    tn: int

    @property
    def recall(self) -> float:
        """Share of the relevant papers that were kept."""
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0

    @property
    def precision(self) -> float:
        """Share of the kept papers that are relevant."""
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0

    @property
    def workload_saved(self) -> float:
        """Share of papers nobody has to read."""
        total = self.tp + self.fp + self.fn + self.tn
        return (self.tn + self.fn) / total if total else 0.0

    def recall_interval(self) -> tuple[float, float]:
        """95% Wilson confidence interval of the recall."""
        return wilson(self.tp, self.tp + self.fn)


class Evaluation(msgspec.Struct, kw_only=True):
    """The run's own decisions, plus the threshold that meets the target recall."""

    n_labeled: int
    n_relevant: int
    n_unmatched: int
    current: Metrics
    target_recall: float
    threshold: float | None  # None: no threshold reaches the target
    suggested: Metrics | None


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion; (0, 1) when nothing was observed."""
    if n == 0:
        return 0.0, 1.0
    p = hits / n
    denom = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, mid - half), min(1.0, mid + half)


def _read_table(path: Path, sheet: str | None = None) -> list[dict]:
    """Rows of a CSV, or of one sheet (default: the first) of a workbook."""
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as fh:
            return list(csv.DictReader(fh))
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet] if sheet else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        header = [str(h) if h is not None else "" for h in next(rows, ())]
        return [dict(zip(header, row)) for row in rows]
    finally:
        wb.close()


def _text(row: dict, column: str) -> str:
    value = row.get(column)
    return "" if value is None else str(value).strip()


def load_screened(out_dir: str | Path) -> list[Screened]:
    """Load every paper of a run that reached the LLM stage."""
    out_dir = Path(out_dir)
    if (out_dir / "survey.xlsx").is_file():
        path = out_dir / "survey.xlsx"
        rows = _read_table(path, "papers") + _read_table(path, "excluded")
    elif (out_dir / "papers.csv").is_file():
        rows = _read_table(out_dir / "papers.csv")
        rows += _read_table(out_dir / "excluded.csv")
    else:
        raise ValueError(f"No survey.xlsx or papers.csv in {out_dir}; run first.")
    out: list[Screened] = []
    for row in rows:
        status, raw_score = _text(row, "status"), _text(row, "llm_score")
        # Seeds and keyword-excluded papers never met the LLM: they have no score.
        if not raw_score and status not in ("borderline", "unscreened"):
            continue
        title = _text(row, "title")
        out.append(
            Screened(
                key=_text(row, "doi").lower() or normalize_title(title),
                title=title,
                abstract=_text(row, "abstract"),
                url=_text(row, "url"),
                score=float(raw_score) if raw_score else None,
                kept=status in ("include", "borderline"),
                unscreened=status == "unscreened",
            )
        )
    if not out:
        raise ValueError(f"No LLM-scored papers in {out_dir}; is filter.llm enabled?")
    return out


def write_sample(
    papers: list[Screened], path: str | Path, *, n: int, seed: int = 0
) -> int:
    """Write a blind random sample to label by hand; return its size.

    Scores are left out so they can't sway the labels. An existing file is never
    overwritten, since it may hold labels.
    """
    path = Path(path)
    if path.exists():
        raise ValueError(f"{path} already exists; move it or choose another --out.")
    sample = random.Random(seed).sample(papers, min(n, len(papers)))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlsxwriter.Workbook(str(path), {"strings_to_formulas": False})
    try:
        ws = wb.add_worksheet("labels")
        ws.write_row(0, 0, LABEL_COLUMNS, wb.add_format({"bold": True}))
        for i, p in enumerate(sample, start=1):
            for col, value in enumerate((p.key, p.title, p.abstract, p.url)):
                ws.write_string(i, col, value[:32767])  # Excel's cell limit
        ws.data_validation(
            1, 4, max(len(sample), 1), 4, {"validate": "list", "source": [1, 0]}
        )
        ws.set_column(0, 0, 25)
        ws.set_column(1, 1, 60)
        ws.set_column(2, 2, 90)
        ws.freeze_panes(1, 0)
    finally:
        wb.close()
    return len(sample)


def load_labels(path: str | Path) -> dict[str, bool]:
    """Read key -> relevant from a labeled sample; blank labels are skipped."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Labels file not found: {path}")
    labels: dict[str, bool] = {}
    for i, row in enumerate(_read_table(path), start=2):
        value = _text(row, "label").lower()
        if not value:
            continue
        if value not in _YES | _NO:
            raise ValueError(f"{path} row {i}: label must be 1 or 0, got {value!r}")
        labels[_text(row, "key")] = value in _YES
    if not labels:
        raise ValueError(f"{path} has no filled-in labels.")
    return labels


def _measure(pairs: list[tuple[bool, bool]]) -> Metrics:
    """Confusion counts from (relevant, kept) pairs."""
    return Metrics(
        tp=sum(rel and kept for rel, kept in pairs),
        fp=sum(not rel and kept for rel, kept in pairs),
        fn=sum(rel and not kept for rel, kept in pairs),
        tn=sum(not rel and not kept for rel, kept in pairs),
    )


def evaluate(
    papers: list[Screened], labels: dict[str, bool], *, target_recall: float = 0.95
) -> Evaluation:
    """Score the run's decisions and find the highest threshold meeting the target."""
    by_key = {p.key: p for p in papers}
    judged = [(by_key[k], rel) for k, rel in labels.items() if k in by_key]
    if not judged:
        raise ValueError("None of the labels match a paper of this run.")

    def at(threshold: float) -> Metrics:
        # Failed scores are always kept for review; unscreened papers never are.
        return _measure(
            [
                (rel, not p.unscreened and (p.score is None or p.score >= threshold))
                for p, rel in judged
            ]
        )

    n_relevant = sum(rel for _, rel in judged)
    threshold: float | None = None
    suggested: Metrics | None = None
    if n_relevant:
        for t in sorted({p.score for p, _ in judged if p.score is not None})[::-1]:
            metrics = at(t)
            if metrics.recall >= target_recall:
                threshold, suggested = t, metrics
                break
    return Evaluation(
        n_labeled=len(judged),
        n_relevant=n_relevant,
        n_unmatched=len(labels) - len(judged),
        current=_measure([(rel, p.kept) for p, rel in judged]),
        target_recall=target_recall,
        threshold=threshold,
        suggested=suggested,
    )
