"""Scan panel-flowdash's Python source for one-off styling on call sites.

Used by ``tests/test_restyle_lint.py``. A control owns its look: call sites
pick a variant or a size, and only layout goes on a parent. A finding is one of

* ``stylesheets``: a ``stylesheets=`` keyword (also inside ``**{...}``), a
  ``.stylesheets`` assignment or ``append``/``extend``/``insert``, or a call to
  ``sheet_params`` or ``add_sheet`` (counted once, with or without ``stylesheets=``);
* ``styles``: a ``styles=`` keyword, ``.styles`` assignment, item assignment or
  ``update``/``setdefault`` whose dict has a key that is not layout, or that is
  not a literal dict with literal keys;
* ``sx``: the same for ``sx``, judged with camelCase keys.

``python tests/_restyle_lint.py`` lists every finding with its file and line;
``--allowlist`` prints the per-file counts in the allowlist's format.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "panel_flowdash"

# Modules that own their look: the design tokens, the shared components that
# draw with them and ``ui/compiled.py``, which defines the stylesheet helpers
# (``AssetStylesheets``, ``sheet_params``, ``add_sheet``). A module gets in only
# by becoming a shared component.
EXEMPT_FILES = {
    "ui/tokens.py",
    "ui/chips.py",
    "ui/states.py",
    "ui/panel_header.py",
    "ui/compiled.py",
}

# Layout properties, kebab-case. Anything else is look.
_LAYOUT_EXACT = {
    "width", "height", "min-width", "max-width", "min-height", "max-height",
    "gap", "row-gap", "column-gap", "box-sizing", "order", "display", "position",
    "top", "right", "bottom", "left", "z-index", "container-type", "container-name",
    "aspect-ratio", "float", "clear", "visibility",
}  # fmt: skip
_LAYOUT_PREFIXES = (
    "flex", "overflow", "margin", "padding", "align-", "justify-", "place-",
    "inset", "grid", "scroll-margin", "scroll-padding",
)  # fmt: skip
# MUI sx shorthands for margin and padding.
_SX_SHORTHANDS = {f"{p}{s}" for p in "mp" for s in ("", "t", "b", "l", "r", "x", "y")}
_NAMES = ("stylesheets", "styles", "sx")
_SHEET_HELPERS = {"sheet_params", "add_sheet"}
_LIST_MUTATORS = {"append", "extend", "insert"}
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _kebab(key: str) -> str:
    return _CAMEL.sub("-", key).lower()


def is_layout_key(key: str, sx: bool = False) -> bool:
    """Whether a ``styles`` (or, with *sx*, an MUI ``sx``) key only places and sizes a box."""
    if sx and key in _SX_SHORTHANDS:
        return True
    if sx and not key.isidentifier():
        return False  # ``&:hover``, ``.Mui-selected`` and other selectors
    name = _kebab(key) if sx else key
    return name in _LAYOUT_EXACT or name.startswith(_LAYOUT_PREFIXES)


@dataclass(frozen=True)
class Finding:
    """One call site that styles a component's look."""

    path: str
    line: int
    category: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.category}] {self.detail}"


def _look(node: ast.expr, sx: bool) -> str | None:
    """Return why a ``styles`` or ``sx`` value is not layout only, or None when it is."""
    if not isinstance(node, ast.Dict):
        return "computed " + ("sx" if sx else "styles")
    look = []
    for key in node.keys:
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            return "computed keys"
        if not is_layout_key(key.value, sx):
            look.append(key.value)
    return ", ".join(look) or None


def _judge(name: str, value: ast.expr, path: str, line: int) -> list[Finding]:
    """Return the finding for a ``stylesheets``, ``styles`` or ``sx`` *value*, if any."""
    if name == "stylesheets":
        return [Finding(path, line, "stylesheets", "stylesheets=")]
    why = _look(value, name == "sx")
    return [] if why is None else [Finding(path, line, name, why)]


def _styling_attr(node: ast.expr) -> str | None:
    """Return ``stylesheets``, ``styles`` or ``sx`` when *node* is that attribute of something."""
    if isinstance(node, ast.Attribute) and node.attr in _NAMES:
        return node.attr
    return None


def _call_findings(node: ast.Call, path: str, skip: set[int]) -> list[Finding]:
    func, line = node.func, node.lineno
    helper = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    if helper in _SHEET_HELPERS:
        # ``sheet_params(..., stylesheets=[...])`` is one attachment, not two.
        skip.update(id(kw) for kw in node.keywords if kw.arg == "stylesheets")
        return [Finding(path, line, "stylesheets", f"{helper}()")]
    if not isinstance(func, ast.Attribute) or (name := _styling_attr(func.value)) is None:
        return []
    if name == "stylesheets" and func.attr in _LIST_MUTATORS:
        return [Finding(path, line, "stylesheets", f".stylesheets.{func.attr}()")]
    if name != "stylesheets" and func.attr in ("update", "setdefault"):
        if func.attr == "update" and len(node.args) == 1 and not node.keywords:
            return _judge(name, node.args[0], path, line)
        if func.attr == "setdefault" and node.args and not node.keywords:
            return _judge(name, ast.Dict([node.args[0]], [node.args[-1]]), path, line)
        return [Finding(path, line, name, f"computed {name}")]
    return []


def _target_findings(target: ast.expr, value: ast.expr | None, path: str) -> list[Finding]:
    line = target.lineno
    if (name := _styling_attr(target)) is not None:
        if name == "stylesheets":
            return [Finding(path, line, "stylesheets", ".stylesheets =")]
        return [] if value is None else _judge(name, value, path, line)
    if isinstance(target, ast.Subscript) and (name := _styling_attr(target.value)) is not None:
        if name == "stylesheets":
            return [Finding(path, line, "stylesheets", ".stylesheets[...] =")]
        return _judge(name, ast.Dict([target.slice], [target.slice]), path, line)
    return []


def scan_text(text: str, path: str) -> list[Finding]:
    """Return the findings in one Python file's *text*, *path* relative to the package."""
    findings: list[Finding] = []
    skip: set[int] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            findings += _call_findings(node, path, skip)
        elif isinstance(node, ast.keyword):
            if id(node) in skip:
                continue
            if node.arg in _NAMES:
                findings += _judge(node.arg, node.value, path, node.value.lineno)
            elif node.arg is None and isinstance(node.value, ast.Dict):
                for key, value in zip(node.value.keys, node.value.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value in _NAMES:
                        findings += _judge(key.value, value, path, value.lineno)
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                findings += _target_findings(target, node.value, path)
    return sorted(findings, key=lambda f: (f.line, f.category))


def source_files(root: Path = SRC) -> list[Path]:
    """Return the Python sources to scan, leaving out built copies and exempt modules."""
    return sorted(
        p
        for p in root.rglob("*.py")
        if not p.is_relative_to(root / "dist")
        and p.relative_to(root).as_posix() not in EXEMPT_FILES
    )


def scan(root: Path = SRC) -> list[Finding]:
    """Return every finding under *root*."""
    findings = []
    for file in source_files(root):
        rel = file.relative_to(root).as_posix()
        findings.extend(scan_text(file.read_text(encoding="utf-8"), rel))
    return findings


def counts(findings: list[Finding]) -> Counter:
    """Count *findings* by ``(category, path)``, the allowlist's key."""
    return Counter((f.category, f.path) for f in findings)


def allowlist_text(findings: list[Finding]) -> str:
    """Return the allowlist's body for *findings*."""
    by_category: dict[str, dict[str, int]] = {}
    for (category, path), n in sorted(counts(findings).items()):
        by_category.setdefault(category, {})[path] = n
    lines = []
    for category in ("stylesheets", "styles", "sx"):
        lines.append(f"{category.upper()} = {{")
        lines.extend(
            f"    {json.dumps(path)}: {n}," for path, n in by_category.get(category, {}).items()
        )
        lines.append("}\n")
    return "\n".join(lines)


if __name__ == "__main__":
    found = scan()
    if "--allowlist" in sys.argv:
        sys.stdout.write(allowlist_text(found))
    else:
        for finding in found:
            sys.stdout.write(f"{finding}\n")
