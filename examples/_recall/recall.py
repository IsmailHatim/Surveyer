"""Measure search recall of a Surveyer run against a gold reference list."""

from __future__ import annotations

import argparse
import csv
import re
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz, process

_DOI_PREFIX = re.compile(r"^https?://(dx\.)?doi\.org/", re.IGNORECASE)


def normalize_doi(value: str | None) -> str | None:
    """Strip a DOI URL prefix and lowercase; return None when empty."""
    if not value:
        return None
    s = _DOI_PREFIX.sub("", value.strip()).strip().lower()
    return s or None


@dataclass
class GoldRef:
    """A reference the target survey cites (the gold set)."""

    doi: str | None
    title: str


@dataclass
class Found:
    """A paper Surveyer's run retrieved."""

    doi: str | None
    title: str


@dataclass
class RecallResult:
    """Outcome of a recall computation."""

    gold_total: int
    matched: int
    recall: float
    missed: list[str]


def load_gold(path: Path) -> list[GoldRef]:
    """Load gold references from a CSV with ``doi,title`` headers."""
    refs: list[GoldRef] = []
    with Path(path).open(newline="") as fh:
        for row in csv.DictReader(fh):
            refs.append(GoldRef(normalize_doi(row.get("doi")), (row.get("title") or "").strip()))
    return refs


def load_found(papers_csv: Path) -> list[Found]:
    """Load retrieved papers from a Surveyer ``papers.csv`` export."""
    rows: list[Found] = []
    with Path(papers_csv).open(newline="") as fh:
        for row in csv.DictReader(fh):
            rows.append(Found(normalize_doi(row.get("doi")), (row.get("title") or "").strip()))
    return rows


def compute_recall(found: list[Found], gold: list[GoldRef], threshold: int = 90) -> RecallResult:
    """Match each gold ref by DOI, then fuzzy title; report recall and misses."""
    found_dois = {f.doi for f in found if f.doi}
    found_titles = [f.title for f in found if f.title]
    matched = 0
    missed: list[str] = []
    for g in gold:
        hit = bool(g.doi and g.doi in found_dois)
        if not hit and g.title and found_titles:
            best = process.extractOne(g.title, found_titles, scorer=fuzz.token_sort_ratio)
            hit = bool(best and best[1] >= threshold)
        if hit:
            matched += 1
        else:
            missed.append(g.doi or g.title)
    recall = matched / len(gold) if gold else 0.0
    return RecallResult(len(gold), matched, recall, missed)


def main() -> None:
    """CLI: print recall of a papers.csv against a gold.csv."""
    ap = argparse.ArgumentParser(description="Compute search recall vs a gold reference list.")
    ap.add_argument(
        "--found", required=True, type=Path, nargs="+",
        help="papers.csv, plus excluded.csv to measure the full candidate pool",
    )
    ap.add_argument("--gold", required=True, type=Path, help="gold.csv with doi,title")
    ap.add_argument("--threshold", type=int, default=90)
    args = ap.parse_args()
    found = [f for path in args.found for f in load_found(path)]
    result = compute_recall(found, load_gold(args.gold), args.threshold)
    print(f"gold={result.gold_total} matched={result.matched} recall={result.recall:.1%}")


if __name__ == "__main__":
    main()
