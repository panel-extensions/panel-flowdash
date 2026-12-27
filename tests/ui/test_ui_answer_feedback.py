"""UI tests of feedback on a chat's answers: the card's rating buttons and Admin's Feedback section."""

import pathlib

import pytest
import yaml
from panel.tests.util import wait_until

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.feedback import FEEDBACK_SETTING, feedback_of
from tests._helpers.ui.admin import _serve as _serve_admin
from tests._helpers.ui.answer_card import _ask, _chat, _serve

from .util import DASHBOARD_LOAD_TIMEOUT, SHOTS, _shot

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_an_answer_is_rated_flagged_wrong_with_a_note_and_taken_back(page):
    store = MemoryAssetStore()
    chat = _chat(store)
    apps = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(page, store, f"/asset/{chat.asset_id}", apps, chats=True)
    card = _ask(page)

    def stored():
        return list(feedback_of(store._load_any(chat.asset_id)).values())

    up = card.locator(".answer-feedback-up")
    up.get_by_role("button").click()
    wait_until(lambda: [e["rating"] for e in stored()] == ["up"], page)

    card.locator(".answer-feedback-wrong").get_by_role("button").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("This answer was wrong")
    dialog.get_by_label("What was wrong? (optional)").fill("2015 is missing")
    if SHOTS:
        page.wait_for_timeout(600)
    _shot(page, "feedback-dialog")
    dialog.get_by_role("button", name="Send").click()
    expect(dialog).to_have_count(0)
    wait_until(
        lambda: [(e["rating"], e["note"]) for e in stored()] == [("wrong", "2015 is missing")],
        page,
    )
    expect(card.locator(".answer-feedback-wrong").get_by_role("button")).to_contain_text("flag")
    _shot(page, "feedback-rated")

    card.locator(".answer-feedback-wrong").get_by_role("button").click()
    wait_until(lambda: stored() == [], page)
    expect(page.get_by_role("dialog")).to_have_count(0)


def _store_with_feedback():
    store = MemoryAssetStore()
    chat = store.create_asset("bob", "Wind speeds", kind=CHAT_KIND)
    entry = {
        "by": "bob",
        "title": "Wind by month",
        "summary": "12 rows · from winds",
        "reviewed": False,
    }
    chat.settings = {
        FEEDBACK_SETTING: {
            "r1": {
                "n": {**entry, "rating": "wrong", "at": "2026-12-05T10:00:00+00:00",
                      "question": "How windy is it in May?", "note": "Uses April"},
                "m": {**entry, "rating": "up", "at": "2026-12-04T10:00:00+00:00",
                      "question": "Average speed?", "sql": "SELECT AVG(speed) FROM winds"},
            }
        }
    }  # fmt: skip
    store.save_asset(chat)
    return store, chat


def test_admin_reviews_feedback_and_exports_the_reviewed_as_eval_cases(page, tmp_path):
    store, chat = _store_with_feedback()
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve_admin(page, tmp_path, suffix="/admin/feedback", store=store)
    table = page.locator(".flowdash-admin-feedback")
    expect(table).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    rows = table.locator(".flowdash-admin-row")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("How windy is it in May?")
    expect(rows.first).to_contain_text("Uses April")
    expect(rows.first).to_contain_text("Wrong")
    _shot(page, "feedback-admin")

    rows.first.get_by_role("switch").click()
    expect(rows).to_have_count(1)
    wait_until(
        lambda: feedback_of(store._load_any(chat.asset_id))[("r1", "n")]["reviewed"] is True, page
    )
    expect(page.get_by_text("1 reviewed in all")).to_be_visible()

    with page.expect_download() as download:
        page.get_by_role("button", name="Export reviewed as eval cases").click()
    exported = yaml.safe_load(pathlib.Path(download.value.path()).read_text())
    assert [case["inputs"]["prompts"] for case in exported["cases"]] == [
        ["How windy is it in May?"]
    ]


def test_admin_feedback_is_not_offered_to_someone_not_an_admin(page, tmp_path):
    store, _ = _store_with_feedback()
    _serve_admin(page, tmp_path, suffix="/admin/feedback", admin=False, store=store)
    expect(page.get_by_text("You don't have access to Admin")).to_be_visible()
    expect(page.locator(".flowdash-admin-feedback")).to_have_count(0)
