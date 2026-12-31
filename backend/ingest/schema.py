"""Shared record shapes for the ingestion pipeline.

The schema version is bumped whenever a field is added, renamed, or
removed, so old reports and the dashboard can keep reading what they know.
"""

SCHEMA_VERSION = 8  # 8: ghost report carries chain_dead tier


def file_record(path, language, loc, imports, defs, exports, calls,
               has_main_guard=False, default_export=None, receiver_types=None,
               dotted_strings=(), template_url=None, template_refs=()):
    return {
        "path": path,
        "language": language,
        "loc": loc,
        "imports": imports,
        "defs": defs,
        "exports": exports,
        "calls": calls,
        # True when a Python file has an `if __name__ == "__main__":` block:
        # it is run, not imported, so it is an entry point, not a ghost.
        "has_main_guard": has_main_guard,
        # Name of the default-exported symbol for JS/TS modules (else None).
        "default_export": default_export,
        # Receiver type annotations, added in schema 4 (GhostCode v2 item
        # 1): variable name -> [type texts], e.g. {"store": ["Store"]}.
        # The resolver chases `store.create()` to the class the variable
        # is annotated as. A variable annotated twice keeps both types;
        # when resolution is ambiguous the node stays live.
        "receiver_types": {k: list(v) for k, v in (receiver_types or {}).items()},
        # Dotted-path string literals ("django.core.cache.backends.redis"
        # ".RedisCache"), added in schema 6: frameworks load backends,
        # URLconfs, and app configs by these strings, never by import.
        # The resolver only honors ones that resolve to a real repo file.
        "dotted_strings": list(dotted_strings),
        # Angular component template, added in schema 7: the
        # templateUrl path as written (resolved against the component
        # file by the resolver, which reads the .html), and the member
        # names an inline `template:` string binds. Template bindings
        # are uses of component members no import or call names.
        "template_url": template_url,
        "template_refs": list(template_refs),
    }


def workspace_record(name, path):
    return {
        # package.json "name", or None when malformed or nameless.
        "name": name,
        # Repo-relative package root, e.g. "packages/core". Recorded by
        # workspace detection (GhostCode v2 item 6, slice 1); import
        # resolution per package root is the next slice.
        "path": path,
    }


def import_record(module, names=(), alias=None, lineno=None, kind="import"):
    return {
        "module": module,
        "names": list(names),
        "alias": alias,
        "lineno": lineno,
        "kind": kind,  # "import" | "from" | "require"
    }


def def_record(kind, name, lineno, end_lineno, parent=None,
               decorated=False, bases=()):
    return {
        "kind": kind,  # "function" | "class" | "method"
        "name": name,
        "lineno": lineno,
        "end_lineno": end_lineno,
        "parent": parent,
        # True when the def carries a decorator (@app.get, @dataclass):
        # the runtime invokes or transforms it, so no static call edge
        # ever points at it. Added in schema 2 (Day 7 dogfood).
        "decorated": decorated,
        # Superclass expressions as written, e.g. ["React.Component"].
        # JS/TS classes (GhostCode v2 item 2, schema 5) for React
        # component detection; Python classes too since schema 6, so a
        # base class counts as used by its subclass.
        "bases": list(bases),
    }


def call_record(name, receiver, lineno, args=()):
    return {
        "name": name,
        "receiver": receiver,
        "lineno": lineno,
        # Names referenced in argument position (`Depends(_limit)`,
        # `Thread(target=_run)`): a reference is a use. Added in schema 3
        # (Day 7 dogfood); nested calls are recorded separately.
        "args": list(args),
    }
