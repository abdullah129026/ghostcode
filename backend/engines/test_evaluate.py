"""Golden evaluation harness tests (v2 item 4)."""

from engines.evaluate import (
    RESULTS_PATH,
    format_report,
    load_golden,
    run_golden,
    score,
    write_results,
)


def test_score_perfect_match():
    s = score(["a.py", "b.py::x"], ["b.py::x", "a.py"])
    assert s["precision"] == 1.0
    assert s["recall"] == 1.0
    assert s["true_positives"] == 2


def test_score_counts_false_positives_and_negatives():
    s = score(["a", "b", "c"], ["a", "b", "d"])
    assert s["precision"] == 2 / 3
    assert s["recall"] == 2 / 3
    assert s["false_positives"] == ["d"]
    assert s["false_negatives"] == ["c"]


def test_score_is_a_multiset():
    # Two ghosts sharing path and name: flagging one of two is half recall.
    s = score(["c.tsx::render", "c.tsx::render"], ["c.tsx::render"])
    assert s["precision"] == 1.0
    assert s["recall"] == 0.5
    assert s["false_negatives"] == ["c.tsx::render"]


def test_score_silent_analyzer_cannot_score_perfect():
    s = score(["a.py"], [])
    assert s["precision"] == 0.0
    assert s["recall"] == 0.0


def test_score_empty_repo_flagged_anyway():
    s = score([], ["a.py"])
    assert s["precision"] == 0.0
    assert s["recall"] == 0.0


def test_score_both_empty_is_perfect():
    s = score([], [])
    assert s["precision"] == 1.0
    assert s["recall"] == 1.0


def test_golden_manifest_covers_every_fixture_repo():
    import os
    fixtures = os.path.join(os.path.dirname(__file__), "..", "ingest", "fixtures")
    on_disk = {d for d in os.listdir(fixtures)
               if os.path.isdir(os.path.join(fixtures, d))}
    in_manifest = {r["name"] for r in load_golden()["repos"]}
    assert in_manifest == on_disk


def test_golden_run_is_perfect_on_the_pinned_set():
    report = run_golden()
    assert [r["name"] for r in report["repos"]] == [
        "py_app", "js_app", "py_receivers", "js_receivers", "js_framework",
        "js_monorepo"]
    for level in ("files", "symbols"):
        assert report["totals"][level]["precision"] == 1.0
        assert report["totals"][level]["recall"] == 1.0
    assert report["totals"]["files"]["true_positives"] == 2
    assert report["totals"]["symbols"]["true_positives"] == 29
    text = format_report(report)
    assert "TOTAL" in text and "precision 1.000" in text


def test_checked_in_results_match_a_fresh_run():
    # The results file is what release notes quote; if the analyzer
    # or the manifest moved, this fails until --write-results runs.
    import json
    with open(RESULTS_PATH, encoding="utf-8") as handle:
        checked_in = json.load(handle)
    assert checked_in == run_golden()


def test_write_results_round_trips(tmp_path):
    import json
    report = run_golden()
    path = write_results(report, str(tmp_path / "results.json"))
    with open(path, encoding="utf-8") as handle:
        assert json.load(handle) == report
