"""UI tests for tiles the grid sizes to their content, e.g. a KPI's."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import register
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.auto_layout import KPI_MAX_WIDTH, TILE_GUTTER
from panel_flowdash.editor import FlowDash
from panel_flowdash.export import export_report

from .util import center, in_session, serve_component, stable_box, stable_boxes

pytest.importorskip("playwright")

pytestmark = pytest.mark.ui

KPI = "Widgets/KPI"
CHART = "Test/chart"


@register(page=False, component=True, title="Chart")
def chart(config):
    return pn.pane.Markdown("chart", sizing_mode="stretch_both")


_ITEMS = """els => els.map(el => ({
    content: el.hasAttribute('data-content-height'),
    height: el.getBoundingClientRect().height,
}))"""


def _items(page):
    return page.locator(".muuri-grid-item").evaluate_all(_ITEMS)


def test_compact_first_row_keeps_the_left_edge_and_all_later_rows(page):
    page.set_viewport_size({"width": 1920, "height": 960})
    editor = FlowDash({CHART: chart}, notifications=False, editable=False)
    widths = [25, 25, 25, 25, 50, 50, 100]
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="KPIs",
            items=[AssetItem(str(i), CHART if i == 5 else KPI) for i in range(len(widths))],
            tile_layout=[
                {"index": i, "width": w, "height": 130, "instance_id": str(i)}
                for i, w in enumerate(widths)
            ],
        )
    )
    serve_component(page, editor)
    tiles = page.locator(".muuri-grid-item .flowdash-tile")
    frames = [tiles.nth(i) for i in range(len(widths))]
    before = stable_boxes(frames, page)
    assert before[0]["width"] > 400
    saved = editor.layout
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", True))
    wait_until(lambda: frames[0].bounding_box()["width"] == KPI_MAX_WIDTH, page=page, timeout=8000)
    after = stable_boxes(frames, page)
    for i in range(4):
        assert after[i]["width"] == KPI_MAX_WIDTH
        expected_x = after[0]["x"] + i * (KPI_MAX_WIDTH + TILE_GUTTER)
        assert after[i]["x"] == pytest.approx(expected_x, abs=1)
    assert after[0]["x"] == pytest.approx(before[0]["x"], abs=1)
    for i in (4, 5, 6):
        assert after[i]["width"] == pytest.approx(before[i]["width"], abs=0.01)
        assert after[i]["x"] == pytest.approx(before[i]["x"], abs=0.01)
    assert editor.layout == saved

    page.set_viewport_size({"width": 1200, "height": 960})
    narrow = stable_boxes(frames, page)
    assert narrow[0]["width"] < KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", False))
    restored = stable_boxes(frames, page)
    for i in range(4):
        assert restored[i]["width"] == pytest.approx(narrow[i]["width"], abs=0.01)
        assert restored[i]["x"] == pytest.approx(narrow[i]["x"], abs=0.01)


def test_mixed_first_row_across_dashboard_report_and_html(page):
    page.set_viewport_size({"width": 1920, "height": 960})
    editor = FlowDash({CHART: chart}, notifications=False, editable=False)
    editor.import_dashboard("""\
flowdash: 1
title: Results
nodes:
  a: {component: Widgets/KPI, position: [0, 0]}
  note: {component: Text/Markdown, config: {text: Last quarter}, position: [300, 0]}
  plot: {component: Test/chart, position: [600, 0]}
  b: {component: Widgets/KPI, config: {label: Later}, position: [0, 200]}
layout:
  tiles:
  - {node: a, width: 30}
  - {node: note, width: 30}
  - {node: plot, width: 40}
  - {node: b, width: 100}
""")
    serve_component(page, editor)
    tiles = page.locator(".muuri-grid-item .flowdash-tile")
    frames = [tiles.nth(i) for i in range(4)]
    before = stable_boxes(frames, page)
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", True))
    wait_until(lambda: frames[0].bounding_box()["width"] == 320, page)
    after = stable_boxes(frames, page)
    assert [box["width"] for box in after[:2]] == [320, 480]
    assert [box["x"] for box in after] == [box["x"] for box in before]
    assert [box["width"] for box in after[2:]] == [box["width"] for box in before[2:]]

    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    row = page.locator(".fd-report-kpis")
    first, note, later = stable_boxes(
        [
            row.locator(".fd-report-kpi"),
            row.locator(".fd-report-text"),
            page.locator(".fd-report-kpi").filter(has_text="Later"),
        ],
        page,
    )
    assert first["width"] == 320
    assert first["x"] == later["x"]
    assert note["x"] == first["x"] + 320 + TILE_GUTTER
    assert note["width"] == 480
    assert later["width"] > 480

    html = export_report(editor, "html").data.decode()
    page.set_content(html)
    first, later = stable_boxes([page.locator(".fd-kpi").nth(i) for i in range(2)], page)
    assert first["width"] == 320
    assert first["x"] == later["x"]
    assert stable_box(page.locator(".fd-compact .fd-text"), page)["width"] == 480
    assert later["width"] > 480


def test_compact_rows_apply_in_view_mode_only(page):
    page.set_viewport_size({"width": 1920, "height": 960})
    editor = FlowDash(notifications=False, editable=False)
    editor.import_dashboard("""\
flowdash: 1
title: Output
settings: {compact_rows: true}
nodes:
  output: {component: Widgets/KPI, position: [0, 0]}
layout:
  tiles:
  - {node: output, width: 100, height: 130}
report:
  blocks:
  - {node: output}
""")
    serve_component(page, editor)
    frame = page.locator(".muuri-grid-item .flowdash-tile")
    assert stable_box(frame, page)["width"] == KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    report_card = page.locator(".fd-report-kpi")
    assert stable_box(report_card, page)["width"] == KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", False))
    wait_until(lambda: report_card.bounding_box()["width"] > KPI_MAX_WIDTH, page, timeout=8000)
    # Changing the app default doesn't record an edit that would also refresh the report.
    in_session(page, editor, lambda: setattr(editor, "compact_rows", True))
    wait_until(lambda: report_card.bounding_box()["width"] == KPI_MAX_WIDTH, page, timeout=8000)
    in_session(page, editor, lambda: setattr(editor, "surface", "workspace"))
    in_session(page, editor, lambda: editor.param.update(editable=True, mode="dashboard"))
    handle = page.locator(".muuri-grid-item .muuri-handle.resize")
    handle.wait_for(state="visible")
    assert stable_box(frame, page)["width"] > KPI_MAX_WIDTH


def test_dragging_a_kpi_tiles_edge_down_leaves_it_at_its_contents_height(page):
    editor = FlowDash({CHART: chart}, notifications=False)
    layout = [
        {"index": 0, "width": 50, "height": 130, "visible": True, "instance_id": "k"},
        {"index": 1, "width": 50, "height": 300, "visible": True, "instance_id": "c"},
    ]
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="KPIs",
            items=[AssetItem(instance_id="k", component_id=KPI), AssetItem("c", CHART)],
            tile_layout=layout,
        )
    )
    editor.mode = "dashboard"
    serve_component(page, editor)

    def drawn():
        items = _items(page)
        return len(items) == 2 and items[0]["content"] and items[1]["height"] == 300

    wait_until(drawn, page=page, timeout=10000)
    kpi_height = _items(page)[0]["height"]

    handle = page.locator(".muuri-grid-item .muuri-handle.resize").first
    x, y = center(stable_box(handle, page))
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 11):
        page.mouse.move(x, y + 20 * step)
    page.mouse.up()

    # The browser and the server agree: the KPI is drawn at its content's height again,
    # the chart beside it keeps its own, and the stored heights are unchanged.
    wait_until(
        lambda: [i["height"] for i in _items(page)] == [kpi_height, 300], page=page, timeout=8000
    )
    assert _items(page)[0]["content"]
    assert [e["height"] for e in editor._tile_grid.layout] == [None, 300]
    assert [e["height"] for e in editor.to_model().tile_layout] == [130, 300]
