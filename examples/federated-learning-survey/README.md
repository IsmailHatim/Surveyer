# Worked example — Federated Learning survey

**Target survey:** Yang, Liu, Chen & Tong (2019), *Federated Machine Learning:
Concept and Applications*, ACM TIST. ([OpenAlex W2949522309](https://openalex.org/W2949522309))

This example reproduces the survey's literature search with Surveyer and measures
**retrieval recall**: of the papers the published survey cites, how many does
Surveyer's automated retrieval (multi-source search + citation snowballing)
surface?

## Study A — retrieval recall (`survey.toml`)

| Stage | Gold references found | Recall |
|-------|----------------------|--------|
| Search only (OpenAlex + Semantic Scholar) | 16 / 71 | 23% |
| **Search + snowball (this config)** | **64 / 71** | **90%** |
| Discovery-only (excluding the seed papers) | 57 / 64 | 89% |

> **Measured 2026-12-22**, with the survey itself listed in `exclude_papers` so its own
> reference list is never mined, and every reference of each seed followed. DBLP was
> unreachable (anti-bot page), so this used the other sources only.
> `prisma.png` and `results.csv` still show the earlier run (86%), which had neither.

- **Gold set:** the survey's 71 references that resolve to a DOI/title in OpenAlex
  (`gold.csv`), used as a proxy for "what a complete search should surface."
- **Retrieval recall** is measured over the full candidate pool the tool gathers
  (`papers.csv` ∪ `excluded.csv`), *before* relevance screening — this is the
  comprehensiveness question.
- **Discovery-only** repeats the measurement after removing the must-cite seeds
  from the gold set, so the number reflects papers the tool genuinely *found*,
  not ones it was handed.

![PRISMA](prisma.png)

## What it did

Search across OpenAlex + Semantic Scholar + DBLP (7 concept queries), pinned 10
canonical must-cite papers, and ran **backward citation snowballing** from the
screened set + seeds (240 seeds → 3,908 distinct references). The candidate pool
was 4,773 records; 64 of the survey's 71 references were in it.

### Must-cite seeds (disclosed)

The 10 seeds are independently-recognizable foundational federated-learning
papers — the kind any researcher in the area knows before starting, *not* cherry-picked
from this survey's bibliography. Seven of them are in the gold set, which is why the
discovery-only row leaves them out:

McMahan et al. 2017 (FedAvg) · Konečný et al. 2016 (×2) · Bonawitz et al. 2017
(secure aggregation) · Shokri & Shmatikov 2015 · Abadi et al. 2016 (DP-SGD) ·
McMahan et al. 2018 (DP language models) · Smith et al. 2017 (federated
multi-task) · Geyer et al. 2017 (DP federated) · Hard et al. 2018 (mobile keyboard).

## Reproduce it

```bash
# 1. Fetch the gold reference list from OpenAlex
uv run python examples/_recall/gold.py --survey W2949522309 \
  --out examples/federated-learning-survey/gold.csv

# 2. Run the pipeline (a free OPENALEX_API_KEY is recommended for the snowball)
uv run surveyer run --config examples/federated-learning-survey/survey.toml

# 3. Measure retrieval recall over the full candidate pool
uv run python examples/_recall/recall.py \
  --found runs/federated-learning-survey/papers.csv runs/federated-learning-survey/excluded.csv \
   --gold examples/federated-learning-survey/gold.csv
```

`survey.toml` ships with the LLM filter **off**, so the run is free and
deterministic and the recall number is reproducible by anyone. Set
`[filter.llm].enabled = true` (OpenAI or local Ollama) to additionally screen
the retrieved set for relevance — see "On the LLM screen" below.

## Two studies: retrieval vs. screening

This example ships two runs that answer two different questions. **Study A**
(`survey.toml`, above) is the comprehensiveness benchmark — does the search
*surface* the literature. **Study B** (`survey-screened.toml`) turns the LLM
relevance screen on to show how much manual screening it saves.

### Study B — LLM screening (`survey-screened.toml`)

Search retrieved 1,981 candidates. Screened against the survey abstract with
`gpt-4o-mini` (threshold 0.6):

| | Count |
|---|---|
| Search candidates (to screen) | 1,981 |
| **LLM-kept** (your manual-review pile) | **1,181** + 139 borderline |
| LLM auto-rejected as off-topic | ~800 (~40%) |
| Relevant (gold) papers the LLM **retained** | **91%** (20/22 of those retrieved) |

![PRISMA (screened)](prisma-screened.png)

So the screen cuts the pile you read by hand by ~40% while keeping ~9 of every
10 relevant papers it sees — the manual screening step gets meaningfully faster,
not replaced. (The reduction is *modest here because the federated-learning
queries are already precise*; the LLM screen filters far more aggressively on
noisy input — broad queries, or the tangential crypto/optimization references
that snowballing pulls in. Reproduce with `[filter.llm].enabled = true`, OpenAI
or local Ollama.)

### Why "recall after screening" is the wrong headline

A survey cites a lot of tangential background (optimization, cryptography,
generic deep learning) that a strict relevance judge *correctly* drops. So recall
measured *after* the screen is lower by design and is **not** a comprehensiveness
metric — that's why Study A reports retrieval recall *before* screening. The screen
trades recall for precision and reviewer effort; that is its job.

> Note: Study B is search-only (snowball disabled) because it was generated while
> OpenAlex's daily quota was exhausted. A full run combines Study A's snowball with
> Study B's screening.

## Caveats

The gold set is the survey's OpenAlex `referenced_works` resolved to identifiable
papers (references whose OpenAlex id no longer resolves are excluded, since they
can't be matched). A reference list also contains background/methodology citations
that are not part of the surveyed corpus, so **retrieval recall here is a
conservative lower bound** on search quality, not a curated inclusion-recall.
Snowballing is backward-only and OpenAlex-only.
