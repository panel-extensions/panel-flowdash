"""Scan panel-flowdash's Python source for one-off styling on call sites.

Used by ``tests/test_restyle_lint.py``. A control owns its look: call sites
pick a variant or a size, and only layout goes on a parent. A finding is one of

* ``stylesheets``: a ``stylesheets=`` keyword or a ``.stylesheets =`` / ``+=`` assignment;
* ``styles``: a ``styles=`` keyword whose dict has a key that is not layout, or
  that is not a literal dict with literal keys;
* ``sx``: an ``sx=`` keyword, judged the same way with camelCase keys.

``python tests/_restyle_lint.py`` lists every finding with its file and line;
``--allowlist`` prints the per-file counts in the allowlist's format.
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "panel_flowdash"

# Modules that own their look: the design tokens and the shared components that
# draw with them. A module gets in only by becoming a shared component.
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


def scan_text(text: str, path: str) -> list[Finding]:
    """Return the findings in one Python file's *text*, *path* relative to the package."""
    findings = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.keyword) and node.arg in ("stylesheets", "styles", "sx"):
            line = node.value.lineno
            if node.arg == "stylesheets":
                findings.append(Finding(path, line, "stylesheets", "stylesheets="))
            elif (why := _look(node.value, node.arg == "sx")) is not None:
                findings.append(Finding(path, line, node.arg, why))
        elif isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and target.attr == "stylesheets":
                    findings.append(Finding(path, node.lineno, "stylesheets", ".stylesheets ="))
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
        lines.extend(f"    {path!r}: {n}," for path, n in by_category.get(category, {}).items())
        lines.append("}\n")
    return "\n".join(lines)


if __name__ == "__main__":
    found = scan()
    if "--allowlist" in sys.argv:
        sys.stdout.write(allowlist_text(found))
    else:
        for finding in found:
            sys.stdout.write(f"{finding}\n")
