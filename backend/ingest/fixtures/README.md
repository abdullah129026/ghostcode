# Ghost fixtures

Tiny fixture repos with KNOWN ghost sets. `test_graph.py` asserts the exact
sets end to end (`analyze` -> `build_graph` -> `add_resolved_edges` ->
`detect_ghosts`). If you change resolution or entry rules, these tests
tell you what moved. A false positive here is the most embarrassing
failure this project can have, so the fixtures pin the judgment calls:

## Rules pinned by py_app

- `main.py` is an entry point because of its `__main__` guard, not
  because something imports it.
- `utils.stale` is a ghost: defined, never called, never imported.
- `dead.forgotten` is NOT a ghost: `main.py` does
  `from dead import forgotten` and never calls it, but an imported name
  counts as used. Deleting it means touching the importer, so it is
  never a safe auto-delete. Unused-import linting is a different tool.
- `truly_dead.py` is a file ghost (nothing imports it) and `gone` is a
  symbol ghost.
- `pkg/__init__.py` re-exports `api` from `.core`: the re-export chain
  resolves, so `pkg.core.api` is live (called from `main.py`) while
  `pkg.core.internal` is a ghost.
- Importing `pkg.mod` also links `pkg/__init__.py` (importing a
  submodule executes the package), so barrel files are never ghosts.

Expected: files = {`truly_dead.py`};
symbols = {`utils.py::stale`, `pkg/core.py::internal`, `truly_dead.py::gone`}.

## Rules pinned by js_app

- `index.js` is an entry point by the root-index convention.
- `lib.unused` is a ghost: exported but never called. Exported does not
  mean live; v1 is app-oriented.
- `lib.test.js` is an entry point (test file); its `test()` calls do not
  need resolution.
- `view.js`'s default-exported `render` resolves through
  `import render from "./view.js"`.
- `cjs.js` pins CommonJS interop: `const { parse } = require("./cjs.js")`
  keeps `parse` live; `stringify` (in `module.exports = {...}` but never
  required by name) is a ghost.
- `lazy.js` has no static importers but is loaded via dynamic
  `import("./lazy.js")` with a literal specifier, so it stays live.
- `orphan.js` is a file ghost and `lost` is a symbol ghost.

Expected: files = {`orphan.js`};
symbols = {`lib.js::unused`, `cjs.js::stringify`, `orphan.js::lost`}.

## Rules pinned by py_receivers

One small repo per receiver pattern (v2 item 1), each store class in
its own file so a broken pattern cannot hide behind another pattern
calling the same method name. `main.py` imports every pattern module
so none of them is a file ghost.

- `same.py`: annotated receiver in the same file (`store: Store`, then
  `store.create()` keeps `create` live, `delete` is a ghost).
- `imported.py` + `imported_store.py`: annotated receiver via
  from-import.
- `qualified.py` + `qualified_store.py`: module-qualified annotation
  (`s: qualified_store.Store`).
- `assigned.py` + `assigned_store.py`: assignment-tracked receiver
  (`store = Store()`).
- `chained.py` + `chained_store.py`: chained assignment
  (`a = b = Store()`, both `a.create()` and `b.create()` resolve).
- `factory.py` + `factory_store.py`: control, a lowercase factory
  (`store = make_store()`) records no type, so `create` stays a ghost.
- `chained_attr.py` + `state.py`: control, `app.state.x.allow()` is a
  documented open pattern, so `allow` stays a ghost.

Expected: files = {};
symbols = {`same.py::delete`, `imported_store.py::delete`,
`qualified_store.py::delete`, `assigned_store.py::delete`,
`chained_store.py::delete`, `factory_store.py::create`,
`factory_store.py::delete`, `state.py::allow`}.

## Rules pinned by js_receivers

Same shape as py_receivers, for JS/TS (v2 item 1). `index.js` is an
entry point by the root-index convention and imports every pattern
module.

- `const.js` + `constStore.js`: `const store = new Store()`.
- `bare.js` + `bareStore.js`: bare assignment `store = new Store()`.
- `typed.ts` + `typedStore.ts`: annotated parameter (`store: Store`).
- `factory.js` + `factoryStore.js`: control, `createStore()` without
  `new` records no type, so `create` stays a ghost.
- `chained.js` + `app.js` + `state.js`: control,
  `app.state.x.allow()` is a documented open pattern, so `allow`
  stays a ghost.

Expected: files = {};
symbols = {`constStore.js::delete`, `bareStore.js::delete`,
`factoryStore.js::create`, `factoryStore.js::delete`,
`typedStore.ts::delete`, `state.js::allow`}.

## Rules pinned by js_framework

One small app (v2 item 2) with React class components and a custom
next.config, so the framework rules are pinned end to end instead of
only in tmp-path unit tests. `index.js` is an entry point by the
root-index convention and imports the component file and the router;
`next.config.js` is an entry by framework rule.

- `components.tsx`: `Boundary extends React.Component` and
  `Page extends Component` (with a react import) are component
  classes, so `getDerivedStateFromError`, `componentDidCatch`,
  `componentDidMount`, and `render` on them are live. `helper` on
  Boundary is still a ghost. `Renderer` and `Custom extends Widget`
  are not components, so their `render` methods stay ghosts, and the
  unexported unused classes themselves are ghosts too.
- `next.config.js`: `rewrites`, `redirects`, and `headers` are live;
  `helper` in the same object is a ghost.
- `lib/router.js`: control, `rewrites` in any other file stays a
  ghost.

Expected: files = {};
symbols = {`components.tsx::Custom`, `components.tsx::Renderer`,
`components.tsx::helper`, `components.tsx::render` (x2, one per
non-component class), `lib/router.js::rewrites`,
`next.config.js::helper`}.

## Rules pinned by js_monorepo

A two-package monorepo (v2 item 6): root `package.json` declares
`workspaces: ["packages/*", "apps/*"]`, `apps/web` imports
`packages/core` (`@acme/core`) by package name, and
`apps/web/src/main.ts` is an entry point because it defines nothing
and only calls.

- `import { greet } from "@acme/core"`: core's `package.json` main
  points at `dist/index.js`, a build output not in the checkout, so
  resolution lands on `packages/core/src/index.ts` and chases the
  barrel re-export (`export { greet } from "./greet"`) to the
  definition. `greet` is live, no cross-package false ghost.
- `import { util } from "@acme/core/src/util"`: the subpath probes
  inside the package, so `util` is live even though the barrel does
  not re-export it.
- `import { render } from "./render"`: the relative import inside
  the web package resolves as usual, so `render` is live.
- Controls: `unused` in `packages/core/src/greet.ts` and `unused`
  in `apps/web/src/render.ts` are exported but never imported, so
  both stay ghosts. Resolving a package by name must not make the
  whole package live.

Expected: files = {};
symbols = {`apps/web/src/render.ts::unused`,
`packages/core/src/greet.ts::unused`}.
