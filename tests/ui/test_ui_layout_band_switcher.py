"""UI tests for arranging the tiles for one screen size with the Layout tab's band switcher."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_layout import update_tile
from tests.test_ui_layout_tab import CHART, MAP, ChartView, MapView

from .util import center, serve_component, stable_box, stable_boxes

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _editor():
    editor = FlowDash(
        {MAP: MapView, CHART: ChartView}, notifications=False, include_builtin_components=False
    )
    ids = [editor.add_component(c) for c in (MAP, CHART)]
    for instance_id in ids:
        update_tile(editor, instance_id, width=50.0, height=300)
    editor.dirty = False
    return editor, ids


def _open_layout(page, editor):
    page.set_viewport_size({"width": 1600, "height": 1000})
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    expect(page.locator(".muuri-grid-item")).to_have_count(2)


def _band_button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def _tile(page, editor, instance_id):
    key = next(c for c in editor._inspect_tiles[instance_id].css_classes if "-key-" in c)
    return page.locator(".muuri-grid-item").filter(has=page.locator(f".{key}"))


def _swap(page, first, second):
    x, y = center(stable_box(first.locator(".muuri-handle.drag"), page))
    target = stable_box(second, page)
    # Level with the handle, so the dragged tile stays inside the grid, which Muuri needs to sort it.
    tx, ty = target["x"] + target["width"] * 0.75, y
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 21):
        page.mouse.move(x + (tx - x) * step / 20, y + (ty - y) * step / 20)
    page.mouse.up()


def _order(layout):
    return [entry.get("index") for entry in layout]


def test_band_switcher_replaces_the_chip_toolbar(page):
    editor, _ids = _editor()
    _open_layout(page, editor)

    expect(page.get_by_text("Arrange for")).to_be_visible()
    for name in ("Desktop", "Tablet", "Phone"):
        expect(_band_button(page, name)).to_be_visible()
    expect(page.locator(".muuri-breakpoint-toolbar")).to_be_hidden()
    assert editor._tile_grid.preview_band == "md"
    _band_button(page, "Desktop").hover()
    expect(
        page.get_by_text("Tablet and Phone follow the Desktop layout automatically.")
    ).to_be_visible()


def test_switch_bands_with_a_tile_selected_and_the_inspector_hidden(page):
    editor, ids = _editor()
    editor._tile_grid.responsive_layouts = {
        "xs": [{"index": i, "width": 100, "height": 300, "visible": True} for i in range(2)]
    }
    _open_layout(page, editor)
    first, second = (_tile(page, editor, i) for i in ids)
    phone = _band_button(page, "Phone")
    expect(phone).to_be_visible()
    first.click(position={"x": 40, "y": 60})
    tile_tab = page.get_by_role("tab", name="Tile", selected=True)
    expect(tile_tab).to_be_visible()
    expect(phone).to_be_visible()

    page.get_by_role("button", name="Hide inspector").click()
    expect(tile_tab).to_be_hidden()
    expect(phone).to_be_visible()
    phone.press("Enter")
    expect(phone).to_have_attribute("aria-pressed", "true")
    top = stable_box(first, page)
    wait_until(lambda: second.bounding_box()["y"] >= top["y"] + top["height"], page)
    _band_button(page, "Desktop").click()
    wait_until(lambda: abs(second.bounding_box()["y"] - first.bounding_box()["y"]) < 1, page)


def test_edits_under_tablet_go_to_its_own_layout(page):
    editor, ids = _editor()
    _open_layout(page, editor)
    base = [dict(entry) for entry in editor._tile_grid.layout]

    _band_button(page, "Tablet").click()
    wait_until(lambda: editor._tile_grid.preview_band == "sm", page, timeout=8000)
    # The grid previews the band at a tablet's width.
    wait_until(
        lambda: page.locator(".muuri-grid").evaluate("el => el.clientWidth") <= 1200,
        page,
        timeout=8000,
    )
    _swap(page, *(_tile(page, editor, i) for i in ids))

    wait_until(lambda: "sm" in editor._tile_grid.responsive_layouts, page, timeout=8000)
    assert editor._tile_grid.layout == base
    assert editor._tile_grid.reference_width is None
    wait_until(lambda: editor.dirty, page, timeout=8000)
    _band_button(page, "Tablet").hover()
    expect(page.get_by_text("Tablet is arranged separately.")).to_be_visible()
    reset = page.get_by_role("button", name="Reset to automatic")
    expect(reset).to_be_visible()

    _band_button(page, "Desktop").click()
    wait_until(lambda: editor._tile_grid.preview_band == "md", page, timeout=8000)
    expect(reset).to_be_hidden()
    assert editor._tile_grid.layout == base

    _band_button(page, "Tablet").click()
    reset.click()
    wait_until(lambda: editor._tile_grid.responsive_layouts == {}, page, timeout=8000)
    _band_button(page, "Tablet").hover()
    expect(
        page.get_by_text("Tablet and Phone follow the Desktop layout automatically.")
    ).to_be_visible()


@pytest.mark.parametrize(("band", "width"), [("Desktop", 1200), ("Tablet", 768), ("Phone", 360)])
def test_split_keeps_the_layout_at_the_band_minimum(page, band, width):
    editor, ids = _editor()
    _open_layout(page, editor)
    _band_button(page, band).click()
    grid = page.locator(".muuri-grid")
    first, second = (_tile(page, editor, i) for i in ids)
    wait_until(lambda: grid.evaluate("el => el.clientWidth") == width, page)
    outer = grid.evaluate("el => el.offsetWidth")
    assert outer == width + editor._tile_grid.gap
    assert stable_box(grid, page)["width"] == pytest.approx(outer)
    original = stable_boxes([first, second], page)
    _band_button(page, "Show the dataflow beside").click()
    expect(page.locator(".gutter")).to_be_visible()
    first.click()
    expect(page.get_by_role("tab", name="Tile", selected=True)).to_be_visible()
    header = page.locator(".fd-layout-frame .fd-arrange-for")
    expect(header.get_by_role("button", name=band)).to_have_attribute("aria-pressed", "true")
    if band == "Phone":
        assert stable_box(grid, page)["width"] == outer
        page.set_viewport_size({"width": 1100, "height": 1000})
    box, *tiles = stable_boxes([grid, first, second], page)
    scale = box["width"] / outer
    assert 0 < scale < 1
    expect(header.get_by_text(f"{width}px · {round(scale * 100)}%")).to_be_visible()
    assert grid.evaluate("el => el.clientWidth") == width
    for after, before in zip(tiles, original, strict=True):
        for dim in ("width", "height"):
            assert after[dim] == pytest.approx(before[dim] * scale, abs=1)
        for dim in ("x", "y"):
            delta = after[dim] - tiles[0][dim]
            assert delta == pytest.approx((before[dim] - original[0][dim]) * scale, abs=1)


def test_clearing_the_width_restores_the_grid_while_the_picker_stays_mounted(page):
    editor, _ids = _editor()
    panel = editor._layout_panel
    clear = pn.widgets.Button(label="Clear width")
    clear.on_click(lambda _: panel.scale.param.update(screen_width=None))
    panel.arrange_section.append(clear)
    _open_layout(page, editor)
    _band_button(page, "Show the dataflow beside").click()
    label = page.locator(".fd-layout-scale")
    expect(label).to_contain_text("1200px")
    grid = page.locator(".muuri-grid")
    assert stable_box(grid, page)["width"] < grid.evaluate("el => el.offsetWidth")

    _band_button(page, "Clear width").click()
    expect(label).to_have_text("")
    expect(grid).to_have_css("transform", "none")
    assert not grid.evaluate("el => Object.hasOwn(el, 'getBoundingClientRect')")
    _band_button(page, "Tablet").click()
    expect(label).to_contain_text("768px")
    assert stable_box(grid, page)["width"] < grid.evaluate("el => el.offsetWidth")


def test_resizing_a_new_tile_in_scaled_split(page):
    """Three screen pixels clear the grid's four-pixel height threshold only after scaling."""
    editor, ids = _editor()
    _open_layout(page, editor)
    _band_button(page, "Show the dataflow beside").click()
    expect(page.get_by_text("Editing Desktop")).to_be_visible()
    page.locator(".MuiListItemText-primary").get_by_text("Chart", exact=True).click()
    expect(page.locator(".muuri-grid-item")).to_have_count(3)
    grid = editor._tile_grid
    (added,) = set(editor._grid_ids) - set(ids)
    tile = _tile(page, editor, added)
    handle = tile.locator(".muuri-handle.resize")
    box, grip = stable_boxes([tile, handle], page)
    height = tile.evaluate("el => el.offsetHeight")
    scale = box["height"] / height
    assert 3 / scale > 4
    assert tile.evaluate("el => el.hasAttribute('data-content-height')")
    x, y = center(grip)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 3, steps=3)
    page.mouse.up()
    expected = pytest.approx(height + 3 / scale, abs=2)
    wait_until(lambda: len(grid.layout) == 3 and grid.layout[2].get("height") == expected, page)
    assert stable_box(tile, page)["height"] == pytest.approx(box["height"] + 3, abs=1)
    assert not tile.evaluate("el => el.hasAttribute('data-content-height')")
    assert grid.reference_width == 1200
    assert not grid.responsive_layouts


def test_closing_a_scaled_tile_only_hides_it_in_the_selected_band(page):
    editor, ids = _editor()
    _open_layout(page, editor)
    _band_button(page, "Show the dataflow beside").click()
    expect(page.get_by_text("Editing Desktop")).to_be_visible()
    _band_button(page, "Tablet").click()
    tile = _tile(page, editor, ids[1])
    expect(page.get_by_text("Editing Tablet")).to_be_visible()
    expect(page.locator(".fd-layout-scale")).to_contain_text("768px")
    tile.hover()
    tile.locator(".muuri-handle.close").click()
    expect(tile).to_be_hidden()
    _band_button(page, "Desktop").click()
    expect(tile).to_be_visible()
    _band_button(page, "Tablet").click()
    expect(tile).to_be_hidden()
    page.get_by_role("button", name="Reset to automatic").click()
    expect(tile).to_be_visible()


def test_drag_and_resize_in_split_edit_the_band_picked_in_layout(page):
    """Even in a phone-width pane, both gestures edit Tablet, not Phone or Desktop."""
    editor, ids = _editor()
    _open_layout(page, editor)
    grid = editor._tile_grid
    base = [dict(entry) for entry in grid.layout]
    _band_button(page, "Tablet").click()
    wait_until(lambda: grid.preview_band == "sm", page)
    split = _band_button(page, "Show the dataflow beside")
    split.click()
    expect(page.locator(".gutter")).to_be_visible()
    assert stable_box(page.locator(".muuri-grid"), page)["width"] < 768
    expect(page.get_by_text("Editing Tablet")).to_be_visible()
    first, second = (_tile(page, editor, i) for i in ids)
    _swap(page, first, second)
    wait_until(lambda: _order(grid.responsive_layouts.get("sm", [])) == [1, 0], page)
    expect(page.get_by_role("tab", name="Tile", selected=True)).to_be_visible()
    expect(page.get_by_text("Editing Tablet")).to_be_visible()
    expect(_band_button(page, "Tablet")).to_have_attribute("aria-pressed", "true")
    expect(
        page.get_by_text("Width and height set here apply to the Desktop layout.")
    ).to_be_visible()

    x, y = center(stable_box(second.locator(".muuri-handle.resize"), page))
    page.mouse.move(x, y)
    page.mouse.down()
    scale = second.bounding_box()["height"] / 300
    page.mouse.move(x + 64 * scale, y + 100 * scale, steps=15)
    page.mouse.up()
    wait_until(
        lambda: grid.responsive_layouts["sm"][1]["height"] == pytest.approx(400, abs=2), page
    )
    assert grid.responsive_layouts["sm"][1]["width"] == pytest.approx(7 / 12 * 100, abs=1)
    assert grid.layout == base
    assert grid.reference_width is None
    assert set(grid.responsive_layouts) == {"sm"}
    split.click()
    expect(page.locator(".gutter")).to_have_count(0)
    assert grid.preview_band == "sm"
    assert _order(grid.responsive_layouts["sm"]) == [1, 0]


@pytest.mark.parametrize("reopen", [False, True], ids=["toggle-preview", "reopen-split"])
def test_leaving_split_preview_restores_dragging(page, reopen):
    """The grid needs working drag handlers, not just visible handles."""
    editor, ids = _editor()
    _open_layout(page, editor)
    split = _band_button(page, "Show the dataflow beside")
    split.click()
    preview = page.get_by_role("button", name="Preview the dashboard")
    preview.click()
    expect(page.get_by_text("Pane width")).to_be_visible()
    expect(_band_button(page, "Desktop")).to_be_hidden()
    if reopen:
        split.click()
        expect(page.locator(".gutter")).to_have_count(0)
        split.click()
    else:
        preview.click()
    expect(page.get_by_text("Editing Desktop")).to_be_visible()
    expect(_band_button(page, "Desktop")).to_be_visible()
    _swap(page, *(_tile(page, editor, i) for i in ids))
    wait_until(lambda: _order(editor._tile_grid.layout) == [1, 0], page, timeout=8000)
    assert editor._tile_grid.reference_width >= 1200
    assert editor._tile_grid.responsive_layouts == {}


def test_edits_under_desktop_go_to_the_main_layout(page):
    editor, ids = _editor()
    _open_layout(page, editor)
    before = _order(editor._tile_grid.layout)

    _swap(page, *(_tile(page, editor, i) for i in ids))

    wait_until(lambda: _order(editor._tile_grid.layout) != before, page, timeout=8000)
    assert editor._tile_grid.responsive_layouts == {}
    assert editor._tile_grid.reference_width >= 1200


_GRID_FRAME = """grid => {
  const probe = document.createElement("div");
  grid.parentElement.appendChild(probe);
  const color = name => {
    probe.style.color = `var(${name})`;
    return getComputedStyle(probe).color;
  };
  const colors = {primary: color("--mui-palette-primary-main"), divider: color("--mui-palette-divider")};
  probe.remove();
  const style = getComputedStyle(grid);
  return {outline: style.outlineStyle, shadow: style.boxShadow, ...colors};
}"""


def test_only_a_screen_narrower_than_the_pane_shows_its_edges(page):
    editor, _ids = _editor()
    _open_layout(page, editor)
    grid = page.locator(".muuri-grid")

    # Desktop fills the narrow pane: nothing outlines the dashboard.
    page.set_viewport_size({"width": 1100, "height": 1000})
    wait_until(lambda: grid.evaluate(_GRID_FRAME)["shadow"] == "none", page)
    frame = grid.evaluate(_GRID_FRAME)
    assert frame["outline"] == "none"
    assert frame["shadow"] == "none"

    # A phone is narrower than the pane: a divider-coloured line marks each side.
    _band_button(page, "Phone").click()
    wait_until(lambda: editor._tile_grid.preview_band == "xs", page, timeout=8000)
    wait_until(lambda: grid.evaluate(_GRID_FRAME)["shadow"] != "none", page, timeout=8000)
    frame = grid.evaluate(_GRID_FRAME)
    assert frame["outline"] == "none"
    assert frame["divider"] in frame["shadow"]
    assert frame["primary"] not in frame["shadow"]

    # In a pane narrower than a phone the screen fills it, so there are no edges to mark.
    _band_button(page, "Show the dataflow beside").click()
    expect(page.locator(".gutter")).to_be_visible()
    wait_until(lambda: grid.evaluate(_GRID_FRAME)["shadow"] == "none", page, timeout=8000)
    assert editor._tile_grid.preview_band == "xs"

    # Widen the pane again. Only the phone has room for the screen edges.
    _band_button(page, "Show the dataflow beside").click()
    expect(page.locator(".gutter")).to_be_hidden()
    wait_until(lambda: grid.evaluate(_GRID_FRAME)["shadow"] != "none", page, timeout=8000)
    _band_button(page, "Desktop").click()
    wait_until(lambda: grid.evaluate(_GRID_FRAME)["shadow"] == "none", page, timeout=8000)
    assert grid.evaluate(_GRID_FRAME)["outline"] == "none"
