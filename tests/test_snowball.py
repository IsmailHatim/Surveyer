from __future__ import annotations

import httpx

from surveyer.config import SnowballConfig
from surveyer.models import Record
from surveyer.snowball import OpenAlexSnowball
from surveyer.sources.base import HttpClient


def _work(wid, title, refs=None):
    return {
        "id": f"https://openalex.org/{wid}",
        "title": title,
        "referenced_works": [f"https://openalex.org/{r}" for r in (refs or [])],
    }


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    params = request.url.params
    if "/doi:" in path:
        # seed lookup
        return httpx.Response(200, json=_work("W1", "Seed", refs=["W2", "W3"]))
    flt = params.get("filter", "")
    if flt.startswith("openalex_id:"):  # backward batch
        return httpx.Response(
            200,
            json={
                "meta": {"count": 2},
                "results": [
                    {"title": "Ref two", "doi": "https://doi.org/10.1/two"},
                    {"title": "Ref three", "doi": "https://doi.org/10.1/three"},
                ],
            },
        )
    if flt.startswith("cites:"):  # forward
        return httpx.Response(
            200,
            json={
                "meta": {"count": 1},
                "results": [{"title": "Citing paper", "doi": "https://doi.org/10.1/c"}],
            },
        )
    return httpx.Response(404, json={})


def _client(tmp_path):
    return HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(_handler))


def test_fetch_both_directions(tmp_path):
    sb = OpenAlexSnowball(_client(tmp_path))
    seeds = [Record(title="Seed", doi="10.1/seed")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="both"))
    assert result.seeds_total == 1
    assert result.seeds_resolved == 1
    assert result.backward == 2
    assert result.forward == 1
    assert len(result.candidates) == 3
    # provenance is tagged so PRISMA/export can tell the arm + direction apart
    titles = {r.title: r.query_labels for r in result.candidates}
    assert titles["Ref two"] == ["snowball:backward"]
    assert titles["Citing paper"] == ["snowball:forward"]
    assert all(r.sources == ["openalex"] for r in result.candidates)


def test_fetch_backward_only(tmp_path):
    sb = OpenAlexSnowball(_client(tmp_path))
    seeds = [Record(title="Seed", doi="10.1/seed")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="backward"))
    assert result.backward == 2
    assert result.forward == 0


def test_seed_without_doi_is_skipped(tmp_path):
    sb = OpenAlexSnowball(_client(tmp_path))
    seeds = [Record(title="No DOI seed")]  # doi is None
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="both"))
    assert result.seeds_total == 1
    assert result.seeds_resolved == 0
    assert result.candidates == []


def test_full_url_seed_doi_is_stripped(tmp_path):
    # A seed whose DOI is a full https://doi.org/... URL must resolve: OpenAlex
    # wants a bare DOI, so the prefix has to be stripped before /doi: lookup.
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return _handler(request)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed", doi="https://doi.org/10.1/seed")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="backward"))
    assert result.seeds_resolved == 1
    doi_path = next(p for p in seen_paths if "/doi:" in p)
    assert "/doi:10.1/seed" in doi_path
    assert "doi.org" not in doi_path


def test_forward_is_capped(tmp_path):
    def many(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = request.url.params
        if "/doi:" in path:
            return httpx.Response(200, json=_work("W1", "Seed"))
        if params.get("filter", "").startswith("cites:"):
            page = int(params.get("page", "1"))
            per = int(params["per-page"])
            start = (page - 1) * per
            results = [{"title": f"C{i}"} for i in range(start, start + per)]
            return httpx.Response(
                200, json={"meta": {"count": 9999}, "results": results}
            )
        return httpx.Response(200, json={"meta": {"count": 0}, "results": []})

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(many))
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed", doi="10.1/seed")]
    result = sb.fetch(
        seeds, SnowballConfig(enabled=True, direction="forward", max_results_per_seed=5)
    )
    assert result.forward == 5
    rows = {r.query_label: r for r in result.retrieval}
    # forward retrieved (5) < API total (9999) -> truncation is flagged
    assert rows["snowball:forward"].api_total == 9999
    assert rows["snowball:forward"].retrieved == 5
    # backward direction wasn't requested, so its api_total stays None
    assert rows["snowball:backward"].api_total is None


def test_retrieval_rows_carry_api_total(tmp_path):
    sb = OpenAlexSnowball(_client(tmp_path))
    seeds = [Record(title="Seed", doi="10.1/seed")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="both"))
    rows = {r.query_label: r for r in result.retrieval}
    # seed W1 references W2, W3 -> 2 available references
    assert rows["snowball:backward"].api_total == 2
    # forward cites query reports meta.count == 1
    assert rows["snowball:forward"].api_total == 1


def test_fetch_aborts_gracefully_on_quota_429(tmp_path):
    """A daily-cap 429 mid-fetch stops the snowball and returns partial results.

    OpenAlex's daily quota can be exhausted mid-run; the metadata batch fetch
    then 429s after its retries. That must degrade to the candidates gathered
    from earlier seeds (with a warning), never crash the whole pipeline.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        flt = request.url.params.get("filter", "")
        if "/doi:10.1/a" in path:
            return httpx.Response(200, json=_work("W1", "Seed A", refs=["W2"]))
        if "/doi:10.1/b" in path:
            return httpx.Response(200, json=_work("W9", "Seed B", refs=["W8"]))
        if flt == "openalex_id:W2":  # seed A's refs resolve fine
            return httpx.Response(
                200,
                json={
                    "meta": {"count": 1},
                    "results": [{"title": "Ref A", "doi": "https://doi.org/10.1/ra"}],
                },
            )
        if flt == "openalex_id:W8":  # seed B's batch hits the daily cap
            return httpx.Response(429, headers={"Retry-After": "60000"}, json={})
        return httpx.Response(404, json={})

    # max_retries=1 so the 429 raises immediately without backoff sleeps.
    client = HttpClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(handler), max_retries=1
    )
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed A", doi="10.1/a"), Record(title="Seed B", doi="10.1/b")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="backward"))
    # Seed A's candidate survives; the 429 aborts the loop instead of crashing.
    assert [r.title for r in result.candidates] == ["Ref A"]
    assert result.backward == 1


def test_snowball_stage_dedups_and_screens(tmp_path):
    from surveyer.config import (
        FilterConfig,
        KeywordConfig,
        LLMConfig,
        ProjectConfig,
        SearchConfig,
        SnowballConfig,
        SurveyConfig,
    )
    from surveyer.snowball import OpenAlexSnowball, snowball_stage

    # Candidates: a graph paper (keep), an off-topic paper (keyword-drop),
    # and one that duplicates an already-seen record (dedup-drop).
    def handler(request: httpx.Request) -> httpx.Response:
        if "/doi:" in request.url.path:
            return httpx.Response(
                200, json=_work("W1", "Seed", refs=["W2", "W3", "W4"])
            )
        flt = request.url.params.get("filter", "")
        if flt.startswith("openalex_id:"):
            return httpx.Response(
                200,
                json={
                    "meta": {"count": 3},
                    "results": [
                        {
                            "title": "Graph neural networks survey",
                            "abstract_inverted_index": {"graph": [0]},
                        },
                        {
                            "title": "Cooking pasta recipes",
                            "abstract_inverted_index": {"food": [0]},
                        },
                        {
                            "title": "Already seen paper",
                            "doi": "https://doi.org/10.1/seen",
                        },
                    ],
                },
            )
        return httpx.Response(200, json={"meta": {"count": 0}, "results": []})

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    fetcher = OpenAlexSnowball(client)

    cfg = SurveyConfig(
        project=ProjectConfig(name="t", output_dir=str(tmp_path)),
        search=SearchConfig(sources=["openalex"], queries=[]),
        filter=FilterConfig(
            keyword=KeywordConfig(include=["graph"], exclude=[]),
            keyword_gate="hard",  # explicit hard gate: keyword filter drops before LLM
            llm=LLMConfig(enabled=True, threshold=0.5, survey_abstract="s"),
        ),
        snowball=SnowballConfig(enabled=True, direction="backward"),
    )

    class FakeScorer:
        def score(self, survey_abstract, record, *, concepts=None):
            return (
                (0.9, "ok", {})
                if "graph" in (record.abstract or "")
                else (0.1, "no", {})
            )

    already = [Record(title="Already seen paper", doi="10.1/seen")]
    seeds = [Record(title="Seed", doi="10.1/seed")]
    kept, excluded, led = snowball_stage(seeds, already, cfg, FakeScorer(), fetcher)

    assert [r.title for r in kept] == ["Graph neural networks survey"]
    assert led.seeds == 1
    assert led.backward == 3
    assert led.identified == 3
    assert led.duplicates_removed == 1  # "Already seen paper"
    assert led.excluded_keyword == 1  # "Cooking pasta recipes"
    assert led.included == 1
    assert any(r.exclusion_reason for r in excluded)


def test_snowball_soft_gate_keeps_near_miss(tmp_path):
    """Soft gate: candidate lacking concept words is kept (not keyword-dropped) when LLM is enabled."""
    from surveyer.config import (
        FilterConfig,
        KeywordConfig,
        LLMConfig,
        ProjectConfig,
        SearchConfig,
        SnowballConfig,
        SurveyConfig,
    )
    from surveyer.snowball import SnowballFetch, snowball_stage

    # A candidate with no concept words — hard gate would drop it, soft gate keeps it.
    near_miss = Record(
        title="cited paper without concept words", doi="10.1/c", abstract="something"
    )

    class FakeSnowball:
        def fetch(self, seeds, sb_cfg, *, cancel=None):
            return SnowballFetch(
                candidates=[near_miss],
                seeds_total=len(seeds),
                seeds_resolved=len(seeds),
                backward=1,
                forward=0,
                retrieval=[],
            )

    class FakeScorer:
        def score(self, survey_abstract, record, *, concepts=None):
            return (0.9, "ok", {})

    cfg = SurveyConfig(
        project=ProjectConfig(name="t", output_dir=str(tmp_path)),
        search=SearchConfig(sources=["openalex"], queries=[]),
        filter=FilterConfig(
            keyword=KeywordConfig(include=["graph"], exclude=[]),
            llm=LLMConfig(enabled=True, threshold=0.5, survey_abstract="s"),
        ),
        snowball=SnowballConfig(enabled=True, direction="backward"),
    )
    cfg.filter.keyword_gate = "soft"

    seeds = [Record(title="seed", doi="10.1/seed")]
    kept, excluded, ledger = snowball_stage(
        seeds, [], cfg, FakeScorer(), FakeSnowball()
    )
    assert any(r.doi == "10.1/c" for r in kept)
    assert ledger.excluded_keyword == 0


def test_snowball_sends_mailto_when_env_set(tmp_path, monkeypatch):
    """When OPENALEX_MAILTO is set, all snowball OpenAlex requests include the mailto param."""
    monkeypatch.setenv("OPENALEX_MAILTO", "snow@example.org")
    seen_mailto: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_mailto.append(request.url.params.get("mailto", ""))
        return _handler(request)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed", doi="10.1/seed")]
    sb.fetch(seeds, SnowballConfig(enabled=True, direction="both"))
    assert len(seen_mailto) >= 1
    assert all(m == "snow@example.org" for m in seen_mailto)


def test_snowball_no_mailto_when_env_unset(tmp_path, monkeypatch):
    """When OPENALEX_MAILTO is unset, no mailto param appears in snowball requests."""
    monkeypatch.delenv("OPENALEX_MAILTO", raising=False)
    seen_params: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(dict(request.url.params))
        return _handler(request)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed", doi="10.1/seed")]
    sb.fetch(seeds, SnowballConfig(enabled=True, direction="both"))
    assert all("mailto" not in p for p in seen_params)


def test_run_snowball_appends_to_workbook(tmp_path):
    from openpyxl import load_workbook

    from surveyer.config import (
        FilterConfig,
        KeywordConfig,
        LLMConfig,
        ProjectConfig,
        SearchConfig,
        SnowballConfig,
        SurveyConfig,
    )
    from surveyer.export import export_xlsx
    from surveyer.models import Ledger, Record
    from surveyer.snowball import SnowballFetch, run_snowball

    # Build a screened baseline workbook with one included paper.
    baseline_path = tmp_path / "survey.xlsx"
    export_xlsx(
        [Record(title="Seed paper", doi="10.1/seed", abstract="graph")],
        [],
        Ledger(included=1),
        baseline_path,
    )

    out_dir = tmp_path / "out"
    cfg = SurveyConfig(
        project=ProjectConfig(name="t", output_dir=str(out_dir)),
        search=SearchConfig(sources=["openalex"], queries=[]),
        filter=FilterConfig(
            keyword=KeywordConfig(include=["graph"], exclude=[]),
            llm=LLMConfig(enabled=True, threshold=0.5, survey_abstract="s"),
        ),
        snowball=SnowballConfig(enabled=True, direction="backward"),
    )

    class FakeSnowball:
        def fetch(self, seeds, sb_cfg, *, cancel=None):
            return SnowballFetch(
                candidates=[Record(title="Graph follow-up", abstract="graph")],
                seeds_total=len(seeds),
                seeds_resolved=len(seeds),
                backward=1,
                forward=0,
                retrieval=[],
            )

    class FakeScorer:
        def score(self, survey_abstract, record, *, concepts=None):
            return (0.9, "ok", {})

    result = run_snowball(
        cfg,
        baseline_path,
        scorer=FakeScorer(),
        fetcher=FakeSnowball(),
        resolve_bibtex=False,
    )
    assert result.ledger.previously_included == 1
    assert result.ledger.snowball is not None
    assert result.ledger.snowball.included == 1
    assert result.ledger.total_included() == 2

    wb = load_workbook(out_dir / "survey.xlsx")
    titles = [row[0] for row in wb["papers"].iter_rows(min_row=2, values_only=True)]
    assert "Seed paper" in titles
    assert "Graph follow-up" in titles
