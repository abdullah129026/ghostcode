"""Workspace (monorepo) detection: which packages live in a checkout.

GhostCode v2 item 6: detection (slice 1) plus the name-to-package map
resolution uses (slice 2), so a bare import of a workspace package by
name resolves inside that package instead of staying external. The
report carries the detected list so the layout is visible.

Two layouts are read:
- a root package.json "workspaces" field, array form or
  {"packages": [...]} object form, entries literal dirs or simple
  globs ("packages/*"); "!" entries exclude (yarn).
- no usable workspaces field: two or more top-level directories each
  carrying their own package.json.

A malformed package.json never fails analysis: it contributes no name
and no workspace list. Patterns that escape the checkout are ignored,
so a hostile repo cannot point detection outside its own tree.
"""

import fnmatch
import glob
import json
import os

from . import schema
from .walk import SKIP_DIRS

# Same order as walk's per-file cap: a package.json past this is not
# metadata worth parsing, and the read stays bounded on hostile repos.
_MAX_PACKAGE_JSON_BYTES = 1000000


def _read_package_json(dirpath):
    """Parsed package.json dict for a dir, or None when absent/unusable."""
    path = os.path.join(dirpath, "package.json")
    try:
        if os.path.getsize(path) > _MAX_PACKAGE_JSON_BYTES:
            return None
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _declared_patterns(root):
    """Workspace patterns from the root package.json, or None.

    None means no usable declaration (absent, malformed, or wrong
    shape) and the caller falls back to the top-level scan. A declared
    but empty list is respected as-is: no packages, no fallback.
    """
    data = _read_package_json(root)
    if data is None:
        return None
    field = data.get("workspaces")
    if isinstance(field, dict):
        field = field.get("packages")
    if not isinstance(field, list):
        return None
    return [p for p in field if isinstance(p, str) and p.strip()]


def _expand(root, patterns):
    """Repo-relative package dirs the declared patterns point at.

    Only directories carrying their own package.json count: a glob
    that matches a plain folder (docs/, fixtures/) names no package.
    """
    includes = [p for p in patterns if not p.startswith("!")]
    excludes = [os.path.normpath(p[1:]) for p in patterns
                if p.startswith("!")]
    found = set()
    for pattern in includes:
        for match in glob.glob(pattern, root_dir=root):
            rel = os.path.normpath(match)
            if rel == "." or os.path.isabs(rel):
                continue
            if any(part in SKIP_DIRS for part in rel.split(os.sep)):
                continue
            if any(fnmatch.fnmatch(rel, ex) for ex in excludes):
                continue
            # The match must stay inside the checkout: a "../" pattern
            # or a symlinked dir must not pull in packages outside it.
            real = os.path.realpath(os.path.join(root, rel))
            if real == root or os.path.commonpath([real, root]) != root:
                continue
            if os.path.isfile(os.path.join(root, rel, "package.json")):
                found.add(rel)
    return sorted(found)


def _top_level_packages(root):
    """Top-level dirs with their own package.json, when there are 2+.

    One nested package (a lone frontend/) is a nested root, not a
    monorepo layout, and stays undetected until resolution needs it.
    """
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    found = [e for e in entries if e not in SKIP_DIRS
             and os.path.isfile(os.path.join(root, e, "package.json"))]
    return found if len(found) >= 2 else []


def detect_workspaces(root):
    """Packages inside a checkout: [{"name": ..., "path": ...}].

    Sorted by repo-relative path. "name" is the package.json name, or
    None when that file is malformed or nameless; the directory still
    counts as a package root either way. A repo with no workspace
    layout returns [].
    """
    root = os.path.realpath(root)
    if not os.path.isdir(root):
        return []
    patterns = _declared_patterns(root)
    if patterns is not None:
        rel_paths = _expand(root, patterns)
    else:
        rel_paths = _top_level_packages(root)
    records = []
    for rel in rel_paths:
        data = _read_package_json(os.path.join(root, rel))
        name = data.get("name") if data else None
        records.append(schema.workspace_record(
            name if isinstance(name, str) and name else None,
            rel.replace(os.sep, "/"),
        ))
    return records


def _entry_candidates(data):
    """Entry paths a package.json declares, best first, repo-safe.

    exports["."] (string, or the import/module/default/require
    condition), then main, then module. Absolute paths and paths that
    escape the package are dropped: a hostile package.json must not
    point resolution outside its own tree.
    """
    raw = []
    exports = data.get("exports") if data else None
    if isinstance(exports, dict):
        dot = exports.get(".")
        if isinstance(dot, str):
            raw.append(dot)
        elif isinstance(dot, dict):
            for key in ("import", "module", "default", "require"):
                if isinstance(dot.get(key), str):
                    raw.append(dot[key])
                    break
    elif isinstance(exports, str):
        raw.append(exports)
    for key in ("main", "module"):
        if data and isinstance(data.get(key), str):
            raw.append(data[key])
    out = []
    for entry in raw:
        rel = os.path.normpath(entry)
        if os.path.isabs(rel) or rel == ".." or rel.startswith(".." + os.sep):
            continue
        rel = rel.replace(os.sep, "/")
        if rel not in out:
            out.append(rel)
    return out


def workspace_map(root):
    """{package name: [{"path": ..., "entry": [...]}, ...]} for resolution.

    Only named packages can be imported by name. Duplicate names keep
    every candidate: ambiguous resolution keeps nodes live, per the
    resolver's rule of thumb.
    """
    out = {}
    for record in detect_workspaces(root):
        if not record["name"]:
            continue
        data = _read_package_json(os.path.join(root, record["path"]))
        out.setdefault(record["name"], []).append({
            "path": record["path"],
            "entry": _entry_candidates(data),
        })
    return out
