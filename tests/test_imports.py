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


# Light modules a project or the CLI imports must not load the editor, the app,
# the agent stack or pandas: those come in when a dashboard is served.
_HEAVY = ("pandas", "panel_agents", "panel_flowdash.editor", "panel_flowdash.app")


@pytest.mark.parametrize(
    "module",
    [
        "panel_flowdash",
        "panel_flowdash.command",
        "panel_flowdash.asset_store",
        "panel_flowdash.routing_store",
        "panel_flowdash.json_store",
        "panel_flowdash.ai",
    ],
)
def test_importing_a_light_module_does_not_load_the_editor_or_pandas(module):
    code = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module!r})\n"
        f"print(json.dumps([m for m in {_HEAVY!r} if m in sys.modules]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_every_public_name_resolves():
    import panel_flowdash

    assert set(panel_flowdash._LAZY) | {"__version__"} == set(panel_flowdash.__all__)
    for name in panel_flowdash.__all__:
        value = getattr(panel_flowdash, name)
        module = panel_flowdash._LAZY.get(name)
        if module is not None:
            assert value is getattr(sys.modules[module], name)
    assert set(panel_flowdash.__all__) <= set(dir(panel_flowdash))


def test_star_import_gives_every_public_name():
    namespace: dict = {}
    exec("from panel_flowdash import *", namespace)
    import panel_flowdash

    assert set(panel_flowdash.__all__) <= set(namespace)


def test_an_unknown_name_is_an_attribute_error():
    import panel_flowdash

    with pytest.raises(AttributeError, match="no attribute 'NoSuchThing'"):
        panel_flowdash.NoSuchThing  # noqa: B018
