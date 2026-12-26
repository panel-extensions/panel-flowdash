"""UI tests for the dashboard controls in the left panel and in the Split tab."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui._material import Reveal

from .util import serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# Entering the split moves the canvas into a new pane, so a click can reach
# Bokeh as a model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


# Views are laid out for a tile, which most fill with stretch_both.
@register(page=False, component=True, sidebar=True, title="State")
def state_select(config):
    return pn.ui.Select(label="State", options=["TX", "CA"], sizing_mode="stretch_both")


@register(page=False, component=True, sidebar=True, title="Project")
def project_select(config):
    return pn.ui.Select(label="Project", options=["Alpha", "Beta"], sizing_mode="stretch_both")


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


@register(page=False, component=True, title="Comment")
def comment_input(config):
    return pn.ui.TextInput(label="Comment", sizing_mode="stretch_width")


@register(page=False, component=True, sidebar=True, title="City")
def city_autocomplete(config):
    return pn.ui.AutocompleteInput(
        label="City", options=["Austin", "Boston"], min_characters=0, sizing_mode="stretch_both"
    )


COMPONENTS = {"Test/state": state_select, "Test/project": project_select, "Test/note": note}


def _editor(extra=None, **params):
    components = {**COMPONENTS, **(extra or {})}
    editor = FlowDash(
        components,
        notifications=False,
        include_builtin_components=False,
        controls_position="left",
        **params,
    )
    for component in components:
        editor.add_component(component)
    return editor


def _control_gap(page) -> float:
    state = page.get_by_role("combobox").nth(0).bounding_box()
    project = page.get_by_role("combobox").nth(1).bounding_box()
    return project["y"] - (state["y"] + state["height"])


def test_left_panel_stacks_its_controls(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor(editable=False)
    serve_component(page, editor)
    expect(page.locator(".fd-controls-panel")).to_be_visible()
    expect(page.get_by_role("combobox")).to_have_count(2)
    # Each control is about 40 px tall; spread out, they sat about 340 px apart.
    wait_until(lambda: 0 <= _control_gap(page) < 80, page, timeout=8000)

    editor.fullscreen = True
    expect(page.locator("[data-pmui-fullscreen]")).to_be_visible()
    page.wait_for_timeout(500)
    wait_until(lambda: 0 <= _control_gap(page) < 80, page, timeout=8000)


def test_split_puts_left_controls_above_the_grid(page):
    page.set_viewport_size({"width": 1024, "height": 860})
    editor = _editor()
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=8000)
    expect(page.locator(".gutter")).to_be_visible()

    expect(page.locator(".fd-controls-panel")).to_be_hidden()
    expect(page.locator(".fd-controls-bar")).to_be_visible()
    tile = page.get_by_text("note tile")
    expect(tile).to_be_visible()
    gutter = page.locator(".gutter").bounding_box()
    box = tile.bounding_box()
    assert gutter["x"] < box["x"] < 1024
    bar = page.locator(".fd-controls-bar").bounding_box()
    assert bar["x"] > gutter["x"] and bar["y"] + bar["height"] <= box["y"] + 1


def test_switching_to_left_in_the_split_keeps_the_controls(page):
    page.set_viewport_size({"width": 1440, "height": 860})
    editor = _editor()
    editor.settings.controls_position = "top"
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=8000)
    expect(page.locator(".fd-controls-bar")).to_be_visible()

    editor.settings.controls_position = "left"
    page.wait_for_timeout(300)
    expect(page.locator(".fd-controls-bar")).to_be_visible()
    expect(page.get_by_role("combobox")).to_have_count(2)
    expect(page.get_by_role("combobox").first).to_be_visible()


# Counts the frames in which the sidebar's panel is painted, from the first
# one, so a panel open for a round trip before it collapses is seen.
_PANEL_PROBE = """
window.__fdPanelFrames = 0
const panels = (root, found = []) => {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains("fd-controls-panel")) { found.push(el) }
    if (el.shadowRoot) { panels(el.shadowRoot, found) }
  }
  return found
}
const probe = () => {
  if (window.__fdProbing === false) { return }
  if (panels(document).some((el) => el.getBoundingClientRect().width > 0)) {
    window.__fdPanelFrames += 1
  }
  requestAnimationFrame(probe)
}
requestAnimationFrame(probe)
"""


def _expanded(button) -> str | None:
    return button.evaluate(
        "el => (el.matches('button') ? el : el.querySelector('button')).getAttribute('aria-expanded')"
    )


def test_left_panel_starts_collapsed_on_a_phone(page, tmp_path):
    page.set_viewport_size({"width": 390, "height": 844})
    page.add_init_script(_PANEL_PROBE)
    editor = _editor({"Test/comment": comment_input}, editable=False)
    serve_component(page, editor)
    show = page.get_by_role("button", name="Show sidebar")
    expect(show).to_be_visible()
    expect(page.locator(".fd-controls-panel")).to_be_hidden()
    tile = page.get_by_text("note tile")
    expect(tile).to_be_visible()
    # Beside the 48 px strip the grid keeps most of the screen.
    grid = page.locator(".fd-controls-grid")
    wait_until(lambda: grid.bounding_box()["width"] > 300, page, timeout=8000)
    page.evaluate("window.__fdProbing = false")
    assert page.evaluate("window.__fdPanelFrames") == 0
    assert _expanded(show) == "false"

    show.click()
    panel = page.locator(".fd-controls-panel")
    expect(panel).to_be_visible()
    expect(page.get_by_role("combobox")).to_have_count(2)
    # Open, the panel lies over the grid instead of squeezing it.
    box = panel.bounding_box()
    assert box["x"] <= 1 and box["width"] <= 390 * 0.85 + 1
    wait_until(lambda: grid.bounding_box()["width"] > 300, page, timeout=8000)
    hide = page.get_by_role("button", name="Hide sidebar")
    assert _expanded(hide) == "true"
    expect(hide).to_be_focused()
    page.screenshot(path=tmp_path / "phone-open.png")

    hide.click()
    expect(panel).to_be_hidden()
    expect(show).to_be_visible()
    expect(show).to_be_focused()

    # Like a drawer, Escape or a tap beside it closes it.
    show.click()
    expect(panel).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(show).to_be_focused()

    show.click()
    expect(panel).to_be_visible()
    # A tap inside, here on a select and its menu, leaves it open.
    page.get_by_role("combobox").first.click()
    page.get_by_role("option", name="CA").click()
    expect(page.locator(".MuiPopover-root")).to_have_count(0)
    expect(panel).to_be_visible()
    page.mouse.click(380, 600)
    expect(panel).to_be_hidden()

    # A tap on an input beside the sidebar closes it and leaves the focus in the input.
    show.click()
    expect(panel).to_be_visible()
    comment = page.get_by_role("textbox", name="Comment")
    box = comment.bounding_box()
    assert box["x"] + box["width"] > panel.bounding_box()["width"] + 20
    page.mouse.click(box["x"] + box["width"] - 10, box["y"] + box["height"] / 2)
    expect(panel).to_be_hidden()
    expect(comment).to_be_focused()
    page.wait_for_timeout(500)
    expect(comment).to_be_focused()


def test_escape_in_an_autocomplete_closes_only_its_list(page):
    page.set_viewport_size({"width": 390, "height": 844})
    editor = _editor({"Test/city": city_autocomplete}, editable=False)
    serve_component(page, editor)
    page.get_by_role("button", name="Show sidebar").click()
    panel = page.locator(".fd-controls-panel")
    expect(panel).to_be_visible()
    city = page.get_by_role("combobox", name="City")
    city.click()
    expect(page.get_by_role("option", name="Austin")).to_be_visible()

    page.keyboard.press("Escape")
    expect(page.get_by_role("option", name="Austin")).to_have_count(0)
    page.wait_for_timeout(500)
    expect(panel).to_be_visible()

    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(page.get_by_role("button", name="Show sidebar")).to_be_focused()


def test_escape_leaves_the_sidebar_open_on_a_desktop(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor(editable=False)
    serve_component(page, editor)
    panel = page.locator(".fd-controls-panel")
    expect(panel).to_be_visible()
    page.keyboard.press("Escape")
    page.mouse.click(1200, 600)
    page.wait_for_timeout(300)
    expect(panel).to_be_visible()


@register(page=False, component=True, title="Table")
def table_tile(config):
    mark = "target" if config.name == "t1" else "plain"
    return pn.ui.Paper("Table header", sizing_mode="stretch_both", css_classes=[mark])


def test_a_tile_scrolled_into_view_in_the_split_stops_below_the_sticky_controls(page):
    from panel_flowdash.agent.ops import DashboardOps
    from panel_flowdash.ui.controls_bar import STICKY_CLASS

    page.set_viewport_size({"width": 1100, "height": 760})
    editor = _editor({"Test/table": table_tile})
    ops = DashboardOps(editor)
    for i in range(5):
        editor.add_component("Test/table", instance_id=f"t{i}")
        ops.place_tile(f"t{i}", height=420)
    scroll = Reveal(settled=True, sticky_class=STICKY_CLASS)
    editor._view.append(scroll)
    serve_component(page, editor)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=8000)
    page.get_by_role("button", name="Show the dataflow beside").click()
    wait_until(lambda: editor._is_split, page, timeout=8000)
    bar = page.locator(".fd-controls-bar")
    expect(bar).to_be_visible()
    target = page.locator(".target").first
    expect(target).to_be_attached()
    # From the end of the grid, so the tile scrolls up to the top of the pane.
    page.locator(".plain").last.scroll_into_view_if_needed()
    stable_box(page.locator(".plain").last, page)
    assert target.bounding_box()["y"] < bar.bounding_box()["y"]
    scroll.scroll_to("target", highlight=False, block="nearest")

    def below_bar():
        bar_box, box = bar.bounding_box(), target.bounding_box()
        return box["y"] >= bar_box["y"] + bar_box["height"] - 1

    wait_until(below_bar, page, timeout=8000)
