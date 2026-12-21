"""UI tests that switching an answer card's tab or showing more of its rows keeps the card in the chat's view."""

import json
from importlib.metadata import version

import panel as pn
import pytest
from packaging.version import Version
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from tests._helpers.ui.answer_card import _chat, _serve, expect

from ..answer_components import CHART_CALLS
from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, _shot

pytest.importorskip("playwright")

pytestmark = [
    pytest.mark.skipif(
        "keep_in_view" not in pn.ui.Feed.param,
        reason="needs panel-material-ui with Feed.keep_in_view (panel-material-ui#918)",
    ),
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]

# panel-material-ui 0.18.0's Feed pins the latest message to its bottom when the
# reader resizes it, so a card that grows past the chat or swaps its content is
# left partly out of view. Strict, so the marker goes once 0.18.1 has the fix.
KEEP_IN_VIEW_RESIZE_BUG = pytest.mark.xfail(
    Version(Version(version("panel-material-ui")).base_version) < Version("0.18.1"),
    reason="panel-material-ui 0.18.0 doesn't keep a resized latest message in view "
    "(https://github.com/panel-extensions/panel-material-ui/pull/922)",
    strict=True,
)

# The top and bottom of *el* and of the area its scrolling ancestors and the
# window leave visible, across Panel's shadow roots.
VISIBLE = """(el) => {
  const box = el.getBoundingClientRect()
  let top = 0, bottom = window.innerHeight
  let node = el
  while (node) {
    node = node.parentElement || node.getRootNode().host
    if (!node) break
    const style = getComputedStyle(node)
    if (/(auto|scroll)/.test(style.overflowY)) {
      const rect = node.getBoundingClientRect()
      top = Math.max(top, rect.top)
      bottom = Math.min(bottom, rect.bottom)
    }
  }
  return [box.top, box.bottom, top, bottom]
}"""


# How far the chat holding *el* is scrolled.
SCROLLED = """(el) => {
  let node = el
  while ((node = node.parentElement || node.getRootNode().host)) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) return node.scrollTop
  }
}"""


def _in_view(card):
    top, bottom, view_top, view_bottom = card.evaluate(VISIBLE)
    return view_top - 1 <= top and bottom <= view_bottom + 1


def _top_aligned(card):
    top, bottom, view_top, view_bottom = card.evaluate(VISIBLE)
    return view_top <= top <= view_top + 10 and bottom > view_bottom


# Scroll the chat holding *el* up by a pixel and return where it is.
NUDGE = """(el) => {
  let node = el
  while ((node = node.parentElement || node.getRootNode().host)) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) {
      node.scrollTop -= 1
      return node.scrollTop
    }
  }
}"""


# Whether the chat holding *el* and *el* keep their size and place for *frames*
# animation frames in a row, sampled for at most twice as many.
STILL = """async (el, frames) => {
  let box = el
  while ((box = box.parentElement || box.getRootNode().host)) {
    if (/(auto|scroll)/.test(getComputedStyle(box).overflowY)) break
  }
  const sample = () => JSON.stringify([box.scrollHeight, box.scrollTop, el.getBoundingClientRect()])
  let last = sample(), still = 0
  for (let i = 0; i < 2 * frames && still < frames; i++) {
    await new Promise(requestAnimationFrame)
    const now = sample()
    still = now === last ? still + 1 : 0
    last = now
  }
  return still >= frames
}"""


def _settle(page, el):
    """Wait until the chat holding *el* stops following its latest answer, as a reader would.

    While it follows, a chat whose content overflows undoes a scroll. One whose
    content fits shows no such sign, so the answer also has to keep still for
    about a second, longer than the chat follows an answer that has stopped moving.
    """

    def settled():
        nudged = el.evaluate(NUDGE)
        page.wait_for_timeout(300)
        return el.evaluate(SCROLLED) == nudged and el.evaluate(STILL, 60)

    wait_until(settled, page, timeout=10000)


def _place(page, el, block):
    """Scroll *el* into view at *block* once the chat has stopped following its latest answer."""

    def placed():
        el.evaluate(f"el => {{ el.scrollIntoView({{block: '{block}'}}) }}")
        page.wait_for_timeout(600)
        return _in_view(el)

    wait_until(placed, page, timeout=10000)


def _serve_chat(page, height):
    store = MemoryAssetStore()
    chat = _chat(store)
    page.set_viewport_size({"width": 1280, "height": height})
    _serve(page, store, f"/asset/{chat.asset_id}", [], calls=CALLS, chats=True)


def _calls(n):
    """The chart answer's calls with node names of their own for the *n*-th question."""
    calls = []
    for tool, args in CHART_CALLS:
        text = json.dumps(args)
        for name in ("turbines", "capacity_by_year", "capacity_chart"):
            text = text.replace(f'"{name}"', f'"{name}_{n}"').replace(f'"{name}.', f'"{name}_{n}.')
        calls.append((tool, json.loads(text)))
    return tuple(calls)


QUESTIONS = ("first", "second", "third")
CALLS = {word: _calls(i) for i, word in enumerate(QUESTIONS)}


def _ask_many(page, n):
    explore = page.locator(".flowdash-explore")
    expect(explore).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer = explore.locator("textarea").first
    cards = page.locator(".pa-answer-card-inner")
    for i in range(n):
        composer.fill(f"How much new capacity came online each year, {QUESTIONS[i]} try?")
        composer.press("Enter")
        expect(cards).to_have_count(i + 1, timeout=AGENT_RUN_TIMEOUT)
    return cards.last


def test_switching_the_last_answers_tab_keeps_the_whole_card_in_view(page):
    _serve_chat(page, 900)
    card = _ask_many(page, 3)
    _settle(page, card)
    assert _in_view(card)
    buttons = card.locator(".pa-answer-card-tabs")
    for name in ("Data", "SQL", "Data", "Chart"):
        buttons.get_by_role("button", name=name).click()
        expect(buttons.get_by_role("button", name=name)).to_have_attribute("aria-pressed", "true")
        wait_until(lambda: _in_view(card), page)
        _shot(page, f"in-view-{name}")


@KEEP_IN_VIEW_RESIZE_BUG
def test_a_card_taller_than_the_chat_shows_its_top(page):
    _serve_chat(page, 720)
    card = _ask_many(page, 3)
    _settle(page, card)
    card.locator(".pa-answer-card-tabs").get_by_role("button", name="Data").click()
    wait_until(lambda: _top_aligned(card), page)
    expect(card.locator(".pa-answer-card-title")).to_be_in_viewport()
    _shot(page, "in-view-taller")


# With one answer the chat's content fits it until the card grows.
@KEEP_IN_VIEW_RESIZE_BUG
@pytest.mark.parametrize("answers", [1, 3])
def test_showing_more_rows_keeps_the_card_in_view(page, answers):
    _serve_chat(page, 900)
    card = _ask_many(page, answers)
    _settle(page, card)
    card.locator(".pa-answer-card-tabs").get_by_role("button", name="Data").click()
    wait_until(lambda: _in_view(card), page)
    foot = card.locator(".pa-answer-table-foot-text")
    # All 13 rows make the card taller than the chat, so its top shows.
    card.get_by_role("button", name="Show more").click()
    expect(foot).to_have_text("13 rows")
    wait_until(lambda: _top_aligned(card), page)
    _shot(page, "in-view-show-more")
    card.get_by_role("button", name="Show less").click()
    expect(foot).to_have_text("Showing 10 of 13 rows")
    wait_until(lambda: _in_view(card), page)


def test_a_card_already_in_view_does_not_scroll_the_chat(page):
    _serve_chat(page, 900)
    _ask_many(page, 3)
    first = page.locator(".pa-answer-card-inner").first
    _place(page, first, "center")
    before = first.evaluate(SCROLLED)
    first.locator(".pa-answer-card-tabs").get_by_role("button", name="SQL").click()
    expect(first.locator(".pa-answer-card-sql")).to_be_visible()
    page.wait_for_timeout(800)
    assert first.evaluate(SCROLLED) == before
    assert _in_view(first)


def test_the_readers_own_scrolling_wins(page):
    _serve_chat(page, 900)
    _ask_many(page, 3)
    # The first answer, far from the end of the chat that follows the latest one.
    first = page.locator(".pa-answer-card-inner").first
    _place(page, first, "end")
    box = first.bounding_box()
    first.locator(".pa-answer-card-tabs").get_by_role("button", name="Data").click()
    page.mouse.move(box["x"] + 20, box["y"] + 20)
    page.mouse.wheel(0, -200)
    expect(first.locator(".pa-answer-card-data")).to_be_visible()
    page.wait_for_timeout(1000)
    assert not _in_view(first)


@KEEP_IN_VIEW_RESIZE_BUG
@pytest.mark.parametrize("height", [807, 830, 860])
def test_a_card_that_nearly_fills_the_chat_has_both_edges_in_view(page, height):
    _serve_chat(page, height)
    card = _ask_many(page, 3)
    _settle(page, card)
    buttons = card.locator(".pa-answer-card-tabs")
    for name in ("SQL", "Data", "SQL", "Data"):
        buttons.get_by_role("button", name=name).click()
        expect(buttons.get_by_role("button", name=name)).to_have_attribute("aria-pressed", "true")
        wait_until(lambda: _in_view(card), page)
        # Longer than the retry interval, so a reveal that undid itself shows.
        page.wait_for_timeout(1500)
        assert _in_view(card), card.evaluate(VISIBLE)


ACTIVE = """() => {
  let node = document.activeElement
  while (node && node.shadowRoot && node.shadowRoot.activeElement) node = node.shadowRoot.activeElement
  return node
}"""


def test_tabbing_on_after_a_switch_keeps_the_focused_control_in_view(page):
    _serve_chat(page, 900)
    _ask_many(page, 3)
    first = page.locator(".pa-answer-card-inner").first
    _place(page, first, "end")
    first.locator(".pa-answer-card-tabs").get_by_role("button", name="Data").click()
    expect(first.locator(".pa-answer-card-data")).to_be_visible()
    page.wait_for_timeout(1000)
    # Past the first card's controls, focus lands on the next answer's.
    for _ in range(40):
        page.keyboard.press("Tab")
        focused = page.evaluate_handle(ACTIVE)
        if focused.evaluate("(el, card) => !card.contains(el)", first.element_handle()):
            break
    page.wait_for_timeout(1500)
    focused = page.evaluate_handle(ACTIVE)
    top, bottom, view_top, view_bottom = focused.evaluate(VISIBLE)
    assert view_top - 1 <= top and bottom <= view_bottom + 1, (top, bottom, view_top, view_bottom)


def test_a_click_in_another_chat_on_the_page_is_left_alone(page):
    _serve_chat(page, 900)
    _ask_many(page, 1)
    page.evaluate(
        """() => {
          const box = document.createElement("div")
          box.id = "other-chat"
          box.style.cssText = "position:fixed;top:0;right:0;width:200px;height:120px;overflow-y:auto;overflow-anchor:none;background:white;z-index:9999"
          box.innerHTML = '<div class="chat-message"><button id="grow">grow</button><div id="more"></div></div><div style="height:600px"></div>'
          document.body.appendChild(box)
          document.getElementById("grow").onclick = () => {
            document.getElementById("more").style.height = "400px"
          }
          box.scrollTop = 300
        }"""
    )
    page.evaluate("document.getElementById('grow').click()")
    page.wait_for_timeout(1000)
    assert page.evaluate("document.getElementById('other-chat').scrollTop") == 300


def test_a_new_turn_after_a_switch_is_left_to_the_feed(page):
    _serve_chat(page, 900)
    _ask_many(page, 2)
    cards = page.locator(".pa-answer-card-inner")
    _settle(page, cards.last)
    explore = page.locator(".flowdash-explore")
    composer = explore.locator("textarea").first
    composer.fill("How much new capacity came online each year, third try?")
    composer.press("Enter")
    # Clicked straight after Enter, before the browser has heard that the reply runs.
    tabs = cards.nth(1).locator(".pa-answer-card-tabs")
    data = tabs.get_by_role("button", name="Data")
    data.scroll_into_view_if_needed()
    data.click()
    expect(data).to_have_attribute("aria-pressed", "true")
    expect(cards).to_have_count(3, timeout=AGENT_RUN_TIMEOUT)
    last = cards.last
    # The feed shows its newest answer and the earlier switch does not pull it back.
    wait_until(lambda: _in_view(last), page, timeout=10000)
    page.wait_for_timeout(2000)
    assert _in_view(last), last.evaluate(VISIBLE)


# Grow the last message of the chat holding *el* by *height* pixels and pin the
# chat to its end, as the feed does while a new answer renders.
GROW_LAST = """(el, height) => {
  let box = el
  while ((box = box.parentElement || box.getRootNode().host)) {
    if (/(auto|scroll)/.test(getComputedStyle(box).overflowY)) break
  }
  const messages = []
  const collect = (root) => {
    for (const node of root.querySelectorAll("*")) {
      if (node.matches(".chat-message")) messages.push(node)
      if (node.shadowRoot) collect(node.shadowRoot)
    }
  }
  collect(box.shadowRoot || box)
  const spacer = document.createElement("div")
  spacer.style.height = `${height}px`
  messages[messages.length - 1].appendChild(spacer)
  box.scrollTop = box.scrollHeight
}"""


# How far the chat holding *el* is from its end.
FROM_END = """(el) => {
  let node = el
  while ((node = node.parentElement || node.getRootNode().host)) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) {
      return node.scrollHeight - node.clientHeight - node.scrollTop
    }
  }
}"""


@pytest.mark.parametrize("key", [False, True])
def test_an_older_switch_does_not_pull_back_a_newer_answer_still_rendering(page, key):
    _serve_chat(page, 900)
    _ask_many(page, 3)
    cards = page.locator(".pa-answer-card-inner")
    _settle(page, cards.last)
    second = cards.nth(1)
    data = second.locator(".pa-answer-card-tabs").get_by_role("button", name="Data")
    data.scroll_into_view_if_needed()
    if key:
        data.focus()
        page.keyboard.press("Enter")
    else:
        data.click()
    # The newest answer grows below once the reply is no longer running and
    # the feed follows it, before the switched card has changed its size.
    second.evaluate(GROW_LAST, 500)
    expect(data).to_have_attribute("aria-pressed", "true")
    expect(second.locator(".pa-answer-card-data")).to_be_visible()
    page.wait_for_timeout(1500)
    assert second.evaluate(FROM_END) <= 1
