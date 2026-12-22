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
    params = request.url.params
    flt = params.get("filter", "")
    if flt.startswith("doi:"):  # seed lookup
        work = _work("W1", "Seed", refs=["W2", "W3"])
        return httpx.Response(200, json={"results": [work]})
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
    # wants a bare DOI, so the prefix has to be stripped before the lookup.
    seen_filters: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_filters.append(request.url.params.get("filter", ""))
        return _handler(request)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    sb = OpenAlexSnowball(client)
    seeds = [Record(title="Seed", doi="https://doi.org/10.1/seed")]
    result = sb.fetch(seeds, SnowballConfig(enabled=True, direction="backward"))
    assert result.seeds_resolved == 1
    assert seen_filters[0] == "doi:10.1/seed"


def test_forward_is_capped(tmp_path):
    def many(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if params.get("filter", "").startswith("doi:"):
            return httpx.Response(200, json={"results": [_work("W1", "Seed")]})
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


def _openalex(refs: dict[str, list[str]], log: list[str], fail_after=None):
    """Fake OpenAlex: seeds 10.1/<name> reference refs[<name>]."""

    def handler(request: httpx.Request) -> httpx.Response:
        field, _, values = request.url.params["filter"].partition(":")
        log.append(field)
        if fail_after is not None and log.count("openalex_id") > fail_after:
            return httpx.Response(429, headers={"Retry-After": "60000"}, json={})
        ids = values.split("|")
        if field == "doi":
            names = [d.removeprefix("10.1/") for d in ids]
            works = [_work(f"S{n}", n, refs=refs[n]) for n in names if n in refs]
        else:
            works = [_work(w, f"Paper {w}") for w in ids]
        return httpx.Response(200, json={"results": works})

    return handler


def test_references_are_pooled_batched_and_ranked(tmp_path):
    """120 seeds sharing references cost a handful of calls, not one per seed."""
    refs = {str(i): ["W1", f"W{100 + i}"] for i in range(120)}
    refs["0"].append("W101")  # now cited by seeds 0 and 1
    log: list[str] = []
    client = HttpClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(_openalex(refs, log))
    )
    seeds = [Record(title=n, doi=f"10.1/{n}") for n in refs]
    result = OpenAlexSnowball(client).fetch(
        seeds, SnowballConfig(enabled=True, direction="backward")
    )
    assert result.seeds_resolved == 120
    assert result.backward == 121  # distinct references
    assert log == ["doi"] * 3 + ["openalex_id"] * 2
    top = result.candidates[:3]
    assert [(r.openalex_id, r.seed_links) for r in top] == [
        ("W1", 120),
        ("W101", 2),
        ("W100", 1),
    ]


def test_max_candidates_keeps_the_most_linked(tmp_path):
    refs = {"a": ["W1", "W2"], "b": ["W3", "W2"]}
    client = HttpClient(
        cache_dir=tmp_path, transport=httpx.MockTransport(_openalex(refs, []))
    )
    seeds = [Record(title=n, doi=f"10.1/{n}") for n in refs]
    cfg = SnowballConfig(enabled=True, direction="backward", max_candidates=1)
    result = OpenAlexSnowball(client).fetch(seeds, cfg)
    assert [r.openalex_id for r in result.candidates] == ["W2"]
    assert result.retrieval[0].api_total == 3  # truncation stays visible


def test_known_openalex_id_resolves_a_seed_without_doi(tmp_path):
    def handler(request):
        flt = request.url.params["filter"]
        if "select" in request.url.params:
            assert flt == "openalex_id:W9"
            return httpx.Response(200, json={"results": [_work("W9", "S", ["W1"])]})
        return httpx.Response(200, json={"results": [_work("W1", "Ref")]})

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    result = OpenAlexSnowball(client).fetch(
        [Record(title="no doi", openalex_id="W9")],
        SnowballConfig(enabled=True, direction="backward"),
    )
    assert [r.title for r in result.candidates] == ["Ref"]


def test_one_malformed_doi_does_not_lose_the_batch(tmp_path):
    good = _openalex({"a": ["W1"], "b": ["W2"]}, [])

    def handler(request):
        if "bad" in request.url.params["filter"]:
            return httpx.Response(400, json={})
        return good(request)

    client = HttpClient(cache_dir=tmp_path, transport=httpx.MockTransport(handler))
    seeds = [Record(title=n, doi=f"10.1/{n}") for n in ("a", "bad", "b")]
    result = OpenAlexSnowball(client).fetch(
        seeds, SnowballConfig(enabled=True, direction="backward")
    )
    assert result.seeds_resolved == 2


def test_fetch_aborts_gracefully_on_quota_429(tmp_path):
    """A spent daily budget mid-fetch keeps the batches already retrieved."""
    refs = {"a": [f"W{i}" for i in range(150)]}
    client = HttpClient(
        cache_dir=tmp_path,
        transport=httpx.MockTransport(_openalex(refs, [], fail_after=1)),
    )
    result = OpenAlexSnowball(client).fetch(
        [Record(title="a", doi="10.1/a")],
        SnowballConfig(enabled=True, direction="backward"),
    )
    assert result.backward == 100
    assert result.retrieval[0].error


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
        flt = request.url.params.get("filter", "")
        if flt.startswith("doi:"):
            work = _work("W1", "Seed", refs=["W2", "W3", "W4"])
            return httpx.Response(200, json={"results": [work]})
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
