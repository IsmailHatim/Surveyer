"""Orchestrate fetch -> dedup -> filter -> export -> prisma."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec
import structlog

from surveyer.bibio import load_import
from surveyer.cancel import check_cancelled
from surveyer.config import SurveyConfig
from surveyer.dedup import deduplicate
from surveyer.export import export_extended, export_results
from surveyer.extend import Baseline, load_baseline, split_already_screened
from surveyer.filtering.keyword import apply_keyword_filter
from surveyer.filtering.llm import (
    Scorer,
    apply_llm_filter,
    build_scorer,
    count_unscreened,
)
from surveyer.ledger import save_ledger
from surveyer.models import Ledger, Record, SourceCount
from surveyer.prioritize import rank_records
from surveyer.prisma import render_prisma
from surveyer.seeds import SeedResolver, build_seed_resolver
from surveyer.snowball import OpenAlexSnowball, build_openalex_client, snowball_stage
from surveyer.sources import build_registry, fetch_all

if TYPE_CHECKING:
    from surveyer.bibtex import BibtexResolver

log = structlog.get_logger()


class PipelineResult(msgspec.Struct):
    """Result returned by run_pipeline containing ledger and record lists."""

    ledger: Ledger
    kept: list[Record]
    excluded: list[Record]


def run_pipeline(
    cfg: SurveyConfig,
    *,
    registry: dict | None = None,
    scorer: Scorer | None = None,
    resolver: BibtexResolver | None = None,
    resolve_bibtex: bool = True,
    refresh: bool = False,
    cancel: threading.Event | None = None,
    snowball: OpenAlexSnowball | None = None,
    seed_resolver: SeedResolver | None = None,
) -> PipelineResult:
    """Run the full pipeline: fetch -> dedup -> filter -> bibtex -> export -> prisma."""
    out_dir = Path(cfg.project.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_root = out_dir / "cache"

    baseline: Baseline | None = None
    if cfg.extend is not None:
        baseline = load_baseline(cfg.extend.xlsx)
        log.info(
            "extend.baseline_loaded",
            xlsx=cfg.extend.xlsx,
            included=len(baseline.included),
            excluded=len(baseline.excluded),
        )

    if cfg.filter.llm.enabled and scorer is None:
        from surveyer.filtering.llm import CachingScorer

        scorer = CachingScorer(
            build_scorer(cfg.filter.llm),
            cache_root / "llm",
            namespace=f"{cfg.filter.llm.provider}:{cfg.filter.llm.model}",
        )

    if registry is None:
        registry = build_registry(cfg.search, cache_root, refresh=refresh)

    # 1. Fetch
    fetch = fetch_all(cfg.search, registry, cancel=cancel)
    ledger = Ledger(
        identified=[SourceCount(source=s, count=n) for s, n in fetch.counts.items()],
        retrieval=fetch.retrieval,
    )
    ledger.failed_sources = fetch.failed
    records = fetch.records

    # 1bis. Merge database exports ([import]), under the same year limits.
    for name in cfg.imports.files if cfg.imports is not None else []:
        label = Path(name).name
        loaded = load_import(name)
        imported = [r for r in loaded if cfg.search.in_year_range(r.year)]
        for r in imported:
            r.sources = [label]
            r.query_labels = ["import"]
        records.extend(imported)
        ledger.identified.append(SourceCount(source=label, count=len(imported)))
        log.info(
            "import.loaded",
            file=name,
            records=len(imported),
            outside_years=len(loaded) - len(imported),
        )

    # 2. Deduplicate
    deduped, removed = deduplicate(records, title_threshold=cfg.dedup.title_threshold)
    ledger.duplicates_removed = removed
    log.info("dedup.done", removed=removed, remaining=len(deduped))
    check_cancelled(cancel)

    # 2bis. Drop records already screened in the baseline workbook.
    if baseline is not None:
        deduped, n_screened = split_already_screened(
            deduped, baseline, title_threshold=cfg.dedup.title_threshold
        )
        ledger.already_screened = n_screened
        ledger.previously_included = len(baseline.included)

    # 2ter. Resolve must-cite seeds and pin them (force-included, never filtered).
    seed_records: list[Record] = []
    if cfg.seed is not None and cfg.seed.ids:
        if seed_resolver is None:
            seed_resolver = build_seed_resolver(cache_root, refresh=refresh)
        seed_records, seed_ledger = seed_resolver.resolve(cfg.seed.ids, cancel=cancel)
        seed_records, _ = deduplicate(
            seed_records, title_threshold=cfg.dedup.title_threshold
        )
        if baseline is not None:
            seed_records, _ = split_already_screened(
                seed_records, baseline, title_threshold=cfg.dedup.title_threshold
            )
        if seed_records:
            deduped, collapsed = split_already_screened(
                deduped,
                Baseline(included=seed_records, excluded=[]),
                title_threshold=cfg.dedup.title_threshold,
            )
            seed_ledger.collapsed_fetched = collapsed
        seed_ledger.pinned = len(seed_records)
        ledger.seed = seed_ledger
        log.info("seed.pinned", pinned=len(seed_records))
        check_cancelled(cancel)

    # 3. Keyword filter
    gate = cfg.filter.keyword_gate
    if gate == "soft" and not cfg.filter.llm.enabled:
        gate = "hard"
        log.warning(
            "filter.soft_gate_downgraded",
            reason="keyword_gate=soft has no LLM judge; using hard gate",
        )
    after_kw, excluded_kw, kw_reasons = apply_keyword_filter(
        deduped,
        cfg.filter.keyword,
        concepts=cfg.filter.concepts,
        concept_mode=cfg.filter.concept_mode,
        gate=gate,
    )
    ledger.excluded_keyword = excluded_kw
    ledger.excluded_keyword_reasons = kw_reasons
    log.info("filter.keyword_done", excluded=excluded_kw, remaining=len(after_kw))
    kept_kw_ids = {id(r) for r in after_kw}
    dropped: list[Record] = [r for r in deduped if id(r) not in kept_kw_ids]

    # 4. LLM filter (scorer was built up front, before fetching)
    if cfg.filter.llm.enabled and scorer is not None:
        after_llm, excluded_llm, borderline = apply_llm_filter(
            after_kw,
            cfg.filter.llm,
            scorer,
            concepts=cfg.filter.concepts,
            cancel=cancel,
        )
    else:
        after_llm, excluded_llm, borderline = after_kw, 0, 0
    ledger.not_screened = count_unscreened(after_kw)
    ledger.excluded_llm = excluded_llm - ledger.not_screened
    ledger.borderline = borderline
    kept_llm_ids = {id(r) for r in after_llm}
    dropped.extend(r for r in after_kw if id(r) not in kept_llm_ids)

    ledger.included = len(
        after_llm
    )  # main arm A only (seeds: ledger.seed.pinned; snowball separate)

    check_cancelled(cancel)

    # 4ter. Snowball: chase refs/citations of the included set, screen the hits.
    new_includes = after_llm + seed_records
    if cfg.snowball is not None and cfg.snowball.enabled:
        seeds = (
            (baseline.included if baseline is not None else [])
            + after_llm
            + seed_records
        )
        already_seen = list(deduped) + seed_records
        if baseline is not None:
            already_seen += baseline.included + baseline.excluded
        if snowball is None:
            snowball = OpenAlexSnowball(
                build_openalex_client(cache_root, refresh=refresh)
            )
        snow_kept, snow_excluded, snow_ledger = snowball_stage(
            seeds, already_seen, cfg, scorer, snowball, cancel=cancel
        )
        ledger.snowball = snow_ledger
        dropped.extend(snow_excluded)
        new_includes = after_llm + seed_records + snow_kept
        log.info("snowball.done", included=snow_ledger.included)

    # Most promising first, so manual screening starts with the likely papers.
    abstract, concepts = cfg.filter.llm.survey_abstract, cfg.filter.concepts
    new_includes = rank_records(new_includes, abstract, concepts)
    dropped = rank_records(dropped, abstract, concepts)

    # 4bis Resolve BibTeX for kept records (DBLP key -> DOI -> local fallback).
    if resolve_bibtex:
        if resolver is None:
            from surveyer.bibtex import build_resolver

            resolver = build_resolver(cache_root, refresh=refresh)
        if baseline is None:
            resolver.resolve_all(new_includes)
        else:
            # Baseline rows keep their bibtex, and with it their citation keys.
            from surveyer.bibtex import extract_bibtex_keys

            resolver.resolve_all(
                new_includes + [r for r in baseline.included if not r.bibtex],
                seed_keys=extract_bibtex_keys(baseline.included),
            )

    if baseline is not None:
        kept_all = baseline.included + new_includes
        excluded_all = baseline.excluded + dropped
    else:
        kept_all, excluded_all = new_includes, dropped

    # 5. Persist outputs
    concept_names = list(cfg.filter.concepts or {})
    save_ledger(ledger, out_dir / "ledger.json")
    if baseline is not None and cfg.extend is not None:
        export_extended(
            cfg.extend.xlsx,
            kept_all,
            new_includes,
            dropped,
            ledger,
            out_dir,
            concept_names=concept_names,
        )
    else:
        export_results(
            new_includes,
            dropped,
            ledger,
            out_dir,
            fmt=cfg.project.export_format,
            concept_names=concept_names,
        )
    log.info("export.done", out_dir=str(out_dir), fmt=cfg.project.export_format)
    render_prisma(
        ledger,
        cfg.search,
        out_dir,
        llm_model=cfg.filter.llm.model if cfg.filter.llm.enabled else None,
    )
    log.info("prisma.done", out=str(out_dir / "prisma"))

    return PipelineResult(ledger=ledger, kept=kept_all, excluded=excluded_all)
