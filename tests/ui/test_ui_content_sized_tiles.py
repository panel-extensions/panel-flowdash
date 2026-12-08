"""UI tests for tiles the grid sizes to their content, e.g. a KPI's."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import register
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.editor import FlowDash

from .util import center, serve_component, stable_box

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
