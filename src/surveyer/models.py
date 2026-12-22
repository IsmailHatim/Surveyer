"""Canonical data models shared across the pipeline."""

from __future__ import annotations

import msgspec


class Record(msgspec.Struct, kw_only=True):
    """One paper in the canonical schema all sources map into."""

    title: str
    doi: str | None = None
    authors: list[str] = []
    year: int | None = None
    venue: str | None = None
    abstract: str | None = None
    keywords: list[str] = []
    url: str | None = None
    n_citations: int | None = None
    sources: list[str] = []
    query_labels: list[str] = []
    llm_score: float | None = None
    llm_reason: str | None = None
    exclusion_reason: str | None = None
    keyword_note: str | None = None  # advisory lexical match note (soft gate)
    screening_status: str | None = (
        None  # "include" | "borderline" | "exclude" | "unscreened"
    )
    concept_verdicts: dict[str, str] = {}
    dblp_key: str | None = None
    openalex_id: str | None = None  # bare OpenAlex work id, e.g. "W123"
    seed_links: int | None = None  # snowball: how many seeds cite / are cited by it
    bibtex: str | None = None
    bibtex_source: str | None = None


class SearchResult(msgspec.Struct, kw_only=True):
    """Records returned by one source query, plus the API's reported match total."""

    records: list[Record]
    api_total: int | None = None
    error: str | None = None  # set when a later page failed and records are partial


class QueryRetrieval(msgspec.Struct, kw_only=True):
    """Retrieval accounting for one (source, query): requested/retrieved/API-total."""

    source: str
    query_label: str
    requested: int
    retrieved: int
    api_total: int | None = None
    outside_years: int = 0  # retrieved, then dropped by year_min/year_max
    error: str | None = None  # set when the query stopped early on an error


class SourceCount(msgspec.Struct, kw_only=True):
    """How many records a single source contributed."""

    source: str
    count: int


class SnowballLedger(msgspec.Struct, kw_only=True):
    """Per-stage counts for the citation-searching (snowball) arm."""

    seeds: int = 0  # included papers we tried to chase
    seeds_resolved: int = 0  # seeds found in OpenAlex (had a usable DOI)
    identified: int = 0  # raw candidates fetched (backward + forward)
    backward: int = 0  # references found
    forward: int = 0  # citing works found
    duplicates_removed: int = 0  # internal dupes + dupes vs the main arm
    excluded_keyword: int = 0
    excluded_keyword_reasons: dict[str, int] = {}
    excluded_llm: int = 0
    not_screened: int = 0  # left unscored by the stopping rule
    included: int = 0
    retrieval: list[QueryRetrieval] = []


class SeedLedger(msgspec.Struct, kw_only=True):
    """Per-stage counts for the must-cite seed (hand-search) injection."""

    imported: int = 0  # ids listed in [seed]
    resolved: int = 0  # ids resolved to a record (S2 or OpenAlex)
    unresolved: int = 0  # ids that resolved nowhere
    pinned: int = 0  # seed records force-included after self/baseline dedup
    collapsed_fetched: int = 0  # fetched records dropped as duplicates of a seed


class Ledger(msgspec.Struct, kw_only=True):
    """Provenance counts at each pipeline stage."""

    identified: list[SourceCount] = []
    duplicates_removed: int = 0
    excluded_keyword: int = 0
    excluded_keyword_reasons: dict[str, int] = {}
    excluded_llm: int = 0
    not_screened: int = 0  # left unscored by the stopping rule
    borderline: int = 0
    included: int = 0
    failed_sources: list[str] = []
    previously_included: int = 0
    already_screened: int = 0
    retrieval: list[QueryRetrieval] = []
    snowball: SnowballLedger | None = None
    seed: SeedLedger | None = None

    def total_identified(self) -> int:
        """Records identified across all sources before deduplication."""
        return sum(sc.count for sc in self.identified)

    def after_dedup(self) -> int:
        """Records remaining after duplicates removed."""
        return self.total_identified() - self.duplicates_removed

    def total_included(self) -> int:
        """Studies in the final review: carried over + main arm + snowball + seeds."""
        snow = self.snowball.included if self.snowball is not None else 0
        seeds = self.seed.pinned if self.seed is not None else 0
        return self.previously_included + self.included + snow + seeds

    def truncated_sources(self) -> list[str]:
        """Sources with any query capped below the API's reported total."""
        out: list[str] = []
        for qr in self.retrieval:
            if (
                qr.api_total is not None
                and qr.retrieved < qr.api_total
                and qr.source not in out
            ):
                out.append(qr.source)
        return out
