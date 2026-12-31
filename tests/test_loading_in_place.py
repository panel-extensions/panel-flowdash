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
from panel_flowdash.editor import FlowDash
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


@register(page=False, component=True, title="Reading", requires=[{"key": "unit"}])
class Reading(pn.viewable.Viewer):
    unit = param.String(default=None, allow_None=True)

    def __panel__(self):
        return pn.ui.Markdown(pn.bind(str, self.param.unit))


@register(
    page=False, component=True, title="Map", requires=[{"key": "unit"}], extensions=["deckgl"]
)
class MapReading(Reading):
    pass


@pytest.mark.parametrize(
    ("map_width", "order"),
    [(40, ["first", "second", "hidden"]), (100, ["second", "first", "hidden"])],
)
@pytest.mark.parametrize("read_only", [False, True])
async def test_a_map_waits_for_the_chart_beside_it_but_not_for_one_below_it(
    map_width, order, read_only
):
    editor = FlowDash(
        {"t/unit": Unit, "t/chart": Reading, "t/map": MapReading},
        include_builtin_components=False,
        notifications=False,
        editable=False,
        propagate_failures=True,
        show_in_editor=lambda iid: None,
        read_only=not read_only,
    )
    doc = _SessionDoc()
    model = _model(
        edges=[AssetEdge("unit", "picked", iid, "unit") for iid in ("hidden", "first", "second")]
    )
    model.items[2].component_id = "t/map"
    model.tile_layout = [dict(LAYOUT[0], width=map_width), *LAYOUT[1:]]
    with set_curdoc(doc):
        editor.show_loading_view(model)
        with editor.holding_inputs():
            editor.load_model(model)
        tiles = editor._inspect_tiles
        assert all(is_view_loading(tile.view) for tile in tiles.values())
        editor.read_only = read_only
        seen = []
        for iid in tiles:
            editor._component_instances[iid].param.watch(
                lambda event, iid=iid: seen.append((iid, is_view_loading(tiles[order[0]].view))),
                "unit",
            )
        await editor.settle_held_inputs()
        assert seen == [(order[0], True), (order[1], False), (order[2], False)]
        doc.run_ticks()
        for tile in tiles.values():
            assert not is_view_loading(tile.view)
            assert tile.view.actions[0].visible is not read_only
        assert not editor.loading_view
    editor.dispose()


@register(page=False, component=True, title="Data", requires=[{"key": "unit"}], tags=["transform"])
class DataReading(Reading):
    pass


async def test_a_hidden_data_leaf_waits_for_visible_charts():
    editor = FlowDash(
        {"t/unit": Unit, "t/chart": Reading, "t/data": DataReading},
        include_builtin_components=False,
        notifications=False,
        editable=False,
        propagate_failures=True,
    )
    model = _model(
        edges=[AssetEdge("unit", "picked", iid, "unit") for iid in ("hidden", "first", "second")]
    )
    model.items[-1].component_id = "t/data"
    with set_curdoc(_SessionDoc()):
        editor.show_loading_view(model)
        with editor.holding_inputs():
            editor.load_model(model)
        assert not editor._inspect_tiles["hidden"].shown
        seen = []
        for iid in editor._inspect_tiles:
            editor._component_instances[iid].param.watch(
                lambda event, iid=iid: seen.append(iid), "unit"
            )
        await editor.settle_held_inputs()
        assert seen == ["second", "first", "hidden"]
    editor.dispose()


@pytest.mark.parametrize("propagate_failures", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_superseded_load_leaves_the_next_dashboards_inputs_and_views_alone(
    propagate_failures, cancel
):
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()

    @register(page=False, component=True, title="Slow", requires=[{"key": "unit"}])
    class SlowReading(Reading):
        @param.depends("unit", watch=True)
        def wait_for_data(self):
            loop.call_soon_threadsafe(started.set)
            release.wait()

    store = MemoryAssetStore()
    first = store.create_asset(resolve_identity().user, "First")
    first.items = [AssetItem("unit", "t/unit"), AssetItem("first", "t/slow")]
    first.edges = [AssetEdge("unit", "picked", "first", "unit")]
    first.tile_layout = LAYOUT[1:2]
    store.save_asset(first)
    app = FlowDashApp(
        registry=normalize_components({"t/unit": Unit, "t/slow": SlowReading, "t/chart": Reading}),
        store=store,
        notifications=False,
        propagate_failures=propagate_failures,
    )
    editor, doc = app._editor, _SessionDoc()
    with set_curdoc(doc):
        load = app._load_dashboard(first.asset_id)
        loading = asyncio.create_task(app._run_navigation_task(load) if cancel else load)
        try:
            await started.wait()
            app._begin_navigation()
            second = replace(_model(edges=first.edges), asset_id="other")
            editor.show_loading_view(second)
            with editor.holding_inputs():
                editor.load_model(second)
        finally:
            release.set()
        await loading
        reading = editor._component_instances["first"]
        assert reading.unit is None
        assert editor.loading_view
        await editor.settle_held_inputs()
        doc.run_ticks()
        assert reading.unit == "kW"
        assert not is_view_loading(editor._inspect_tiles["first"].view)
        assert not editor.loading_view
    editor.dispose()


@pytest.mark.parametrize("propagate_failures", [False, True])
async def test_leaving_a_loading_dashboard_drops_cancelled_inputs_after_a_grid_rebuild(
    propagate_failures,
):
    app = FlowDashApp(
        registry=normalize_components({"t/unit": Unit, "t/chart": Reading}),
        store=MemoryAssetStore(),
        notifications=False,
        propagate_failures=propagate_failures,
    )
    editor = app._editor
    model = _model(edges=[AssetEdge("unit", "picked", iid, "unit") for iid in ("first", "hidden")])
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()

    def block_first(event):
        loop.call_soon_threadsafe(started.set)
        release.wait()

    with set_curdoc(_SessionDoc()):
        assert app._show_loading_view(model)
        with editor.holding_inputs():
            editor.load_model(model)
        editor._component_instances["first"].param.watch(block_first, "unit")
        pending = editor._component_instances["hidden"]
        loading = asyncio.create_task(app._run_navigation_task(editor.settle_held_inputs()))
        try:
            await started.wait()
            app._begin_navigation()
            assert app._show_loading_view(replace(model, asset_id="other"))
            app._leave_dashboard()
        finally:
            release.set()
        await loading
        assert pending.unit is None
        assert not editor.loading_view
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
