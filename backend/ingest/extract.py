"""Tree-sitter symbol extraction for Python, JavaScript, and TypeScript.

Each extractor walks the parse tree once and records:
  imports: module specifiers plus the names pulled from them
  defs:    functions, classes, and methods with line spans
  exports: names a module makes available to importers
  calls:   call sites with the callee name (edges resolved later by graph/)

tree-sitter finds the statement boundaries; the small text parsing inside an
already-located statement is stdlib work, not a second parser.
"""

import re

from tree_sitter import Language, Parser

import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript

from . import schema

_PY = Language(tree_sitter_python.language())
_JS = Language(tree_sitter_javascript.language())
_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())

_PARSERS = {
    "python": Parser(_PY),
    "javascript": Parser(_JS),
    "typescript": Parser(_TS),
    "tsx": Parser(_TSX),
}

_EXTENSIONS = {
    "py": "python",
    "js": "javascript",
    "jsx": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "ts": "typescript",
    "tsx": "tsx",
    "mts": "typescript",
    "cts": "typescript",
}


def detect_language(filename):
    """Map a filename to a supported language, or None."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _EXTENSIONS.get(ext)


def _text(node):
    return node.text.decode("utf8", "replace")


def _lineno(node):
    return node.start_point[0] + 1


def _end_lineno(node):
    return node.end_point[0] + 1


def _iter_nodes(root):
    """Yield (node, ancestors) depth-first; ancestors is a tuple of parents."""
    stack = [(root, ())]
    while stack:
        node, ancestors = stack.pop()
        yield node, ancestors
        for child in reversed(node.children):
            stack.append((child, ancestors + (node,)))


def _enclosing_class(ancestors):
    for node in reversed(ancestors):
        if node.type in ("class_definition", "class_declaration",
                         "abstract_class_declaration"):
            name = node.child_by_field_name("name")
            return _text(name) if name is not None else None
    return None


def _js_superclass(node):
    """Text of the `extends X` expression of a JS/TS class, or None.

    The heritage is a `class_heritage` child holding an
    `extends_clause`; its first named child is the expression
    (`React.Component`, `Component`, `mixin(Base)`). Anything that is
    not a plain identifier or member expression simply never matches
    a framework base later, which is the safe direction.
    """
    for child in node.children:
        if child.type == "class_heritage":
            for grand in child.children:
                if grand.type == "extends_clause":
                    for expr in grand.children:
                        if expr.is_named:
                            # ManagementListComponent<Tag> is still
                            # ManagementListComponent to the resolver.
                            return _text(expr).split("<")[0].strip()
    return None


def extract_file(path, source):
    """Parse one file's bytes, return a schema.file_record dict.

    Raises ValueError for unsupported languages, SyntaxError is never raised:
    tree-sitter parses partial/broken files and we record what it found.
    """
    language = detect_language(path)
    if language is None:
        raise ValueError(f"unsupported file type: {path}")
    tree = _PARSERS[language].parse(source)
    dotted_strings = ()
    template_url, template_refs = None, ()
    if language == "python":
        (imports, defs, exports, calls, receiver_types,
         dotted_strings) = _extract_python(tree.root_node)
        has_main_guard = _py_main_guard(tree.root_node)
        default_export = None
    else:
        (imports, defs, exports, calls, default_export, receiver_types,
         template_url, template_refs) = _extract_js(tree.root_node)
        has_main_guard = False
    loc = source.count(b"\n") + (0 if source.endswith(b"\n") else 1)
    return schema.file_record(path, language, loc, imports, defs, exports, calls,
                              has_main_guard=has_main_guard,
                              default_export=default_export,
                              receiver_types=receiver_types,
                              dotted_strings=dotted_strings,
                              template_url=template_url,
                              template_refs=template_refs)


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------

_FROM_RE = re.compile(r"from\s+([\w.]+)\s+import\s+(.+)")


def _type_text(node):
    """Text of a type annotation node, without a leading colon.

    Python `type` nodes carry the annotation bare ("Store"); TS
    `type_annotation` nodes include the colon (": Store").
    """
    text = _text(node)
    return text[1:].strip() if text.startswith(":") else text


def _record_receiver_type(receiver_types, name, type_node):
    """Add one variable -> type annotation, keeping both types when a
    name is annotated twice (different functions, same name)."""
    if name is None or type_node is None or name.type != "identifier":
        return
    _record_receiver_text(receiver_types, name, _type_text(type_node))


def _record_receiver_text(receiver_types, name, text):
    if name is None or name.type != "identifier" or not text:
        return
    _record_receiver_key(receiver_types, _text(name), text)


def _record_receiver_key(receiver_types, key, text):
    """Record a receiver type under a plain key: a variable name, or
    an attribute receiver like `self.store`."""
    if not key or not text:
        return
    seen = receiver_types.setdefault(key, [])
    if text not in seen:
        seen.append(text)


def _constructor_type(callee):
    """Type text for a constructor callee (`Store`, `ns.Store`), or None
    when the last name is not Capitalized: a lowercase factory call is
    a function, not a class, and must not invent an edge."""
    if not callee:
        return None
    head = callee.rpartition(".")[2]
    return callee if head and head[0].isupper() else None


def _record_assignment_receiver(receiver_types, node):
    """`store = Store()` / `a = b = Store()`: a plain assignment whose
    right side constructs a Capitalized class records the receiver's
    type, so the resolver can chase store.create() to Store.create."""
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if right is not None and right.type == "assignment":
        _record_assignment_receiver(receiver_types, right)
        right = right.child_by_field_name("right")
    if left is not None and left.type == "attribute":
        _record_self_assignment(receiver_types, node, left, right)
        return
    if left is None or left.type != "identifier":
        return
    if right is None or right.type != "call":
        return
    func = right.child_by_field_name("function")
    if func is None:
        return
    _record_receiver_text(receiver_types, left,
                          _constructor_type(_text(func)))


def _record_self_assignment(receiver_types, node, left, right):
    """`self.store = Store()` / `self.store = store` (annotated param):
    record the attribute receiver's type under `self.store`, so the
    resolver can chase self.store.create() to Store.create. A
    lowercase factory on the right records nothing, same as plain
    assignment receivers.
    # ponytail: the param-copy form only sees annotations recorded
    # earlier in the file walk (constructor params qualify); an
    # annotation in a later method would be missed.
    """
    obj = left.child_by_field_name("object")
    attr = left.child_by_field_name("attribute")
    if obj is None or attr is None or _text(obj) != "self":
        return
    key = "self." + _text(attr)
    type_node = node.child_by_field_name("type")
    if type_node is not None:
        _record_receiver_key(receiver_types, key, _type_text(type_node))
    if right is None:
        return
    if right.type == "call":
        func = right.child_by_field_name("function")
        if func is not None:
            _record_receiver_key(receiver_types, key,
                                 _constructor_type(_text(func)))
    elif right.type == "identifier":
        for type_text in receiver_types.get(_text(right), ()):
            _record_receiver_key(receiver_types, key, type_text)


def _py_all_names(node):
    """Names in a `__all__ = [...]` / `__all__ += (...)` literal: the
    module's declared public API, recorded as its exports."""
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or _text(left) != "__all__" or right is None:
        return []
    if right.type not in ("list", "tuple", "set"):
        return []
    names = []
    for child in right.children:
        if child.type != "string":
            continue
        content = next((c for c in child.children
                        if c.type == "string_content"), None)
        if content is not None:
            names.append(_text(content))
    return names


# A settings-style dotted path: at least two dots, so "app.views" and
# version-ish strings never qualify. The resolver additionally requires
# the path to resolve to a real repo file before it marks anything used.
_DOTTED_STRING_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){2,}")


def _py_bases(node):
    """Superclass expressions of a class_definition, as written:
    `class C(Mixin, mod.Base, Generic[T], metaclass=M)` records
    ["Mixin", "mod.Base", "Generic"]. Keyword arguments are not bases."""
    superclasses = node.child_by_field_name("superclasses")
    if superclasses is None:
        return ()
    bases = []
    for child in superclasses.children:
        if child.type in ("identifier", "attribute"):
            bases.append(_text(child))
        elif child.type == "subscript":
            value = child.child_by_field_name("value")
            if value is not None and value.type in ("identifier", "attribute"):
                bases.append(_text(value))
    return tuple(bases)


def _extract_python(root):
    imports, defs, exports, calls = [], [], [], []
    receiver_types = {}
    dotted_strings = []
    for node, ancestors in _iter_nodes(root):
        if node.type == "import_statement":
            imports.extend(_py_plain_imports(node))
        elif node.type == "import_from_statement":
            imports.append(_py_from_import(node))
        elif node.type in ("function_definition", "class_definition"):
            name = node.child_by_field_name("name")
            if name is None:
                continue
            kind = "function" if node.type == "function_definition" else "class"
            parent = _enclosing_class(ancestors)
            if kind == "function" and parent:
                kind = "method"
            decorated = any(a.type == "decorated_definition"
                            for a in ancestors)
            defs.append(
                schema.def_record(kind, _text(name), _lineno(node),
                                   _end_lineno(node), parent,
                                   decorated=decorated,
                                   bases=_py_bases(node)
                                   if kind == "class" else ())
            )
        elif node.type in ("assignment", "augmented_assignment"):
            # `__all__ = [...]`: the declared public API surface.
            for name in _py_all_names(node):
                if name not in exports:
                    exports.append(name)
            if node.type != "assignment":
                continue
            # `store: Store = Store()`: the annotated receiver's type,
            # so the resolver can chase store.create() to Store.create.
            _record_receiver_type(receiver_types,
                                  node.child_by_field_name("left"),
                                  node.child_by_field_name("type"))
            # Class-body `store: Store` annotates self.store too.
            left = node.child_by_field_name("left")
            type_node = node.child_by_field_name("type")
            if (left is not None and left.type == "identifier"
                    and type_node is not None
                    and _enclosing_class(ancestors)
                    and not any(a.type == "function_definition"
                                for a in ancestors)):
                _record_receiver_key(receiver_types,
                                     "self." + _text(left),
                                     _type_text(type_node))
            # `store = Store()` / `self.store = Store()`: constructed
            # receiver types.
            _record_assignment_receiver(receiver_types, node)
            # `DEFAULT = ZipArchive`: a name assigned as a value is
            # used, exactly like a name passed as an argument.
            right = node.child_by_field_name("right")
            if right is not None:
                for ref in _py_direct_refs(right):
                    _record_ref(calls, ref, _lineno(right))
        elif node.type == "typed_parameter":
            # `def make(store: Store)`: the parameter's annotation.
            # The name is the first child; the type is the `type` field.
            name = node.children[0] if node.children else None
            _record_receiver_type(receiver_types, name,
                                  node.child_by_field_name("type"))
        elif node.type in ("dictionary", "list", "tuple", "set"):
            # {'zip': ZipArchive}, [Handler]: names held as values in
            # a container are used. Nested containers arrive as their
            # own nodes; string keys are data, never references. A
            # name or attribute key ({Handler: 1},
            # {Color.RED.value: 1}) is a reference like any value.
            for child in node.children:
                if child.type == "pair":
                    key = child.child_by_field_name("key")
                    if key is not None:
                        for ref in _py_direct_refs(key):
                            _record_ref(calls, ref, _lineno(key))
                    value = child.child_by_field_name("value")
                else:
                    value = child
                if value is not None:
                    for ref in _py_direct_refs(value):
                        _record_ref(calls, ref, _lineno(value))
        elif node.type in ("default_parameter",
                           "typed_default_parameter"):
            # `def make(handler=ZipArchive)`: a default value is a
            # reference evaluated at definition time.
            value = node.child_by_field_name("value")
            if value is not None:
                for ref in _py_direct_refs(value):
                    _record_ref(calls, ref, _lineno(value))
        elif node.type == "decorator":
            # `@register` without parentheses: the bare name is a
            # reference (the call form is recorded as a call).
            for child in node.children:
                for ref in _py_direct_refs(child):
                    _record_ref(calls, ref, _lineno(child))
        elif node.type == "call":
            dynamic = _py_dynamic_import(node)
            if dynamic is not None:
                imports.append(dynamic)
            else:
                calls.append(_py_call(node))
        elif node.type == "return_statement":
            # `return _inner`: a returned name is used by the caller.
            for child in node.children:
                for ref in _py_arg_refs(child):
                    _record_ref(calls, ref, _lineno(child))
        elif node.type == "type":
            # `def f(req: CodeRequest)`: names in type position are
            # references, including inside unions and generics
            # (`brand: Brand | None`, `dict[str, Handler]`), where
            # the identifier is nested below the type node.
            for child, _anc in _iter_nodes(node):
                if child.type == "identifier":
                    calls.append(schema.call_record(_text(child), None,
                                                    _lineno(child)))
        elif node.type == "string":
            # "pkg.backends.redis.RedisCache": frameworks load by this
            # string, never by import. Recorded raw; the resolver
            # decides whether it points at a real repo file.
            # ponytail: Python only; JS settings-string loading is not
            # a convention worth the false-hiding risk yet.
            content = next((c for c in node.children
                            if c.type == "string_content"), None)
            if content is not None:
                text = _text(content)
                if (_DOTTED_STRING_RE.fullmatch(text)
                        and text not in dotted_strings):
                    dotted_strings.append(text)
    return imports, defs, exports, calls, receiver_types, dotted_strings


def _py_main_guard(root):
    """True when the file has an `if __name__ == "__main__":` block.

    Text match inside the if condition, not a full comparison parse:
    nobody writes `__name__` and `__main__` in one condition by accident.
    """
    for node, _ in _iter_nodes(root):
        if node.type != "if_statement":
            continue
        condition = node.child_by_field_name("condition")
        if condition is None:
            continue
        text = _text(condition)
        if "__name__" in text and "__main__" in text:
            return True
    return False


def _py_plain_imports(node):
    """import os, sys as system -> one record per module."""
    body = " ".join(_text(node).split())
    body = body[len("import "):]
    records = []
    for part in body.split(","):
        part = part.strip()
        name, _, alias = part.partition(" as ")
        records.append(schema.import_record(name.strip(), alias=(alias.strip() or None),
                                            lineno=_lineno(node)))
    return records


def _py_from_import(node):
    body = " ".join(_text(node).split())
    match = _FROM_RE.match(body)
    if not match:
        return schema.import_record(body, lineno=_lineno(node))
    module, names = match.group(1), match.group(2).strip("() ")
    parsed = []
    for part in names.split(","):
        part = part.strip()
        if not part or part == "*":
            continue
        name, _, alias = part.partition(" as ")
        parsed.append({"name": name.strip(), "alias": alias.strip() or None})
    return schema.import_record(module, names=parsed, lineno=_lineno(node), kind="from")


def _py_call(node):
    func = node.child_by_field_name("function")
    if func is None:
        return schema.call_record("", None, _lineno(node))
    dotted = _text(func)
    if "." in dotted:
        receiver, _, name = dotted.rpartition(".")
    else:
        receiver, name = None, dotted
    return schema.call_record(name, receiver, _lineno(node),
                              args=_py_call_args(node))


def _py_call_args(node):
    """Name references in argument position (callbacks, Depends, thread
    targets). Nested calls are recorded as calls themselves; literals,
    splats and subscripts are not name references."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return []
    refs = []
    for child in arguments.children:
        refs.extend(_py_arg_refs(child))
    return refs


def _record_ref(calls, ref, lineno):
    """Record a value reference as a call-shaped edge source: the
    resolver treats a bare name like a call target and a dotted name
    like a receiver call, which is exactly how a referenced class
    or function resolves."""
    if "." in ref:
        receiver, _, name = ref.rpartition(".")
    else:
        receiver, name = None, ref
    if name:
        calls.append(schema.call_record(name, receiver, lineno))


def _py_direct_refs(node):
    """[dotted name] when node itself is a name reference, else [].
    Containers are handled by their own node visit, so this never
    recurses into them. Parenthesized values, union aliases
    (`Alias = A | B`), and subscripted generics held as values
    (`Annotated[A | B, Field()]`, `WithAnnotations[Stock, Extra]`)
    are references to every name they hold."""
    if node.type == "identifier":
        return [_text(node)]
    if node.type == "attribute":
        return [_py_dotted(node)]
    if node.type == "parenthesized_expression":
        refs = []
        for child in node.children:
            refs.extend(_py_direct_refs(child))
        return refs
    if node.type == "binary_operator":
        refs = []
        for side in ("left", "right"):
            child = node.child_by_field_name(side)
            if child is not None:
                refs.extend(_py_direct_refs(child))
        return refs
    if node.type == "subscript":
        refs = []
        for child in node.children:
            if child.type in ("identifier", "attribute",
                              "parenthesized_expression",
                              "binary_operator", "subscript"):
                refs.extend(_py_direct_refs(child))
        return refs
    return []


def _py_arg_refs(node):
    if node.type in ("identifier", "attribute", "binary_operator",
                     "subscript"):
        return _py_direct_refs(node)
    if node.type == "keyword_argument":
        value = node.child_by_field_name("value")
        return _py_arg_refs(value) if value is not None else []
    if node.type in ("dictionary", "list", "tuple", "set",
                     "parenthesized_expression"):
        # f([Handler]), return {'zip': ZipArchive}: references held
        # in a container argument are still references.
        refs = []
        for child in node.children:
            value = (child.child_by_field_name("value")
                     if child.type == "pair" else child)
            if value is not None:
                refs.extend(_py_arg_refs(value))
        return refs
    return []


def _py_dotted(node):
    obj = node.child_by_field_name("object")
    attr = node.child_by_field_name("attribute")
    if obj is None or attr is None:
        return _text(node)
    head = _py_dotted(obj) if obj.type == "attribute" else _text(obj)
    return head + "." + _text(attr)


_DYNAMIC_CALLS = {"importlib.import_module", "__import__"}


def _py_dynamic_import(node):
    """importlib.import_module("pkg.mod") with a literal: a real dependency.

    Only the literal-string case; anything computed stays invisible, and
    the file it would have pointed at keeps its ghost status. That is the
    documented ceiling: literal dynamic imports resolve, the rest do not.
    """
    func = node.child_by_field_name("function")
    if func is None or _text(func) not in _DYNAMIC_CALLS:
        return None
    args = node.child_by_field_name("arguments")
    if args is None:
        return None
    for arg in args.children:
        if arg.type == "string":
            return schema.import_record(_text(arg).strip("\"'"),
                                        lineno=_lineno(node), kind="dynamic")
    return None


# ---------------------------------------------------------------------------
# Angular templates: bindings name component members no call ever names
# ---------------------------------------------------------------------------

# Expression contexts in a template that bind component members:
# {{ interpolation }}, [prop] / [(two-way)] / (event) / *structural
# attribute values, and @if/@for/@switch control-flow headers. Plain
# text and plain attribute values are data, never references, so a
# member named only there stays flaggable.
_TEMPLATE_EXPR_RES = (
    re.compile(r"\{\{(.*?)\}\}", re.S),
    re.compile(r"""[\[\(][\w.\-$\]]+[\]\)]\s*=\s*"([^"]*)\""""),
    re.compile(r"""[\[\(][\w.\-$\]]+[\]\)]\s*=\s*'([^']*)'"""),
    re.compile(r"""\*[\w]+\s*=\s*"([^"]*)\""""),
    re.compile(r"""\*[\w]+\s*=\s*'([^']*)'"""),
    re.compile(r"@let\s+\w+\s*=\s*([^;]+);"),
)
_TEMPLATE_CONTROL_RE = re.compile(r"@(?:if|else if|for|switch|case)\s*\(")
_TEMPLATE_KEYWORDS = {
    "true", "false", "null", "undefined", "this", "new", "in", "of",
    "instanceof", "typeof", "let", "as", "track", "$event", "$index",
    "$count", "$first", "$last", "$even", "$odd",
}
_TEMPLATE_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_TEMPLATE_STRING_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
# Template-local declarations: @for (item of items), let-item in
# ng-template, #ref template reference variables. Locals shadow
# members, so they never count as member references.
_TEMPLATE_LOCAL_RES = (
    re.compile(r"@for\s*\(\s*([A-Za-z_$][\w$]*)\s+of\b"),
    re.compile(r"\blet-([A-Za-z_$][\w$]*)"),
    re.compile(r"\*[\w]+\s*=\s*\"let\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"#([A-Za-z_$][\w$]*)"),
    re.compile(r"@let\s+([A-Za-z_$][\w$]*)\s*="),
)


def _template_control_exprs(text):
    """@if/@for/@switch header expressions, balanced-paren scanned so
    `@if (items().length && ready)` keeps the whole condition."""
    exprs = []
    for match in _TEMPLATE_CONTROL_RE.finditer(text):
        depth, i, in_string = 1, match.end(), None
        while i < len(text) and depth:
            ch = text[i]
            if in_string:
                if ch == in_string and text[i - 1] != "\\":
                    in_string = None
            elif ch in "\"'`":
                in_string = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        if depth == 0:
            exprs.append(text[match.end():i - 1])
    return exprs


def template_identifiers(text):
    """Member names an Angular template binds, conservatively.

    Only expression contexts count (see _TEMPLATE_EXPR_RES); inside an
    expression, a root identifier counts unless it is a keyword, a
    template local, a property after a dot, a pipe name after |, or
    an object-literal key. The resolver only honors names matching a
    def in the component file, so a stray identifier hides nothing.
    # ponytail: regex plus a balanced-paren scan over template text,
    # not an Angular parser; anything it cannot read cleanly can only
    # miss a reference, never invent one.
    """
    locals_ = set()
    for pattern in _TEMPLATE_LOCAL_RES:
        locals_.update(pattern.findall(text))
    refs = []
    exprs = [expr for pattern in _TEMPLATE_EXPR_RES
             for expr in pattern.findall(text)]
    exprs.extend(_template_control_exprs(text))
    for expr in exprs:
        expr = _TEMPLATE_STRING_RE.sub("''", expr)
        for match in _TEMPLATE_IDENT_RE.finditer(expr):
            name = match.group()
            before = expr[:match.start()].rstrip()
            after = expr[match.end():].lstrip()
            if name in _TEMPLATE_KEYWORDS or name in locals_:
                continue
            if before.endswith((".", "|")):
                continue  # property access or pipe name
            if after.startswith(":") and before.endswith(("{", ",")):
                continue  # object-literal key, not a reference
            if name not in refs:
                refs.append(name)
    return refs


def _js_template_info(node):
    """(template_url, template_refs) from a @Component decorator pair.

    `templateUrl: './x.component.html'` records the path as written;
    an inline `template: '...'` records its bound member names.
    Anything computed (a variable, a call) records nothing.
    """
    key = node.child_by_field_name("key")
    value = node.child_by_field_name("value")
    if key is None or value is None:
        return None, ()
    name = _text(key).strip("\"'")
    if name == "templateUrl" and value.type == "string":
        return _text(value).strip("\"'`"), ()
    if name == "template" and value.type in ("string", "template_string"):
        return None, tuple(template_identifiers(_text(value)))
    return None, ()


# ---------------------------------------------------------------------------
# JavaScript / TypeScript (same node types, different parser per extension)
# ---------------------------------------------------------------------------

def _extract_js(root):
    imports, defs, exports, calls = [], [], [], []
    default_export = None
    receiver_types = {}
    template_url, template_refs = None, ()
    # class_body node id -> a decorator sibling precedes the next
    # method/accessor (@ViewChild setter): the framework invokes it.
    decorated_bodies = set()
    for node, ancestors in _iter_nodes(root):
        if node.type == "import_statement":
            imports.append(_js_import(node))
        elif node.type in ("function_declaration", "generator_function_declaration",
                           "class_declaration",
                           "abstract_class_declaration"):
            name = node.child_by_field_name("name")
            if name is None:
                continue
            kind = "class" if "class" in node.type else "function"
            parent = _enclosing_class(ancestors)
            if kind == "function" and parent:
                kind = "method"
            bases = ()
            if kind == "class":
                superclass = _js_superclass(node)
                if superclass is not None:
                    bases = (superclass,)
            defs.append(schema.def_record(kind, _text(name), _lineno(node),
                                          _end_lineno(node), parent,
                                          bases=bases))
        elif node.type == "decorator":
            # A decorator directly in a class body precedes the next
            # method/accessor (@ViewChild setter, @HostListener): the
            # framework invokes it, no call edge ever points at it.
            if ancestors and ancestors[-1].type == "class_body":
                decorated_bodies.add(id(ancestors[-1]))
        elif node.type == "pair":
            url, refs = _js_template_info(node)
            if url is not None:
                template_url = url
            if refs:
                template_refs = refs
            if not _js_export_surface(ancestors):
                # {zip: ZipArchive}: a name held as an object value is
                # used. The key is data, never a reference. Inside an
                # export surface it is not a use: JS unused-export
                # detection depends on exported names staying flaggable.
                value = node.child_by_field_name("value")
                if value is not None:
                    for ref in _js_direct_refs(value):
                        _record_ref(calls, ref, _lineno(value))
        elif node.type == "method_definition":
            name = node.child_by_field_name("name")
            decorated = bool(ancestors
                             and id(ancestors[-1]) in decorated_bodies)
            if decorated:
                decorated_bodies.discard(id(ancestors[-1]))
            if name is not None:
                defs.append(schema.def_record(
                    "method", _text(name), _lineno(node),
                    _end_lineno(node), _enclosing_class(ancestors),
                    decorated=decorated))
        elif node.type == "variable_declarator":
            record = _js_var_function(node)
            if record is not None:
                defs.append(record)
            # `const store: Store = new Store()`: the annotated receiver.
            _record_receiver_type(receiver_types,
                                  node.child_by_field_name("name"),
                                  node.child_by_field_name("type"))
            # `const handler = ZipArchive`: assigned value reference.
            value = node.child_by_field_name("value")
            if value is not None:
                for ref in _js_direct_refs(value):
                    _record_ref(calls, ref, _lineno(value))
            # `const store = new Store()`: the constructed receiver.
            if value is not None and value.type == "new_expression":
                ctor = value.child_by_field_name("constructor")
                if ctor is not None:
                    _record_receiver_text(
                        receiver_types, node.child_by_field_name("name"),
                        _constructor_type(_text(ctor)))
        elif node.type in ("required_parameter", "optional_parameter"):
            # `function make(store: Store)`: the parameter's annotation.
            _record_receiver_type(receiver_types,
                                  node.child_by_field_name("pattern"),
                                  node.child_by_field_name("type"))
        elif node.type == "export_statement":
            names, default = _js_export_info(node)
            exports.extend(names)
            if default is not None:
                default_export = default
            reexport = _js_reexport(node)
            if reexport is not None:
                imports.append(reexport)
        elif node.type == "call_expression":
            record = _js_call(node, ancestors)
            if record is not None:
                kind, payload = record
                (imports if kind == "import" else calls).append(payload)
        elif node.type == "new_expression":
            # `new App()` uses App exactly like Python's `App()` call;
            # without a call edge a locally defined class instantiated
            # this way was flagged as a ghost.
            ctor = node.child_by_field_name("constructor")
            if ctor is not None:
                dotted = _text(ctor)
                if "." in dotted:
                    receiver, _, name = dotted.rpartition(".")
                else:
                    receiver, name = None, dotted
                calls.append(schema.call_record(
                    name, receiver, _lineno(node),
                    args=_js_call_args(node)))
        elif node.type in ("jsx_opening_element", "jsx_self_closing_element"):
            # `<Progress/>` is a real reference to the component; lowercase
            # names are intrinsic elements (<div>), not references.
            name_node = next((c for c in node.children
                              if c.type in ("identifier", "jsx_identifier",
                                            "nested_identifier")), None)
            if name_node is not None:
                text = _text(name_node).split(".")[0]
                if text[:1].isupper():
                    calls.append(schema.call_record(text, None,
                                                    _lineno(name_node)))
        elif node.type == "jsx_expression":
            # `{onSelect}` and `{cond ? undefined : onRerun}`: identifiers
            # in JSX expressions are references. Recorded as calls so local
            # and imported names resolve through the usual machinery.
            for ref in _jsx_refs(node):
                calls.append(schema.call_record(ref, None, _lineno(node)))
        elif node.type == "array" and not _js_export_surface(ancestors):
            for child in node.children:
                for ref in _js_direct_refs(child):
                    _record_ref(calls, ref, _lineno(child))
        elif (node.type == "shorthand_property_identifier"
              and not _js_export_surface(ancestors)):
            # {ZipArchive}: shorthand value reference.
            _record_ref(calls, _text(node), _lineno(node))
        elif node.type == "return_statement":
            for child in node.children:
                for ref in _js_direct_refs(child):
                    _record_ref(calls, ref, _lineno(child))
        elif node.type == "assignment_expression":
            exports.extend(_js_cjs_export(node))
            # `handler = ZipArchive`: assigned value reference, unless
            # the assignment IS the export surface (module.exports).
            right = node.child_by_field_name("right")
            if right is not None and not _js_export_surface((node,)):
                for ref in _js_direct_refs(right):
                    _record_ref(calls, ref, _lineno(right))
            # `store = new Store();`: the constructed receiver.
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if (left is not None and left.type == "identifier"
                    and right is not None
                    and right.type == "new_expression"):
                ctor = right.child_by_field_name("constructor")
                if ctor is not None:
                    _record_receiver_text(receiver_types, left,
                                          _constructor_type(_text(ctor)))
    return (imports, defs, exports, calls, default_export, receiver_types,
            template_url, template_refs)


def _js_import(node):
    source = next((c for c in node.children if c.type == "string"), None)
    module = _text(source).strip("\"'`") if source is not None else ""
    names, alias, default = [], None, None
    clause = next((c for c in node.children if c.type == "import_clause"), None)
    if clause is not None:
        for child in clause.children:
            if child.type == "identifier":
                default = _text(child)
            elif child.type == "namespace_import":
                alias = _text(child).split()[-1]
            elif child.type == "named_imports":
                for spec in child.children:
                    if spec.type != "import_specifier":
                        continue
                    name = spec.child_by_field_name("name")
                    spec_alias = spec.child_by_field_name("alias")
                    names.append({
                        "name": _text(name) if name is not None else "",
                        "alias": _text(spec_alias) if spec_alias is not None else None,
                    })
    record = schema.import_record(module, names=names, alias=alias,
                                  lineno=_lineno(node), kind="from")
    if default:
        record["default"] = default
    return record


def _js_reexport(node):
    """`export { a, b as c } from "./m"` / `export * from "./m"` record.

    A barrel re-export is a dependency on the source module, recorded
    as an import of kind "reexport" so resolution can chase the
    exported name back to its definition. Names carry the original
    name plus the exported alias; `export *` carries none, meaning
    every name. A plain `export { a }` with no source returns None.
    """
    source = next((c for c in node.children if c.type == "string"), None)
    if source is None:
        return None
    names = []
    clause = next((c for c in node.children
                   if c.type == "export_clause"), None)
    if clause is not None:
        for spec in clause.children:
            if spec.type != "export_specifier":
                continue
            name = spec.child_by_field_name("name")
            alias = spec.child_by_field_name("alias")
            names.append({
                "name": _text(name) if name is not None else "",
                "alias": _text(alias) if alias is not None else None,
            })
    return schema.import_record(_text(source).strip("\"'`"), names=names,
                                lineno=_lineno(node), kind="reexport")


def _js_var_function(node):
    """const f = () => {} / function f() {} assigned to a variable."""
    value = node.child_by_field_name("value")
    if value is None or value.type not in ("arrow_function", "function_expression",
                                           "generator_function"):
        return None
    name = node.child_by_field_name("name")
    if name is None:
        return None
    return schema.def_record("function", _text(name), _lineno(node),
                             _end_lineno(node))


def _js_export_info(node):
    """export { a, b as c } / export function f() / export default ...

    Returns (names, default_name). `export { x as default }` counts as a
    default export too.
    """
    names, default = [], None
    is_default = re.match(r"\s*export\s+default\b", _text(node)) is not None
    for child in node.children:
        if child.type == "export_clause":
            for spec in child.children:
                if spec.type != "export_specifier":
                    continue
                name = spec.child_by_field_name("name")
                spec_alias = spec.child_by_field_name("alias")
                text = _text(name) if name is not None else ""
                alias = _text(spec_alias) if spec_alias is not None else None
                if not text:
                    continue
                names.append(text)
                if is_default or alias == "default":
                    default = text
        elif child.type in ("function_declaration", "generator_function_declaration",
                            "class_declaration",
                            "abstract_class_declaration",
                            "variable_declarator"):
            name = child.child_by_field_name("name")
            if name is not None:
                names.append(_text(name))
                if is_default:
                    default = _text(name)
    return names, default


def _js_call(node, ancestors):
    """Returns ("call", record) or ("import", record) for require("x")."""
    func = node.child_by_field_name("function")
    if func is None:
        return None
    if func.type == "import":
        # dynamic import("./chunk.js"): same treatment as a static import
        # when the specifier is a literal, invisible otherwise
        args = node.child_by_field_name("arguments")
        if args is not None:
            for arg in args.children:
                if arg.type == "string":
                    return ("import", schema.import_record(
                        _text(arg).strip("\"'`"), lineno=_lineno(node),
                        kind="dynamic"))
        return None
    dotted = _text(func)
    if dotted == "require":
        args = node.child_by_field_name("arguments")
        if args is not None:
            for arg in args.children:
                if arg.type == "string":
                    return ("import", schema.import_record(
                        _text(arg).strip("\"'`"),
                        names=_js_require_names(ancestors),
                        lineno=_lineno(node), kind="require"))
        return None
    if "." in dotted:
        receiver, _, name = dotted.rpartition(".")
    else:
        receiver, name = None, dotted
    return ("call", schema.call_record(name, receiver, _lineno(node),
                                       args=_js_call_args(node)))


def _js_call_args(node):
    """Name references in argument position, mirroring _py_call_args."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return []
    refs = []
    for child in arguments.children:
        refs.extend(_js_arg_refs(child))
    return refs


def _js_export_surface(ancestors):
    """True inside `export ...` or a `module.exports = ...` /
    `exports.x = ...` assignment: names there are export surface,
    and unused-export detection needs them flaggable, so value
    references inside do not count as uses."""
    for node in ancestors:
        if node.type == "export_statement":
            return True
        if node.type == "assignment_expression":
            left = node.child_by_field_name("left")
            if left is not None and _text(left).startswith(
                    ("module.exports", "exports.")):
                return True
    return False


def _js_direct_refs(node):
    """[dotted name] when node itself is a name reference, else []."""
    if node.type == "identifier":
        return [_text(node)]
    if node.type == "member_expression":
        return [_js_dotted(node)]
    return []


def _js_arg_refs(node):
    if node.type == "identifier":
        return [_text(node)]
    if node.type == "member_expression":
        return [_js_dotted(node)]
    if node.type in ("array", "object"):
        # f([Handler]), f({zip: ZipArchive}): container-held
        # references are still references.
        refs = []
        for child in node.children:
            if child.type == "pair":
                value = child.child_by_field_name("value")
                if value is not None:
                    refs.extend(_js_arg_refs(value))
            elif child.type == "shorthand_property_identifier":
                refs.append(_text(child))
            else:
                refs.extend(_js_arg_refs(child))
        return refs
    return []


def _js_dotted(node):
    obj = node.child_by_field_name("object")
    prop = node.child_by_field_name("property")
    if obj is None or prop is None:
        return _text(node)
    head = _js_dotted(obj) if obj.type == "member_expression" else _text(obj)
    return head + "." + _text(prop)


def _jsx_refs(node):
    """Identifier references inside a JSX expression.

    Nested calls are skipped (their function and arguments are recorded
    separately); member expressions contribute their base object.
    """
    refs = []
    for child in node.children:
        if child.type == "call_expression":
            continue
        if child.type == "identifier":
            refs.append(_text(child))
        elif child.type == "member_expression":
            refs.append(_js_dotted(child).split(".")[0])
        else:
            refs.extend(_jsx_refs(child))
    return refs


def _js_require_names(ancestors):
    """Names bound by `const { a, b: c } = require("./m")`.

    Without these, every destructured require() looks like a bare module
    load and the used names never resolve. `const x = require("./m")`
    (no destructuring) binds nothing here; call resolution handles the
    `x.name()` shape through the namespace instead.
    """
    if not ancestors:
        return []
    parent = ancestors[-1]
    if parent.type != "variable_declarator":
        return []
    name = parent.child_by_field_name("name")
    if name is None or name.type != "object_pattern":
        return []
    bound = []
    for child in name.children:
        if child.type in ("shorthand_property_identifier",
                          "shorthand_property_identifier_pattern"):
            bound.append({"name": _text(child), "alias": None})
        elif child.type in ("pair", "pair_pattern"):
            key = child.child_by_field_name("key")
            value = child.child_by_field_name("value")
            if key is not None:
                bound.append({
                    "name": _text(key),
                    "alias": _text(value) if value is not None and "identifier" in value.type else None,
                })
    return bound


def _js_cjs_export(node):
    """Names exposed through CommonJS: a list, possibly empty.

    `module.exports = { parse, stringify }` exposes both keys;
    `module.exports = something` exposes an unknowable shape, so it
    reports nothing (the file-level edge from require() still exists).
    """
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or left.type != "member_expression":
        return []
    dotted = _text(left)
    if dotted == "module.exports":
        if right is not None and right.type == "object":
            names = []
            for child in right.children:
                if child.type == "shorthand_property_identifier":
                    names.append(_text(child))
                elif child.type == "pair":
                    key = child.child_by_field_name("key")
                    if key is not None:
                        names.append(_text(key).strip("\"'`"))
            return names
        return []
    for prefix in ("module.exports.", "exports."):
        if dotted.startswith(prefix):
            return [dotted[len(prefix):]]
    return []
