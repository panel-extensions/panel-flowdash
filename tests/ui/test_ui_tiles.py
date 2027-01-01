"""UI tests for the framed dashboard tiles, their failed and waiting states and the inspect sheet."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui import inspect_sheet, tile_layout

from .util import in_session, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# Content swapped into the sheet and the expand dialog reaches Bokeh in click
# events as models it already knows; see `test_edge_transform_editor_applies_changes`.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

FRAME = pd.DataFrame({f"col{i}": range(30) for i in range(10)})


@register(page=False, component=True, title="Turbines", description="Every turbine in the state")
class Turbines(Viewer):
    @param.output(param.DataFrame)
    def frame(self):
        return FRAME

    def __panel__(self):
        return pn.pane.Markdown("turbines tile", height=120)


class Report(Viewer):
    frame = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )

    def __panel__(self):
        return pn.pane.Markdown("report tile")


@register(page=False, component=True, title="Pending frame")
class PendingFrame(Viewer):
    """A source whose frame has not arrived, as a query still running."""

    @param.output(param.DataFrame)
    def frame(self):
        return None

    def __panel__(self):
        return pn.pane.Markdown("pending tile", height=120)


@register(page=False, component=True, title="Divider")
class Divider(Viewer):
    divisor = param.Number(default=1)

    @param.output(param.Number)
    @param.depends("divisor")
    def ratio(self):
        return 1 / self.divisor

    @param.depends("divisor")
    def __panel__(self):
        return pn.pane.Markdown(f"divisor {self.divisor}", width=360, height=120)


@register(page=False, component=True, title="Fleet age")
class Guarded(Viewer):
    allowed = param.Boolean(default=True)

    @param.output(param.Number)
    @param.depends("allowed")
    def age(self):
        if not self.allowed:
            raise PermissionError("You do not have permission to access metric 'fleet_age'.")
        return 12.0

    def __panel__(self):
        return pn.pane.Markdown("guarded", width=360, height=120)


def _editor(**params):
    editor = FlowDash(
        {
            "Test/turbines": Turbines,
            "Test/report": Report,
            "Test/pending": PendingFrame,
            "Test/divider": Divider,
            "Test/guarded": Guarded,
        },
        notifications=False,
        include_builtin_components=False,
        **params,
    )
    return editor


def test_framed_tile_has_named_actions_and_no_title_by_default(page):
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    tile = page.locator(".flowdash-tile")
    expect(page.get_by_role("button", name="Inspect data for Turbines")).to_be_visible()
    expect(page.get_by_role("button", name="Expand Turbines")).to_be_visible()
    expect(page.get_by_role("button", name="More for Turbines")).to_be_hidden()
    expect(tile.get_by_text("Every turbine in the state")).to_be_hidden()

    editor.settings.tile_titles = True

    expect(tile.get_by_text("Turbines", exact=True)).to_be_visible()
    # The registry description says what the component is, not what the tile shows.
    expect(tile.get_by_text("Every turbine in the state")).to_be_hidden()


def _opacity(locator):
    return locator.evaluate(
        """el => {
            let host = el
            while (host && !host.classList?.contains('flowdash-tile-header')) {
                host = host.parentNode instanceof ShadowRoot ? host.parentNode.host : host.parentNode
            }
            return getComputedStyle(host).opacity
        }"""
    )


@pytest.mark.parametrize("cards", [True, False], ids=["framed", "unframed"])
def test_untitled_tile_gives_content_the_top_and_reveals_actions_on_hover_and_focus(page, cards):
    editor = _editor(inspect_outputs=True, tile_cards=cards)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    expand = page.get_by_role("button", name="Expand Turbines")
    content = page.get_by_text("turbines tile")
    content.wait_for()
    wait_until(lambda: _opacity(expand) == "0", page=page)
    tile = page.locator(".flowdash-tile")
    assert ("flowdash-tile-framed" in tile.get_attribute("class")) is cards
    # No title bar row: only the tile's 12 px padding and the pane margins sit above the content.
    assert content.bounding_box()["y"] - tile.bounding_box()["y"] < 36

    page.get_by_text("turbines tile").hover()
    wait_until(lambda: _opacity(expand) == "1", page=page)

    page.mouse.move(0, 0)
    wait_until(lambda: _opacity(expand) == "0", page=page)
    expand.focus()
    wait_until(lambda: _opacity(expand) == "1", page=page)
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog").get_by_text("turbines tile")).to_be_visible()


def test_arranging_hides_the_title_bar(page):
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.mode = "dashboard"
    serve_component(page, editor)

    page.get_by_text("turbines tile").wait_for()
    expect(page.get_by_role("button", name="Expand Turbines")).to_be_hidden()


def test_expand_shows_the_tile_full_screen_and_restores_it(page):
    editor = _editor()
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="Expand Turbines").click()

    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("turbines tile")).to_be_visible()
    box = dialog.bounding_box()
    assert box["width"] >= page.viewport_size["width"] - 1

    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator(".flowdash-tile").get_by_text("turbines tile")).to_be_visible()


@pytest.mark.parametrize("width", [inspect_sheet.SHEET_WIDTH, 480])
def test_inspect_sheet_sits_beside_the_tile_on_wide_screens(page, monkeypatch, width):
    monkeypatch.setattr(inspect_sheet, "SHEET_WIDTH", width)
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="Inspect data for Turbines").click()

    sheet = page.locator(".flowdash-inspect-sheet dialog")
    expect(sheet.get_by_text("30 rows, 10 columns")).to_be_visible()
    expect(page.locator(".flowdash-inspecting")).to_have_css("padding-right", f"{width}px")
    expect(sheet.get_by_role("button", name="Download CSV")).to_be_visible()
    expect(sheet.get_by_role("button", name="Copy as Python")).to_be_visible()
    expect(sheet.locator("tbody tr")).to_have_count(10)
    tile = page.locator(".flowdash-tile")

    def beside():
        return tile.bounding_box()["x"] + tile.bounding_box()["width"] <= sheet.bounding_box()["x"]

    wait_until(beside, page=page)

    page.get_by_role("button", name="Close inspector").click()
    expect(sheet).to_be_hidden()


def test_inspect_sheet_overlays_the_tiles_at_medium_widths(page):
    page.set_viewport_size({"width": 900, "height": 800})
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="Inspect data for Turbines").click()

    sheet = page.locator(".flowdash-inspect-sheet dialog")
    expect(sheet).to_have_attribute("data-placement", "overlay")
    expect(sheet.get_by_text("30 rows, 10 columns")).to_be_visible()
    wait_until(lambda: sheet.bounding_box()["x"] + sheet.bounding_box()["width"] == 900, page)
    # Over the tiles, which keep their width.
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(page.get_by_role("button", name="Inspect data for Turbines")).to_be_focused()


def test_inspect_sheet_covers_the_screen_on_phones(page):
    page.set_viewport_size({"width": 390, "height": 844})
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="Inspect data for Turbines").click()

    sheet = page.locator(".flowdash-inspect-sheet dialog")
    expect(sheet.get_by_text("Inspect data")).to_be_visible()
    expect(sheet).to_have_attribute("data-placement", "sheet")
    wait_until(lambda: sheet.bounding_box()["width"] >= 389, page=page)


def test_saved_hidden_source_builds_its_view_on_first_show(page, monkeypatch):
    views = []

    def render(self):
        views.append(self)
        return pn.ui.Markdown("Turbines available")

    monkeypatch.setattr(Turbines, "__panel__", render)
    editor = _editor(editable=False, propagate_failures=True)
    model = AssetModel(
        asset_id="fleet",
        user_id="u",
        title="Fleet",
        items=[AssetItem("source", "Test/turbines"), AssetItem("report", "Test/report")],
        tile_layout=[{"instance_id": "source", "visible": False}, {"instance_id": "report"}],
    )
    editor.load_model(model)
    serve_component(page, editor)
    expect(page.get_by_text("This tile needs Frame")).to_be_visible()
    assert not views
    in_session(page, editor, lambda: tile_layout.update_tile(editor, "source", visible=True))
    expect(page.get_by_text("Turbines available")).to_be_visible()
    assert len(views) == 1


def test_waiting_tile_says_what_it_needs(page):
    editor = _editor()
    editor.add_component("Test/report")
    editor.editable = False
    serve_component(page, editor)

    tile = page.locator(".flowdash-tile")
    expect(tile.get_by_text("This tile needs Frame")).to_be_visible()
    expect(tile.locator(".flowdash-tile-status")).to_have_text("Waiting")
    expect(tile.get_by_text("report tile")).to_be_hidden()


def test_a_connected_waiting_tile_says_it_waits_for_its_source(page):
    editor = _editor()
    source = editor.add_component("Test/pending")
    target = editor.add_component("Test/report")
    assert editor.connect(source, "frame", target, "frame") is True
    editor.editable = False
    serve_component(page, editor)

    tile = page.locator(".flowdash-tile").nth(1)
    expect(tile.get_by_text("Waiting for Frame")).to_be_visible()
    expect(
        tile.get_by_text(f"It appears once {editor.node_name(source)} has a value.")
    ).to_be_visible()
    expect(tile.get_by_text("connected in the editor")).to_have_count(0)


def test_more_menu_shows_the_component_in_the_editor(page):
    shown = []
    editor = _editor(show_in_editor=shown.append)
    instance_id = editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="More for Turbines").click()
    page.get_by_role("menuitem", name="Show in editor").click()

    wait_until(lambda: shown == [instance_id], page=page)


@pytest.mark.failures
def test_failed_tile_explains_in_plain_language(page):
    shown = []
    editor = _editor(propagate_failures=True, show_in_editor=shown.append)
    source = editor.add_component("Test/divider")
    target = editor.add_component("Test/divider")
    assert editor.connect(source, "ratio", target, "divisor") is True
    editor.editable = False
    serve_component(page, editor)

    overlay = page.locator(".flowdash-failure").nth(1)
    expect(overlay).to_be_hidden()

    editor.graph.get_state(source).divisor = 0

    expect(overlay).to_be_visible()
    expect(overlay.get_by_text("This tile could not update")).to_be_visible()
    expect(overlay).to_contain_text("Divider stopped the data")
    details = overlay.locator(".flowdash-failure-details")
    expect(details).to_be_hidden()
    overlay.get_by_role("button", name="Details").click()
    expect(details).to_be_visible()
    expect(details).to_contain_text("ZeroDivisionError: division by zero")
    expect(page.locator(".flowdash-tile-status").nth(1)).to_have_text("Failed")

    overlay.get_by_role("button", name="Show in editor").click()
    wait_until(lambda: shown == [target], page=page)


@pytest.mark.failures
def test_healthy_tiles_do_not_send_failure_details_to_the_browser(page):
    editor = _editor(propagate_failures=True)
    source = editor.add_component("Test/divider")
    target = editor.add_component("Test/divider")
    assert editor.connect(source, "ratio", target, "divisor") is True
    editor.editable = False
    serve_component(page, editor)
    expect(page.locator(".flowdash-tile")).to_have_count(2)

    def detail_models():
        return page.evaluate("""() => [...Bokeh.documents[0].all_models].filter(
            m => m.css_classes?.includes('flowdash-failure-details')
        ).length""")

    assert detail_models() == 0
    editor.graph.get_state(source).divisor = 0
    page.get_by_role("button", name="Details", exact=True).click()
    expect(page.locator(".flowdash-failure-details")).to_contain_text("ZeroDivisionError")
    assert detail_models() == 1


@pytest.mark.failures
def test_refused_tile_says_restricted_without_the_error(page):
    editor = _editor(propagate_failures=True)
    source = editor.add_component("Test/guarded")
    target = editor.add_component("Test/divider")
    assert editor.connect(source, "age", target, "divisor") is True
    editor.graph.get_state(source).allowed = False
    editor.editable = False
    serve_component(page, editor)

    overlay = page.locator(".flowdash-restricted")
    expect(overlay).to_be_visible()
    expect(overlay.get_by_text("Restricted", exact=True)).to_be_visible()
    expect(overlay).to_contain_text("You do not have access to the data behind this tile.")
    expect(overlay).not_to_contain_text("fleet_age")
    expect(overlay).not_to_contain_text("Fleet age")
    expect(overlay.get_by_role("button", name="Details")).to_be_hidden()
    expect(page.locator(".flowdash-tile-status").nth(1)).to_be_hidden()
    expect(
        page.get_by_role("button", name="1 failed. Show the pipeline and any issues.")
    ).to_have_count(0)


# Count the tile's own models, excluding its view and imported sheets shared by the page.
_CHROME_MODELS = """() => {
  const isModel = (x) => x && typeof x === "object" && x.id && x.properties && x.type
  const reach = (root) => {
    const acc = new Set()
    const stack = [root]
    while (stack.length) {
      const m = stack.pop()
      if (!isModel(m) || acc.has(m) || m.type === "ImportedStyleSheet") continue
      acc.add(m)
      for (const p of Object.values(m.properties)) {
        let v
        try { v = p.get_value() } catch (e) { continue }
        const s = [v]
        while (s.length) {
          const x = s.pop()
          if (isModel(x)) stack.push(x)
          else if (Array.isArray(x)) s.push(...x)
          else if (x instanceof Map) for (const [a, b] of x) s.push(a, b)
          else if (x && typeof x === "object" && x.constructor === Object) s.push(...Object.values(x))
        }
      }
    }
    return acc
  }
  const tile = [...Bokeh.documents[0].all_models].find((m) => (m.css_classes || []).includes("flowdash-tile"))
  return reach(tile).size - reach(tile.data.object).size
}"""


def test_a_tiles_chrome_is_one_model_around_its_view(page):
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    editor.settings.tile_titles = True
    serve_component(page, editor)

    expect(
        page.locator(".flowdash-tile-header").get_by_text("Turbines", exact=True)
    ).to_be_visible()
    # The tile, its data model and its inline stylesheet. The title and actions are data.
    assert page.evaluate(_CHROME_MODELS) <= 3


def test_opening_ask_beside_a_tile_inspector_turns_its_column_into_an_overlay(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    editor = _editor(inspect_outputs=True)
    editor.add_component("Test/turbines")
    editor.editable = False
    serve_component(page, editor)

    page.get_by_role("button", name="Inspect data for Turbines").click()
    sheet = page.locator(".flowdash-inspect-sheet dialog")
    expect(sheet).to_have_attribute("data-placement", "column")
    tile = page.locator(".flowdash-tile")

    def beside():
        return tile.bounding_box()["x"] + tile.bounding_box()["width"] <= sheet.bounding_box()["x"]

    wait_until(beside, page=page)

    # Ask docks beside the dashboard; a column would now leave the tiles too little room.
    page.set_viewport_size({"width": 1080, "height": 900})
    expect(sheet).to_have_attribute("data-placement", "column")
    in_session(page, editor, lambda: setattr(editor, "ask", True))
    dock = page.locator(".fd-ask-dock")
    expect(dock).to_be_visible()
    expect(sheet).to_have_attribute("data-placement", "overlay")
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)
    wait_until(lambda: sheet.bounding_box()["x"] + sheet.bounding_box()["width"] == 1080, page)

    # Closing Ask gives the room back, and the column with it.
    in_session(page, editor, lambda: setattr(editor, "ask", False))
    expect(dock).to_be_hidden()
    expect(sheet).to_have_attribute("data-placement", "column")
    wait_until(beside, page=page)
