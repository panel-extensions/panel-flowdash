from panel_flowdash.editor import FlowDash
from tests._helpers.layout import CHART, MAP, ChartView, MapView


def _editor():
    editor = FlowDash(
        {MAP: MapView, CHART: ChartView}, notifications=False, include_builtin_components=False
    )
    ids = [editor.add_component(c) for c in (MAP, CHART)]
    return editor, ids


def _tile(page, editor, instance_id):
    key = next(c for c in editor._inspect_tiles[instance_id].css_classes if "-key-" in c)
    return page.locator(f".{key}")


def _item(page, editor, instance_id):
    """The grid item holding a tile, which TileGrid marks as selected."""
    return page.locator(".muuri-grid-item").filter(has=_tile(page, editor, instance_id))
