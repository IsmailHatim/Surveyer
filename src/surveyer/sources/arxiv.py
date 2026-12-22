"""arXiv source adapter. API: https://export.arxiv.org/api/query (Atom)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from surveyer.models import Record, SearchResult
from surveyer.sources.base import FETCH_ERRORS, HttpClient, coerce_int

API = "https://export.arxiv.org/api/query"
# arXiv serves up to 2000 per request but recommends small slices.
PAGE_SIZE = 200

_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "x": "http://arxiv.org/schemas/atom",
    "o": "http://a9.com/-/spec/opensearch/1.1/",
}
_ID = re.compile(r"arxiv\.org/abs/(.+?)(?:v\d+)?$")


def build_query(terms: str, year_min: int | None, year_max: int | None) -> str:
    """AND every word and quoted phrase together, within the year bounds."""
    parts = re.findall(r'"[^"]+"|[^\s"]+', terms)
    query = " AND ".join(f"all:{p}" for p in parts)
    if year_min or year_max:
        low, high = year_min or 1900, year_max or 2999
        query += f" AND submittedDate:[{low}01010000 TO {high}12312359]"
    return query


def _text(entry: ET.Element, path: str) -> str | None:
    """Whitespace-normalized text of a child element (arXiv hard-wraps lines)."""
    value = " ".join((entry.findtext(path, namespaces=_NS) or "").split())
    return value or None


def parse_arxiv(root: ET.Element) -> list[Record]:
    """Parse an arXiv Atom feed into Records."""
    out: list[Record] = []
    for entry in root.findall("a:entry", _NS):
        match = _ID.search(_text(entry, "a:id") or "")
        title = _text(entry, "a:title")
        if match is None or title is None:  # API errors come back as an entry
            continue
        published = _text(entry, "a:published") or ""
        names = (_text(a, "a:name") for a in entry.findall("a:author", _NS))
        out.append(
            Record(
                title=title,
                # Authors may register the publisher's DOI; else use arXiv's own.
                doi=_text(entry, "x:doi") or f"10.48550/arXiv.{match.group(1)}",
                authors=[n for n in names if n],
                year=int(published[:4]) if published[:4].isdigit() else None,
                venue=_text(entry, "x:journal_ref") or "arXiv",
                abstract=_text(entry, "a:summary"),
                url=f"https://arxiv.org/abs/{match.group(1)}",
            )
        )
    return out


class ArxivSource:
    """arXiv preprint source adapter."""

    name = "arxiv"

    def __init__(
        self,
        client: HttpClient,
        *,
        year_min: int | None = None,
        year_max: int | None = None,
    ) -> None:
        """Initialise the arXiv source with the HTTP client and year bounds."""
        self.client = client
        self.year_min = year_min
        self.year_max = year_max

    def search(self, terms: str, *, max_results: int) -> SearchResult:
        """Search arXiv by relevance, paginating until max_results."""
        out: list[Record] = []
        api_total: int | None = None
        error: str | None = None
        start = 0
        while start < max_results:
            size = min(max_results - start, PAGE_SIZE)
            params = {
                "search_query": build_query(terms, self.year_min, self.year_max),
                "start": start,
                "max_results": size,
                "sortBy": "relevance",
            }
            try:
                root = ET.fromstring(self.client.get_text(API, params=params) or "")
            except (*FETCH_ERRORS, ET.ParseError) as exc:
                if not out:
                    raise
                error = str(exc)  # keep the pages already fetched
                break
            if api_total is None:
                api_total = coerce_int(root.findtext("o:totalResults", None, _NS))
            out.extend(parse_arxiv(root))
            start += size
            if api_total is None or start >= api_total:
                break
        return SearchResult(records=out[:max_results], api_total=api_total, error=error)
