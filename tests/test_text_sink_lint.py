"""Every ``pn.ui.Typography`` and ``pn.ui.Alert`` in FlowDash gets text that is escaped or its own markup.

Both render their ``object`` as Markdown with raw HTML and MathJax (see
``panel_flowdash.ui.text``), so a dashboard title, a column name, a model's output or an
error message that reaches one unescaped can run script in the viewer's browser. This
lint walks the source and rejects any call or ``.object`` assignment whose text is not
built only from literals and escaped values.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "panel_flowdash"

SINKS = frozenset({"Typography", "Alert"})
# Calls whose result is safe Markdown whatever their arguments.
ESCAPERS = frozenset({"escape_markdown", "code_span", "code_block", "column_icon_html"})
# Calls whose result is a number or a bool, never markup.
NUMERIC = frozenset({"len", "int", "float", "round", "abs", "sum", "min", "max", "bool"})
# Calls that return Typography or Alert components with escaped text.
SAFE_BUILDERS = frozenset({"text_typography", "text_alert"})
STRING_METHODS = frozenset({"strip", "rstrip", "lstrip", "capitalize", "title", "lower", "upper"})
# FlowDash helpers that return a pane rather than a string.
COMPONENT_BUILDERS = frozenset({"markdown_pane", "alert_pane"})
# Bodies of those helpers, which hand their caller's Markdown to a sink on purpose.
MARKUP_HELPERS = frozenset({("panel_flowdash/ui/text.py", "alert_pane")})
NUMERIC_SPEC = set("bcdeEfFgGnoxX%,_")


def _is_sink(func: ast.expr) -> bool:
    if isinstance(func, ast.Attribute):
        return func.attr in SINKS and isinstance(func.value, (ast.Attribute, ast.Name))
    return isinstance(func, ast.Name) and func.id in SINKS


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


class _Scope:
    """Assignments to names in one function or module, for following a name to its value."""

    def __init__(self, node: ast.AST, parent: _Scope | None = None):
        self.parent = parent
        self.values: dict[str, list[ast.expr]] = {}
        self.unknown: set[str] = set()
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        if parent is None:
            for child in ast.walk(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions.setdefault(child.name, []).append(child)
        for child in _own_nodes(node):
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    self._bind(target, child.value)
            elif isinstance(child, (ast.AnnAssign, ast.AugAssign)) and child.value is not None:
                self._bind(child.target, child.value)
            elif isinstance(child, (ast.For, ast.comprehension)):
                self._unknown(child.target)
            elif isinstance(child, (ast.With, ast.AsyncWith)):
                for item in child.items:
                    if item.optional_vars is not None:
                        self._unknown(item.optional_vars)
            elif isinstance(child, ast.NamedExpr):
                self._bind(child.target, child.value)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for arg in [*node.args.args, *node.args.kwonlyargs, *node.args.posonlyargs]:
                self.unknown.add(arg.arg)

    def root(self) -> _Scope:
        return self.parent.root() if self.parent else self

    def lookup(self, name: str) -> list[ast.expr] | None:
        """The values *name* is assigned, or None when it may hold anything."""
        if name in self.unknown:
            return None
        if name in self.values:
            return self.values[name]
        return self.parent.lookup(name) if self.parent else None

    def _bind(self, target: ast.expr, value: ast.expr) -> None:
        if isinstance(target, ast.Name):
            self.values.setdefault(target.id, []).append(value)
        elif not isinstance(target, ast.Attribute):
            # Setting an attribute leaves the name bound to the same object; an item
            # assignment or unpacking may change what it holds.
            self._unknown(target)

    def _unknown(self, target: ast.expr) -> None:
        for name in ast.walk(target):
            if isinstance(name, ast.Name):
                self.unknown.add(name.id)


def _own_nodes(node: ast.AST):
    """Walk *node* without entering nested functions or classes."""
    todo = list(ast.iter_child_nodes(node))
    if isinstance(node, ast.Lambda):
        todo = [node.body]
    while todo:
        child = todo.pop()
        yield child
        if not isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            todo.extend(ast.iter_child_nodes(child))


def _safe(node: ast.expr | None, scope: _Scope, seen: frozenset[str] = frozenset()) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Constant):
        return not isinstance(node.value, bytes)
    if isinstance(node, ast.JoinedStr):
        return all(_safe(part, scope, seen) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        spec = node.format_spec
        if isinstance(spec, ast.JoinedStr) and all(
            isinstance(v, ast.Constant) for v in spec.values
        ):
            text = "".join(str(v.value) for v in spec.values)
            if text and text[-1] in NUMERIC_SPEC:
                return True
        return _safe(node.value, scope, seen)
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mod):
            return False
        return _safe(node.left, scope, seen) and _safe(node.right, scope, seen)
    if isinstance(node, ast.IfExp):
        return _safe(node.body, scope, seen) and _safe(node.orelse, scope, seen)
    if isinstance(node, ast.BoolOp):
        return all(_safe(value, scope, seen) for value in node.values)
    if isinstance(node, (ast.Compare, ast.UnaryOp)):
        return True
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_safe(item, scope, seen) for item in node.elts)
    if isinstance(node, (ast.GeneratorExp, ast.ListComp)):
        return _safe(node.elt, scope, seen)
    if isinstance(node, ast.Lambda):
        return _safe(node.body, _Scope(node, scope), seen)
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "object"
        and isinstance(node.value, ast.Call)
    ):
        return _call_name(node.value) in SAFE_BUILDERS
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name in ESCAPERS or name in NUMERIC:
            return True
        if name == "pipe" and isinstance(node.func, ast.Attribute) and node.args:
            # value.rx.pipe(fn): the text is whatever fn returns.
            return _safe(node.args[0], scope, seen)
        if name == "bind" and node.args:
            return _safe(node.args[0], scope, seen)
        if name == "join" and isinstance(node.func, ast.Attribute):
            return _safe(node.func.value, scope, seen) and all(
                _safe(arg, scope, seen) for arg in node.args
            )
        if name == "format" and isinstance(node.func, ast.Attribute):
            return _safe(node.func.value, scope, seen) and all(
                _safe(arg, scope, seen) for arg in [*node.args, *(k.value for k in node.keywords)]
            )
        if name in STRING_METHODS and isinstance(node.func, ast.Attribute):
            return _safe(node.func.value, scope, seen)
        _, defs = _local_defs(node, scope, seen)
        if defs:
            return all(_returns_safe(fn, scope.root(), seen | {f"def {name}"}) for fn in defs)
        return False
    if isinstance(node, ast.Name):
        values = scope.lookup(node.id)
        if node.id in seen or values is None:
            return False
        return all(_safe(value, scope, seen | {node.id}) for value in values)
    return False


def _returns_safe(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, module: _Scope, seen, check=None
) -> bool:
    """Whether every value a module-level function or method returns is safe text."""
    check = check or _safe
    scope = _Scope(fn, module)
    returns = [node.value for node in _own_nodes(fn) if isinstance(node, ast.Return)]
    return bool(returns) and all(check(value, scope, seen) for value in returns)


def _local_defs(node: ast.Call, scope: _Scope, seen: frozenset[str]):
    """The module's definitions of the function or method *node* calls, if it is FlowDash's own."""
    name = _call_name(node)
    local = isinstance(node.func, ast.Name) or (
        isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) in ("self", "cls")
    )
    if local and name and f"def {name}" not in seen:
        return name, scope.root().functions.get(name)
    return name, None


def _safe_mapping(
    node: ast.expr | None, scope: _Scope, seen: frozenset[str] = frozenset()
) -> bool:
    """Whether a mapping unpacked into ``.param.update(**...)`` sets ``object`` to safe text."""
    if isinstance(node, ast.Dict):
        safe = True
        for key, value in zip(node.keys, node.values, strict=True):
            if key is None:
                safe = _safe_mapping(value, scope, seen)
            elif isinstance(key, ast.Constant) and key.value == "object":
                safe = _safe(value, scope, seen)
            elif not isinstance(key, ast.Constant):
                return False
        return safe
    if isinstance(node, ast.Call):
        name, defs = _local_defs(node, scope, seen)
        return bool(defs) and all(
            _returns_safe(fn, scope.root(), seen | {f"def {name}"}, _safe_mapping) for fn in defs
        )
    if isinstance(node, ast.Name):
        values = scope.lookup(node.id)
        if node.id in seen or values is None:
            return False
        return all(_safe_mapping(value, scope, seen | {node.id}) for value in values)
    return False


def _text_args(call: ast.Call, scope: _Scope, components: set[str]) -> list[ast.expr]:
    """The arguments of a Typography or Alert call that are rendered as Markdown."""
    args = [kw.value for kw in call.keywords if kw.arg == "object"]
    if (isinstance(call.func, ast.Attribute) and call.func.attr == "Alert") or (
        isinstance(call.func, ast.Name) and call.func.id == "Alert"
    ):
        # Children of an Alert go through pn.panel, which renders a string as Markdown;
        # components are not strings.
        children = list(call.args)
        for kw in call.keywords:
            if kw.arg == "objects":
                if isinstance(kw.value, (ast.List, ast.Tuple)):
                    children += kw.value.elts
                else:
                    children.append(kw.value)
        args += [
            arg
            for arg in children
            if not isinstance(arg, ast.Starred) and not _component(arg, scope, components)
        ]
    else:
        args += call.args[:1]
    return args


def _component(node: ast.expr, scope: _Scope | None = None, components=frozenset()) -> bool:
    """Whether *node* is a component built in place, or a name or attribute only assigned one."""
    if isinstance(node, ast.Name) and scope is not None:
        values = scope.lookup(node.id)
        return bool(values) and all(_component(value) for value in values)
    if not isinstance(node, ast.Call):
        return ast.unparse(node) in components
    name = _call_name(node) or ""
    return name[:1].isupper() or name in SAFE_BUILDERS or name in COMPONENT_BUILDERS


def _components(tree: ast.AST) -> set[str]:
    """Attributes such as ``self._text`` that are only ever assigned a component."""
    assigned: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Attribute):
                    assigned.setdefault(ast.unparse(target), []).append(node.value)
    return {name for name, values in assigned.items() if all(map(_component, values))}


def _builds_sink(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Call) and (
        _is_sink(node.func) or _call_name(node) in SAFE_BUILDERS
    )


def sink_factories(tree: ast.AST) -> set[str]:
    """Functions in a module that return a Typography or Alert."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotated = node.returns is not None and any(
                name in ast.unparse(node.returns) for name in SINKS
            )
            returns = (n.value for n in _own_nodes(node) if isinstance(n, ast.Return))
            if annotated or any(_builds_sink(value) for value in returns):
                names.add(node.name)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Lambda):
            body = node.value.body
            if isinstance(body, ast.Call) and _is_sink(body.func):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return names


def _sink_targets(tree: ast.AST, factories: set[str]) -> set[str]:
    """Names and attributes assigned a Typography, Alert or a function's that returns one."""
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            call = node.value
            if _is_sink(call.func) or _call_name(call) in SAFE_BUILDERS | factories:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    targets.add(ast.unparse(target))
    return targets


def _scopes(tree: ast.AST):
    """Yield ``(node, scope)`` for every node, with the scope of its innermost function."""

    def visit(node: ast.AST, scope: _Scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            scope = _Scope(node, scope)
        yield node, scope
        for child in ast.iter_child_nodes(node):
            yield from visit(child, scope)

    yield from visit(tree, _Scope(tree))


def sink_attributes(tree: ast.AST, factories: set[str]) -> set[str]:
    """Attribute names ``self.<name>`` that hold a Typography or Alert, for other modules' writes."""
    return {
        target.split(".", 1)[1]
        for target in _sink_targets(tree, factories)
        if target.startswith("self.") and target.count(".") == 1
    }


def _is_target(node: ast.expr, targets: set[str], attributes: set[str]) -> bool:
    """Whether *node* names a Typography or Alert, here or as another object's attribute.

    An item of a layout or mapping (``row[0]``, ``alert.objects[0]``) may be either, so
    its text is checked too.
    """
    if isinstance(node, ast.Subscript) or ast.unparse(node) in targets:
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr in attributes
        and ast.unparse(node.value) not in ("self", "cls")
    )


def unescaped_sinks(
    source: str,
    filename: str = "<src>",
    factories: set[str] = frozenset(),
    attributes: set[str] = frozenset(),
) -> list[str]:
    tree = ast.parse(source, filename)
    targets = _sink_targets(tree, set(factories) | sink_factories(tree))
    components = _components(tree)

    def safe(value: ast.expr, scope: _Scope) -> bool:
        # Another sink's text was checked where it was set.
        copied = (
            isinstance(value, ast.Attribute)
            and value.attr == "object"
            and _is_target(value.value, targets, attributes)
        )
        return copied or _safe(value, scope)

    found: list[str] = []
    for node, scope in _scopes(tree):
        if isinstance(node, ast.Call) and _is_sink(node.func):
            for arg in _text_args(node, scope, components):
                if not _safe(arg, scope):
                    found.append(f"{filename}:{arg.lineno}: {ast.unparse(arg)}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "param"
            and _is_target(node.func.value.value, targets, attributes)
        ):
            for keyword in node.keywords:
                if (keyword.arg == "object" and not safe(keyword.value, scope)) or (
                    keyword.arg is None and not _safe_mapping(keyword.value, scope)
                ):
                    found.append(
                        f"{filename}:{keyword.value.lineno}: {ast.unparse(keyword.value)}"
                    )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setattr"
            and len(node.args) == 3
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "object"
            and _is_target(node.args[0], targets, attributes)
            and not safe(node.args[2], scope)
        ):
            found.append(f"{filename}:{node.lineno}: {ast.unparse(node.args[2])}")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr == "object"
                    and _is_target(target.value, targets, attributes)
                    and not safe(node.value, scope)
                ):
                    found.append(f"{filename}:{node.lineno}: {ast.unparse(node.value)}")
    return found


def test_lint_flags_unescaped_text():
    source = """
import panel as pn
from panel.ui import Alert
def view(title, error):
    a = pn.ui.Typography(title)
    b = pn.ui.Typography(f"Saved {title}")
    c = Alert(object=str(error))
    d = pn.ui.Alert(error)
    label = title.upper()
    e = pn.ui.Typography(label)
    a.object = error
    f = pn.ui.Typography(html.escape(title))
    a.param.update(object=error, visible=True)
    other.status.object = error
    g = pn.ui.Alert(text_typography(""), severity="info")
    g.objects[0].object = error
    row[0].object = f"Saved {title}"
    setattr(a, "object", error)
    setattr(row[0], "object", title)
    h = pn.ui.Alert(objects=[error, text_typography(title)])
    a.param.update(**changes)
    a.param.update(**{"object": error})
    a.param.update(**{"object": "ok", **changes})
    a.param.update(**_raw(title))

def _raw(title):
    return {"object": title, "visible": True}

def note():
    return text_typography("", variant="caption")

def later(error):
    n = note()
    n.object = error
"""
    assert len(unescaped_sinks(source, attributes={"status"})) == 19


def test_lint_accepts_escaped_and_literal_text():
    source = """
import panel as pn
def view(title, count):
    shown = escape_markdown(title)
    a = pn.ui.Typography("**Saved**")
    b = pn.ui.Typography(f"Saved {shown} ({count:,} rows)")
    c = pn.ui.Alert(object=f"{code_span(title)} failed" if count else "Nothing")
    d = pn.ui.Typography(", ".join(escape_markdown(t) for t in title))
    e = pn.ui.Typography(f"{len(title)} rows")
    a.object = shown
    b.param.update(object=a.object, visible=True)
    row[0].object = f"{len(title)} rows"
    setattr(a, "object", escape_markdown(title))
    f = pn.ui.Alert(objects=[a, text_typography(title)])
    a.param.update(**_escaped(title))
    a.param.update(**{**_escaped(title), "visible": False})
    a.param.update(**{"visible": False})

def _escaped(title):
    return {"object": escape_markdown(title), "visible": True}
"""
    assert unescaped_sinks(source) == []


def test_typography_and_alert_text_is_escaped():
    paths = sorted(SRC.rglob("*.py"))
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in paths}
    factories = {name for tree in trees.values() for name in sink_factories(tree)}
    attributes = {name for tree in trees.values() for name in sink_attributes(tree, factories)}
    found: list[str] = []
    for path, tree in trees.items():
        filename = path.relative_to(SRC.parent).as_posix()
        exempt = {
            line
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and (filename, node.name) in MARKUP_HELPERS
            for line in range(node.lineno, node.end_lineno + 1)
        }
        found += [
            entry
            for entry in unescaped_sinks(
                path.read_text(encoding="utf-8"), filename, factories, attributes
            )
            if int(entry.split(":")[1]) not in exempt
        ]
    assert not found, (
        "Pass user and data text to pn.ui.Typography / pn.ui.Alert through "
        "text_typography / text_alert or escape_markdown:\n" + "\n".join(found)
    )
