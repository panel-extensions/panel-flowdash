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


def _assert_compact_lines(boxes, left, width, tile_width):
    columns = int((width + TILE_GUTTER) // (tile_width + TILE_GUTTER))
    full, first = divmod(len(boxes), columns)
    counts = ([first] if first else []) + [columns] * full
    step = (width - tile_width) / (columns - 1) if columns > 1 else 0
    top = -1
    start = 0
    for count in counts:
        line = boxes[start : start + count]
        assert line[0]["y"] > top
        top = line[0]["y"]
        for i, box in enumerate(line):
            assert box["y"] == pytest.approx(top, abs=1)
            assert box["x"] == pytest.approx(left + i * step, abs=1)
            assert box["width"] == pytest.approx(tile_width, abs=1)
        start += count
    assert start == len(boxes)


def test_compact_groups_restart_after_a_mixed_row_in_dashboard_report_and_html(page):
    page.set_viewport_size({"width": 1920, "height": 1200})
    editor = FlowDash({CHART: chart}, notifications=False, editable=False)
    widths = [25] * 7 + [50, 50] + [25] * 4
    labels = [f"Metric {i:02}" for i in range(len(widths))]
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="KPIs",
            items=[
                AssetItem(f"tile{i}", KPI, config={"label": label})
                if i != 8
                else AssetItem("tile8", CHART)
                for i, label in enumerate(labels)
            ],
            tile_layout=[
                {"index": i, "width": w, "height": 130, "instance_id": f"tile{i}"}
                for i, w in enumerate(widths)
            ],
        )
    )
    serve_component(page, editor)
    tiles = page.locator(".muuri-grid-item .flowdash-tile")
    frames = [tiles.nth(i) for i in range(len(widths))]
    before = stable_boxes(frames, page)
    saved = editor.layout
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", True))
    wait_until(lambda: frames[0].bounding_box()["width"] <= KPI_MAX_WIDTH, page)
    after = stable_boxes(frames, page)
    left, width = before[0]["x"], before[7]["width"] * 2 + TILE_GUTTER
    # The KPI's 150 px minimum is wider than its short label and value.
    _assert_compact_lines(after[:7], left, width, 150)
    _assert_compact_lines(after[9:], left, width, 150)
    for i in (7, 8):
        assert after[i]["width"] == pytest.approx(before[i]["width"], abs=0.5)
        assert after[i]["x"] == pytest.approx(before[i]["x"], abs=0.5)
        assert after[6]["y"] < after[i]["y"] < after[9]["y"]
    assert editor.layout == saved
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", False))
    for restored, original in zip(stable_boxes(frames, page), before, strict=True):
        assert restored == pytest.approx(original, abs=0.1)

    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", True))
    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    for selector in (".fd-report-kpi", ".fd-kpi"):
        cards = [
            page.locator(selector).filter(has_text=label)
            for i, label in enumerate(labels)
            if i != 8
        ]
        boxes = stable_boxes(cards, page)
        left, width = boxes[7]["x"], boxes[7]["width"]
        assert width > 800
        # The live report measures each card; HTML uses the declared KPI width.
        tile_width = boxes[0]["width"] if selector == ".fd-report-kpi" else 280
        assert 150 <= tile_width <= 280
        _assert_compact_lines(boxes[:7], left, width, tile_width)
        _assert_compact_lines(boxes[8:], left, width, tile_width)
        if selector == ".fd-report-kpi":
            page.set_content(export_report(editor, "html").data.decode())

    page.set_viewport_size({"width": 640, "height": 1000})
    boxes = stable_boxes(cards[:8], page)
    _assert_compact_lines(boxes[:7], boxes[7]["x"], boxes[7]["width"], 280)


@pytest.mark.parametrize("surface", ["workspace", "report"])
@pytest.mark.parametrize(
    "note", ["Preliminary", "Preliminary results for the current financial quarter"]
)
def test_compact_rows_measure_the_widest_view_without_a_layout_cap(page, surface, note):
    @register(page=False, component=True, title="Reading", tags=["indicator"])
    def fixed(config):
        return pn.pane.Markdown("42", width=210, margin=0)

    page.set_viewport_size({"width": 1320, "height": 1200})
    editor = FlowDash(
        {"Test/Reading": fixed}, notifications=False, editable=False, compact_rows=True
    )
    items = [
        AssetItem("a", KPI),
        AssetItem("b", "Text/Markdown", config={"text": "This quarter"}),
        AssetItem("c", "Test/Reading"),
        AssetItem("d", "Text/Notes", config={"text": note}),
        *(AssetItem(i, KPI) for i in "efg"),
    ]
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Results",
            items=items,
            tile_layout=[
                {"instance_id": item.instance_id, "width": 100, "height": 110} for item in items
            ],
        )
    )
    editor.surface = surface
    serve_component(page, editor)
    grid = page.locator(".muuri-grid.muuri-compact")
    tiles = grid.locator(".muuri-grid-item")
    boxes = stable_boxes([tiles.nth(i) for i in range(7)], page)
    if note == "Preliminary":
        assert 210 <= boxes[0]["width"] < 260
    else:
        assert 300 < boxes[0]["width"] < 500
    bounds = grid.bounding_box()
    _assert_compact_lines(
        boxes, bounds["x"] + TILE_GUTTER, bounds["width"] - 2 * TILE_GUTTER, boxes[0]["width"]
    )
    assert page.get_by_text("This quarter", exact=True).first.is_visible()
    assert page.get_by_text(note, exact=True).first.is_visible()


def test_static_html_keeps_a_long_note_below_compact_kpis(page):
    editor = FlowDash(notifications=False, compact_rows=True)
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="Results",
            items=[
                AssetItem("a", KPI),
                AssetItem("b", KPI),
                AssetItem("note", "Text/Notes", config={"text": "Revenue grew in Europe. " * 20}),
            ],
            tile_layout=[
                {"instance_id": "a", "width": 50},
                {"instance_id": "b", "width": 50},
                {"instance_id": "note", "width": 100},
            ],
        )
    )
    page.set_viewport_size({"width": 1280, "height": 960})
    page.set_content(export_report(editor, "html").data.decode())
    cards = page.locator(".fd-compact .fd-kpi")
    first, second, note = stable_boxes([cards.first, cards.last, page.locator(".fd-text")], page)
    assert first["x"] < second["x"]
    assert first["y"] == pytest.approx(second["y"], abs=0.5)
    assert note["y"] >= second["y"] + second["height"]
    row = page.locator(".fd-compact").bounding_box()
    assert note["width"] == pytest.approx(row["width"], abs=0.5)


def test_narrow_rows_keep_their_saved_columns(page):
    page.set_viewport_size({"width": 1200, "height": 960})
    editor = FlowDash(notifications=False, editable=False)
    editor.load_model(
        AssetModel(
            asset_id="d1",
            user_id="alice",
            title="KPIs",
            items=[AssetItem(str(i), KPI) for i in range(4)],
            tile_layout=[
                {"index": i, "width": 25, "max_width": 320, "instance_id": str(i)}
                for i in range(4)
            ],
        )
    )
    serve_component(page, editor)
    frames = [page.locator(".muuri-grid-item .flowdash-tile").nth(i) for i in range(4)]
    before = stable_boxes(frames, page)
    assert before[0]["width"] < KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", True))
    assert stable_boxes(frames, page) == before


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
    assert 0 < stable_box(frame, page)["width"] <= KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    report_card = page.locator(".fd-report-kpi")
    compact_width = stable_box(report_card, page)["width"]
    assert 0 < compact_width <= KPI_MAX_WIDTH
    in_session(page, editor, lambda: setattr(editor.settings, "compact_rows", False))
    wait_until(
        lambda: (box := report_card.bounding_box()) is not None and box["width"] > KPI_MAX_WIDTH,
        page,
        timeout=8000,
    )
    # Changing the app default doesn't record an edit that would also refresh the report.
    in_session(page, editor, lambda: setattr(editor, "compact_rows", True))
    wait_until(
        lambda: (
            (box := report_card.bounding_box()) is not None
            and box["width"] == pytest.approx(compact_width, abs=0.5)
        ),
        page,
        timeout=8000,
    )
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
