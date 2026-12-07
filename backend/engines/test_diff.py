"""Report diff tests (v2 item 3 slice 1): compare_reports names exactly
what moved between two analyses of the same repo."""

import pytest

from engines import read_sources
from engines.diff import compare_reports
from engines.report import build_report
from ingest.cli import analyze
from ingest.graph import add_resolved_edges, build_graph


def _write(tmp_path, rel, text):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _repo(tmp_path):
    """A repo with one dead file, one dead symbol, and one live path."""
    _write(tmp_path, "main.py",
           'from live import run\n\nif __name__ == "__main__":\n    run()\n')
    _write(tmp_path, "live.py",
           "def run():\n    print('live')\n\n\ndef unused():\n    return 1\n")
    _write(tmp_path, "dead.py", "VALUE = 42\n")
    return str(tmp_path)


def _report(root):
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    return build_report(records, graph, read_sources(root, records),
                        repo_label=root)


def _ghost_paths(diff, field):
    return {(g["ghost_kind"], g["path"], g.get("name"))
            for g in diff[field]}


def test_deleted_file_and_symbol_show_as_resolved_and_nothing_else(tmp_path):
    """The scope's done criterion at module level: analyzing the same
    repo twice with one file deleted in between names exactly that
    file as resolved and nothing else."""
    root = _repo(tmp_path)
    before = _report(root)
    assert _ghost_paths({"x": before["ghosts"]}, "x") == {
        ("file", "dead.py", None),
        ("symbol", "live.py", "unused"),
    }
    (tmp_path / "dead.py").unlink()
    after = _report(root)
    diff = compare_reports(before, after)
    assert _ghost_paths(diff, "resolved_ghosts") == {
        ("file", "dead.py", None)}
    assert diff["new_ghosts"] == []
    assert diff["risk_moves"] == []
    # The deleted file's burn and loc left with it.
    assert diff["annual_burn_usd_delta"] < 0
    assert diff["ghost_loc_delta"] < 0
    assert diff["annual_burn_usd_delta"] == round(
        after["summary"]["annual_burn_usd"]
        - before["summary"]["annual_burn_usd"], 2)


def test_diff_is_directional(tmp_path):
    """The same pair the other way round names the file as new."""
    root = _repo(tmp_path)
    before = _report(root)
    (tmp_path / "dead.py").unlink()
    after = _report(root)
    diff = compare_reports(after, before)
    assert _ghost_paths(diff, "new_ghosts") == {("file", "dead.py", None)}
    assert diff["resolved_ghosts"] == []
    assert diff["annual_burn_usd_delta"] > 0


def test_identical_reports_diff_to_nothing(tmp_path):
    root = _repo(tmp_path)
    report = _report(root)
    diff = compare_reports(report, report)
    assert diff["new_ghosts"] == []
    assert diff["resolved_ghosts"] == []
    assert diff["risk_moves"] == []
    assert diff["annual_burn_usd_delta"] == 0
    assert diff["ghost_loc_delta"] == 0


def test_risk_move_reported_without_new_or_resolved(tmp_path):
    """A ghost present in both reports whose tier changed is a move,
    not a new or resolved ghost. Built by hand: forcing a tier change
    through a real repo would mean gaming the scorer."""
    def _ghost(path, risk):
        return {"ghost_kind": "file", "path": path, "name": None,
                "risk": risk, "confidence": 0.9, "loc": 10,
                "annual_saving_usd": 5.0}

    def _report_for(ghosts, burn):
        return {"schema": 2, "repo": "r", "generated_at": "2026-01-01",
                "summary": {"annual_burn_usd": burn, "ghost_loc": 10},
                "ghosts": ghosts}

    old = _report_for([_ghost("a.py", "MED"), _ghost("b.py", "LOW")], 10.0)
    new = _report_for([_ghost("a.py", "LOW"), _ghost("b.py", "LOW")], 10.0)
    diff = compare_reports(old, new)
    assert diff["risk_moves"] == [{
        "ghost_kind": "file", "path": "a.py", "name": None,
        "old_risk": "MED", "new_risk": "LOW",
    }]
    assert diff["new_ghosts"] == []
    assert diff["resolved_ghosts"] == []


def test_diff_rejects_different_schemas(tmp_path):
    root = _repo(tmp_path)
    before = _report(root)
    after = dict(before, schema=before["schema"] + 1)
    with pytest.raises(ValueError, match="different schemas"):
        compare_reports(before, after)


def test_diff_rejects_different_repos(tmp_path):
    root = _repo(tmp_path)
    before = _report(root)
    after = dict(before, repo="someone-else/repo")
    with pytest.raises(ValueError, match="different repos"):
        compare_reports(before, after)
