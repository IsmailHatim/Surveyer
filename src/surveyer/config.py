"""Survey configuration, loaded from a TOML file."""

from __future__ import annotations

import itertools
import tomllib
from pathlib import Path

import msgspec
import structlog

log = structlog.get_logger()

CONCEPT_QUERY_WARN_THRESHOLD = 100

VALID_SOURCES = {
    "dblp",
    "openalex",
    "semantic_scholar",
    "google_scholar",
    "pubmed",
    "arxiv",
    "agent",
}

VALID_LLM_PROVIDERS = {"openai", "ollama"}

VALID_EXPORT_FORMATS = {"xlsx", "csv"}

VALID_S2_MODES = {"auto", "relevance", "bulk"}

IMPORT_SUFFIXES = {".ris", ".bib"}

# Semantic Scholar's relevance endpoint stops here; "auto" switches to bulk beyond.
S2_RELEVANCE_CAP = 1000

VALID_SNOWBALL_DIRECTIONS = {"backward", "forward", "both"}


def resolve_required_concepts(mode: str, n_concepts: int) -> int:
    """Return the minimum number of concepts that must match for the given mode."""
    if mode == "any":
        return 1
    if mode == "all":
        return max(1, n_concepts)
    if mode.startswith("min:"):
        return int(mode.split(":", 1)[1])
    raise ValueError(f"Invalid concept_mode: {mode!r}")


class ProjectConfig(msgspec.Struct, kw_only=True):
    """Project configuration."""

    name: str
    output_dir: str = "runs/default"
    export_format: str = "xlsx"


class Query(msgspec.Struct, kw_only=True):
    """Search query."""

    label: str
    terms: str


def _quote_phrase(synonym: str) -> str:
    """Wrap a multi-word synonym in double quotes for phrase matching."""
    s = synonym.strip()
    return f'"{s}"' if (" " in s and not s.startswith('"')) else s


def expand_concepts(concepts: dict[str, list[str]] | None) -> list[Query]:
    """Expand concept OR into the AND cross-product of queries."""
    if not concepts:
        return []
    keys = list(concepts.keys())
    value_lists = [concepts[k] for k in keys]
    queries: list[Query] = []
    for combo in itertools.product(*(enumerate(v) for v in value_lists)):
        terms = " ".join(_quote_phrase(syn) for _, syn in combo)
        label = "concept_" + "__".join(
            f"{key}{idx}" for key, (idx, _) in zip(keys, combo)
        )
        queries.append(Query(label=label, terms=terms))
    return queries


def boolean_query(concepts: dict[str, list[str]]) -> str:
    """One `(a | "b c") + (d | e)` query equivalent to the concept cross-product."""
    blocks = []
    for synonyms in concepts.values():
        # Quote anything but a bare word, so `-` can't be read as NOT.
        terms = [
            s if s.isalnum() or s.startswith('"') else f'"{s}"'
            for s in (syn.strip() for syn in synonyms)
        ]
        blocks.append(f"({' | '.join(terms)})")
    return " + ".join(blocks)


class SearchConfig(msgspec.Struct, kw_only=True):
    """Search configuration."""

    sources: list[str]
    queries: list[Query]
    concepts: dict[str, list[str]] | None = None
    year_min: int | None = None
    year_max: int | None = None
    max_results_per_query: int = 200
    semantic_scholar_mode: str = "auto"  # "auto" | "relevance" | "bulk"

    def resolved_queries(self) -> list[Query]:
        """Explicit queries plus the concept cross-product."""
        generated = expand_concepts(self.concepts)
        if len(generated) > CONCEPT_QUERY_WARN_THRESHOLD:
            log.warning(
                "concepts.explosion",
                generated=len(generated),
                threshold=CONCEPT_QUERY_WARN_THRESHOLD,
            )
        explicit_terms = {q.terms for q in self.queries}
        deduped = [q for q in generated if q.terms not in explicit_terms]
        return list(self.queries) + deduped

    def boolean_queries(self) -> list[Query]:
        """Explicit queries plus one boolean query covering every concept."""
        if not self.concepts:
            return list(self.queries)
        combined = Query(label="concepts_boolean", terms=boolean_query(self.concepts))
        return [*self.queries, combined]

    def use_s2_bulk(self) -> bool:
        """Whether Semantic Scholar should use its boolean bulk endpoint."""
        if self.semantic_scholar_mode == "auto":
            return self.max_results_per_query > S2_RELEVANCE_CAP
        return self.semantic_scholar_mode == "bulk"

    def in_year_range(self, year: int | None) -> bool:
        """True when year satisfies the configured bounds; unknown years pass."""
        if year is None:
            return True
        if self.year_min is not None and year < self.year_min:
            return False
        return self.year_max is None or year <= self.year_max


class KeywordConfig(msgspec.Struct, kw_only=True):
    """Keyword configuration."""

    include: list[str] = []
    exclude: list[str] = []
    exclude_papers: list[str] = []  # DOIs or exact titles that must never be kept


class LLMConfig(msgspec.Struct, kw_only=True):
    """LLM configuration."""

    enabled: bool = False
    provider: str = "openai"
    model: str = "gpt-4o-mini"
    host: str = "http://localhost:11434"
    threshold: float = 0.5
    review_margin: float = 0.0
    survey_abstract: str = ""
    workers: int = 4  # concurrent scoring requests
    stop_after: int = 0  # stop after N irrelevant papers in a row; 0 = score all
    stop_min_fraction: float = 0.25  # always score at least this share first


class FilterConfig(msgspec.Struct, kw_only=True):
    """Filtering configuration."""

    concepts: dict[str, list[str]] | None = None
    concept_mode: str = "any"  # "any" | "all" | "min:N"
    keyword_gate: str = "soft"  # "soft" | "hard"
    keyword: KeywordConfig = msgspec.field(default_factory=KeywordConfig)
    llm: LLMConfig = msgspec.field(default_factory=LLMConfig)


class DedupConfig(msgspec.Struct, kw_only=True):
    """Deduplication configuration."""

    title_threshold: int = 90


class SnowballConfig(msgspec.Struct, kw_only=True):
    """Citation-chasing configuration: fetch refs/citations of included papers."""

    enabled: bool = False
    direction: str = "both"  # "backward" | "forward" | "both"
    max_results_per_seed: int = 200  # cap per seed per direction
    max_candidates: int = 0  # cap on pooled references, most-linked first; 0 = none


class SeedConfig(msgspec.Struct, kw_only=True):
    """Must-cite injection: ids pinned into the corpus and used as snowball seeds."""

    ids: list[str] = []


class ImportConfig(msgspec.Struct, kw_only=True):
    """Database exports (.ris/.bib) merged into the fetched records."""

    files: list[str] = []


class ExtendConfig(msgspec.Struct, kw_only=True):
    """Extend-mode configuration: build on a manually screened workbook."""

    xlsx: str


class SurveyConfig(msgspec.Struct, kw_only=True):
    """Top level Survey configuration."""

    project: ProjectConfig
    search: SearchConfig
    dedup: DedupConfig = msgspec.field(default_factory=DedupConfig)
    filter: FilterConfig = msgspec.field(default_factory=FilterConfig)
    extend: ExtendConfig | None = None
    snowball: SnowballConfig | None = None
    seed: SeedConfig | None = None
    imports: ImportConfig | None = msgspec.field(default=None, name="import")


def disable_filters(cfg: SurveyConfig) -> None:
    """Strip every screening filter for fetch-only mode."""
    cfg.filter.concepts = None
    cfg.filter.keyword.include = []
    cfg.filter.keyword.exclude = []
    cfg.filter.llm.enabled = False


def _validate_concepts(concepts: dict[str, list[str]] | None, where: str) -> None:
    """Reject empty synonym lists or blank synonyms, naming the location."""
    if concepts is None:
        return
    for key, synonyms in concepts.items():
        if not synonyms:
            raise ValueError(
                f"Concept {key!r} in {where} must have at least one synonym."
            )
        for syn in synonyms:
            if not syn.strip():
                raise ValueError(f"Concept {key!r} in {where} has an empty synonym.")


def load_config(path: str | Path) -> SurveyConfig:
    """Load and validate a survey TOML config."""
    raw = tomllib.loads(Path(path).read_text())
    try:
        cfg = msgspec.convert(raw, SurveyConfig)
    except msgspec.ValidationError as exc:
        raise ValueError(f"Invalid config: {exc}") from exc

    unknown = set(cfg.search.sources) - VALID_SOURCES
    if unknown:
        raise ValueError(f"Unknown source(s): {', '.join(sorted(unknown))}")
    if not 0 <= cfg.dedup.title_threshold <= 100:
        raise ValueError(
            f"dedup.title_threshold must be between 0 and 100, "
            f"got {cfg.dedup.title_threshold}"
        )
    if cfg.search.semantic_scholar_mode not in VALID_S2_MODES:
        raise ValueError(
            f"search.semantic_scholar_mode must be one of "
            f"{', '.join(sorted(VALID_S2_MODES))}, "
            f"got {cfg.search.semantic_scholar_mode!r}"
        )
    if cfg.search.max_results_per_query <= 0:
        raise ValueError(
            "search.max_results_per_query must be a positive integer, "
            f"got {cfg.search.max_results_per_query}"
        )
    if (
        cfg.search.year_min is not None
        and cfg.search.year_max is not None
        and cfg.search.year_min > cfg.search.year_max
    ):
        raise ValueError(
            f"search.year_min ({cfg.search.year_min}) must be "
            f"<= search.year_max ({cfg.search.year_max})"
        )
    _validate_concepts(cfg.search.concepts, "search.concepts")
    _validate_concepts(cfg.filter.concepts, "filter.concepts")
    mode = cfg.filter.concept_mode
    n_concepts = len(cfg.filter.concepts or {})
    if mode not in ("any", "all"):
        if not mode.startswith("min:") or not mode[4:].isdigit():
            raise ValueError(
                f'filter.concept_mode must be "any", "all", or "min:N"; got {mode!r}'
            )
        n = int(mode[4:])
        if n < 1:
            raise ValueError(
                f"filter.concept_mode {mode!r}: N must be a positive integer"
            )
        if n_concepts and n > n_concepts:
            raise ValueError(
                f"filter.concept_mode {mode!r}: N must be between 1 and "
                f"{n_concepts} (number of filter.concepts)"
            )
    if cfg.filter.keyword_gate not in ("soft", "hard"):
        raise ValueError(
            f'filter.keyword_gate must be "soft" or "hard"; '
            f"got {cfg.filter.keyword_gate!r}"
        )
    if cfg.filter.concepts and cfg.filter.keyword.include:
        log.warning(
            "filter.include_ignored",
            reason="filter.concepts is active; filter.keyword.include is ignored",
        )
    if cfg.project.export_format not in VALID_EXPORT_FORMATS:
        raise ValueError(
            f"Unknown export format: {cfg.project.export_format!r}. "
            f"Valid formats: {', '.join(sorted(VALID_EXPORT_FORMATS))}"
        )
    if cfg.extend is not None:
        baseline = Path(cfg.extend.xlsx)
        if not baseline.is_file():
            raise ValueError(f"extend.xlsx not found: {baseline}")
        if cfg.project.export_format != "xlsx":
            raise ValueError('[extend] requires project.export_format = "xlsx"')
        out_xlsx = Path(cfg.project.output_dir) / "survey.xlsx"
        if baseline.resolve() == out_xlsx.resolve():
            raise ValueError(
                "extend.xlsx is the file this run would write; "
                "use a different project.output_dir"
            )
    if cfg.snowball is not None:
        if cfg.snowball.direction not in VALID_SNOWBALL_DIRECTIONS:
            raise ValueError(
                f"snowball.direction must be one of "
                f"{', '.join(sorted(VALID_SNOWBALL_DIRECTIONS))}, "
                f"got {cfg.snowball.direction!r}"
            )
        if cfg.snowball.max_results_per_seed <= 0:
            raise ValueError(
                "snowball.max_results_per_seed must be a positive integer, "
                f"got {cfg.snowball.max_results_per_seed}"
            )
        if cfg.snowball.max_candidates < 0:
            raise ValueError(
                "snowball.max_candidates must be 0 (no cap) or positive, "
                f"got {cfg.snowball.max_candidates}"
            )
    if cfg.imports is not None:
        for name in cfg.imports.files:
            path = Path(name)
            if path.suffix.lower() not in IMPORT_SUFFIXES:
                raise ValueError(f"import.files must be .ris or .bib files: {name}")
            if not path.is_file():
                raise ValueError(f"import file not found: {name}")
        names = [Path(n).name for n in cfg.imports.files]
        if len(set(names)) != len(names):
            raise ValueError("import.files must have distinct file names")
    if cfg.seed is not None:
        for raw_id in cfg.seed.ids:
            if not raw_id.strip():
                raise ValueError("seed.ids must not contain blank entries")
    if not 0.0 <= cfg.filter.llm.threshold <= 1.0:
        raise ValueError(
            "filter.llm.threshold must be between 0 and 1, "
            f"got {cfg.filter.llm.threshold}"
        )
    if not 0.0 <= cfg.filter.llm.review_margin <= 1.0:
        raise ValueError(
            "filter.llm.review_margin must be between 0 and 1, "
            f"got {cfg.filter.llm.review_margin}"
        )
    if not 1 <= cfg.filter.llm.workers <= 64:
        raise ValueError(
            f"filter.llm.workers must be between 1 and 64, got {cfg.filter.llm.workers}"
        )
    if cfg.filter.llm.stop_after < 0:
        raise ValueError(
            "filter.llm.stop_after must be 0 (off) or positive, "
            f"got {cfg.filter.llm.stop_after}"
        )
    if not 0.0 <= cfg.filter.llm.stop_min_fraction <= 1.0:
        raise ValueError(
            "filter.llm.stop_min_fraction must be between 0 and 1, "
            f"got {cfg.filter.llm.stop_min_fraction}"
        )
    if cfg.filter.llm.provider not in VALID_LLM_PROVIDERS:
        raise ValueError(
            f"Unknown LLM provider: {cfg.filter.llm.provider!r}. "
            f"Valid providers: {', '.join(sorted(VALID_LLM_PROVIDERS))}"
        )
    if cfg.filter.llm.provider == "ollama" and not cfg.filter.llm.host.strip():
        raise ValueError('filter.llm.host must be set when provider = "ollama"')
    if cfg.filter.llm.enabled and not cfg.filter.llm.survey_abstract.strip():
        raise ValueError(
            "filter.llm.survey_abstract must be set when filter.llm.enabled = true"
        )
    return cfg
