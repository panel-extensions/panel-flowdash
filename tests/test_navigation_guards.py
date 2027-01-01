"""Every navigation or mode change that would discard edits asks about them first."""

import asyncio

import panel as pn
import param
import pytest

from panel_flowdash.agent.live import LiveDashboardOps
from panel_flowdash.app import ASSET_ROUTE_PREFIX, COMPONENTS_ROUTE, FlowDashApp
from panel_flowdash.asset_store import AssetStore
from panel_flowdash.config_check import CheckResult
from panel_flowdash.ui import config_draft
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.fakes import FakeLocation
from tests._helpers.projects import project_package


@pytest.fixture
async def app(tmp_path):
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            instance = FlowDashApp(
                project_dir=project_dir, package=package, store=store, notifications=False
            )
            await instance._ensure_components_loaded()
            # Navigations run the page load synchronously, so the tests can await it.
            instance._loads = []
            instance._load_navigated_page = lambda request: instance._loads.append(
                pn.state.location.pathname
            )
            yield instance
    finally:
        pn.state._location = previous


def _open(app, title="Plant", edit=True):
    model = app.store.create_asset(app._user_id, title)
    pn.state.location.param.update(
        pathname=f"{ASSET_ROUTE_PREFIX}{model.asset_id}", search="?edit=true" if edit else ""
    )
    app._load_dashboard_sync(model.asset_id, edit=edit)
    return model


def _palette_subtitles(app, group="Components"):
    return {i["description"] for i in app._command_palette.items() if i["group"] == group}


async def _arrive(app, path):
    pn.state.location.param.update(pathname=path, search="")
    await FlowDashApp._load_page_layout(app)


class TestLeavingADashboardLeavesEditMode:
    @pytest.mark.parametrize("path", ["/", COMPONENTS_ROUTE, "/Analytics/page", "/nowhere"])
    async def test_route_without_a_dashboard(self, app, path):
        _open(app)
        assert app._editor.editable

        await _arrive(app, path)

        assert app._current_dashboard is None
        assert not app._editor.editable
        assert "Add to this dashboard" not in _palette_subtitles(app)

    async def test_missing_dashboard(self, app):
        _open(app)

        await _arrive(app, f"{ASSET_ROUTE_PREFIX}000000000000")

        assert app._current_dashboard is None
        assert not app._editor.editable

    async def test_palette_component_is_not_added_to_the_hidden_canvas(self, app):
        _open(app)
        await _arrive(app, "/")

        app._command_palette.run("component:Analytics/selector")

        assert app._editor._tile_items == []
        assert not app._dirty
        assert app._loads == [COMPONENTS_ROUTE]

    async def test_palette_only_adds_with_a_dashboard_open(self, app):
        app._editor.param.update(editable=True, read_only=False)
        assert app._current_dashboard is None
        assert not app._command_palette._editing()


class TestCurrentDashboardWhileEditing:
    @pytest.mark.parametrize("entry", ["palette", "switcher", "menu"])
    async def test_unsaved_changes_ask_first(self, app, entry):
        model = _open(app)
        path = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        app._editor.add_component("Analytics/selector")
        assert "_unsaved_view" not in app.__dict__

        if entry == "palette":
            app._command_palette.run(f"dashboard:{model.asset_id}")
        elif entry == "switcher":
            # Clicking the current dashboard in the breadcrumb's NestedBreadcrumbs.
            app._shell.breadcrumb.widget._handle_msg(
                {"type": "click", "item": [0, 0], "path": [0, 0]}
            )
        else:
            app._on_nav_click({"path": path})

        assert app._action_dialogs.objects == [app._unsaved_dialog]
        assert app._unsaved_dialog.open
        assert app._unsaved_view.changes == [("add_circle", "Added selector")]
        assert app._pending_navigation == (path, "")
        assert app._editor.editable
        assert app._dirty

    async def test_leave_reloads_the_saved_dashboard_in_view_mode(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")
        app._command_palette.run(f"dashboard:{model.asset_id}")

        app._unsaved_view.leave_button.clicks += 1

        assert not app._dirty
        assert pn.state.location.search == ""
        assert app._loads == [f"{ASSET_ROUTE_PREFIX}{model.asset_id}"]

    async def test_keep_editing_stays(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")
        app._command_palette.run(f"dashboard:{model.asset_id}")

        app._unsaved_view.stay_button.clicks += 1

        assert app._editor.editable
        assert app._dirty
        assert pn.state.location.search == "?edit=true"
        assert app._pending_navigation is None
        assert app._loads == []

    async def test_keep_editing_after_a_rail_click_keeps_the_rail_on_the_dashboard(self, app):
        _open(app)
        app._editor.add_component("Analytics/selector")
        rail = app._shell.rail
        dashboard = rail.active
        components = app._shell._rail_index("components")
        assert dashboard is not None and components is not None
        path = list(components) if isinstance(components, tuple) else [components]

        rail._handle_msg({"type": "click", "item": path})
        assert app._unsaved_dialog.open
        app._unsaved_view.stay_button.clicks += 1

        assert pn.state.location.search == "?edit=true"
        assert rail.active == dashboard

    async def test_without_changes_switches_to_view_mode(self, app):
        model = _open(app)

        app._command_palette.run(f"dashboard:{model.asset_id}")

        assert not app._unsaved_dialog.open
        assert not app._editor.editable
        assert pn.state.location.search == ""

    async def test_in_view_mode_does_nothing(self, app):
        model = _open(app, edit=False)

        app._command_palette.run(f"dashboard:{model.asset_id}")

        assert not app._unsaved_dialog.open
        assert app._loads == []

    async def test_edit_action_on_the_dashboard_being_edited_does_nothing(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")

        app._on_dashboard_action("Edit", model.asset_id, model.title)

        assert not app._unsaved_dialog.open
        assert app._dirty
        assert app._loads == []


def _confirm_create(app, title):
    app._open_create_dialog()
    app._dialog_name_input._process_events({"value_input": title})
    app._dialog_confirm_button.clicks += 1


class TestCreateWithUnsavedChanges:
    async def test_asks_before_creating(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")

        _confirm_create(app, "Depot")

        assert not app._dialog.open
        assert app._unsaved_dialog.open
        assert app._unsaved_view.changes == [("add_circle", "Added selector")]
        assert app._current_dashboard.asset_id == model.asset_id
        assert not app.store.title_exists(app._user_id, "Depot")

    async def test_keep_editing_creates_nothing(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")
        _confirm_create(app, "Depot")

        app._unsaved_view.stay_button.clicks += 1

        assert app._current_dashboard.asset_id == model.asset_id
        assert app._dirty
        assert len(app._editor._tile_items) == 1
        assert not app.store.title_exists(app._user_id, "Depot")

    async def test_leave_creates_and_opens_the_new_dashboard(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")
        _confirm_create(app, "Depot")

        app._unsaved_view.leave_button.clicks += 1

        assert app._current_dashboard.title == "Depot"
        assert app._editor._tile_items == []
        assert app.store.load_asset(app._user_id, model.asset_id).items == []

    async def test_save_stores_the_edits_then_creates(self, app):
        model = _open(app)
        app._editor.add_component("Analytics/selector")
        _confirm_create(app, "Depot")

        app._unsaved_view.save_button.clicks += 1

        assert app._current_dashboard.title == "Depot"
        stored = app.store.load_asset(app._user_id, model.asset_id)
        assert [item.component_id for item in stored.items] == ["Analytics/selector"]

    async def test_without_changes_creates_right_away(self, app):
        _open(app)

        _confirm_create(app, "Depot")

        assert not app._unsaved_dialog.open
        assert app._current_dashboard.title == "Depot"


class TestPendingSaves:
    async def test_live_save_refuses_without_scheduling_a_write(self, app, monkeypatch):
        _open(app)
        editor = app._editor
        node = editor.add_component("Widgets/Select")
        monkeypatch.setattr(config_draft, "_schedule", lambda callback: None)
        config_draft.ConfigDraft(editor, node, {}).propose({"label": "After"})
        scheduled, notices = [], []
        monkeypatch.setattr(param.parameterized, "async_executor", scheduled.append)
        monkeypatch.setattr(editor, "_notify", lambda level, text, **kw: notices.append(text))

        with pytest.raises(PermissionError, match="not saved"):
            LiveDashboardOps(app).save()
        assert not scheduled
        assert "configuration checks" in notices[0]

    @pytest.mark.parametrize("reset", [False, True])
    async def test_palette_waits_for_checks_on_the_original_canvas(self, app, monkeypatch, reset):
        model = _open(app)
        editor = app._editor
        node = editor.add_component("Widgets/Select")
        draft = config_draft.ConfigDraft(editor, node, {})
        checks, saves, notices = [], [], []
        monkeypatch.setattr(config_draft, "_schedule", checks.append)
        draft.propose({"label": "After"})
        with monkeypatch.context() as patch:
            patch.setattr(param.parameterized, "async_executor", saves.append)
            app._command_palette.run("action:save")
        assert app.store._load_any(model.asset_id).revision == model.revision
        monkeypatch.setattr(editor, "_notify", lambda level, text, **kw: notices.append(level))

        async def settle():
            if reset:
                editor._reset_canvas()
            await checks[0]()
            return True

        monkeypatch.setattr(draft, "settle", settle)
        await saves[0]()
        stored = app.store._load_any(model.asset_id)
        if reset:
            assert not notices and stored.revision == model.revision
        else:
            assert stored.items[0].config["label"] == "After"


class TestLeavingThePage:
    @pytest.mark.parametrize("dirty", [True, False])
    async def test_save_and_leave_waits_for_another_forms_edit(self, app, dirty, monkeypatch):
        model = _open(app)
        editor = app._editor
        node = editor.add_component("Widgets/Select", config={"label": "Before"})
        other = editor.add_component("Analytics/selector")
        editor.save()
        if dirty:
            editor.add_component("Analytics/chart")
        release = asyncio.Event()

        async def held(*args):
            await release.wait()
            return CheckResult()

        monkeypatch.setattr(config_draft, "recheck_node", held)
        select_on_canvas(editor._flow, node_id=node)
        draft = config_draft.ConfigDraft(editor, node, {})
        draft.propose({"label": "After"})
        select_on_canvas(editor._flow, node_id=other)
        left = asyncio.Event()
        app._confirm_unsaved(left.set)
        assert app._unsaved_dialog.open and app._page.leave_confirmation
        app._unsaved_view.save_button.clicks += 1
        assert not left.is_set()
        release.set()
        await asyncio.wait_for(left.wait(), 5)
        assert app.store._load_any(model.asset_id).items[0].config["label"] == "After"

    async def test_save_and_leave_stops_when_checks_time_out(self, app, monkeypatch):
        model = _open(app)
        editor = app._editor
        node = editor.add_component("Widgets/Select")
        draft = config_draft.ConfigDraft(editor, node, {})
        waited = asyncio.Event()

        async def timeout():
            waited.set()
            return False

        monkeypatch.setattr(draft, "settle", timeout)
        monkeypatch.setattr(config_draft, "_schedule", lambda callback: None)
        draft.propose({"label": "After"})
        left = asyncio.Event()
        app._confirm_unsaved(left.set)
        app._unsaved_view.save_button.clicks += 1
        await asyncio.wait_for(waited.wait(), 2)
        assert not left.is_set()
        assert app._pending_action is None
        assert app.store._load_any(model.asset_id).revision == model.revision

    async def test_browser_asks_only_with_unsaved_changes(self, app):
        assert not app._page.leave_confirmation

        _open(app)
        app._editor.add_component("Analytics/selector")
        assert app._page.leave_confirmation

        app._save_current_dashboard()
        assert not app._page.leave_confirmation

        app._editor.add_component("Analytics/chart")
        assert app._page.leave_confirmation
        app._unsaved_view.show([])
        app._unsaved_view.leave_button.clicks += 1
        assert not app._page.leave_confirmation
