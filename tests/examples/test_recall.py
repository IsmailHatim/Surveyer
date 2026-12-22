import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "recall",
    Path(__file__).resolve().parents[2] / "examples" / "_recall" / "recall.py",
)
recall = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = recall  # required in Python 3.13: dataclass inspects sys.modules
_spec.loader.exec_module(recall)


def test_normalize_doi_strips_prefix_and_lowercases():
    assert recall.normalize_doi("https://doi.org/10.1/AbC") == "10.1/abc"
    assert recall.normalize_doi("  10.1/X  ") == "10.1/x"
    assert recall.normalize_doi("") is None
    assert recall.normalize_doi(None) is None


def test_compute_recall_exact_doi_match():
    gold = [recall.GoldRef("10.1/a", "Paper A"), recall.GoldRef("10.1/b", "Paper B")]
    found = [recall.Found("10.1/a", "Paper A")]
    r = recall.compute_recall(found, gold)
    assert r.gold_total == 2
    assert r.matched == 1
    assert abs(r.recall - 0.5) < 1e-9
    assert r.missed == ["10.1/b"]


def test_compute_recall_fuzzy_title_when_no_doi():
    gold = [recall.GoldRef(None, "Deep Learning for Federated Systems")]
    found = [recall.Found(None, "federated systems: deep learning")]
    r = recall.compute_recall(found, gold, threshold=80)
    assert r.matched == 1


def test_compute_recall_miss_reports_title_when_no_doi():
    gold = [recall.GoldRef(None, "Totally Unrelated Title")]
    found = [recall.Found("10.1/x", "Something Else Entirely")]
    r = recall.compute_recall(found, gold)
    assert r.matched == 0
    assert r.missed == ["Totally Unrelated Title"]


def test_load_found_reads_papers_csv(tmp_path):
    p = tmp_path / "papers.csv"
    p.write_text("title,authors,doi\nPaper A,Smith,10.1/A\n")
    rows = recall.load_found(p)
    assert rows == [recall.Found("10.1/a", "Paper A")]


def test_load_gold_reads_doi_title_csv(tmp_path):
    p = tmp_path / "gold.csv"
    p.write_text("doi,title\n10.1/A,Paper A\n,Untitled Ref\n")
    refs = recall.load_gold(p)
    assert refs == [recall.GoldRef("10.1/a", "Paper A"), recall.GoldRef(None, "Untitled Ref")]
