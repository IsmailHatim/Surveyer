"""Semantic Scholar adapter. API: https://api.semanticscholar.org/graph/v1."""

from __future__ import annotations

import os

from surveyer.models import Record, SearchResult
from surveyer.sources.base import FETCH_ERRORS, HttpClient, coerce_int

API = "https://api.semanticscholar.org/graph/v1/paper/search"
BULK_API = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
PAPER_API = "https://api.semanticscholar.org/graph/v1/paper"
FIELDS = "title,abstract,year,citationCount,externalIds,venue,url,authors"

# The search endpoint caps `limit` at 100 records per request.
PAGE_SIZE = 100
# Relevance search never serves results past this rank; bulk search does.
RELEVANCE_CAP = 1000


def parse_s2_paper(p: dict) -> Record:
    """Parse a single Semantic Scholar paper object into a Record."""
    ext = p.get("externalIds") or {}
    arxiv = ext.get("ArXiv")
    authors = [a.get("name") for a in p.get("authors", []) if a.get("name")]
    return Record(
        title=p.get("title") or "",
        doi=ext.get("DOI") or (f"10.48550/arXiv.{arxiv}" if arxiv else None),
        authors=authors,
        year=p.get("year"),
        venue=p.get("venue"),
        abstract=p.get("abstract"),
        n_citations=p.get("citationCount"),
        url=p.get("url"),
    )


def parse_s2(raw: dict) -> list[Record]:
    """Parse a Semantic Scholar search response into a list of Records."""
    return [parse_s2_paper(p) for p in raw.get("data") or []]


class SemanticScholarSource:
    """Semantic Scholar bibliographic source adapter."""

    name = "semantic_scholar"

    def __init__(
        self,
        client: HttpClient,
        *,
        year_min: int | None = None,
        year_max: int | None = None,
        bulk: bool = False,
    ) -> None:
        """Initialise with the HTTP client, year bounds and the endpoint to use."""
        self.client = client
        self.year_min = year_min
        self.year_max = year_max
        # Bulk search understands `|`, `+` and parentheses, so fetch_all sends it one
        # boolean query instead of the concept cross-product.
        self.boolean_concepts = bulk
        self.bulk = bulk

    def _base_params(self, terms: str) -> dict:
        """Params shared by both endpoints. Phrase quotes are honored by both."""
        params: dict = {"query": terms, "fields": FIELDS}
        if self.year_min or self.year_max:
            params["year"] = f"{self.year_min or ''}-{self.year_max or ''}"
        return params

    def search(self, terms: str, *, max_results: int) -> SearchResult:
        """Search Semantic Scholar, paginating until max_results, with API total."""
        if self.bulk:
            return self._search_bulk(terms, max_results)
        return self._search_relevance(terms, max_results)

    def _search_relevance(self, terms: str, max_results: int) -> SearchResult:
        """Relevance-ranked search; the API serves at most RELEVANCE_CAP results."""
        out: list[Record] = []
        api_total: int | None = None
        error: str | None = None
        offset = 0
        cap = min(max_results, RELEVANCE_CAP)
        while len(out) < cap:
            limit = min(cap - len(out), PAGE_SIZE, RELEVANCE_CAP - offset)
            if limit <= 0:
                break
            params = {**self._base_params(terms), "offset": offset, "limit": limit}
            try:
                raw = self.client.get_json(API, params=params)
            except FETCH_ERRORS as exc:
                if not out:
                    raise
                error = str(exc)  # keep the pages already fetched
                break
            if api_total is None:
                api_total = coerce_int(raw.get("total"))
            batch = parse_s2(raw)
            out.extend(batch)
            nxt = raw.get("next")
            # Guard a non-advancing `next` (<= current offset) so we don't
            # refetch the same page and emit duplicates.
            if not batch or nxt is None or nxt <= offset:
                break
            offset = nxt
        return SearchResult(records=out[:cap], api_total=api_total, error=error)

    def _search_bulk(self, terms: str, max_results: int) -> SearchResult:
        """Boolean search, 1000 papers per page, following continuation tokens."""
        out: list[Record] = []
        api_total: int | None = None
        error: str | None = None
        token: str | None = None
        while len(out) < max_results:
            # Bulk has no relevance ranking: if capped, keep the most-cited papers.
            params = {**self._base_params(terms), "sort": "citationCount:desc"}
            if token:
                params["token"] = token
            try:
                raw = self.client.get_json(BULK_API, params=params)
            except FETCH_ERRORS as exc:
                if not out:
                    raise
                error = str(exc)  # keep the pages already fetched
                break
            if api_total is None:
                api_total = coerce_int(raw.get("total"))
            batch = parse_s2(raw)
            out.extend(batch)
            nxt = raw.get("token")
            if not batch or not nxt or nxt == token:
                break
            token = nxt
        return SearchResult(records=out[:max_results], api_total=api_total, error=error)


def make_headers() -> dict[str, str]:
    """API key for higher rate limits."""
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    return {"x-api-key": key} if key else {}
