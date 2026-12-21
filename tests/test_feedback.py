"""Feedback on a chat's answers: rating cards, storing on the chat, Admin's Feedback section and the eval export."""

import pathlib

import pytest
import yaml

pytest.importorskip("pydantic_ai")

from panel_flowdash import MemoryAssetStore, ai, app as app_module, audit
from panel_flowdash.admin.feedback import FeedbackAdmin
from panel_flowdash.admin.form import using_app
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    AssetConflictError,
    AssetStoreError,
)
from panel_flowdash.feedback import (
    FEEDBACK_SETTING,
    FeedbackItem,
    all_feedback,
    feedback_of,
    rate,
    set_reviewed,
    to_eval_case,
    to_eval_cases,
)
from panel_flowdash.project import Project
from panel_flowdash.ui.answer_feedback import AnswerFeedback
from tests._helpers.chat_answers_persist import _ask, _open


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(audit, "_TRAILS", {})
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})


def _feedback_entries(app):
    return [e for e in app._audit_trail().entries() if e["kind"] == "feedback"]


async def test_a_rating_is_stored_on_the_chat_with_what_the_admin_needs(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    feed = app._editor.explore_feed
    card = feed._answer_card(app._agent_session.explorations.exploration(), run, "twice")
    assert card.feedback is not None

    card.feedback.rate("wrong", "  It should be in km/h ")

    (stored,) = feedback_of(store._load_any(chat_id)).items()
    assert stored[0] == (run, "twice")
    entry = stored[1]
    assert entry["rating"] == "wrong" and entry["note"] == "It should be in km/h"
    assert entry["by"] == "alice" and entry["question"] == "How windy is it?"
    assert entry["title"] == card.title and entry["summary"] == card.summary
    assert entry["reviewed"] is False
    assert card.feedback.rating == "wrong"
    # The open chat keeps the stored revision, so saving it later does not conflict.
    assert app._editor.dashboard.revision == store._load_any(chat_id).revision
    (logged,) = _feedback_entries(app)
    assert logged["action"] == "rated" and logged["rating"] == "wrong"
    assert logged["person"] == "alice" and logged["asset"] == chat_id


async def test_an_answer_card_takes_the_editors_column_labels_unless_the_feed_has_its_own(
    monkeypatch,
):
    app, _, run = await _ask(MemoryAssetStore(), monkeypatch)
    feed = app._editor.explore_feed
    exploration = app._agent_session.explorations.exploration()
    app._editor.column_labels = {"speed": "Wind speed"}.get
    assert feed._answer_card(exploration, run, "twice").column_labels("speed") == "Wind speed"

    feed.column_labels = {"speed": "Speed (m/s)"}.get
    assert feed._answer_card(exploration, run, "again").column_labels("speed") == "Speed (m/s)"


async def test_rating_again_replaces_it_and_pressing_it_again_takes_it_back(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    editor = app._editor
    rate(editor, run, "twice", "down")
    set_reviewed(store, chat_id, run, "twice", True, "admin")
    rate(editor, run, "twice", "up")
    entry = feedback_of(store._load_any(chat_id))[(run, "twice")]
    assert entry["rating"] == "up" and entry["reviewed"] is False
    rate(editor, run, "twice", None)
    assert feedback_of(store._load_any(chat_id)) == {}
    assert [e["action"] for e in _feedback_entries(app)] == ["rated", "rated", "withdrew"]


async def test_rating_keeps_the_chats_answers_and_other_settings(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    before = store._load_any(chat_id)
    rate(app._editor, run, "twice", "up")
    rate(app._editor, run, "again", "down")
    after = store._load_any(chat_id)
    assert [i.instance_id for i in after.items] == [i.instance_id for i in before.items]
    assert set(feedback_of(after)) == {(run, "twice"), (run, "again")}


async def test_an_unknown_rating_or_a_dashboard_is_refused(monkeypatch):
    store = MemoryAssetStore()
    app, _, run = await _ask(store, monkeypatch)
    with pytest.raises(ValueError, match="Unknown rating"):
        rate(app._editor, run, "twice", "meh")
    dashboard = store.create_asset("alice", "Fleet")
    app._load_dashboard_sync(dashboard.asset_id)
    with pytest.raises(ValueError, match="only be rated in a chat"):
        rate(app._editor, run, "twice", "up")


async def test_the_host_hook_attaches_its_context_and_a_failing_one_is_left_out(monkeypatch):
    seen = []

    def context(rating):
        seen.append(rating)
        return {"inputs": {"fixture": "winds"}, "tables": ["winds"]}

    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch, feedback_context=context)
    rate(app._editor, run, "twice", "up", answer={"question": "How windy?", "sql": "SELECT 1"})
    (call,) = seen
    assert call["asset_id"] == chat_id and call["run"] == run and call["node"] == "twice"
    assert call["rating"] == "up" and call["sql"] == "SELECT 1"
    entry = feedback_of(store._load_any(chat_id))[(run, "twice")]
    assert entry["context"] == {"inputs": {"fixture": "winds"}, "tables": ["winds"]}

    def broken(_rating):
        raise RuntimeError("no context today")

    app._editor.context["flowdash.feedback"].context = broken
    rate(app._editor, run, "again", "down")
    entry = feedback_of(store._load_any(chat_id))[(run, "again")]
    assert entry["rating"] == "down" and "context" not in entry


async def test_a_reopened_chat_shows_its_ratings_on_the_cards(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    rate(app._editor, run, "twice", "wrong", "Off by a factor of two")
    app, feed = _open(store, monkeypatch, chat_id)
    exploration = app._agent_session.explorations.exploration()
    card = feed._answer_card(exploration, run, "twice")
    assert card.feedback.rating == "wrong" and card.feedback.note == "Off by a factor of two"
    assert feed._answer_card(exploration, run, "again").feedback.rating is None


async def test_answers_in_a_read_only_chat_have_no_rating_buttons(monkeypatch):
    store = MemoryAssetStore()
    app, _, run = await _ask(store, monkeypatch)
    feed = app._editor.explore_feed
    exploration = app._agent_session.explorations.exploration()
    app._editor.read_only = True
    assert feed._answer_card(exploration, run, "twice").feedback is None


async def test_answers_explored_beside_a_dashboard_have_no_rating_buttons(monkeypatch):
    store = MemoryAssetStore()
    app, _, run = await _ask(store, monkeypatch)
    feed = app._editor.explore_feed
    exploration = app._agent_session.explorations.exploration()
    app._editor.dashboard.kind = DASHBOARD_KIND
    assert feed._answer_card(exploration, run, "twice").feedback is None


async def test_a_rating_the_store_refuses_is_not_shown_or_logged(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    feed = app._editor.explore_feed
    card = feed._answer_card(app._agent_session.explorations.exploration(), run, "twice")

    def refuse(model):
        raise AssetStoreError("disk full")

    monkeypatch.setattr(store, "save_asset", refuse)
    with pytest.raises(ValueError, match="could not be saved"):
        rate(app._editor, run, "twice", "up")
    card.feedback.rate("down")
    assert card.feedback.rating is None
    assert feedback_of(store._load_any(chat_id)) == {}
    assert feedback_of(app._editor.dashboard) == {}
    assert _feedback_entries(app) == []


async def test_rating_is_refused_once_the_chat_is_given_to_someone_else(monkeypatch):
    store = MemoryAssetStore()
    app, chat_id, run = await _ask(store, monkeypatch)
    assert store.set_owner(chat_id, "bob")
    with pytest.raises(ValueError, match="no longer rate"):
        rate(app._editor, run, "twice", "up")
    assert feedback_of(store._load_any(chat_id)) == {}
    assert _feedback_entries(app) == []


def test_the_buttons_rate_take_back_and_ask_for_a_note_when_wrong():
    calls = []
    widget = AnswerFeedback(lambda rating, note: calls.append((rating, note)))
    widget.buttons["up"].clicks += 1
    assert widget.rating == "up" and calls == [("up", "")]
    assert widget.buttons["up"].icon == "thumb_up"
    widget.buttons["up"].clicks += 1
    assert widget.rating is None and calls[-1] == (None, "")
    widget.buttons["wrong"].clicks += 1
    assert widget.dialog.open and widget.rating is None
    widget.note_input.value = "Wrong year"
    widget.send.clicks += 1
    assert not widget.dialog.open
    assert widget.rating == "wrong" and widget.note == "Wrong year"
    assert calls[-1] == ("wrong", "Wrong year")
    assert widget.buttons["wrong"].icon == "flag"
    assert widget.buttons["up"].icon == "thumb_up_off_alt"
    widget.buttons["down"].clicks += 1
    assert widget.rating == "down" and widget.note == ""
    widget.buttons["wrong"].clicks += 1
    assert widget.note_input.value == ""
    widget.note_input.value = "Typed, then cleared"
    widget.note_input.value = ""
    widget.send.clicks += 1
    assert widget.rating == "wrong" and calls[-1] == ("wrong", "")


def test_cancel_leaves_the_rating_and_a_refused_one_is_not_shown():
    def refuse(rating, note):
        raise PermissionError("read-only")

    widget = AnswerFeedback(refuse, rating="up")
    widget.buttons["wrong"].clicks += 1
    widget.cancel.clicks += 1
    assert not widget.dialog.open and widget.rating == "up"
    widget.buttons["down"].clicks += 1
    assert widget.rating == "up"


def _chat_with_feedback(store, user, title, entries):
    chat = store.create_asset(user, title, kind=CHAT_KIND)
    nested = {}
    for (run, node), entry in entries.items():
        nested.setdefault(run, {})[node] = entry
    chat.settings = {FEEDBACK_SETTING: nested}
    store.save_asset(chat)
    return chat


def _entry(rating, at, **fields):
    return {
        "rating": rating,
        "at": at,
        "by": "alice",
        "title": "Wind",
        "reviewed": False,
        **fields,
    }


def test_all_feedback_lists_every_chats_newest_first_and_skips_bad_entries():
    store = MemoryAssetStore()
    _chat_with_feedback(store, "alice", "A", {("r1", "n"): _entry("up", "2026-12-01T10:00:00")})
    _chat_with_feedback(
        store,
        "bob",
        "B",
        {
            ("r2", "n"): _entry("wrong", "2026-12-03T10:00:00", note="Bad"),
            ("r2", "m"): {"rating": "meh"},
        },
    )
    items = all_feedback(store)
    assert [(i.chat_title, i.rating, i.owner) for i in items] == [
        ("B", "wrong", "bob"),
        ("A", "up", "alice"),
    ]


def test_marking_reviewed_retries_a_conflicting_save(monkeypatch):
    store = MemoryAssetStore()
    chat = _chat_with_feedback(store, "alice", "A", {("r1", "n"): _entry("up", "2026-12-01")})
    save = store.save_asset
    failed = []

    def flaky(model):
        if not failed:
            failed.append(True)
            raise AssetConflictError(model.asset_id, 1, 2)
        save(model)

    monkeypatch.setattr(store, "save_asset", flaky)
    item = set_reviewed(store, chat.asset_id, "r1", "n", True, "root")
    assert failed and item.reviewed and item.reviewed_by == "root" and item.reviewed_at
    assert feedback_of(store._load_any(chat.asset_id))[("r1", "n")]["reviewed"] is True
    assert set_reviewed(store, chat.asset_id, "r1", "gone", True, "root") is None
    assert set_reviewed(store, "nope", "r1", "n", True, "root") is None


def _item(rating, **fields):
    base = dict(
        asset_id="c1",
        chat_title="Wind speeds",
        owner="alice",
        run="r1",
        node="n",
        rating=rating,
        by="alice",
        at="2026-12-05T09:00:00+00:00",
        question="How windy is it in May?",
        title="Wind in May",
        sql="SELECT AVG(speed) FROM winds",
        reviewed=True,
    )
    return FeedbackItem(**{**base, **fields})


def test_a_helpful_answer_becomes_a_case_with_its_sql_as_gold():
    case = to_eval_case(_item("up"))
    assert case["name"].startswith("how_windy_is_it_in_may_")
    assert case["inputs"] == {"prompts": ["How windy is it in May?"]}
    assert case["metadata"] == {"gold_sql": "SELECT AVG(speed) FROM winds"}


def test_a_wrong_answer_has_no_gold_and_the_hosts_context_fills_the_case():
    item = _item(
        "wrong",
        context={"inputs": {"fixture": "winds"}, "expected": {"answer_contains": "12"}},
    )
    case = to_eval_case(item)
    assert case["inputs"] == {"prompts": ["How windy is it in May?"], "fixture": "winds"}
    assert case["metadata"] == {"answer_contains": "12"}


def test_the_export_is_a_dataset_file_with_the_ratings_as_comments():
    text = to_eval_cases([_item("up"), _item("wrong", node="m", note="Uses April\nnot May")])
    data = yaml.safe_load(text)
    assert data["name"] == "flowdash_feedback"
    assert [sorted(c) for c in data["cases"]] == [
        ["inputs", "metadata", "name"],
        ["inputs", "name"],
    ]
    assert len({c["name"] for c in data["cases"]}) == 2
    assert "# Wrong, by alice on 2026-12-05, in chat Wind speeds" in text
    assert "# Note: Uses April not May" in text
    assert text.count("# No fixture: set inputs.fixture") == 2
    hosted = to_eval_cases([_item("up", context={"inputs": {"fixture": "winds"}})])
    assert "# No fixture" not in hosted
    named = to_eval_cases([_item("up", by="Eve\nname: injected")])
    assert yaml.safe_load(named)["name"] == "flowdash_feedback"
    assert "# Helpful, by Eve name: injected on" in named
    assert yaml.safe_load(to_eval_cases([])) == {"name": "flowdash_feedback", "cases": []}


def test_the_export_loads_as_a_pydantic_evals_dataset():
    pydantic_evals = pytest.importorskip("pydantic_evals")
    from dataclasses import dataclass, field

    @dataclass
    class Inputs:
        prompts: list[str]
        fixture: str = "sales"

    @dataclass
    class Expected:
        status: str = "success"
        gold_sql: str | None = None
        extra: dict = field(default_factory=dict)

    dataset = pydantic_evals.Dataset[Inputs, object, Expected].from_text(
        to_eval_cases([_item("up")]), fmt="yaml"
    )
    (case,) = dataset.cases
    assert case.inputs.prompts == ["How windy is it in May?"]
    assert case.metadata.gold_sql == "SELECT AVG(speed) FROM winds"


def _admin(store, admin=True):
    app = app_module.FlowDashApp(registry={}, store=store)
    app._is_admin = app._admin_possible = app._admin_by_token = admin
    return app


def _two_chats(store):
    _chat_with_feedback(
        store,
        "alice",
        "Wind speeds",
        {
            ("r1", "n"): _entry("up", "2026-12-01T10:00:00", question="How windy?"),
            ("r1", "m"): _entry("wrong", "2026-12-02T10:00:00", note="Wrong units"),
        },
    )
    _chat_with_feedback(store, "bob", "Rain", {("r2", "n"): _entry("down", "2026-12-03")})


def test_admin_feedback_lists_filters_and_fills_every_column():
    store = MemoryAssetStore()
    _two_chats(store)
    app = _admin(store)
    with using_app(app):
        section = FeedbackAdmin(Project(None))
    assert [i.rating for i in section.filtered()] == ["down", "wrong", "up"]
    keys = set().union(*section._table.object)
    assert [c["key"] for c in section._table.columns if c["key"] not in keys] == []
    section.rating = "wrong"
    assert [i.note for i in section.filtered()] == ["Wrong units"]
    section.param.update(rating="", state="reviewed")
    assert section.filtered() == []
    assert "0 reviewed in all" in section._count.object


def test_admin_marks_items_reviewed_logs_it_and_exports_only_reviewed_ones():
    store = MemoryAssetStore()
    _two_chats(store)
    app = _admin(store)
    with using_app(app):
        section = FeedbackAdmin(Project(None))
    wrong = next(i for i in section.filtered() if i.rating == "wrong")
    section._on_edit(wrong.key, "reviewed", True)
    assert [i.rating for i in section.filtered()] == ["down", "up"]
    stored = feedback_of(store._load_any(wrong.asset_id))[(wrong.run, wrong.node)]
    assert stored["reviewed"] is True and stored["reviewed_by"] == app._identity.user
    exported = yaml.safe_load(section._cases_file().getvalue())
    assert len(exported["cases"]) == 1
    actions = [e["action"] for e in app._audit_trail().entries() if e["kind"] == "feedback"]
    assert actions == ["reviewed", "exported"]
    section._on_edit(wrong.key, "reviewed", False)
    assert len(section.filtered()) == 3


def test_admin_says_when_marking_reviewed_fails_or_the_item_is_gone(monkeypatch):
    store = MemoryAssetStore()
    _two_chats(store)
    app = _admin(store)
    with using_app(app):
        section = FeedbackAdmin(Project(None))
    wrong = next(i for i in section.filtered() if i.rating == "wrong")

    def refuse(model):
        raise AssetStoreError("disk full")

    save = store.save_asset
    monkeypatch.setattr(store, "save_asset", refuse)
    assert section.review(wrong.key) is None
    assert section._alert.visible and "disk full" in section._alert.object
    monkeypatch.setattr(store, "save_asset", save)
    assert store.delete_asset("alice", wrong.asset_id)
    assert section.review(wrong.key) is None
    assert section._alert.visible and "gone" in section._alert.object
    assert [e for e in app._audit_trail().entries() if e["kind"] == "feedback"] == []


def test_admin_feedback_opens_only_the_admins_own_chats():
    store = MemoryAssetStore()
    _two_chats(store)
    app = _admin(store)
    with using_app(app):
        section = FeedbackAdmin(Project(None))
    by_owner = {row["chat"]["secondary"]: row["open"] for row in section._table.object}
    assert all(button is None for button in by_owner.values())
    mine = _chat_with_feedback(
        store, app._identity.user, "Mine", {("r3", "n"): _entry("up", "2026-12-04")}
    )
    section.refresh()
    row = next(r for r in section._table.object if r["chat"]["text"] == "Mine")
    assert row["open"]["action"] == "open"
    navigated = []
    monkey = navigated.append
    app._navigate_to = lambda path, *args, **kw: monkey(path)
    section._on_action(row["id"], "open")
    assert navigated == [f"/asset/{mine.asset_id}"]


def test_admin_feedback_shows_nothing_to_someone_no_longer_an_admin():
    store = MemoryAssetStore()
    _two_chats(store)
    app = _admin(store, admin=False)
    with using_app(app):
        section = FeedbackAdmin(Project(None))
    assert section.filtered() == [] and section._alert.visible
    assert section._cases_file().getvalue() == ""
    assert section.review("c1:r1:n") is None


def test_feedback_is_a_section_of_admin_and_a_kind_of_audit_entry():
    from panel_flowdash.admin.audit import describe
    from panel_flowdash.admin.page import admin_sections

    assert "feedback" in [s.name for s in admin_sections()]
    assert audit.KINDS["feedback"] == "Feedback"
    text = describe({"kind": "feedback", "action": "rated", "rating": "wrong", "note": "Bad"})
    assert text == "rated wrong: “Bad”"
    assert describe({"kind": "feedback", "action": "exported", "count": 2}) == "exported 2 items"
