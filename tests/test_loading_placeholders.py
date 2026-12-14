"""The placeholders a dashboard or report shows while it loads, and their replacement by its views."""

import panel as pn
import panel_material_ui as pmui
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetItem, AssetModel
from panel_flowdash.ui.states import (
    ASSET_LOADING_CLASS,
    asset_skeleton,
    is_view_loading,
    render_in_turn,
    view_loading,
)


def _model(**fields):
    return AssetModel(asset_id="d", user_id="u", title="Plant", **fields)


def _tiles(skeleton):
    grid = next(o for o in skeleton.objects if isinstance(o, pn.FlexBox))
    return [(tile.styles["flex"], tile.height) for tile in grid.objects]


def test_a_dashboard_skeleton_has_the_saved_tiles_at_their_saved_sizes():
    model = _model(
        items=[AssetItem(iid, "c") for iid in "abcde"],
        tile_layout=[
            {"instance_id": "a", "index": 0, "area": "top"},
            {"instance_id": "b", "index": 2, "width": 40, "height": 640},
            {"instance_id": "c", "index": 1, "width": 60, "height": 440},
            {"instance_id": "d", "index": 3, "visible": False},
            {"instance_id": "e", "index": 4},
        ],
    )
    skeleton = asset_skeleton(model)

    assert ASSET_LOADING_CLASS in skeleton.css_classes
    assert _tiles(skeleton) == [
        ("1 1 calc(60% - 16px)", 440),
        ("1 1 calc(40% - 16px)", 640),
        ("1 1 calc(50% - 16px)", 320),
    ]
    # The control in the top area has a bar of its own above the tiles.
    assert isinstance(skeleton.objects[1], pn.Row) and len(skeleton.objects[1]) == 1


def test_a_dashboard_without_a_saved_layout_shows_a_tile_per_item_up_to_four():
    assert len(_tiles(asset_skeleton(_model(items=[AssetItem("a", "c")])))) == 1
    items = [AssetItem(str(i), "c") for i in range(9)]
    assert len(_tiles(asset_skeleton(_model(items=items)))) == 4


def test_a_report_skeleton_follows_its_blocks():
    model = _model(
        kind=REPORT_KIND,
        report={
            "title": "Review",
            "blocks": [{"heading": "Summary"}, {"text": "..."}, {"node": "x", "height": 360}],
        },
    )
    column = asset_skeleton(model).objects[0]
    # The title, then one placeholder per block.
    heading, text, node = column.objects[1:]
    assert isinstance(heading, pmui.Skeleton) and heading.height == 22
    assert len(text.objects) == 3
    assert node.height == 360


def test_a_view_placeholder_is_recognised():
    assert is_view_loading(view_loading())
    assert not is_view_loading(pn.pane.Markdown("view"))


class _SessionDoc(Document):
    """A served session's document as far as `render_in_turn` uses it."""

    session_context = object()

    def __init__(self):
        super().__init__()
        self.ticks = []

    def add_next_tick_callback(self, callback):
        self.ticks.append(callback)

    def tick(self):
        callback = self.ticks.pop(0)
        callback()


def test_views_replace_their_placeholders_one_per_tick():
    doc, done = _SessionDoc(), []

    def swap(name, rendered=True):
        def run():
            done.append(name)
            return rendered

        return run

    with set_curdoc(doc):
        render_in_turn([swap("a"), swap("gone", rendered=False), swap("b"), swap("c")])
    assert done == []

    doc.tick()
    assert done == ["a"]
    # A swap with nothing left to replace takes no tick of its own.
    doc.tick()
    assert done == ["a", "gone", "b"]
    doc.tick()
    assert done == ["a", "gone", "b", "c"]
    assert doc.ticks == []


def test_each_view_replaces_its_placeholder_in_one_message():
    # A swap changes the placeholder and the tile around it, which would
    # otherwise reach the browser one change at a time.
    doc, held = _SessionDoc(), []

    def swap():
        held.append(bool(doc.callbacks.hold_value))
        return True

    with set_curdoc(doc):
        render_in_turn([swap, swap])
    doc.tick()
    doc.tick()
    assert held == [True, True]


def test_outside_a_session_views_replace_their_placeholders_at_once():
    done = []
    render_in_turn([lambda: done.append("a"), lambda: done.append("b")])
    assert done == ["a", "b"]


def test_a_chat_skeleton_is_a_reading_column_of_answers():
    column = asset_skeleton(_model(kind=CHAT_KIND)).objects[0]
    assert len(column.objects) == 4
