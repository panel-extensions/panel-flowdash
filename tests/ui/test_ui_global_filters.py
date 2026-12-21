"""UI tests of global filters: the filter bar, the notes on tiles and the opt-out in the Tile tab."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import FlowDash, register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.port_types import register_port_type
from panel_flowdash.queryable import NarwhalsQueryable

from .util import DASHBOARD_LOAD_TIMEOUT, in_session, open_assistant, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

FLEET = pd.DataFrame(
    {"state": ["TX", "OK", "TX", "CA"], "year": [2001, 2005, 2010, 2020], "mw": [1.0, 2, 3, 4]}
)
REGIONS = pd.DataFrame({"region": ["South", "West"], "mw": [6.0, 4.0]})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class GFFleet(Viewer):
    data = param.DataFrame(default=FLEET)

    def __panel__(self):
        return pn.pane.Str("fleet")


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class GFRegions(Viewer):
    data = param.DataFrame(default=REGIONS)

    def __panel__(self):
        return pn.pane.Str("regions")


@register(
    component=True,
    page=False,
    tags=["view"],
    config=["label"],
    requires=[{"key": "table", "type": "DataFrame"}],
)
class GFRows(Viewer):
    table = param.DataFrame(default=None, allow_None=True)
    label = param.String(default="Rows")

    def _text(self, table, label):
        return f"{label}: {0 if table is None else len(table)} rows"

    def __panel__(self):
        return pn.pane.Str(pn.bind(self._text, self.param.table, self.param.label))


DOC = """\
flowdash: 1
title: Fleet
filters:
- {column: state, label: State, widget: select}
nodes:
  fleet: {component: T/Fleet, position: [0, 0]}
  regions: {component: T/Regions, position: [0, 300]}
  by_state: {component: T/Rows, config: {label: By state}, position: [400, 0]}
  everything: {component: T/Rows, config: {label: Whole fleet}, position: [400, 150]}
  regional: {component: T/Rows, config: {label: Regional}, position: [400, 300]}
edges:
- {from: fleet.data, to: by_state.table}
- {from: fleet.data, to: everything.table}
- {from: regions.data, to: regional.table}
"""


def _editor(**params):
    editor = FlowDash(
        {"T/Fleet": GFFleet, "T/Regions": GFRegions, "T/Rows": GFRows},
        notifications=False,
        **params,
    )
    editor.import_dashboard(DOC)
    return editor


def _choose(page, label, option):
    page.get_by_role("combobox", name=label).click()
    page.get_by_role("listbox").get_by_text(option, exact=True).click()
    page.keyboard.press("Escape")


def test_backend_failure_marks_unfiltered_tiles(page, monkeypatch):
    def fail(*args):
        raise RuntimeError("could not filter")

    editor = _editor(editable=False)
    serve_component(page, editor)
    expect(page.get_by_text("By state: 4 rows")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    with monkeypatch.context() as patch:
        patch.setattr(NarwhalsQueryable, "apply_filters", fail)
        _choose(page, "State", "TX")
        hints = page.locator(".flowdash-tile-filter-hint")
        expect(hints).to_have_count(3)
    _choose(page, "State", "OK")
    expect(page.get_by_text("By state: 3 rows")).to_be_visible()
    expect(hints).to_have_count(1)


def test_the_filter_bar_filters_matching_views_and_hints_on_the_rest(page):
    editor = _editor(editable=False)
    serve_component(page, editor)
    bar = page.locator(".fd-filter-bar")
    expect(bar.get_by_role("combobox", name="State")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.get_by_text("By state: 4 rows")).to_be_visible()

    edits = editor._edit_count
    _choose(page, "State", "TX")
    expect(page.get_by_text("By state: 2 rows")).to_be_visible()
    expect(page.get_by_text("Whole fleet: 2 rows")).to_be_visible()
    expect(page.get_by_text("Regional: 2 rows")).to_be_visible()
    hint = page.locator(".flowdash-tile-filter-hint")
    expect(hint).to_have_count(1)
    expect(hint).to_contain_text("Not filtered by State")
    assert editor._global_filters.values == {"state": ["TX"]}
    # Choosing a value is the viewer's, not an edit of the dashboard.
    assert editor._edit_count == edits


# The accessible name of the focused element, across shadow roots.
_FOCUSED = """() => {
  let el = document.activeElement
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement
  return el ? el.getAttribute("aria-label") || "" : ""
}"""

_BLUR = """() => {
  let el = document.activeElement
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement
  if (el && el.blur) el.blur()
}"""


def test_a_tiles_filter_note_is_reached_from_the_keyboard(page):
    editor = _editor(editable=False)
    serve_component(page, editor)
    bar = page.locator(".fd-filter-bar")
    expect(bar.get_by_role("combobox", name="State")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    _choose(page, "State", "TX")
    expect(page.locator(".flowdash-tile-filter-hint")).to_have_count(1)
    # Out of the State menu once it has closed, which keeps the focus after a pick.
    page.keyboard.press("Escape")
    expect(page.locator(".MuiMenuItem-root").filter(visible=True)).to_have_count(0)
    page.evaluate(_BLUR)
    # The note is an icon whose text is its tooltip, shown on focus as on hover.
    for _ in range(20):
        page.keyboard.press("Tab")
        if page.evaluate(_FOCUSED).startswith("Not filtered by State"):
            break
    assert page.evaluate(_FOCUSED).startswith("Not filtered by State")
    expect(page.get_by_role("tooltip")).to_contain_text("Not filtered by State")


def test_a_view_opts_out_in_the_tile_tab(page):
    editor = _editor(editable=True)
    page.set_viewport_size({"width": 1600, "height": 1000})
    serve_component(page, editor)
    # Through the page, as a change of mode made from the test thread need not reach it.
    page.get_by_role("button", name="Layout", exact=True).click()
    wait_until(lambda: editor.mode == "dashboard", page)
    editor.set_filter_value("state", ["TX"])
    expect(page.get_by_text("Whole fleet: 2 rows")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    key = next(c for c in editor._inspect_tiles["everything"].css_classes if "-key-" in c)
    page.locator(".muuri-grid-item").filter(has=page.locator(f".{key}")).click()
    wait_until(lambda: editor._inspector._shown == ("node", "everything"), page, timeout=8000)
    page.get_by_role("tab", name="Tile").click()
    switch = page.locator(".fd-tile-filter-switch").get_by_role("switch")
    expect(switch).to_be_checked()
    switch.click()
    expect(page.get_by_text("Whole fleet: 4 rows")).to_be_visible()
    wait_until(lambda: editor.filters[0].get("exclude") == ["everything"], page)
    expect(page.get_by_text("By state: 2 rows")).to_be_visible()


def test_tile_switch_unlinks_and_relinks_selections(page):
    editor = _editor(editable=True)
    ops = DashboardOps(editor)
    ops.add_node(
        "Views/VegaLite",
        {
            "spec": {
                "mark": "bar",
                "encoding": {"x": {"field": "state", "type": "nominal"}},
                "params": [{"name": "pick", "select": {"type": "point", "fields": ["state"]}}],
            }
        },
        name="chart",
    )
    ops.connect("fleet.data", "chart.data")
    page.set_viewport_size({"width": 1600, "height": 1000})
    serve_component(page, editor)
    page.get_by_role("button", name="Layout", exact=True).click()
    page.get_by_text("Whole fleet: 4 rows").click(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.get_by_role("tab", name="Tile").click()
    switch = page.get_by_role("switch", name="Linked selections")
    expect(switch).to_be_checked()
    switch.click()
    wait_until(lambda: editor.selections == [{"exclude": ["everything"]}], page)
    expect(switch).not_to_be_checked()
    switch.click()
    wait_until(lambda: not editor.selections, page)
    expect(switch).to_be_checked()
    mode = page.get_by_role("switch", name="Filter instead of highlight")
    expect(mode).to_have_count(0)
    key = next(c for c in editor._inspect_tiles["chart"].css_classes if "-key-" in c)
    page.locator(".muuri-grid-item").filter(has=page.locator(f".{key}")).click()
    page.get_by_role("tab", name="Tile").click()
    expect(mode).not_to_be_checked()
    mode.click()
    wait_until(lambda: ops.node_config("chart").get("filter_selections") is True, page)
    switch.click()
    expect(mode).to_be_disabled()
    switch.click()
    expect(mode).to_be_enabled()
    expect(mode).to_be_checked()


def test_filters_are_added_in_edit_mode_and_shown_in_the_report(page):
    editor = _editor(editable=True)
    editor.set_filters([])
    serve_component(page, editor)
    editor.mode = "dashboard"
    add = page.locator(".fd-filter-add").get_by_role("button")
    expect(add).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    add.click()
    page.get_by_role("menuitem", name="state", exact=True).click()
    wait_until(lambda: [f["column"] for f in editor.filters] == ["state"], page)
    editor.set_filter_value("state", ["CA"])

    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    report = page.locator(".flowdash-report")
    expect(report.locator(".fd-filter-bar").get_by_role("combobox", name="state")).to_be_visible()
    expect(report.get_by_text("By state: 1 rows")).to_be_visible()


def test_the_add_filter_menu_shows_the_type_of_each_column(page):
    editor = _editor(editable=True)
    editor.set_filters([])
    serve_component(page, editor)
    page.get_by_role("button", name="Layout", exact=True).click()
    wait_until(lambda: editor.mode == "dashboard", page)
    add = page.locator(".fd-filter-add").get_by_role("button")
    expect(add).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    add.click()
    expected = {
        "mw": "numbers",
        "region": "text_fields",
        "state": "text_fields",
        "year": "numbers",
    }
    for column, icon in expected.items():
        item = page.get_by_role("menuitem", name=column, exact=True)
        expect(item.locator(".MuiIcon-root")).to_have_text(icon)
    year = page.get_by_role("menuitem", name="year", exact=True)
    muted = year.locator(".MuiIcon-root").evaluate("e => getComputedStyle(e).color")
    text = year.evaluate("e => getComputedStyle(e).color")
    assert muted != text
    year.click()
    wait_until(lambda: [f["column"] for f in editor.filters] == ["year"], page)
    widgets = page.locator(".fd-filter-widget")
    expect(widgets.locator(".MuiIcon-root")).to_have_text("numbers")
    add.click()
    page.get_by_role("menuitem", name="state", exact=True).click()
    wait_until(lambda: [f["column"] for f in editor.filters] == ["year", "state"], page)
    expect(widgets).to_have_count(2)
    expect(widgets.nth(1).locator(".MuiIcon-root")).to_have_text("text_fields")


TURBINES = pd.DataFrame(
    {
        "t_state": ["TX", "IA"],
        "t_manu": ["Vestas", "GE Wind"],
        "t_cap": [2000, 1500],
        "xlong": [-101.2, -93.6],
        "ylat": [32.1, 42.0],
    }
).astype({"t_state": "string", "t_manu": "string"})


class LazyTurbines:
    """A query of the turbines, no Queryable or DataFrame, as a Lumen pipeline is."""

    def __init__(self, frame):
        self.frame = frame


register_port_type(
    "test.LazyTurbines",
    columns=lambda query: {str(c): str(d) for c, d in query.frame.dtypes.items()},
)


@register(component=True, page=False, provides=[{"key": "query", "type": "test.LazyTurbines"}])
class GFLazyTurbines(Viewer):
    query = param.Parameter(default=LazyTurbines(TURBINES))

    def __panel__(self):
        return pn.pane.Str("turbines")


@register(
    component=True,
    page=False,
    tags=["view"],
    requires=[{"key": "query", "type": "test.LazyTurbines"}],
)
class GFQueryView(Viewer):
    """A view filtering its own query, which also offers a column of no known type."""

    query = param.Parameter(default=None)

    def __flowdash_columns__(self):
        return None if self.query is None else [*self.query.frame.columns, "region"]

    def __flowdash_apply_filters__(self, filters):
        return {}

    def __panel__(self):
        return pn.pane.Str("by state")


def test_the_add_filter_menu_types_the_columns_of_a_lazy_query(page):
    editor = FlowDash(
        {"T/Turbines": GFLazyTurbines, "T/View": GFQueryView},
        notifications=False,
        editable=True,
    )
    editor.import_dashboard(
        "flowdash: 1\ntitle: Turbines\nfilters:\n- {column: t_state, widget: select}\nnodes:\n"
        "  turbines: {component: T/Turbines, position: [0, 0]}\n"
        "  view: {component: T/View, position: [400, 0]}\n"
        "edges:\n- {from: turbines.query, to: view.query}\n"
    )
    serve_component(page, editor)
    page.get_by_role("button", name="Layout", exact=True).click()
    wait_until(lambda: editor.mode == "dashboard", page)
    add = page.locator(".fd-filter-add").get_by_role("button")
    expect(add).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    add.click()
    widgets = page.locator(".fd-filter-widget")
    expect(widgets.locator(".MuiIcon-root")).to_have_text("text_fields")
    expected = {
        "t_cap": "numbers",
        "xlong": "numbers",
        "ylat": "numbers",
        "t_manu": "text_fields",
    }
    for column, icon in expected.items():
        item = page.get_by_role("menuitem", name=column, exact=True)
        expect(item.locator(".MuiIcon-root")).to_have_text(icon)
    region = page.get_by_role("menuitem", name="region", exact=True)
    expect(region).to_be_visible()
    expect(region.locator(".MuiIcon-root")).to_have_count(0)
    page.get_by_role("menuitem", name="xlong", exact=True).click()
    wait_until(lambda: [f["column"] for f in editor.filters] == ["t_state", "xlong"], page)
    expect(widgets).to_have_count(2)
    expect(widgets.nth(1).locator(".MuiIcon-root")).to_have_text("numbers")


@register(component=True, page=False, tags=["view"])
class GFResultView(Viewer):
    """A tile declaring the typed columns of its own result, as a SQL tile does."""

    def __flowdash_columns__(self):
        return {"t_state": "VARCHAR", "total_turbine_capacity_kw": "number", "region": None}

    def __flowdash_apply_filters__(self, filters):
        return {}

    def __panel__(self):
        return pn.pane.Str("totals")


def test_the_add_filter_menu_shows_the_types_a_tile_declares(page):
    editor = FlowDash({"T/Result": GFResultView}, notifications=False, editable=True)
    DashboardOps(editor).add_node("T/Result", {}, name="totals")
    editor.set_filters([{"column": "t_state", "widget": "select"}])
    serve_component(page, editor)
    page.get_by_role("button", name="Layout", exact=True).click()
    wait_until(lambda: editor.mode == "dashboard", page)
    add = page.locator(".fd-filter-add").get_by_role("button")
    expect(add).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    widgets = page.locator(".fd-filter-widget")
    expect(widgets.locator(".MuiIcon-root")).to_have_text("text_fields")
    add.click()
    total = page.get_by_role("menuitem", name="total_turbine_capacity_kw", exact=True)
    expect(total.locator(".MuiIcon-root")).to_have_text("numbers")
    region = page.get_by_role("menuitem", name="region", exact=True)
    expect(region).to_be_visible()
    expect(region.locator(".MuiIcon-root")).to_have_count(0)


def test_the_assistant_adds_a_global_filter_that_filters_the_tiles(page):
    pytest.importorskip("pydantic_ai")
    import re

    from pydantic_ai import Agent

    from panel_flowdash import MemoryAssetStore
    from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import resolve_identity
    from panel_flowdash.component_library import normalize_components
    from tests._helpers.agent import scripted

    components = {"T/Fleet": GFFleet, "T/Regions": GFRegions, "T/Rows": GFRows}
    store = MemoryAssetStore()
    editor = _editor()
    editor.set_filters([])
    model = editor.to_model()
    editor.dispose()
    created = store.create_asset(resolve_identity().user, "Untitled")
    model.asset_id, model.user_id, model.title = (
        created.asset_id,
        created.user_id,
        "Untitled",
    )
    model.revision = created.revision
    store.save_asset(model)
    agent = Agent(
        scripted(
            ("add_filter", {"column": "state", "label": "State"}),
            ("set_title", {"title": "Wind fleet"}),
        ),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components(components),
            store=store,
            notifications=False,
            agent=agent,
        )
        apps.append(app)
        return app

    serve_component(page, {"/asset/[^/]+": factory}, suffix=f"/asset/{created.asset_id}")
    expect(page.get_by_text("By state: 4 rows")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    bar = page.locator(".fd-filter-bar")
    expect(bar.get_by_role("combobox", name="State")).to_have_count(0)

    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add a state filter and name the dashboard")
    chat.press("Enter")
    page.get_by_text("Done: Titled the dashboard 'Wind fleet'.").wait_for(timeout=20000)

    # The title is an unsaved change, stored with the filter when the user saves.
    expect(page.locator('nav.MuiBreadcrumbs-root [aria-current="page"] .nb-label')).to_have_text(
        "Wind fleet"
    )
    assert store._load_any(created.asset_id).title == "Untitled"
    page.get_by_role("banner").get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: store._load_any(created.asset_id).title == "Wind fleet", page)
    assert store._load_any(created.asset_id).filters == [
        {"column": "state", "label": "State", "widget": "select"}
    ]

    # The edit opened edit mode on the canvas; the filter bar is over the tiles.
    page.get_by_role("button", name="Layout", exact=True).click()
    expect(bar.get_by_role("combobox", name="State")).to_be_visible()
    _choose(page, "State", "TX")
    expect(page.get_by_text("By state: 2 rows")).to_be_visible()
    expect(page.get_by_text("Whole fleet: 2 rows")).to_be_visible()
    expect(page.get_by_text("Regional: 2 rows")).to_be_visible()
    expect(page.locator(".flowdash-tile-filter-hint")).to_contain_text("Not filtered by State")


def test_a_phone_gives_a_filter_the_whole_row(page):
    page.set_viewport_size({"width": 390, "height": 844})
    serve_component(page, _editor(editable=False))
    outline = page.locator(".fd-filter-bar .MuiInputBase-root")
    expect(outline).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    tile = page.locator(".flowdash-tile").filter(visible=True).first
    expect(tile).to_be_visible()

    wait_until(
        lambda: abs(outline.bounding_box()["width"] - tile.bounding_box()["width"]) <= 2, page
    )
    assert abs(outline.bounding_box()["x"] - tile.bounding_box()["x"]) <= 2
    assert page.evaluate("document.documentElement.scrollWidth") == 390


def test_the_filter_label_keeps_icon_name_and_value_on_one_line(page):
    editor = _editor(editable=True)
    editor.set_filters([{"column": "year"}])
    serve_component(page, editor)
    page.get_by_role("button", name="Layout", exact=True).click()
    wait_until(lambda: editor.mode == "dashboard", page)
    widget = page.locator(".fd-filter-widget").first
    expect(widget.locator(".MuiIcon-root")).to_have_text("numbers", timeout=DASHBOARD_LOAD_TIMEOUT)
    boxes = widget.locator("label").first.evaluate(
        """label => {
            const box = (node, from, to) => {
                const range = document.createRange();
                range.setStart(node, from);
                range.setEnd(node, to);
                const r = range.getBoundingClientRect();
                return {top: r.top, bottom: r.bottom, size: parseFloat(getComputedStyle(node.parentElement).fontSize)};
            };
            const walker = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
            const text = {};
            for (let n = walker.nextNode(); n; n = walker.nextNode()) {
                const s = n.textContent;
                if (s.includes('year')) text.name = box(n, s.indexOf('year'), s.indexOf('year') + 4);
                if (s.trim() === ':') text.colon = box(n, s.indexOf(':'), s.indexOf(':') + 1);
                if (s.includes('2001')) text.value = box(n, s.indexOf('2001'), s.indexOf('2001') + 4);
            }
            const icon = label.querySelector('.MuiIcon-root').getBoundingClientRect();
            text.icon = {top: icon.top, bottom: icon.bottom};
            return text;
        }"""
    )
    centre = lambda b: (b["top"] + b["bottom"]) / 2
    assert abs(centre(boxes["name"]) - centre(boxes["colon"])) <= 1
    assert abs(centre(boxes["name"]) - centre(boxes["value"])) <= 1.5
    assert abs(centre(boxes["name"]) - centre(boxes["icon"])) <= 2
    assert boxes["name"]["size"] == boxes["value"]["size"]
