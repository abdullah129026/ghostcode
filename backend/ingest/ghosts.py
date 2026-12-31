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
  not-found/template/default/middleware, root/src instrumentation and
  proxy) including their framework-invoked named exports (route
  handlers, generateMetadata), `*.config.*` tooling configs,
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
  inner classes, graphene `Arguments` inner classes (gated on a
  graphene import in the file), Angular `ng*` lifecycle methods, DRF
  `validate_<field>` / SerializerMethodField `get_<field>` hooks
  (gated on DRF evidence in the file), and decorated JS methods.
- Files named by tooling config (angular.json entries and
  fileReplacements, jest/vitest setupFiles, package.json jest
  setup, dotfile tool configs like `.prettierrc.js`) are entry
  points when the caller passes the checkout root. A dotted module
  path in a `.toml` config (a celery `--scheduler pkg.mod.Class`
  command) names its module file the same way.
- Files under a dot-directory (`.semgrep/`, `.claude/`, `.github/`)
  are tooling fixtures and scripts the tool loads by path, never
  shipped app code, so neither file nor symbols ghost.
- `batch_load` on a DataLoader subclass is invoked by the loader
  base class, and a public method on a `*Plugin`/`*Interface`
  subclass whose name appears as a quoted dispatch string in
  production source (`getattr(plugin, "account_confirmed")` style
  registries) is invoked by that dispatch, never called by name.
- Framework hooks gated on ancestry: django-filter `filter_*`,
  graphene `resolve_*`, graphql-core visitor `enter`/`leave`,
  Celery task callbacks, Django field/expression/auth/router
  hooks, and the translation interface. Override dispatch and
  manager chaining (`self.name()` in a base, `qs.name()` on an
  untyped receiver) count when the name is attribute-called in
  production and the ancestry matches; no call evidence, no pass.
"""

import fnmatch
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


# Next.js invokes these named exports by convention; nothing imports
# them (Umami dogfood 2026-12-31: 158 route handlers flagged).
_NEXT_NAMED_ENTRY_EXPORTS = {
    "route": {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
              "OPTIONS"},
    "page": {"generateMetadata", "generateStaticParams",
             "generateViewport"},
    "layout": {"generateMetadata", "generateStaticParams",
               "generateViewport"},
    "middleware": {"middleware"},
    "proxy": {"proxy"},
    "instrumentation": {"register", "onRequestError"},
}


def _is_next_named_entry_export(path, name, record):
    """True for a framework-invoked named export of a Next.js special
    file. The export evidence keeps a same-named local helper, and a
    verb exported from an ordinary module, flaggable. instrumentation
    and proxy are only loaded from the root or src/, so the same
    filename elsewhere stays flaggable."""
    if name not in record.get("exports", ()):
        return False
    parts = _parts(path)
    stem, dot, ext = parts[-1].rpartition(".")
    if not dot or ext not in _JS_EXTENSIONS:
        return False
    if stem in ("instrumentation", "proxy") and not (
            len(parts) == 1 or parts[:-1] == ["src"]):
        return False
    return name in _NEXT_NAMED_ENTRY_EXPORTS.get(stem, ())


def _is_next_root_special(path):
    """instrumentation/proxy at the root or in src/: Next.js loads
    them by path, never by import."""
    parts = _parts(path)
    stem, dot, ext = parts[-1].rpartition(".")
    return (dot and ext in _JS_EXTENSIONS
            and stem in ("instrumentation", "proxy")
            and (len(parts) == 1 or parts[:-1] == ["src"]))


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


def _graphene_evidence(record):
    """True when the file imports graphene (or graphene_django).

    The gate that keeps the Arguments inner-class rule honest: an
    inner class named Arguments in a plain Python file with no
    graphene in sight stays flaggable.
    """
    for imp in record.get("imports", ()):
        module = imp.get("module") or ""
        if module.split(".")[0] in ("graphene", "graphene_django"):
            return True
    return False


def _is_dot_dir_tooling(path):
    """True for a file under a dot-directory (.semgrep/, .claude/).

    Hidden dirs hold tooling rules, agent skills, and CI scripts the
    tool loads by path; they are not shipped application code, so
    flagging them as dead app code is always a false positive. A
    dotfile at the root is not a dot-directory and keeps its own
    rules above.
    """
    return any(len(part) > 1 and part.startswith(".")
               for part in _parts(path)[:-1])


def _class_bases_by_name(records):
    bases = {}
    for record in records:
        for definition in record["defs"]:
            if definition["kind"] == "class":
                bases.setdefault(definition["name"], set()).update(
                    definition.get("bases") or ())
    return bases


def _ancestry_base_names(parent, bases_by_name):
    """Base class names (last dotted component) above `parent`.

    Transitive by class name, cycle-safe. Name collisions across
    modules can widen the set, so callers gate on a specific method
    name plus a specific base suffix, never on ancestry alone.
    """
    seen, queue = set(), [parent]
    found = {parent.rsplit(".", 1)[-1]} if parent else set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        for base in bases_by_name.get(name, ()):
            leaf = base.rsplit(".", 1)[-1]
            found.add(leaf)
            queue.append(leaf)
    return found


_QUOTED_IDENT_RE = re.compile(r"""['"]([A-Za-z_][A-Za-z0-9_]*)['"]""")
_DISPATCH_SCAN_EXTS = (".py", ".toml", ".json", ".yaml", ".yml")


def _quoted_dispatch_names(root):
    """Identifiers quoted as strings in production source/config.

    Plugin registries dispatch by string name
    (`getattr(plugin, method_name)` with `"account_confirmed"`
    passed in), so the quoted name is the only call evidence.
    Test files are excluded: a name quoted only in a test patch
    target is not production dispatch. Bounded like the config
    scan; no root, no evidence, nothing is hidden.
    """
    names = set()
    if not root or not os.path.isdir(root):
        return names
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".")
            and d not in _TEST_DIRNAMES)
        for filename in sorted(filenames):
            if not filename.endswith(_DISPATCH_SCAN_EXTS):
                continue
            if _is_test_file(filename):
                continue
            abspath = os.path.join(dirpath, filename)
            try:
                if os.path.getsize(abspath) > _MAX_CONFIG_BYTES:
                    continue
                with open(abspath, encoding="utf-8",
                          errors="replace") as handle:
                    names.update(_QUOTED_IDENT_RE.findall(handle.read()))
            except OSError:
                continue
    return names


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
            is_toml = filename.endswith(".toml")
            if not (is_angular or is_package or is_test_config
                    or is_toml):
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
            if is_toml:
                # Dotted module paths in toml commands/settings
                # (celery --scheduler pkg.mod.Class) load that
                # module by string. Only prefixes resolving to a
                # real record count; other dotted text hides
                # nothing.
                for dotted in re.findall(
                        r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_]"
                        r"[A-Za-z0-9_]*)+", text):
                    parts = dotted.split(".")
                    for cut in range(len(parts), 1, -1):
                        stem = "/".join(parts[:cut])
                        for candidate in (stem + ".py",
                                          stem + "/__init__.py"):
                            if candidate in known_paths:
                                entries.add(candidate)
                continue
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
        elif _is_dot_dir_tooling(path):
            # Tooling fixtures/scripts under a hidden dir, loaded
            # by the tool by path, never imported.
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
                or _is_framework_entry(base) or _is_tool_config(base)
                or _is_next_root_special(path)):
            entries.add(path)
        elif not record["defs"] and record["calls"]:
            entries.add(path)
    return entries


# Framework hook names by the ancestry that marks the framework
# class. Each set is exact: a same-named method on a plain class
# stays flaggable, and a differently named method on the framework
# class stays flaggable.
_HOOKS_BY_ANCESTRY = (
    # graphene: ObjectType/Mutation fields resolve by name.
    ({"ObjectType", "Interface"}, lambda n: n.startswith("resolve_")),
    # graphql-core validation rules: visitor enter/leave hooks.
    ({"ValidationRule"},
     lambda n: n in ("enter", "leave")
     or n.startswith(("enter_", "leave_"))),
    # Celery task lifecycle callbacks.
    ({"Task"}, lambda n: n in ("on_success", "on_failure",
                               "on_retry", "after_return")),
    # Django form fields.
    ({"ChoiceField", "MultipleChoiceField", "Field", "JSONField",
      "CharField", "IntegerField", "BooleanField"},
     lambda n: n in ("valid_value", "to_python", "get_prep_value",
                     "get_db_prep_save", "from_db_value")),
    # Django query expressions and lookups.
    ({"Expression", "IContains", "SearchVectorCombinable"},
     lambda n: n in ("as_sql", "as_postgresql", "as_mysql",
                     "as_sqlite", "as_oracle",
                     "get_source_expressions",
                     "set_source_expressions", "_combine")),
    # Django auth backends and user/permission mixins.
    ({"BaseBackend", "AbstractBaseUser", "PermissionsMixin"},
     lambda n: n in ("authenticate", "get_user", "get_short_name",
                     "get_full_name", "natural_key", "has_perm",
                     "has_perms", "has_module_perms",
                     "get_group_permissions", "get_all_permissions",
                     "get_user_permissions", "_get_group_permissions",
                     "_get_user_permissions")),
    # Duck-typed auth interface on a model (App.has_perms and kin):
    # Django calls these on whatever user-like object it is handed.
    ({"Model"},
     lambda n: n in ("has_perm", "has_perms", "has_module_perms",
                     "get_group_permissions", "get_all_permissions",
                     "get_user_permissions")),
    ({"ASGIHandler", "WSGIHandler"}, lambda n: n == "handle"),
    ({"LazyObject"}, lambda n: n == "_setup"),
    ({"BaseTokenGenerator"}, lambda n: n == "_make_hash_value"),
    # Translation interface: subclasses fill these in, callers call
    # them on the base type.
    ({"Translation"},
     lambda n: n in ("get_translated_keys",
                     "get_translated_object_id",
                     "get_translation_context")),
)

# Names too generic for attribute-call evidence to mean anything:
# every dict and cache has a clear(), every app config a ready().
_GENERIC_METHOD_NAMES = {"clear", "size", "ready", "enabled",
                         "reset", "delete", "save", "close", "open",
                         "get", "set", "add", "remove", "update"}

# Django database router hooks: no base class to gate on, so the
# exact names plus a django import in the file are the gate.
_ROUTER_HOOKS = {"db_for_read", "db_for_write", "allow_relation",
                 "allow_migrate"}


def _def_bases(record, name, parent):
    for definition in record.get("defs", ()):
        if (definition["kind"] == "class"
                and definition["name"] == name
                and definition.get("parent") == parent):
            return definition.get("bases") or ()
    return ()


def _file_contains(root, path, needle):
    try:
        with open(os.path.join(root, path), encoding="utf-8",
                  errors="replace") as handle:
            return needle in handle.read()
    except OSError:
        return False


def _is_convention_method(name, ancestry, dispatch_names, record):
    """True for a framework-invoked method, gated on ancestry."""
    if name in ("batch_load", "batch_load_fn") and any(
            base.endswith("Loader") for base in ancestry):
        return True
    if (not name.startswith("_") and name in dispatch_names
            and any(base.endswith(("Plugin", "Interface"))
                    for base in ancestry)):
        return True
    if "FilterSet" in ancestry and (
            name.startswith("filter_") or name in dispatch_names):
        # django-filter invokes filter_<field> by convention, and
        # other methods by the quoted method="name" declaration.
        return True
    if name in _ROUTER_HOOKS and any(
            (imp.get("module") or "").split(".")[0] == "django"
            for imp in record.get("imports", ())):
        return True
    return any(ancestry & bases and matches(name)
               for bases, matches in _HOOKS_BY_ANCESTRY)


def live_symbols(records, graph, root=None):
    """Symbol node ids that are live regardless of incoming edges."""
    index = graph.graph.get("symbol_index", {})
    by_path = {r["path"]: r for r in records}
    tests = {path for path in by_path
             if _is_test_file(path)
             or _parts(path)[-1] == "conftest.py"}
    entries = entry_files(records, root)
    config_entries = _config_named_entries(root, set(by_path))
    react_components = _react_component_classes(records)
    bases_by_name = _class_bases_by_name(records)
    dispatch_names = _quoted_dispatch_names(root)
    # Per-node convention hooks, precomputed so the elif chain below
    # only claims symbols that truly match: a quoted method on a
    # plain class must still fall through to the decorated/export
    # rules instead of being claimed and then dropped.
    # Attribute-call evidence from production records: `x.name()`
    # somewhere, receiver type unknown. Combined with an override
    # or a manager/model ancestry below, it is the call form these
    # methods are normally invoked through.
    attr_call_names = {
        call["name"] for record in records
        if not _is_test_file(record["path"])
        for call in record.get("calls", ())
        if call.get("receiver") is not None}
    classes_defining = {}
    for record in records:
        for definition in record["defs"]:
            if definition["kind"] == "method" and definition.get(
                    "parent"):
                classes_defining.setdefault(
                    definition["name"], set()).add(
                        definition["parent"])
    convention_live = set()
    for (path, kind, name), ids in index.items():
        if kind != "method" or by_path.get(path, {}).get(
                "language") != "python":
            continue
        record = by_path.get(path, {})
        for sid in ids:
            parent = graph.nodes[sid].get("parent")
            ancestry = _ancestry_base_names(parent, bases_by_name)
            if _is_convention_method(name, ancestry, dispatch_names,
                                     record):
                convention_live.add(sid)
            elif (name.startswith("preprocess_")
                  and name[11:].isupper() and root
                  and _file_contains(root, path, "preprocess_{")):
                # getattr(self, f"preprocess_{format}") dispatch:
                # the f-string prefix in the same file is the
                # evidence; an uppercase-suffix helper without it
                # stays flaggable.
                convention_live.add(sid)
            elif (name in attr_call_names
                  and ("_" in name
                       or (ancestry & {"QuerySet", "Manager"}
                           and name not in _GENERIC_METHOD_NAMES))
                  and (ancestry & {"QuerySet", "Manager", "Model",
                                   "BasePlugin"}
                       or (ancestry - {parent})
                       & classes_defining.get(name, set()))):
                # Override dispatch and manager chaining: the base
                # class calls `self.name()`, or callers chain
                # `Model.objects.name()` / `qs.name()` on an untyped
                # receiver, so no resolved edge points at the
                # override. The name being called on an attribute
                # somewhere in production, plus the ancestry, is
                # the evidence. A same-named method with no call
                # evidence anywhere stays flaggable.
                convention_live.add(sid)
    # Decorated defs are live unconditionally, added before the
    # elif chain: a subset rule above (convention hooks, Meta,
    # Arguments) claiming some same-name nodes in a file must not
    # block the decorated rule for the rest.
    live = {node for node, attrs in graph.nodes(data=True)
            if attrs.get("kind") == "symbol"
            and attrs.get("decorated")}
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
        elif (_kind == "class" and name == "Arguments"
              and by_path.get(path, {}).get("language") == "python"):
            # graphene reads a Mutation's inner Arguments class by
            # convention to build the input fields; nothing imports
            # it. Per node, gated on a graphene import in the file
            # or a Mutation ancestry for the parent (the mutation
            # base often lives in another module, so the file itself
            # may never import graphene): a top-level Arguments, or
            # one inside a plain class, stays flaggable.
            live.update(
                sid for sid in ids
                if graph.nodes[sid].get("parent")
                and (_graphene_evidence(by_path.get(path, {}))
                     or any(base.endswith("Mutation") for base in
                            _ancestry_base_names(
                                graph.nodes[sid].get("parent"),
                                bases_by_name))))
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
        elif _is_dot_dir_tooling(path):
            # Tooling under a hidden dir: the tool invokes these
            # by path, no import or call edge points at them.
            live.update(ids)
        elif any(sid in convention_live for sid in ids):
            # DataLoader batch_load and plugin/interface dispatch
            # by quoted string name, precomputed per node above.
            live.update(sid for sid in ids if sid in convention_live)
        elif path in tests:
            # Test functions are discovered by the runner, not called
            # in code; without this every test would be a ghost.
            live.update(ids)
        elif (_kind == "class" and name in dispatch_names
              and any("Model" in _ancestry_base_names(
                  name, bases_by_name) for _sid in ids)):
            # Named by a quoted string in production source, the
            # Django through="PromotionRule_Variants" shape: the
            # framework resolves the model by that name. A quoted
            # plain class with no model ancestry stays flaggable.
            live.update(ids)
        elif _kind == "class" and any(
                graph.nodes[sid].get("parent")
                and any(base.rsplit(".", 1)[-1] == name and "." in base
                        for base in _def_bases(by_path.get(path, {}),
                                               name,
                                               graph.nodes[sid].get(
                                                   "parent")))
                for sid in ids):
            # Nested-class override: `class Spec(NpmSpec): class
            # Parser(NpmSpec.Parser)` replaces the base's inner
            # class, which the base reads by convention. A plain
            # inner class with no such base stays flaggable.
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
        elif _is_next_named_entry_export(
                path, name, by_path.get(path, {})):
            # Next.js invokes route handlers, generateMetadata and
            # friends by exported name; no import edge points at them.
            live.update(ids)
        elif (path in entries
              and by_path.get(path, {}).get("default_export") == name):
            # Framework-invoked entry exports (Next.js pages/layouts):
            # the runner renders the default export, nothing imports it.
            live.update(ids)
    return live


_SUPPRESS_RE = re.compile(r"(?:#|//)\s*ghostcode:\s*ignore\b")


def _suppressed_lines(root, path, cache):
    """1-based lines carrying a `ghostcode: ignore` comment."""
    if path not in cache:
        lines = set()
        if root:
            try:
                with open(os.path.join(root, path), encoding="utf-8",
                          errors="replace") as handle:
                    for number, line in enumerate(handle, 1):
                        if _SUPPRESS_RE.search(line):
                            lines.add(number)
            except OSError:
                pass
        cache[path] = lines
    return cache[path]


def _matches_any(value, patterns):
    return any(fnmatch.fnmatch(value or "", pattern)
               for pattern in patterns)


def _reachable_files(graph, entries):
    """Files reachable from entry points via resolved imports."""
    reachable = {file_id(path) for path in entries}
    queue = list(reachable)
    while queue:
        node = queue.pop()
        if not graph.has_node(node):
            continue
        for _src, dst, data in graph.out_edges(node, data=True):
            if (data.get("type") == "imports_resolved"
                    and dst not in reachable):
                reachable.add(dst)
                queue.append(dst)
    return reachable


def _report_entry(node, attrs, reason):
    return {"id": node, "path": attrs.get("file"),
            "kind": attrs.get("sym_kind"), "name": attrs.get("name"),
            "reason": reason}


def _same_file_dead_callers(record, name, node, dead, node_by_def):
    """Dead same-file symbols enclosing every call site of `name`.

    Call edges are file -> symbol, so which symbol calls a same-file
    helper only exists in call-site lines against def spans. Returns
    the enclosing dead symbols' names, or None when any site may run
    live: module/class-body sites run at import, a site on a def
    line is ambiguous (default argument vs one-line body), and a
    site inside a symbol not already known dead blocks. Recursion
    alone does not keep a symbol alive.
    # ponytail: name-matched sites; mutual recursion with no ghost
    # entry and dead callers in other reachable files stay missed,
    # a false negative in the safe direction.
    """
    sites = [call for call in record.get("calls", ())
             if call.get("name") == name
             or name in call.get("args", ())]
    if not sites:
        return None
    callers = set()
    for site in sites:
        line = site.get("lineno") or 0
        enclosing = [d for d in record.get("defs", ())
                     if d["lineno"] < line <= (d.get("end_lineno") or 0)]
        if not enclosing:
            return None
        inner = max(enclosing, key=lambda d: d["lineno"])
        if inner["kind"] == "class":
            return None
        owner = node_by_def.get(
            (record["path"], inner["lineno"], inner["name"]))
        if owner == node:
            continue
        if owner not in dead:
            return None
        callers.add(inner["name"])
    return sorted(callers) or None


def detect_ghosts(records, graph, root=None, config=None):
    """Return the versioned ghost report for a resolved graph.

    root, when given, is the checkout the records came from: tooling
    config inside it (angular.json, jest setup) names entry points
    no import ever points at, and `ghostcode: ignore` suppression
    comments are read from its sources. config is the
    [tool.ghostcode] dict (ingest.config.load_config): exclude path
    globs and ignore_names symbol globs silence known false
    positives. chain_dead is a separate, lower-confidence tier:
    symbols with callers, but every caller is unreachable from any
    entry point (caller and own file unreachable, or same-file
    call sites only inside already-dead symbols), so deleting the
    ghosts above them orphans them next. Entry-set completeness is
    load-bearing there, which is why it never merges into symbols.
    """
    config = config or {}
    exclude = config.get("exclude", ())
    ignore_names = config.get("ignore_names", ())
    entries = entry_files(records, root)
    live = live_symbols(records, graph, root)
    reachable = _reachable_files(graph, entries)
    suppressed = {}
    files, symbols, chain_dead = [], [], []
    for record in records:
        path = record["path"]
        if path in entries or _matches_any(path, exclude):
            continue
        # A suppression comment in the file header silences the
        # whole file; one on a def line silences that symbol below.
        if any(line <= 5
               for line in _suppressed_lines(root, path, suppressed)):
            continue
        fid = file_id(path)
        incoming = [d for _, _, d in graph.in_edges(fid, data=True)]
        if not any(d.get("type") == "imports_resolved" for d in incoming):
            files.append({
                "path": path,
                "reason": "no incoming imports and not an entry point",
            })
    candidates = []
    for node, attrs in graph.nodes(data=True):
        if attrs.get("kind") != "symbol" or node in live:
            continue
        path, name = attrs.get("file"), attrs.get("name")
        if (_matches_any(path, exclude)
                or _matches_any(name, ignore_names)):
            continue
        lines = _suppressed_lines(root, path, suppressed)
        lineno = attrs.get("lineno") or 0
        if lineno in lines or lineno - 1 in lines:
            continue
        callers = [src for src, _dst, d in graph.in_edges(node, data=True)
                   if d.get("type") in ("call", "uses")]
        candidates.append((node, attrs, callers))
    dead = {node for node, _attrs, callers in candidates if not callers}
    remaining = []
    for node, attrs, callers in candidates:
        path = attrs.get("file")
        if not callers:
            symbols.append(_report_entry(
                node, attrs, "no incoming calls or named imports"))
        elif (file_id(path) not in reachable
                and all(src not in reachable for src in callers)):
            caller_paths = sorted(
                {graph.nodes[src].get("path") or src for src in callers})
            chain_dead.append(_report_entry(
                node, attrs, "only called from unreachable file(s): "
                + ", ".join(caller_paths)))
            dead.add(node)
        else:
            remaining.append((node, attrs, callers))
    # Same-file chain: the file is reachable, but every call site
    # sits inside a symbol already known dead. Fixpoint so a dead
    # chain of any depth in one file surfaces in one report.
    by_path = {record["path"]: record for record in records}
    node_by_def = {(attrs.get("file"), attrs.get("lineno"),
                    attrs.get("name")): node
                   for node, attrs in graph.nodes(data=True)
                   if attrs.get("kind") == "symbol"}
    progressed = True
    while progressed:
        progressed = False
        for item in list(remaining):
            node, attrs, callers = item
            path, name = attrs.get("file"), attrs.get("name")
            if set(callers) != {file_id(path)}:
                continue
            owners = _same_file_dead_callers(
                by_path.get(path, {}), name, node, dead, node_by_def)
            if owners:
                chain_dead.append(_report_entry(
                    node, attrs,
                    "only called from dead symbol(s) in same file: "
                    + ", ".join(owners)))
                dead.add(node)
                remaining.remove(item)
                progressed = True
    files.sort(key=lambda f: f["path"])
    symbols.sort(key=lambda s: (s["path"] or "", s["name"] or ""))
    chain_dead.sort(key=lambda s: (s["path"] or "", s["name"] or ""))
    return {"schema": schema.SCHEMA_VERSION, "files": files,
            "symbols": symbols, "chain_dead": chain_dead}
