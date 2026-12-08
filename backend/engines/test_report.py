"""Report tests: the assembled JSON contract the dashboard will read."""

import json
from datetime import datetime

from engines import read_sources
from engines.report import REPORT_SCHEMA, build_report
from ingest.cli import analyze, main
from ingest.graph import add_resolved_edges, build_graph


def _write(tmp_path, rel, text):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _build(root, previous_report=None):
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    return build_report(records, graph, read_sources(root, records),
                        repo_label=root, previous_report=previous_report)


def _report(tmp_path, previous_report=None):
    _write(tmp_path, "main.py",
           'from live import run\n\nif __name__ == "__main__":\n    run()\n')
    _write(tmp_path, "live.py", "def run():\n    print('live')\n")
    _write(tmp_path, "dead.py", "def gone():\n    return 1\n")
    return _build(str(tmp_path), previous_report)


def test_report_contract(tmp_path):
    report = _report(tmp_path)
    assert report["schema"] == REPORT_SCHEMA
    datetime.fromisoformat(report["generated_at"])  # parses
    summary = report["summary"]
    assert summary["files"] == 3
    assert summary["ghost_files"] == 1
    assert summary["ghost_symbols"] == 1
    assert summary["ghost_loc"] == sum(g["loc"] for g in report["ghosts"])
    assert summary["annual_burn_usd"] == sum(
        g["annual_saving_usd"] for g in report["ghosts"])
    assert set(summary["debt"]) == {"circular_imports", "duplicate_groups",
                                    "huge_files"}
    for ghost in report["ghosts"]:
        assert {"confidence", "risk", "reasons", "loc",
                "annual_saving_usd"} <= set(ghost)
        assert ghost["risk"] in ("LOW", "MED", "HIGH")
        assert ghost["reasons"], "a risk flag with no reason is unactionable"
    assert report["cost_model"]["params"]["cost_per_loc"] == 0.50
    assert report["cost_model"]["llm_pricing"]["model"]
    json.dumps(report)  # the dashboard consumes this as JSON


def test_graph_export_contract(tmp_path):
    report = _report(tmp_path)
    graph = report["graph"]
    assert graph["truncated"] is False
    node_ids = {n["id"] for n in graph["nodes"]}
    assert len(graph["nodes"]) == 3
    for node in graph["nodes"]:
        assert {"id", "path", "loc", "ghost"} <= set(node)
    ghosts = {g["path"] for g in report["ghosts"] if g["ghost_kind"] == "file"}
    flagged = {n["path"] for n in graph["nodes"] if n["ghost"]}
    assert flagged == ghosts, "graph ghost flags must match the ghost list"
    for edge in graph["edges"]:
        assert edge["source"] in node_ids and edge["target"] in node_ids
        assert edge["source"] != edge["target"]


def test_graph_export_caps_large_repo(tmp_path):
    from engines.report import GRAPH_NODE_CAP, _export_graph

    for i in range(GRAPH_NODE_CAP + 50):
        _write(tmp_path, f"mod{i}.py", f"VALUE = {i}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    exported = _export_graph(graph, records, set())
    assert len(exported["nodes"]) == GRAPH_NODE_CAP
    assert exported["truncated"] is True


def test_cli_report_flag(tmp_path, capsys):
    _write(tmp_path, "main.py", 'if __name__ == "__main__":\n    print("hi")\n')
    assert main(["--report", str(tmp_path)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == REPORT_SCHEMA
    assert payload["summary"]["files"] == 1


def test_report_without_previous_has_no_diff(tmp_path):
    assert "diff" not in _report(tmp_path)


def test_report_diff_section_names_deleted_file(tmp_path):
    """The scope's done criterion at report level: analyzing the same
    repo twice with one file deleted in between produces a diff that
    names exactly that file as resolved and nothing else. dead.py
    holds a bare value, not a def, so it is a file ghost only and its
    deletion resolves nothing else."""
    _write(tmp_path, "main.py",
           'from live import run\n\nif __name__ == "__main__":\n    run()\n')
    _write(tmp_path, "live.py", "def run():\n    print('live')\n")
    _write(tmp_path, "dead.py", "VALUE = 42\n")
    before = _build(str(tmp_path))
    (tmp_path / "dead.py").unlink()
    after = _build(str(tmp_path), before)
    diff = after["diff"]
    assert diff is not None
    assert {(g["ghost_kind"], g["path"], g.get("name"))
            for g in diff["resolved_ghosts"]} == {
                ("file", "dead.py", None)}
    assert diff["new_ghosts"] == []
    assert diff["risk_moves"] == []
    assert diff["repo"] == before["repo"]
    assert diff["old_generated_at"] == before["generated_at"]


def test_report_diff_none_when_previous_schema_differs(tmp_path):
    before = _report(tmp_path)
    before["schema"] = REPORT_SCHEMA + 1
    after = _build(str(tmp_path), before)
    assert after["diff"] is None
