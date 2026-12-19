"""UI tests for the inset of the controls row: its items share the tile grid's content edges."""

import panel as pn
import pytest

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# An item that ends a line of the row ends this far inside it, as a widget's outline does.
ITEM_MARGIN = 10


@register(page=False, component=True, title="Chart")
def chart(config):
    return pn.pane.Markdown("chart", sizing_mode="stretch_both")


COMPONENTS = {"Test/chart": chart}


def _serve(page, width, nav_variant="rail", sidebar=False, top=None):
    page.set_viewport_size({"width": width, "height": 900})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Atlas")
    if top is None:
        top = [
            AssetItem(instance_id="kpi", component_id="Widgets/KPI", config={"label": "Cells"}),
            AssetItem(instance_id="sel", component_id="Widgets/Select"),
        ]
    model.items = [
        *top,
        AssetItem(instance_id="c1", component_id="Test/chart"),
        AssetItem(instance_id="c2", component_id="Test/chart"),
    ]
    model.tile_layout = [
        *({"instance_id": item.instance_id, "area": "top"} for item in top),
        {"instance_id": "c1", "width": 50, "height": 300},
        {"instance_id": "c2", "width": 50, "height": 300},
    ]
    if sidebar:
        model.items.append(AssetItem(instance_id="n", component_id="Widgets/Select"))
        model.tile_layout.append({"instance_id": "n", "area": "sidebar"})
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            nav_variant=nav_variant,
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.locator(".flowdash-tile").filter(visible=True).first.wait_for()


def _assert_inset(page):
    kpi = stable_box(page.locator(".fd-controls-bar .fd-kpi"), page)
    row = stable_box(page.locator(".fd-controls-bar"), page)
    outline = stable_box(page.locator(".fd-controls-bar .MuiInputBase-root").first, page)
    tiles = page.locator(".flowdash-tile").filter(visible=True)
    first, last = stable_box(tiles.first, page), stable_box(tiles.last, page)
    container = page.locator(".muuri-grid").filter(visible=True).first
    grid = stable_box(container, page)
    scale = grid["width"] / container.evaluate("el => el.offsetWidth")

    # The KPI has no margin of its own, yet starts where the tiles do, as an input's outline does.
    assert abs(kpi["x"] - first["x"]) <= 1
    if outline["y"] > kpi["y"] + kpi["height"]:
        # A narrow row wraps the select onto a line of its own.
        assert abs(outline["x"] - first["x"]) <= 1
    # The row's content, less a widget's side margin, ends where the tiles do,
    # so an item filling a line of it would too.
    row_end = row["x"] + row["width"] - ITEM_MARGIN * scale
    assert abs(row_end - (last["x"] + last["width"])) <= 1
    # The items start a gutter below the top of the row, as the tiles below the grid's top.
    assert abs((kpi["y"] - row["y"]) - (first["y"] - grid["y"])) <= 1


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("nav_variant", ["rail", "left", "right"])
def test_controls_row_shares_the_tiles_edges(page, nav_variant, width):
    _serve(page, width, nav_variant)
    _assert_inset(page)


def test_controls_row_shares_the_tiles_edges_beside_the_sidebar_and_in_edit_mode(page):
    _serve(page, 1440, sidebar=True)
    expect(page.locator(".fd-controls-panel")).to_be_visible()
    _assert_inset(page)

    _arrange(page)
    _assert_inset(page)


def _arrange(page):
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Done", exact=True).filter(visible=True).wait_for()
    page.get_by_role("button", name="Layout", exact=True).click()
    expect(page.locator(".fd-control-handle").first).to_be_visible()


# The element a pointer at (x, y) reaches, through the shadow roots on the way.
_DEEP_ELEMENT_AT = """([x, y]) => {
  let el = document.elementFromPoint(x, y);
  while (el && el.shadowRoot) {
    const inner = el.shadowRoot.elementFromPoint(x, y);
    if (!inner || inner === el) break;
    el = inner;
  }
  return el ? el.className : null;
}"""


def test_the_drag_handle_of_a_slider_first_in_the_row_is_clear_of_the_nav_rail(page):
    # A slider brings 20 px of margin, which its wrapper takes back with a negative one.
    _serve(page, 1440, top=[AssetItem(instance_id="s", component_id="Widgets/Slider")])
    _arrange(page)
    handle = stable_box(page.locator(".fd-control-handle"), page)
    track = stable_box(page.locator(".fd-controls-bar .MuiSlider-root"), page)

    assert handle["x"] + handle["width"] <= track["x"]
    centre = [handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2]
    assert "fd-control-handle" in page.evaluate(_DEEP_ELEMENT_AT, centre)
