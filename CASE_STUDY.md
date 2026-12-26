# GhostCode Dogfood Case Study

Ship day, October 21. Before calling GhostCode done, I ran it on three
real repos: GhostCode itself, PRISM, and Spec2Run. All three are mine,
all three are actively maintained, and I know exactly what's dead in
them (almost nothing). That's what made the first run so useful.

## The embarrassing first run

The first analysis flagged **89% of GhostCode's own code as dead**,
including the FastAPI app entry point, the import resolver, and the
dead-code scorer itself. PRISM came back at 92% dead, Spec2Run at 72%.
The headline burn numbers ($5,981/year for GhostCode, $6,303 for PRISM)
were fiction.

A dead-code tool that flags live code is worse than no tool. So instead
of shipping, I spent the day hunting every false positive and fixing the
systematic ones. Thirteen classes, all verified with regression tests:

1. **Python src-layouts.** Repos with a `backend/` or `src/` directory
   keep absolute imports working via `sys.path`, but the resolver only
   tried the repo root. Every module looked unimported.
2. **`from app.routers import analyze`.** This imports the submodule
   *file*, not just the package. The file edge was missing, so every
   FastAPI router looked dead.
3. **Submodule attribute calls.** `from . import schema` then
   `schema.def_record()` resolved through the package `__init__`
   instead of the submodule file.
4. **Next.js framework entries.** Pages, layouts, and route handlers
   are never imported by name; the framework loads them by convention.
5. **Tooling configs and type declarations.** `next.config.mjs`,
   `tailwind.config.ts`, and `*.d.ts` files are consumed by tooling,
   not imports.
6. **`@/` path aliases.** The entire frontend imports via `@/lib/...`,
   which the resolver treated as an external package.
7. **Decorated functions.** FastAPI route handlers are registered by
   `@app.get`, never called by name.
8. **Default exports of entry files.** Next.js renders a page's default
   export; nothing imports it.
9. **Constructors and `d.ts` symbols.** Invoked by `new`, erased at
   compile time.
10. **Dynamic imports.** `next/dynamic(() => import("./Canvas"))`
    renders the default export.
11. **JSX references.** `<Progress />` and `onClick={onSelect}` are real
    references, including nested expressions.
12. **Call arguments.** `Depends(_limit)`, `Thread(target=_run)`,
    `addEventListener("keydown", onKey)` pass functions by reference.
13. **Returns and annotations.** `return _inner` and
    `def f(req: CodeRequest)` are uses, not dead code.

## After the fixes

| Repo | Files | Ghost LOC | Burn/year | File ghosts |
|------|-------|-----------|-----------|-------------|
| GhostCode | 82 | 1.0% | $53.53 | 0 in product code |
| PRISM | 50 | 0.8% | $30.82 | 0 |
| Spec2Run | 46 | 0.0% | $0.00 | 0 |

GhostCode's 4 remaining file ghosts are all in `backend/ingest/fixtures/`,
the tool's own test data with intentionally-dead code. Spec2Run came
back completely clean, which is the right answer for a one-week-old
codebase with no dead code.

## Real findings in PRISM

Two verified true positives, both confirmed by hand:

- **`warmIntentCache`** (`frontend/lib/api.ts`, 10 LOC, ~$5.75/year):
  exported, never imported anywhere in the frontend.
- **`list_intents`** (`backend/app/services/jobs.py`, 4 LOC, ~$3.20/year):
  method on the jobs service, never called.

Small numbers, but that's the point: these are clean repos, and the
tool now says so instead of inventing thousands of dollars in fake
savings.

## Measured accuracy (golden repos)

The dogfood story above is one run. Since v2 item 4 the accuracy
claim is a rerunnable number instead: six pinned fixture repos
(`py_app`, `js_app`, `py_receivers`, `js_receivers`, `js_framework`,
`js_monorepo`)
with hand-verified ghost sets in `backend/engines/golden.json`, scored
by one command (`python run_golden_eval.py` from `backend/`), with the
result checked in at `backend/engines/golden-results.json` and pinned
by a test so stale numbers cannot ship quietly.

Current checked-in result (manifest v1): file-level precision 1.000
and recall 1.000 (2 true positives, 0 false positives, 0 false
negatives), symbol-level precision 1.000 and recall 1.000 (29 true
positives, 0 false positives, 0 false negatives).

Honest caveat: these are GhostCode's own fixture repos, the ones the
analyzer grew up on, so 1.000 proves the pinned patterns stay fixed,
not that unseen repos score the same. Adding one or two outside
open-source repos to the golden set is still an open call.

## Known limitations (v1)

Documented, not hidden:

- Methods called on receivers the analyzer can't track
  (`app.state.x.allow()`): chained attribute receivers are still
  open. Plain annotated receivers (`store.create()` where `store` is
  annotated as Store) resolve since v2 item 1 slice 1, and plain
  assignment receivers (`store = Store()`,
  `const store = new Store()`) since slice 2, for Python and
  TypeScript, whether the class is defined in the same file or
  imported by name. Every pattern above is pinned by regression
  fixtures under backend/ingest/fixtures/ (`py_receivers`,
  `js_receivers`), asserting the exact ghost sets including the two
  controls that must stay unresolved; the py_app and js_app ghost
  sets are unchanged. Self-attribute receivers also resolve:
  `self.store = Store()` (or an annotated constructor parameter
  stored on `self`) makes `self.store.create()` chase to
  Store.create, while a lowercase factory stored on `self` records
  no type. Framework-loaded convention directories (`static/`,
  `locale/`, `migrations/`, `templatetags/`,
  `management/commands/`) are entry points, file and symbols alike,
  and Python `__all__` names count as declared public API. The
  report stage is capped at large-repo scale: circular-import
  enumeration stops at the report cap instead of materializing
  every cycle, and quoted-name evidence for confidence scoring is
  extracted once into a set instead of a regex scan per ghost.
  Base classes count as used by their subclasses (same file,
  imported, or module-qualified), Django convention files inside a
  package (`apps.py`, `admin.py`, `context_processors.py`) are
  framework-loaded entry points, and settings-style dotted-path
  strings (`"pkg.backends.redis.RedisCache"`) mark the resolved
  module and named symbol used, but only when the string resolves
  to a real repo file; a string pointing nowhere hides nothing.
  Names referenced as values count as used (dict/object values,
  list/array elements, assignment right sides, default parameter
  values, bare decorators), while names inside a JS export surface
  stay flaggable so unused-export detection keeps working.
  `tests.py` is a test entry point like `test_*.py`, and
  `backends/<name>/base.py` is framework-loaded when a settings
  string names the backend package. Angular template bindings
  (interpolation, property/event/structural bindings, `@if`/`@for`
  control flow, inline or via `templateUrl`) count as uses of the
  component members they name, including members inherited from a
  base class whose subclass shares the template; plain template
  text naming a member does not. tsconfig `compilerOptions`
  `baseUrl` and `paths` aliases resolve bare imports (JSONC and
  `extends` included, ancestor configs only, every candidate probed
  on disk). Convention hooks are live: Django `Meta` inner classes,
  Angular `ng*` lifecycle methods, DRF `validate_<field>` and
  SerializerMethodField `get_<field>` hooks gated on DRF evidence
  in the file, and decorated JS methods. Files named by tooling
  config (`angular.json` entries and fileReplacements, jest/vitest
  `setupFiles`, dotfile configs like `.prettierrc.js`) are entry
  points. On Paperless-ngx these took ghost files from 17 to 0 and
  ghost symbols from 696 to 197; a hand-judged random 30 of the
  remainder was 29 false positives (getter property access,
  base-class dispatch, interface hooks, untyped receivers) and 1
  true positive.
- React lifecycle methods (`render`, `getDerivedStateFromError`) now
  resolve since v2 item 2 slice 1: a method in the React lifecycle
  set is live when its class extends `React.Component` /
  `React.PureComponent`, or a bare `Component` / `PureComponent`
  with a `react` import in the file. The same method name on a
  non-component class stays flaggable, pinned by tests. Anonymous
  default-export class components (no class name to match) are still
  open. Framework config methods (`rewrites()`, `redirects()`,
  `headers()` in `next.config.js`) now resolve since v2 item 2
  slice 2: a method in the Next.js config set is live in a
  `next.config.*` file, while the same name elsewhere, and any other
  method in the config, stay flaggable, pinned by tests. Both rules
  are pinned end to end since v2 item 2 slice 3 by the
  `js_framework` fixture repo (React class components plus a custom
  next.config, zero framework false positives in its exact ghost
  set).
- Monorepo layouts resolve per package since v2 item 6: workspace
  packages are detected from the root package.json (or multiple
  top-level packages), a bare import of a package by name
  (`@acme/core`, subpaths included) lands on that package's source
  entry, and barrel re-exports (`export { x } from ...`,
  `export * from ...`) chase to the definition. Pinned end to end
  by the `js_monorepo` fixture repo (two packages, cross-package
  imports by name and subpath, zero cross-package false ghosts,
  unused exports in each package still flagged). Still open:
  exports subpath patterns. tsconfig `baseUrl`/`paths` aliases
  resolve since the Paperless-ngx precision pass above.

## The takeaway

The first run was the most valuable test GhostCode ever had. A tool
that can't survive its own codebase can't be trusted on anyone else's.
The thirteen fixes above are all covered by regression tests, and the
fixture suite (which pins the known ghost sets) stayed green through
every one of them.
