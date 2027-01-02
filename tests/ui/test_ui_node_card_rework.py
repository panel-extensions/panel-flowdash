"""UI tests for stacked-port node cards, output switching, folding, collapse and pop-out."""

import logging
import re
import threading

import pandas as pd
import panel as pn
import param
import pytest
from panel.io.state import set_curdoc
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile import Tile
from tests._helpers.node_cards import COMPONENTS, _card
from tests.ui.util import SHADOW_ALL, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

_ALIGN_VISIBLE = (
    "() => {\n"
    + SHADOW_ALL
    + """  const centre = el => { const r = el.getBoundingClientRect(); return r.top + r.height / 2; };
  const results = [];
  for (const node of all(document, '.react-flow__node')) {
    const labels = {};
    for (const port of all(node, '.fd-port[data-port]')) {
      labels[(port.classList.contains('fd-in') ? 'L:' : 'R:') + port.dataset.port] = centre(port);
    }
    for (const h of node.querySelectorAll('.react-flow__handle')) {
      if (h.classList.contains('fd-handle-hidden')) continue;
      const key = (h.classList.contains('react-flow__handle-left') ? 'L:' : 'R:') + h.dataset.handleid;
      if (key in labels) {
        results.push([node.dataset.id, key, centre(h) - labels[key]]);
      }
    }
  }
  return results;
}"""
)


def test_canvas_cards_and_tiles_load_stylesheets_in_their_own_roots(page):
    editor = FlowDash(COMPONENTS, notifications=False, node_previews=True)
    editor.add_component("Demo/vega")
    editor.add_component("Demo/src")
    tile = Tile(pn.Spacer(), title="Production", label="Production", height=100)
    serve_component(
        page,
        {"app": pn.Column(editor._flow, tile, sizing_mode="stretch_both")},
        prefix="/dash",
        suffix="/dash/app",
    )

    def sheets(selector):
        return page.locator(selector).evaluate_all("""elements => elements.map(el =>
            [...el.getRootNode().styleSheets].map(s => s.href).filter(url =>
                url?.includes('/dash/static/extensions/panel-flowdash/css/')
            ).map(url => new URL(url).pathname.split('/').pop()))""")

    expect(page.locator(".fd-card")).to_have_count(2)
    expect(page.locator(".fd-pv-chart")).to_have_css("display", "flex")
    expect(page.locator(".fd-tile")).to_have_css("display", "flex")
    assert sheets(".react-flow__pane") == [["editor.css"]]
    assert sheets(".fd-card") == [["editor.css"]] * 2
    assert sheets(".fd-tile") == [["dashboard.css"]]


def _selected(editor):
    return [n["id"] for n in editor._flow.nodes if n.get("selected")]


def _node(page, instance_id):
    return page.locator(f".react-flow__node[data-id='{instance_id}']")


def _assert_aligned(page):
    def settled():
        rows = page.evaluate(_ALIGN_VISIBLE)
        return bool(rows) and all(abs(diff) < 1.5 for *_, diff in rows)

    wait_until(settled, page, timeout=8000)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_stacked_card_interactions_handles_and_popout(page, scheme, monkeypatch, caplog):
    page.emulate_media(color_scheme=scheme)
    src, sql, join, kpi, vega = (
        "turbines",
        "turbines_by_year",
        "state_join",
        "total_capacity",
        "capacity_chart",
    )
    # Previews are built on worker threads, but the cards and the pop-out only
    # change on the session's event loop.
    threads = set()
    show_popout = FlowDash._show_card_popout

    def record_popout(self, *args):
        threads.add(threading.current_thread().name)
        return show_popout(self, *args)

    monkeypatch.setattr(FlowDash, "_show_card_popout", record_popout)
    editors = []

    # Built in the session, so the editor lays out the session's page dialog.
    def app():
        editor = FlowDash(COMPONENTS, notifications=False, node_previews=True)
        editor.add_component("Demo/src", instance_id=src, position=(40, 40))
        editor.add_component("Demo/sql", instance_id=sql, position=(360, 40))
        editor.add_component("Demo/join", instance_id=join, position=(680, 40))
        editor.add_component("Demo/kpi", instance_id=kpi, position=(360, 340))
        editor.add_component("Demo/vega", instance_id=vega, position=(680, 340))
        editor.connect(src, "table", sql, "source")
        editor.connect(sql, "data", join, "turbines")
        editor.connect(sql, "data", kpi, "data")
        editor.connect(sql, "data", vega, "data")
        for node_id in (src, sql, join, kpi, vega):
            _card(editor, node_id).__panel__().param.watch(
                lambda _e: threads.add(threading.current_thread().name), "object"
            )
        editors.append(editor)
        return pn.ui.Page(main=[editor], dark_theme=scheme == "dark")

    serve_component(page, app)
    editor = editors[0]
    wait_until(lambda: editor._flow.color_mode == scheme, page, timeout=8000)

    sql_node = _node(page, sql)
    join_node = _node(page, join)
    kpi_node = _node(page, kpi)
    vega_node = _node(page, vega)

    # Stacked ports, table preview, KPI preview, chart SVG thumbnail render
    expect(sql_node).to_contain_text("turbines_by_year")
    expect(sql_node).to_contain_text("Lumen SQL")
    expect(sql_node.locator("table")).to_have_count(1)
    expect(kpi_node).to_contain_text("150.4")
    expect(vega_node.locator("svg path")).to_have_count(2)
    _assert_aligned(page)

    # Missing required input has red ring class; folded optional inputs are hidden
    pop_handle = join_node.locator('.react-flow__handle-left[data-handleid="population"]')
    expect(pop_handle).to_have_class(re.compile(r"fd-handle-missing"))
    opt_handle = join_node.locator('.react-flow__handle-left[data-handleid="opt_a"]')
    expect(opt_handle).to_have_class(re.compile(r"fd-handle-hidden"))

    join_node.locator('[data-fd-action="toggle_optional"]').click()
    wait_until(lambda: _card(editor, join).show_optional, page, timeout=8000)
    expect(join_node).to_contain_text("Opt a")
    expect(opt_handle).not_to_have_class(re.compile(r"fd-handle-hidden"))
    _assert_aligned(page)

    sql_node.locator('[data-fd-action="select_output"][data-fd-port="pipeline"]').click()
    wait_until(lambda: _card(editor, sql).preview_output == "pipeline", page, timeout=8000)
    expect(sql_node.locator("table")).to_have_count(0)

    sql_node.locator('[data-fd-action="select_output"][data-fd-port="data"]').click()
    wait_until(lambda: _card(editor, sql).preview_output == "data", page, timeout=8000)
    expect(sql_node.locator("table")).to_have_count(1)

    # Collapsing a card is view state: it neither selects the card nor marks the dashboard changed
    editor.dirty = False
    sql_node.click(position={"x": 60, "y": 20})
    wait_until(lambda: _selected(editor) == [sql], page, timeout=8000)
    kpi_node.locator('[data-fd-action="toggle_collapse"]').click()
    wait_until(lambda: _card(editor, kpi).collapsed, page, timeout=8000)
    wait_until(lambda: kpi_node.bounding_box()["height"] <= 48, page, timeout=8000)
    assert _selected(editor) == [sql]
    assert not editor.dirty

    # Collapse all toggle in status bar, pressed while every card is collapsed
    collapse_all = page.locator("[aria-label='Collapse all nodes (C)']")
    collapse_all.click()
    wait_until(
        lambda: _card(editor, src).collapsed and _card(editor, sql).collapsed, page, timeout=8000
    )
    expect(collapse_all).to_have_attribute("aria-pressed", "true")
    collapse_all.click()
    wait_until(
        lambda: not _card(editor, src).collapsed and not _card(editor, sql).collapsed,
        page,
        timeout=8000,
    )
    _assert_aligned(page)

    sql_node.locator('[data-fd-action="popout"]').click()
    dialog = page.locator(".MuiDialog-root")
    expect(dialog).to_contain_text("turbines_by_year.data")
    expect(dialog.locator(".tabulator-row")).to_have_count(5)
    expect(dialog).to_contain_text("2014")
    paper = dialog.locator(".MuiDialog-paper")
    assert paper.bounding_box()["width"] >= 900
    holder = dialog.locator(".tabulator-tableholder")
    assert holder.evaluate("el => getComputedStyle(el).overflowY") == "auto"
    sorter = dialog.locator(".tabulator-col-sorter").first
    assert sorter.evaluate("el => getComputedStyle(el).position") == "static"
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)

    # The chart pop-out spans the dialog instead of Vega's default width
    vega_node.locator('[data-fd-action="popout"]').click()
    chart = dialog.locator("canvas, svg.marks").first
    expect(chart).to_be_visible(timeout=15000)
    wait_until(lambda: chart.bounding_box()["width"] >= 800, page, timeout=8000)
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    assert threads and not any(name.startswith("flowdash-preview") for name in threads)
    problems = [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING and "lock" in r.getMessage().lower()
    ]
    assert problems == []


_EDGE_ENDS = (
    "() => {\n"
    + SHADOW_ALL
    + """  const ends = {};
  for (const edge of all(document, '.react-flow__edge')) {
    const path = edge.querySelector('path.react-flow__edge-path');
    const point = (length) => {
      const p = path.getPointAtLength(length);
      return new DOMPoint(p.x, p.y).matrixTransform(path.getScreenCTM()).y;
    };
    ends[edge.dataset.id] = [point(0), point(path.getTotalLength())];
  }
  const handles = {};
  for (const node of all(document, '.react-flow__node')) {
    for (const h of node.querySelectorAll('.react-flow__handle')) {
      const r = h.getBoundingClientRect();
      const side = h.classList.contains('react-flow__handle-left') ? 'in' : 'out';
      handles[`${node.dataset.id}:${side}:${h.dataset.handleid}`] = r.top + r.height / 2;
    }
  }
  return [ends, handles];
}"""
)


def _detached_edges(page, editor):
    """Return the edges whose ends are not on their handles, by how far off they are."""
    ends, handles = page.evaluate(_EDGE_ENDS)
    off = {}
    for edge in editor._flow.edges:
        if edge["id"] not in ends:
            return {edge["id"]: "not drawn"}
        start, end = ends[edge["id"]]
        source = handles[f"{edge['source']}:out:{edge['sourceHandle']}"]
        target = handles[f"{edge['target']}:in:{edge['targetHandle']}"]
        if abs(start - source) > 1.5 or abs(end - target) > 1.5:
            off[edge["id"]] = (round(start - source, 1), round(end - target, 1))
    return off


def _assert_edges_attached(page, editor):
    def attached():
        return not _detached_edges(page, editor)

    try:
        wait_until(attached, page, timeout=8000)
    except TimeoutError:
        raise AssertionError(f"Edges off their handles: {_detached_edges(page, editor)}") from None


def _wired_editor(**params):
    editor = FlowDash(COMPONENTS, notifications=False, history_coalesce=0, **params)
    src = editor.add_component("Demo/src", instance_id="turbines", position=(40, 40))
    sql = editor.add_component("Demo/sql", instance_id="turbines_by_year", position=(360, 40))
    join = editor.add_component("Demo/join", instance_id="state_join", position=(700, 40))
    kpi = editor.add_component("Demo/kpi", instance_id="total_capacity", position=(700, 360))
    editor.connect(src, "table", sql, "source")
    editor.connect(sql, "data", join, "turbines")
    editor.connect(sql, "data", kpi, "data")
    return editor


def _collapse_and_expand(page, editor, instance_id):
    toggle = _node(page, instance_id).locator('[data-fd-action="toggle_collapse"]')
    toggle.click()
    wait_until(lambda: _card(editor, instance_id).collapsed, page, timeout=8000)
    wait_until(lambda: _node(page, instance_id).bounding_box()["height"] <= 48, page, timeout=8000)
    _assert_edges_attached(page, editor)
    toggle.click()
    wait_until(lambda: not _card(editor, instance_id).collapsed, page, timeout=8000)
    wait_until(lambda: _node(page, instance_id).bounding_box()["height"] > 48, page, timeout=8000)
    _assert_edges_attached(page, editor)


@pytest.mark.parametrize("previews", [False, True])
def test_edges_stay_on_the_handles_of_a_loaded_dashboard(page, previews):
    model = _wired_editor().to_model()
    editor = FlowDash(COMPONENTS, notifications=False, node_previews=previews, mode="wiring")
    editor.load_model(model)
    serve_component(page, editor)
    expect(page.locator(".react-flow__edge")).to_have_count(3)
    _assert_edges_attached(page, editor)

    _collapse_and_expand(page, editor, "turbines_by_year")
    _collapse_and_expand(page, editor, "state_join")


def test_edges_stay_on_the_handles_after_undo(page):
    editor = _wired_editor(node_previews=True)
    serve_component(page, editor)
    expect(page.locator(".react-flow__edge")).to_have_count(3)

    editor.connect("turbines_by_year", "data", "state_join", "population")
    expect(page.locator(".react-flow__edge")).to_have_count(4)
    assert editor.undo()
    expect(page.locator(".react-flow__edge")).to_have_count(3)
    _assert_edges_attached(page, editor)

    _collapse_and_expand(page, editor, "turbines_by_year")


class _RowCount(Viewer):
    rows = param.Integer(default=50)

    @param.output(param.DataFrame)
    @param.depends("rows")
    def table(self):
        return pd.DataFrame({"year": range(2000, 2000 + self.rows), "mw": range(self.rows)})

    def __panel__(self):
        return "rows"


def test_card_shrinks_once_a_shorter_table_settles(page):
    editors, docs = [], []

    def app():
        editor = FlowDash({"Demo/rows": _RowCount}, notifications=False, node_previews=True)
        editor.add_component("Demo/rows", instance_id="rows", position=(40, 40))
        editors.append(editor)
        docs.append(pn.state.curdoc)
        return pn.ui.Page(main=[editor])

    serve_component(page, app)
    editor = editors[0]
    node = _node(page, "rows")
    expect(node.locator("table tr")).to_have_count(1 + 4)
    tall = node.bounding_box()["height"]

    def set_rows(n):
        def update():
            editor._component_instances["rows"].rows = n

        docs[0].add_next_tick_callback(update)

    set_rows(1)
    expect(node).to_contain_text("1 row, 2 columns")
    wait_until(lambda: node.bounding_box()["height"] < tall - 50, page, timeout=8000)
    _assert_aligned(page)

    set_rows(50)
    wait_until(lambda: node.bounding_box()["height"] == pytest.approx(tall, abs=1), page)


@pytest.mark.parametrize("order", ["load_then_edit", "edit_on_load"])
def test_handles_are_styled_when_the_canvas_mounts_after_load(page, order):
    """A dashboard opened in view mode styles the card handles once Dataflow is shown.

    Either the graph is on the page before editing starts, or, as when the app opens
    a dashboard straight into editing, the viewer on the page loads it and enters
    editing before the cards are placed.
    """
    src, join = "turbines", "state_join"

    def populate(editor):
        editor.add_component("Demo/src", instance_id=src, position=(40, 40))
        editor.add_component("Demo/join", instance_id=join, position=(360, 40))
        editor.connect(src, "table", join, "turbines")

    source = FlowDash(COMPONENTS, notifications=False)
    populate(source)
    dashboard = source.to_model()
    editors = []

    def app():
        editor = FlowDash(COMPONENTS, notifications=False, editable=False)
        if order == "load_then_edit":
            populate(editor)
        editors.append(editor)
        return pn.ui.Page(main=[editor])

    serve_component(page, app)
    editor = editors[0]
    # The bridge only comes with editing.
    assert not hasattr(editor, "_card_bridge")
    expect(_node(page, join)).to_have_count(0)

    # Enter editing on the server's event loop, as the Edit button and opening a
    # dashboard do, so the bridge is mounted in the same held patch as anything sent to it.
    (root,) = (models[0] for models in editor._view._models.values())
    doc = root.document

    def edit():
        with set_curdoc(doc), pn.io.hold(doc):
            if order == "load_then_edit":
                editor.param.update(editable=True, mode="wiring")
            else:
                editor._edit_on_load = True
                editor.load_model(dashboard)

    doc.add_next_tick_callback(edit)
    pop_handle = _node(page, join).locator('.react-flow__handle-left[data-handleid="population"]')
    expect(pop_handle).to_have_class(re.compile(r"fd-handle-missing"), timeout=10000)
    opt_handle = _node(page, join).locator('.react-flow__handle-left[data-handleid="opt_a"]')
    expect(opt_handle).to_have_class(re.compile(r"fd-handle-hidden"))

    # Back to the dashboard and to Dataflow again: the remounted canvas is styled too.
    editor.mode = "dashboard"
    expect(_node(page, join)).to_have_count(0)
    editor.mode = "wiring"
    expect(pop_handle).to_have_class(re.compile(r"fd-handle-missing"), timeout=10000)

    # The canvas moves into Split and back: its new views are styled too.
    editor.split = True
    expect(pop_handle).to_have_class(re.compile(r"fd-handle-missing"), timeout=10000)
    editor.split = False
    expect(pop_handle).to_have_class(re.compile(r"fd-handle-missing"), timeout=10000)


def test_handles_of_cards_added_and_rewired_on_the_shown_canvas_are_styled(page):
    """Only the cards that changed are sent to the page, which keeps the others' styles."""
    src, join, added = "turbines", "state_join", "other_join"
    editor = FlowDash(COMPONENTS, notifications=False)
    editor.add_component("Demo/src", instance_id=src, position=(40, 40))
    editor.add_component("Demo/join", instance_id=join, position=(360, 40))
    editor.connect(src, "table", join, "turbines")
    serve_component(page, editor)

    def handle(node, port):
        return _node(page, node).locator(f'.react-flow__handle-left[data-handleid="{port}"]')

    expect(handle(join, "population")).to_have_class(
        re.compile(r"fd-handle-missing"), timeout=10000
    )
    sent = []
    bridge = editor._card_bridge
    send = bridge._send_msg
    bridge._send_msg = lambda msg: (sent.append(msg), send(msg))

    editor.add_component("Demo/join", instance_id=added, position=(360, 400))
    expect(handle(added, "turbines")).to_have_class(
        re.compile(r"fd-handle-missing"), timeout=10000
    )
    assert set(sent[-1]["handles"]) == {added}

    editor.connect(src, "table", added, "turbines")
    expect(handle(added, "turbines")).not_to_have_class(re.compile(r"fd-handle-missing"))
    expect(handle(join, "population")).to_have_class(re.compile(r"fd-handle-missing"))
    expect(handle(join, "opt_a")).to_have_class(re.compile(r"fd-handle-hidden"))
