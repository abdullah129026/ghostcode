"""CLI entry point: main() output modes and error exit codes.

main() was the only untested path in ingest/cli.py — analyze() is covered
through test_graph.py, but no test ever ran the argument parsing, the
--symbols/--ghosts/--report branches, or the WalkError/OSError exits.
"""

import json
import os

from ingest import cli, schema

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
PY_APP = os.path.join(FIXTURES, "py_app")


def _run(capsys, argv, expect=0):
    # Exit 3 = ghosts found (CI contract, 2026-12-31); data-dump
    # modes and clean repos exit 0, bad input exits 2.
    assert cli.main(argv) == expect
    return json.loads(capsys.readouterr().out)


def test_main_prints_graph_json_by_default(capsys):
    payload = _run(capsys, [PY_APP])
    assert payload["schema"] == schema.SCHEMA_VERSION
    assert payload["nodes"]
    assert isinstance(payload["edges"], list)


def test_main_symbols_flag_prints_raw_records(capsys):
    payload = _run(capsys, [PY_APP, "--symbols"])
    assert payload["schema"] == schema.SCHEMA_VERSION
    assert payload["files"]
    assert all("path" in f for f in payload["files"])


def test_main_ghosts_flag_prints_ghost_report(capsys):
    payload = _run(capsys, [PY_APP, "--ghosts"], expect=3)
    assert payload["schema"] == schema.SCHEMA_VERSION
    assert [f["path"] for f in payload["files"]] == ["truly_dead.py"]


def test_main_report_flag_prints_full_report(capsys):
    payload = _run(capsys, [PY_APP, "--report"], expect=3)
    assert payload["schema"] == 2
    assert payload["summary"]["files"] > 0
    assert payload["summary"]["ghost_files"] == 1
    assert "graph" in payload and "cost_model" in payload
    assert "diff" not in payload  # no previous report given


def test_main_report_previous_flag_carries_diff(tmp_path, capsys):
    """--report --previous <report.json>: the printed report diffs
    against the previous run of the same repo."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text(
        'from live import run\n\nif __name__ == "__main__":\n    run()\n')
    (repo / "live.py").write_text("def run():\n    print('live')\n")
    (repo / "dead.py").write_text("VALUE = 42\n")
    before = _run(capsys, [str(repo), "--report"], expect=3)
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps(before))
    (repo / "dead.py").unlink()
    after = _run(capsys, [str(repo), "--report", "--previous", str(prev)])
    diff = after["diff"]
    assert [g["path"] for g in diff["resolved_ghosts"]] == ["dead.py"]
    assert diff["new_ghosts"] == []
    assert diff["risk_moves"] == []


def test_main_report_previous_unreadable_returns_2(tmp_path, capsys):
    assert cli.main([PY_APP, "--report", "--previous",
                     str(tmp_path / "nope.json")]) == 2
    assert "cannot read previous report" in capsys.readouterr().err


def test_main_returns_2_for_missing_repo(capsys):
    assert cli.main(["/definitely/not/a/repo"]) == 2
    assert "ghostcode: not a directory" in capsys.readouterr().err


def test_main_returns_2_when_repo_unreadable(monkeypatch, capsys):
    def boom(root):
        raise OSError("permission denied")

    monkeypatch.setattr(cli, "analyze", boom)
    assert cli.main([PY_APP]) == 2
    assert "ghostcode: cannot read repo" in capsys.readouterr().err
