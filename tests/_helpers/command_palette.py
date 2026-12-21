import panel as pn
import pytest

from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import AssetStore
from tests._helpers.projects import project_package


@pytest.fixture
async def app(tmp_path, location):
    # Toggling a page's theme sets the global one, which the next page starts from.
    theme = pn.config.theme
    try:
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            instance = FlowDashApp(
                project_dir=project_dir,
                package=package,
                store=store,
                notifications=False,
                # The launcher lists built-ins alongside project components.
                include_builtin_components=True,
            )
            await instance._ensure_components_loaded()
            yield instance
    finally:
        pn.config.theme = theme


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
