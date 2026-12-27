"""Creating a dashboard from the launcher opens the editor without rebuilding the launcher."""

import panel as pn
import pytest

from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from tests._helpers.fakes import FakeLocation
from tests._helpers.projects import project_package


@pytest.fixture
async def app(tmp_path):
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        with project_package(tmp_path) as (project_dir, package):
            instance = FlowDashApp(
                project_dir=project_dir, package=package, store=MemoryAssetStore()
            )
            await instance._ensure_components_loaded()
            instance._notify = lambda *args, **kwargs: None
            yield instance
    finally:
        pn.state._location = previous


async def test_create_dialog_opens_the_editor_without_refreshing_the_launcher(app):
    launcher = app._build_launcher()
    refreshes = []
    launcher.refresh = lambda *args, **kwargs: refreshes.append(args)
    app._open_create_dialog()
    app._dialog_name_input._process_events({"value_input": "Fresh"})

    app._dialog_name_input.param.trigger("enter_pressed")

    assert [m.title for m in app.store._all_assets()] == ["Fresh"]
    assert pn.state.location.pathname.startswith("/asset/")
    assert not app._dialog.open
    assert refreshes == []


async def test_deleting_from_the_launcher_still_refreshes_it(app):
    model = app.store.create_asset(app._user_id, "Sales")
    launcher = app._build_launcher()
    refreshes = []
    launcher.refresh = lambda *args, **kwargs: refreshes.append(args)

    assert app._delete_dashboard(model.asset_id)

    assert refreshes
