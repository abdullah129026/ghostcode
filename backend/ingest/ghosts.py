"""Entry-point analysis and ghost detection.

A ghost is a node with no incoming edges after entry-point analysis:
nothing imports it, nothing calls it, and it is not a known entry point
(scripts, tests, package surface). The one-line reason on each ghost is
deliberate: Day 3's risk scoring needs something to show, not just a flag.

Entry rules (v1, app-oriented; tuned against real repos on Day 7):
- Python: `if __name__ == "__main__"` scripts, `__main__.py`,
  `__init__.py` (package surface), `conftest.py` (loaded by pytest),
  test files.
- JS/TS: test files, root-level index.* (the bundler-convention app
  entry), framework-convention files that are never imported by name:
  Next.js App Router special files (page/layout/route/loading/error/
  not-found/template/default/middleware), `*.config.*` tooling configs,
  and `*.d.ts` type declarations (consumed by the compiler).
- Any language: a file that defines nothing but calls things is run,
  not imported. Kept tight on purpose: a constants file with no calls
  stays flaggable.
- Framework-loaded convention dirs (Django and friends): files under
  `static/`, `locale/`, `migrations/`, `templatetags/`, and
  `management/commands/` are loaded by the framework/browser by path,
  never imported by name, so neither the file nor its symbols ghost.
- `tests.py` is a test entry point like `test_*.py` (test discovery
  loads it by name), and `backends/<name>/base.py` is loaded by the
  framework's backend loader when a settings string names the
  backend package.
- Django convention files inside a package: `apps.py` (AppConfig,
  loaded via INSTALLED_APPS), `admin.py` (autodiscovered), and
  `context_processors.py` (named in TEMPLATES settings) are loaded by
  the framework, never imported by user code. `signals.py` is NOT in
  the list: Django does not auto-load it, apps import it explicitly.
- Python `__all__` names are the module's public API: live even when
  no importer in the repo names them.
- Convention hooks the framework invokes by name: Django `Meta`
  inner classes, Angular `ng*` lifecycle methods, DRF
  `validate_<field>` / SerializerMethodField `get_<field>` hooks
  (gated on DRF evidence in the file), and decorated JS methods.
- Files named by tooling config (angular.json entries and
  fileReplacements, jest/vitest setupFiles, package.json jest
  setup, dotfile tool configs like `.prettierrc.js`) are entry
  points when the caller passes the checkout root.
"""

import json
import os
import re

from . import schema
from .graph import file_id
from .walk import SKIP_DIRS

_TEST_DIRNAMES = {"tests", "test", "__tests__"}
_JS_ROOT_ENTRIES = {"index.js", "index.jsx", "index.ts", "index.tsx"}

# Next.js App Router special files: the framework loads them by
# convention, so no import edge ever points at them.
_NEXT_SPECIAL_FILES = {"page", "layout", "route", "loading", "error",
                       "not-found", "template", "default", "middleware"}
_JS_EXTENSIONS = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts"}


def _is_framework_entry(base):
    """A JS/TS filename consumed by framework/tooling, never imported."""
    if base.endswith((".d.ts", ".d.mts", ".d.cts")):
        return True  # type declarations: consumed by the compiler
    name, dot, ext = base.rpartition(".")
    if not dot or ext not in _JS_EXTENSIONS:
        return False
    if name in _NEXT_SPECIAL_FILES:
        return True
    parts = name.split(".")
    return len(parts) >= 2 and parts[-1] == "config"  # next/vite/jest/...


# React class lifecycle methods: invoked by the framework, never
# called by name in user code (GhostCode v2 item 2, slice 1).
# `constructor` is already live by its own rule below.
_REACT_LIFECYCLE_METHODS = {
    "render", "getDerivedStateFromError", "getDerivedStateFromProps",
    "componentDidMount", "componentDidUpdate", "componentWillUnmount",
    "shouldComponentUpdate", "getSnapshotBeforeUpdate",
    "componentDidCatch", "UNSAFE_componentWillMount",
    "UNSAFE_componentWillReceiveProps", "UNSAFE_componentWillUpdate",
}
# Bases that unambiguously mark a React component class, as written
# in the `extends` clause.
_REACT_COMPONENT_BASES = {"React.Component", "React.PureComponent"}
# Bare bases that mark one only when the file imports from "react"
# (a `Component` from any other library is not a React component).
_REACT_BARE_BASES = {"Component", "PureComponent"}

# Next.js config methods: invoked by the framework on the exported
# config object, never called by name in user code (GhostCode v2 item
# 2, slice 2). Only the async hook forms are methods in the object
# literal; `webpack` / `generateBuildId` are usually arrow-function
# properties and are not recorded as defs at all.
_NEXT_CONFIG_METHODS = {"rewrites", "redirects", "headers"}


def _is_next_config_file(path):
    """True for next.config.<js|ts|mjs|cjs|mts|cts> at any depth."""
    base = _parts(path)[-1]
    name, dot, ext = base.rpartition(".")
    return bool(dot) and name == "next.config" and ext in _JS_EXTENSIONS


def _react_component_classes(records):
    """(path, class name) pairs that are React component classes."""
    components = set()
    for record in records:
        if record["language"] not in ("javascript", "typescript", "tsx"):
            continue
        imports_react = any(
            imp.get("module") == "react" for imp in record["imports"])
        for definition in record["defs"]:
            if definition["kind"] != "class":
                continue
            bases = definition.get("bases") or []
            if (any(b in _REACT_COMPONENT_BASES for b in bases)
                    or (imports_react
                        and any(b in _REACT_BARE_BASES for b in bases))):
                components.add((record["path"], definition["name"]))
    return components


def _parts(path):
    return path.replace(os.sep, "/").split("/")


def _is_test_file(path):
    parts = _parts(path)
    if any(part in _TEST_DIRNAMES for part in parts[:-1]):
        return True
    stem = parts[-1]
    return (stem == "tests.py" or stem.startswith("test_")
            or stem.endswith("_test.py")
            or ".test." in stem or ".spec." in stem)


# Dirs whose contents a framework loads by path convention, never by
# import name (Django: static assets served to the browser, locale
# catalogs, migrations run by the migrator, template tag libraries
# loaded by {% load %}, management commands run by manage.py).
_FRAMEWORK_DIRNAMES = {"static", "locale", "migrations", "templatetags"}


def _is_framework_loaded(path):
    parts = _parts(path)
    if any(part in _FRAMEWORK_DIRNAMES for part in parts[:-1]):
        return True
    if any(parts[i:i + 2] == ["management", "commands"]
           for i in range(len(parts) - 2)):
        return True
    # backends/<name>/base.py: the ENGINE/settings string names the
    # backend package, and the framework's loader imports base.py
    # inside it by convention (Django GIS/DB backends). The subdir
    # requirement keeps a stray backends/base.py flaggable.
    return (len(parts) >= 3 and parts[-1] == "base.py"
            and parts[-3] == "backends")


# Django files the framework loads by convention, never by import:
# apps.py (AppConfig via INSTALLED_APPS), admin.py (autodiscovery),
# context_processors.py (TEMPLATES settings). signals.py is excluded
# on purpose: Django does not auto-load it.
_CONVENTION_ENTRY_FILES = {"apps.py", "admin.py", "context_processors.py"}


def _is_convention_entry(path, known_paths):
    """True for a Django convention file inside a Python package.

    The package check (a sibling __init__.py among the records) keeps
    a stray top-level admin.py script flaggable: convention loading
    only happens for installed apps, which are packages.
    """
    parts = _parts(path)
    if parts[-1] not in _CONVENTION_ENTRY_FILES or len(parts) < 2:
        return False
    sibling_init = "/".join(parts[:-1] + ["__init__.py"])
    return sibling_init in known_paths


# Angular lifecycle hooks: the framework invokes these on component
# and directive classes, never called by name in user code. The exact
# set matters: an ng-prefixed helper is not a hook and stays flaggable.
_ANGULAR_LIFECYCLE_METHODS = {
    "ngOnChanges", "ngOnInit", "ngDoCheck", "ngAfterContentInit",
    "ngAfterContentChecked", "ngAfterViewInit", "ngAfterViewChecked",
    "ngOnDestroy",
}

# Dotfile tool configs loaded by the tool by name, never imported:
# .prettierrc.js, .eslintrc.cjs, .babelrc.js, and friends. The
# *.config.* form is already covered by _is_framework_entry.
_TOOL_RC_RE = re.compile(
    r"^\.(prettierrc|eslintrc|babelrc|stylelintrc|lintstagedrc|"
    r"commitlintrc|remarkrc|markdownlintrc)(\..+)?$")


def _is_tool_config(base):
    name, dot, ext = base.rpartition(".")
    return bool(_TOOL_RC_RE.match(base)) and (
        not dot or ext in _JS_EXTENSIONS or name in (
            ".prettierrc", ".eslintrc", ".babelrc"))


def _drf_evidence(record):
    """(uses_drf, uses_serializer_method_field) from imports and calls.

    The gate that keeps validate_*/get_* hooks honest: the same names
    in a plain Python file with no DRF in sight stay flaggable.
    """
    uses_drf = uses_smf = False
    for imp in record.get("imports", ()):
        module = imp.get("module") or ""
        if module == "rest_framework" or module.startswith(
                "rest_framework."):
            uses_drf = True
        if any(n.get("name") == "SerializerMethodField"
               for n in imp.get("names", ())):
            uses_smf = True
    for call in record.get("calls", ()):
        if call.get("name") == "SerializerMethodField":
            uses_smf = True
    return uses_drf, uses_smf


_MAX_CONFIG_BYTES = 1000000
_MAX_CONFIG_FILES = 100
_SOURCE_EXTS = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
                ".mts", ".cts")
_SETUP_FILES_RE = re.compile(
    r"setupFiles(?:AfterEnv|AfterEach)?\s*:\s*\[([^\]]*)\]", re.S)
_QUOTED_RE = re.compile(r"""['"]([^'"]+)['"]""")


def _config_named_entries(root, known_paths):
    """Entry paths named by tooling config inside the checkout.

    angular.json string values that name source files (browser,
    polyfills, fileReplacements replace/with), jest/vitest
    setupFiles in config files and package.json, resolved relative
    to the config's directory. Only paths that are real records
    count, so a config naming a missing file hides nothing. The
    scan is bounded like the walk: skip dirs, caps on count/size.
    """
    entries = set()
    if not root or not os.path.isdir(root):
        return entries
    seen_configs = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for filename in sorted(filenames):
            is_angular = filename == "angular.json"
            is_package = filename == "package.json"
            is_test_config = bool(re.match(
                r"(jest|vitest)\.config\.(js|cjs|mjs|ts|mts|cts)$",
                filename))
            if not (is_angular or is_package or is_test_config):
                continue
            seen_configs += 1
            if seen_configs > _MAX_CONFIG_FILES:
                return entries
            abspath = os.path.join(dirpath, filename)
            config_dir = os.path.relpath(dirpath, root)
            if config_dir == ".":
                config_dir = ""
            try:
                if os.path.getsize(abspath) > _MAX_CONFIG_BYTES:
                    continue
                with open(abspath, encoding="utf-8",
                          errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            named = []
            if is_angular:
                try:
                    named = _json_strings(json.loads(text))
                except ValueError:
                    named = []
            elif is_package:
                try:
                    jest = json.loads(text).get("jest") or {}
                except (ValueError, AttributeError):
                    jest = {}
                for key in ("setupFiles", "setupFilesAfterEnv",
                            "setupFilesAfterEach"):
                    value = jest.get(key) if isinstance(jest, dict) \
                        else None
                    if isinstance(value, list):
                        named.extend(v for v in value
                                     if isinstance(v, str))
            else:
                for block in _SETUP_FILES_RE.findall(text):
                    named.extend(_QUOTED_RE.findall(block))
            for name in named:
                for candidate in _config_candidates(config_dir, name):
                    if candidate in known_paths:
                        entries.add(candidate)
    return entries


def _json_strings(value):
    """Every string in a parsed JSON value, recursively."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for item in value for s in _json_strings(item)]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _json_strings(item)]
    return []


def _config_candidates(config_dir, name):
    """Repo-relative source paths a config string could name."""
    name = name.replace("<rootDir>/", "").replace("<rootDir>", ".")
    if not name.endswith(_SOURCE_EXTS):
        # A setup file may omit its extension; probe the JS set.
        if "/" not in name and "." in name.rsplit("/", 1)[-1]:
            return []
        return [_norm_config_path(config_dir, name + ext)
                for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")]
    return [_norm_config_path(config_dir, name)]


def _norm_config_path(config_dir, name):
    joined = os.path.normpath(os.path.join(config_dir, name))
    return joined.replace(os.sep, "/")


def entry_files(records, root=None):
    """Repo-relative paths that are program entry points, never ghosts."""
    entries = set()
    known_paths = {r["path"] for r in records}
    entries.update(_config_named_entries(root, known_paths))
    for record in records:
        path = record["path"]
        base = _parts(path)[-1]
        language = record["language"]
        if record.get("has_main_guard"):
            entries.add(path)
        elif base in ("__main__.py", "__init__.py", "conftest.py"):
            entries.add(path)
        elif _is_test_file(path):
            # The test runner invokes these; no static call edge exists.
            entries.add(path)
        elif _is_framework_loaded(path):
            # Loaded by path convention (migrations, templatetags,
            # management commands, static, locale); no import edge.
            entries.add(path)
        elif _is_convention_entry(path, known_paths):
            # Django convention file (apps/admin/context_processors)
            # inside a package: framework-loaded, no import edge.
            entries.add(path)
        elif language in ("javascript", "typescript", "tsx") and (
                (len(_parts(path)) == 1 and base in _JS_ROOT_ENTRIES)
                or _is_framework_entry(base) or _is_tool_config(base)):
            entries.add(path)
        elif not record["defs"] and record["calls"]:
            entries.add(path)
    return entries


def live_symbols(records, graph, root=None):
    """Symbol node ids that are live regardless of incoming edges."""
    index = graph.graph.get("symbol_index", {})
    by_path = {r["path"]: r for r in records}
    tests = {path for path in by_path if _is_test_file(path)}
    entries = entry_files(records, root)
    config_entries = _config_named_entries(root, set(by_path))
    react_components = _react_component_classes(records)
    live = set()
    for (path, _kind, name), ids in index.items():
        if name.startswith("__") and name.endswith("__") and len(name) > 4:
            # Dunders are invoked by the runtime, never called by name.
            live.update(ids)
        elif name == "constructor":
            # Invoked by `new`, never called by name.
            live.update(ids)
        elif (_kind == "method" and name in _REACT_LIFECYCLE_METHODS
              and any((graph.nodes[sid].get("file"),
                       graph.nodes[sid].get("parent")) in react_components
                      for sid in ids)):
            # React invokes these on component classes; no static call
            # edge ever points at them. Checked per node, because two
            # classes in one file can share a method name and only one
            # of them is a component. A `render` on a non-component
            # class stays flaggable.
            live.update(sid for sid in ids
                        if (graph.nodes[sid].get("file"),
                            graph.nodes[sid].get("parent"))
                        in react_components)
        elif (_kind == "method" and name in _NEXT_CONFIG_METHODS
              and _is_next_config_file(path)):
            # Next.js invokes these on the config object; no static
            # call edge ever points at them. The filename check keeps
            # the rule tight: a `rewrites` method anywhere else, and
            # any other method in the config, stay flaggable.
            live.update(ids)
        elif (_kind == "class" and name == "Meta"
              and by_path.get(path, {}).get("language") == "python"):
            # Django/DRF read the inner Meta class by convention;
            # nothing imports it. Per node: a top-level class named
            # Meta is not a convention and stays flaggable.
            live.update(sid for sid in ids
                        if graph.nodes[sid].get("parent"))
        elif (_kind == "method" and name in _ANGULAR_LIFECYCLE_METHODS
              and by_path.get(path, {}).get("language")
              in ("javascript", "typescript", "tsx")):
            # Angular invokes lifecycle hooks on components and
            # directives; no static call edge points at them. The
            # exact-name set and language check keep an ng-prefixed
            # helper, and a Python ngOnInit, flaggable.
            live.update(ids)
        elif (_kind == "method" and name.startswith("validate_")
              and _drf_evidence(by_path.get(path, {}))[0]):
            # DRF calls validate_<field> during serializer
            # validation. Gated on a rest_framework import in the
            # file: the same name in plain Python stays flaggable.
            live.update(ids)
        elif (_kind == "method" and name.startswith("get_")
              and _drf_evidence(by_path.get(path, {}))[1]):
            # SerializerMethodField reads get_<field> by convention.
            # Gated on SerializerMethodField evidence in the file, so
            # an ordinary get_* helper elsewhere stays flaggable.
            live.update(ids)
        elif path in tests:
            # Test functions are discovered by the runner, not called
            # in code; without this every test would be a ghost.
            live.update(ids)
        elif _is_framework_loaded(path):
            # Framework-loaded by path (migrations, templatetags,
            # management commands, static, locale): the framework
            # invokes these, no static call edge points at them.
            live.update(ids)
        elif _is_convention_entry(path, by_path):
            # Django convention file inside a package: the framework
            # loads and invokes these, no static call edge points at
            # them.
            live.update(ids)
        elif (by_path.get(path, {}).get("language") == "python"
              and name in by_path.get(path, {}).get("exports", ())):
            # __all__ is the module's declared public API; consumers
            # outside the repo import these by name. (Python exports
            # only ever come from __all__; JS exports stay flaggable
            # unused-export detection.)
            live.update(ids)
        elif any(graph.nodes[sid].get("decorated") for sid in ids):
            # A decorator is explicit framework/tooling registration
            # (@app.get, @pytest.fixture, @dataclass): the runtime invokes
            # or transforms the def, so no static call edge ever points
            # at it. Kept live on purpose; a missed ghost is a shrug.
            live.update(ids)
        elif path.endswith(".d.ts"):
            # Type declarations are erased at compile time; never dead
            # code in the P&L sense.
            live.update(ids)
        elif path in config_entries:
            # Named by tooling config (angular.json, jest setup):
            # the tool loads and runs this file; its symbols are
            # invoked by that loading, not by an import or call.
            live.update(ids)
        elif (path in entries
              and by_path.get(path, {}).get("default_export") == name):
            # Framework-invoked entry exports (Next.js pages/layouts):
            # the runner renders the default export, nothing imports it.
            live.update(ids)
    return live


def detect_ghosts(records, graph, root=None):
    """Return the versioned ghost report for a resolved graph.

    root, when given, is the checkout the records came from: tooling
    config inside it (angular.json, jest setup) names entry points
    no import ever points at.
    """
    entries = entry_files(records, root)
    live = live_symbols(records, graph, root)
    files, symbols = [], []
    for record in records:
        if record["path"] in entries:
            continue
        fid = file_id(record["path"])
        incoming = [d for _, _, d in graph.in_edges(fid, data=True)]
        if not any(d.get("type") == "imports_resolved" for d in incoming):
            files.append({
                "path": record["path"],
                "reason": "no incoming imports and not an entry point",
            })
    for node, attrs in graph.nodes(data=True):
        if attrs.get("kind") != "symbol" or node in live:
            continue
        incoming = [d for _, _, d in graph.in_edges(node, data=True)]
        if not any(d.get("type") in ("call", "uses") for d in incoming):
            symbols.append({
                "id": node,
                "path": attrs.get("file"),
                "kind": attrs.get("sym_kind"),
                "name": attrs.get("name"),
                "reason": "no incoming calls or named imports",
            })
    files.sort(key=lambda f: f["path"])
    symbols.sort(key=lambda s: (s["path"] or "", s["name"] or ""))
    return {"schema": schema.SCHEMA_VERSION, "files": files, "symbols": symbols}
