"""Citation chasing (snowballing) over OpenAlex: refs + citations of seed papers."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import httpx
import msgspec
import structlog

from surveyer.cancel import check_cancelled
from surveyer.config import SnowballConfig, SurveyConfig
from surveyer.dedup import deduplicate
from surveyer.export import export_extended
from surveyer.extend import Baseline, load_baseline, split_already_screened
from surveyer.filtering.keyword import apply_keyword_filter
from surveyer.filtering.llm import Scorer, apply_llm_filter, count_unscreened
from surveyer.ledger import save_ledger
from surveyer.models import Ledger, QueryRetrieval, Record, SnowballLedger
from surveyer.prioritize import rank_records
from surveyer.prisma import render_prisma
from surveyer.sources.base import HttpClient
from surveyer.sources.openalex import (
    API,
    PAGE_SIZE,
    _strip_doi,
    bare_id,
    build_openalex_client,
    parse_openalex,
)

log = structlog.get_logger()

_BATCH = 100  # OpenAlex allows up to 100 OR values per filter
_DOI_BATCH = 50  # DOIs are long: keep the request URL to a sane length


class SnowballFetch(msgspec.Struct):
    """Raw candidates fetched from the seed set, plus per-direction accounting."""

    candidates: list[Record]
    seeds_total: int
    seeds_resolved: int
    backward: int
    forward: int
    retrieval: list[QueryRetrieval]


class OpenAlexSnowball:
    """Fetch references (backward) and citations (forward) of seed papers."""

    def __init__(self, client: HttpClient) -> None:
        """Initialise with an OpenAlex HTTP client."""
        self.client = client

    def fetch(
        self,
        seeds: list[Record],
        cfg: SnowballConfig,
        *,
        cancel: threading.Event | None = None,
    ) -> SnowballFetch:
        """Resolve the seeds in OpenAlex and collect their refs/citations.

        References are pooled over all seeds before any metadata is fetched, so a
        paper cited by many seeds costs one lookup and carries that count as
        ``seed_links``. If OpenAlex fails hard (typically a spent daily budget),
        citation-chasing stops and the candidates gathered so far are returned.
        """
        want_back = cfg.direction in ("backward", "both")
        want_fwd = cfg.direction in ("forward", "both")
        works: list[dict] = []
        backward: list[Record] = []
        forward: list[Record] = []
        n_references = 0  # distinct references available (pre-cap)
        n_citing = 0  # citing works available across seeds (API meta.count)
        error: str | None = None
        try:
            for batch in self._resolve_all(seeds, cancel):
                works.extend(batch)
        except (httpx.HTTPError, RuntimeError) as exc:
            error = str(exc)

        if want_back and error is None:
            all_refs = {u for w in works for u in w.get("referenced_works") or []}
            n_references = len(all_refs)
            links = _pool_references(works, cfg.max_results_per_seed)
            # Most-linked first: if the cap or the budget bites, the best are in.
            ranked = [wid for wid, _ in links.most_common(cfg.max_candidates or None)]
            log.info(
                "snowball.references",
                seeds=len(works),
                distinct=n_references,
                fetching=len(ranked),
            )
            try:
                for start in range(0, len(ranked), _BATCH):
                    check_cancelled(cancel)
                    recs = self._works_by_ids(ranked[start : start + _BATCH])
                    for r in recs:
                        r.seed_links = links.get(r.openalex_id or "")
                    backward.extend(recs)
            except (httpx.HTTPError, RuntimeError) as exc:
                error = str(exc)

        if want_fwd and error is None:
            found: dict[str, Record] = {}
            try:
                for work in works:
                    check_cancelled(cancel)
                    wid = bare_id(work.get("id"))
                    if not wid:
                        continue
                    recs, total = self._citing(wid, cfg.max_results_per_seed)
                    n_citing += total
                    for r in recs:
                        known = found.get(r.openalex_id or "")
                        if known is not None:
                            known.seed_links = (known.seed_links or 0) + 1
                            continue
                        r.seed_links = 1
                        forward.append(r)
                        if r.openalex_id:
                            found[r.openalex_id] = r
            except (httpx.HTTPError, RuntimeError) as exc:
                error = str(exc)

        _tag(backward, "snowball:backward")
        _tag(forward, "snowball:forward")
        candidates = backward + forward
        if error is not None:
            log.warning(
                "snowball.aborted",
                reason="http error during citation fetch (likely OpenAlex budget)",
                error=error,
                candidates=len(candidates),
            )
        log.info(
            "snowball.fetched",
            seeds=len(seeds),
            resolved=len(works),
            backward=len(backward),
            forward=len(forward),
        )
        retrieval = [
            QueryRetrieval(
                source="openalex",
                query_label="snowball:backward",
                requested=cfg.max_results_per_seed,
                retrieved=len(backward),
                api_total=n_references if want_back else None,
                error=error,
            ),
            QueryRetrieval(
                source="openalex",
                query_label="snowball:forward",
                requested=cfg.max_results_per_seed,
                retrieved=len(forward),
                api_total=n_citing if want_fwd else None,
                error=error,
            ),
        ]
        return SnowballFetch(
            candidates=candidates,
            seeds_total=len(seeds),
            seeds_resolved=len(works),
            backward=len(backward),
            forward=len(forward),
            retrieval=retrieval,
        )

    def _resolve_all(
        self, seeds: list[Record], cancel: threading.Event | None
    ) -> Iterator[list[dict]]:
        """Yield OpenAlex works for the seeds, by OpenAlex id if known, else DOI."""
        ids = {s.openalex_id: None for s in seeds if s.openalex_id}
        dois = {
            doi.strip().lower(): None
            for s in seeds
            if not s.openalex_id and (doi := _strip_doi(s.doi))
        }
        # `,` and `|` are filter syntax, so those rare DOIs are looked up singly.
        single = [d for d in dois if "," in d or "|" in d]
        plain = [d for d in dois if "," not in d and "|" not in d]
        seen: set[str] = set()
        for field, values, size in (
            ("openalex_id", list(ids), _BATCH),
            ("doi", plain, _DOI_BATCH),
        ):
            for start in range(0, len(values), size):
                check_cancelled(cancel)
                yield _unseen(self._lookup(field, values[start : start + size]), seen)
        for doi in single:
            check_cancelled(cancel)
            work = self._resolve_one(doi)
            if work is not None:
                yield _unseen([work], seen)

    def _lookup(self, field: str, values: list[str]) -> list[dict]:
        """Fetch id + references for one batch of ids, splitting on a rejection."""
        try:
            raw = self.client.get_json(
                API,
                params={
                    "filter": f"{field}:{'|'.join(values)}",
                    "select": "id,doi,referenced_works",
                    "per-page": _BATCH,
                },
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (400, 404, 414):
                raise
            # One malformed id rejects the whole batch: bisect to isolate it.
            if len(values) == 1:
                log.warning("snowball.resolve_failed", id=values[0], error=str(exc))
                return []
            mid = len(values) // 2
            return self._lookup(field, values[:mid]) + self._lookup(field, values[mid:])
        return raw.get("results") or []

    def _resolve_one(self, doi: str) -> dict | None:
        """Look one DOI up directly; None when OpenAlex doesn't have it."""
        try:
            return self.client.get_json(
                f"{API}/doi:{quote(doi, safe='/')}",
                params={"select": "id,referenced_works"},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                raise
            log.warning("snowball.resolve_failed", id=doi, error=str(exc))
            return None

    def _works_by_ids(self, ids: list[str]) -> list[Record]:
        """Fetch full metadata for one batch of OpenAlex work ids."""
        raw = self.client.get_json(
            API,
            params={"filter": f"openalex_id:{'|'.join(ids)}", "per-page": _BATCH},
        )
        return parse_openalex(raw)

    def _citing(self, work_id: str, cap: int) -> tuple[list[Record], int]:
        """Fetch works citing work_id (forward), paginated up to cap."""
        per_page = min(cap, PAGE_SIZE)
        out: list[Record] = []
        page = 1
        api_total = 0
        while len(out) < cap:
            raw = self.client.get_json(
                API,
                params={
                    "filter": f"cites:{work_id}",
                    "per-page": per_page,
                    "page": page,
                },
            )
            if page == 1:
                api_total = int(raw.get("meta", {}).get("count", 0) or 0)
            batch = parse_openalex(raw)
            out.extend(batch)
            if len(batch) < per_page:
                break
            page += 1
        return out[:cap], api_total


def _unseen(works: list[dict], seen: set[str]) -> list[dict]:
    """Drop works already resolved through another seed."""
    fresh = []
    for w in works:
        wid = w.get("id") or ""
        if wid not in seen:
            seen.add(wid)
            fresh.append(w)
    return fresh


def _pool_references(works: list[dict], cap: int) -> Counter[str]:
    """Count how many seeds cite each work, over the first cap refs of each seed."""
    return Counter(
        wid
        for w in works
        for u in (w.get("referenced_works") or [])[:cap]
        if (wid := bare_id(u))
    )


def _tag(records: list[Record], label: str) -> None:
    """Stamp snowball provenance onto fetched candidates."""
    for r in records:
        r.sources = ["openalex"]
        r.query_labels = [label]


def snowball_stage(
    seeds: list[Record],
    already_seen: list[Record],
    cfg: SurveyConfig,
    scorer: Scorer | None,
    fetcher: OpenAlexSnowball,
    *,
    cancel: threading.Event | None = None,
) -> tuple[list[Record], list[Record], SnowballLedger]:
    """Fetch, dedup and screen citation-search candidates from the seed set."""
    assert cfg.snowball is not None  # caller guards on cfg.snowball.enabled
    fetch = fetcher.fetch(seeds, cfg.snowball, cancel=cancel)

    # Dedup candidates among themselves, then against everything already screened.
    deduped, internal_dupes = deduplicate(
        fetch.candidates, title_threshold=cfg.dedup.title_threshold
    )
    baseline = Baseline(included=already_seen, excluded=[])
    fresh, seen_dupes = split_already_screened(
        deduped, baseline, title_threshold=cfg.dedup.title_threshold
    )

    # Keyword filter, then LLM filter, mirroring the main pipeline.
    gate = cfg.filter.keyword_gate
    if gate == "soft" and not cfg.filter.llm.enabled:
        gate = "hard"
        log.warning(
            "filter.soft_gate_downgraded",
            reason="keyword_gate=soft has no LLM judge; using hard gate",
        )
    after_kw, excluded_kw, kw_reasons = apply_keyword_filter(
        fresh,
        cfg.filter.keyword,
        concepts=cfg.filter.concepts,
        concept_mode=cfg.filter.concept_mode,
        gate=gate,
    )
    kept_kw_ids = {id(r) for r in after_kw}
    excluded: list[Record] = [r for r in fresh if id(r) not in kept_kw_ids]

    if cfg.filter.llm.enabled and scorer is not None:
        after_llm, _, _ = apply_llm_filter(
            after_kw,
            cfg.filter.llm,
            scorer,
            concepts=cfg.filter.concepts,
            cancel=cancel,
        )
    else:
        after_llm = after_kw
    kept_llm_ids = {id(r) for r in after_llm}
    excluded.extend(r for r in after_kw if id(r) not in kept_llm_ids)

    not_screened = count_unscreened(after_kw)
    ledger = SnowballLedger(
        seeds=fetch.seeds_total,
        seeds_resolved=fetch.seeds_resolved,
        identified=len(fetch.candidates),
        backward=fetch.backward,
        forward=fetch.forward,
        duplicates_removed=internal_dupes + seen_dupes,
        excluded_keyword=excluded_kw,
        excluded_keyword_reasons=kw_reasons,
        excluded_llm=len(after_kw) - len(after_llm) - not_screened,
        not_screened=not_screened,
        included=len(after_llm),
        retrieval=fetch.retrieval,
    )
    log.info(
        "snowball.screened",
        identified=ledger.identified,
        duplicates_removed=ledger.duplicates_removed,
        included=ledger.included,
    )
    return after_llm, excluded, ledger


def run_snowball(
    cfg: SurveyConfig,
    papers_xlsx: str | Path,
    *,
    scorer: Scorer | None = None,
    fetcher: OpenAlexSnowball | None = None,
    resolve_bibtex: bool = True,
    refresh: bool = False,
):
    """Snowball from a screened workbook: chase its included papers citations."""
    from surveyer.pipeline import PipelineResult  # local import avoids a cycle

    assert cfg.snowball is not None
    out_dir = Path(cfg.project.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_root = out_dir / "cache"

    baseline = load_baseline(papers_xlsx)
    log.info("snowball.baseline_loaded", included=len(baseline.included))

    if cfg.filter.llm.enabled and scorer is None:
        from surveyer.filtering.llm import CachingScorer, build_scorer

        scorer = CachingScorer(
            build_scorer(cfg.filter.llm),
            cache_root / "llm",
            namespace=f"{cfg.filter.llm.provider}:{cfg.filter.llm.model}",
        )
    if fetcher is None:
        fetcher = OpenAlexSnowball(build_openalex_client(cache_root, refresh=refresh))

    seeds = baseline.included
    already_seen = baseline.included + baseline.excluded
    kept_b, excluded_b, snow_ledger = snowball_stage(
        seeds, already_seen, cfg, scorer, fetcher
    )

    kept_b = rank_records(kept_b, cfg.filter.llm.survey_abstract, cfg.filter.concepts)
    if resolve_bibtex:
        from surveyer.bibtex import build_resolver, extract_bibtex_keys

        # Reserve the baseline's existing keys so newly synthesized local keys for
        # snowball candidates don't collide with entries already in the workbook.
        seed_keys = extract_bibtex_keys(baseline.included + baseline.excluded)
        build_resolver(cache_root, refresh=refresh).resolve_all(
            kept_b, seed_keys=seed_keys
        )

    ledger = Ledger(
        included=0,
        previously_included=len(baseline.included),
        snowball=snow_ledger,
    )
    save_ledger(ledger, out_dir / "ledger.json")

    kept_all = baseline.included + kept_b
    export_extended(
        papers_xlsx,
        kept_all,
        kept_b,
        excluded_b,
        ledger,
        out_dir,
        concept_names=list(cfg.filter.concepts or {}),
    )
    render_prisma(
        ledger,
        cfg.search,
        out_dir,
        llm_model=cfg.filter.llm.model if cfg.filter.llm.enabled else None,
    )
    log.info("snowball.exported", out_dir=str(out_dir), included=snow_ledger.included)
    return PipelineResult(
        ledger=ledger, kept=kept_all, excluded=baseline.excluded + excluded_b
    )
