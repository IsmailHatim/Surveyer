"""DBLP source adapter. API: https://api.dblp.org/v1/search/publ/api."""

from __future__ import annotations

import html

from surveyer.models import Record, SearchResult
from surveyer.sources.base import FETCH_ERRORS, HttpClient, coerce_int, dequote_terms

# The server DBLP dedicates to scripts; dblp.org itself only answers browsers.
API_ROOT = "https://api.dblp.org/v1"
API = f"{API_ROOT}/search/publ/api"
# Identifying the app lifts the anonymous limit of 600 requests per day.
APP_PARAMS = {"app": "surveyer_1.1"}
# DBLP returns at most 1000 hits per request; `f` offsets into the rest.
PAGE_SIZE = 1000


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _venue_str(value) -> str | None:
    """Join DBLP's venue field to a string (it can be a list of venues)."""
    items = [v for v in _as_list(value) if v]
    return ", ".join(items) if items else None


def parse_dblp(raw: dict) -> list[Record]:
    """Parse a DBLP API response into a list of Records."""
    hits = _as_list(raw.get("result", {}).get("hits", {}).get("hit"))
    out: list[Record] = []
    for hit in hits:
        info = hit.get("info", {})
        authors_field = info.get("authors", {}).get("author")
        authors = [
            t
            for a in _as_list(authors_field)
            if (t := (a.get("text") if isinstance(a, dict) else a))
        ]
        year = info.get("year")
        out.append(
            Record(
                title=html.unescape(info.get("title", "")).rstrip(". "),
                doi=info.get("doi"),
                authors=authors,
                year=int(year) if year else None,
                venue=_venue_str(info.get("venue")),
                url=_as_list(ee)[0] if (ee := info.get("ee")) else None,
                dblp_key=info.get("key"),
            )
        )
    return out


class DblpSource:
    """DBLP bibliographic source adapter."""

    name = "dblp"

    def __init__(self, client: HttpClient) -> None:
        """Initialise the DBLP source with the given HTTP client."""
        self.client = client

    def search(self, terms: str, *, max_results: int) -> SearchResult:
        """Search DBLP, paginating until max_results, with the API total."""
        out: list[Record] = []
        api_total: int | None = None
        error: str | None = None
        offset = 0
        while len(out) < max_results:
            size = min(max_results - len(out), PAGE_SIZE)
            # No phrase operator: drop phrase quotes to prefix-AND matching.
            params: dict = {
                "q": dequote_terms(terms),
                "format": "json",
                "h": size,
                **APP_PARAMS,
            }
            if offset:
                params["f"] = offset
            try:
                raw = self.client.get_json(API, params=params)
            except FETCH_ERRORS as exc:
                if not out:
                    raise
                error = str(exc)  # keep the pages already fetched
                break
            if api_total is None:
                hits = (raw.get("result") or {}).get("hits") or {}
                api_total = coerce_int(hits.get("@total"))
            batch = parse_dblp(raw)
            out.extend(batch)
            if len(batch) < size:
                break
            offset += size
        return SearchResult(records=out[:max_results], api_total=api_total, error=error)
