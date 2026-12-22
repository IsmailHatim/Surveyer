# Worked example — Efficient Transformers survey

**Target survey:** Tay, Dehghani, Bahri & Metzler (2020/2022), *Efficient
Transformers: A Survey*. ([OpenAlex W3085139254](https://openalex.org/W3085139254))

This example reproduces the survey's literature search with Surveyer and measures
**retrieval recall**: of the papers the published survey cites, how many does
Surveyer's automated retrieval (multi-source search + citation snowballing)
surface?

## Retrieval recall (`survey.toml`)

| Stage | Gold references found | Recall |
|-------|----------------------|--------|
| Search only (OpenAlex + Semantic Scholar) | 30 / 85 | 35% |
| **Search + snowball (this config)** | **78 / 85** | **92%** |
| Discovery-only (excluding the seed papers) | 72 / 79 | 91% |

> **Measured 2026-12-22**, with the survey itself listed in `exclude_papers` so its own
> reference list is never mined, and every reference of each seed followed. DBLP was
> unreachable (anti-bot page), so this used the other sources only.
> `prisma.png` and `results.csv` still show the earlier run (67%), which had neither.

- **Gold set:** the survey's 85 references that resolve to a DOI/title in OpenAlex
  (`gold.csv`), used as a proxy for "what a complete search should surface."
- **Retrieval recall** is measured over the full candidate pool the tool gathers
  (`papers.csv` ∪ `excluded.csv` = 13,720 records), *before* relevance screening —
  this is the comprehensiveness question.
- **Discovery-only** repeats the measurement after removing the must-cite seeds
  from the gold set, so the number reflects papers the tool genuinely *found*,
  not ones it was handed.

![PRISMA](prisma.png)

## What it did

Search across OpenAlex + Semantic Scholar + DBLP (6 concept queries), pinned the
canonical must-cite seeds, and ran **backward citation snowballing** from the
screened set + seeds. Concretely:

- **Search:** 1,800 identified → 1,024 after dedup → **695 kept** by the keyword
  gate (`concept_mode = "all"`: a paper must match *both* a transformer/attention
  concept and an efficiency/long-sequence concept).
- **Snowball:** 705 seeds → 13,206 distinct references → after dedup and the same
  keyword gate, **760 new includes**.
- The candidate pool measured for recall is the full 13,720 records (kept ∪
  excluded); 78 of the survey's 85 references were in it.

Snowballing does the heavy lifting: search alone finds 35% of the gold set,
citation-chasing lifts that to **92%**.

### Must-cite seeds (disclosed)

The 10 seeds are independently-recognizable foundational transformer and
efficient-attention papers — the kind any researcher in the area knows before
starting, *not* cherry-picked from this survey's bibliography. Six of them are in the
gold set, which is why the discovery-only row leaves them out:

Vaswani et al. 2017 (*Attention Is All You Need*) · Devlin et al. 2018 (BERT) ·
Brown et al. 2020 (GPT-3) · Dai et al. 2019 (Transformer-XL) · Kitaev et al. 2020
(Reformer) · Wang et al. 2020 (Linformer) · Beltagy et al. 2020 (Longformer) ·
Choromanski et al. 2020 (Performer) · Child et al. 2019 (Sparse Transformers) ·
Peters et al. 2018 (ELMo).

Seeds are given as arXiv DOIs; all 10 resolved and were pinned.

## Reproduce it

```bash
# 1. Fetch the gold reference list from OpenAlex
uv run python examples/_recall/gold.py --survey W3085139254 \
  --out examples/efficient-transformers-survey/gold.csv

# 2. Run the pipeline (a free OPENALEX_API_KEY is recommended for the snowball)
uv run surveyer run --config examples/efficient-transformers-survey/survey.toml

# 3. Measure retrieval recall over the full candidate pool
#    (papers.csv ∪ excluded.csv)
uv run python examples/_recall/recall.py \
  --found runs/efficient-transformers-survey/papers.csv runs/efficient-transformers-survey/excluded.csv \
  --gold examples/efficient-transformers-survey/gold.csv
```

`survey.toml` ships with the LLM filter **off**, so the run is free and
deterministic and the recall number is reproducible by anyone. Set
`[filter.llm].enabled = true` (OpenAI or local Ollama) to additionally screen the
retrieved set for relevance.

> **Note on the daily quota.** The snowball makes tens of thousands of OpenAlex
> calls; a full run roughly exhausts OpenAlex's per-IP daily quota. If a call
> 429s mid-snowball the run degrades gracefully (keeps the candidates gathered so
> far) rather than crashing — so re-running the next day, with the on-disk cache
> warm, completes the citation search.

## Caveats

The gold set is the survey's OpenAlex `referenced_works` resolved to identifiable
papers (references whose OpenAlex id no longer resolves are excluded, since they
can't be matched). A reference list also contains background/methodology
citations that are not part of the surveyed corpus, so **retrieval recall here is
a conservative lower bound** on search quality, not a curated inclusion-recall.
Snowballing is backward-only and OpenAlex-only.
