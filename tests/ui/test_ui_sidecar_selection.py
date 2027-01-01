"""UI tests: one selection and one sidecar across the tabs, its tabs, and Escape closing one thing at a time."""

import json
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetEdge
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.split_view import STORAGE_KEY
from tests._helpers.code_panel import COMPONENTS as CODE_COMPONENTS, make_editor
from tests._helpers.ui.editor_split_mode import _editor, _item
from tests._helpers.ui.shell import _store_with

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# Switching tabs moves the canvas into a new pane, so a click can reach Bokeh as a
# model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Wide enough that the Split tab keeps the inspector open.
WIDE = {"width": 1700, "height": 900}
TIMEOUT = 10000


def _node(page, instance_id):
    return page.locator(f".react-flow__node[data-id='{instance_id}']")


def _shows_node(page, editor, instance_id):
    wait_until(
        lambda: (editor._flow.selection or {}).get("nodes") == [instance_id],
        page,
        timeout=TIMEOUT,
    )
    wait_until(lambda: editor._inspector._shown == ("node", instance_id), page, timeout=TIMEOUT)
    # Python has shown the node; the browser then renders the whole inspector for it.
    expect(page.locator(".fd-inspector-header")).to_be_visible(timeout=TIMEOUT)
    expect(_node(page, instance_id)).to_have_class(re.compile(r"\bselected\b"), timeout=TIMEOUT)


def test_the_inspector_keeps_the_selection_across_tab_switches(page):
    editor, (map_id, chart_id) = _editor()
    page.set_viewport_size(WIDE)
    serve_component(page, editor)
    _node(page, map_id).click()
    _shows_node(page, editor, map_id)

    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=TIMEOUT)
    expect(page.locator(".gutter")).to_be_visible()
    _shows_node(page, editor, map_id)
    expect(_item(page, editor, map_id)).to_have_class(re.compile("muuri-selected"))

    sidecar_x = page.locator(".fd-sidecar").bounding_box()["x"]

    # Layout shows no canvas, and the selection is kept on its grid and in the sidecar,
    # which stays where it was.
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor.mode == "dashboard" and not editor.split, page, timeout=TIMEOUT)
    expect(_item(page, editor, map_id)).to_have_class(re.compile("muuri-selected"))
    page.wait_for_timeout(500)
    assert editor._flow.selection["nodes"] == [map_id]
    wait_until(lambda: editor._inspector._shown == ("node", map_id), page, timeout=TIMEOUT)
    assert abs(page.locator(".fd-sidecar").bounding_box()["x"] - sidecar_x) <= 1

    # A tile clicked in Layout selects its node and shows the tile's options.
    _item(page, editor, chart_id).click(position={"x": 40, "y": 60})
    wait_until(lambda: editor._flow.selection["nodes"] == [chart_id], page, timeout=TIMEOUT)
    wait_until(lambda: editor._inspector._shown == ("node", chart_id), page, timeout=TIMEOUT)
    expect(page.get_by_role("tab", name="Tile", selected=True)).to_be_visible(timeout=TIMEOUT)
    expect(page.get_by_role("combobox", name="Width")).to_be_visible()

    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)
    _shows_node(page, editor, chart_id)
    _node(page, map_id).click()
    _shows_node(page, editor, map_id)

    # The canvas still reports the selection as it changes.
    _node(page, chart_id).click()
    _shows_node(page, editor, chart_id)
    page.locator(".react-flow__pane").click(position={"x": 20, "y": 20})
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=TIMEOUT)
    wait_until(lambda: editor._inspector._shown is None, page, timeout=TIMEOUT)


def test_a_deselect_right_after_a_tab_switch_clears_the_selection(page):
    page.set_viewport_size(WIDE)
    apps = []
    _serve_code_app(page, apps)
    editor = apps[0]._editor
    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)
    _node(page, "q").click()
    _shows_node(page, editor, "q")

    # Well under the 3 s a stale canvas view would hold on to its selection.
    # The clicks wait for the canvas in its new place: a click on the outgoing canvas,
    # still shown until the page renders the new tab, is not reported.
    quick = 1500
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=TIMEOUT)
    expect(page.locator(".gutter")).to_be_visible(timeout=TIMEOUT)
    expect(_node(page, "q")).to_have_class(re.compile(r"\bselected\b"), timeout=TIMEOUT)
    page.locator(".react-flow__pane").click(position={"x": 20, "y": 20})
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=quick)
    wait_until(lambda: editor._inspector._shown is None, page, timeout=quick)

    _node(page, "q").click()
    _shows_node(page, editor, "q")
    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)
    expect(page.locator(".gutter")).to_have_count(0, timeout=TIMEOUT)
    expect(_node(page, "q")).to_have_class(re.compile(r"\bselected\b"), timeout=TIMEOUT)
    page.keyboard.press("Escape")
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=quick)
    expect(_node(page, "q")).not_to_have_class(re.compile(r"\bselected\b"), timeout=quick)
    _still_editing(page, editor)


def test_the_inspector_keeps_the_selection_and_dock_across_views(page):
    editor, query = make_editor()
    page.set_viewport_size({"width": 1900, "height": 900})
    serve_component(page, editor)
    _node(page, query).click()
    page.locator(".fd-edit-spec").first.click(timeout=TIMEOUT)
    expect(page.locator(".fd-code-panel")).to_be_visible(timeout=TIMEOUT)
    _shows_node(page, editor, query)

    page.get_by_role("button", name="Dock at bottom").click()
    handle = page.get_by_role("separator", name="Resize the bottom panel")
    expect(handle).to_be_visible(timeout=TIMEOUT)
    expect(page.locator(".fd-spec-tab .fd-code-panel")).to_be_visible(timeout=TIMEOUT)
    _shows_node(page, editor, query)

    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    expect(handle).to_be_visible()
    expect(page.get_by_role("tab", selected=True)).to_have_text("Spec")
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=TIMEOUT)
    expect(handle).to_be_visible()
    expect(page.get_by_role("tab", selected=True)).to_have_text("Spec")
    assert editor._inspector._shown == ("node", query)
    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)
    _shows_node(page, editor, query)

    expect(handle).to_be_visible()
    page.get_by_role("button", name="Dock on right").click()
    expect(page.get_by_role("separator", name="Resize the side panel")).to_be_visible(
        timeout=TIMEOUT
    )
    _shows_node(page, editor, query)


def _serve_code_app(page, apps):
    store, (dash,) = _store_with("Plant")
    model = store._load_any(dash)
    model.items = [
        AssetItem(instance_id="src", component_id="D/turbines", x=0, y=0),
        AssetItem(instance_id="q", component_id="D/query", x=0, y=4),
    ]
    model.edges = [AssetEdge("src", "data", "q", "data")]
    store.save_asset(model)

    def factory():
        app = FlowDashApp(
            registry=normalize_components(CODE_COMPONENTS), store=store, notifications=False
        )
        apps.append(app)
        return app

    routes = {"/": factory, "/asset/[^/]+": factory}
    serve_component(page, routes, suffix=f"/asset/{dash}?edit=true")
    page.get_by_role("button", name="Done").wait_for()


def _still_editing(page, editor):
    page.wait_for_timeout(500)
    assert "edit=true" in page.url and editor.editable


def test_escape_closes_the_innermost_thing_before_leaving_edit_mode(page):
    page.set_viewport_size(WIDE)
    apps = []
    _serve_code_app(page, apps)
    editor = apps[0]._editor
    page.get_by_role("button", name="Dataflow", exact=True).click()
    wait_until(lambda: editor.mode == "wiring", page, timeout=TIMEOUT)

    # An open menu first.
    page.get_by_role("button", name="More actions").click()
    expect(page.get_by_role("menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)
    _still_editing(page, editor)

    # Then focus in the code panel.
    _node(page, "q").click()
    page.locator(".fd-edit-spec").first.click(timeout=TIMEOUT)
    expect(page.locator(".fd-code-panel")).to_be_visible(timeout=TIMEOUT)
    page.locator(".fd-code-run button").focus()
    page.keyboard.press("Escape")
    _still_editing(page, editor)
    assert editor._flow.selection["nodes"] == ["q"]

    # Then the selection.
    page.keyboard.press("Escape")
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=TIMEOUT)
    _still_editing(page, editor)

    # A selection kept in the Layout tab, where no canvas is shown, comes before edit mode too.
    page.get_by_role("button", name="Dataflow", exact=True).click()
    _node(page, "q").click()
    wait_until(lambda: editor._flow.selection["nodes"] == ["q"], page, timeout=TIMEOUT)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    expect(_item(page, editor, "q")).to_have_class(re.compile("muuri-selected"))
    page.keyboard.press("Escape")
    wait_until(lambda: editor._flow.selection["nodes"] == [], page, timeout=TIMEOUT)
    wait_until(lambda: editor._selected_tile_id() is None, page, timeout=TIMEOUT)
    _still_editing(page, editor)

    # With nothing open, Escape leaves edit mode.
    page.keyboard.press("Escape")
    wait_until(lambda: "edit=true" not in page.url, page, timeout=TIMEOUT)
    assert not editor.editable


def test_the_sidecar_opens_each_kind_of_component_on_its_last_tab(page):
    editor, query = make_editor()
    other = editor.add_component("D/query", position=(320, 300))
    source = next(
        i["instance_id"] for i in editor._tile_items if i["component_id"] == "D/turbines"
    )
    page.set_viewport_size(WIDE)
    serve_component(page, editor)

    def tab(name):
        return page.locator(".fd-sidecar").get_by_role("tab", name=name, exact=True)

    _node(page, query).click()
    _shows_node(page, editor, query)
    expect(tab("Settings")).to_have_attribute("aria-selected", "true")
    tab("Data").click()
    expect(tab("Data")).to_have_attribute("aria-selected", "true")

    # A data source opens on its own last tab, Settings until one is chosen.
    _node(page, source).click()
    _shows_node(page, editor, source)
    expect(tab("Settings")).to_have_attribute("aria-selected", "true")

    # Another transform opens on Data, as the first did.
    _node(page, other).click()
    _shows_node(page, editor, other)
    expect(tab("Data")).to_have_attribute("aria-selected", "true")

    # And so does the first again after a tab switch.
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=TIMEOUT)
    _shows_node(page, editor, other)
    expect(tab("Data")).to_have_attribute("aria-selected", "true")


def _sidecar_box(page):
    return page.locator(".fd-sidecar").bounding_box()


def test_the_sidecar_is_resized_by_dragging_or_the_keyboard_and_remembers_it(page):
    editor, _ids = _editor()
    page.set_viewport_size(WIDE)
    serve_component(page, editor)
    handle = page.get_by_role("separator", name="Resize the side panel")
    expect(handle).to_have_attribute("aria-valuenow", "360", timeout=TIMEOUT)
    expect(handle).to_have_attribute("aria-valuemin", "44")

    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 100, y, steps=8)
    page.mouse.up()
    wait_until(lambda: editor._inspector.width == 460, page, timeout=TIMEOUT)
    wait_until(lambda: abs(_sidecar_box(page)["width"] - 460) <= 1, page, timeout=TIMEOUT)

    handle.focus()
    page.keyboard.press("ArrowLeft")
    wait_until(lambda: editor._inspector.width == 484, page, timeout=TIMEOUT)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    wait_until(lambda: editor._inspector.width == 436, page, timeout=TIMEOUT)
    expect(handle).to_have_attribute("aria-valuenow", "436")
    # Repeated keys accumulate even while the server is applying earlier presses.
    for _ in range(17):
        page.keyboard.press("ArrowRight")
    expect(handle).to_have_attribute("aria-valuenow", "44")
    handle.press("End")
    expect(handle).to_have_attribute("aria-valuenow", handle.get_attribute("aria-valuemax"))
    wait_until(
        lambda: editor._inspector.width == int(handle.get_attribute("aria-valuemax")),
        page,
        timeout=TIMEOUT,
    )
    handle.press("Home")
    handle.press("ArrowRight")
    wait_until(lambda: editor._inspector.width == 44, page, timeout=TIMEOUT)

    stored = json.loads(editor._split_view.storage.value)
    assert stored["sidecar_width"] == 44
    # Kept across tabs.
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    wait_until(lambda: abs(_sidecar_box(page)["width"] - 44) <= 1, page, timeout=TIMEOUT)


def test_the_node_editor_scrolls_at_strip_width_and_can_fill_the_workspace(page):
    def factory():
        editor, _query = make_editor()
        return editor

    page.set_viewport_size(WIDE)
    serve_component(page, factory)
    page.locator(".react-flow__node").last.click()
    sidecar = page.locator(".fd-sidecar")
    spec = sidecar.get_by_role("tab", name="Spec", exact=True)
    expect(spec).to_be_visible(timeout=TIMEOUT)
    handle = page.get_by_role("separator", name="Resize the side panel")

    def drag_to(x):
        box = handle.bounding_box()
        y = box["y"] + box["height"] / 2
        page.mouse.move(box["x"] + box["width"] / 2, y)
        page.mouse.down()
        page.mouse.move(x, y, steps=6)
        page.mouse.up()

    drag_to(WIDE["width"] - 1)
    expect(handle).to_have_attribute("aria-valuenow", "44")
    spec.click()
    expect(spec).to_have_attribute("aria-selected", "true")
    expect(spec).to_be_in_viewport()
    expect(handle).to_be_in_viewport()

    page.get_by_role("button", name="Hide components").click()
    expect(page.get_by_role("button", name="Show components")).to_be_visible()
    drag_to(1)
    width = WIDE["width"] - 44 - 24  # folded palette and the canvas strip
    expect(handle).to_have_attribute("aria-valuemax", str(width))
    expect(handle).to_have_attribute("aria-valuenow", str(width))
    page.wait_for_function(
        "([key, width]) => JSON.parse(localStorage.getItem(key))?.sidecar_width === width",
        arg=[STORAGE_KEY, width],
    )
    page.reload()
    expect(handle).to_have_attribute("aria-valuenow", str(width), timeout=TIMEOUT)
    page.set_viewport_size({"width": 1000, "height": 900})
    expect(handle).to_have_attribute("aria-valuenow", "932")
    expect(handle).to_be_in_viewport()
    page.set_viewport_size(WIDE)
    expect(handle).to_have_attribute("aria-valuenow", str(width))
    handle.press("ArrowRight")
    expect(handle).to_have_attribute("aria-valuenow", str(width - 24))
    handle.press("ArrowLeft")
    handle.press("ArrowLeft")
    expect(handle).to_have_attribute("aria-valuenow", str(width))


def test_inspector_controls_point_to_their_destination_after_docking(page):
    page.set_viewport_size(WIDE)
    serve_component(page, make_editor()[0])
    panel = page.locator(".fd-sidecar")
    hide = panel.get_by_role("button", name="Hide inspector")
    show = panel.get_by_role("button", name="Show inspector")
    bottom = panel.get_by_role("button", name="Dock at bottom")
    right = panel.get_by_role("button", name="Dock on right")

    expect(bottom).to_have_text("horizontal_split", timeout=TIMEOUT)
    expect(hide).to_have_text("keyboard_double_arrow_right")
    bottom.click()
    expect(right).to_have_text("view_sidebar")
    expect(hide).to_have_text("expand_more")
    hide.click()
    expect(show).to_have_text("expand_less")
    show.click()
    right.click()
    expect(bottom).to_have_text("horizontal_split")
    expect(hide).to_have_text("keyboard_double_arrow_right")
    hide.click()
    expect(show).to_have_text("keyboard_double_arrow_left")


def test_the_whole_node_editor_moves_and_remembers_its_bottom_height(page):
    page.set_viewport_size(WIDE)
    serve_component(page, lambda: make_editor()[0])
    page.locator(".react-flow__node").last.click()
    panel = page.locator(".fd-sidecar")
    tabs = panel.get_by_role("tab")
    labels = ["Settings", "Spec", "Data", "Tile"]
    expect(tabs).to_have_text(labels, timeout=TIMEOUT)
    panel.get_by_role("tab", name="Data", exact=True).click()
    panel.get_by_role("button", name="Dock at bottom").click(timeout=TIMEOUT)
    handle = page.get_by_role("separator", name="Resize the bottom panel")
    expect(handle).to_have_attribute("aria-orientation", "horizontal", timeout=TIMEOUT)
    canvas = page.locator(".react-flow").first.bounding_box()
    assert panel.bounding_box()["y"] >= canvas["y"] + canvas["height"] - 1
    expect(tabs).to_have_text(labels)
    expect(panel.get_by_role("button", name="Dock on right")).to_have_text("view_sidebar")
    expect(panel.get_by_role("tab", selected=True)).to_have_text("Data")

    def drag_to(y):
        box = handle.bounding_box()
        x = box["x"] + box["width"] / 2
        page.mouse.move(x, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(x, y, steps=6)
        page.mouse.up()

    drag_to(WIDE["height"] - 1)
    expect(handle).to_have_attribute("aria-valuenow", "44")
    spec = panel.get_by_role("tab", name="Spec", exact=True)
    spec.click()
    expect(spec).to_have_attribute("aria-selected", "true")
    expect(spec).to_be_in_viewport()
    expect(handle).to_be_in_viewport()
    handle.press("ArrowUp")
    expect(handle).to_have_attribute("aria-valuenow", "68")
    page.wait_for_function(
        "key => JSON.parse(localStorage.getItem(key))?.bottom_height === 68", arg=STORAGE_KEY
    )
    drag_to(1)
    height = int(handle.get_attribute("aria-valuemax"))
    assert height > 0.8 * WIDE["height"]
    expect(handle).to_have_attribute("aria-valuenow", str(height))
    page.wait_for_function(
        "([key, height]) => JSON.parse(localStorage.getItem(key))?.bottom_height === height",
        arg=[STORAGE_KEY, height],
    )
    page.reload()
    expect(handle).to_have_attribute("aria-valuenow", str(height), timeout=TIMEOUT)
    page.set_viewport_size({"width": 900, "height": 600})
    expect(handle).to_be_in_viewport()
    assert int(handle.get_attribute("aria-valuenow")) < 600
    page.set_viewport_size(WIDE)
    expect(handle).to_have_attribute("aria-valuenow", str(height))
    handle.press("ArrowDown")
    expect(handle).to_have_attribute("aria-valuenow", str(height - 24))
    handle.press("End")
    expect(handle).to_have_attribute("aria-valuenow", str(height))
    panel.get_by_role("button", name="Dock on right").click()
    expect(page.get_by_role("separator", name="Resize the side panel")).to_have_attribute(
        "aria-valuenow", "360", timeout=TIMEOUT
    )


def test_a_stored_sidecar_width_applies_in_a_new_session(page):
    editors = []

    def factory():
        editor, _ids = _editor()
        editors.append(editor)
        return editor

    page.set_viewport_size(WIDE)
    serve_component(page, factory)
    page.evaluate(f"localStorage.setItem({STORAGE_KEY!r}, JSON.stringify({{sidecar_width: 500}}))")
    page.reload()
    wait_until(
        lambda: len(editors) == 2 and editors[1]._inspector.width == 500, page, timeout=TIMEOUT
    )
    wait_until(lambda: abs(_sidecar_box(page)["width"] - 500) <= 1, page, timeout=TIMEOUT)
