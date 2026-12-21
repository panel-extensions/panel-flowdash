import sys

import panel as pn
import pytest

from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import AssetStore
from tests._helpers.projects import _create_project


@pytest.fixture
async def app(tmp_path, location):
    _create_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    # Toggling a page's theme sets the global one, which the next page starts from.
    theme = pn.config.theme
    try:
        store = AssetStore(tmp_path / "test.db")
        instance = FlowDashApp(
            project_dir=tmp_path,
            store=store,
            notifications=False,
            # The launcher lists built-ins alongside project components.
            include_builtin_components=True,
        )
        await instance._ensure_components_loaded()
        yield instance
    finally:
        pn.config.theme = theme
        sys.path.remove(str(tmp_path))


def _open(app, title="Plant", edit=False, components=()):
    model = app.store.create_asset(app._user_id, title)
    pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
    app._load_dashboard_sync(model.asset_id, edit=True)
    for component_id in components:
        app._editor.add_component(component_id)
    if components:
        app._editor.save()
    if not edit:
        app._show_view_mode()
    return model
