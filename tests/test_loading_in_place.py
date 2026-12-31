"""A dashboard or report shows its outputs loading in the page it opens in, which loading then fills."""

import asyncio
import threading
from dataclasses import replace

import panel as pn
import param
import pytest
from panel.io.state import set_curdoc

from panel_flowdash import app as app_module, register
from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    REPORT_KIND,
    AssetEdge,
    AssetItem,
    AssetModel,
    MemoryAssetStore,
)
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash, _freeze_doc_models
from panel_flowdash.ui.states import is_view_loading
from panel_flowdash.ui.tile import Tile
from tests._helpers.fakes import SessionDoc as _SessionDoc


@register(page=False, component=True, title="Chart", provides=[{"key": "value", "type": "int"}])
class Chart(pn.viewable.Viewer):
    value = param.Integer(default=1)

    def __panel__(self):
        return pn.pane.Markdown("chart", sizing_mode="stretch_both")


@register(page=False, component=True, sidebar=True, title="Unit")
class Unit(pn.viewable.Viewer):
    unit = param.String(default="kW")

    @param.output(param.String)
    @param.depends("unit")
    def picked(self):
        return self.unit

    def __panel__(self):
        return pn.ui.Select(label="Unit", options=["kW", "MW"], value=self.unit)


COMPONENTS = {"t/chart": Chart, "t/unit": Unit}


ITEMS = [("unit", "t/unit"), ("first", "t/chart"), ("second", "t/chart"), ("hidden", "t/chart")]
LAYOUT = [
    {"instance_id": "second", "index": 0, "width": 40, "height": 300},
    {"instance_id": "first", "index": 1, "width": 60, "height": 300},
    {"instance_id": "hidden", "index": 2, "visible": False},
]


def _model(kind="dashboard", **fields):
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Plant",
        kind=kind,
        items=[AssetItem(iid, cid) for iid, cid in ITEMS],
        tile_layout=LAYOUT,
        **fields,
    )


def _editor(editable=False):
    return FlowDash(
        COMPONENTS, include_builtin_components=False, notifications=False, editable=editable
    )


def test_a_dashboard_shows_its_tiles_loading_in_the_order_and_sizes_it_saved():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        assert editor.show_loading_view(_model())
        grid = editor._tile_grid
        assert all(isinstance(tile, Tile) and is_view_loading(tile.view) for tile in grid.objects)
        assert list(editor._loading_tiles) == ["second", "first", "hidden"]
        assert [(e.get("width"), e.get("visible")) for e in grid.layout] == [
            (40, None),
            (60, None),
            (None, False),
        ]
        # The control is not a tile: the row above the grid holds its room.
        assert len(editor._view_controls._controls) == 1
        assert editor._view_controls._row.visible
    editor.dispose()


def test_loading_shows_the_views_in_the_tiles_it_showed_while_loading():
    editor, doc = _editor(), _SessionDoc()
    model = _model()
    # So the tiles' menus offer something.
    offers = {
        "on_comments": lambda anchor: None,
        "can_comment": True,
        "show_in_editor": lambda instance_id: None,
    }
    editor.param.update(**offers)
    with set_curdoc(doc):
        editor.show_loading_view(model)
        shown = dict(editor._loading_tiles)
        placeholders = {iid: tile.view for iid, tile in shown.items()}
        editor.load_model(model)
        assert list(editor._tile_grid.objects) == list(shown.values())
        assert all(editor._inspect_tiles[iid] is tile for iid, tile in shown.items())
        assert not editor._loading_tiles
        # The slow views take the placeholders' places in turn, the same placeholders.
        assert editor._inspect_tiles["first"].view is placeholders["first"]
        doc.run_ticks()
    views = {iid: editor._inspect_tiles[iid].view for iid in ("first", "second")}
    assert not any(is_view_loading(view) for view in views.values())
    assert editor._inspect_tiles["first"].label == "Chart"
    # An adopted tile offers what a tile built by loading alone does.
    fresh, fresh_doc = _editor(), _SessionDoc()
    fresh.param.update(**offers)
    with set_curdoc(fresh_doc):
        fresh.load_model(model)
        fresh_doc.run_ticks()
    for iid, tile in shown.items():
        built = fresh._inspect_tiles[iid]
        assert tile.menu == built.menu and len(tile.menu) == 2
        assert (tile.compact, tile.min_width, tile.max_width, tile.title, tile.label) == (
            built.compact,
            built.min_width,
            built.max_width,
            built.title,
            built.label,
        )
        for action in ("on_show_in_editor", "on_how_made", "on_node_action", "on_comments"):
            assert getattr(tile, action) is not None
            assert getattr(tile, action).args == getattr(built, action).args
    fresh.dispose()
    editor.dispose()


def test_the_grid_keeps_the_tiles_loading_until_the_dashboard_has_loaded():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        tiles = list(editor._tile_grid.objects)
        editor._rebuild_tile_grid()
        assert list(editor._tile_grid.objects) == tiles
    editor.dispose()


def test_only_a_dashboard_or_report_opened_in_view_mode_shows_its_view_loading():
    editor = _editor(editable=True)
    assert not editor.show_loading_view(_model())
    editor.dispose()
    editor = _editor()
    assert not editor.show_loading_view(_model(kind=CHAT_KIND))
    # A report without blocks of its own is read from the grid it does not have yet.
    assert not editor.show_loading_view(_model(kind=REPORT_KIND))
    editor.dispose()


REPORT = {
    "title": "Plant report",
    "blocks": [
        {"heading": "Output"},
        {"text": "The plant runs in {{ unit.picked }}."},
        {"node": "first", "height": 280},
    ],
}


def _texts(view):
    return [getattr(obj, "object", None) for obj in view._blocks.objects]


def test_a_report_shows_its_saved_blocks_while_it_loads():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        assert editor.show_loading_view(_model(kind=REPORT_KIND, report=REPORT))
        view = editor.report_view
        assert editor.surface == "report"
        assert view._title.object == "Plant report"
        heading, text, node = view._blocks.objects
        assert heading.object == "Output"
        assert "The plant runs in" in text.object
        body = node.objects[0]
        assert body.height == 280 and is_view_loading(body.objects[0])
        # The editor still holds the dashboard before, which the view must not show.
        blocks = list(view._blocks.objects)
        view.sync()
        assert list(view._blocks.objects) == blocks
    editor.dispose()


def test_loading_a_report_builds_it_in_place_of_its_saved_blocks():
    editor, doc = _editor(), _SessionDoc()
    model = _model(kind=REPORT_KIND, report=REPORT)
    with set_curdoc(doc):
        editor.show_loading_view(model)
        editor.load_model(model)
        doc.run_ticks()
        view = editor.report_view
        assert not view._loading
        assert ">kW</span>" in _texts(view)[1]
        assert view.__panel__().select(pn.pane.Markdown)
    editor.dispose()


def test_a_dashboard_opened_on_the_report_surface_shows_no_view_loading():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.surface = "report"
        assert not editor.can_show_loading_view(_model(report=REPORT))
        assert not editor.show_loading_view(_model(report=REPORT))
        assert not editor._loading_tiles and not editor.report_view._loading
    editor.dispose()


def test_a_dashboard_not_loaded_after_all_leaves_no_tiles_on_the_grid():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        # Navigation moved on before it loaded, to a new dashboard.
        editor.new_dashboard("fresh")
        assert not editor._loading_tiles
        assert not any(
            isinstance(tile, Tile) and is_view_loading(tile.view)
            for tile in editor._tile_grid.objects
        )
        # The grid rebuilds for the dashboard the editor holds.
        tiles = list(editor._tile_grid.objects)
        editor._rebuild_tile_grid()
        assert editor._grid_populated
        assert list(editor._tile_grid.objects) == tiles
    editor.dispose()


def test_a_report_not_loaded_after_all_lets_the_view_show_the_dashboard_held():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model(kind=REPORT_KIND, report=REPORT))
        loading = list(editor.report_view._blocks.objects)
        editor.new_dashboard("fresh")
        view = editor.report_view
        assert not view._loading
        view.sync()
        assert not set(map(id, view._blocks.objects)) & set(map(id, loading))
        assert editor.surface == "workspace"
    editor.dispose()


def test_a_dashboard_opened_while_a_report_loaded_opens_on_its_grid():
    editor, doc = _editor(), _SessionDoc()
    other = replace(_model(), asset_id="other")
    with set_curdoc(doc):
        editor.show_loading_view(_model(kind=REPORT_KIND, report=REPORT))
        editor.drop_loading_view()
        assert editor.surface == "workspace"
        assert editor.show_loading_view(other)
        editor.load_model(other)
        assert editor.surface == "workspace"
        assert editor._grid_ids
    editor.dispose()


def test_a_dashboard_that_fails_to_load_leaves_no_tiles_loading_on_the_grid():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        hydrate = editor._hydrate_items

        def fail(*args, **kwargs):
            raise RuntimeError("load failed")

        editor._hydrate_items = fail
        with pytest.raises(RuntimeError):
            editor.load_model(_model())
        editor._hydrate_items = hydrate
        assert not editor._loading_tiles
        assert not any(is_view_loading(tile.view) for tile in editor._tile_grid.objects)
        editor.new_dashboard("fresh")
        editor.param.update(editable=True, mode="dashboard", split=True)
        instance_id = editor.add_component("t/chart")
        doc.run_ticks()
        assert editor._grid_ids == [instance_id]
        assert [tile.view for tile in editor._tile_grid.objects] and not any(
            is_view_loading(tile.view) for tile in editor._tile_grid.objects
        )
    editor.dispose()


def test_dropping_the_view_of_another_asset_keeps_the_one_loading():
    editor, doc = _editor(), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        tiles = list(editor._tile_grid.objects)
        editor.drop_loading_view("other")
        assert list(editor._tile_grid.objects) == tiles
        editor.drop_loading_view("d")
        assert not editor._loading_tiles
        assert not editor._tile_grid.objects
    editor.dispose()


def _denying(title):
    return FlowDash(
        COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        editable=False,
        authorize_component=lambda entry: entry.metadata.title != title,
    )


def test_a_tile_loading_of_a_denied_component_never_shows_its_saved_title():
    editor, doc = _denying("Chart"), _SessionDoc()
    items = [AssetItem("first", "t/chart", config={"title": "Salaries by employee"})]
    model = AssetModel(asset_id="d", user_id="u", title="P", items=items, tile_layout=LAYOUT[1:2])
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        (tile,) = editor._tile_grid.objects
        assert (tile.title, tile.label) == ("Restricted component", "Restricted component")
    editor.dispose()


def test_a_denied_control_loads_on_the_grid_as_its_placeholder_does():
    editor, doc = _denying("Unit"), _SessionDoc()
    with set_curdoc(doc):
        editor.show_loading_view(_model())
        assert "unit" in editor._loading_tiles
        assert not editor._view_controls._controls.objects
    editor.dispose()


def test_a_chart_saved_above_the_grid_loads_on_the_grid_as_it_shows_once_loaded():
    editor, doc = _editor(), _SessionDoc()
    layout = [{**LAYOUT[0]}, {"instance_id": "first", "index": 1, "area": "top"}, LAYOUT[2]]
    model = replace(_model(), tile_layout=layout)
    with set_curdoc(doc):
        editor.show_loading_view(model)
        assert "first" in editor._loading_tiles
        editor.load_model(model)
        assert "first" in editor._grid_ids
    editor.dispose()


def test_the_bar_shows_the_asset_loading_with_its_saved_settings_until_dropped():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    held = replace(_model(), asset_id="held", title="Held")
    with set_curdoc(doc):
        editor.load_model(held)
        doc.run_ticks()
        model = _model(settings={"description": "Plant output", "refresh_period": 60})
        editor.show_loading_view(model)
        assert editor.shown_asset is model
        assert bar.title.object == "Plant"
        assert bar.description.object == "Plant output"
        assert bar.refresh_period.label == "1 min"
        # The editor's own settings are the held dashboard's until it has loaded.
        assert editor.settings.refresh_period == 0
        editor.drop_loading_view()
        assert editor.shown_asset is held
        assert bar.title.object == "Held"
        assert bar.refresh_period.label == "Off"
    editor.dispose()


def test_the_bar_shows_a_dashboard_loading_after_a_chat_and_report():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    with set_curdoc(doc):
        editor.load_model(replace(_model(kind=CHAT_KIND), asset_id="chat", tile_layout=[]))
        doc.run_ticks()
        assert not bar.visible
        editor.show_loading_view(_model())
        assert bar.visible
        editor.show_loading_view(_model(kind=REPORT_KIND, report=REPORT))
        assert bar.visible
    editor.dispose()


def test_the_top_bar_shows_the_bar_of_a_dashboard_loading_until_dropped(location):
    app, model = _plant_app()
    shell, bar = app._shell, app._editor._dashboard_bar
    with set_curdoc(_SessionDoc()):
        location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert app._current_dashboard is None
        assert app._show_loading_view(model)
        assert list(shell.dashboard_actions) == [bar.actions]
        assert shell.breadcrumb.segments[-1]["label"] == "Plant"
        # The actions the owner has once it has loaded, with Edit disabled until ready.
        assert bar.edit_button in bar.actions
        assert bar.edit_button.disabled
        assert app._comments_badge.visible
        app._drop_loading_view(model.asset_id)
        assert not bar.edit_button.disabled
        assert list(shell.dashboard_actions) == []
        assert not app._comments_badge.visible


def _plant_app():
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(iid, cid) for iid, cid in ITEMS]
    store.save_asset(model)
    app = FlowDashApp(registry=normalize_components(COMPONENTS), store=store, notifications=False)
    return app, model


def test_leaving_for_a_page_without_a_dashboard_drops_the_one_loading(location):
    app, model = _plant_app()
    shell = app._shell
    with set_curdoc(_SessionDoc()):
        location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert app._show_loading_view(model)
        location.pathname = "/"
        app._leave_dashboard()
        shell.refresh()
        assert app._editor.shown_asset is None
        assert list(shell.dashboard_actions) == []
        assert not app._comments_badge.visible
        assert shell._dashboard_title() != "Plant"


async def test_a_navigation_cancelling_a_dashboard_load_drops_the_one_loading(
    location, monkeypatch
):
    app, model = _plant_app()
    shell = app._shell
    importing = asyncio.Event()

    async def written():
        pass

    async def ensure_components_loaded(component_ids=None):
        importing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(app_module, "_written", written)
    monkeypatch.setattr(app, "_ensure_components_loaded", ensure_components_loaded)
    with set_curdoc(_SessionDoc()):
        location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        loading = asyncio.create_task(
            app._run_navigation_task(app._load_dashboard(model.asset_id))
        )
        await importing.wait()
        assert app._editor.shown_asset.asset_id == model.asset_id
        assert list(shell.dashboard_actions) == [app._editor._dashboard_bar.actions]
        location.pathname = "/"
        app._begin_navigation()
        assert await loading is None
        assert app._editor.shown_asset is None
        assert list(shell.dashboard_actions) == []
        assert not app._comments_badge.visible


async def test_edit_is_disabled_while_a_dashboard_loads_and_enabled_once_ready():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    model = _model()
    with set_curdoc(doc):
        assert not bar.edit_button.disabled
        assert editor.show_loading_view(model)
        assert editor.loading_view
        assert bar.edit_button.disabled
        assert not any(item["action"] == "mode:edit" for item in bar._phone_items())
        with editor.holding_inputs():
            editor.load_model(model)
        # Held inputs have not settled yet, and slow tiles have not swapped in.
        assert editor.loading_view
        assert bar.edit_button.disabled
        await editor.settle_held_inputs()
        # Slow tile views are still pending on the session's next ticks.
        assert editor.loading_view
        assert bar.edit_button.disabled
        doc.run_ticks()
    assert not editor.loading_view
    assert not bar.edit_button.disabled
    assert any(item["action"] == "mode:edit" for item in bar._phone_items())
    editor.dispose()


def test_edit_is_disabled_while_a_report_loads_and_enabled_once_ready():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    model = _model(kind=REPORT_KIND, report=REPORT)
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        # In a served session the mounted report coalesces rebuilds onto the session document.
        editor.report_view._document = lambda: doc
        assert editor.loading_view
        assert bar.edit_button.disabled
        editor.load_model(model)
        # Coalesced report rebuild is pending on the document before blocks swap in.
        assert editor.loading_view
        assert bar.edit_button.disabled
        assert len(doc.ticks) == 1
        # Running the rebuild schedules the deferred node block swap; Edit stays disabled until it runs.
        doc.ticks.pop(0)()
        assert editor.loading_view
        assert bar.edit_button.disabled
        doc.run_ticks()
    assert not editor.loading_view
    assert not bar.edit_button.disabled
    editor.dispose()


def test_edit_is_enabled_again_if_a_deferred_view_raises():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    model = _model()
    with set_curdoc(doc):
        editor.show_loading_view(model)
        editor.load_model(model)
        assert bar.edit_button.disabled
        tile = editor._inspect_tiles["first"]
        tile.show_in_place = lambda _view: (_ for _ in ()).throw(RuntimeError("boom"))
        doc.run_ticks()
    assert not editor.loading_view
    assert not bar.edit_button.disabled
    editor.dispose()


def test_an_edit_click_during_the_first_render_enters_edit_mode_once_ready():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    model = _model()
    with set_curdoc(doc):
        editor.show_loading_view(model)
        editor.load_model(model)
        assert editor.loading_view
        # A click the browser sent before it got Edit disabled.
        bar.enter_edit()
        assert not editor.editable
        doc.run_ticks()
    assert not editor.loading_view
    assert editor.editable
    editor.dispose()


def test_an_edit_click_during_a_load_is_forgotten_when_the_load_is_dropped():
    editor, doc = _editor(), _SessionDoc()
    bar = editor._dashboard_bar
    model = _model()
    with set_curdoc(doc):
        editor.show_loading_view(model)
        bar.enter_edit()
        editor.drop_loading_view(model.asset_id)
        doc.run_ticks()
    assert not editor.loading_view
    assert not editor.editable
    editor.dispose()


def test_show_dashboard_skips_redundant_page_main_reassignment(location):
    app, model = _plant_app()
    doc = _SessionDoc()
    main_changes = []
    with set_curdoc(doc):
        location.pathname = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert app._show_loading_view(model)
        watcher = app._page.param.watch(lambda event: main_changes.append(event), "main")
        try:
            opened = app._open_dashboard(model.asset_id, False, model)
            assert opened is not None
            app._show_dashboard(*opened)
        finally:
            app._page.param.unwatch(watcher)
    assert main_changes == []
    assert app._page.main[0] is app._editor.__panel__()


class Gauge(pn.viewable.Viewer):
    """Records each unit it receives and whether the grid still showed its loading tiles then."""

    unit = param.String(default="")

    def __init__(self, **params):
        super().__init__(**params)
        self.received = []
        self.param.watch(self._received, "unit")

    def _received(self, event):
        editor = GAUGE_STATE["editor"]
        self.received.append((event.new, bool(editor and editor._loading_tiles)))
        if (started := GAUGE_STATE["started"]) is not None:
            started.set()
            GAUGE_STATE["release"].wait(timeout=30)

    def __panel__(self):
        return pn.ui.Typography(self.param.unit, sizing_mode="stretch_both")


GAUGE_STATE = {"editor": None, "started": None, "release": None}

register(page=False, component=True, title="Gauge")(Gauge)


def _gauge_model():
    return AssetModel(
        asset_id="g",
        user_id="u",
        title="Gauge",
        items=[AssetItem("unit", "t/unit"), AssetItem("gauge", "t/gauge")],
        edges=[AssetEdge("unit", "picked", "gauge", "unit")],
        tile_layout=[{"instance_id": "gauge", "index": 0, "width": 100, "height": 300}],
    )


@pytest.fixture
def gauge_editor():
    editor = FlowDash(
        {**COMPONENTS, "t/gauge": Gauge},
        include_builtin_components=False,
        notifications=False,
        editable=False,
    )
    GAUGE_STATE.update(editor=editor, started=None, release=None)
    yield editor
    GAUGE_STATE.update(editor=None, started=None, release=None)
    editor.dispose()


def _assert_grid_rebuilds_without_loading_tiles(editor, shown):
    assert editor._grid_holds == 0 and not editor._held_grid_for_inputs
    assert not editor._loading_tiles
    assert not {id(tile) for tile in shown.values()} & {id(o) for o in editor._tile_grid.objects}
    editor.new_dashboard("fresh")
    editor.add_component("t/chart")
    assert len(editor._grid_ids) == 1
    assert len(editor._tile_grid.objects) == 1


async def test_held_load_keeps_loading_tiles_until_inputs_settle(gauge_editor):
    editor, doc = gauge_editor, _SessionDoc()
    model = _gauge_model()
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        shown = dict(editor._loading_tiles)
        with editor.holding_inputs():
            editor.load_model(model)
        gauge = editor._component_instances["gauge"]
        assert gauge.received == []
        assert editor._loading_tiles == shown
        assert list(editor._tile_grid.objects) == list(shown.values())
        await editor.settle_held_inputs()
        # The held input reached the gauge, in a worker thread, before its loading tile was adopted.
        assert gauge.received == [("kW", True)]
        assert not editor._loading_tiles
        assert editor._grid_holds == 0
        assert editor._inspect_tiles["gauge"] is shown["gauge"]
        doc.run_ticks()


def test_dropping_held_inputs_drops_the_loading_tiles(gauge_editor):
    editor, doc = gauge_editor, _SessionDoc()
    model = _gauge_model()
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        shown = dict(editor._loading_tiles)
        with editor.holding_inputs():
            editor.load_model(model)
        editor.drop_held_inputs()
        assert editor._component_instances["gauge"].received == []
        _assert_grid_rebuilds_without_loading_tiles(editor, shown)


async def test_cancelling_held_inputs_mid_settle_drops_the_loading_tiles(gauge_editor):
    editor, doc = gauge_editor, _SessionDoc()
    model = _gauge_model()
    started, release = threading.Event(), threading.Event()
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        shown = dict(editor._loading_tiles)
        with editor.holding_inputs():
            editor.load_model(model)
        GAUGE_STATE.update(started=started, release=release)
        settling = asyncio.ensure_future(editor.settle_held_inputs())
        assert await asyncio.to_thread(started.wait, 30)
        settling.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await settling
        GAUGE_STATE.update(started=None, release=None)
        editor.drop_held_inputs()
        _assert_grid_rebuilds_without_loading_tiles(editor, shown)


async def test_a_load_superseding_one_mid_settle_keeps_its_own_held_tiles(gauge_editor):
    editor, doc = gauge_editor, _SessionDoc()
    first, second = _gauge_model(), _gauge_model()
    second.asset_id, second.title = "h", "Second"
    started, release = threading.Event(), threading.Event()
    with set_curdoc(doc):
        assert editor.show_loading_view(first)
        with editor.holding_inputs():
            editor.load_model(first)
        GAUGE_STATE.update(started=started, release=release)
        settling_first = asyncio.ensure_future(editor.settle_held_inputs())
        assert await asyncio.to_thread(started.wait, 30)
        # Navigating away cancels the first load while its component is still running.
        settling_first.cancel()
        await asyncio.sleep(0)
        assert editor.show_loading_view(second)
        shown = dict(editor._loading_tiles)
        with editor.holding_inputs():
            editor.load_model(second)
        gauge = editor._component_instances["gauge"]
        started.clear()
        settling_second = asyncio.ensure_future(editor.settle_held_inputs())
        assert await asyncio.to_thread(started.wait, 30)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await settling_first
        await settling_second
        GAUGE_STATE.update(started=None, release=None)
        assert gauge.received == [("kW", True)]
        assert not editor._loading_tiles
        assert editor._grid_holds == 0 and not editor._held_grid_for_inputs
        assert editor._deferred_inputs is None
        assert editor._inspect_tiles["gauge"] is shown["gauge"]
        assert list(editor._tile_grid.objects) == [shown["gauge"]]


def _destroy(doc):
    def session(event):
        pass

    doc.on_change(session)
    doc.destroy(session)


def test_freezing_a_destroyed_document_does_nothing():
    from bokeh.document import Document

    doc = Document()
    doc.add_root(pn.ui.Column().get_root(doc))
    _destroy(doc)
    with _freeze_doc_models(doc):
        pass

    doc = Document()
    doc.add_root(pn.ui.Column().get_root(doc))
    with _freeze_doc_models(doc):
        _destroy(doc)
    assert doc.models._freeze_count == 0


def test_adopting_mounted_loading_tiles_batches_preprocess_and_wires_js_callbacks(monkeypatch):
    from bokeh.document import Document
    from panel.viewable import Viewable

    @register(page=False, component=True, title="Action card")
    class ActionCard(pn.viewable.Viewer):
        def __panel__(self):
            self._btn = pn.ui.Button(label="Copy")
            self._btn.js_on_click(code="console.log('copied')")
            return pn.ui.Column(self._btn, sizing_mode="stretch_both")

    @register(page=False, component=True, title="Note card")
    class NoteCard(pn.viewable.Viewer):
        def __panel__(self):
            return pn.ui.Typography("note", sizing_mode="stretch_width")

    components = {"t/action": ActionCard, "t/note": NoteCard}
    model = AssetModel(
        asset_id="batch",
        user_id="u",
        title="Batch",
        items=[
            AssetItem("a", "t/action"),
            AssetItem("b", "t/note"),
            AssetItem("c", "t/note"),
        ],
        tile_layout=[
            {"instance_id": "a", "index": 0, "width": 33, "height": 200},
            {"instance_id": "b", "index": 1, "width": 33, "height": 200},
            {"instance_id": "c", "index": 2, "width": 34, "height": 200},
        ],
    )
    editor = FlowDash(
        components, include_builtin_components=False, notifications=False, editable=False
    )
    doc = Document()
    preprocess_calls = []
    orig_preprocess = Viewable._preprocess

    def record_preprocess(self, root, changed=None, old_models=None):
        preprocess_calls.append(type(changed).__name__ if changed is not None else "ROOT")
        return orig_preprocess(self, root, changed=changed, old_models=old_models)

    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        shown = dict(editor._loading_tiles)
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
        monkeypatch.setattr(Viewable, "_preprocess", record_preprocess)
        editor.load_model(model)
        assert list(editor._tile_grid.objects) == list(shown.values())
        assert preprocess_calls.count("Tile") == 0
        assert preprocess_calls.count("TileGrid") == 1
        action_btn = editor._component_instances["a"]._btn
        btn_model, _ = action_btn._models[root.ref["id"]]
        assert btn_model.js_event_callbacks or btn_model.js_property_callbacks
    editor.dispose()


async def test_a_held_mounted_load_recomputes_the_model_graph_once(gauge_editor, monkeypatch):
    from bokeh.document import Document

    editor, doc = gauge_editor, Document()
    model = _gauge_model()
    with set_curdoc(doc):
        assert editor.show_loading_view(model)
        doc.add_root(editor.__panel__().get_root(doc))
        recomputes = []
        recompute = doc.models.recompute
        monkeypatch.setattr(doc.models, "recompute", lambda: recomputes.append(1) or recompute())
        with editor.holding_inputs():
            editor.load_model(model)
        assert recomputes == []
        await editor.settle_held_inputs()
        assert recomputes == [1]
        assert not editor._loading_tiles
