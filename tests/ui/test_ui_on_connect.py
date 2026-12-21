"""UI test: an edge drawn on the canvas lets the target adjust its config, and wires a Viewable's param."""

import param
import pytest
from panel.custom import JSComponent
from panel.tests.util import wait_until

from panel_flowdash import FlowDash, MemoryAssetStore
from panel_flowdash.asset_store import AssetItem
from tests._helpers.on_connect import COMPONENTS, Table

from .util import center, serve_component, stable_box

pytest.importorskip("playwright")

pytestmark = pytest.mark.ui


class Badge(JSComponent):
    label = param.String(default="")

    _esm = """
    export function render({ model }) {
      const el = document.createElement("span")
      el.textContent = model.label
      model.on("label", () => { el.textContent = model.label })
      return el
    }
    """


def _drag(page, source, source_port, target, target_port):
    output = page.locator(
        f".react-flow__node[data-id='{source}'] "
        f".react-flow__handle-right[data-handleid='{source_port}']"
    )
    input_handle = page.locator(
        f".react-flow__node[data-id='{target}'] "
        f".react-flow__handle-left[data-handleid='{target_port}']"
    )
    x, y = center(stable_box(output, page))
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 25, y)
    page.mouse.move(*center(input_handle.bounding_box()))
    page.mouse.up()


def _editor(page, items):
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Tables")
    model.items = items
    store.save_asset(model)
    editor = FlowDash(
        components={**COMPONENTS, "T/badge": Badge},
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
        dashboard=model.asset_id,
        mode="wiring",
    )
    serve_component(page, editor)
    return editor


def test_drawing_an_edge_clears_the_tables_ref(page):
    Table.calls = []
    Table.answer = None
    editor = _editor(
        page,
        [
            AssetItem("src", "T/source", x=0, y=0),
            AssetItem("tbl", "T/table", x=320, y=0, config={"ref": "turbines"}),
        ],
    )

    _drag(page, "src", "table", "tbl", "source")

    wait_until(
        lambda: [(e["source"], e["target"]) for e in editor.graph.edges] == [("src", "tbl")]
    )
    wait_until(lambda: editor.to_model().items[1].config.get("ref") == "")
    # The undo entry is recorded just after the config change, so wait for it too.
    wait_until(lambda: editor.can_undo)


def test_drawing_an_edge_into_a_viewables_param_updates_it(page):
    editor = _editor(
        page,
        [
            AssetItem("src", "T/source", x=0, y=0),
            AssetItem("badge", "T/badge", x=320, y=0),
        ],
    )

    _drag(page, "src", "table", "badge", "label")

    wait_until(
        lambda: [(e["source"], e["target"]) for e in editor.graph.edges] == [("src", "badge")]
    )
    wait_until(lambda: editor._component_instances["badge"].label == "orders")
