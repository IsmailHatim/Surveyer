from __future__ import annotations

import httpx

from surveyer.sources.arxiv import ArxivSource, build_query
from surveyer.sources.base import HttpClient


def _feed(ids, total, extra=""):
    entries = "".join(
        f"""<entry><id>http://arxiv.org/abs/{i}v2</id><title>A wrapped
          title {i}</title><published>2021-08-20T00:00:00Z</published>
          <summary> Some
          text. </summary><author><name>Jane Doe</name></author>{extra}</entry>"""
        for i in ids
    )
    return f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns:o="http://a9.com/-/spec/opensearch/1.1/">
      <o:totalResults>{total}</o:totalResults>{entries}</feed>"""


def _source(tmp_path, handler, **kwargs):
    client = HttpClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(handler), max_retries=1
    )
    return ArxivSource(client, **kwargs)


def test_build_query_keeps_phrases_and_adds_years():
    assert build_query('"graph net" survey', None, None) == (
        'all:"graph net" AND all:survey'
    )
    assert build_query("gnn", 2018, None) == (
        "all:gnn AND submittedDate:[201801010000 TO 299912312359]"
    )


def test_parses_entries_and_prefers_the_publisher_doi(tmp_path):
    def handler(request):
        extra = "<arxiv:doi>10.1/pub</arxiv:doi>"
        both = _feed(["2108.1", "cs/0101001"], 2)
        if "pub" in request.url.params["search_query"]:
            both = _feed(["2108.1"], 1, extra)
        return httpx.Response(200, text=both)

    source = _source(tmp_path, handler)
    first, old = source.search("x", max_results=10).records
    assert first.title == "A wrapped title 2108.1"
    assert first.abstract == "Some text."
    assert (first.doi, first.year) == ("10.48550/arXiv.2108.1", 2021)
    assert (first.authors, first.venue) == (["Jane Doe"], "arXiv")
    assert old.url == "https://arxiv.org/abs/cs/0101001"
    assert source.search("pub", max_results=10).records[0].doi == "10.1/pub"


def test_paginates_and_keeps_partial_results(tmp_path):
    def handler(request):
        start = int(request.url.params["start"])
        if start >= 400:
            return httpx.Response(503)
        return httpx.Response(200, text=_feed(range(start, start + 200), 900))

    result = _source(tmp_path, handler).search("x", max_results=600)
    assert len(result.records) == 400
    assert result.api_total == 900 and result.error
