"""UI tests that switching an answer card's tab or showing more of its rows keeps the card in the chat's view."""

import json

import pytest
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from tests._helpers.ui.answer_card import _chat, _serve, expect

from ..answer_components import CHART_CALLS
from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, _shot

pytest.importorskip("playwright")

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]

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


def _settle(page, el):
    """Wait until the chat holding *el* stops following its latest answer, as a reader would."""

    def settled():
        nudged = el.evaluate(NUDGE)
        page.wait_for_timeout(300)
        return el.evaluate(SCROLLED) == nudged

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


def test_a_card_taller_than_the_chat_shows_its_top(page):
    _serve_chat(page, 720)
    card = _ask_many(page, 3)
    _settle(page, card)
    card.locator(".pa-answer-card-tabs").get_by_role("button", name="Data").click()
    wait_until(lambda: _top_aligned(card), page)
    expect(card.locator(".pa-answer-card-title")).to_be_in_viewport()
    _shot(page, "in-view-taller")


def test_showing_more_rows_keeps_the_card_in_view(page):
    _serve_chat(page, 900)
    card = _ask_many(page, 3)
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
