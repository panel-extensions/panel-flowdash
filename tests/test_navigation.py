"""Tests for sidebar navigation and canvas reset behavior.

These exercise the ``FlowDashApp`` menu click / action handling directly,
without a live Bokeh server, by injecting a ``Location`` onto ``pn.state``
and driving the registered callbacks the way the frontend would.
"""

import asyncio
import logging
import sys
import types
from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace

import panel as pn
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetItem, AssetStore, MemoryAssetStore
from panel_flowdash.routing import ASSET_ROUTE_PREFIX, COMPONENTS_ROUTE, LAUNCHER_ROUTE
from panel_flowdash.ui.home import HOME_BROWSE_URL
from tests._helpers.fakes import FakeLocation
from tests._helpers.projects import _shows_progress, project_package


@pytest.fixture
def shadowed_analytics(monkeypatch):
    """A top-level ``Analytics`` that is not a package, as another test's leftovers can be."""
    monkeypatch.setitem(sys.modules, "Analytics", types.ModuleType("Analytics"))


@pytest.fixture
async def app(tmp_path, shadowed_analytics):
    """A FlowDashApp with a fake Location so navigation code paths run."""
    async with _subclass_app(tmp_path, FlowDashApp) as instance:
        yield instance


def _click_item(app, item):
    """Invoke the menu list click callback the way the frontend would."""
    for cb in app._menu_list._on_click_callbacks:
        cb(item)


def _fire_action(app, name, item):
    """Invoke an on_action callback the way the frontend would."""
    for cb in app._menu_list._on_action_callbacks.get(name, []):
        cb(item)


def test_the_project_imports_under_a_package_no_other_test_shares(app):
    """A top-level ``Analytics`` that is not this project's cannot stand in for it."""
    module_name = app._editor._component_entries["Analytics/selector"].module_name
    assert module_name == f"{app.package}.Analytics.selector"
    assert sys.modules[module_name].__file__.startswith(str(app.project_dir))
    app._editor.add_component("Analytics/selector")


class TestCanvasReset:
    async def test_reset_clears_all_state(self, app):
        editor = app._editor
        editor.add_component("Analytics/selector")
        assert editor.layout or editor._tile_items
        assert editor._flow.nodes

        app._reset_canvas()

        assert editor._tile_items == []
        assert editor._tile_objects == []
        assert editor._edge_id_map == {}
        assert list(editor.graph.node_ids) == []
        assert editor._flow.nodes == []
        assert editor._flow.edges == []
        assert app._sidebar_views == []

    async def test_create_new_dashboard_resets_canvas(self, app):
        """Creating a dashboard while another has nodes must clear the canvas."""
        editor = app._editor
        editor.add_component("Analytics/selector")
        assert editor._flow.nodes

        app._create_new_dashboard("Fresh")

        assert editor._flow.nodes == []
        assert editor._tile_items == []
        assert list(editor.graph.node_ids) == []
        assert app._current_dashboard.title == "Fresh"

    async def test_clear_components_resets_canvas(self, app):
        editor = app._editor
        editor.add_component("Analytics/selector")
        editor.add_component("Analytics/chart")
        assert len(editor._flow.nodes) == 2

        editor.clear()

        assert editor._flow.nodes == []
        assert list(editor.graph.node_ids) == []


class TestMenuClickNavigation:
    async def test_plain_item_click_navigates(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)

        _click_item(app, {"path": "/Analytics/page"})

        assert calls == ["/Analytics/page"]

    async def test_click_after_action_still_navigates(self, app):
        """Regression: an action must not swallow the next plain nav click."""
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)

        # Enter edit mode via the Edit action on some dashboard.
        dash = app.store.create_asset(app._user_id, "Dash A")
        edit_calls = []
        app._load_dashboard_edit = lambda did: edit_calls.append(did)
        _fire_action(app, "Edit", {"path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"})

        # Now a plain click on a different item must navigate immediately.
        _click_item(app, {"path": "/Analytics/page"})

        assert calls == ["/Analytics/page"]

    async def test_new_dashboard_click_opens_create_dialog(self, app):
        _click_item(app, {"path": "__new_dashboard__"})
        assert app._dialog.open is True
        assert app._dialog_context == {"action": "create"}

    async def test_click_current_path_in_edit_mode_switches_to_view(self, app):
        pn.state.location.param.update(pathname="/Analytics/page", search="?edit=true")
        switched = []
        app._show_view_mode = lambda: switched.append(True)

        _click_item(app, {"path": "/Analytics/page"})

        assert switched == [True]
        assert "edit=true" not in (pn.state.location.search or "")

    async def test_click_without_path_is_ignored(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        _click_item(app, {"label": "No path here"})
        assert calls == []


class TestRequestNavigation:
    async def test_clean_state_navigates_directly(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        app._dirty = False

        app._request_navigation("/Analytics/page")

        assert calls == ["/Analytics/page"]
        assert app._unsaved_dialog.open is False

    async def test_dirty_dashboard_prompts_before_navigating(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        app._current_dashboard = app.store.create_asset(app._user_id, "Dirty")
        app._dirty = True

        app._request_navigation("/Analytics/page")

        assert calls == []
        assert app._unsaved_dialog.open is True
        assert app._pending_navigation == ("/Analytics/page", "")

    async def test_dirty_without_current_dashboard_navigates(self, app):
        """A dirty flag without a loaded dashboard should not block navigation."""
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        app._current_dashboard = None
        app._dirty = True

        app._request_navigation("/Analytics/page")

        assert calls == ["/Analytics/page"]


class TestBrowserHistory:
    """Back and Forward, which the browser reports as a navigating URL change."""

    @staticmethod
    def _move(app, path, search="", old_path="/Analytics/page", old_search=""):
        location = pn.state.location
        location.navigating = True
        try:
            location.param.update(pathname=path, search=search)
            app._on_history(
                SimpleNamespace(name="pathname", old=old_path),
                SimpleNamespace(name="search", old=old_search),
            )
        finally:
            location.navigating = False

    async def test_back_shows_the_page_moved_to(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append((path, search))

        self._move(app, "/", "?view=browse")

        assert calls == [("/", "?view=browse")]

    async def test_a_change_the_app_made_is_not_followed(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        pn.state.location.pathname = "/components"

        app._on_history(SimpleNamespace(name="pathname", old="/"))

        assert calls == []

    async def test_back_from_unsaved_edits_returns_to_them_and_asks(self, app):
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        app._current_dashboard = app.store.create_asset(app._user_id, "Dirty")
        app._dirty = True
        edited = f"{ASSET_ROUTE_PREFIX}{app._current_dashboard.asset_id}"

        self._move(app, "/", old_path=edited, old_search="?edit=true")

        assert calls == []
        assert (pn.state.location.pathname, pn.state.location.search) == (edited, "?edit=true")
        assert app._unsaved_dialog.open is True
        assert app._pending_navigation == ("/", "")

    async def test_back_from_edit_mode_only_switches_the_mode(self, app, monkeypatch):
        calls, modes = [], []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        monkeypatch.setattr(app, "_show_view_mode", lambda: modes.append("view"))
        app._current_dashboard = app.store.create_asset(app._user_id, "Clean")
        shown = f"{ASSET_ROUTE_PREFIX}{app._current_dashboard.asset_id}"

        self._move(app, shown, old_path=shown, old_search="?edit=true")

        assert calls == []
        assert modes == ["view"]


class _GatedLoads:
    """Hold back the component imports of chosen dashboards until released."""

    def __init__(self, app, gated_component):
        self.gated_component = gated_component
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self._original = app._ensure_components_loaded
        app._ensure_components_loaded = self

    async def __call__(self, component_ids=None):
        if component_ids and self.gated_component in component_ids:
            self.started.set()
            await self.release.wait()
        await self._original(component_ids)


def _dashboard(app, title, component_id, **settings):
    dash = app.store.create_asset(app._user_id, title)
    dash.items = [AssetItem(instance_id=f"{title}-1", component_id=component_id)]
    dash.settings = settings
    app.store.save_asset(dash)
    return dash


def _goto(app, path):
    route, sep, query = path.partition("?")
    pn.state.location.param.update(
        pathname=route or "/", search=f"?{query}" if sep and query else ""
    )
    return asyncio.create_task(app._load_page_layout())


class TestLauncherRoute:
    """With a home dashboard on ``/``, the launcher keeps a route of its own."""

    async def test_home_on_root_and_the_launcher_on_its_route(self, app):
        home = _dashboard(app, "Plant", "Analytics/chart")
        app.home_dashboard = "Plant"
        await _goto(app, "/")
        assert app._current_dashboard.asset_id == home.asset_id
        await _goto(app, LAUNCHER_ROUTE)
        assert pn.state.location.pathname == "/" and pn.state.location.search == "?view=browse"
        assert app._current_dashboard is None
        assert app._on_launcher()
        assert app._launcher is not None
        await _goto(app, "/")
        assert app._current_dashboard.asset_id == home.asset_id
        assert not app._on_launcher()
        await _goto(app, HOME_BROWSE_URL)
        assert app._current_dashboard is None and app._on_launcher()

    async def test_deleting_another_dashboard_keeps_the_home_dashboard_shown(self, app):
        home = _dashboard(app, "Plant", "Analytics/chart")
        other = _dashboard(app, "Depot", "Analytics/chart")
        app.home_dashboard = "Plant"
        await _goto(app, "/")
        shown = list(app._page.main)
        assert app._delete_dashboard(other.asset_id)
        assert app._current_dashboard.asset_id == home.asset_id
        assert list(app._page.main) == shown

    async def test_without_a_home_dashboard_both_show_the_launcher(self, app):
        for path in ("/", LAUNCHER_ROUTE, HOME_BROWSE_URL):
            await _goto(app, path)
            assert app._current_dashboard is None and app._on_launcher()
            if path == LAUNCHER_ROUTE:
                assert pn.state.location.pathname == "/"
                assert pn.state.location.search == "?view=browse"

    def test_the_route_is_served_and_reserved(self, tmp_path):
        from panel_flowdash import SidebarSection

        app = FlowDashApp.build_routes(project_dir=tmp_path, store=MemoryAssetStore())["/"]()
        assert app._is_route(LAUNCHER_ROUTE)
        assert app._is_route("/dashboards")
        section = SidebarSection(
            id="d", label="D", icon="x", route="browse", view=lambda ctx, path: None
        )
        with pytest.raises(ValueError, match="clashes with the launcher"):
            FlowDashApp._validate_section_routes([section], {})
        dash_section = SidebarSection(
            id="d", label="D", icon="x", route="dashboards", view=lambda ctx, path: None
        )
        with pytest.raises(ValueError, match="overlaps with section"):
            FlowDashApp.build_routes(project_dir=tmp_path, sections=[dash_section])

    async def test_missing_dashboard_all_dashboards_opens_dashboards_page(self, app):
        navigated = []
        app._navigate_url = navigated.append
        view = app._missing_dashboard_view("missing")
        all_dash = next(b for b in view.actions if b.label == "All dashboards")
        all_dash.clicks += 1
        assert navigated == ["/dashboards"]


def _hang(started, cancelled=None):
    """A coroutine function that sets *started*, then waits until it is cancelled."""

    async def hang(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if cancelled is not None:
                cancelled.set()
            raise

    return hang


class TestStaleNavigation:
    """A slow load must not overwrite a navigation that started after it."""

    async def test_slow_dashboard_does_not_replace_newer_dashboard(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        fast = _dashboard(app, "Fast", "Analytics/chart")
        gate = _GatedLoads(app, "Analytics/selector")

        first = _goto(app, f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{fast.asset_id}")
        assert app._current_dashboard.asset_id == fast.asset_id

        gate.release.set()
        await asyncio.wait_for(first, 5)

        assert first.done() and first.exception() is None
        assert app._current_dashboard.asset_id == fast.asset_id
        assert [item["instance_id"] for item in app._editor._tile_items] == ["Fast-1"]

    async def test_slow_pending_page_import_does_not_replace_newer_dashboard(self, app):
        first_dash = _dashboard(app, "First", "Analytics/selector")
        second_dash = _dashboard(app, "Second", "Analytics/chart")
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def resolve_pending_entries():
            calls.append(None)
            if len(calls) == 1:
                started.set()
                await release.wait()

        app._resolve_pending_entries = resolve_pending_entries

        first = _goto(app, f"{ASSET_ROUTE_PREFIX}{first_dash.asset_id}")
        await started.wait()
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{second_dash.asset_id}")
        release.set()
        await asyncio.wait_for(first, 5)

        assert app._current_dashboard.asset_id == second_dash.asset_id
        assert [item["instance_id"] for item in app._editor._tile_items] == ["Second-1"]

    async def test_slow_dashboard_progress_bar_does_not_replace_newer_page(self, app):
        app._loading_screen = partial(FlowDashApp._loading_screen, app, delay=0.05)
        slow = _dashboard(app, "Slow", "Analytics/selector")
        fast = _dashboard(app, "Fast", "Analytics/chart")
        gate = _GatedLoads(app, "Analytics/selector")

        first = _goto(app, f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{fast.asset_id}")
        await asyncio.sleep(0.1)

        assert not _shows_progress(app)
        gate.release.set()
        await asyncio.wait_for(first, 5)

    async def test_slow_dashboard_does_not_replace_launcher(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")

        first = _goto(app, f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        await _goto(app, "/")
        gate.release.set()
        await asyncio.wait_for(first, 5)

        assert app._current_dashboard is None
        assert app._editor._tile_items == []

    async def test_slow_edit_load_does_not_replace_newer_dashboard(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        fast = _dashboard(app, "Fast", "Analytics/chart")
        gate = _GatedLoads(app, "Analytics/selector")

        first = asyncio.create_task(app._load_dashboard_edit(slow.asset_id))
        await gate.started.wait()
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{fast.asset_id}")
        gate.release.set()
        await asyncio.wait_for(first, 5)

        assert app._current_dashboard.asset_id == fast.asset_id

    async def test_navigation_cancels_in_flight_page(self, app):
        started, cancelled = asyncio.Event(), asyncio.Event()

        app._instantiate_entry = _hang(started, cancelled)
        first = _goto(app, "/Analytics/page")
        await started.wait()
        await _goto(app, "/")
        await asyncio.wait_for(cancelled.wait(), 1)
        await asyncio.wait_for(first, 1)

        assert app._launcher.__panel__() in app._page.main

    async def test_cancelling_navigation_itself_propagates(self, app):
        started = asyncio.Event()
        outer = asyncio.create_task(app._run_navigation_task(_hang(started)()))
        await started.wait()
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, 1)

    async def test_superseded_navigation_task_returns_none(self, app):
        started = asyncio.Event()
        outer = asyncio.create_task(app._run_navigation_task(_hang(started)()))
        await started.wait()
        app._main_task.cancel()
        assert await asyncio.wait_for(outer, 1) is None

    async def test_access_denied_page_still_cancels_in_flight_page(self, app):
        started, cancelled = asyncio.Event(), asyncio.Event()

        app._instantiate_entry = _hang(started, cancelled)
        first = _goto(app, "/Analytics/page")
        await started.wait()
        app._can_access_entry = lambda entry: False
        await _goto(app, "/Analytics/page")
        await asyncio.wait_for(cancelled.wait(), 1)
        await asyncio.wait_for(first, 1)


def _count_grid_builds(editor, monkeypatch) -> list[bool]:
    """Record whether the editor is editable at each build of the tile grid.

    Each build asks `take_views_later` once.
    """
    builds = []
    take = editor.take_views_later

    def counted(view):
        if view == "grid":
            builds.append(editor.editable)
        return take(view)

    monkeypatch.setattr(editor, "take_views_later", counted)
    return builds


class TestEditLoadBuildsGridOnce:
    """An edit link builds the tile grid once, in edit mode, as a view link does in view mode.

    A build in view mode that edit mode then repeats would render every slow
    view at once instead of one by one, see `FlowDash.take_views_later`.
    """

    async def test_direct_edit_load_builds_the_grid_once(self, app, monkeypatch):
        dash = _dashboard(app, "Dash", "Analytics/chart")
        builds = _count_grid_builds(app._editor, monkeypatch)

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}?edit=true&view=layout")

        assert app._editor._tile_grid.editable
        assert builds == [True]

    async def test_direct_edit_load_of_the_dataflow_builds_no_grid(self, app, monkeypatch):
        dash = _dashboard(app, "Dash", "Analytics/chart")
        builds = _count_grid_builds(app._editor, monkeypatch)

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}?edit=true&view=dataflow")

        assert app._editor.editable
        assert builds == []

    async def test_direct_view_load_builds_the_grid_once(self, app, monkeypatch):
        dash = _dashboard(app, "Dash", "Analytics/chart")
        builds = _count_grid_builds(app._editor, monkeypatch)

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")

        assert builds == [False]

    async def test_entering_edit_mode_from_view_mode_builds_the_grid_editable(
        self, app, monkeypatch
    ):
        dash = _dashboard(app, "Dash", "Analytics/chart")
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")
        builds = _count_grid_builds(app._editor, monkeypatch)

        app._show_edit_mode("layout")

        assert app._editor._tile_grid.editable
        assert builds == [True]

    async def test_edit_link_after_view_mode_builds_the_grid_once(self, app, monkeypatch):
        first = _dashboard(app, "First", "Analytics/selector")
        second = _dashboard(app, "Second", "Analytics/chart")
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{first.asset_id}")
        builds = _count_grid_builds(app._editor, monkeypatch)

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{second.asset_id}?edit=true&view=layout")

        assert app._current_dashboard.asset_id == second.asset_id
        assert app._editor._tile_grid.editable
        assert builds == [True]

    async def test_edit_link_does_not_repeat_the_previous_dashboards_notices(
        self, app, monkeypatch
    ):
        broken = _dashboard(app, "Broken", "NoSuch/comp")
        clean = _dashboard(app, "Clean", "Analytics/chart")
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{broken.asset_id}")
        notices = []
        monkeypatch.setattr(
            app._editor, "_notify", lambda severity, message, duration=0: notices.append(message)
        )

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{clean.asset_id}?edit=true&view=layout")

        assert app._editor.editable
        assert notices == []

    @pytest.mark.parametrize("earlier", ["layout", "split"])
    @pytest.mark.parametrize("view, grids", [("layout", [True]), ("dataflow", [])])
    async def test_edit_link_after_editing_another_dashboard_builds_only_its_own_grid(
        self, app, monkeypatch, earlier, view, grids
    ):
        first = _dashboard(app, "First", "Analytics/selector")
        second = _dashboard(app, "Second", "Analytics/chart")
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{first.asset_id}?edit=true&view={earlier}")
        app._show_view_mode()
        builds = _count_grid_builds(app._editor, monkeypatch)

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{second.asset_id}?edit=true&view={view}")

        assert app._current_dashboard.asset_id == second.asset_id
        assert builds == grids


class _Timer:
    def __init__(self, period):
        self.period = period
        self.stopped = False

    def stop(self):
        self.stopped = True


class TestRefreshTimerNavigation:
    """The refresh timer follows the dashboard that navigation ends on."""

    @pytest.fixture
    def timers(self, monkeypatch):
        created = []

        def add_periodic_callback(callback, period=500, **_):
            created.append(_Timer(period))
            return created[-1]

        monkeypatch.setattr(pn.state, "add_periodic_callback", add_periodic_callback)
        return created

    @staticmethod
    def _running(timers):
        return [t.period for t in timers if not t.stopped]

    async def test_slow_dashboard_does_not_apply_its_settings_over_newer_one(self, app, timers):
        slow = _dashboard(app, "Slow", "Analytics/selector", refresh_period=5)
        fast = _dashboard(app, "Fast", "Analytics/chart", refresh_period=7)
        gate = _GatedLoads(app, "Analytics/selector")

        first = _goto(app, f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{fast.asset_id}")
        gate.release.set()
        await asyncio.wait_for(first, 5)

        assert app._editor.settings.refresh_period == 7
        assert self._running(timers) == [7000]

    async def test_leaving_for_a_page_stops_the_timer(self, app, timers):
        dash = _dashboard(app, "Live", "Analytics/chart", refresh_period=5)
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")
        assert self._running(timers) == [5000]

        await _goto(app, "/Analytics/page")
        assert self._running(timers) == []

        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")
        assert self._running(timers) == [5000]

    async def test_deleting_the_shown_dashboard_stops_the_timer(self, app, timers):
        dash = _dashboard(app, "Live", "Analytics/chart", refresh_period=5)
        await _goto(app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")

        assert app._delete_dashboard(dash.asset_id)
        assert self._running(timers) == []


class TestNavigateTo:
    async def test_updates_location_and_menu_active(self, app):
        app._load_page_layout = lambda: None

        app._navigate_to("/Analytics/page")

        assert pn.state.location.pathname == "/Analytics/page"
        assert pn.state.location.search == ""
        assert app._menu_list.active is not None

    async def test_loads_the_page_after_the_navigation_changes_went_out(self, app):
        loads = []

        async def load():
            loads.append(True)

        app._load_page_layout = load
        doc = Document()
        doc._session_context = lambda: SimpleNamespace(
            id="session", request=SimpleNamespace(arguments={}), server_context=None
        )
        with set_curdoc(doc):
            app._navigate_to("/Analytics/page")
        assert loads == []
        # Scheduled as an unlocked callback the load could overtake the URL and
        # breadcrumb changes; a locked one runs after they were sent.
        (scheduled,) = doc.session_callbacks
        assert not getattr(scheduled.callback, "nolock", False)
        doc.remove_next_tick_callback(scheduled)
        with set_curdoc(doc):
            scheduled.callback()
        (load_callback,) = doc.session_callbacks
        await load_callback.callback()
        assert loads == [True]


def _menu_index_for_path(app, path):
    """Return the (section, item) index of the menu entry with *path*."""
    for si, section in enumerate(app._menu_list.items):
        if section.get("path") == path:
            return (si,)
        for pi, item in enumerate(section.get("items", [])):
            if item.get("path") == path:
                return (si, pi)
    return None


class TestMenuActiveSync:
    """The nav menu highlight must track the loaded dashboard in every mode."""

    async def test_load_dashboard_view_mode_highlights_menu(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._refresh_sidebar_dashboards()
        path = f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"

        app._load_dashboard_sync(dash.asset_id, edit=False)

        assert app._menu_list.active == _menu_index_for_path(app, path)

    async def test_load_dashboard_edit_mode_highlights_menu(self, app):
        """Regression: edit mode bypasses _navigate_to but must still sync."""
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._refresh_sidebar_dashboards()
        path = f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"

        app._load_dashboard_sync(dash.asset_id, edit=True)

        assert app._menu_list.active == _menu_index_for_path(app, path)
        assert app._menu_list.active is not None

    async def test_switching_dashboards_moves_highlight(self, app):
        a = app.store.create_asset(app._user_id, "Dash A")
        b = app.store.create_asset(app._user_id, "Dash B")
        app._refresh_sidebar_dashboards()

        app._load_dashboard_sync(a.asset_id, edit=True)
        first = app._menu_list.active
        app._load_dashboard_sync(b.asset_id, edit=False)
        second = app._menu_list.active

        assert first == _menu_index_for_path(app, f"{ASSET_ROUTE_PREFIX}{a.asset_id}")
        assert second == _menu_index_for_path(app, f"{ASSET_ROUTE_PREFIX}{b.asset_id}")
        assert first != second

    async def test_create_new_dashboard_highlights_menu(self, app):
        app._create_new_dashboard("Fresh")
        path = f"{ASSET_ROUTE_PREFIX}{app._current_dashboard.asset_id}"

        assert app._menu_list.active == _menu_index_for_path(app, path)
        assert app._menu_list.active is not None


@pytest.fixture
async def menubar_app(tmp_path):
    """A FlowDashApp configured with the header MenuBar navigation."""
    async with _subclass_app(tmp_path, FlowDashApp, nav_variant="menubar") as instance:
        yield instance


def _labels(items):
    """Labels of menu *items*, with dividers as ``"---"``."""
    return ["---" if item is None else item["label"] for item in items]


def _find_menu_bar_item(items, label):
    """Depth-first search for a MenuBar item dict with the given label."""
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("label") == label:
            return item
        found = _find_menu_bar_item(item.get("items", []), label)
        if found is not None:
            return found
    return None


class TestMenuBarVariant:
    async def test_menubar_mounts_in_header(self, menubar_app):
        assert menubar_app._menu_bar is not None
        assert menubar_app._menu_bar in menubar_app._page.header

    async def test_drawer_variant_keeps_header_empty(self, right_nav_app):
        assert right_nav_app._menu_bar is None
        assert right_nav_app._page.header == []

    async def test_nav_content_omits_drawer_in_menubar(self, menubar_app):
        content = pn.pane.Markdown("x")
        assert menubar_app._nav_content(content) is content

    async def test_nav_content_wraps_drawer_in_drawer_mode(self, right_nav_app):
        content = pn.pane.Markdown("x")
        wrapped = right_nav_app._nav_content(content)
        assert right_nav_app._nav_drawer in wrapped

    async def test_menubar_click_navigates(self, menubar_app):
        calls = []
        menubar_app._navigate_to = lambda path, search="", **kw: calls.append(path)
        item = _find_menu_bar_item(menubar_app._menu_bar.items, "Overview")
        assert item is not None
        menubar_app._on_menu_bar_click(item)
        assert calls == ["/Analytics/page"]

    async def test_menubar_new_dashboard_opens_dialog(self, menubar_app):
        item = _find_menu_bar_item(menubar_app._menu_bar.items, "New Dashboard")
        assert item is not None
        menubar_app._on_menu_bar_click(item)
        assert menubar_app._dialog.open is True

    async def test_menubar_dashboard_submenu_has_admin_actions(self, menubar_app):
        dash = menubar_app.store.create_asset(menubar_app._user_id, "Dash A")
        menubar_app._refresh_sidebar_dashboards()
        submenu = _find_menu_bar_item(menubar_app._menu_bar.items, "Dash A")
        assert submenu is not None
        assert _labels(submenu["items"]) == [
            "Open",
            "Edit",
            "Rename",
            "Duplicate",
            "Share",
            "Download as file",
            "Download as YAML",
            "Delete",
        ]
        assert (
            _find_menu_bar_item(menubar_app._menu_bar.items, "Dash A")["items"][0]["path"]
            == f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"
        )

    async def test_menubar_delete_action_routes(self, menubar_app):
        dash = menubar_app.store.create_asset(menubar_app._user_id, "Dash A")
        menubar_app._refresh_sidebar_dashboards()
        submenu = _find_menu_bar_item(menubar_app._menu_bar.items, "Dash A")
        delete_item = next(i for i in submenu["items"] if i and i["label"] == "Delete")
        menubar_app._on_menu_bar_click(delete_item)
        assert menubar_app._dialog.open is True
        assert menubar_app._dialog_context == {
            "action": "delete",
            "asset_id": dash.asset_id,
        }


@pytest.fixture
async def left_nav_app(tmp_path):
    """A FlowDashApp with the navigation drawer docked on the left."""
    async with _subclass_app(tmp_path, FlowDashApp, nav_variant="left") as instance:
        yield instance


@pytest.fixture
async def right_nav_app(tmp_path):
    """A FlowDashApp with the navigation drawer docked on the right."""
    async with _subclass_app(tmp_path, FlowDashApp, nav_variant="right") as instance:
        yield instance


class TestNavSide:
    async def test_the_rail_never_makes_the_drawer(self, app):
        assert app.nav_variant == "rail"
        app._close_nav_drawer()
        assert app._nav_drawer_obj is None

    async def test_right_anchors_drawer_right(self, right_nav_app):
        assert right_nav_app._nav_drawer.anchor == "right"

    async def test_right_places_drawer_after_content(self, right_nav_app):
        content = pn.pane.Markdown("x")
        wrapped = right_nav_app._nav_content(content)
        assert list(wrapped) == [content, right_nav_app._nav_drawer]

    async def test_default_puts_the_rail_in_the_page_rail(self, app):
        assert app.nav_variant == "rail"
        content = pn.pane.Markdown("x")
        assert app._nav_content(content) is content
        assert list(app._page.rail) == app._shell.rail_content

    async def test_left_anchors_drawer_left(self, left_nav_app):
        assert left_nav_app._nav_drawer.anchor == "left"

    async def test_left_places_drawer_before_content(self, left_nav_app):
        content = pn.pane.Markdown("x")
        wrapped = left_nav_app._nav_content(content)
        assert list(wrapped) == [left_nav_app._nav_drawer, content]


class ScopedProject:
    """A served project whose components record the fact of their own import.

    Each instance gets its own section name, because importing a module caches it
    under that name for the rest of the session: a shared section would leave
    later tests unable to observe an import at all.
    """

    def __init__(self, app, tmp_path, section):
        self.app = app
        self.tmp_path = tmp_path
        self.section = section
        self.used = f"{section}/used"
        self.unused = f"{section}/unused"

    def imported(self, name):
        return (self.tmp_path / f"{name}.imported").exists()

    @property
    def any_imported(self):
        return self.imported("used") or self.imported("unused")

    def seed(self, component_ids):
        """Persist a dashboard placing *component_ids* and return it."""
        dash = self.app.store.create_asset(self.app._user_id, "Dash A")
        dash.items = [
            AssetItem(instance_id=f"n{i}", component_id=cid) for i, cid in enumerate(component_ids)
        ]
        self.app.store.save_asset(dash)
        return dash


@pytest.fixture
async def scoped(tmp_path, request):
    """A FlowDashApp over a project that records which components get imported."""
    section = "Scoped_" + request.node.name.replace("[", "_").replace("]", "")
    directory = tmp_path / section
    directory.mkdir()
    (directory / "__init__.py").write_text("")
    for name in ("used", "unused"):
        (directory / f"{name}.py").write_text(
            "import pathlib\n"
            "from panel_flowdash import register\n\n"
            f"pathlib.Path({str(tmp_path)!r}, '{name}.imported').touch()\n\n"
            "@register(page=False, component=True, provides=['company'])\n"
            "def app(config):\n"
            f"    return '{name}'\n"
        )

    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        store = AssetStore(tmp_path / "test.db")
        app = FlowDashApp(project_dir=tmp_path, store=store)
        yield ScopedProject(app, tmp_path, section)
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


class TestScopedRouteLoading:
    """Routing to a dashboard must import only the components it places.

    Importing a module runs its top-level code, so a component doing I/O at
    import time would otherwise tax every dashboard and the editor route.
    """

    async def test_serving_app_imports_nothing(self, scoped):
        """Construction only scans; no component module is imported."""
        assert not scoped.any_imported

    async def test_dashboard_route_imports_only_placed_components(self, scoped):
        dash = scoped.seed([scoped.used])

        pn.state.location.pathname = f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"
        await scoped.app._load_page_layout()

        assert scoped.imported("used")
        assert not scoped.imported("unused")
        assert scoped.app._current_dashboard.asset_id == dash.asset_id

    async def test_view_mode_imports_only_placed_components(self, scoped):
        """View mode ran the full-catalog load before the fix, not just edit mode."""
        dash = scoped.seed([scoped.used])

        await scoped.app._load_dashboard(dash.asset_id, edit=False)

        assert scoped.app._editor.editable is False
        assert scoped.imported("used")
        assert not scoped.imported("unused")

    async def test_empty_dashboard_route_imports_nothing(self, scoped):
        dash = scoped.seed([])

        await scoped.app._load_dashboard(dash.asset_id, edit=False)

        assert not scoped.any_imported

    async def test_editor_route_imports_nothing_until_a_component_is_added(self, scoped):
        pn.state.location.pathname = "/components"
        await scoped.app._load_page_layout()

        assert not scoped.any_imported

        scoped.app._editor.add_component(scoped.used)

        assert scoped.imported("used")
        assert not scoped.imported("unused")

    async def test_missing_dashboard_route_imports_nothing(self, scoped):
        await scoped.app._load_dashboard("no-such-dashboard", edit=False)

        assert not scoped.any_imported


_COPY_ACTION = {"label": "Copy", "icon": "content_copy"}


class CopyFlowDashApp(FlowDashApp):
    """A subclass adding a "Copy" action through the action tuples alone."""

    _ADMIN_DASHBOARD_ACTIONS = (*FlowDashApp._ADMIN_DASHBOARD_ACTIONS, _COPY_ACTION)
    _VIEWER_DASHBOARD_ACTIONS = (_COPY_ACTION,)

    def __init__(self, **params):
        super().__init__(**params)
        self.copied = []

    def _on_dashboard_action(self, action, asset_id, title):
        if action == "Copy":
            self.copied.append((asset_id, title))
        else:
            super()._on_dashboard_action(action, asset_id, title)


_CLONE_ACTION = {"action": "copy", "label": "Clone", "icon": "content_copy"}


class KeyedActionFlowDashApp(FlowDashApp):
    """A subclass whose action key differs from its display label."""

    _ADMIN_DASHBOARD_ACTIONS = (*FlowDashApp._ADMIN_DASHBOARD_ACTIONS, _CLONE_ACTION)
    _VIEWER_DASHBOARD_ACTIONS = (_CLONE_ACTION,)

    def __init__(self, **params):
        super().__init__(**params)
        self.duplicated = []

    def _on_dashboard_action(self, action, asset_id, title):
        if action == "copy":
            self.duplicated.append((asset_id, title))
        else:
            super()._on_dashboard_action(action, asset_id, title)


@asynccontextmanager
async def _subclass_app(tmp_path, cls, **params):
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        with project_package(tmp_path) as (project_dir, package):
            store = AssetStore(tmp_path / "test.db")
            instance = cls(project_dir=project_dir, package=package, store=store, **params)
            await instance._ensure_components_loaded()
            yield instance
    finally:
        pn.state._location = previous


@pytest.fixture
async def copy_app(tmp_path):
    async with _subclass_app(tmp_path, CopyFlowDashApp) as instance:
        yield instance


@pytest.fixture
async def copy_menubar_app(tmp_path):
    async with _subclass_app(tmp_path, CopyFlowDashApp, nav_variant="menubar") as instance:
        yield instance


@pytest.fixture
async def keyed_app(tmp_path):
    async with _subclass_app(tmp_path, KeyedActionFlowDashApp) as instance:
        yield instance


@pytest.fixture
async def keyed_menubar_app(tmp_path):
    async with _subclass_app(tmp_path, KeyedActionFlowDashApp, nav_variant="menubar") as instance:
        yield instance


def _launcher_menus(app):
    """The card menu of each asset in Browse, with the browser that sends its picks."""
    browser = app._build_launcher()._browser
    return [
        SimpleNamespace(browser=browser, id=item["id"], items=item["menu"])
        for item in browser.items
    ]


def _click_menu(menu, label):
    """Pick the item with *label* through the browser's message handler, as the frontend does."""
    item = next(item for item in menu.items if item and item["label"] == label)
    menu.browser._handle_msg({"type": "action", "id": menu.id, "action": item["action"]})


def _menu_bar_path(items, label, path=()):
    """The index path pmui's MenuBar sends for the item with *label*."""
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if item.get("label") == label:
            return [*path, i]
        found = _menu_bar_path(item.get("items", []), label, (*path, i))
        if found:
            return found
    return None


def _click_menu_bar(app, *labels):
    """Click the MenuBar item at the end of *labels* through pmui's message handler."""
    items = app._menu_bar.items
    path = []
    for label in labels:
        sub = _menu_bar_path(items, label)
        for idx in sub:
            items = items[idx].get("items", [])
        path += sub
    app._menu_bar._handle_msg({"type": "click", "path": path})


def _record_dispatch(app):
    calls = []
    app._on_dashboard_action = lambda label, did, title: calls.append((label, did, title))
    return calls


class TestLauncherCardMenu:
    async def test_admin_card_has_admin_actions(self, app):
        app.store.create_asset(app._user_id, "Dash A")
        (menu,) = _launcher_menus(app)
        assert _labels(menu.items) == [
            "Edit",
            "Rename",
            "Duplicate",
            "Share",
            "Download as file",
            "Download as YAML",
            "---",
            "Delete",
        ]

    async def test_viewer_card_has_read_actions(self, app):
        app.store.create_asset(app._user_id, "Dash A")
        app._can_administer_dashboard = lambda asset_id: False
        app._can_edit_dashboard = lambda dashboard: False
        (menu,) = _launcher_menus(app)
        assert _labels(menu.items) == ["Duplicate", "Download as file", "Download as YAML"]

    async def test_viewer_card_lists_subclass_viewer_action(self, copy_app):
        copy_app.store.create_asset(copy_app._user_id, "Dash A")
        copy_app._can_administer_dashboard = lambda asset_id: False
        copy_app._can_edit_dashboard = lambda dashboard: False
        (menu,) = _launcher_menus(copy_app)
        assert _labels(menu.items) == ["Copy"]


class TestDashboardActionDispatch:
    async def test_card_routes_through_dispatch(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        (menu,) = _launcher_menus(app)
        calls = _record_dispatch(app)
        _click_menu(menu, "Rename")
        assert calls == [("Rename", dash.asset_id, "Dash A")]

    async def test_nav_menu_routes_through_dispatch(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        calls = _record_dispatch(app)
        item = {"label": "Dash A", "path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"}
        for label in ("Edit", "Rename", "Delete"):
            _fire_action(app, label, item)
        assert calls == [
            ("Edit", dash.asset_id, "Dash A"),
            ("Rename", dash.asset_id, "Dash A"),
            ("Delete", dash.asset_id, "Dash A"),
        ]

    async def test_menubar_routes_through_dispatch(self, menubar_app):
        dash = menubar_app.store.create_asset(menubar_app._user_id, "Dash A")
        menubar_app._refresh_sidebar_dashboards()
        calls = _record_dispatch(menubar_app)
        submenu = _find_menu_bar_item(menubar_app._menu_bar.items, "Dash A")
        menubar_app._on_menu_bar_click(next(i for i in submenu["items"] if i["label"] == "Edit"))
        assert calls == [("Edit", dash.asset_id, "Dash A")]

    async def test_nav_create_opens_dialog_without_dispatch(self, app):
        calls = _record_dispatch(app)
        _fire_action(app, "Create", {"label": "New Dashboard", "path": "__new_dashboard__"})
        assert calls == []
        assert app._dialog.open is True
        assert app._dialog_context == {"action": "create"}

    async def test_card_rename_opens_dialog(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        (menu,) = _launcher_menus(app)
        _click_menu(menu, "Rename")
        assert app._dialog.open is True
        assert app._dialog.title == "Rename dashboard"
        assert app._dialog_name_input.value == "Dash A"
        assert app._dialog_context == {"action": "rename", "asset_id": dash.asset_id}

    async def test_nav_delete_opens_dialog(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        item = {"label": "Dash A", "path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"}
        _fire_action(app, "Delete", item)
        assert app._dialog.title == "Delete Dash A?"
        assert app._dialog_delete_input.visible is True
        assert app._dialog_context == {"action": "delete", "asset_id": dash.asset_id}

    async def test_card_edit_loads_dashboard_in_edit_mode(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        loaded = []
        app._load_dashboard_edit = lambda did: loaded.append(did)
        (menu,) = _launcher_menus(app)
        _click_menu(menu, "Edit")
        assert loaded == [dash.asset_id]
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"
        assert pn.state.location.search == "?edit=true"

    async def test_edit_with_unsaved_changes_prompts(self, app):
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._current_dashboard = app.store.create_asset(app._user_id, "Dirty")
        app._dirty = True
        loaded = []
        app._load_dashboard_edit = lambda did: loaded.append(did)
        _fire_action(app, "Edit", {"path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"})
        assert loaded == []
        assert app._unsaved_dialog.open is True
        assert app._pending_navigation == (f"{ASSET_ROUTE_PREFIX}{dash.asset_id}", "?edit=true")

    @pytest.mark.parametrize("button", ["leave_button", "save_button"])
    async def test_edit_after_unsaved_prompt_opens_edit_mode(self, app, button):
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._current_dashboard = app.store.create_asset(app._user_id, "Dirty")
        app._dirty = True
        saved = []
        app._save_current_dashboard = lambda: saved.append(True) or True
        app._load_page_layout = lambda: None
        _fire_action(app, "Edit", {"path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"})

        getattr(app._unsaved_view, button).clicks += 1

        assert saved == ([True] if button == "save_button" else [])
        assert app._unsaved_dialog.open is False
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"
        assert pn.state.location.search == "?edit=true"
        await FlowDashApp._load_page_layout(app)
        assert app._current_dashboard.asset_id == dash.asset_id
        assert app._editor.editable is True


class TestSubclassAction:
    async def test_action_in_nav_menu_items(self, copy_app):
        copy_app.store.create_asset(copy_app._user_id, "Dash A")
        (item,) = [i for i in copy_app._get_dashboard_menu_items() if i["label"] == "Dash A"]
        assert _labels(item["actions"]) == [
            "Edit",
            "Rename",
            "Duplicate",
            "Share",
            "Download as file",
            "Download as YAML",
            "Delete",
            "Copy",
        ]

    async def test_action_from_card(self, copy_app):
        dash = copy_app.store.create_asset(copy_app._user_id, "Dash A")
        (menu,) = _launcher_menus(copy_app)
        _click_menu(menu, "Copy")
        assert copy_app.copied == [(dash.asset_id, "Dash A")]

    async def test_action_from_nav_menu(self, copy_app):
        dash = copy_app.store.create_asset(copy_app._user_id, "Dash A")
        item = {"label": "Dash A", "path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"}
        _fire_action(copy_app, "Copy", item)
        assert copy_app.copied == [(dash.asset_id, "Dash A")]

    async def test_viewer_action_from_card(self, copy_app):
        dash = copy_app.store.create_asset(copy_app._user_id, "Dash A")
        copy_app._can_administer_dashboard = lambda asset_id: False
        copy_app._can_edit_dashboard = lambda dashboard: False
        (menu,) = _launcher_menus(copy_app)
        _click_menu(menu, "Copy")
        assert copy_app.copied == [(dash.asset_id, "Dash A")]

    async def test_builtin_actions_still_reach_super(self, copy_app):
        dash = copy_app.store.create_asset(copy_app._user_id, "Dash A")
        item = {"label": "Dash A", "path": f"{ASSET_ROUTE_PREFIX}{dash.asset_id}"}
        _fire_action(copy_app, "Rename", item)
        assert copy_app.copied == []
        assert copy_app._dialog_context == {
            "action": "rename",
            "asset_id": dash.asset_id,
        }

    async def test_admin_action_in_menu_bar(self, copy_menubar_app):
        app = copy_menubar_app
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._refresh_sidebar_dashboards()
        submenu = _find_menu_bar_item(app._menu_bar.items, "Dash A")
        assert _labels(submenu["items"]) == [
            "Open",
            "Edit",
            "Rename",
            "Duplicate",
            "Share",
            "Download as file",
            "Download as YAML",
            "Delete",
            "Copy",
        ]
        _click_menu_bar(app, "Dash A", "Copy")
        assert app.copied == [(dash.asset_id, "Dash A")]

    async def test_viewer_action_in_menu_bar(self, copy_menubar_app):
        app = copy_menubar_app
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._can_administer_dashboard = lambda asset_id: False
        app._can_edit_dashboard = lambda dashboard: False
        app._refresh_sidebar_dashboards()
        submenu = _find_menu_bar_item(app._menu_bar.items, "Dash A")
        assert _labels(submenu["items"]) == ["Open", "Copy"]
        _click_menu_bar(app, "Dash A", "Copy")
        assert app.copied == [(dash.asset_id, "Dash A")]

    async def test_menu_bar_entries_drop_action_only_keys(self, copy_menubar_app):
        app = copy_menubar_app
        app._ADMIN_DASHBOARD_ACTIONS = (
            {"label": "Copy", "icon": "content_copy", "inline": True, "toggle": True, "items": []},
        )
        app.store.create_asset(app._user_id, "Dash A")
        app._refresh_sidebar_dashboards()
        submenu = _find_menu_bar_item(app._menu_bar.items, "Dash A")
        copy = next(i for i in submenu["items"] if i["label"] == "Copy")
        assert not {"inline", "toggle", "items"} & set(copy)


class TestActionKey:
    """An action with an ``"action"`` key dispatches under that key, as pmui does."""

    async def test_card_dispatches_action_key(self, keyed_app):
        dash = keyed_app.store.create_asset(keyed_app._user_id, "Dash A")
        (menu,) = _launcher_menus(keyed_app)
        _click_menu(menu, "Clone")
        assert keyed_app.duplicated == [(dash.asset_id, "Dash A")]

    async def test_drawer_dispatches_action_key(self, keyed_app):
        dash = keyed_app.store.create_asset(keyed_app._user_id, "Dash A")
        keyed_app._refresh_sidebar_dashboards()
        index = _menu_index_for_path(keyed_app, f"{ASSET_ROUTE_PREFIX}{dash.asset_id}")
        keyed_app._menu_list._handle_msg({"type": "action", "action": "copy", "item": list(index)})
        assert keyed_app.duplicated == [(dash.asset_id, "Dash A")]

    async def test_menu_bar_dispatches_action_key(self, keyed_menubar_app):
        app = keyed_menubar_app
        dash = app.store.create_asset(app._user_id, "Dash A")
        app._refresh_sidebar_dashboards()
        _click_menu_bar(app, "Dash A", "Clone")
        assert app.duplicated == [(dash.asset_id, "Dash A")]


class TestOverlay:
    """`FlowDashApp.overlay` holds an embedder's components on every page."""

    def test_the_overlay_exists_without_a_served_document(self, tmp_path):
        assert pn.state.curdoc is None
        app = FlowDashApp(project_dir=tmp_path, store=AssetStore(tmp_path / "test.db"))
        dialog = pn.ui.Dialog("About", open=False)
        app.overlay.append(dialog)
        assert list(app.overlay) == [dialog]
        assert app.overlay not in app._page_dialogs

    async def test_every_page_lays_out_the_overlay_and_keeps_its_state(self, app):
        dashboard = _dashboard(app, "Plant", "Analytics/chart")
        dialog = pn.ui.Dialog("About", open=False)
        app.overlay.append(dialog)
        paths = (
            "/",
            LAUNCHER_ROUTE,
            f"{ASSET_ROUTE_PREFIX}{dashboard.asset_id}",
            "/admin",
            "/Analytics/page",
            "/no/such/page",
        )
        for path in paths:
            dialog.open = True
            await _goto(app, path)
            assert app.overlay in list(app._page.main), path
            assert app.overlay[0] is dialog and dialog.open, path

    async def test_a_new_dashboard_lays_out_the_overlay(self, app):
        app.overlay.append(pn.ui.Dialog("About", open=False))
        app._create_new_dashboard("Fresh")
        assert app.overlay in list(app._page.main)

    async def test_the_access_denied_page_lays_out_the_overlay(self, app):
        app.overlay.append(pn.ui.Dialog("Sign in", open=True))
        app._permissions_error = "Permissions could not be read."
        await _goto(app, "/")
        assert "Access is denied" in app._page.main[0].object
        assert app.overlay in list(app._page.main)

    async def test_the_loading_screen_lays_out_the_overlay(self, app):
        app._loading_screen = partial(FlowDashApp._loading_screen, app, delay=0)
        async with app._loading_screen():
            await asyncio.sleep(0.05)
            assert _shows_progress(app)
            assert app.overlay in list(app._page.main)


def _covered(app):
    return app._navigation_progress.loading_page > 0


async def _until_uncovered(app):
    async with asyncio.timeout(5):
        while _covered(app):
            await asyncio.sleep(0.01)


class TestNavigationCover:
    """The page being left is covered until the page navigated to has loaded."""

    async def test_the_page_is_covered_until_the_next_one_loads(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")
        assert not _covered(app)

        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        assert _covered(app)

        gate.release.set()
        await _until_uncovered(app)
        assert app._current_dashboard.asset_id == slow.asset_id

    async def test_the_browser_learns_where_a_navigation_goes(self, app):
        # Its first segment tells the browser whether a section's navigation stays in view.
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")

        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        assert app._navigation_progress.loading_path == f"{ASSET_ROUTE_PREFIX}{slow.asset_id}"
        gate.release.set()
        await _until_uncovered(app)

    async def test_a_newer_navigation_uncovers_the_page_without_waiting_for_a_stale_one(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")

        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        app._navigate_to(LAUNCHER_ROUTE)
        await _until_uncovered(app)
        gate.release.set()
        assert not _covered(app)

    async def test_a_failed_load_shows_a_generic_error_without_its_details(
        self, app, monkeypatch, caplog
    ):
        async def fail():
            raise RuntimeError("boom in /srv/private.db password=hunter2")

        monkeypatch.setattr(app, "_load_page_layout", fail)
        app._navigation_requests = app._loading_navigation = 1
        app._navigation_progress.loading_page = 1
        with caplog.at_level(logging.ERROR, logger="panel_flowdash"):
            await app._load_navigated_page(1)
        assert not _covered(app)
        shown = app._page.main[0].object
        assert "could not be loaded" in shown
        for leak in ("boom", "private.db", "hunter2", "RuntimeError", "Traceback", "<pre>"):
            assert leak not in shown
        assert app._navigation_progress in list(app._page.main)
        # The log keeps the error, with the credentials masked.
        assert "boom in /srv/private.db" in caplog.text
        assert "hunter2" not in caplog.text

    async def test_a_refused_load_says_so_without_naming_what_was_refused(self, app, monkeypatch):
        async def fail():
            try:
                raise PermissionError("secret-resource-marker")
            except PermissionError as exc:
                raise RuntimeError("wrapped secret-resource-marker") from exc

        monkeypatch.setattr(app, "_load_page_layout", fail)
        app._navigation_requests = app._loading_navigation = 1
        app._navigation_progress.loading_page = 1
        await app._load_navigated_page(1)
        shown = app._page.main[0].object
        assert "Access is denied" in shown
        assert "secret-resource-marker" not in shown
        assert "Traceback" not in shown

    async def test_a_failed_switch_between_dashboards_leaves_the_first_one(self, app, monkeypatch):
        plant = _dashboard(app, "Plant", "Analytics/selector")
        depot = _dashboard(app, "Depot", "Analytics/selector")
        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{plant.asset_id}")
        await _until_uncovered(app)
        app._editor.editable = True
        assert app._current_dashboard.asset_id == plant.asset_id
        assert app._editor._tile_items

        def refuse(*args, **kwargs):
            raise PermissionError("depot-marker")

        monkeypatch.setattr(app.store, "load_for_access", refuse)
        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{depot.asset_id}")
        await _until_uncovered(app)
        assert "Access is denied" in app._page.main[0].object
        assert app._current_dashboard is None
        assert not app._editor.editable
        assert not app._editor._tile_items

    async def test_a_navigation_failing_before_its_page_loads_ends_and_shows_an_error(
        self, app, monkeypatch
    ):
        def fail(*args, **kwargs):
            raise RuntimeError("breadcrumb boom")

        monkeypatch.setattr(app, "_sync_menu_active", fail)
        app._navigate_to(LAUNCHER_ROUTE)
        assert not _covered(app)
        assert "could not be loaded" in app._page.main[0].object

        monkeypatch.undo()
        app._navigate_to(COMPONENTS_ROUTE)
        await _until_uncovered(app)
        assert "could not be loaded" not in str(app._page.main[0])
        assert pn.state.location.pathname == COMPONENTS_ROUTE

    async def test_a_stale_navigation_failing_leaves_the_latest_one_loading(
        self, app, monkeypatch
    ):
        async def fail():
            raise RuntimeError("boom")

        monkeypatch.setattr(app, "_load_page_layout", fail)
        app._navigation_requests = app._loading_navigation = 2
        app._navigation_progress.loading_page = 2
        with pytest.raises(RuntimeError):
            await app._load_navigated_page(1)
        assert _covered(app)

    async def test_the_browser_starting_a_navigation_is_confirmed(self, app):
        progress = app._navigation_progress
        progress._handle_msg({"type": "request", "request": 1})
        assert progress.acknowledged == 1
        assert not _covered(app)

    @pytest.mark.parametrize("request_number", [None, 0, "1", True])
    async def test_a_malformed_navigation_start_is_not_confirmed(self, app, request_number):
        progress = app._navigation_progress
        progress._handle_msg({"type": "request", "request": request_number})
        assert progress.acknowledged == 0

    async def test_the_unsaved_changes_question_ends_a_navigation_the_browser_started(
        self, app, monkeypatch
    ):
        monkeypatch.setattr(app, "_has_unsaved_changes", lambda: True)
        monkeypatch.setattr(app._unsaved_view, "show", lambda changes: None)
        progress = app._navigation_progress
        app._request_navigation(LAUNCHER_ROUTE)
        progress._handle_msg({"type": "request", "request": 1})
        assert app._pending_navigation == (LAUNCHER_ROUTE, "")
        assert progress.acknowledged == 1
        assert not _covered(app)

    async def test_retry_loads_the_page_of_the_stalled_navigation_again(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")
        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        gate.started.clear()
        progress = app._navigation_progress
        stalled = progress.loading_page

        progress._handle_msg({"type": "retry", "navigation": stalled})
        assert progress.loading_page > stalled
        await gate.started.wait()
        assert _covered(app)
        gate.release.set()
        await _until_uncovered(app)
        assert app._current_dashboard.asset_id == slow.asset_id

    async def test_retry_still_loads_after_the_load_rewrote_the_url(self, app):
        slow = _dashboard(app, "Slow", "Analytics/selector")
        gate = _GatedLoads(app, "Analytics/selector")
        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{slow.asset_id}")
        await gate.started.wait()
        gate.started.clear()
        progress = app._navigation_progress
        stalled = progress.loading_page
        pn.state.location.pathname = LAUNCHER_ROUTE

        progress._handle_msg({"type": "retry", "navigation": stalled})
        assert progress.loading_page > stalled
        gate.release.set()
        await _until_uncovered(app)

    @pytest.mark.parametrize("navigation", [None, 0, "1", True, 7])
    async def test_retry_ignores_a_navigation_that_is_not_loading(self, app, navigation):
        reloads = []
        app._navigate_to = lambda *args: reloads.append(args)
        app._navigation_progress._handle_msg({"type": "retry", "navigation": navigation})
        assert reloads == []

    async def test_retry_does_nothing_once_the_navigation_has_loaded(self, app):
        app._navigate_to(COMPONENTS_ROUTE)
        await _until_uncovered(app)
        reloads = []
        app._navigate_to = lambda *args: reloads.append(args)
        app._navigation_progress._handle_msg({"type": "retry", "navigation": 1})
        assert reloads == []

    async def test_retry_does_nothing_for_a_click_held_back_by_unsaved_changes(
        self, app, monkeypatch
    ):
        app._navigate_to(COMPONENTS_ROUTE)
        await _until_uncovered(app)
        monkeypatch.setattr(app, "_has_unsaved_changes", lambda: True)
        monkeypatch.setattr(app._unsaved_view, "show", lambda changes: None)
        reloads = []
        monkeypatch.setattr(app, "_navigate_to", lambda *args: reloads.append(args))
        app._request_navigation(LAUNCHER_ROUTE)
        app._navigation_progress._handle_msg(
            {"type": "retry", "navigation": app._navigation_requests}
        )
        assert reloads == []
        assert app._pending_navigation == (LAUNCHER_ROUTE, "")


@pytest.fixture(params=["rail", "left", "right"])
async def docked_app(tmp_path, request):
    """A FlowDashApp with an agent docked beside its pages, in each nav variant."""
    pytest.importorskip("pydantic_ai")
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        instance = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=AssetStore(tmp_path / "test.db"),
            nav_variant=request.param,
            agent_models=["test"],
        )
        # Let the page load the app schedules on creation run first, so it does not supersede ours.
        await asyncio.sleep(0)
        yield instance
    finally:
        pn.state._location = previous


def _shown_column(app):
    """What the docked page shows: a section's column, or the loading placeholder."""
    if app.nav_variant == "rail":
        return app._agent_session.drawer.main
    return app._nav_row.objects[app.nav_variant == "left"]


def _add_section(app, id, view):
    from panel_flowdash import SidebarSection

    app.add_section(SidebarSection(id=id, label=id.title(), icon="star", route=id, view=view))


class TestSectionPages:
    """A section's view updating one page for each of its paths keeps it mounted."""

    @staticmethod
    def _data_page(app, gate=None):
        page = pn.Column("tables")
        paths = []

        async def view(ctx, path):
            # Like Lumen's Data page: one page per session, updated for each path.
            paths.append(path)
            if gate is not None:
                await gate.wait()
            page[:] = [path or "tables"]
            return page

        _add_section(app, "data", view)
        return page, paths

    async def test_a_page_shown_again_for_another_path_stays_mounted(self, docked_app):
        app = docked_app
        page, paths = self._data_page(app)

        await _goto(app, "/data")
        main = list(app._page.main)
        docked = list(app._agent_session.drawer._layout.objects)
        nav_row = list(app._nav_row.objects)
        shown = _shown_column(app)
        assert list(shown.objects) == [page]

        await _goto(app, "/data/metrics")

        assert paths == ["", "metrics"]
        assert page.objects[0].object == "metrics"
        # A new column around the same page would make the browser mount it anew.
        assert _shown_column(app) is shown
        assert list(shown.objects) == [page]
        assert app._page.main == main
        assert app._agent_session.drawer._layout.objects == docked
        assert app._nav_row.objects == nav_row

        other = pn.Column("other")
        _add_section(app, "other", lambda ctx, path: other)
        await _goto(app, "/other")
        assert list(_shown_column(app).objects) == [other]

    async def test_a_slow_view_keeps_its_page_instead_of_a_placeholder(self, docked_app):
        app = docked_app
        app._loading_screen = partial(FlowDashApp._loading_screen, app, delay=0)
        gate = asyncio.Event()
        page, _ = self._data_page(app, gate)

        # Arriving at the section shows the placeholder until its page is ready.
        arrive = _goto(app, "/data")
        await asyncio.sleep(0.05)
        assert "flowdash-loading" in pn.panel(_shown_column(app)).css_classes
        gate.set()
        await arrive
        main = list(app._page.main)
        shown = _shown_column(app)

        gate.clear()
        move = _goto(app, "/data/metrics")
        await asyncio.sleep(0.05)
        assert _shown_column(app) is shown
        assert list(app._page.main) == main
        gate.set()
        await move

        assert page.objects[0].object == "metrics"
        assert _shown_column(app) is shown
        assert list(app._page.main) == main

    async def test_another_page_lets_the_section_page_go(self, docked_app):
        app = docked_app
        page, _ = self._data_page(app)
        await _goto(app, "/data")
        assert app._content_wrapper is not None

        await _goto(app, LAUNCHER_ROUTE)

        assert app._content_wrapper is None
        await _goto(app, "/data/metrics")
        assert list(_shown_column(app).objects) == [page]


async def test_an_app_built_again_in_a_session_takes_over_the_history_watcher(
    tmp_path, monkeypatch
):
    import panel_flowdash.app as app_module

    previous = pn.state._location
    location = FakeLocation()
    pn.state._location = location
    monkeypatch.setattr(app_module, "sync_route", lambda route: True)
    monkeypatch.setattr(app_module, "claim_served_components_endpoints", lambda: None)
    try:
        with project_package(tmp_path) as (project_dir, package):
            first = FlowDashApp(
                project_dir=project_dir, package=package, store=AssetStore(tmp_path / "a.db")
            )
            second = FlowDashApp(
                project_dir=project_dir, package=package, store=AssetStore(tmp_path / "b.db")
            )
            calls = []
            monkeypatch.setattr(first, "_navigate_to", lambda *a, **kw: calls.append("first"))
            monkeypatch.setattr(second, "_navigate_to", lambda *a, **kw: calls.append("second"))
            location.navigating = True
            location.pathname = "/asset/abc"
            assert calls == ["second"]
    finally:
        pn.state._location = previous


def test_the_page_links_of_the_nav_menu_are_under_the_prefix(tmp_path, served_under, monkeypatch):
    served_under("/w/x")
    app = FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore())
    entry = SimpleNamespace(section="Sec", title="Page", name="page", page_path="/Sec/page")
    monkeypatch.setattr(app, "_accessible_page_entries", lambda: {"Sec/page": entry})
    items = [i for group in app._build_nav_menu_items() for i in group.get("items", ())]
    assert [i["href"] for i in items if i["path"] == "/Sec/page"] == ["/w/x/Sec/page"]
