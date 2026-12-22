from __future__ import annotations

import pytest
from openpyxl import load_workbook
from typer.testing import CliRunner

from surveyer.cli import app
from surveyer.evaluate import (
    Screened,
    evaluate,
    load_labels,
    load_screened,
    wilson,
    write_sample,
)
from surveyer.export import export_results
from surveyer.models import Ledger, Record


def _paper(key, score, *, kept=None, unscreened=False):
    if kept is None:
        kept = score is None or score >= 0.5
    return Screened(
        key=key,
        title=key,
        abstract="",
        url="",
        score=score,
        kept=kept and not unscreened,
        unscreened=unscreened,
    )


def test_wilson_matches_reference_values():
    lo, hi = wilson(9, 10)
    assert (round(lo, 3), round(hi, 3)) == (0.596, 0.982)
    assert wilson(0, 0) == (0.0, 1.0)


def test_evaluate_suggests_the_highest_threshold_meeting_the_target():
    scores = {"a": 0.9, "b": 0.7, "c": 0.4, "d": 0.3, "e": 0.1}
    papers = [_paper(k, s) for k, s in scores.items()]
    labels = {"a": True, "b": False, "c": True, "d": False, "e": False, "gone": True}
    result = evaluate(papers, labels, target_recall=0.95)
    assert result.n_unmatched == 1
    assert (result.current.recall, result.current.precision) == (0.5, 0.5)
    assert result.threshold == 0.4
    assert result.suggested.recall == 1.0
    assert result.suggested.workload_saved == pytest.approx(0.4)


def test_papers_lost_to_the_stopping_rule_count_as_missed():
    papers = [_paper("a", 0.9), _paper("b", None, unscreened=True), _paper("c", None)]
    result = evaluate(papers, {"a": True, "b": True, "c": True})
    assert result.current.recall == pytest.approx(2 / 3)  # c failed: kept for review
    assert result.threshold is None


@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
def test_sample_then_evaluate_through_the_cli(tmp_path, fmt):
    kept = [
        Record(title=f"good {i}", doi=f"10.1/G{i}", llm_score=0.9)
        for i in range(3)
    ]
    for r in kept:
        r.screening_status = "include"
    dropped = [
        Record(title="bad", llm_score=0.2, screening_status="exclude"),
        Record(title="keyword drop", exclusion_reason="contains 'x'"),
    ]
    seed = Record(title="seed", screening_status="include")
    export_results([*kept, seed], dropped, Ledger(), tmp_path, fmt=fmt)
    assert len(load_screened(tmp_path)) == 4  # no seed, no keyword drop

    config = tmp_path / "c.toml"
    config.write_text(
        f'[project]\nname="t"\noutput_dir="{tmp_path}"\n'
        '[search]\nsources=["openalex"]\nqueries=[]\n'
    )
    runner = CliRunner()
    assert runner.invoke(app, ["sample", "-c", str(config)]).exit_code == 0
    path = tmp_path / "labels.xlsx"
    wb = load_workbook(path)
    ws = wb.active
    assert "score" not in [c.value for c in ws[1]]  # blind
    for row in ws.iter_rows(min_row=2):
        row[4].value = 1 if row[1].value.startswith("good") else 0
    wb.save(path)

    again = runner.invoke(app, ["sample", "-c", str(config)])
    assert again.exit_code == 1  # labels are never overwritten
    result = runner.invoke(app, ["evaluate", "-c", str(config)])
    assert result.exit_code == 0
    assert "4 labeled papers, 3 relevant" in result.output
    assert "This run: recall 100%" in result.output
    assert "Suggested threshold 0.9" in result.output


def test_bad_labels_are_reported(tmp_path):
    path = tmp_path / "labels.csv"
    path.write_text("key,label\na,maybe\n")
    with pytest.raises(ValueError, match="row 2"):
        load_labels(path)
    path.write_text("key,label\na,\n")
    with pytest.raises(ValueError, match="no filled-in"):
        load_labels(path)


def test_sample_treats_formula_like_titles_as_text(tmp_path):
    path = tmp_path / "s.xlsx"
    write_sample([_paper("=1+1", 0.5)], path, n=5)
    assert load_workbook(path).active["B2"].value == "=1+1"
