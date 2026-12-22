"""Order records so the most promising papers come first."""

from __future__ import annotations

import math
import re
from collections import Counter

from surveyer.models import Record

_TOKEN = re.compile(r"[^\W\d_][\w-]{2,}")
_STOPWORDS = frozenset(
    "the and for that with this from are was were which these those has have had not "
    "can our their its into such than then also using use used based between both "
    "other more most over under while where when how what who paper papers survey "
    "review study studies approach approaches method methods propose proposed show "
    "results result new".split()
)
_K1, _B = 1.5, 0.75  # standard BM25 constants
_RRF = 60  # standard reciprocal-rank-fusion constant


def _tokens(text: str) -> list[str]:
    """Lowercased content words, with a trailing plural `s` removed."""
    words = (w for w in _TOKEN.findall(text.lower()) if w not in _STOPWORDS)
    return [
        w[:-1] if len(w) > 4 and w[-1] == "s" and w[-2] != "s" else w for w in words
    ]


def _bm25(docs: list[list[str]], query: set[str]) -> list[float]:
    """BM25 score of each tokenized document against the query terms."""
    counts = [Counter(t for t in doc if t in query) for doc in docs]
    df = Counter(t for c in counts for t in c)
    n = len(docs)
    avg = sum(map(len, docs)) / n or 1.0
    idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
    return [
        sum(
            idf[t] * f * (_K1 + 1) / (f + _K1 * (1 - _B + _B * len(doc) / avg))
            for t, f in c.items()
        )
        for doc, c in zip(docs, counts)
    ]


def _fuse(*signals: list[float]) -> list[float]:
    """Reciprocal rank fusion; a zero value contributes nothing to its signal."""
    fused = [0.0] * len(signals[0])
    for values in signals:
        distinct = sorted({v for v in values if v > 0}, reverse=True)
        rank = {v: i for i, v in enumerate(distinct, start=1)}
        for i, v in enumerate(values):
            if v > 0:
                fused[i] += 1 / (_RRF + rank[v])
    return fused


def rank_records(
    records: list[Record],
    survey_abstract: str = "",
    concepts: dict[str, list[str]] | None = None,
) -> list[Record]:
    """Sort records by likely relevance, best first.

    LLM scores decide when present. Everything else is ordered by text similarity
    to the survey (BM25) fused with how many snowball seeds link to the paper.
    Ties keep their input order, so ranking is deterministic.
    """
    if not records:
        return []
    synonyms = [s for syns in (concepts or {}).values() for s in syns]
    query = set(_tokens(" ".join([survey_abstract, *synonyms])))
    docs = [
        _tokens(" ".join([r.title, r.title, r.abstract or "", *r.keywords]))
        for r in records
    ]
    prior = _fuse(_bm25(docs, query), [float(r.seed_links or 0) for r in records])
    order = sorted(
        range(len(records)),
        key=lambda i: (
            -(s if (s := records[i].llm_score) is not None else -1.0),
            -prior[i],
        ),
    )
    return [records[i] for i in order]
