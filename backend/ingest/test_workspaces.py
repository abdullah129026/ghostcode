"""Workspace detection (v2 item 6, slice 1): packages, not resolution.

Detection only: these tests pin which package roots a checkout layout
declares. Import resolution per package is the next slice, so nothing
here asserts ghost verdicts.
"""

import json

from ingest.cli import main
from ingest.workspaces import detect_workspaces


def _pkg(root, rel, data):
    """Write a package.json at root/rel; data is a dict or raw text."""
    path = root / rel
    path.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (path / "package.json").write_text(text)


def test_workspaces_array_form(tmp_path):
    _pkg(tmp_path, ".", {"name": "root",
                         "workspaces": ["packages/core", "apps/web"]})
    _pkg(tmp_path, "packages/core", {"name": "@acme/core"})
    _pkg(tmp_path, "apps/web", {"name": "web"})
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "web", "path": "apps/web"},
        {"name": "@acme/core", "path": "packages/core"},
    ]


def test_workspaces_object_form(tmp_path):
    _pkg(tmp_path, ".", {"name": "root",
                         "workspaces": {"packages": ["libs/*"],
                                        "nohoist": ["react"]}})
    _pkg(tmp_path, "libs/util", {"name": "util"})
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "util", "path": "libs/util"},
    ]


def test_glob_expansion_skips_non_packages_and_dedupes(tmp_path):
    _pkg(tmp_path, ".", {"workspaces": ["packages/*", "packages/core"]})
    _pkg(tmp_path, "packages/core", {"name": "core"})
    _pkg(tmp_path, "packages/api", {"name": "api"})
    (tmp_path / "packages" / "docs").mkdir(parents=True)  # no package.json
    (tmp_path / "packages" / "README.md").write_text("hi\n")
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "api", "path": "packages/api"},
        {"name": "core", "path": "packages/core"},
    ]


def test_negation_pattern_excludes_package(tmp_path):
    _pkg(tmp_path, ".", {"workspaces": ["packages/*",
                                        "!packages/experimental"]})
    _pkg(tmp_path, "packages/core", {"name": "core"})
    _pkg(tmp_path, "packages/experimental", {"name": "experimental"})
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "core", "path": "packages/core"},
    ]


def test_multiple_top_level_packages_without_declaration(tmp_path):
    _pkg(tmp_path, "frontend", {"name": "frontend"})
    _pkg(tmp_path, "backend", {"name": "backend"})
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "backend", "path": "backend"},
        {"name": "frontend", "path": "frontend"},
    ]


def test_no_workspace_repo_is_unchanged(tmp_path):
    (tmp_path / "main.py").write_text("x = 1\n")
    assert detect_workspaces(str(tmp_path)) == []
    # A plain single-package repo and a lone nested package are not
    # monorepo layouts.
    _pkg(tmp_path, ".", {"name": "solo"})
    _pkg(tmp_path, "frontend", {"name": "frontend"})
    assert detect_workspaces(str(tmp_path)) == []


def test_malformed_package_json_is_tolerated(tmp_path):
    # Malformed root: no declaration, so the top-level scan still runs.
    _pkg(tmp_path, ".", "{not json")
    _pkg(tmp_path, "a", {"name": "a"})
    _pkg(tmp_path, "b", "{also not json")
    assert detect_workspaces(str(tmp_path)) == [
        {"name": "a", "path": "a"},
        {"name": None, "path": "b"},  # dir counts, name unknown
    ]


def test_malformed_member_and_wrong_shapes(tmp_path):
    _pkg(tmp_path, ".", {"workspaces": ["packages/*", 42, None]})
    _pkg(tmp_path, "packages/broken", "[1, 2")
    _pkg(tmp_path, "packages/nameless", {"version": "1.0.0"})
    assert detect_workspaces(str(tmp_path)) == [
        {"name": None, "path": "packages/broken"},
        {"name": None, "path": "packages/nameless"},
    ]
    # A workspaces field of the wrong shape is no declaration at all.
    _pkg(tmp_path, ".", {"workspaces": "packages/*"})
    assert detect_workspaces(str(tmp_path)) == []


def test_patterns_cannot_escape_the_checkout(tmp_path):
    outside = tmp_path / "outside-pkg"  # sibling of the repo checkout
    _pkg(outside, ".", {"name": "outside"})
    repo = tmp_path / "repo"
    _pkg(repo, ".", {"workspaces": ["../*", "packages/*"]})
    _pkg(repo, "packages/core", {"name": "core"})
    assert detect_workspaces(str(repo)) == [
        {"name": "core", "path": "packages/core"},
    ]


def test_report_carries_detected_workspaces(tmp_path, capsys):
    """End to end through the CLI: the report names the packages, and
    a plain repo's report carries an empty list, not a missing key."""
    _pkg(tmp_path, ".", {"workspaces": ["packages/*"]})
    _pkg(tmp_path, "packages/core", {"name": "core"})
    (tmp_path / "packages" / "core" / "index.js").write_text(
        "export const x = 1;\n")
    # Exit 3: the unimported workspace index.js is a ghost file.
    assert main(["--report", str(tmp_path)]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["workspaces"] == [{"name": "core",
                                       "path": "packages/core"}]

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "main.py").write_text("x = 1\n")
    assert main(["--report", str(plain)]) == 3  # lone main.py ghosts
    payload = json.loads(capsys.readouterr().out)
    assert payload["workspaces"] == []
