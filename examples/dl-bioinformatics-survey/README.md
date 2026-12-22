# Worked example — Deep Learning in Bioinformatics survey

**Target survey:** Li, Huang, Zhou et al. (2019), *Recent Advances of Deep
Learning in Bioinformatics and Computational Biology*.
([OpenAlex W2922701384](https://openalex.org/W2922701384))

This example reproduces the survey's literature search with Surveyer and measures
**retrieval recall**: of the papers the published survey cites, how many does
Surveyer's automated retrieval (multi-source search + citation snowballing)
surface?

## Retrieval recall (`survey.toml`)

| Stage | Gold references found | Recall |
|-------|----------------------|--------|
| Search only (OpenAlex + Semantic Scholar + PubMed) | 14 / 47 | 30% |
| **Search + snowball (this config)** | **39 / 47** | **83%** |
| Discovery-only (excluding the seed papers) | 36 / 44 | 82% |

> **Measured 2026-12-22**, with the survey itself listed in `exclude_papers` so its own
> reference list is never mined, and every reference of each seed followed.
> `prisma.png` and `results.csv` still show the earlier run (72%), which had neither.

- **Gold set:** the survey's 47 references that resolve to a DOI/title in OpenAlex
  (`gold.csv`), used as a proxy for "what a complete search should surface."
- **Retrieval recall** is measured over the full candidate pool the tool gathers
  (`papers.csv` ∪ `excluded.csv` = 27,302 records), *before* relevance screening —
  this is the comprehensiveness question.
- **Discovery-only** repeats the measurement after removing the must-cite seeds
  from the gold set, so the number reflects papers the tool genuinely *found*,
  not ones it was handed.

![PRISMA](prisma.png)

## What it did

Search across OpenAlex + Semantic Scholar + PubMed (6 concept queries), pinned 7
canonical must-cite papers, and ran **backward citation snowballing** from the
screened set + seeds. Concretely:

- **Search:** 2,475 identified → 1,681 after dedup → **1,050 kept** by the keyword
  gate (`concept_mode = "all"`: a paper must match *both* a deep-learning concept
  and a biology concept).
- **Snowball:** 1,057 seeds → 26,235 distinct references → after dedup and the same
  keyword gate, **1,048 new includes**.
- The candidate pool measured for recall is the full 27,302 records (kept ∪
  excluded); 39 of the survey's 47 references were in it.

Snowballing does the heavy lifting: search alone finds 30% of the gold set,
citation-chasing lifts that to **83%**.

### Must-cite seeds (disclosed)

The 7 seeds are independently-recognizable foundational deep-learning and
deep-learning-in-biology papers — the kind any researcher in the area knows
before starting, *not* cherry-picked from this survey's bibliography (only 3 of
them appear in the gold set, so the 82% discovery number is genuine retrieval,
not seed injection):

LeCun, Bengio & Hinton 2015 (*Deep learning*, Nature) · Krizhevsky et al.
(ImageNet / AlexNet) · Hochreiter & Schmidhuber 1997 (LSTM) · Alipanahi et al.
2015 (DeepBind) · Zhou & Troyanskaya 2015 (DeepSEA) · Xiong et al. 2015 (the
human splicing code, Science) · Angermueller et al. 2016 (*Deep learning for
computational biology*, Mol Syst Biol).

## Reproduce it

```bash
# 1. Fetch the gold reference list from OpenAlex
uv run python examples/_recall/gold.py --survey W2922701384 \
  --out examples/dl-bioinformatics-survey/gold.csv

# 2. Run the pipeline (a free OPENALEX_API_KEY is recommended for the snowball)
uv run surveyer run --config examples/dl-bioinformatics-survey/survey.toml

# 3. Measure retrieval recall over the full candidate pool
#    (papers.csv ∪ excluded.csv)
uv run python examples/_recall/recall.py \
  --found runs/dl-bioinformatics-survey/papers.csv runs/dl-bioinformatics-survey/excluded.csv \
  --gold examples/dl-bioinformatics-survey/gold.csv
```

`survey.toml` ships with the LLM filter **off**, so the run is free and
deterministic and the recall number is reproducible by anyone. Set
`[filter.llm].enabled = true` (OpenAI or local Ollama) to additionally screen the
retrieved set for relevance.

> **Note on the daily budget.** References are fetched 100 per call, so a full run
> takes a few hundred OpenAlex calls: within the keyless budget, and far below a
> free key's. If the budget does run out mid-snowball, the run keeps the candidates
> gathered so far; re-running with the warm cache completes it.

## Caveats

The gold set is the survey's OpenAlex `referenced_works` resolved to identifiable
papers (references whose OpenAlex id no longer resolves are excluded, since they
can't be matched). A reference list also contains background/methodology
citations that are not part of the surveyed corpus, so **retrieval recall here is
a conservative lower bound** on search quality, not a curated inclusion-recall.
Snowballing is backward-only and OpenAlex-only.
