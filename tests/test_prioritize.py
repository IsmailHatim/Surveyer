from __future__ import annotations

from surveyer.models import Record
from surveyer.prioritize import rank_records


def test_text_similarity_orders_unscored_records():
    recs = [
        Record(title="Cooking pasta"),
        Record(title="Graphs", abstract="missing modality in graphs"),
        Record(title="Graph theory basics"),
    ]
    ranked = rank_records(recs, "Graph learning with missing modality")
    assert [r.title for r in ranked] == [
        "Graphs",
        "Graph theory basics",
        "Cooking pasta",
    ]


def test_seed_links_lift_a_paper_and_scores_win():
    a, b = Record(title="a"), Record(title="b", seed_links=9)
    assert rank_records([a, b]) == [b, a]
    a.llm_score = 0.2
    assert rank_records([b, a]) == [a, b]


def test_no_signal_keeps_input_order():
    recs = [Record(title=t) for t in ("b", "a", "")]
    assert rank_records(recs) == recs
    assert rank_records([]) == []
