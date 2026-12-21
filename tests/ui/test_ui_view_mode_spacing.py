"""UI tests: the tile grid in view mode, after editing and beside Ask."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash import AssetItem, MemoryAssetStore
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.auth import resolve_identity
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app

from .util import ask_button, edit_button

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# The edges of the visible tile grid and its tiles, the right edge of Ask docked
# on the left and of the dataflow canvas (or None), and the edit-only
# decorations left on the grid.
_GRID_STATE = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const all = (sel) => roots.flatMap((r) => [...r.querySelectorAll(sel)])
  const shown = (el) => el.getBoundingClientRect().width > 0
  const grid = all(".muuri-grid").find(shown)
  if (!grid) return null
  const items = [...grid.children].filter((c) => c.classList.contains("muuri-grid-item") && shown(c))
  const ask = all(".fd-ask-dock").find(shown)
  const canvas = all(".react-flow").filter(shown).map((c) => c.getBoundingClientRect().right)
  const handles = [...grid.querySelectorAll(".muuri-handle")].filter((h) => getComputedStyle(h).display !== "none")
  const edges = (el) => {
    const box = el.getBoundingClientRect()
    return [box.left, box.right]
  }
  return {
    grid: edges(grid),
    tiles: items.map(edges),
    ask: ask ? ask.getBoundingClientRect().right : null,
    canvas: canvas.length ? Math.max(...canvas) : null,
    gridClasses: [...grid.classList],
    shownHandles: handles.length,
    outlines: items.map((i) => getComputedStyle(i).outlineStyle).filter((s) => s !== "none"),
    itemBackgrounds: items.map((i) => getComputedStyle(i).backgroundColor),
  }
}"""


def _agent():
    return Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


def _store():
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id=f"n{i}", component_id="Test/note", x=0, y=0) for i in range(3)
    ]
    model.tile_layout = [
        {"instance_id": "n0", "index": 0, "width": 50, "height": 200, "visible": True},
        {"instance_id": "n1", "index": 1, "width": 50, "height": 200, "visible": True},
        {"instance_id": "n2", "index": 2, "width": 100, "height": 200, "visible": True},
    ]
    store.save_asset(model)
    return store, model.asset_id


def _settled_state(page, ready=lambda state: True):
    states = []

    def settled():
        states.append(page.evaluate(_GRID_STATE))
        return (
            len(states) >= 3
            and states[-1] is not None
            and states[-1] == states[-2] == states[-3]
            and ready(states[-1])
        )

    wait_until(settled, page, timeout=10000, interval=200)
    return states[-1]


@pytest.mark.parametrize("width", [1440, 1920])
def test_tiles_keep_the_same_spacing_from_ask_as_from_the_rail(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    store, dash = _store()
    _serve_app(page, store, f"/asset/{dash}", agent=_agent())
    page.get_by_text("note tile").first.wait_for()

    state = _settled_state(page)
    inset = min(left for left, _ in state["tiles"]) - state["grid"][0]
    assert inset > 0
    assert state["grid"][1] == pytest.approx(width, abs=1)
    assert width - max(right for _, right in state["tiles"]) == pytest.approx(inset, abs=1.5)

    ask_button(page).click()
    wait_until(
        lambda: (page.evaluate(_GRID_STATE) or {}).get("ask") is not None, page, timeout=10000
    )
    state = _settled_state(page)
    assert state["grid"][0] == pytest.approx(state["ask"], abs=1)
    assert state["grid"][1] == pytest.approx(width, abs=1)
    assert min(left for left, _ in state["tiles"]) - state["ask"] == pytest.approx(inset, abs=1.5)
    assert width - max(right for _, right in state["tiles"]) == pytest.approx(inset, abs=1.5)


def _gutter_between_halves(state):
    """Whether the two half-width tiles of `_store` sit a gap apart.

    Muuri can lay the first row out before it has measured the tiles'
    margins, with the two halves touching, and correct it on a later layout.
    """
    (_, first_right), (second_left, _) = state["tiles"][:2]
    return second_left > first_right


@pytest.mark.parametrize("tab", ["Layout", "Split"])
def test_tiles_lose_their_edit_decorations_when_editing_is_done(page, tab):
    page.set_viewport_size({"width": 1440, "height": 900})
    store, dash = _store()
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps)
    page.get_by_text("note tile").first.wait_for()
    viewed = _settled_state(page, _gutter_between_halves)

    page.get_by_role("button", name="Edit").click()
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: apps[0]._editor.mode == "dashboard", page, timeout=10000)
    if tab == "Split":
        page.get_by_role("button", name="Show the dataflow beside").click()

    # The tiles show their handles while editing, in Split in the pane beside the canvas.
    def editing():
        state = page.evaluate(_GRID_STATE)
        if state is None or not state["shownHandles"]:
            return False
        beside = state["canvas"] is not None and state["grid"][0] >= state["canvas"] - 1
        return apps[0]._editor._is_split == beside == (tab == "Split")

    wait_until(editing, page, timeout=10000)
    # Not the hidden grid the page preloads the tiles' code with.
    page.locator(".muuri-grid-item").filter(visible=True).first.click(position={"x": 30, "y": 60})
    wait_until(lambda: apps[0]._editor._tile_grid.selected is not None, page, timeout=10000)

    page.get_by_role("button", name="Done").click()
    edit_button(page).wait_for()
    page.mouse.move(1, 1)
    state = _settled_state(page, _gutter_between_halves)
    assert {"muuri-no-handles", "muuri-no-card"} <= set(state["gridClasses"])
    assert state["shownHandles"] == 0
    assert state["outlines"] == []
    assert state["itemBackgrounds"] == viewed["itemBackgrounds"]
    assert state["tiles"] == viewed["tiles"]
