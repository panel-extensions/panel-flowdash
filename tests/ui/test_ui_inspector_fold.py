"""UI test: the inspector folded beside the assistant lays its text out at full width once unfolded."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.auth import resolve_identity
from panel_flowdash.ui.command_palette import PLACEHOLDER
from panel_flowdash.ui.sidecar import SHARED_SLOT_BELOW
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app

from .util import ask_button, open_assistant, stable_box

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Measure only the inspector. The closed Ask drawer still has text boxes offscreen.
_NARROWEST_TEXT = """(sidecar) => {
  const roots = [sidecar.shadowRoot || sidecar]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  let narrowest = null
  for (const root of roots) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = node.textContent.trim()
      if (text.length < 4) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      const box = range.getBoundingClientRect()
      if (box.width === 0) continue
      if (node.parentElement.closest(".material-icons, .MuiIcon-root")) continue
      if (narrowest === null || box.width < narrowest.width) narrowest = {text, width: box.width}
    }
  }
  return narrowest
}"""


# Narrower than SHARED_SLOT_BELOW, where opening the assistant folds the inspector.
_WIDTH = SHARED_SLOT_BELOW - 100


def test_inspector_text_is_not_squeezed_after_folding_beside_the_assistant(page):
    page.set_viewport_size({"width": _WIDTH, "height": 1000})
    store = MemoryAssetStore()
    dash = store.create_asset(resolve_identity().user, "Wind fleet").asset_id
    apps = []
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}?edit=true&view=dataflow", apps, agent=agent)
    inspector = apps[0]._editor._inspector

    open_assistant(page)
    wait_until(lambda: inspector.collapsed, page, timeout=10000)
    page.keyboard.press("ControlOrMeta+k")
    search = page.get_by_role("combobox", name=PLACEHOLDER)
    search.press_sequentially("note")
    page.get_by_role("option", name="Note Add to this dashboard").click()
    expect(page.locator(".react-flow__node")).to_have_count(1)
    ask_button(page).click()
    wait_until(lambda: not inspector.collapsed, page, timeout=10000)
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_text("Issues", exact=True)).to_be_visible()
    stable_box(sidecar, page)

    narrowest = sidecar.evaluate(_NARROWEST_TEXT)
    assert narrowest["width"] >= 30, narrowest
