<div align="center">
  <img src="https://raw.githubusercontent.com/IsmailHatim/Surveyer/main/figures/surveyer_logo.png" alt="Surveyer logo" width="300"/>
</div>

<br>

<p align="center">
  <a href="https://www.python.org/downloads/"><img alt="Python" src="https://img.shields.io/badge/Python-3.11+-informational?logo=python&logoColor=white"></a>
  <a href="https://docs.astral.sh/uv/"><img alt="managed with uv" src="https://img.shields.io/badge/uv-managed-blueviolet?logo=uv&logoColor=white"></a>
  <a href="https://github.com/IsmailHatim/Surveyer/releases"><img alt="Release" src="https://img.shields.io/github/v/release/IsmailHatim/Surveyer?label=release&color=2ea44f"></a>
  <img alt="License" src="https://img.shields.io/badge/license-MIT-lightgrey">
  <a href="https://github.com/IsmailHatim/Surveyer/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/IsmailHatim/Surveyer?logo=github&color=yellow"></a>
  <a href="https://github.com/IsmailHatim/Surveyer/commits"><img alt="Last commit" src="https://img.shields.io/github/last-commit/IsmailHatim/Surveyer?color=teal"></a>
  <a href="https://github.com/IsmailHatim/Surveyer/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/IsmailHatim/Surveyer/ci.yml?branch=main&logo=githubactions&logoColor=white&label=CI"></a>
</p>

<div align="center">
  <img src="https://raw.githubusercontent.com/IsmailHatim/Surveyer/main/figures/demo.gif" alt="Surveyer terminal dashboard demo" width="850"/>
  <p><em>The built-in terminal dashboard: pick a config, tweak it, run the pipeline live.</em></p>
</div>

Surveyer is an open-source literature-search tool for academic surveys: fetch from
multiple sources, deduplicate, filter (keyword and LLM relevance), export to Excel
with ready-to-use BibTeX citations, and generate a PRISMA flow diagram.
It's reproducible and based on configuration files, so you can easily update your
survey as new papers come out or share it with collaborators.

## What you get

A run produces an Excel/CSV workbook (`papers`, `excluded`, `summary`, `retrieval`
sheets), ready-to-paste BibTeX, and a PRISMA flow diagram — all from one TOML config.

A glimpse of the `papers` sheet:

| title | authors | year | doi | sources |
|-------|---------|------|-----|---------|
| Federated Machine Learning | Qiang Yang et al. | 2019 | 10.1145/3298981 | openalex; semantic_scholar |
| Federated Learning with Non-IID Data | Yue Zhao et al. | 2018 | 10.48550/arxiv.1806.00582 | openalex; dblp |
| Adaptive Federated Learning in Resource Constrained Edge | Shiqiang Wang et al. | 2019 | 10.1109/jsac.2019.2904348 | semantic_scholar; snowball:backward |

**How comprehensive is the search?** In a [worked example](https://github.com/IsmailHatim/Surveyer/tree/main/examples/federated-learning-survey/)
reproducing a published federated-learning survey, Surveyer's multi-source search +
citation snowballing recovered **90% (64/71) of the survey's referenced papers** —
89% even after excluding the must-cite seeds. See
[`examples/federated-learning-survey/`](https://github.com/IsmailHatim/Surveyer/tree/main/examples/federated-learning-survey/) for the
config, the gold set, and the full method.

## Install

```bash
pip install "surveyer[tui]"      # or: uv tool install --python 3.12 "surveyer[tui]"
```

Extras: `tui` (dashboard), `ollama` (local LLM scoring), `scholar` (Google Scholar).
Then run `surveyer` directly instead of `uv run surveyer`.

From a clone of the repository:

```bash
uv sync
# optional Google Scholar support:
uv sync --extra scholar
# optional local LLM scoring via Ollama:
uv sync --extra ollama
# optional TUI dashboard (textual + tomlkit):
uv sync --extra tui
```

## Run

### Terminal dashboard (easiest)

```bash
uv run surveyer                              # home screen → pick a config → edit → run
uv run surveyer -c examples/survey.toml      # open a config directly
# with credentials from .env:
uv run --env-file .env surveyer
```

Everything is driven by a few keys:

| Key | Action |
|-----|--------|
| `Enter` | choose a survey config |
| `S` | save the config (validated first, comments preserved) |
| `c` | edit search/filter concept blocks in-app |
| `E` | open the TOML in `$EDITOR` |
| `R` / `F` | run the full pipeline or fetch-only, with live logs and a PRISMA summary |
| `Esc` | back, or cancel a running pipeline |
| `O` | open the output folder (xlsx, references.bib, PRISMA figure) |
| `Q` | quit |

Check the **Refresh** checkbox before running to bypass the HTTP cache and refetch
sources and BibTeX.

### Command line

```bash
# Full run creates: runs/<name>/survey.xlsx, references.bib, ledger.json, prisma.{svg,pdf,png,mmd}
uv run surveyer run --config examples/survey.toml

# Fetch and deduplicate only (skips BibTeX resolution)
uv run surveyer fetch --config examples/survey.toml

# Render PRISMA from a saved ledger
uv run surveyer prisma --config examples/survey.toml

# Search new queries on top of a manually screened survey.xlsx
uv run surveyer extend --config examples/survey_v2.toml

# Chase citations (snowballing) from a screened survey.xlsx
uv run surveyer snowball --config examples/survey.toml --papers runs/v1/survey.xlsx

# Measure the LLM filter: label a random sample by hand, then get its recall
uv run surveyer sample --config examples/survey.toml --n 200
uv run surveyer evaluate --config examples/survey.toml

# Bypass the HTTP cache and refetch (works on run, fetch and extend)
uv run surveyer run --config examples/survey.toml --refresh
```

## Configure

Copy `examples/survey.toml` and edit it for your survey (sources, query groups,
year range, keyword include/exclude, and your survey abstract for LLM scoring).

Set credentials in your environment:

```bash
export OPENAI_API_KEY=sk-...
export SEMANTIC_SCHOLAR_API_KEY=...   # strongly recommended
export OPENALEX_API_KEY=...           # free; 10x the daily budget, recommended for snowballing
export NCBI_API_KEY=...               # optional
```

Or keep them in the `.env` file and load it automatically:

```bash
uv run --env-file .env surveyer run --config examples/survey.toml
```

### Concept groups

Rather than handwriting every keyword combination, you can declare concept blocks of
synonyms. Synonyms within a concept are OR statements. `[search.concepts]` expands the
cross-product into queries, while `[filter.concepts]` screens records against the concepts
(an `exclude` term always drops a record). The two are independent, so you can do a vast
search but keep only the records that cover your concepts.

How many concept blocks a record must match in the keyword stage is set by
`[filter] concept_mode`:

- `any` (default) — match **≥1** concept. Keeps the keyword stage as a cheap pre-filter and
  lets the LLM do the real relevance judging (best recall).
- `all` — match **every** concept (strict AND-gate).
- `min:N` — match **≥N** concepts.

```toml
[search.concepts]   # [filter.concepts] works the same way
federated = ["federated learning", "federated averaging"]
security  = ["secure aggregation", "model poisoning", "byzantine robust"]
privacy   = ["differential privacy", "privacy preserving"]

[filter]
concept_mode = "any"   # any | all | min:N
```

Screening tolerates plurals and hyphenation (`transformer` matches "transformers",
`multi-modal` matches "multimodal"); `exclude` terms stay exact.

Generated queries are added to any explicit `[[search.queries]]`. 
In the dashboard, edit both blocks in-app with `c`: no
manual TOML required. See `examples/survey.toml` for a complete example.

### LLM scoring provider

LLM relevance scoring runs through `filter.llm`. Two providers are supported:

- `openai` (default) - set `OPENAI_API_KEY`.
- `ollama` - runs a local or networked [Ollama](https://ollama.com) model, no
  API key needed. Install the extra (`uv sync --extra ollama`), then set
  `provider = "ollama"`, the `model` name, and `host` (default
  `http://localhost:11434`).

Each record scores 0–1 against your survey abstract; those below `threshold` are excluded.
Set `[filter.llm] review_margin` to open a **borderline** band: records scoring in
`[threshold - margin, threshold)` are kept and flagged `borderline` in the `papers` sheet's
`status` column for manual review (`0` = off). Per-concept verdicts (`yes`/`partial`/`no`)
are exported as `concept: <name>` columns so a score is auditable.

`workers` (default 4) sets how many papers are scored at once. To save calls on a large
pool, add a **stopping rule**: papers are then scored most promising first, and scoring
stops after `stop_after` irrelevant papers in a row, once `stop_min_fraction` of the pool
is done. The rest are listed in `excluded` with status `unscreened`, and PRISMA gives them
their own box.

```toml
[filter.llm]
workers = 8
stop_after = 50          # 0 (default) scores everything
stop_min_fraction = 0.25
```

### Check the LLM filter

A threshold is a guess until you measure it. `surveyer sample` draws a random, blind sample
of the papers the LLM saw into `labels.xlsx`; fill in its `label` column (1 or 0), then
`surveyer evaluate` reports recall with a confidence interval, precision, and the highest
threshold that reaches `--target-recall` (default 0.95). The sample includes papers skipped
by the stopping rule, so it also tells you what stopping early cost. Label enough to get at
least 20 relevant papers.

## Import from other databases

Scopus, Web of Science, IEEE Xplore or Zotero can't be queried here, but their exports can
join a run. Each file is deduplicated, screened and counted in PRISMA like any source:

```toml
[import]
files = ["exports/scopus.ris", "exports/wos.bib"]
```

## Extend a screened survey

After a run, you can check `survey.xlsx` by hand: move rows between the
`papers` and `excluded` sheets, add papers you found on your own, color cells or
leave comments. Then, to search for *additional* studies later (new queries or
keywords) without redoing that work, point a new config at the screened
workbook:

```toml
[extend]
xlsx = "runs/v1/survey.xlsx"   # the manually screened workbook

[project]
output_dir = "runs/v2"         # must differ from the v1
```

Your manual decisions are final: `papers` rows stay included, `excluded` rows
stay excluded, and re-found records are dropped as `already_screened`.
Filters apply only to newly discovered papers.

The output `survey.xlsx` is a **copy** of your screened file with new rows appended, missing
BibTeX is backfilled, and the PRISMA diagram switches to the 2020 review-update layout
(previous-version box and cumulative total). Requires `export_format = "xlsx"`.

## Must-cite seeds

Some papers are must cite: the foundational works your survey *has* to cite,
even if a keyword rule or the LLM judge would otherwise filter them out. List their
DOIs or Semantic Scholar ids under `[seed]` and Surveyer resolves and **pins** them
into the corpus, bypassing the keyword and LLM filters:

```toml
[seed]
ids = ["10.1145/3394486.3403182", "arXiv:2409.07825", "CorpusID:268417919"]
```

A seed that your search also turns up is counted once, and seeds feed
the snowball arm if enabled so the tool chases citations around them too. The PRISMA diagram
shows a parallel *must-cite* arm that joins the shared total; unresolved ids warn
without failing the run.

## Snowball (citation chasing)

Beyond keyword search, you can find related work by following citations from the
papers you already included. Enable the `[snowball]` block to chase, for each
included paper, the works it **cites** (backward), the works that **cite it**
(forward), or `both`:

```toml
[snowball]
enabled = true
direction = "both"            # backward | forward | both
max_results_per_seed = 200    # cap per direction, per seed
max_candidates = 0            # cap on references overall, most-cited-by-seeds first (0 = no cap)
```

Candidates are deduplicated (against each other and the main results) and screened
through the same keyword and LLM filters, so only relevant citations survive. The
PRISMA diagram gains a parallel *identification via citation searching* arm that
joins the keyword arm at the shared total. Snowballing runs inline during
`surveyer run` (seeds = the included set), or standalone from a screened workbook:

```bash
uv run surveyer snowball --config examples/survey.toml --papers runs/v1/survey.xlsx
```

References are pooled across seeds and fetched in batches of 100, so a paper cited by many
seeds is looked up once. The `seed_links` column says how many of your papers link to it.
If you are reproducing or updating a published survey, list it in
`[filter.keyword] exclude_papers` (DOIs or exact titles): otherwise snowballing can read
the answer straight from its reference list.

Citation data comes from OpenAlex (depth 1: newly found papers are not themselves
re-snowballed). The `[snowball]` knobs are also editable in the dashboard.

## Sources

| Source            | API key | Notes                                   |
|-------------------|---------|-----------------------------------------|
| DBLP              | no      | CS bibliography; curated BibTeX         |
| arXiv             | no      | preprints, abstracts; slow by policy (one request per 3 s) |
| OpenAlex          | recommended (free) | broad coverage, abstracts    |
| Semantic Scholar  | recommended | abstracts, citations; boolean bulk search |
| PubMed            | recommended | biomedical and MEDLINE; abstracts + MeSH keywords |
| Google Scholar    | no      | optional extra; fragile, off by default |
| Agent web search  | -       | TODO                                    |

Semantic Scholar's relevance search stops at 1,000 results per query. Above that,
Surveyer switches to its bulk endpoint, which has no such limit and takes all your
`[search.concepts]` as one boolean query, most-cited papers first. Force either one with
`[search] semantic_scholar_mode = "relevance" | "bulk"`.

`year_min` / `year_max` apply to every source and import, but not to snowballing, where
older foundational papers are often the point.

## Outputs

- `survey.xlsx` - `papers`, `excluded`, `summary`, and `retrieval` sheets, most relevant papers first.
- `references.bib` - one BibTeX entry per included paper, each with a unique citation key.
- `references.ris` - the same papers for Zotero, EndNote or ASReview.
- `ledger.json` - per-stage counts (the input to PRISMA).

### Worked examples

[`examples/federated-learning-survey/`](https://github.com/IsmailHatim/Surveyer/tree/main/examples/federated-learning-survey/)
reproduces a published survey (Yang et al. 2019, *Federated Machine Learning*) and
measures **retrieval recall** against its reference list. Search across OpenAlex +
Semantic Scholar + DBLP plus backward citation snowballing from 10 canonical
must-cite seeds recovered **64/71 (90%)** of the survey's references (89% excluding
the seeds). The folder ships the `survey.toml`, the gold reference list, the
retrieved `results.csv`, the PRISMA diagram, and the exact commands to reproduce
the number. (Retrieval recall measures what the search *surfaces*; the optional LLM
relevance screen is a separate, deliberately selective precision step.)

A second example,
[`examples/dl-bioinformatics-survey/`](https://github.com/IsmailHatim/Surveyer/tree/main/examples/dl-bioinformatics-survey/)
(Li et al. 2019, *Recent Advances of Deep Learning in Bioinformatics and
Computational Biology*), reproduces a harder, more interdisciplinary survey across
OpenAlex + Semantic Scholar + PubMed with 7 canonical seeds: search alone finds
**30% (14/47)** of the gold references, and backward citation snowballing lifts
that to **83% (39/47)** — 82% excluding the seeds — over a 27,302-record pool.

A third,
[`examples/efficient-transformers-survey/`](https://github.com/IsmailHatim/Surveyer/tree/main/examples/efficient-transformers-survey/)
(Tay et al. 2020, *Efficient Transformers: A Survey*), reproduces a broad
ML-systems survey across OpenAlex + Semantic Scholar + DBLP with 10 canonical
seeds: **35% (30/85)** search-only, rising to **92% (78/85)** — 91% excluding the
seeds — with snowballing. The pattern holds across all three: focused search
surfaces a quarter to a third of a survey's references, and backward citation-chasing
brings that to 83-92%.

In every example the reproduced survey itself is listed in `exclude_papers`, so its own
reference list is never mined. Earlier versions of these numbers (86%, 72%, 67%) lacked
that guard and read only the first 15 references of each paper. Large pools stay workable
because candidates are ranked: the 3,000 papers with the most `seed_links`, plus the search
results, already contain 74-89% of the references.

### Search completeness

For every source and query, Surveyer records how many results it **requested**,
how many it actually **retrieved**, and the database's own **reported total** when
the API exposes one. This lands in the `retrieval` sheet (and `retrieval.csv`), so
you can tell when a source was capped below its full match count and may have
missed papers — then bump `max_results_per_query` for those sources. The dashboard
also warns when a search looks truncated.

### BibTeX citations

`surveyer run` resolves a BibTeX entry for every included paper and writes them
to `references.bib`. Each citation also appears in a `bibtex` column of the
`papers` sheet (and `papers.csv`), so you can copy a single citation directly
from the sheet.

Entries are fetched from authoritative sources rather than synthesized, in
this priority order:

| `bibtex_source` | Where it comes from |
|-----------------|---------------------|
| `dblp` | DBLP's curated entry (`api.dblp.org`) preferred |
| `doi` | CrossRef/DataCite via DOI content negotiation |
| `local` | Minimal `@misc` built from the record's own metadata |

`local` entries are a last resort for papers with neither a DBLP key nor a DOI.
They are highlighted red in the `.xlsx` so you can spot and hand-fix lower-quality citations. 
Fetched entries are cached under the `cache/` directory, so you can re run without extra requests.

### PRISMA flow diagram

The pipeline writes a PRISMA flow diagram to the run's output directory:

| File | Description |
|------|-------------|
| `prisma.svg` / `prisma.pdf` / `prisma.png` | Publication figure (requires Graphviz) |
| `prisma.mmd` | Mermaid source rendered natively by GitHub and most IDEs |

The image outputs require the Graphviz binary:

```bash
# macOS
brew install graphviz
# Debian/Ubuntu
apt-get install graphviz
```

Without the binary the run still writes `prisma.mmd` and `prisma.dot` (the raw
diagram source) and logs a warning.

## License

Released under the [MIT License](https://github.com/IsmailHatim/Surveyer/blob/main/LICENSE) © 2026 Ismail Hatim.
