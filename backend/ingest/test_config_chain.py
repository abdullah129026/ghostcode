"""P0 adoption layer + chain-dead tier (Vulture comparison, 2026-12-31).

Suppression comments, [tool.ghostcode] config, CLI exit codes and
--min-confidence, and symbols only reachable from dead code.
"""

import json

import pytest

from ingest import cli
from ingest.config import ConfigError, load_config
from ingest.ghosts import detect_ghosts
from ingest.graph import add_resolved_edges, build_graph


def _repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return repo


def _ghosts(repo, config=None):
    records = cli.analyze(str(repo))
    graph = build_graph(records)
    add_resolved_edges(graph, records, str(repo))
    return detect_ghosts(records, graph, root=str(repo), config=config)


MAIN = 'from live import run\n\nif __name__ == "__main__":\n    run()\n'
LIVE = "def run():\n    return 1\n"


def test_suppression_comment_hides_symbol_and_file(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": MAIN, "live.py": LIVE,
        "dead.py": "# ghostcode: ignore\ndef gone():\n    return 1\n",
        "kept.py": "\n" * 6 + "def kept():  # ghostcode: ignore\n"
                   "    return 2\n",
    })
    report = _ghosts(repo)
    assert [f["path"] for f in report["files"]] == ["kept.py"]
    assert report["symbols"] == []


def test_config_exclude_and_ignore_names(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": MAIN, "live.py": LIVE,
        "vendor/old.py": "def old():\n    return 1\n",
        "dead.py": "def legacy_thing():\n    return 1\n\n\n"
                   "def other():\n    return 2\n",
    })
    report = _ghosts(repo, config={
        "exclude": ["vendor/*"], "ignore_names": ["legacy_*"]})
    assert [f["path"] for f in report["files"]] == ["dead.py"]
    assert [s["name"] for s in report["symbols"]] == ["other"]


def test_load_config_reads_tool_ghostcode(tmp_path):
    repo = _repo(tmp_path, {"pyproject.toml":
        '[tool.ghostcode]\nexclude = ["vendor/*"]\n'
        'ignore_names = ["legacy_*"]\nmin_confidence = 0.9\n'})
    assert load_config(str(repo)) == {
        "exclude": ["vendor/*"], "ignore_names": ["legacy_*"],
        "min_confidence": 0.9}


def test_load_config_missing_file_is_empty(tmp_path):
    assert load_config(str(tmp_path)) == {}


def test_load_config_unknown_key_is_error(tmp_path):
    repo = _repo(tmp_path, {"pyproject.toml":
                            "[tool.ghostcode]\nexlcude = []\n"})
    with pytest.raises(ConfigError):
        load_config(str(repo))


def test_load_config_bad_type_is_error(tmp_path):
    repo = _repo(tmp_path, {"pyproject.toml":
                            '[tool.ghostcode]\nexclude = "vendor"\n'})
    with pytest.raises(ConfigError):
        load_config(str(repo))


def test_chain_dead_symbol_only_called_from_dead_code(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": MAIN, "live.py": LIVE,
        "dead_a.py": "from dead_b import helper\n\n\n"
                     "def forgotten():\n    return helper()\n",
        "dead_b.py": "def helper():\n    return 1\n",
    })
    report = _ghosts(repo)
    assert [s["name"] for s in report["symbols"]] == ["forgotten"]
    chain = report["chain_dead"]
    assert [(c["path"], c["name"]) for c in chain] == [
        ("dead_b.py", "helper")]
    assert "dead_a.py" in chain[0]["reason"]


def test_chain_dead_not_flagged_when_live_caller_exists(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": 'from live import run\nfrom dead_b import helper\n\n'
                   'if __name__ == "__main__":\n    run()\n    helper()\n',
        "live.py": LIVE,
        "dead_a.py": "from dead_b import helper\n\n\n"
                     "def forgotten():\n    return helper()\n",
        "dead_b.py": "def helper():\n    return 1\n",
    })
    assert _ghosts(repo)["chain_dead"] == []


APP = ("def leaf():\n    return 1\n\n\n"
       "def middle():\n    return leaf()\n\n\n"
       "def run():\n    return 2\n")
APP_MAIN = ('from app import run\n\nif __name__ == "__main__":\n'
            "    run()\n")


def test_chain_dead_same_file_only_called_from_dead_symbol(tmp_path):
    repo = _repo(tmp_path, {"main.py": APP_MAIN, "app.py": APP})
    report = _ghosts(repo)
    assert [s["name"] for s in report["symbols"]] == ["middle"]
    chain = report["chain_dead"]
    assert [(c["path"], c["name"]) for c in chain] == [("app.py", "leaf")]
    assert "middle" in chain[0]["reason"]


def test_chain_dead_same_file_live_caller_blocks(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": APP_MAIN,
        "app.py": APP.replace("def run():\n    return 2\n",
                              "def run():\n    return leaf()\n"),
    })
    assert _ghosts(repo)["chain_dead"] == []


def test_chain_dead_same_file_module_level_call_blocks(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": APP_MAIN, "app.py": APP + "\nleaf()\n"})
    assert _ghosts(repo)["chain_dead"] == []


def test_chain_dead_same_file_transitive(tmp_path):
    repo = _repo(tmp_path, {
        "main.py": APP_MAIN,
        "app.py": "def leaf():\n    return 1\n\n\n"
                  "def inner():\n    return leaf()\n\n\n"
                  "def middle():\n    return inner()\n\n\n"
                  "def run():\n    return 2\n",
    })
    report = _ghosts(repo)
    assert [s["name"] for s in report["symbols"]] == ["middle"]
    assert [c["name"] for c in report["chain_dead"]] == ["inner", "leaf"]


def test_cli_ghosts_exit_3_and_clean_exit_0(tmp_path, capsys):
    dirty = _repo(tmp_path, {"main.py": MAIN, "live.py": LIVE,
                             "dead.py": "def gone():\n    return 1\n"})
    assert cli.main([str(dirty), "--ghosts"]) == 3
    json.loads(capsys.readouterr().out)
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "main.py").write_text(MAIN)
    (clean / "live.py").write_text(LIVE)
    assert cli.main([str(clean), "--ghosts"]) == 0


def test_cli_bad_config_exit_2(tmp_path, capsys):
    repo = _repo(tmp_path, {
        "main.py": MAIN, "live.py": LIVE,
        "pyproject.toml": "[tool.ghostcode]\nnope = 1\n"})
    assert cli.main([str(repo), "--ghosts"]) == 2
    assert "ghostcode:" in capsys.readouterr().err


def test_cli_config_and_flags_apply(tmp_path, capsys):
    repo = _repo(tmp_path, {
        "main.py": MAIN, "live.py": LIVE,
        "dead.py": "def gone():\n    return 1\n",
        "pyproject.toml": '[tool.ghostcode]\nexclude = ["dead.py"]\n'})
    assert cli.main([str(repo), "--ghosts"]) == 0
    capsys.readouterr()
    assert cli.main([str(repo), "--ghosts", "--ignore-name", "gone"]) == 0


def test_cli_report_min_confidence_filters_and_exit(tmp_path, capsys):
    repo = _repo(tmp_path, {"main.py": MAIN, "live.py": LIVE,
                            "dead.py": "def gone():\n    return 1\n"})
    # File ghost scores 0.95, symbol 0.90: threshold 0.99 hides both.
    assert cli.main([str(repo), "--report",
                     "--min-confidence", "0.99"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ghosts"] == []
    assert cli.main([str(repo), "--report",
                     "--min-confidence", "0.5"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["ghosts"]
    assert "chain_dead" in payload
