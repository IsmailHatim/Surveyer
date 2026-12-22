"""LLM relevance scoring against the survey's abstract."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Protocol

import structlog

from surveyer.cancel import check_cancelled
from surveyer.config import LLMConfig
from surveyer.models import Record
from surveyer.prioritize import rank_records
from surveyer.sources.base import write_atomic

log = structlog.get_logger()

_SYSTEM = (
    "You score how relevant a candidate paper is to an academic survey, "
    "on a 0..1 scale.\n"
    "Use this anchored scale (judge the concept criteria first, "
    "then map to the closest anchor):\n"
    "  1.0  - every concept strongly addressed (the survey's core question)\n"
    "  0.85 - every concept addressed, one only partially\n"
    "  0.7  - most concepts solid, the rest weak or partial\n"
    "  0.5  - about half of the concepts addressed; partially relevant overall\n"
    "  0.25 - tangential; mentions the area only in passing\n"
    "  0.0  - unrelated\n"
    "When concept criteria are given, first judge each concept as "
    '"yes", "partial", or "no", then derive the overall score from that '
    "assessment. Without criteria, apply the scale to the survey abstract as a "
    "whole.\n"
    "If the paper has no abstract, judge from the title and do not treat the "
    "missing abstract as evidence of irrelevance.\n"
    'Return ONLY JSON: {"concepts": {<name>: "yes|partial|no"}, '
    '"score": <float 0..1>, "reason": <short string>}. '
    'If no concept criteria are given, return an empty object for "concepts".'
)

_PROMPT_VERSION = "2"  # bump when _SYSTEM or the prompt shape changes

# The stopping rule is checked every N papers, whatever `workers` is, so that the
# set of scored papers never depends on concurrency.
_STOP_CHUNK = 32


def _render_user_prompt(
    survey_abstract: str,
    record: Record,
    concepts: dict[str, list[str]] | None,
) -> str:
    """Build the per-paper user message for the scorer."""
    parts = ["Survey abstract:", survey_abstract, ""]
    if concepts:
        parts.append("Concept criteria (the survey must address each concept):")
        parts.extend(f"- {name}: {', '.join(syns)}" for name, syns in concepts.items())
        parts.append("")
    parts += [
        "Candidate paper:",
        f"Title: {record.title}",
        f"Abstract: {record.abstract or '(no abstract)'}",
    ]
    return "\n".join(parts)


def _parse_response(data: dict) -> tuple[float, str, dict[str, str]]:
    """Extract (score, reason, verdicts) from a scorer JSON payload."""
    score = data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ValueError(f"LLM response missing numeric score: {data!r}")
    score = max(0.0, min(1.0, float(score)))
    reason = str(data.get("reason", ""))
    raw = data.get("concepts")
    verdicts: dict[str, str] = (
        {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    )
    if verdicts:
        rendered = ", ".join(f"{name}:{verdict}" for name, verdict in verdicts.items())
        reason = f"{rendered} — {reason}" if reason else rendered
    return score, reason, verdicts


class Scorer(Protocol):
    """Protocol for LLM relevance scorers."""

    def score(
        self,
        survey_abstract: str,
        record: Record,
        *,
        concepts: dict[str, list[str]] | None = None,
    ) -> tuple[float, str, dict[str, str]]:
        """Return (score, reason, verdicts) for a record against the survey."""
        ...


class OpenAIScorer:
    """OpenAI-backed scorer. Reads OPENAI_API_KEY from env."""

    def __init__(self, model: str = "gpt-4o-mini") -> None:
        """Initialise the scorer with the given OpenAI model name."""
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not set; the OpenAI scorer cannot run. "
                "Set it in the environment (or via `uv run --env-file .env ...`)."
            )

        from openai import OpenAI

        self.model = model
        self.client = OpenAI(api_key=api_key)
        self._temperature: dict = {"temperature": 0}

    def score(
        self,
        survey_abstract: str,
        record: Record,
        *,
        concepts: dict[str, list[str]] | None = None,
    ) -> tuple[float, str, dict[str, str]]:
        """Score a record against the survey abstract via the OpenAI chat API."""
        from openai import BadRequestError

        messages = [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": _render_user_prompt(survey_abstract, record, concepts),
            },
        ]
        create: Any = self.client.chat.completions.create
        request: dict = {
            "model": self.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
        try:
            resp = create(**request, **self._temperature)
        except BadRequestError as exc:
            # Reasoning models only accept their default temperature.
            if not self._temperature or "temperature" not in str(exc):
                raise
            log.warning("llm.temperature_unsupported", model=self.model)
            self._temperature = {}
            resp = create(**request)
        content = resp.choices[0].message.content
        if content is None:
            raise ValueError("LLM response had no content")
        return _parse_response(json.loads(content))


class OllamaScorer:
    """Ollama scorer talking to a local or networked Ollama server."""

    def __init__(
        self, model: str = "llama3.1", host: str = "http://localhost:11434"
    ) -> None:
        """Initialise the scorer with an Ollama model name and server host."""
        try:
            from ollama import Client
        except ImportError as exc:
            raise RuntimeError(
                "Ollama needs the optional extra: pip install surveyer[ollama]"
            ) from exc

        self.model = model
        self.client = Client(host=host)

    def score(
        self,
        survey_abstract: str,
        record: Record,
        *,
        concepts: dict[str, list[str]] | None = None,
    ) -> tuple[float, str, dict[str, str]]:
        """Score a record against the survey abstract via the Ollama chat API."""
        resp = self.client.chat(
            model=self.model,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {
                    "role": "user",
                    "content": _render_user_prompt(survey_abstract, record, concepts),
                },
            ],
            format="json",
            options={"temperature": 0},
        )
        content = resp["message"]["content"]
        if not content:
            raise ValueError("LLM response had no content")
        return _parse_response(json.loads(content))


def build_scorer(cfg: LLMConfig) -> Scorer:
    """Build a Scorer for the configured provider."""
    if cfg.provider == "openai":
        return OpenAIScorer(model=cfg.model)
    if cfg.provider == "ollama":
        return OllamaScorer(model=cfg.model, host=cfg.host)
    raise ValueError(f"Unknown LLM provider: {cfg.provider!r}")


class CachingScorer:
    """Wrap a Scorer, caching results on disk to avoid rescoring."""

    def __init__(
        self, inner: Scorer, cache_dir: str | Path, *, namespace: str = ""
    ) -> None:
        """Initialise the caching scorer with an inner scorer and cache directory."""
        self.inner = inner
        self.namespace = namespace
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(
        self,
        survey_abstract: str,
        record: Record,
        concepts: dict[str, list[str]] | None,
    ) -> Path:
        """Return the cache file path for this (abstract, record, concepts) triple."""
        # Everything the judge sees is part of the key: a paper first scored without
        # an abstract must be rescored once a source provides one.
        ident = [record.doi or "", record.title, record.abstract or ""]
        canon_concepts = (
            sorted((k, sorted(v)) for k, v in concepts.items()) if concepts else []
        )
        key = json.dumps(
            {
                "ns": self.namespace,
                "prompt": _PROMPT_VERSION,
                "survey": survey_abstract,
                "ident": ident,
                "concepts": canon_concepts,
            },
            sort_keys=True,
        )
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return self.cache_dir / f"{digest}.json"

    def score(
        self,
        survey_abstract: str,
        record: Record,
        *,
        concepts: dict[str, list[str]] | None = None,
    ) -> tuple[float, str, dict[str, str]]:
        """Return cached (score, reason, verdicts) or delegate and cache."""
        cache = self._cache_path(survey_abstract, record, concepts)
        if cache.exists():
            data = json.loads(cache.read_text())
            return data["score"], data["reason"], data.get("verdicts", {})
        value, reason, verdicts = self.inner.score(
            survey_abstract, record, concepts=concepts
        )
        write_atomic(
            cache,
            json.dumps({"score": value, "reason": reason, "verdicts": verdicts}),
        )
        return value, reason, verdicts


_Outcome = tuple[float, str, dict[str, str]] | Exception


def _score_all(
    records: list[Record],
    cfg: LLMConfig,
    scorer: Scorer,
    concepts: dict[str, list[str]] | None,
    cancel: threading.Event | None,
    *,
    done: int,
    total: int,
) -> list[_Outcome]:
    """Score records concurrently; outcomes come back in input order."""
    lock = threading.Lock()
    progress = done

    def work(r: Record) -> _Outcome:
        nonlocal progress
        check_cancelled(cancel)
        try:
            value, reason, verdicts = scorer.score(
                cfg.survey_abstract, r, concepts=concepts
            )
            outcome: _Outcome = (value, reason, verdicts)
        except Exception as exc:  # noqa: BLE001 - routed to manual review
            log.warning("llm.score_failed", title=r.title, error=str(exc))
            outcome = exc
        with lock:
            progress += 1
            log.info("llm.scoring", done=progress, total=total, title=r.title)
        return outcome

    pool = ThreadPoolExecutor(max_workers=cfg.workers)
    try:
        return list(pool.map(work, records))
    finally:
        # On cancellation, drop the queue; requests already in flight finish.
        pool.shutdown(wait=True, cancel_futures=True)


def _route(r: Record, outcome: _Outcome, cfg: LLMConfig) -> bool:
    """Record the outcome on r; return True when it counts as irrelevant."""
    if isinstance(outcome, Exception):
        r.llm_score = None
        r.llm_reason = "scoring failed - review manually"
        r.screening_status = "borderline"  # kept for manual review
        return False
    value, reason, verdicts = outcome
    r.llm_score = value
    r.llm_reason = reason
    r.concept_verdicts = verdicts
    if value >= cfg.threshold:
        r.screening_status = "include"
        return False
    if value >= cfg.threshold - cfg.review_margin:
        r.screening_status = "borderline"
        r.llm_reason = (
            f"borderline ({value:.2f}) — {reason}"
            if reason
            else f"borderline ({value:.2f})"
        )
        return False
    r.screening_status = "exclude"
    r.exclusion_reason = f"llm score {value:.2f} < threshold {cfg.threshold}"
    return True


def apply_llm_filter(
    records: list[Record],
    cfg: LLMConfig,
    scorer: Scorer,
    *,
    concepts: dict[str, list[str]] | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[Record], int, int]:
    """Score each record; route to include/borderline/exclude.

    With ``stop_after`` set, papers are scored most-promising first and scoring
    stops once that many in a row are irrelevant (and ``stop_min_fraction`` of
    them has been scored). The rest are excluded with status "unscreened".
    """
    if not cfg.enabled:
        return records, 0, 0

    total = len(records)
    stopping = cfg.stop_after > 0
    queue = (
        rank_records(records, cfg.survey_abstract, concepts) if stopping else records
    )
    chunk = _STOP_CHUNK if stopping else max(total, 1)
    scored = 0
    failed = 0
    streak = 0  # consecutive irrelevant papers, in rank order
    while scored < total:
        batch = queue[scored : scored + chunk]
        outcomes = _score_all(
            batch, cfg, scorer, concepts, cancel, done=scored, total=total
        )
        for r, outcome in zip(batch, outcomes):
            failed += isinstance(outcome, Exception)
            streak = streak + 1 if _route(r, outcome, cfg) else 0
        scored += len(batch)
        if (
            stopping
            and streak >= cfg.stop_after
            and scored >= cfg.stop_min_fraction * total
        ):
            break
    for r in queue[scored:]:
        r.screening_status = "unscreened"
        r.exclusion_reason = (
            f"not screened (stopped after {streak} irrelevant papers in a row)"
        )
    if scored < total:
        log.info("llm.stopped_early", scored=scored, not_screened=total - scored)
    if total and failed == scored:
        log.error("llm.all_failed", total=scored, hint="check the API key and model")

    kept = [r for r in records if r.screening_status in ("include", "borderline")]
    borderline = sum(
        r.screening_status == "borderline" and r.llm_score is not None for r in kept
    )
    log.info("llm.scoring_done", total=total, kept=len(kept), borderline=borderline)
    return kept, total - len(kept), borderline


def count_unscreened(records: list[Record]) -> int:
    """How many records the stopping rule left unscored."""
    return sum(r.screening_status == "unscreened" for r in records)
