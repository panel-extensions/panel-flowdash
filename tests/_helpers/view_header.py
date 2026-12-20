import sys

import panel as pn
import pytest

from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import AssetStore


def _create_plant_project(tmp_path):
    section = tmp_path / "Plant"
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "picker.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, sidebar=True, provides=['unit'])\n"
        "def app(config):\n"
        "    return 'picker'\n"
    )
    (section / "chart.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, requires=['unit'])\n"
        "def app(config):\n"
        "    return 'chart'\n"
    )


@pytest.fixture
async def make_plant_app(tmp_path, location):
    _create_plant_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    store = AssetStore(tmp_path / "test.db")

    async def make(**params):
        params.setdefault("include_builtin_components", False)
        app = FlowDashApp(project_dir=tmp_path, store=store, **params)
        await app._ensure_components_loaded()
        app.notices = []
        app._notify = lambda severity, message, **kw: app.notices.append((severity, message))
        return app

    try:
        yield make
    finally:
        sys.path.remove(str(tmp_path))


def _open_with_picker(app):
    editor = app._editor
    editor.new_dashboard("Plant")
    editor.add_component("Plant/picker")
    model = editor.save()
    pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
    app._load_dashboard_sync(model.asset_id, edit=False)
    return model
