import json
import subprocess
import sys

import pytest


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
