import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


def test_components_use_panel_ui():
    """Keep Python, examples and documentation snippets on the same Panel API."""
    root = Path(__file__).resolve().parents[1]
    # Base classes and helpers not exported by panel.ui, including type checks
    # for classic Panel objects supplied by dashboard authors.
    exceptions = {
        "from panel.layout import Column as ClassicColumn",
        "from panel.layout import Divider as ClassicDivider",
        "from panel.pane import HoloViews as HoloViewsBase",
        "from panel.pane.base import ReplacementPane",
        "from panel.pane.image import ImageBase",
        "from panel.pane.markup import HTMLBasePane",
        "from panel.pane.vega import ds_as_cds",
        "from panel.widgets import DataFrame as DataFrameWidget",
    }
    classic = re.compile(
        r"\b(?:pn|panel)\.(?:(?:pane|widgets|layout|indicators)\.|[A-Z]\w*\b)"
        r"|\b(?:from|import) panel\.(?:pane|widgets|layout|indicators)\b"
        r"|\bfrom panel import (?:pane|widgets|layout|indicators|[A-Z]\w*)\b"
    )
    offenders = []
    for directory in ("src/panel_flowdash", "examples", "docs"):
        for path in (root / directory).rglob("*"):
            if path.suffix not in {".py", ".md"}:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if classic.search(line) and line.partition("#")[0].strip() not in exceptions:
                    offenders.append(f"{path.relative_to(root)}:{number}: {line.strip()}")
    assert not offenders, "Use pn.ui instead:\n" + "\n".join(offenders)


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
