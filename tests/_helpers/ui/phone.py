import pytest

from tests._helpers.ui.header import _button

expect = pytest.importorskip("playwright.sync_api").expect


PHONE = 390


# The visible buttons and tiles that reach past either side of the window,
# through the shadow roots Panel renders into.
_OFF_SCREEN = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const width = window.innerWidth
  const items = roots.flatMap((r) => [...r.querySelectorAll("button, .flowdash-tile")])
  // The canvas pans, so its nodes may lie beyond the window.
  const onCanvas = (el) => {
    for (let node = el; node; node = node.parentElement || node.getRootNode().host) {
      if (node.classList && node.classList.contains("react-flow")) return true
    }
    return false
  }
  return items.filter((el) => !onCanvas(el)).flatMap((el) => {
    const box = el.getBoundingClientRect()
    if (!box.width || !box.height || getComputedStyle(el).visibility === "hidden") return []
    if (box.left >= -1 && box.right <= width + 1) return []
    return [`${el.getAttribute("aria-label") || el.className} at ${box.left}..${box.right}`]
  })
}"""


def _menu_entries(page):
    _button(page, "More actions").click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    entries = [
        item.inner_text().split("\n")[-1]
        for item in menu.get_by_role("menuitem").all()
        if item.is_visible()
    ]
    page.keyboard.press("Escape")
    expect(menu.filter(visible=True)).to_have_count(0)
    return entries
