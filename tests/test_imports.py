import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

_CLASSIC = r"(?:pane|widgets|layout|indicators|param|panel|[A-Z]\w*)\b"


def _classic_references(path):
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        pattern = (
            rf"\bpanel_material_ui\b|\b(?:(?:pn|panel)\.|from\s+panel\s+import\s+\(?\s*){_CLASSIC}"
        )
        for match in re.finditer(pattern, source):
            yield source.count("\n", 0, match.start()) + 1, match.group()
        return

    tree = ast.parse(source, filename=str(path))
    aliases = {"pn"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.name == "panel":
                    aliases.add(name.asname or name.name)
                elif re.match(rf"panel\.{_CLASSIC}", name.name):
                    yield node.lineno, ast.unparse(node)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            if re.match(rf"panel\.{_CLASSIC}", node.module) or (
                node.module == "panel" and any(re.match(_CLASSIC, n.name) for n in node.names)
            ):
                yield node.lineno, ast.unparse(node)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
            and re.match(_CLASSIC, node.attr)
        ):
            yield node.lineno, ast.unparse(node)


def test_components_use_panel_ui():
    """Keep Python, examples and documentation snippets on the same Panel API."""
    root = Path(__file__).resolve().parents[1]
    # Base classes and helpers not exported by panel.ui, including type checks
    # for classic Panel objects supplied by dashboard authors.
    exceptions = {
        ("editor.py", "from panel.pane import HoloViews as HoloViewsBase"),
        ("editor.py", "from panel.pane.base import ReplacementPane"),
        ("editor.py", "from panel.pane.markup import HTMLBasePane"),
        ("export/build.py", "from panel.layout import Divider as ClassicDivider"),
        ("export/build.py", "from panel.pane import HoloViews as HoloViewsBase"),
        ("export/build.py", "from panel.pane.image import ImageBase"),
        ("export/build.py", "from panel.widgets import DataFrame as DataFrameWidget"),
        ("ui/flush_maps.py", "from panel.pane import HoloViews as HoloViewsBase"),
        ("ui/report_view.py", "pn.Column"),
        ("ui/tile.py", "from panel.layout import Column as ClassicColumn"),
        ("views/vegalite.py", "from panel.pane.vega import ds_as_cds"),
    }
    allowed = {(root / "src/panel_flowdash" / file, code) for file, code in exceptions}
    offenders = []
    for directory in ("src/panel_flowdash", "examples", "docs"):
        for path in (root / directory).rglob("*"):
            if path.suffix not in {".py", ".md"}:
                continue
            for number, code in _classic_references(path):
                if (path, code) in allowed:
                    allowed.remove((path, code))
                else:
                    offenders.append(f"{path.relative_to(root)}:{number}: {code}")
    assert not offenders, "Use pn.ui instead:\n" + "\n".join(offenders)
    assert not allowed, f"Remove unused panel import exceptions: {allowed}"


@pytest.mark.parametrize("in_session", [False, True])
def test_importing_flowdash_keeps_material_defaults(in_session):
    """The first import sets the defaults for both the importing and later sessions."""
    code = f"""
import panel as pn
from bokeh.document import Document
from panel.io.state import set_curdoc

with set_curdoc(Document() if {in_session} else None):
    import panel_flowdash.app
    assert pn.config.design is pn.ui.MaterialDesign, pn.config.design
    assert type(pn.state)._notification_type is None
    assert pn.ui.Button().get_root().margin == (5, 10)
    assert pn.ui.Alert().get_root().margin == 0

assert pn.config.design is pn.ui.MaterialDesign, pn.config.design
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_importing_flowdash_respects_an_existing_panel_ui_design():
    code = """
import panel as pn
pn.config.design = pn.ui.MaterialUIDesign
import panel_flowdash.app
assert pn.config.design is pn.ui.MaterialUIDesign
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize(
    "modules",
    [
        ["panel_flowdash"],
        [
            "panel_flowdash",
            "panel_flowdash.app",
            "panel_flowdash.agent",
            "panel_flowdash.agent.actions",
        ],
    ],
)
def test_importing_flowdash_does_not_import_pydantic_ai(modules):
    code = (
        "import importlib, json, sys\n"
        f"for name in {modules!r}: importlib.import_module(name)\n"
        "print(json.dumps(sorted(m for m in sys.modules if m == 'pydantic_ai' or m.startswith('pydantic_ai.'))))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []
