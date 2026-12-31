"""Resolve import specifiers and call sites to concrete graph edges.

Day 1 records what each file imports and calls. This module answers the
next question: which repo file does `./lib.js` or `.utils` point at, and
which defined symbol does `used()` refer to?

Rule of thumb throughout: when resolution is ambiguous, keep the node
live. A missed ghost is a shrug; a ghost that was actually live kills
trust in the whole report.
"""

import json
import os
import re

from .extract import template_identifiers
from .walk import SKIP_DIRS
from .workspaces import workspace_map

_JS_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")


def _isfile(root, relpath):
    return os.path.isfile(os.path.join(root, relpath))


def _norm(relpath):
    return os.path.normpath(relpath)


def _source_roots(records):
    """Top-level dirs that hold Python modules, e.g. backend/ in a
    backend/ layout or src/ in a src layout.

    Derived from the records, not the filesystem: a source root is any
    first path component of a parsed .py file below the repo root. Only
    consulted when an absolute import fails at the repo root, so flat
    layouts behave exactly as before.
    """
    roots = set()
    for record in records:
        if not record["path"].endswith(".py"):
            continue
        head, sep, _ = record["path"].partition("/")
        if sep:
            roots.add(head)
    return sorted(roots)


def resolve_module(root, from_path, language, specifier, source_roots=(),
                   workspaces=None, aliases=None):
    """Repo-relative paths a module specifier could point at (maybe none).

    Unresolvable specifiers (stdlib, node_modules, typos) return [] and
    stay external module nodes on the graph.
    """
    if not specifier:
        return []
    if language == "python":
        return _resolve_python(root, from_path, specifier, source_roots)
    return _resolve_js(root, from_path, specifier, workspaces,
                       aliases)


def _resolve_python(root, from_path, specifier, source_roots):
    level = len(specifier) - len(specifier.lstrip("."))
    rest = specifier[level:]
    if level:
        base = os.path.dirname(from_path)
        for _ in range(level - 1):
            base = os.path.dirname(base)
        parts = rest.split(".") if rest else []
        bases = (base,)
    else:
        parts = specifier.split(".")
        # Repo root first, then source roots: every hit is an edge, and
        # ambiguous hits keep nodes live rather than flagging them.
        bases = ("",) + tuple(source_roots)
    found = []
    for base in bases:
        target = _norm(os.path.join(base, *parts)) if parts else _norm(base)
        for candidate in (target + ".py", os.path.join(target, "__init__.py")):
            candidate = _norm(candidate)
            if candidate not in found and _isfile(root, candidate):
                found.append(candidate)
    return found


def _resolve_js(root, from_path, specifier, workspaces=None,
                aliases=None):
    if specifier.startswith("."):
        base = _norm(os.path.join(os.path.dirname(from_path), specifier))
        return _probe_js_base(root, base)
    # Bare specifier: tsconfig paths/baseUrl first (the compiler's own
    # mapping), then a workspace package imported by name, then the
    # @/ ancestor-walk default. Anything else is node_modules or a
    # builtin and stays external. Every probe requires a real file,
    # so a mapping that points nowhere hides nothing.
    hits = _resolve_tsconfig_alias(root, from_path, specifier, aliases)
    if hits:
        return hits
    hits = _resolve_workspace(root, specifier, workspaces)
    if hits:
        return hits
    if specifier.startswith("@/"):
        return _resolve_at_alias(root, from_path, specifier[2:])
    return []


def _resolve_workspace(root, specifier, workspaces=None):
    """Files a bare workspace-package specifier points at (maybe none).

    `@acme/core` lands on the package entry: the package.json entry
    when it names a source file, else src/index, else index. An entry
    under dist/ or build/ is a build output analysis cannot see, so
    the source index wins over it. `@acme/core/src/util` probes the
    subpath inside the package.
    # ponytail: exports subpath patterns ("./features/*") are not read;
    # the filesystem probe covers literal subpaths. Parse exports keys
    # if a repo ever needs pattern subpaths.
    """
    parts = specifier.split("/")
    if specifier.startswith("@"):
        if len(parts) < 2:
            return []
        name, sub = "/".join(parts[:2]), "/".join(parts[2:])
    else:
        name, sub = parts[0], "/".join(parts[1:])
    packages = (workspace_map(root) if workspaces is None
                else workspaces).get(name, [])
    found = []
    for package in packages:
        if sub:
            hits = _probe_js_base(root, _norm(os.path.join(package["path"],
                                                           sub)))
        else:
            hits = _workspace_entry(root, package)
        for hit in hits:
            if hit not in found:
                found.append(hit)
    return found


def _workspace_entry(root, package):
    entries = package["entry"]
    source = [e for e in entries
              if not any(part in ("dist", "build") for part in e.split("/"))]
    built = [e for e in entries if e not in source]
    candidates = ([os.path.join(package["path"], e) for e in source]
                  + [os.path.join(package["path"], "src", "index"),
                     os.path.join(package["path"], "index")]
                  + [os.path.join(package["path"], e) for e in built])
    for candidate in candidates:
        hits = _probe_js_base(root, _norm(candidate))
        if hits:
            return hits
    return []


def _probe_js_base(root, base):
    """All files a JS base path could point at (maybe none)."""
    if _isfile(root, base):
        return [base]
    found = []
    for ext in _JS_EXTENSIONS:
        if _isfile(root, base + ext):
            found.append(_norm(base + ext))
    for ext in _JS_EXTENSIONS:
        index = _norm(os.path.join(base, "index" + ext))
        if _isfile(root, index):
            found.append(index)
    return found


def _resolve_at_alias(root, from_path, rest):
    """Resolve a `@/` path alias (the Next.js/Vite `@/* -> ./*` default).

    Tries the importing file's ancestor directories nearest-first, so
    `@/lib/format` from `frontend/components/X.tsx` lands on
    `frontend/lib/format.ts`. Fallback only: a tsconfig paths mapping
    for `@/*` wins when one exists.
    """
    directory = os.path.dirname(from_path)
    while True:
        hit = _probe_js_base(root, _norm(os.path.join(directory, rest)))
        if hit:
            return hit
        parent = os.path.dirname(directory)
        if parent == directory:
            return []
        directory = parent


# ---------------------------------------------------------------------------
# tsconfig aliases: compilerOptions.baseUrl + paths, with extends
# ---------------------------------------------------------------------------

_MAX_TSCONFIG_BYTES = 1000000
_MAX_TSCONFIGS = 50


def _strip_jsonc(text):
    """JSONC -> JSON text: drop // and /* */ comments and trailing
    commas, respecting string literals. tsconfig files are JSONC."""
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
        elif ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _read_tsconfig(abspath):
    try:
        if os.path.getsize(abspath) > _MAX_TSCONFIG_BYTES:
            return None
        with open(abspath, encoding="utf-8") as handle:
            data = json.loads(_strip_jsonc(handle.read()))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _tsconfig_options(root, relpath, seen):
    """Effective (base_url_dir, paths) for one tsconfig, extends merged.

    base_url_dir is repo-relative ("" for the root) or None when no
    baseUrl is declared anywhere in the chain. paths maps a pattern
    to [(target, origin_dir)]: targets stay relative to the config
    that declared them, per the TS spec. A malformed or escaping
    config contributes nothing; analysis never fails on config.
    """
    if relpath in seen:
        return None, {}
    seen = seen | {relpath}
    data = _read_tsconfig(os.path.join(root, relpath))
    if data is None:
        return None, {}
    directory = os.path.dirname(relpath)
    base_url_dir, paths = None, {}
    extends = data.get("extends")
    if isinstance(extends, str):
        extends = [extends]
    if isinstance(extends, list):
        for parent in extends:
            if not isinstance(parent, str) or not parent.startswith("."):
                continue  # package extends: not read, stays external
            parent_rel = _norm(os.path.join(directory, parent))
            if not parent_rel.endswith(".json"):
                parent_rel += ".json"
            if parent_rel.startswith(".." + os.sep):
                continue
            parent_base, parent_paths = _tsconfig_options(
                root, parent_rel, seen)
            if parent_base is not None:
                base_url_dir = parent_base
            paths.update(parent_paths)
    options = data.get("compilerOptions")
    if isinstance(options, dict):
        base_url = options.get("baseUrl")
        if isinstance(base_url, str):
            joined = _norm(os.path.join(directory, base_url))
            if not joined.startswith(".." + os.sep):
                base_url_dir = "" if joined == "." else joined
        declared = options.get("paths")
        if isinstance(declared, dict):
            for pattern, targets in declared.items():
                if not isinstance(pattern, str) \
                        or not isinstance(targets, list):
                    continue
                clean = [(t, directory) for t in targets
                         if isinstance(t, str) and t]
                if clean:
                    paths[pattern] = clean
    return base_url_dir, paths


def tsconfig_aliases(root):
    """[(config_dir, base_url_dir, paths)] for every tsconfig in root.

    Bounded scan (skip dirs, file cap, size cap): a hostile checkout
    cannot make alias detection the expensive part of analysis.
    """
    root = os.path.realpath(root)
    if not os.path.isdir(root):
        return []
    found = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for filename in sorted(filenames):
            if filename.startswith("tsconfig") \
                    and filename.endswith(".json"):
                rel = os.path.relpath(os.path.join(dirpath, filename), root)
                base_url_dir, paths = _tsconfig_options(root, rel, set())
                if base_url_dir is not None or paths:
                    found.append((os.path.dirname(rel), base_url_dir,
                                  paths))
                if len(found) >= _MAX_TSCONFIGS:
                    return found
    return found


def _resolve_tsconfig_alias(root, from_path, specifier, aliases):
    """Files a bare specifier points at via tsconfig paths/baseUrl.

    Only configs in an ancestor directory of the importing file
    apply, nearest first: a sibling package's aliases must not
    resolve this package's imports. paths patterns win over baseUrl,
    matching the compiler. Every candidate is probed on disk.
    """
    if aliases is None:
        aliases = tsconfig_aliases(root)
    applicable = []
    for config_dir, base_url_dir, paths in aliases:
        if not config_dir or from_path.startswith(
                config_dir.replace(os.sep, "/") + "/"):
            applicable.append((len(config_dir), config_dir,
                               base_url_dir, paths))
    for _depth, _dir, base_url_dir, paths in sorted(
            applicable, reverse=True):
        for pattern, targets in paths.items():
            matched = _match_paths_pattern(pattern, specifier)
            if matched is None:
                continue
            for target, origin in targets:
                substituted = target.replace("*", matched)
                base = base_url_dir if base_url_dir is not None else origin
                hits = _probe_js_base(
                    root, _norm(os.path.join(base, substituted)))
                if hits:
                    return hits
        if base_url_dir is not None:
            hits = _probe_js_base(
                root, _norm(os.path.join(base_url_dir, specifier)))
            if hits:
                return hits
    return []


def _match_paths_pattern(pattern, specifier):
    """The * substitution for a paths pattern, or None when no match.
    Exact patterns return ""."""
    if "*" not in pattern:
        return "" if pattern == specifier else None
    prefix, _, suffix = pattern.partition("*")
    if specifier.startswith(prefix) and specifier.endswith(suffix) \
            and len(specifier) >= len(prefix) + len(suffix):
        return specifier[len(prefix):len(specifier) - len(suffix)
                         if suffix else None]
    return None


def import_edges(root, records):
    """(src_path, dst_path, kind) file -> file edges for resolved imports."""
    edges, seen = [], set()
    source_roots = _source_roots(records)
    workspaces = workspace_map(root)
    aliases = tsconfig_aliases(root)
    for record in records:
        for imp in record["imports"]:
            targets = resolve_module(root, record["path"],
                                     record["language"], imp["module"],
                                     source_roots, workspaces, aliases)
            for target in targets:
                _add_file_edge(edges, seen, record["path"], target, imp["kind"])
                if record["language"] == "python":
                    for parent in _parent_packages(root, target):
                        _add_file_edge(edges, seen, record["path"],
                                       parent, "package")
            if record["language"] == "python" and imp["kind"] == "from":
                names = [n["name"] for n in imp.get("names", [])]
                for target in _submodule_targets(root, record, imp["module"],
                                                 names, source_roots):
                    _add_file_edge(edges, seen, record["path"], target,
                                   "from-submodule")
                    for parent in _parent_packages(root, target):
                        _add_file_edge(edges, seen, record["path"],
                                       parent, "package")
        # Settings-string loading: "pkg.backends.redis.RedisCache" in a
        # string literal is how frameworks load backends and URLconfs.
        # Only strings resolving to a real repo file earn an edge.
        for text in record.get("dotted_strings", ()):
            for target, _symbol in _resolve_dotted_string(
                    root, record, text, source_roots):
                _add_file_edge(edges, seen, record["path"], target,
                               "dotted-string")
                for parent in _parent_packages(root, target):
                    _add_file_edge(edges, seen, record["path"],
                                   parent, "package")
    return edges


def _resolve_dotted_string(root, record, text, source_roots):
    """(target_path, symbol_name_or_None) hits for a dotted-path string.

    Tries the longest module prefix first: "a.b.c.Thing" lands on
    a/b/c.py plus symbol Thing when that file exists, else on a/b.py
    only when a/b/c.py does not. A string resolving to no repo file
    (external package, plain data) returns [] and hides nothing. The
    module prefix needs at least two parts, matching the extractor's
    two-dot floor.
    """
    parts = text.split(".")
    for cut in range(len(parts), 1, -1):
        targets = resolve_module(root, record["path"], "python",
                                 ".".join(parts[:cut]), source_roots)
        if targets:
            rest = parts[cut:]
            symbol = rest[0] if len(rest) == 1 else None
            return [(target, symbol) for target in targets]
    return []


def _submodule_targets(root, record, module, names, source_roots):
    """Repo-relative files for submodule names in a from-import.

    `from pkg import sub` links pkg/sub.py when it exists. When it does
    not, the caller falls back to the package: the name may be a
    re-exported symbol instead (`from pkg import api`).
    """
    dots = len(module) - len(module.lstrip("."))
    rest = module[dots:]
    prefix = "." * dots + (rest + "." if rest else "")
    found = []
    for name in names:
        for target in resolve_module(root, record["path"], "python",
                                     prefix + name, source_roots):
            if target not in found:
                found.append(target)
    return found


def _add_file_edge(edges, seen, src, dst, kind):
    key = (src, dst, kind)
    if key not in seen and src != dst:
        seen.add(key)
        edges.append((src, dst, kind))


def _parent_packages(root, target):
    """__init__.py files executed when importing a submodule.

    `import pkg.mod` runs `pkg/__init__.py` first, so the package surface
    is never a ghost just because everyone imports through it.
    """
    out = []
    directory = os.path.dirname(target)
    while directory:
        init = _norm(os.path.join(directory, "__init__.py"))
        if _isfile(root, init):
            out.append(init)
        directory = os.path.dirname(directory)
    return out


# ---------------------------------------------------------------------------
# Symbol resolution: which defined symbol does a call or import name refer to
# ---------------------------------------------------------------------------

def _records_by_path(records):
    return {r["path"]: r for r in records}


def _resolve_name(root, by_path, path, name, seen, source_roots=(),
                  workspaces=None, aliases=None):
    """Chase a name to (path, kind, name), following barrel re-exports.

    `from pkg import api` where `pkg/__init__.py` does `from .core import
    api` resolves to the def in `pkg/core.py`, not to the __init__ file.
    """
    if (path, name) in seen:
        return None
    seen = seen | {(path, name)}
    record = by_path.get(path)
    if record is None:
        return None
    for d in record["defs"]:
        if d["name"] == name:
            return (path, d["kind"], name)
    for imp in record["imports"]:
        if imp["kind"] not in ("from", "require", "reexport"):
            continue
        # A re-export binds the exported name (alias) to the original
        # name in the source module; `export * from` binds every name.
        chase = None
        for n in imp.get("names", []):
            if imp["kind"] == "reexport":
                if (n.get("alias") or n["name"]) == name:
                    chase = n["name"]
            elif n["name"] == name:
                chase = name
        if chase is None and not (imp["kind"] == "reexport"
                                  and not imp.get("names")):
            continue
        for target in resolve_module(root, path, record["language"],
                                     imp["module"], source_roots, workspaces, aliases):
            hit = _resolve_name(root, by_path, target, chase or name, seen,
                                source_roots, workspaces, aliases)
            if hit is not None:
                return hit
    return None


def _resolve_default(root, by_path, target):
    """(path, kind, name) for a default import, or [] when unknowable."""
    record = by_path.get(target)
    if record is None:
        return []
    name = record.get("default_export")
    if not name:
        return []
    return [(target, d["kind"], name) for d in record["defs"]
            if d["name"] == name]


def _import_bindings(root, record, source_roots=(), workspaces=None, aliases=None):
    """Local names bound by imports: (named, default, namespace) maps.

    named:     local -> (target_path, exported_name), e.g. `from m import f`
    default:   local -> target_path, e.g. `import render from "./view.js"`
    namespace: local -> target_path, e.g. `import os`, `import * as ns`
    """
    named, default, namespace = {}, {}, {}
    for imp in record["imports"]:
        if imp["kind"] == "reexport":
            continue  # re-exported names are not local bindings
        targets = resolve_module(root, record["path"],
                                 record["language"], imp["module"],
                                 source_roots, workspaces, aliases)
        if not targets:
            continue
        target = targets[0]
        if imp.get("default"):
            default[imp["default"]] = target
        for n in imp.get("names", []):
            local = n.get("alias") or n["name"]
            if not local:
                continue
            bound = target
            if record["language"] == "python" and imp["kind"] == "from":
                subs = _submodule_targets(root, record, imp["module"],
                                          [n["name"]], source_roots)
                if subs:
                    # `from pkg import submod`: the local name IS the
                    # submodule, so `schema.def_record()` resolves through
                    # the submodule file, not the package __init__.
                    bound = subs[0]
            named[local] = (bound, n["name"])
        if imp.get("alias") and not imp.get("names") and not imp.get("default"):
            namespace[imp["alias"]] = target  # import * as ns / import x as y
        elif imp["kind"] == "import" and not imp.get("names"):
            local = imp.get("alias") or imp["module"].split(".")[0]
            namespace.setdefault(local, target)  # `import os`
    return named, default, namespace


def call_edges(root, records):
    """(src, dst_path, dst_kind, dst_name, "call") for resolved call sites."""
    edges, seen = [], set()
    by_path = _records_by_path(records)
    source_roots = _source_roots(records)
    workspaces = workspace_map(root)
    aliases = tsconfig_aliases(root)
    # Method name -> files defining it, for untyped receivers: a
    # `qs.visible_to_user()` call whose method lives in exactly one
    # file can only mean that method, however the receiver got its
    # type. A name defined in several files stays ambiguous.
    method_files = {}
    for record in records:
        for d in record["defs"]:
            if d["kind"] == "method":
                method_files.setdefault(d["name"], set()).add(
                    record["path"])
    for record in records:
        named, default, namespace = _import_bindings(root, record,
                                                     source_roots, workspaces, aliases)
        local_defs = {}
        for d in record["defs"]:
            local_defs.setdefault(d["name"], []).append(d["kind"])
        for call in record["calls"]:
            name, receiver = call["name"], call["receiver"]
            if not name:
                continue
            hits = _resolve_call(root, by_path, record, named, default,
                                 namespace, local_defs, name, receiver,
                                 source_roots, workspaces, aliases,
                                 method_files)
            for hit in hits:
                key = (record["path"],) + hit + ("call",)
                if key not in seen:
                    seen.add(key)
                    edges.append((record["path"],) + hit + ("call",))
            for arg in call.get("args", ()):
                for hit in _resolve_arg(root, by_path, record, named,
                                        default, namespace, local_defs, arg,
                                        source_roots, workspaces, aliases):
                    key = (record["path"],) + hit + ("uses",)
                    if key not in seen:
                        seen.add(key)
                        edges.append((record["path"],) + hit + ("uses",))
    return edges


def _resolve_arg(root, by_path, record, named, default, namespace,
                 local_defs, arg, source_roots, workspaces=None, aliases=None):
    """A name referenced in argument position is used: resolve it like a
    call target and return the hit, so callbacks and dependency-injected
    functions never look dead."""
    if "." not in arg:
        if arg in local_defs:
            return [(record["path"], kind, arg) for kind in local_defs[arg]]
        if arg in named:
            target, exported = named[arg]
            hit = _resolve_name(root, by_path, target, exported, set(),
                                source_roots, workspaces, aliases)
            return [hit] if hit else []
        if arg in default:
            return _resolve_default(root, by_path, default[arg])
        return []
    base, _, attr = arg.partition(".")
    target = None
    if base in namespace:
        target = namespace[base]
    elif base in named:
        target = named[base][0]
    if target is None:
        return []
    hit = _resolve_name(root, by_path, target, attr.partition(".")[0],
                        set(), source_roots, workspaces, aliases)
    return [hit] if hit else []


def _resolve_call(root, by_path, record, named, default, namespace,
                  local_defs, name, receiver, source_roots=(),
                  workspaces=None, aliases=None, method_files=None):
    if receiver is None:
        if name in local_defs:
            return [(record["path"], kind, name) for kind in local_defs[name]]
        if name in named:
            target, exported = named[name]
            hit = _resolve_name(root, by_path, target, exported, set(),
                                source_roots, workspaces, aliases)
            return [hit] if hit else []
        if name in default:
            return _resolve_default(root, by_path, default[name])
        return []
    methods = [kind for kind in local_defs.get(name, []) if kind == "method"]
    if methods:
        # The receiver's type is unknowable statically, so any same-file
        # method with this name keeps it live. False negatives beat
        # false positives: a missed ghost is a shrug, a live method
        # flagged as dead kills trust.
        hits = [(record["path"], "method", name)]
        base = receiver.split(".")[0]
        if "class" in local_defs.get(base, ()):
            # `Schema.model_validate()`: the class is used too.
            hits.append((record["path"], "class", base))
        return hits
    base = receiver.split(".")[0]
    # Attribute receivers recorded whole (`self.store = Store()` ->
    # receiver_types["self.store"]) resolve before the base name, so
    # self.store.create() chases to Store.create. Longer chains
    # (app.state.x.allow()) have no recorded key and stay open.
    for key in (receiver, base):
        hits = _resolve_annotated_receiver(root, by_path, record, named,
                                           namespace, key, name,
                                           source_roots, workspaces, aliases)
        if hits:
            return hits
    if base in namespace:
        hit = _resolve_name(root, by_path, namespace[base], name, set(),
                            source_roots, workspaces, aliases)
        return [hit] if hit else []
    if base in named:
        # `from m import obj` then `obj.method()`: obj names a module here
        # often enough (from pkg import submodule) to be worth the chase
        hit = _resolve_name(root, by_path, named[base][0], name, set(),
                            source_roots, workspaces, aliases)
        if hit:
            return [hit]
        # `Color.RED.value`, `Schema.model_validate(...)`: attribute
        # access on an imported class uses the class itself, even
        # when the attribute is not a repo def.
        target, exported = named[base]
        hit = _resolve_name(root, by_path, target, exported, set(),
                            source_roots, workspaces, aliases)
        return [hit] if hit and hit[1] == "class" else []
    if "class" in local_defs.get(base, ()):
        # Same-file class attribute access: `Schema.model_validate()`,
        # `Color.RED.value` in a container. The class is used.
        return [(record["path"], "class", base)]
    if method_files:
        # Untyped receiver, method defined in exactly one file:
        # `qs.visible_to_user()` where only managers.py defines it.
        # The receiver type is unknowable, but no other repo method
        # can be meant. Ambiguous names (several files) stay open;
        # override dispatch for those is handled in ghosts.py.
        files = method_files.get(name, set())
        if len(files) == 1 and "_" in name:
            return [(next(iter(files)), "method", name)]
    return []


_TYPE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_QUALIFIED_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")


def _method_in_class(by_path, path, class_name, method_name):
    """(path, "method", method_name) when the class in that file defines
    the method, else None."""
    target = by_path.get(path)
    if target is None:
        return None
    for d in target["defs"]:
        if (d["kind"] == "method" and d["name"] == method_name
                and d.get("parent") == class_name):
            return (path, "method", method_name)
    return None


def _resolve_annotated_receiver(root, by_path, record, named, namespace,
                                base, name, source_roots, workspaces=None, aliases=None):
    """Method hits for a call on an annotated receiver: `store.create()`
    where `store` is annotated as Store.

    Tries each recorded type for the receiver base. Only a class that
    actually defines the called method yields a hit; an unresolvable
    type or a missing method falls through to the caller's remaining
    checks, so nothing is invented.
    """
    hits = []
    for type_text in record.get("receiver_types", {}).get(base, ()):
        for hit in _resolve_type_to_method(root, by_path, record, named,
                                           namespace, type_text, name,
                                           source_roots, workspaces, aliases):
            if hit not in hits:
                hits.append(hit)
    return hits


def _resolve_type_to_method(root, by_path, record, named, namespace,
                            type_text, name, source_roots, workspaces=None, aliases=None):
    """Method hits for one annotation text, or [] when it names no class
    with the called method."""
    match = _QUALIFIED_TYPE.fullmatch(type_text.strip())
    if match:
        # `store.Store`: the module is bound by import, the class lives
        # in that module's file.
        head, _, tail = type_text.strip().partition(".")
        target = None
        if head in namespace:
            target = namespace[head]
        elif head in named:
            target = named[head][0]
        if target is not None:
            hit = _method_in_class(by_path, target, tail, name)
            return [hit] if hit is not None else []
    # Plain identifiers, in order: Optional[Store] tries Optional, then
    # Store; the first that names a class with the method wins.
    for ident in _TYPE_IDENT.findall(type_text):
        hit = _class_method_hit(root, by_path, record, named, ident, name,
                                source_roots, workspaces, aliases)
        if hit is not None:
            return [hit]
    return []


def _class_method_hit(root, by_path, record, named, class_name, name,
                      source_roots, workspaces=None, aliases=None):
    """(path, "method", name) for a method of the named class, or None.

    The class may be defined in the calling file or imported by name
    (`from store import Store`); a re-exported class is chased through
    _resolve_name like any other imported symbol.
    """
    hit = _method_in_class(by_path, record["path"], class_name, name)
    if hit is not None:
        return hit
    if class_name in named:
        target, exported = named[class_name]
        resolved = _resolve_name(root, by_path, target, exported, set(),
                                 source_roots, workspaces, aliases)
        if resolved is not None:
            return _method_in_class(by_path, resolved[0], class_name, name)
    return None


def use_edges(root, records):
    """(src, dst_path, dst_kind, dst_name, "uses") for named imports.

    An imported name counts as used: deleting it means touching the
    importer too, so it is never a safe auto-delete. Unused-import
    linting is a different tool's job.
    """
    edges, seen = [], set()
    by_path = _records_by_path(records)
    source_roots = _source_roots(records)
    workspaces = workspace_map(root)
    aliases = tsconfig_aliases(root)
    for record in records:
        named, default, namespace = _import_bindings(root, record,
                                                      source_roots, workspaces, aliases)
        for _local, (target, exported) in named.items():
            hit = _resolve_name(root, by_path, target, exported, set(),
                                source_roots, workspaces, aliases)
            if hit:
                _add_sym_edge(edges, seen, record["path"], hit, "uses")
        for _local, target in default.items():
            for hit in _resolve_default(root, by_path, target):
                _add_sym_edge(edges, seen, record["path"], hit, "uses")
        for imp in record["imports"]:
            if imp["kind"] != "dynamic":
                continue
            # `import("./chunk")` (e.g. next/dynamic) renders the target's
            # default export. Without this every lazily-loaded component
            # looks dead.
            targets = resolve_module(root, record["path"],
                                     record["language"], imp["module"],
                                     source_roots, workspaces, aliases)
            for target in targets:
                for hit in _resolve_default(root, by_path, target):
                    _add_sym_edge(edges, seen, record["path"], hit, "uses")
        # A base class is used by its subclass: `class C(Mixin)` keeps
        # Mixin live whether it is defined in this file, imported by
        # name, or reached as mod.Base. Resolved like an argument
        # reference, which is exactly what a base expression is.
        local_defs = {}
        for d in record["defs"]:
            local_defs.setdefault(d["name"], []).append(d["kind"])
        for d in record["defs"]:
            for base in d.get("bases", ()):
                for hit in _resolve_arg(root, by_path, record, named,
                                        default, namespace, local_defs,
                                        base, source_roots, workspaces, aliases):
                    _add_sym_edge(edges, seen, record["path"], hit, "uses")
        # Angular template bindings use component members by name:
        # inline template refs from the record, plus the templateUrl
        # .html read from the checkout. Only names matching a def in
        # this file or a base-class file earn an edge (an abstract
        # base's members are bound by the subclass template that
        # shares its .html); template locals and pipes were already
        # filtered by template_identifiers.
        template_refs = _template_refs(root, record)
        if template_refs:
            member_files = [(record["path"], local_defs)]
            for base_path in _base_class_files(
                    root, by_path, record, named, default, namespace,
                    source_roots, workspaces, aliases):
                base_defs = {}
                for d in by_path[base_path]["defs"]:
                    base_defs.setdefault(d["name"], []).append(d["kind"])
                member_files.append((base_path, base_defs))
            for ref in template_refs:
                for member_path, defs in member_files:
                    for kind in defs.get(ref, ()):
                        _add_sym_edge(edges, seen, record["path"],
                                      (member_path, kind, ref), "uses")
        # The symbol half of settings-string loading: the trailing
        # name of "pkg.backends.redis.RedisCache" is used when it
        # resolves to a real def in the resolved module file. Other
        # symbols in that file stay flaggable.
        for text in record.get("dotted_strings", ()):
            for target, symbol in _resolve_dotted_string(
                    root, record, text, source_roots):
                if symbol is None:
                    continue
                hit = _resolve_name(root, by_path, target, symbol, set(),
                                    source_roots, workspaces, aliases)
                if hit:
                    _add_sym_edge(edges, seen, record["path"], hit, "uses")
    return edges


def _base_class_files(root, by_path, record, named, default, namespace,
                      source_roots, workspaces, aliases, seen=None):
    """Files defining this record's classes' base classes, recursively.

    A base expression resolves like an argument reference; only hits
    that are classes count, and each file is visited once so an
    inheritance cycle cannot loop the chase.
    """
    seen = set() if seen is None else seen
    local_defs = {}
    for d in record["defs"]:
        local_defs.setdefault(d["name"], []).append(d["kind"])
    found = []
    for d in record["defs"]:
        for base in d.get("bases", ()):
            for hit in _resolve_arg(root, by_path, record, named, default,
                                    namespace, local_defs, base,
                                    source_roots, workspaces, aliases):
                if hit[1] != "class" or hit[0] in seen \
                        or hit[0] == record["path"]:
                    continue
                seen.add(hit[0])
                found.append(hit[0])
                base_record = by_path[hit[0]]
                base_named, base_default, base_ns = _import_bindings(
                    root, base_record, source_roots, workspaces, aliases)
                found.extend(_base_class_files(
                    root, by_path, base_record, base_named, base_default,
                    base_ns, source_roots, workspaces, aliases, seen))
    return found


_MAX_TEMPLATE_BYTES = 1000000


def _template_refs(root, record):
    """Member names the record's Angular template binds (maybe none).

    Inline refs ride on the record; a templateUrl .html is read from
    the checkout, bounded and confined to it: a templateUrl escaping
    the repo or naming a missing file contributes nothing.
    """
    refs = list(record.get("template_refs", ()))
    url = record.get("template_url")
    if url:
        rel = _norm(os.path.join(os.path.dirname(record["path"]), url))
        if not rel.startswith(".." + os.sep) and not os.path.isabs(rel):
            abspath = os.path.join(root, rel)
            try:
                if os.path.getsize(abspath) <= _MAX_TEMPLATE_BYTES:
                    with open(abspath, encoding="utf-8",
                              errors="replace") as handle:
                        for ref in template_identifiers(handle.read()):
                            if ref not in refs:
                                refs.append(ref)
            except OSError:
                pass
    return refs


def _add_sym_edge(edges, seen, src, hit, kind):
    key = (src,) + hit + (kind,)
    if key not in seen:
        seen.add(key)
        edges.append((src,) + hit + (kind,))
