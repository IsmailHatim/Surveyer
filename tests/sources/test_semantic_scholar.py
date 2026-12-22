from __future__ import annotations

import json

import httpx

from surveyer.sources.base import HttpClient
from surveyer.sources.semantic_scholar import SemanticScholarSource, parse_s2, parse_s2_paper


def test_parse_s2_paper_single():
    p = {
        "title": "MUSE: Multimodal Patient Representation",
        "externalIds": {"DOI": "10.1/muse", "CorpusId": 268417919},
        "year": 2024,
        "venue": "ICLR",
        "citationCount": 9,
        "url": "https://www.semanticscholar.org/paper/abc",
        "authors": [{"name": "L. Wu"}],
        "abstract": "We learn multimodal patient representations.",
    }
    r = parse_s2_paper(p)
    assert r.title.startswith("MUSE")
    assert r.doi == "10.1/muse"
    assert r.year == 2024
    assert r.venue == "ICLR"
    assert r.n_citations == 9
    assert r.authors == ["L. Wu"]
    assert r.abstract.startswith("We learn")


def test_parse_s2(fixtures_dir):
    raw = json.loads((fixtures_dir / "s2_sample.json").read_text())
    records = parse_s2(raw)
    assert len(records) == 1
    r = records[0]
    assert r.title == "Federated Learning Privacy"
    assert r.doi == "10.1109/TIFS.2021.123456"
    assert r.year == 2021
    assert r.n_citations == 17
    assert r.venue == "IEEE TIFS"
    assert r.authors == ["Alice Smith", "Bob Jones"]
    assert r.abstract.startswith("We study privacy")


def test_s2_search_paginates_past_the_100_cap(tmp_path):
    # The API caps `limit` at 100/page; asking for 150 must fetch a second page.
    total = 150

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", "0"))
        limit = int(request.url.params["limit"])
        ids = list(range(total))[offset : offset + limit]
        data = [{"title": f"P{i}", "externalIds": {}, "authors": []} for i in ids]
        body: dict = {"total": total, "offset": offset, "data": data}
        if offset + limit < total:
            body["next"] = offset + limit
        return httpx.Response(200, json=body)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    result = SemanticScholarSource(client).search("x", max_results=150)
    assert len(result.records) == 150


def test_s2_search_preserves_quoted_phrases(tmp_path):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["query"])
        return httpx.Response(200, json={"total": 0, "offset": 0, "data": []})

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    SemanticScholarSource(client).search(
        '"graph neural network" survey', max_results=10
    )
    assert seen == ['"graph neural network" survey']


def test_s2_search_stops_at_max_results(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params.get("offset", "0"))
        limit = int(request.url.params["limit"])
        data = [
            {"title": f"P{i}", "externalIds": {}, "authors": []} for i in range(limit)
        ]
        return httpx.Response(
            200,
            json={
                "total": 9999,
                "offset": offset,
                "next": offset + limit,
                "data": data,
            },
        )

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    result = SemanticScholarSource(client).search("x", max_results=120)
    assert len(result.records) == 120


def test_s2_search_stops_on_non_advancing_next(tmp_path):
    # A `next` that doesn't move past the current offset must not refetch the
    # same page forever; the search returns just the first page.
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        offset = int(request.url.params.get("offset", "0"))
        data = [{"title": f"P{i}", "externalIds": {}, "authors": []} for i in range(5)]
        # `next` equals the current offset → non-advancing.
        return httpx.Response(
            200, json={"total": 9999, "offset": offset, "next": offset, "data": data}
        )

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    result = SemanticScholarSource(client).search("x", max_results=120)
    assert calls == 1
    assert len(result.records) == 5


def test_s2_search_returns_api_total(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"total": 312, "data": [{"title": "P"}], "next": None}
        )

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    result = SemanticScholarSource(client).search("x", max_results=10)
    assert result.api_total == 312
    assert [r.title for r in result.records] == ["P"]


def _s2(tmp_path, handler, **kwargs):
    client = HttpClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(handler), max_retries=1
    )
    return SemanticScholarSource(client, **kwargs)


def test_year_bounds_are_sent(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url.params.get("year"))
        return httpx.Response(200, json={"total": 0, "data": []})

    _s2(tmp_path, handler, year_min=2018, year_max=2020).search("a", max_results=5)
    _s2(tmp_path, handler, year_min=2018).search("b", max_results=5)
    _s2(tmp_path, handler).search("c", max_results=5)
    assert seen == ["2018-2020", "2018-", None]


def test_relevance_search_never_asks_past_the_api_cap(tmp_path):
    def handler(request):
        offset, limit = (int(request.url.params[k]) for k in ("offset", "limit"))
        if offset + limit > 1000:
            return httpx.Response(400)
        data = [{"title": str(i)} for i in range(limit)]
        body = {"total": 9999, "data": data, "next": offset + limit}
        return httpx.Response(200, json=body)

    result = _s2(tmp_path, handler).search("a", max_results=1500)
    assert len(result.records) == 1000
    assert result.error is None and result.api_total == 9999


def test_bulk_search_follows_tokens(tmp_path):
    def handler(request):
        assert request.url.path.endswith("/paper/search/bulk")
        token = request.url.params.get("token")
        page = {None: ("t1", 1000), "t1": ("t2", 1000), "t2": (None, 5)}[token]
        data = [{"title": f"{token}-{i}"} for i in range(page[1])]
        return httpx.Response(200, json={"total": 2005, "token": page[0], "data": data})

    source = _s2(tmp_path, handler, bulk=True)
    assert len(source.search("a", max_results=5000).records) == 2005
    assert len(source.search("a", max_results=1500).records) == 1500


def test_arxiv_only_paper_gets_its_arxiv_doi():
    record = parse_s2({"data": [{"title": "T", "externalIds": {"ArXiv": "1706.03762"}}]})
    assert record[0].doi == "10.48550/arXiv.1706.03762"
