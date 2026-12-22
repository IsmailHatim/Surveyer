from __future__ import annotations

import httpx

from surveyer.bibtex import (
    BibtexResolver,
    build_local_entry,
    extract_bibtex_keys,
)
from surveyer.models import Record
from surveyer.sources.base import HttpClient


def _resolver(tmp_path) -> BibtexResolver:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.dblp.org":
            return httpx.Response(200, text="@article{DBLP:k, title={From DBLP}}")
        if host == "doi.org":
            return httpx.Response(200, text="@article{crossref, title={From DOI}}")
        return httpx.Response(404)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    return BibtexResolver(client)


def test_resolve_prefers_dblp(tmp_path):
    r = Record(title="X", dblp_key="journals/k", doi="10.1/x")
    text, source = _resolver(tmp_path).resolve(r)
    assert source == "dblp"
    assert "From DBLP" in text


def test_resolve_falls_back_to_doi(tmp_path):
    r = Record(title="X", doi="10.1/x")
    text, source = _resolver(tmp_path).resolve(r)
    assert source == "doi"
    assert "From DOI" in text


def test_resolve_falls_back_to_local_when_no_ids(tmp_path):
    r = Record(title="Great Survey", authors=["Jane Doe"], year=2024)
    text, source = _resolver(tmp_path).resolve(r)
    assert source == "local"
    assert text.startswith("@misc{doe2024great,")
    assert "title = {Great Survey}" in text
    assert "author = {Jane Doe}" in text


def test_resolve_all_sets_fields_and_unique_keys(tmp_path):
    recs = [
        Record(title="Survey", authors=["Jane Doe"], year=2024),
        Record(title="Survey", authors=["Jane Doe"], year=2024),
    ]
    resolver = _resolver(tmp_path)
    resolver.resolve_all(recs)
    assert recs[0].bibtex_source == "local"
    assert recs[0].bibtex.startswith("@misc{doe2024survey,")
    assert recs[1].bibtex.startswith("@misc{doe2024surveya,")  # de-duplicated key


def test_resolve_chains_through_failures(tmp_path):
    # DBLP 404s and DOI errors -> fall all the way through to local.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.dblp.org":
            return httpx.Response(404)
        return httpx.Response(403)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    r = Record(
        title="Survey",
        authors=["Jane Doe"],
        year=2024,
        dblp_key="journals/k",
        doi="10.1/x",
    )
    text, source = BibtexResolver(client).resolve(r)
    assert source == "local"
    assert text.startswith("@misc{doe2024survey,")


def test_resolve_dblp_404_is_authoritative(tmp_path):
    # A 404 means the record has no entry
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(404)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    r = Record(title="Survey", authors=["Jane Doe"], year=2024, dblp_key="journals/k")
    _, source = BibtexResolver(client).resolve(r)
    assert source == "local"
    assert hosts == ["api.dblp.org"]


def test_resolve_follows_doi_redirect(tmp_path):
    # doi.org answers content negotiation with a 302 to api.crossref.org;
    # the resolver's client must follow it instead of treating it as an error.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "doi.org":
            return httpx.Response(
                302, headers={"Location": "https://api.crossref.org/v1/works/x"}
            )
        return httpx.Response(200, text="@article{crossref, title={Followed}}")

    client = HttpClient(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )
    text, source = BibtexResolver(client).resolve(Record(title="X", doi="10.1/x"))
    assert source == "doi"
    assert "Followed" in text


def test_build_resolver_follows_redirects(tmp_path):
    from surveyer.bibtex import build_resolver

    resolver = build_resolver(tmp_path)
    assert resolver.client._client.follow_redirects is True


def test_build_resolver_propagates_refresh(tmp_path):
    from surveyer.bibtex import build_resolver

    assert build_resolver(tmp_path, refresh=True).client.refresh is True
    assert build_resolver(tmp_path).client.refresh is False


def test_resolve_percent_encodes_doi(tmp_path):
    # A '#' in a DOI must reach the server encoded, not be parsed as a fragment.
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.raw_path.decode()
        return httpx.Response(200, text="@article{k, title={X}}")

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    r = Record(title="X", doi="10.1000/abc#frag")
    _, source = BibtexResolver(client).resolve(r)
    assert source == "doi"
    assert seen["path"] == "/10.1000/abc%23frag"


def test_build_local_entry_with_minimal_fields():
    # No author/year/title -> stable fallback key, no crash.
    entry = build_local_entry(Record(title=""), seen=set())
    assert entry.startswith("@misc{ref,")


def test_build_local_entry_escapes_special_chars():
    # %, #, &, _, $ must be backslash-escaped and stray braces stripped so the
    # synthesized entry doesn't break LaTeX/biber.
    entry = build_local_entry(
        Record(title="A 100% {great} survey of AI & ML_methods #1 for $X"),
        seen=set(),
    )
    title_line = next(ln for ln in entry.splitlines() if "title" in ln)
    assert r"100\%" in title_line
    assert r"\&" in title_line
    assert r"ML\_methods" in title_line
    assert r"\#1" in title_line
    assert r"\$X" in title_line
    assert "{great}" not in title_line  # stray braces stripped
    assert title_line.count("{") == 1 and title_line.count("}") == 1


def test_extract_bibtex_keys_parses_entry_keys():
    records = [
        Record(title="A", bibtex="@misc{doe2024great,\n  title = {A}\n}"),
        Record(title="B", bibtex="@article{ DBLP:conf/x,\n}"),
        Record(title="C"),  # no bibtex -> contributes nothing
    ]
    assert extract_bibtex_keys(records) == {"doe2024great", "DBLP:conf/x"}


def test_resolve_all_seeds_seen_from_baseline_keys(tmp_path):
    # A baseline entry already uses the key a fresh record would synthesize; the
    # fresh local key must be suffixed instead of colliding.
    baseline = Record(
        title="Great", authors=["Jane Doe"], year=2024, bibtex="@misc{doe2024great,\n}"
    )
    fresh = Record(title="Great", authors=["Jane Doe"], year=2024)  # -> local
    resolver = _resolver(tmp_path)
    resolver.resolve_all([fresh], seed_keys=extract_bibtex_keys([baseline]))
    assert fresh.bibtex_source == "local"
    assert "@misc{doe2024greata," in fresh.bibtex
    assert "@misc{doe2024great," not in fresh.bibtex


def test_fetched_entries_get_unique_keys(tmp_path):
    """DOI registries hand out keys like Wang_2017 for many different papers."""

    def handler(request):
        return httpx.Response(200, text="@article{Wang_2017, title={T}}")

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    recs = [Record(title=str(i), doi=f"10.1/{i}") for i in range(3)]
    BibtexResolver(client).resolve_all(recs, seed_keys={"wang_2017"})
    keys = [extract_bibtex_keys([r]).pop() for r in recs]
    assert keys == ["Wang_2017a", "Wang_2017b", "Wang_2017c"]
    assert recs[0].bibtex.endswith(", title={T}}")


def test_bot_check_page_is_never_used_as_bibtex(tmp_path):
    """An HTML challenge falls back to the DOI, and DBLP is dropped after 3."""
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if "dblp" in request.url.host:
            return httpx.Response(202, html="<!doctype html>not a bot?")
        return httpx.Response(200, text="@article{K, title={T}}")

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    recs = [Record(title=str(i), doi=f"10.1/{i}", dblp_key=f"k{i}") for i in range(5)]
    BibtexResolver(client).resolve_all(recs)
    assert [r.bibtex_source for r in recs] == ["doi"] * 5
    assert hosts.count("api.dblp.org") == 3
