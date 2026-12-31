"""Day 2 graph tests: resolution, entry points, and ghost detection.

The fixture repos under fixtures/ are the money test: hand-built apps
with KNOWN ghost sets. Exact assertions, no maybes. See fixtures/README.md
for the rules each fixture pins down.
"""

import os

from ingest import schema
from ingest.cli import analyze
from ingest.ghosts import detect_ghosts, entry_files, live_symbols
from ingest.graph import add_resolved_edges, build_graph
from ingest.resolve import call_edges, import_edges, resolve_module, use_edges

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _norm_path(path):
    return path.replace(os.sep, "/")


def _fixture_ghosts(name):
    root = os.path.join(FIXTURES, name)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    return detect_ghosts(records, graph)


def test_python_fixture_exact_ghost_set():
    report = _fixture_ghosts("py_app")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert [_norm_path(f["path"]) for f in report["files"]] == ["truly_dead.py"]
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("utils.py", "stale"), ("pkg/core.py", "internal"),
                   ("truly_dead.py", "gone")}


def test_js_fixture_exact_ghost_set():
    report = _fixture_ghosts("js_app")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert [_norm_path(f["path"]) for f in report["files"]] == ["orphan.js"]
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("lib.js", "unused"), ("cjs.js", "stringify"),
                   ("orphan.js", "lost")}


def test_py_receivers_fixture_exact_ghost_set():
    """Receiver patterns, Python (v2 item 1): one fixture repo per
    pattern, each store in its own file so a broken pattern cannot hide
    behind another pattern calling the same method name.

    Live (resolved, so not ghosts): same.py::create (annotated, same
    file), imported_store.py::create (annotated via from-import),
    qualified_store.py::create (module-qualified annotation),
    assigned_store.py::create (`store = Store()`),
    chained_store.py::create (`a = b = Store()`, both names).
    Ghosts: every never-called `delete`, plus the two controls:
    factory_store.py::create (lowercase factory records no type) and
    state.py::allow (chained attribute receiver, still open).
    """
    report = _fixture_ghosts("py_receivers")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert report["files"] == []
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("same.py", "delete"),
                   ("imported_store.py", "delete"),
                   ("qualified_store.py", "delete"),
                   ("assigned_store.py", "delete"),
                   ("chained_store.py", "delete"),
                   ("factory_store.py", "create"),
                   ("factory_store.py", "delete"),
                   ("state.py", "allow")}


def test_js_receivers_fixture_exact_ghost_set():
    """Receiver patterns, JS/TS (v2 item 1): same shape as the Python
    fixture, each store in its own file.

    Live (resolved, so not ghosts): constStore.js::create
    (`const store = new Store()`), bareStore.js::create
    (`store = new Store()`), typedStore.ts::create (annotated parameter).
    Ghosts: every never-called `delete`, plus the two controls:
    factoryStore.js::create (factory call without `new` records no
    type) and state.js::allow (chained attribute receiver, still open).
    """
    report = _fixture_ghosts("js_receivers")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert report["files"] == []
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("constStore.js", "delete"),
                   ("bareStore.js", "delete"),
                   ("factoryStore.js", "create"),
                   ("factoryStore.js", "delete"),
                   ("typedStore.ts", "delete"),
                   ("state.js", "allow")}


def test_js_framework_fixture_exact_ghost_set():
    """Framework awareness, JS/TS (v2 item 2): one fixture repo with
    React class components and a custom next.config.

    Live (framework-invoked, so not ghosts): every lifecycle method
    on the two component classes (`Boundary` extends React.Component,
    `Page` extends a bare Component with a react import) and
    rewrites/redirects/headers in next.config.js.
    Ghosts: the `helper` on Boundary and in next.config.js, the two
    `render` methods on non-component classes (Renderer, Custom),
    the unexported unused classes themselves, and the `rewrites`
    control in lib/router.js. No file ghosts: index.js is the root
    entry, components.tsx and lib/router.js are imported, and
    next.config.js is an entry by framework rule.
    """
    report = _fixture_ghosts("js_framework")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert report["files"] == []
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("components.tsx", "Custom"),
                   ("components.tsx", "Renderer"),
                   ("components.tsx", "helper"),
                   ("components.tsx", "render"),
                   ("lib/router.js", "rewrites"),
                   ("next.config.js", "helper")}
    # Two non-component renders share the name; the set collapses
    # them, so count them: the component renders are live.
    renders = [s for s in report["symbols"] if s["name"] == "render"]
    assert len(renders) == 2


def test_js_monorepo_fixture_exact_ghost_set():
    """Monorepo workspaces (v2 item 6): a two-package fixture repo
    (apps/web importing packages/core) pinned end to end.

    Live (resolved inside each package, so not ghosts): greet via
    the @acme/core barrel re-export (package.json main points at a
    dist build, so resolution lands on src/index.ts), util via the
    @acme/core/src/util subpath, render via the relative import
    inside the web package. Ghosts: the two `unused` controls, one
    per package; resolving a package by name must not make the
    whole package live. No file ghosts and no cross-package false
    ghosts: main.ts is an entry (defines nothing, only calls) and
    every other file is imported.
    """
    report = _fixture_ghosts("js_monorepo")
    assert report["schema"] == schema.SCHEMA_VERSION
    assert report["files"] == []
    got = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    assert got == {("apps/web/src/render.ts", "unused"),
                   ("packages/core/src/greet.ts", "unused")}


def test_resolve_python_absolute_and_relative(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "core.py").write_text("")
    root = str(tmp_path)
    assert resolve_module(root, "main.py", "python", "pkg") == ["pkg/__init__.py"]
    assert resolve_module(root, "main.py", "python", "pkg.core") == ["pkg/core.py"]
    assert resolve_module(root, "pkg/__init__.py", "python", ".core") == ["pkg/core.py"]
    assert resolve_module(root, "main.py", "python", "os") == []  # stdlib: external
    assert resolve_module(root, "main.py", "python", "nope") == []


def test_resolve_js_relative_and_bare(tmp_path):
    (tmp_path / "lib.ts").write_text("")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "index.js").write_text("")
    root = str(tmp_path)
    assert resolve_module(root, "index.js", "javascript", "./lib") == ["lib.ts"]
    assert resolve_module(root, "index.js", "javascript", "./sub") == ["sub/index.js"]
    assert resolve_module(root, "index.js", "javascript", "react") == []  # bare: external


def test_import_edges_include_parent_packages(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "core.py").write_text("")
    root = str(tmp_path)
    records = [{
        "path": "pkg/__init__.py", "language": "python", "loc": 1,
        "imports": [{"module": ".core", "names": [{"name": "api", "alias": None}],
                     "alias": None, "lineno": 1, "kind": "from"}],
        "defs": [], "exports": [], "calls": [],
        "has_main_guard": False, "default_export": None,
    }]
    edges = import_edges(root, records)
    assert ("pkg/__init__.py", "pkg/core.py", "from") in edges


def _record(path, language="python", defs=(), imports=(), calls=(),
            has_main_guard=False, default_export=None, receiver_types=None):
    return schema.file_record(path, language, 10, list(imports), list(defs),
                              [], list(calls), has_main_guard=has_main_guard,
                              default_export=default_export,
                              receiver_types=receiver_types)


def test_call_edges_same_file():
    records = [_record(
        "a.py",
        defs=[schema.def_record("function", "f", 1, 3),
              schema.def_record("function", "g", 4, 5)],
        calls=[schema.call_record("f", None, 5)],
    )]
    edges = call_edges("/nonexistent", records)
    assert ("a.py", "a.py", "function", "f", "call") in edges
    assert not any(e[3] == "g" for e in edges)


def test_call_edges_method_receiver_keeps_live():
    records = [_record(
        "a.py",
        defs=[schema.def_record("class", "Widget", 1, 9),
              schema.def_record("method", "render", 2, 4, parent="Widget")],
        calls=[schema.call_record("render", "widget", 8)],
    )]
    edges = call_edges("/nonexistent", records)
    assert ("a.py", "a.py", "method", "render", "call") in edges


def test_call_edges_cross_file_named_import(tmp_path):
    (tmp_path / "lib.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("lib.py", defs=[schema.def_record("function", "used", 1, 2)]),
        _record("app.py",
                imports=[schema.import_record("lib", names=[{"name": "used", "alias": None}],
                                              kind="from")],
                calls=[schema.call_record("used", None, 3)]),
    ]
    edges = call_edges(root, records)
    assert ("app.py", "lib.py", "function", "used", "call") in edges


def test_use_edges_named_import_counts_as_use(tmp_path):
    (tmp_path / "lib.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("lib.py", defs=[schema.def_record("function", "kept", 1, 2)]),
        _record("app.py",
                imports=[schema.import_record("lib", names=[{"name": "kept", "alias": None}],
                                              kind="from")]),
    ]
    edges = use_edges(root, records)
    assert ("app.py", "lib.py", "function", "kept", "uses") in edges


def test_use_edges_default_import(tmp_path):
    (tmp_path / "view.js").write_text("")
    root = str(tmp_path)
    records = [
        _record("view.js", language="javascript",
                defs=[schema.def_record("function", "render", 1, 3)],
                default_export="render"),
        _record("index.js", language="javascript",
                imports=[{**schema.import_record("./view.js", kind="from"),
                          "default": "render"}]),
    ]
    edges = use_edges(root, records)
    assert ("index.js", "view.js", "function", "render", "uses") in edges


def test_entry_files():
    records = [
        _record("run.py", has_main_guard=True),
        _record("pkg/__init__.py"),
        _record("tests/test_x.py", calls=[schema.call_record("f", None, 1)]),
        _record("index.js", language="javascript"),
        _record("script.py", calls=[schema.call_record("f", None, 1)]),
        _record("lib.py", defs=[schema.def_record("function", "f", 1, 2)]),
        _record("constants.py"),  # no defs, no calls: stays flaggable
    ]
    entries = entry_files(records)
    assert entries == {"run.py", "pkg/__init__.py", "tests/test_x.py",
                       "index.js", "script.py"}


def test_live_symbols_dunder_and_tests():
    records = [
        _record("a.py", defs=[schema.def_record("method", "__repr__", 1, 2),
                              schema.def_record("function", "dead", 3, 4)]),
        _record("test_a.py", defs=[schema.def_record("function", "test_x", 1, 2)]),
    ]
    graph = build_graph(records)
    live = live_symbols(records, graph)
    by_name = {}
    for (path, kind, name), ids in graph.graph["symbol_index"].items():
        by_name[name] = set(ids)
    assert by_name["__repr__"] <= live
    assert by_name["test_x"] <= live
    assert not (by_name["dead"] & live)


def test_detect_ghosts_smoke(tmp_path):
    (tmp_path / "used.py").write_text("")
    (tmp_path / "dead.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("used.py", defs=[schema.def_record("function", "f", 1, 2)]),
        _record("dead.py", defs=[schema.def_record("function", "g", 1, 2)]),
        _record("main.py", has_main_guard=True,
                imports=[schema.import_record("used", kind="import"),
                         schema.import_record("used", kind="from",
                                              names=[{"name": "f", "alias": None}])],
                calls=[schema.call_record("f", None, 3)]),
    ]
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    assert report["schema"] == schema.SCHEMA_VERSION
    assert [f["path"] for f in report["files"]] == ["dead.py"]
    assert [(s["path"], s["name"]) for s in report["symbols"]] == [("dead.py", "g")]

def test_resolve_python_tries_source_roots(tmp_path):
    """Day 7 dogfood: GhostCode flagged its own backend as dead.

    A backend/ source layout means `from api.app import x` resolves to
    backend/api/app.py, not repo-root api/app.py. Absolute imports are
    tried against the repo root first, then each source root.
    """
    (tmp_path / "backend" / "api").mkdir(parents=True)
    (tmp_path / "backend" / "api" / "__init__.py").write_text("")
    (tmp_path / "backend" / "api" / "app.py").write_text("")
    root = str(tmp_path)
    assert resolve_module(root, "x.py", "python", "api.app") == []
    assert resolve_module(root, "x.py", "python", "api.app",
                          ("backend",)) == ["backend/api/app.py"]
    assert resolve_module(root, "x.py", "python", "api",
                          ("backend",)) == ["backend/api/__init__.py"]
    assert resolve_module(root, "x.py", "python", "os",
                          ("backend",)) == []  # stdlib stays external


def test_src_layout_absolute_import_keeps_module_live(tmp_path):
    """End to end: a test importing through a backend/ layout keeps the
    module and the imported symbol live (no ghost flags)."""
    (tmp_path / "backend" / "api").mkdir(parents=True)
    (tmp_path / "backend" / "api" / "__init__.py").write_text("")
    (tmp_path / "backend" / "api" / "app.py").write_text(
        "def create_app():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_api.py").write_text(
        "from api.app import create_app\n\n"
        "def test_x():\n    assert create_app() == 1\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    file_ghosts = {_norm_path(f["path"]) for f in report["files"]}
    assert "backend/api/app.py" not in file_ghosts
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("backend/api/app.py", "create_app") not in sym_ghosts


def test_from_import_of_submodule_links_the_file(tmp_path):
    """Day 7 dogfood: `from app.routers import analyze` imports the
    submodule file, not just the package. Without the file edge every
    FastAPI router looks dead."""
    (tmp_path / "backend" / "app" / "routers").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "__init__.py").write_text("")
    (tmp_path / "backend" / "app" / "routers" / "__init__.py").write_text("")
    (tmp_path / "backend" / "app" / "routers" / "analyze.py").write_text(
        "def run():\n    return 1\n")
    (tmp_path / "backend" / "app" / "main.py").write_text(
        "from app.routers import analyze\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    file_ghosts = {_norm_path(f["path"]) for f in report["files"]}
    assert "backend/app/routers/analyze.py" not in file_ghosts


def test_relative_from_import_of_submodule_links_the_file(tmp_path):
    """`from . import pr_jobs` inside backend/api/app.py links
    backend/api/pr_jobs.py."""
    (tmp_path / "backend" / "api").mkdir(parents=True)
    (tmp_path / "backend" / "api" / "__init__.py").write_text("")
    (tmp_path / "backend" / "api" / "app.py").write_text(
        "from . import pr_jobs\n")
    (tmp_path / "backend" / "api" / "pr_jobs.py").write_text(
        "def run():\n    return 1\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    file_ghosts = {_norm_path(f["path"]) for f in report["files"]}
    assert "backend/api/pr_jobs.py" not in file_ghosts


def test_from_import_binds_submodule_for_attribute_calls(tmp_path):
    """Day 7 dogfood: `from . import schema` then `schema.def_record()`
    must resolve through the submodule file, not the package __init__."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "schema.py").write_text(
        "def def_record():\n    return 1\n")
    (tmp_path / "pkg" / "user.py").write_text(
        "from . import schema\nschema.def_record()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("pkg/schema.py", "def_record") not in sym_ghosts


def test_framework_convention_files_are_entries(tmp_path):
    """Day 7 dogfood: Next.js router files, tooling configs, .d.ts files
    and conftest.py are framework/tooling entries, never ghosts."""
    (tmp_path / "app" / "api").mkdir(parents=True)
    (tmp_path / "app" / "page.tsx").write_text(
        "export default function Page() { return null; }")
    (tmp_path / "app" / "layout.tsx").write_text(
        "export default function Layout({c}) { return c; }")
    (tmp_path / "app" / "api" / "route.ts").write_text(
        "export function GET() {}")
    (tmp_path / "next.config.mjs").write_text("export default {};")
    (tmp_path / "tailwind.config.ts").write_text("export default {};")
    (tmp_path / "types.d.ts").write_text("declare module 'x';")
    (tmp_path / "conftest.py").write_text("import pytest\n")
    root = str(tmp_path)
    records = analyze(root)
    got = {_norm_path(p) for p in entry_files(records)}
    assert {"app/page.tsx", "app/layout.tsx", "app/api/route.ts",
            "next.config.mjs", "tailwind.config.ts", "types.d.ts",
            "conftest.py"} <= got


def test_framework_entry_rules_stay_tight(tmp_path):
    """The new entry rules must not swallow real ghosts."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "export default function Page() { return null; }")
    (tmp_path / "dead.ts").write_text(
        "export function neverCalled() { return 1; }")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    file_ghosts = {_norm_path(f["path"]) for f in report["files"]}
    assert "app/page.tsx" not in file_ghosts
    assert "dead.ts" in file_ghosts


def test_decorated_functions_are_live(tmp_path):
    """Day 7 dogfood: FastAPI route handlers are registered by decorator
    (@app.get), never called by name. Any decorator keeps the def live:
    the runtime invokes or transforms it, so no static call edge can."""
    (tmp_path / "app.py").write_text(
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "\n"
        "@app.get(\"/health\")\n"
        "def health():\n"
        "    return {\"ok\": True}\n"
        "\n"
        "def dead():\n"
        "    return 0\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app.py", "health") not in sym_ghosts
    assert ("app.py", "dead") in sym_ghosts


def test_default_export_of_entry_file_is_live(tmp_path):
    """Day 7 dogfood: Next.js renders a page's default export; nothing
    imports it, but it is framework-invoked, not dead."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "export default function Landing() { return null; }")
    (tmp_path / "app" / "dead.tsx").write_text(
        "export default function Dead() { return null; }")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app/page.tsx", "Landing") not in sym_ghosts
    assert ("app/dead.tsx", "Dead") in sym_ghosts  # not an entry: still dead


def test_next_named_entry_exports_are_live(tmp_path):
    """Umami dogfood 2026-12-31: Next.js invokes route handlers and
    generateMetadata by exported name, nothing imports them. A helper
    in the same route file, a non-exported GET, and a GET exported
    from an ordinary module stay flaggable."""
    (tmp_path / "app" / "api").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "app" / "api" / "route.ts").write_text(
        "export async function GET() {}\n"
        "export function POST() {}\n"
        "function helper() {}\n")
    (tmp_path / "app" / "layout.tsx").write_text(
        "export async function generateMetadata() {}\n"
        "export default function Layout({c}) { return c; }\n")
    (tmp_path / "src" / "instrumentation.ts").write_text(
        "export function register() {}\n")
    (tmp_path / "lib.ts").write_text(
        "export function GET() {}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app/api/route.ts", "GET") not in sym_ghosts
    assert ("app/api/route.ts", "POST") not in sym_ghosts
    assert ("app/layout.tsx", "generateMetadata") not in sym_ghosts
    assert ("src/instrumentation.ts", "register") not in sym_ghosts
    assert ("app/api/route.ts", "helper") in sym_ghosts
    assert ("lib.ts", "GET") in sym_ghosts


def test_constructor_and_dts_symbols_are_live(tmp_path):
    """`constructor` is invoked by `new`, never called by name; `.d.ts`
    declarations are type-level and erased at compile time."""
    (tmp_path / "lib.ts").write_text(
        "export class Box {\n"
        "  constructor() {}\n"
        "  open() {}\n"
        "}\n"
        "new Box().open();\n")
    (tmp_path / "types.d.ts").write_text(
        "declare class Widget {\n"
        "  render(): void;\n"
        "}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("lib.ts", "constructor") not in sym_ghosts
    assert ("lib.ts", "open") not in sym_ghosts
    assert ("types.d.ts", "Widget") not in sym_ghosts
    assert ("types.d.ts", "render") not in sym_ghosts


def test_react_lifecycle_methods_are_live(tmp_path):
    """v2 item 2 slice 1: React invokes lifecycle methods on component
    classes, so `render` and `getDerivedStateFromError` are never
    ghosts there. The rule stays tight: the same method name on a
    class that is not a React component is still flaggable, and a
    bare `Component` base only counts when the file imports react.
    """
    (tmp_path / "components.tsx").write_text(
        "import React, { Component } from \"react\";\n"
        "\n"
        "export class Boundary extends React.Component {\n"
        "  static getDerivedStateFromError(e) { return { e }; }\n"
        "  componentDidCatch(e) {}\n"
        "  render() { return null; }\n"
        "  helper() { return 1; }\n"
        "}\n"
        "\n"
        "export class Plain extends Component {\n"
        "  render() { return null; }\n"
        "}\n"
        "\n"
        "class Renderer {\n"
        "  render() { return null; }\n"
        "}\n"
        "\n"
        "class Custom extends Widget {\n"
        "  render() { return null; }\n"
        "}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("components.tsx", "getDerivedStateFromError") not in sym_ghosts
    assert ("components.tsx", "componentDidCatch") not in sym_ghosts
    assert ("components.tsx", "helper") in sym_ghosts
    assert ("components.tsx", "render") in sym_ghosts  # Renderer, Custom
    # Exactly the two non-component renders are ghosts; the component
    # renders are live, so the name appears twice, not four times.
    renders = [s for s in report["symbols"] if s["name"] == "render"]
    assert len(renders) == 2


def test_bare_component_without_react_import_is_not_live(tmp_path):
    """A class extending a bare `Component` from another library is
    not a React component: its lifecycle-named methods stay ghosts."""
    (tmp_path / "other.tsx").write_text(
        "import { Component } from \"mylib\";\n"
        "\n"
        "export class Mine extends Component {\n"
        "  render() { return null; }\n"
        "}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("other.tsx", "render") in sym_ghosts


def test_next_config_methods_are_live(tmp_path):
    """v2 item 2 slice 2: Next.js invokes rewrites/redirects/headers on
    the config object, so they are never ghosts in next.config.*. The
    rule stays tight: the same method name in any other file, and a
    non-framework method in the config itself, stay flaggable.
    """
    (tmp_path / "next.config.js").write_text(
        "/** @type {import('next').NextConfig} */\n"
        "const nextConfig = {\n"
        "  async rewrites() { return []; },\n"
        "  async redirects() { return []; },\n"
        "  async headers() { return []; },\n"
        "  helper() { return 1; },\n"
        "};\n"
        "module.exports = nextConfig;\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "router.js").write_text(
        "export const routes = {\n"
        "  rewrites() { return []; },\n"
        "};\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("next.config.js", "rewrites") not in sym_ghosts
    assert ("next.config.js", "redirects") not in sym_ghosts
    assert ("next.config.js", "headers") not in sym_ghosts
    assert ("next.config.js", "helper") in sym_ghosts
    assert ("lib/router.js", "rewrites") in sym_ghosts
    """Day 7 dogfood: the frontend imports everything via `@/`.

    `@/lib/format` mirrors the Next.js tsconfig default `@/* -> ./*`:
    resolve against the nearest ancestor directory of the importing file.
    """
    (tmp_path / "frontend" / "lib").mkdir(parents=True)
    (tmp_path / "frontend" / "lib" / "format.ts").write_text("")
    (tmp_path / "frontend" / "components").mkdir()
    root = str(tmp_path)
    assert resolve_module(root, "frontend/components/X.tsx", "typescript",
                          "@/lib/format") == ["frontend/lib/format.ts"]
    assert resolve_module(root, "frontend/components/X.tsx", "typescript",
                          "@/nope") == []
    assert resolve_module(root, "frontend/components/X.tsx", "typescript",
                          "react") == []  # bare stays external


def test_dynamic_import_uses_default_export(tmp_path):
    """Day 7 dogfood: `next/dynamic(() => import("./Canvas"))` renders
    the default export; the dynamic import keeps it live."""
    (tmp_path / "components").mkdir()
    (tmp_path / "components" / "Canvas.tsx").write_text(
        "export default function Canvas() { return null; }")
    (tmp_path / "view.tsx").write_text(
        "const Canvas = dynamic(() => import(\"./components/Canvas\"));\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("components/Canvas.tsx", "Canvas") not in sym_ghosts


def test_jsx_references_keep_symbols_live(tmp_path):
    """Day 7 dogfood: `<Progress/>` and `onSelect={onSelect}` in JSX are
    real references; components and handlers used only through JSX are
    not dead."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "async function onSelect() {}\n"
        "function Progress() { return null; }\n"
        "function neverUsed() { return 1; }\n"
        "export default function Page() {\n"
        "  return <div onClick={onSelect}><Progress /></div>;\n"
        "}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app/page.tsx", "onSelect") not in sym_ghosts
    assert ("app/page.tsx", "Progress") not in sym_ghosts
    assert ("app/page.tsx", "Page") not in sym_ghosts
    assert ("app/page.tsx", "neverUsed") in sym_ghosts


def test_nested_jsx_expressions_keep_symbols_live(tmp_path):
    """`onClick={cond ? undefined : onRerun}`: references nested inside
    JSX expressions are still references."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "function onRerun() {}\n"
        "function dead() {}\n"
        "export default function Page({cond}) {\n"
        "  return <button onClick={cond ? undefined : onRerun}>x</button>;\n"
        "}\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app/page.tsx", "onRerun") not in sym_ghosts
    assert ("app/page.tsx", "dead") in sym_ghosts


def test_call_arguments_keep_symbols_live(tmp_path):
    """Day 7 dogfood: `Depends(_limit)` and `Thread(target=_run)` pass
    the function by reference. Argument names are uses, not just calls."""
    (tmp_path / "app.py").write_text(
        "from fastapi import Depends\n"
        "def _limit():\n    return True\n"
        "def dead():\n    return 0\n"
        "def start():\n"
        "    Depends(_limit)\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app.py", "_limit") not in sym_ghosts
    assert ("app.py", "dead") in sym_ghosts


def test_js_call_arguments_keep_symbols_live(tmp_path):
    (tmp_path / "a.js").write_text(
        "function onKey() {}\n"
        "function dead() {}\n"
        "window.addEventListener(\"keydown\", onKey);\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("a.js", "onKey") not in sym_ghosts
    assert ("a.js", "dead") in sym_ghosts


def test_returned_names_keep_symbols_live(tmp_path):
    """`return _inner`: a returned closure is used by the caller, not dead."""
    (tmp_path / "a.py").write_text(
        "def make():\n"
        "    def _inner():\n"
        "        return 1\n"
        "    return _inner\n"
        "def dead():\n"
        "    return 0\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("a.py", "_inner") not in sym_ghosts
    assert ("a.py", "dead") in sym_ghosts


def test_annotation_names_keep_symbols_live(tmp_path):
    """`def f(req: CodeRequest)`: names in type position are references,
    not dead code."""
    (tmp_path / "a.py").write_text(
        "class CodeRequest:\n"
        "    pass\n"
        "class Dead:\n"
        "    pass\n"
        "def f(req: CodeRequest) -> int:\n"
        "    return 1\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("a.py", "CodeRequest") not in sym_ghosts
    assert ("a.py", "Dead") in sym_ghosts


def test_call_edges_arg_named_import_keeps_live(tmp_path):
    # A callback passed by name must keep its def live: `register(handler)`
    # where handler is imported from lib.js is a real use.
    (tmp_path / "lib.js").write_text("")
    root = str(tmp_path)
    records = [
        _record("lib.js", language="javascript",
                defs=[schema.def_record("function", "handler", 1, 2)]),
        _record("app.js", language="javascript",
                imports=[schema.import_record(
                    "./lib", names=[{"name": "handler", "alias": None}],
                    kind="from")],
                calls=[schema.call_record("register", None, 3,
                                          args=["handler"])]),
    ]
    edges = call_edges(root, records)
    assert ("app.js", "lib.js", "function", "handler", "uses") in edges


def test_call_edges_arg_default_import_keeps_live(tmp_path):
    (tmp_path / "view.js").write_text("")
    root = str(tmp_path)
    imp = schema.import_record("./view", names=[], kind="from")
    imp["default"] = "render"
    records = [
        _record("view.js", language="javascript",
                defs=[schema.def_record("function", "render", 1, 2)],
                default_export="render"),
        _record("app.js", language="javascript", imports=[imp],
                calls=[schema.call_record("run", None, 3, args=["render"])]),
    ]
    edges = call_edges(root, records)
    assert ("app.js", "view.js", "function", "render", "uses") in edges


def test_call_edges_arg_namespace_attribute_keeps_live(tmp_path):
    (tmp_path / "lib.js").write_text("")
    root = str(tmp_path)
    records = [
        _record("lib.js", language="javascript",
                defs=[schema.def_record("function", "handler", 1, 2)]),
        _record("app.js", language="javascript",
                imports=[schema.import_record("./lib", names=[], alias="ns",
                                              kind="from")],
                calls=[schema.call_record("run", None, 3, args=["ns.handler"])]),
    ]
    edges = call_edges(root, records)
    assert ("app.js", "lib.js", "function", "handler", "uses") in edges


def test_call_edges_unknown_arg_adds_no_edge():
    records = [_record(
        "app.py",
        calls=[schema.call_record("run", None, 3, args=["nope", "zzz.attr"])])]
    assert call_edges("/nonexistent", records) == []


def test_call_edges_arg_named_import_without_def_adds_no_edge(tmp_path):
    # An imported name with no def behind it resolves to nothing: the
    # "uses" edge must not invent a target.
    (tmp_path / "lib.js").write_text("")
    root = str(tmp_path)
    records = [
        _record("lib.js", language="javascript", defs=[]),
        _record("app.js", language="javascript",
                imports=[schema.import_record(
                    "./lib", names=[{"name": "ghost", "alias": None}],
                    kind="from")],
                calls=[schema.call_record("run", None, 3, args=["ghost"])]),
    ]
    assert call_edges(root, records) == []


def test_call_edges_arg_named_module_attribute_keeps_live(tmp_path):
    # `from pkg import core` then `run(core.handler)`: the dotted arg
    # resolves through the named import to the submodule's def.
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "core.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("pkg/core.py",
                defs=[schema.def_record("function", "handler", 1, 2)]),
        _record("app.py",
                imports=[schema.import_record(
                    "pkg", names=[{"name": "core", "alias": None}],
                    kind="from")],
                calls=[schema.call_record("run", None, 3, args=["core.handler"])]),
    ]
    edges = call_edges(root, records)
    assert ("app.py", "pkg/core.py", "function", "handler", "uses") in edges


def test_resolve_module_empty_specifier(tmp_path):
    # An empty specifier resolves to nothing in either language.
    root = str(tmp_path)
    assert resolve_module(root, "a.py", "python", "") == []
    assert resolve_module(root, "a.js", "javascript", "") == []


def test_resolve_python_level_two_relative(tmp_path):
    # `from ..core import x` inside pkg/sub/mod.py climbs two levels:
    # the base is pkg/, not pkg/sub/.
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "core.py").write_text("")
    (tmp_path / "pkg" / "sub" / "mod.py").write_text("")
    root = str(tmp_path)
    assert resolve_module(root, "pkg/sub/mod.py", "python", "..core") == [
        "pkg/core.py"]
    # `from .. import x`: no module after the dots, so the target is the
    # package itself.
    assert resolve_module(root, "pkg/sub/mod.py", "python", "..") == [
        "pkg/__init__.py"]


def test_reexport_chain_resolves_through_barrel(tmp_path):
    # A symbol re-exported through an intermediate module resolves to
    # its definition, not to the barrel: `from pkg import api` where
    # pkg/__init__.py does `from .core import api` lands on pkg/core.py.
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("from .core import api\n")
    (tmp_path / "pkg" / "core.py").write_text("def api():\n    return 1\n")
    (tmp_path / "app.py").write_text("from pkg import api\n\napi()\n")
    root = str(tmp_path)
    records = analyze(root)
    edges = call_edges(root, records)
    assert ("app.py", "pkg/core.py", "function", "api", "call") in edges
    assert ("app.py", "pkg/core.py", "function", "api", "uses") in use_edges(
        root, records)


def test_resolve_name_cycle_returns_no_edge(tmp_path):
    # A re-export cycle (a re-exports x from b, b re-exports x from a,
    # neither defines it) resolves to nothing instead of looping.
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("a.py", imports=[schema.import_record(
            "b", names=[{"name": "x", "alias": None}], kind="from")]),
        _record("b.py", imports=[schema.import_record(
            "a", names=[{"name": "x", "alias": None}], kind="from")]),
        _record("app.py", imports=[schema.import_record(
            "a", names=[{"name": "x", "alias": None}], kind="from")],
            calls=[schema.call_record("x", None, 3)]),
    ]
    assert call_edges(root, records) == []


def test_resolve_name_missing_record_returns_no_edge(tmp_path):
    # The target file exists on disk but was not analyzed, so there is
    # no record to chase the name through: no edge, no crash.
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("a.py", imports=[schema.import_record(
            "b", names=[{"name": "x", "alias": None}], kind="from")]),
        _record("app.py", imports=[schema.import_record(
            "a", names=[{"name": "x", "alias": None}], kind="from")],
            calls=[schema.call_record("x", None, 3)]),
    ]
    assert call_edges(root, records) == []


def test_resolve_name_skips_plain_import(tmp_path):
    # A plain `import b` in the chase is not a re-export: the name is
    # not carried through it, so the call resolves to nothing.
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("def x():\n    return 1\n")
    root = str(tmp_path)
    records = [
        _record("a.py", imports=[schema.import_record("b", kind="import")]),
        _record("app.py", imports=[schema.import_record(
            "a", names=[{"name": "x", "alias": None}], kind="from")],
            calls=[schema.call_record("x", None, 3)]),
    ]
    assert call_edges(root, records) == []


def test_resolve_name_skips_unrelated_import_names(tmp_path):
    # The barrel imports y from b, but the chase is for x: an import
    # that does not carry the chased name is skipped.
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("a.py", imports=[schema.import_record(
            "b", names=[{"name": "y", "alias": None}], kind="from")]),
        _record("app.py", imports=[schema.import_record(
            "a", names=[{"name": "x", "alias": None}], kind="from")],
            calls=[schema.call_record("x", None, 3)]),
    ]
    assert call_edges(root, records) == []


def test_resolve_default_missing_record_returns_no_edge(tmp_path):
    # The default-import target exists on disk but was not analyzed:
    # there is no record to read a default export from.
    (tmp_path / "view.js").write_text("")
    root = str(tmp_path)
    imp = schema.import_record("./view.js", kind="from")
    imp["default"] = "render"
    records = [_record("app.js", language="javascript", imports=[imp])]
    assert use_edges(root, records) == []


def test_default_import_without_default_export_adds_no_edge(tmp_path):
    # A default import of a module with no default export resolves to
    # nothing: the named def behind it is not the default, so neither
    # a call nor a use edge is invented for it.
    (tmp_path / "view.js").write_text("")
    root = str(tmp_path)
    imp = schema.import_record("./view.js", kind="from")
    imp["default"] = "render"
    records = [
        _record("view.js", language="javascript",
                defs=[schema.def_record("function", "render", 1, 2)]),
        _record("app.js", language="javascript", imports=[imp]),
    ]
    assert use_edges(root, records) == []
    calling = [
        records[0],
        _record("app.js", language="javascript", imports=[imp],
                calls=[schema.call_record("render", None, 3)]),
    ]
    assert call_edges(root, calling) == []


def test_import_bindings_skips_empty_name(tmp_path):
    # An import entry with an empty name binds nothing: it is skipped
    # instead of creating a binding for "".
    (tmp_path / "lib.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("app.py",
                imports=[schema.import_record(
                    "lib", names=[{"name": "", "alias": None}], kind="from")],
                calls=[schema.call_record("run", None, 3)]),
    ]
    assert call_edges(root, records) == []


def test_call_edges_skips_empty_call_name():
    # A call record with no name (the extractor's fallback for a call
    # node without a function) resolves to nothing.
    records = [_record("app.py", calls=[schema.call_record("", None, 1)])]
    assert call_edges("/nonexistent", records) == []


def test_annotated_receiver_keeps_imported_method_live(tmp_path):
    """`store: Store` then `store.create()`: the annotated receiver
    resolves create() to Store.create in store.py, not a ghost."""
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n"
        "    def delete(self):\n"
        "        return 0\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "\n"
        "def make(store: Store):\n"
        "    return store.create()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("store.py", "create") not in sym_ghosts
    assert ("store.py", "delete") in sym_ghosts


def test_unannotated_receiver_leaves_imported_method_ghost(tmp_path):
    # Control for the test above: without the annotation, the same call
    # cannot be chased to Store, so create() stays a ghost.
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "\n"
        "def make(store):\n"
        "    return store.create()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("store.py", "create") in sym_ghosts


def test_annotated_receiver_unknown_method_stays_ghost(tmp_path):
    # The annotation only resolves methods the class actually has:
    # store.purge() on a Store with no purge() is still a ghost.
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "\n"
        "def make(store: Store):\n"
        "    return store.purge()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("store.py", "create") in sym_ghosts


def test_call_edges_annotated_receiver_cross_file(tmp_path):
    # The resolver half of the e2e test above, pinned without the
    # extractor: `store: Store` with Store imported from store.py
    # resolves store.create() to the method in store.py.
    (tmp_path / "store.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("store.py",
                defs=[schema.def_record("class", "Store", 1, 5),
                      schema.def_record("method", "create", 2, 3,
                                        parent="Store")]),
        _record("app.py",
                imports=[schema.import_record(
                    "store", names=[{"name": "Store", "alias": None}],
                    kind="from")],
                calls=[schema.call_record("create", "store", 5)],
                receiver_types={"store": ["Store"]}),
    ]
    edges = call_edges(root, records)
    assert ("app.py", "store.py", "method", "create", "call") in edges


def test_call_edges_annotated_receiver_unresolvable_type(tmp_path):
    # The annotation names a type that is neither defined nor imported:
    # no edge is invented, and nothing crashes.
    (tmp_path / "store.py").write_text("")
    root = str(tmp_path)
    records = [
        _record("store.py",
                defs=[schema.def_record("class", "Store", 1, 5),
                      schema.def_record("method", "create", 2, 3,
                                        parent="Store")]),
        _record("app.py",
                calls=[schema.call_record("create", "store", 5)],
                receiver_types={"store": ["Missing"]}),
    ]
    assert call_edges(root, records) == []


def test_assignment_receiver_keeps_imported_method_live(tmp_path):
    """`store = Store()` then `store.create()`: the constructed receiver
    resolves create() to Store.create in store.py, not a ghost."""
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n"
        "    def delete(self):\n"
        "        return 0\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "\n"
        "store = Store()\n"
        "store.create()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("store.py", "create") not in sym_ghosts
    assert ("store.py", "delete") in sym_ghosts


def test_assignment_receiver_same_file_keeps_method_live(tmp_path):
    # Same shape with the class defined in the calling file.
    (tmp_path / "app.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n"
        "    def delete(self):\n"
        "        return 0\n"
        "\n"
        "store = Store()\n"
        "store.create()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("app.py", "create") not in sym_ghosts
    assert ("app.py", "delete") in sym_ghosts


def test_factory_assignment_receiver_leaves_method_ghost(tmp_path):
    # Control for the tests above: a lowercase factory call records no
    # type, so create() cannot be chased to Store and stays a ghost.
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n"
        "        return 1\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "\n"
        "def make_store():\n"
        "    return Store()\n"
        "\n"
        "store = make_store()\n"
        "store.create()\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("store.py", "create") in sym_ghosts


def _write_pkg(root, rel, data, files=()):
    import json
    path = root / rel
    path.mkdir(parents=True, exist_ok=True)
    (path / "package.json").write_text(json.dumps(data))
    for name, text in files:
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def test_resolve_js_workspace_package_by_name(tmp_path):
    _write_pkg(tmp_path, ".", {"name": "root",
                               "workspaces": ["packages/*", "apps/*"]})
    # main points at a build output that is not in the checkout; the
    # source entry under src/ is what analysis can actually see.
    _write_pkg(tmp_path, "packages/core",
               {"name": "@acme/core", "main": "dist/index.js"},
               [("src/index.ts", "export { greet } from './greet';\n"),
                ("src/greet.ts", "export function greet() {}\n"),
                ("src/util.ts", "export function util() {}\n")])
    _write_pkg(tmp_path, "apps/web", {"name": "web"},
               [("src/main.ts", "")])
    root = str(tmp_path)
    assert resolve_module(root, "apps/web/src/main.ts", "javascript",
                          "@acme/core") == ["packages/core/src/index.ts"]
    assert resolve_module(root, "apps/web/src/main.ts", "javascript",
                          "@acme/core/src/util") == ["packages/core/src/util.ts"]
    assert resolve_module(root, "apps/web/src/main.ts", "javascript",
                          "react") == []  # not a workspace package: external
    assert resolve_module(root, "apps/web/src/main.ts", "javascript",
                          "@acme/nope") == []


def test_resolve_js_workspace_entry_from_package_json(tmp_path):
    _write_pkg(tmp_path, ".", {"name": "root", "workspaces": ["libs/*"]})
    _write_pkg(tmp_path, "libs/api",
               {"name": "api", "exports": {".": {"import": "./src/main.ts"}}},
               [("src/main.ts", ""), ("src/index.ts", "")])
    root = str(tmp_path)
    assert resolve_module(root, "main.ts", "javascript",
                          "api") == ["libs/api/src/main.ts"]


def test_workspace_import_keeps_cross_package_symbol_live(tmp_path):
    _write_pkg(tmp_path, ".", {"name": "root",
                               "workspaces": ["packages/*", "apps/*"]})
    _write_pkg(tmp_path, "packages/core",
               {"name": "@acme/core", "main": "dist/index.js"},
               [("src/index.ts", "export { greet } from './greet';\n"),
                ("src/greet.ts",
                 "export function greet() { return 1; }\n"
                 "export function unused() { return 2; }\n")])
    _write_pkg(tmp_path, "apps/web", {"name": "web"},
               [("src/main.ts",
                 "import { greet } from '@acme/core';\n"
                 "export function main() { return greet(); }\n")])
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    ghosts = detect_ghosts(records, graph)
    assert ("apps/web/src/main.ts", "packages/core/src/greet.ts",
            "function", "greet", "call") in call_edges(root, records)
    ghost_names = {g["name"] for g in ghosts["symbols"]}
    assert "greet" not in ghost_names
    assert "unused" in ghost_names  # control: still flagged


def test_reexport_alias_and_star_chase_to_definition(tmp_path):
    (tmp_path / "lib.js").write_text(
        "export function greet() {}\nexport function wave() {}\n")
    (tmp_path / "barrel.js").write_text(
        "export { greet as hello } from './lib.js';\n"
        "export * from './lib.js';\n")
    (tmp_path / "main.js").write_text(
        "import { hello, wave } from './barrel.js';\n"
        "export function main() { hello(); wave(); }\n")
    root = str(tmp_path)
    records = analyze(root)
    edges = call_edges(root, records)
    assert ("main.js", "lib.js", "function", "greet", "call") in edges
    assert ("main.js", "lib.js", "function", "wave", "call") in edges


def test_js_class_instantiated_with_new_is_not_a_ghost(tmp_path):
    # End to end: a locally defined class used only via `new App()`
    # is live; the never-instantiated control class stays a ghost.
    (tmp_path / "main.js").write_text(
        "class App { run() { return 1; } }\n"
        "class Unused { run() { return 2; } }\n"
        "const app = new App();\n"
        "app.run();\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    sym_ghosts = {(_norm_path(s["path"]), s["name"])
                  for s in report["symbols"]}
    assert ("main.js", "App") not in sym_ghosts
    assert ("main.js", "Unused") in sym_ghosts


def _ghost_sets(tmp_path):
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph)
    files = {_norm_path(f["path"]) for f in report["files"]}
    symbols = {(_norm_path(s["path"]), s["name"]) for s in report["symbols"]}
    return files, symbols


def test_framework_loaded_dirs_are_entry_points(tmp_path):
    """Django-style convention dirs are loaded by the framework, never
    imported by name: static/, locale/, migrations/,
    management/commands/, templatetags/. Neither the files nor their
    symbols are ghosts; a plain unused module still is."""
    _write = lambda rel, text: (
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True),
        (tmp_path / rel).write_text(text))
    _write("app/static/widget.js", "function widgetInit() { return 1; }\n")
    _write("app/locale/messages.py", "def translate_thing():\n    return 1\n")
    _write("app/migrations/0001_initial.py",
           "class Migration:\n    def forwards(self):\n        return 1\n")
    _write("app/management/commands/cleanup.py",
           "class Command:\n    def handle(self):\n        return 1\n")
    _write("app/templatetags/filters.py",
           "def shout(value):\n    return value.upper()\n")
    _write("app/regular.py", "def unused_regular():\n    return 1\n")
    files, symbols = _ghost_sets(tmp_path)
    for rel in ("app/static/widget.js", "app/locale/messages.py",
                "app/migrations/0001_initial.py",
                "app/management/commands/cleanup.py",
                "app/templatetags/filters.py"):
        assert rel not in files, rel
        assert all(path != rel for path, _name in symbols), rel
    assert "app/regular.py" in files
    assert ("app/regular.py", "unused_regular") in symbols


def test_python_all_names_are_public_api_not_ghosts(tmp_path):
    """Names listed in __all__ are the module's public API surface:
    live even with no importer in the repo. Unlisted defs stay ghosts."""
    (tmp_path / "api.py").write_text(
        '__all__ = ["public_fn"]\n'
        '__all__ += ("also_public",)\n'
        "\n"
        "def public_fn():\n    return 1\n"
        "def also_public():\n    return 2\n"
        "def private_fn():\n    return 3\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("api.py", "public_fn") not in symbols
    assert ("api.py", "also_public") not in symbols
    assert ("api.py", "private_fn") in symbols


def test_self_attribute_receiver_keeps_imported_method_live(tmp_path):
    """`self.store = Store()` in __init__, then `self.store.create()`:
    the attribute receiver resolves to Store.create in store.py.
    Same for an annotated constructor parameter stored on self.
    A lowercase factory stored on self records no type (control)."""
    (tmp_path / "store.py").write_text(
        "class Store:\n"
        "    def create(self):\n        return 1\n"
        "    def delete(self):\n        return 0\n")
    (tmp_path / "vault.py").write_text(
        "class Vault:\n"
        "    def purge(self):\n        return 1\n"
        "    def keep(self):\n        return 0\n")
    (tmp_path / "cache.py").write_text(
        "class Cache:\n"
        "    def warm(self):\n        return 1\n")
    (tmp_path / "app.py").write_text(
        "from store import Store\n"
        "from vault import Vault\n"
        "from cache import Cache\n"
        "\n"
        "def make_cache():\n    return Cache()\n"
        "\n"
        "class Service:\n"
        "    def __init__(self):\n        self.store = Store()\n"
        "    def run(self):\n        return self.store.create()\n"
        "\n"
        "class Worker:\n"
        "    def __init__(self, vault: Vault):\n        self.vault = vault\n"
        "    def run(self):\n        return self.vault.purge()\n"
        "\n"
        "class Warmer:\n"
        "    def __init__(self):\n        self.cache = make_cache()\n"
        "    def run(self):\n        return self.cache.warm()\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("store.py", "create") not in symbols
    assert ("store.py", "delete") in symbols
    assert ("vault.py", "purge") not in symbols
    assert ("vault.py", "keep") in symbols
    assert ("cache.py", "warm") in symbols


def test_base_class_counts_as_used(tmp_path):
    """A class used only as a base class is live: same file, imported
    by name, and module-qualified. A class nobody subclasses or calls
    stays a ghost (control)."""
    (tmp_path / "mixins.py").write_text(
        "class ImportedMixin:\n"
        "    def help(self):\n        return 1\n"
        "\n"
        "class QualifiedBase:\n"
        "    def help(self):\n        return 2\n")
    (tmp_path / "app.py").write_text(
        "import mixins\n"
        "from mixins import ImportedMixin\n"
        "\n"
        "class LocalMixin:\n"
        "    def help(self):\n        return 0\n"
        "\n"
        "class NeverUsed:\n"
        "    def help(self):\n        return 9\n"
        "\n"
        "class View(LocalMixin, ImportedMixin, mixins.QualifiedBase):\n"
        "    pass\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("app.py", "LocalMixin") not in symbols
    assert ("mixins.py", "ImportedMixin") not in symbols
    assert ("mixins.py", "QualifiedBase") not in symbols
    assert ("app.py", "NeverUsed") in symbols


def test_django_convention_files_in_package_are_entry_points(tmp_path):
    """apps.py, admin.py, context_processors.py inside a package are
    framework-loaded: neither file nor symbols ghost. A top-level
    admin.py with no package around it stays flaggable (control), and
    signals.py is not auto-loaded by Django, so it stays flaggable
    too."""
    _write = lambda rel, text: (
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True),
        (tmp_path / rel).write_text(text))
    _write("myapp/__init__.py", "")
    _write("myapp/apps.py",
           "class MyappConfig:\n    name = 'myapp'\n")
    _write("myapp/admin.py",
           "class ThingAdmin:\n    pass\n")
    _write("myapp/context_processors.py",
           "def flags(request):\n    return {}\n")
    _write("myapp/signals.py",
           "def on_save(sender):\n    return 1\n")
    _write("admin.py",
           "def stray_admin():\n    return 1\n")
    files, symbols = _ghost_sets(tmp_path)
    for rel in ("myapp/apps.py", "myapp/admin.py",
                "myapp/context_processors.py"):
        assert rel not in files, rel
        assert all(path != rel for path, _name in symbols), rel
    assert "myapp/signals.py" in files
    assert ("myapp/signals.py", "on_save") in symbols
    assert "admin.py" in files
    assert ("admin.py", "stray_admin") in symbols


def test_dotted_string_loading_marks_module_and_symbol_used(tmp_path):
    """A settings-style dotted string resolving to a real repo file
    keeps that file and the named symbol live. Controls: other
    symbols in the same file stay ghosts, a string resolving to
    nothing hides nothing, and a one-dot string never qualifies."""
    _write = lambda rel, text: (
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True),
        (tmp_path / rel).write_text(text))
    _write("pkg/__init__.py", "")
    _write("pkg/backends/__init__.py", "")
    _write("pkg/backends/redis.py",
           "class RedisCache:\n    pass\n"
           "\n"
           "class UnusedCache:\n    pass\n")
    _write("pkg/thing.py",
           "class Thing:\n    pass\n")
    _write("settings.py",
           "CACHES = {'default': "
           "{'BACKEND': 'pkg.backends.redis.RedisCache'}}\n"
           "EXTERNAL = 'nope.nothing.here.Thing'\n"
           "ONE_DOT = 'pkg.thing'\n")
    files, symbols = _ghost_sets(tmp_path)
    assert "pkg/backends/redis.py" not in files
    assert ("pkg/backends/redis.py", "RedisCache") not in symbols
    assert ("pkg/backends/redis.py", "UnusedCache") in symbols
    # One dot: not a settings path, so thing.py stays a ghost file.
    assert "pkg/thing.py" in files
    assert ("pkg/thing.py", "Thing") in symbols


def test_value_references_count_as_used(tmp_path):
    """A name referenced as a value is used: dict value, list element,
    assignment right side, imported and module-qualified forms. A
    class only named in a string key, and one never referenced at
    all, stay ghosts (controls)."""
    (tmp_path / "handlers.py").write_text(
        "class ZipHandler:\n    pass\n"
        "\n"
        "class TarHandler:\n    pass\n")
    (tmp_path / "app.py").write_text(
        "import handlers\n"
        "from handlers import ZipHandler\n"
        "\n"
        "class LocalHandler:\n    pass\n"
        "\n"
        "class ListedHandler:\n    pass\n"
        "\n"
        "class AssignedHandler:\n    pass\n"
        "\n"
        "class StringOnly:\n    pass\n"
        "\n"
        "class NeverUsed:\n    pass\n"
        "\n"
        "REGISTRY = {'zip': ZipHandler, 'tar': handlers.TarHandler,\n"
        "            'local': LocalHandler, 'StringOnly': 1}\n"
        "ALL = [ListedHandler]\n"
        "DEFAULT = AssignedHandler\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("handlers.py", "ZipHandler") not in symbols
    assert ("handlers.py", "TarHandler") not in symbols
    assert ("app.py", "LocalHandler") not in symbols
    assert ("app.py", "ListedHandler") not in symbols
    assert ("app.py", "AssignedHandler") not in symbols
    assert ("app.py", "StringOnly") in symbols
    assert ("app.py", "NeverUsed") in symbols


def test_tests_py_is_a_test_entry_point(tmp_path):
    """tests.py is discovered by the test runner like test_*.py:
    neither file nor symbols ghost. A lookalike name stays flaggable
    (control)."""
    _write = lambda rel, text: (
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True),
        (tmp_path / rel).write_text(text))
    _write("scripts/tests.py",
           "def test_smoke():\n    return 1\n")
    _write("scripts/mytests.py",
           "def helper():\n    return 1\n")
    files, symbols = _ghost_sets(tmp_path)
    assert "scripts/tests.py" not in files
    assert ("scripts/tests.py", "test_smoke") not in symbols
    assert "scripts/mytests.py" in files
    assert ("scripts/mytests.py", "helper") in symbols


def test_backend_base_py_is_framework_loaded(tmp_path):
    """backends/<name>/base.py is loaded by the framework's backend
    loader (the ENGINE string names the package, base.py is the
    convention inside it): neither file nor symbols ghost. A base.py
    elsewhere, and one directly under backends/, stay flaggable
    (controls)."""
    _write = lambda rel, text: (
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True),
        (tmp_path / rel).write_text(text))
    _write("db/backends/postgis/base.py",
           "class DatabaseWrapper:\n    pass\n")
    _write("db/backends/base.py",
           "class StrayBase:\n    pass\n")
    _write("other/base.py",
           "class OtherBase:\n    pass\n")
    files, symbols = _ghost_sets(tmp_path)
    assert "db/backends/postgis/base.py" not in files
    assert ("db/backends/postgis/base.py", "DatabaseWrapper") not in symbols
    assert "db/backends/base.py" in files
    assert ("db/backends/base.py", "StrayBase") in symbols
    assert "other/base.py" in files
    assert ("other/base.py", "OtherBase") in symbols


def _write_file(tmp_path, rel, text):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_angular_template_bindings_mark_members_used(tmp_path):
    """Angular templates bind component members by name: interpolation,
    property/event bindings, structural directives, and @if/@for
    control flow all count as uses of the matching local def. A name
    appearing only as plain template text, and a member the template
    never names, stay ghosts (controls). Inline templates count too."""
    _write_file(tmp_path, "widget.component.ts",
                "import { Component } from '@angular/core'\n"
                "@Component({selector: 'app-widget',\n"
                "  templateUrl: './widget.component.html'})\n"
                "export class WidgetComponent {\n"
                "  get displayName() { return 'x' }\n"
                "  onSave() {}\n"
                "  canEdit() { return true }\n"
                "  isReady() { return true }\n"
                "  items() { return [] }\n"
                "  plainText() {}\n"
                "  neverBound() {}\n"
                "}\n")
    _write_file(tmp_path, "widget.component.html",
                "<h1>{{ displayName }}</h1>\n"
                "<button (click)=\"onSave()\" [disabled]=\"!canEdit()\">"
                "plainText</button>\n"
                "@if (items().length > 0 && isReady()) { <p>ready</p> }\n"
                "@for (item of items(); track item.id) "
                "{ <span>{{ item.name }}</span> }\n")
    _write_file(tmp_path, "inline.component.ts",
                "import { Component } from '@angular/core'\n"
                "@Component({selector: 'app-inline',\n"
                "  template: '<p>{{ label() }}</p>'})\n"
                "export class InlineComponent {\n"
                "  label() { return 'y' }\n"
                "  unusedInline() {}\n"
                "}\n")
    _write_file(tmp_path, "base.component.ts",
                "export abstract class BaseComponent {\n"
                "  baseAction() {}\n"
                "  baseUnused() {}\n"
                "}\n")
    _write_file(tmp_path, "child.component.ts",
                "import { Component } from '@angular/core'\n"
                "import { BaseComponent } from './base.component'\n"
                "@Component({selector: 'app-child',\n"
                "  templateUrl: './child.component.html'})\n"
                "export class ChildComponent extends BaseComponent<unknown> {}\n")
    _write_file(tmp_path, "child.component.html",
                "<button (click)=\"baseAction()\">go</button>\n")
    _write_file(tmp_path, "main.ts",
                "import { WidgetComponent } from './widget.component'\n"
                "import { InlineComponent } from './inline.component'\n"
                "import { ChildComponent } from './child.component'\n"
                "console.log(WidgetComponent, InlineComponent, ChildComponent)\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("base.component.ts", "baseAction") not in symbols
    assert ("base.component.ts", "baseUnused") in symbols
    for name in ("displayName", "onSave", "canEdit", "isReady", "items"):
        assert ("widget.component.ts", name) not in symbols, name
    assert ("widget.component.ts", "plainText") in symbols
    assert ("widget.component.ts", "neverBound") in symbols
    assert ("inline.component.ts", "label") not in symbols
    assert ("inline.component.ts", "unusedInline") in symbols


def test_tsconfig_baseurl_and_paths_aliases_resolve(tmp_path):
    """tsconfig compilerOptions resolve bare imports: baseUrl makes
    'src/app/data' land under the config dir, paths patterns map
    '@app/*' onto real files, and extends inherits both. A module
    nobody imports stays a ghost file (control)."""
    _write_file(tmp_path, "ui/tsconfig.json",
                "{\n"
                "  // JSONC comments are legal in tsconfig\n"
                "  \"compilerOptions\": {\n"
                "    \"baseUrl\": \"./\",\n"
                "    \"paths\": {\"@app/*\": [\"src/app/*\"],},\n"
                "  },\n"
                "}\n")
    _write_file(tmp_path, "ui/tsconfig.app.json",
                "{\"extends\": \"./tsconfig.json\"}\n")
    _write_file(tmp_path, "ui/src/app/data.ts",
                "export function loadData() { return 1 }\n")
    _write_file(tmp_path, "ui/src/app/util.ts",
                "export function formatIt() { return 2 }\n")
    _write_file(tmp_path, "ui/src/app/orphan.ts",
                "export function orphanFn() { return 3 }\n")
    _write_file(tmp_path, "ui/src/main.ts",
                "import { loadData } from 'src/app/data'\n"
                "import { formatIt } from '@app/util'\n"
                "console.log(loadData(), formatIt())\n")
    files, symbols = _ghost_sets(tmp_path)
    assert "ui/src/app/data.ts" not in files
    assert ("ui/src/app/data.ts", "loadData") not in symbols
    assert "ui/src/app/util.ts" not in files
    assert ("ui/src/app/util.ts", "formatIt") not in symbols
    assert "ui/src/app/orphan.ts" in files
    assert ("ui/src/app/orphan.ts", "orphanFn") in symbols


def test_convention_hooks_are_not_ghosts(tmp_path):
    """Framework-invoked hooks are live: Django Meta inner classes,
    Angular ng* lifecycle methods, DRF validate_<field> and
    SerializerMethodField get_<field> hooks, and decorated JS methods
    (@ViewChild setters). Controls: a top-level Meta class, an
    ng-prefixed non-lifecycle method, validate_*/get_* without the
    DRF evidence in the file, and a Python ngOnInit all stay ghosts."""
    _write_file(tmp_path, "models.py",
                "class Document:\n"
                "    class Meta:\n"
                "        ordering = ['-created']\n"
                "\n"
                "class Meta:\n"
                "    pass\n")
    _write_file(tmp_path, "serializers.py",
                "from rest_framework import serializers\n"
                "\n"
                "class DocSerializer(serializers.Serializer):\n"
                "    display = serializers.SerializerMethodField()\n"
                "    def validate_name(self, value):\n"
                "        return value\n"
                "    def get_display(self, obj):\n"
                "        return str(obj)\n"
                "    def helper(self):\n"
                "        return 1\n")
    _write_file(tmp_path, "plain.py",
                "class Plain:\n"
                "    def validate_name(self, value):\n"
                "        return value\n"
                "    def get_display(self, obj):\n"
                "        return str(obj)\n"
                "    def ngOnInit(self):\n"
                "        return 1\n")
    _write_file(tmp_path, "widget.component.ts",
                "import { Component, ViewChild } from '@angular/core'\n"
                "@Component({selector: 'app-widget', template: ''})\n"
                "export class WidgetComponent {\n"
                "  @ViewChild('img') set pageImage(v: unknown) {}\n"
                "  ngOnInit() {}\n"
                "  ngOnDestroy() {}\n"
                "  ngHelper() {}\n"
                "}\n")
    _write_file(tmp_path, "main.ts",
                "import { WidgetComponent } from './widget.component'\n"
                "console.log(WidgetComponent)\n")
    _files, symbols = _ghost_sets(tmp_path)
    # Inner Meta live, top-level Meta ghost: exactly one Meta symbol
    # in the report list (the set above would hide a duplicate).
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    metas = [s for s in detect_ghosts(records, graph)["symbols"]
             if s["name"] == "Meta"]
    assert len(metas) == 1
    assert ("serializers.py", "validate_name") not in symbols
    assert ("serializers.py", "get_display") not in symbols
    assert ("serializers.py", "helper") in symbols
    assert ("plain.py", "validate_name") in symbols
    assert ("plain.py", "get_display") in symbols
    assert ("plain.py", "ngOnInit") in symbols
    assert ("widget.component.ts", "pageImage") not in symbols
    assert ("widget.component.ts", "ngOnInit") not in symbols
    assert ("widget.component.ts", "ngOnDestroy") not in symbols
    assert ("widget.component.ts", "ngHelper") in symbols


def test_graphene_arguments_inner_class_is_not_a_ghost(tmp_path):
    """graphene reads a Mutation's inner Arguments class by convention;
    nothing imports it, so it is live. Controls: an inner Arguments
    in a file with no graphene import, and a top-level Arguments in
    a graphene file, both stay ghosts."""
    _write_file(tmp_path, "mutations.py",
                "import graphene\n"
                "\n"
                "class CreateThing(graphene.Mutation):\n"
                "    class Arguments:\n"
                "        name = graphene.String()\n"
                "\n"
                "class Arguments:\n"
                "    pass\n")
    _write_file(tmp_path, "plain.py",
                "class Plain:\n"
                "    class Arguments:\n"
                "        pass\n")
    _files, symbols = _ghost_sets(tmp_path)
    assert ("mutations.py", "Arguments") in symbols
    assert ("plain.py", "Arguments") in symbols
    # Exactly two Arguments ghosts (the two controls); the inner
    # graphene one is live, which the set above would hide.
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    args = [s for s in detect_ghosts(records, graph)["symbols"]
            if s["name"] == "Arguments"]
    assert len(args) == 2


def test_config_named_files_are_entry_points(tmp_path):
    """Files named by tooling config are entry points: angular.json
    browser/polyfills/fileReplacements, jest setupFilesAfterEnv, and
    dotfile tool configs (.prettierrc.js). A file no config names and
    nothing imports stays a ghost (control)."""
    _write_file(tmp_path, "ui/angular.json",
                "{\"projects\": {\"app\": {\"architect\": {\"build\": "
                "{\"options\": {\"browser\": \"src/main.ts\", "
                "\"polyfills\": [\"src/polyfills.ts\"]}, "
                "\"configurations\": {\"e2e\": {\"fileReplacements\": "
                "[{\"replace\": \"src/environments/environment.ts\", "
                "\"with\": \"src/environments/environment.e2e.ts\"}]"
                "}}}}}}}\n")
    _write_file(tmp_path, "ui/jest.config.js",
                "module.exports = {\n"
                "  setupFilesAfterEnv: ['<rootDir>/setup-jest.ts'],\n"
                "}\n")
    _write_file(tmp_path, ".prettierrc.js",
                "module.exports = { semi: false }\n"
                "function prettierHelper() { return 1 }\n")
    _write_file(tmp_path, "ui/src/main.ts",
                "export function boot() { return 1 }\n")
    _write_file(tmp_path, "ui/src/polyfills.ts",
                "export function polyfill() { return 1 }\n")
    _write_file(tmp_path, "ui/src/environments/environment.ts",
                "export const environment = { prod: false }\n")
    _write_file(tmp_path, "ui/src/environments/environment.e2e.ts",
                "export const environment = { prod: false, e2e: true }\n")
    _write_file(tmp_path, "ui/setup-jest.ts",
                "export function setupJest() { return 1 }\n")
    _write_file(tmp_path, "ui/src/orphan.ts",
                "export function orphanFn() { return 1 }\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph, root=root)
    files = {_norm_path(f["path"]) for f in report["files"]}
    for rel in ("ui/src/main.ts", "ui/src/polyfills.ts",
                "ui/src/environments/environment.ts",
                "ui/src/environments/environment.e2e.ts",
                "ui/setup-jest.ts", ".prettierrc.js"):
        assert rel not in files, rel
    assert "ui/src/orphan.ts" in files


def test_saleor_false_positive_classes_are_not_ghosts(tmp_path):
    """Saleor daily run classes: dataloader batch_load, plugin
    dispatch by quoted name, dot-dir tooling, toml dotted paths.
    Controls: batch_load on a plain class, an unquoted plugin
    helper, a quoted method on a plain class, a private plugin
    method, and a plain unused module all stay ghosts."""
    _write_file(tmp_path, "loaders.py",
                "class DataLoader:\n"
                "    def batch_load(self, keys):\n"
                "        raise NotImplementedError\n"
                "\n"
                "class UserLoader(DataLoader):\n"
                "    def batch_load(self, keys):\n"
                "        return list(keys)\n"
                "\n"
                "class Plain:\n"
                "    def batch_load(self, keys):\n"
                "        return list(keys)\n"
                "    def account_confirmed(self, user):\n"
                "        return user\n")
    _write_file(tmp_path, "plugins.py",
                "class BasePlugin:\n"
                "    pass\n"
                "\n"
                "class WebhookPlugin(BasePlugin):\n"
                "    def account_confirmed(self, user):\n"
                "        return user\n"
                "    def unquoted_helper(self):\n"
                "        return 1\n"
                "    def _private_hook(self):\n"
                "        return 2\n"
                "\n"
                "def dispatch(plugin):\n"
                "    return getattr(plugin, \"account_confirmed\")\n"
                "    return getattr(plugin, \"_private_hook\")\n")
    _write_file(tmp_path, ".semgrep/rules/bad.py",
                "def rule_fixture():\n    return 1\n")
    _write_file(tmp_path, "app/schedulers.py",
                "class DatabaseScheduler:\n"
                "    def tick(self):\n"
                "        return 1\n")
    _write_file(tmp_path, "pyproject.toml",
                "[tool.demo]\n"
                "cmd = \"celery --scheduler "
                "app.schedulers.DatabaseScheduler\"\n")
    _write_file(tmp_path, "app/orphan.py",
                "def orphan_fn():\n    return 1\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph, root=root)
    files = {_norm_path(f["path"]) for f in report["files"]}
    symbols = {(_norm_path(s["path"]), s["name"])
               for s in report["symbols"]}
    assert ".semgrep/rules/bad.py" not in files
    assert (".semgrep/rules/bad.py", "rule_fixture") not in symbols
    assert "app/schedulers.py" not in files
    assert ("app/schedulers.py", "DatabaseScheduler") not in symbols
    assert ("plugins.py", "account_confirmed") not in symbols
    assert ("plugins.py", "unquoted_helper") in symbols
    assert ("plugins.py", "_private_hook") in symbols
    assert ("loaders.py", "account_confirmed") in symbols
    assert "app/orphan.py" in files
    assert ("app/orphan.py", "orphan_fn") in symbols
    # Exactly one batch_load ghost: DataLoader's own definition is
    # live by the same convention, UserLoader's is live, Plain's
    # control stays. The set above would hide duplicates.
    batch = [s for s in report["symbols"] if s["name"] == "batch_load"]
    assert len(batch) == 1
    assert _norm_path(batch[0]["path"]) == "loaders.py"


def test_saleor_round_two_false_positive_classes(tmp_path):
    """Saleor round two: framework hooks gated on ancestry
    (django-filter, graphene resolve, visitor, celery, Django
    auth/expression/router, translation), override dispatch and
    manager chaining with attribute-call evidence, union/subscript
    value references, class attribute access, Mutation Arguments
    without a graphene import, conftest symbols, nested-class
    override. Controls: same names on plain classes, a queryset
    method nobody calls, and a plain inner class stay ghosts."""
    _write_file(tmp_path, "hooks.py",
                "import django\n"
                "\n"
                "class FilterSet:\n"
                "    pass\n"
                "\n"
                "class ThingFilter(FilterSet):\n"
                "    search = 'thing_filter_search'\n"
                "    def filter_is_live(self, qs, name, value):\n"
                "        return qs\n"
                "    def thing_filter_search(self, qs, name, value):\n"
                "        return qs\n"
                "    def helper_method(self):\n"
                "        return 1\n"
                "\n"
                "class ObjectType:\n"
                "    pass\n"
                "\n"
                "class Queries(ObjectType):\n"
                "    def resolve_thing(self, info):\n"
                "        return 1\n"
                "\n"
                "class ValidationRule:\n"
                "    pass\n"
                "\n"
                "class CostRule(ValidationRule):\n"
                "    def enter_Field(self, node, *_a):\n"
                "        return node\n"
                "    def leave(self, node, *_a):\n"
                "        return node\n"
                "\n"
                "class Task:\n"
                "    pass\n"
                "\n"
                "class ExportTask(Task):\n"
                "    def on_success(self, retval, task_id, args, kwargs):\n"
                "        return retval\n"
                "\n"
                "class Router:\n"
                "    def db_for_write(self, model, **hints):\n"
                "        return 'default'\n"
                "\n"
                "class Translation:\n"
                "    def get_translated_keys(self):\n"
                "        return {}\n"
                "\n"
                "class ThingTranslation(Translation):\n"
                "    def get_translated_keys(self):\n"
                "        return {'name': self.name}\n")
    _write_file(tmp_path, "plain.py",
                "class Plain:\n"
                "    def filter_is_live(self, qs, name, value):\n"
                "        return qs\n"
                "    def resolve_thing(self, info):\n"
                "        return 2\n"
                "    def on_success(self, *args):\n"
                "        return 3\n"
                "    def db_for_write(self, model, **hints):\n"
                "        return 'other'\n")
    _write_file(tmp_path, "plain_router.py",
                "class Router:\n"
                "    def db_for_read(self, model, **hints):\n"
                "        return 'default'\n")
    _write_file(tmp_path, "models.py",
                "class QuerySet:\n"
                "    pass\n"
                "\n"
                "class ThingQuerySet(QuerySet):\n"
                "    def visible_to_user(self, user):\n"
                "        return self\n"
                "    def never_called_qs_method(self):\n"
                "        return self\n"
                "\n"
                "class Sortable:\n"
                "    def get_ordering_queryset(self):\n"
                "        raise NotImplementedError\n"
                "    def save(self):\n"
                "        return self.get_ordering_queryset()\n"
                "\n"
                "class Thing(Sortable):\n"
                "    def get_ordering_queryset(self):\n"
                "        return []\n"
                "\n"
                "def listing(qs, user):\n"
                "    return qs.visible_to_user(user)\n")
    _write_file(tmp_path, "refs.py",
                "from enum import Enum\n"
                "\n"
                "class Color(Enum):\n"
                "    RED = 'red'\n"
                "\n"
                "class HeaderBlock:\n"
                "    pass\n"
                "\n"
                "class ImageBlock:\n"
                "    pass\n"
                "\n"
                "BlockModel = HeaderBlock | ImageBlock\n"
                "REGISTRY = {Color.RED.value: (HeaderBlock)}\n"
                "\n"
                "class Schema:\n"
                "    @classmethod\n"
                "    def model_validate(cls, data):\n"
                "        return data\n"
                "\n"
                "def load(data):\n"
                "    return Schema.model_validate(data)\n"
                "\n"
                "class BaseMutation:\n"
                "    pass\n"
                "\n"
                "class CreateThing(BaseMutation):\n"
                "    class Arguments:\n"
                "        name = 'x'\n"
                "\n"
                "class PlainOuter:\n"
                "    class Arguments:\n"
                "        name = 'y'\n"
                "    class Inner:\n"
                "        pass\n")
    _write_file(tmp_path, "conftest.py",
                "class Custom:\n"
                "    def _fixture_teardown(self):\n"
                "        return 1\n")
    root = str(tmp_path)
    records = analyze(root)
    graph = build_graph(records)
    add_resolved_edges(graph, records, root)
    report = detect_ghosts(records, graph, root=root)
    symbols = {(_norm_path(s["path"]), s["name"])
               for s in report["symbols"]}
    for live in (("hooks.py", "thing_filter_search"),
                 ("hooks.py", "resolve_thing"),
                 ("hooks.py", "enter_Field"),
                 ("hooks.py", "leave"),
                 ("hooks.py", "on_success"),
                 ("hooks.py", "db_for_write"),
                 ("hooks.py", "get_translated_keys"),
                 ("models.py", "visible_to_user"),
                 ("models.py", "get_ordering_queryset"),
                 ("refs.py", "Color"),
                 ("refs.py", "HeaderBlock"),
                 ("refs.py", "ImageBlock"),
                 ("refs.py", "Schema"),
                 ("conftest.py", "_fixture_teardown")):
        assert live not in symbols, live
    # Controls stay ghosts. Duplicate names across classes in one
    # file collapse to one symbol node, so count the raw list where
    # a live hook and a plain control share a name and file.
    assert ("hooks.py", "helper_method") in symbols
    assert ("models.py", "never_called_qs_method") in symbols
    assert ("plain_router.py", "db_for_read") in symbols
    assert ("refs.py", "Inner") in symbols
    for control in (("plain.py", "filter_is_live"),
                    ("plain.py", "resolve_thing"),
                    ("plain.py", "on_success"),
                    ("plain.py", "db_for_write")):
        assert control in symbols, control
    names = [s["name"] for s in report["symbols"]]
    # Arguments: Mutation inner live, plain inner ghost.
    assert names.count("Arguments") == 1
