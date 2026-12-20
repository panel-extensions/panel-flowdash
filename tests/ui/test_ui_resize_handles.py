"""UI tests: resize handles lie over their panel's edge instead of taking room beside the content."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from tests._helpers.agent import scripted
from tests._helpers.ui.editor_split_mode import _editor
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import open_assistant, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 10000
CLEAR = "rgba(0, 0, 0, 0)"

# The Ask drawer's edge (the outside of its border), the inside of its
# border, the left edge of its content (the frame's child other than the handle)
# and the colour of the handle's line.
_DRAWER = """() => {
  const all = (sel, root = document, out = []) => {
    root.querySelectorAll("*").forEach((el) => {
      if (el.matches(sel)) out.push(el)
      if (el.shadowRoot) all(sel, el.shadowRoot, out)
    })
    return out
  }
  const bar = all("[role=separator]").find((el) => el.getAttribute("aria-label") === "Resize Ask")
  const host = bar.getRootNode().host
  let paper = host
  while (paper && !(paper.classList && paper.classList.contains("MuiDrawer-paper"))) {
    const root = paper.getRootNode()
    paper = paper.parentElement || (root !== paper ? root.host : null)
  }
  const content = [...host.parentElement.parentElement.children]
    .map((wrapper) => wrapper.firstElementChild)
    .find((el) => el && el !== host)
  const box = paper.getBoundingClientRect()
  return {
    edge: box.left,
    border: box.left + parseFloat(getComputedStyle(paper).borderLeftWidth),
    content: content.getBoundingClientRect().left,
    line: getComputedStyle(bar, "::after").backgroundColor,
  }
}"""


def _hit(page, x, y):
    """Return the accessible name of the separator under the point, looking into shadow roots."""
    return page.evaluate(
        """([x, y]) => {
          let root = document, hit = null
          while (root) {
            const next = root.elementFromPoint(x, y)
            if (!next || next === hit) break
            hit = next
            root = hit.shadowRoot
          }
          return hit ? hit.getAttribute("aria-label") : null
        }""",
        [x, y],
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_assistant_drawers_content_starts_at_its_border(page, scheme):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1600, "height": 900})
    store, (dash,) = _store_with("Plant")
    apps = []
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}?edit=true", apps, agent=agent)
    open_assistant(page)
    drawer = apps[0]._agent_session.drawer
    handle = page.get_by_role("separator", name="Resize Ask", exact=True)
    expect(handle).to_be_visible(timeout=TIMEOUT)
    # Once the drawer has slid in.
    wait_until(
        lambda: abs(page.evaluate(_DRAWER)["border"] - (1600 - drawer.width)) <= 2,
        page,
        timeout=TIMEOUT,
    )

    edges = page.evaluate(_DRAWER)
    assert abs(edges["content"] - edges["border"]) <= 1
    assert edges["line"] == CLEAR
    # The handle is centred on the border and hit on both sides of it.
    box = handle.bounding_box()
    edge = edges["edge"]
    assert abs(box["x"] + box["width"] / 2 - (edge + edges["border"]) / 2) <= 1
    assert box["width"] <= 8
    y = box["y"] + box["height"] / 2
    wait_until(lambda: _hit(page, edge, y) == "Resize Ask", page, timeout=TIMEOUT)
    assert _hit(page, edge - 2, y) == _hit(page, edge + 2, y) == "Resize Ask"

    # Hovered, it shows a line and the resize cursor, and dragging it from the
    # drawer's edge moves that edge as far as the pointer.
    page.mouse.move(edge, y)
    wait_until(lambda: page.evaluate(_DRAWER)["line"] != CLEAR, page, timeout=TIMEOUT)
    assert handle.evaluate("el => getComputedStyle(el).cursor") == "col-resize"
    width = drawer.width
    page.mouse.down()
    page.mouse.move(edge - 100, y, steps=6)
    page.mouse.up()
    wait_until(lambda: abs(drawer.width - (width + 100)) <= 2, page, timeout=TIMEOUT)
    wait_until(
        lambda: abs(page.evaluate(_DRAWER)["edge"] - (edge - 100)) <= 2, page, timeout=TIMEOUT
    )
    edges = page.evaluate(_DRAWER)
    assert abs(edges["content"] - edges["border"]) <= 1


def test_the_side_panels_handle_takes_no_room_beside_the_canvas(page):
    editor, _ids = _editor()
    page.set_viewport_size({"width": 1700, "height": 900})
    serve_component(page, editor)
    handle = page.get_by_role("separator", name="Resize the side panel")
    expect(handle).to_have_attribute("aria-valuenow", "360", timeout=TIMEOUT)
    sidecar = page.locator(".fd-sidecar").bounding_box()
    canvas = page.locator(".react-flow").first.bounding_box()
    # The canvas runs up to the side panel, whose width is the panel's own.
    assert abs(canvas["x"] + canvas["width"] - sidecar["x"]) <= 1
    assert abs(sidecar["width"] - 360) <= 1
    # The handle straddles the edge between them.
    box = handle.bounding_box()
    assert abs(box["x"] + box["width"] / 2 - sidecar["x"]) <= 1 and box["width"] <= 8
    x, y = sidecar["x"], box["y"] + box["height"] / 2
    assert _hit(page, x - 2, y) == _hit(page, x + 2, y) == "Resize the side panel"
