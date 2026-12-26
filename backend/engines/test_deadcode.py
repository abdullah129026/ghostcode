"""Dead-code scorer tests: confidence, risk levels, and reasons.

The scorer's contract: every ghost gets a confidence, a LOW/MED/HIGH
risk, and human-readable reasons. Tests pin the base numbers and each
penalty using tiny synthetic repos run through the real pipeline.
"""

from engines import read_sources
from engines.deadcode import score_ghosts
from ingest.cli import analyze
from ingest.ghosts import detect_ghosts
from ingest.graph import add_resolved_edges, build_graph

MAIN = 'from live import run\n\nif __name__ == "__main__":\n    run()\n'
LIVE = "def run():\n    print('live')\n"
DEAD = "def gone():\n    return 1\n"


def _repo(tmp_path, extra=None):
    (tmp_path / "main.py").write_text(MAIN)
    (tmp_path / "live.py").write_text(LIVE)
    (tmp_path / "dead.py").write_text(DEAD)
    for rel, text in (extra or {}).items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    return records, graph, detect_ghosts(records, graph), read_sources(root, records)


def _file_ghost(scored, path):
    return next(g for g in scored if g["ghost_kind"] == "file"
                and g["path"] == path)


def test_clean_repo_file_ghost_is_low_risk(tmp_path):
    records, graph, ghosts, sources = _repo(tmp_path)
    scored = score_ghosts(ghosts, records, sources)
    file_ghost = _file_ghost(scored, "dead.py")
    assert file_ghost["ghost_kind"] == "file"
    assert file_ghost["confidence"] == 0.95
    assert file_ghost["risk"] == "LOW"
    assert file_ghost["reasons"][0] == "no incoming imports and not an entry point"
    assert any("deletes as one unit" in r for r in file_ghost["reasons"])


def test_clean_repo_symbol_ghost_scores_base(tmp_path):
    records, graph, ghosts, sources = _repo(tmp_path)
    scored = score_ghosts(ghosts, records, sources)
    sym = next(g for g in scored if g["ghost_kind"] == "symbol")
    assert sym["name"] == "gone"
    assert sym["confidence"] == 0.90
    assert sym["risk"] == "LOW"
    # Safest deletes come first: the whole file outranks the stray symbol.
    assert scored[0]["path"] == "dead.py"


def test_string_reference_dings_symbol_confidence(tmp_path):
    records, graph, ghosts, sources = _repo(
        tmp_path, {"main.py": MAIN + '\nhandler = "gone"\n'}
    )
    scored = score_ghosts(ghosts, records, sources)
    sym = next(g for g in scored if g["ghost_kind"] == "symbol")
    assert sym["confidence"] == 0.65
    assert sym["risk"] == "MED"
    assert any("string literal" in r for r in sym["reasons"])
    # The file ghost is unaffected: 'gone' is a symbol name, not a file name.
    assert _file_ghost(scored, "dead.py")["confidence"] == 0.95


def test_dynamic_dispatch_flags_repo(tmp_path):
    records, graph, ghosts, sources = _repo(
        tmp_path, {"live.py": LIVE + '\nmode = getattr(run, "x", None)\n'}
    )
    scored = score_ghosts(ghosts, records, sources)
    assert all("dynamic dispatch" in " ".join(g["reasons"]) for g in scored)
    file_ghost = next(g for g in scored if g["ghost_kind"] == "file")
    assert file_ghost["confidence"] == 0.80
    assert file_ghost["risk"] == "MED"


def test_wildcard_import_flags_repo(tmp_path):
    records, graph, ghosts, sources = _repo(
        tmp_path, {"live.py": "from dead import *\n" + LIVE}
    )
    scored = score_ghosts(ghosts, records, sources)
    assert all("wildcard" in " ".join(g["reasons"]) for g in scored)


def test_stacked_penalties_drop_symbol_to_high_risk(tmp_path):
    """All three hiding places at once (string reference, wildcard
    import, dynamic dispatch) must push a symbol ghost below the 0.60
    HIGH cutoff: 0.90 - 0.25 - 0.15 - 0.15 = 0.35. This pins the
    riskiest tier of the product's core output."""
    records, graph, ghosts, sources = _repo(
        tmp_path,
        {
            "main.py": MAIN + '\nhandler = "gone"\n',
            "live.py": LIVE + '\nmode = getattr(run, "x", None)\n',
            "wild.py": "from dead import *\n",
        },
    )
    scored = score_ghosts(ghosts, records, sources)
    sym = next(g for g in scored if g["ghost_kind"] == "symbol")
    assert sym["name"] == "gone"
    assert sym["confidence"] == 0.35
    assert sym["risk"] == "HIGH"
    reasons = " ".join(sym["reasons"])
    assert "string literal" in reasons
    assert "wildcard" in reasons
    assert "dynamic dispatch" in reasons


def test_quoted_identifier_variants_ding_confidence(tmp_path):
    """A ghost name inside a quoted dotted path or sentence still
    counts as a stringly-typed reference; a longer identifier that
    merely contains the name does not."""
    records, graph, ghosts, sources = _repo(
        tmp_path, {"main.py": MAIN + '\nhandler = "handlers.gone"\n'}
    )
    scored = score_ghosts(ghosts, records, sources)
    sym = next(g for g in scored if g["ghost_kind"] == "symbol")
    assert sym["confidence"] == 0.65

    records, graph, ghosts, sources = _repo(
        tmp_path, {"main.py": MAIN + '\nhandler = "goneaway"\n'}
    )
    scored = score_ghosts(ghosts, records, sources)
    sym = next(g for g in scored if g["ghost_kind"] == "symbol")
    assert sym["confidence"] == 0.90


def test_scoring_many_ghosts_over_large_repo_stays_cheap():
    """Django scale: thousands of symbol ghosts over megabytes of
    source. Quoted names are extracted once, so scoring is a set
    lookup per ghost, not a regex scan of the whole repo per ghost."""
    ghosts = {
        "files": [],
        "symbols": [
            {"path": "dead.py", "name": f"ghost_{i}",
             "reason": "no incoming calls or named imports"}
            for i in range(5000)
        ],
    }
    sources = {"big.py": b"x = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'\n" * 100000}
    scored = score_ghosts(ghosts, [], sources)
    assert len(scored) == 5000
    assert all(g["confidence"] == 0.90 for g in scored)
