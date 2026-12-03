"""Answers and components added to reports: from a chat, from Explore and from the palette."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND, AssetItem, Permission
from panel_flowdash.home import ADD_TARGET_SETTING, MADE_SETTING
from panel_flowdash.ui.chat_dashboards import NEW_DASHBOARD, NEW_REPORT

from .test_agent_tools import _app
from .test_chat_to_dashboard import _TWO_ANSWERS, _agent, _card, _chat, _feed, _nodes


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture
def store():
    from panel_flowdash import MemoryAssetStore

    return MemoryAssetStore()


def _shown(model):
    return [block.get("node") or block.get("heading") for block in model.report["blocks"]]


async def test_an_answer_goes_to_a_new_report_named_from_its_question(store, monkeypatch):
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    model, name = await ops.add_to_other(run, "twice", kind=REPORT_KIND)
    assert name == "twice"
    stored = store._load_any(model.asset_id)
    assert stored.kind == REPORT_KIND and stored.title == "How windy is it?"
    assert _nodes(stored) == ["n", "twice"]
    assert [(e.source, e.target) for e in stored.edges] == [("n", "twice")]
    # The answer is a block at the end of the report, and a report keeps no tile layout.
    assert _shown(stored) == ["twice"]
    assert stored.tile_layout == []
    (turn,) = stored.turns
    assert stored.report["blocks"][0]["origin"] == turn.id
    chat_id = app._editor.dashboard.asset_id
    answer = ops.answer(chat_id, run, "twice")
    assert (answer.added_to, answer.added_to_kind) == (model.asset_id, REPORT_KIND)
    feed = app._editor.explore_feed
    card = _card(feed, run, "twice")
    arguments = feed._openable_as(REPORT_KIND, card)
    assert arguments == {"asset_id": model.asset_id, "kind": REPORT_KIND}
    assert feed._openable_as("dashboard", card) is None
    assert await feed.actions.invoke("open_added", arguments) == "Opening the report."
    # A reloaded chat still knows the answer went to a report.
    reloaded = _app(store, monkeypatch, user="alice", agent=_agent(), chats=True)
    reloaded._load_dashboard_sync(chat_id)
    answer = reloaded._agent_session.explorations.answer(chat_id, run, "twice")
    assert (answer.added_to, answer.added_to_kind) == (model.asset_id, REPORT_KIND)
    # Titles are free per kind: a second new report of the same question is numbered.
    again, _ = await ops.add_to_other(run, "again", kind=REPORT_KIND)
    assert again.title == "How windy is it? (2)"
    dashboard, _ = await ops.add_to_other(run, "again")
    assert dashboard.title == "How windy is it?" and dashboard.kind == "dashboard"


async def test_an_answer_is_appended_to_an_existing_report_reusing_its_nodes(store, monkeypatch):
    report = store.create_asset("alice", "Weekly", kind=REPORT_KIND)
    report.items.append(AssetItem("base", "T/number"))
    report.report = {"blocks": [{"heading": "Wind"}, {"node": "base"}]}
    store.save_asset(report)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    await ops.add_to_other(run, "twice", report.asset_id)
    model, name = await ops.add_to_other(run, "again", report.asset_id)
    assert name == "again" and model.asset_id == report.asset_id
    stored = store._load_any(report.asset_id)
    assert _nodes(stored) == ["again", "base", "twice"]
    assert _shown(stored) == ["Wind", "base", "twice", "again"]
    # Adding an answer the report shows already changes nothing.
    await ops.add_to_other(run, "twice", report.asset_id)
    assert _shown(store._load_any(report.asset_id)) == _shown(stored)


async def test_reports_are_offered_after_dashboards_and_the_last_pick_comes_first(
    store, monkeypatch
):
    store.create_asset("alice", "Board")
    older = store.create_asset("alice", "Older report", kind=REPORT_KIND)
    store.create_asset("alice", "Newer report", kind=REPORT_KIND)
    theirs = store.create_asset("bob", "Bob's report", kind=REPORT_KIND)
    viewable = store.create_asset("bob", "Viewable report", kind=REPORT_KIND)
    viewable.permission = Permission(allow_users=frozenset({"alice"}))
    store.save_asset(viewable)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    targets = ops.add_targets()
    assert [(m.title, m.kind) for m in targets] == [
        ("Board", "dashboard"),
        ("Newer report", REPORT_KIND),
        ("Older report", REPORT_KIND),
    ]
    await ops.add_to_other(run, "twice", older.asset_id)
    assert ops.last_target() == older.asset_id
    assert [m.title for m in ops.add_targets()] == ["Board", "Older report", "Newer report"]
    chat = store._load_any(app._editor.dashboard.asset_id)
    assert chat.settings[ADD_TARGET_SETTING] == older.asset_id
    # A report the person may not edit is refused even when named by id.
    with pytest.raises(PermissionError, match="may not edit that report"):
        await ops.add_to_other(run, "twice", viewable.asset_id)
    with pytest.raises(PermissionError):
        await ops.add_to_other(run, "twice", theirs.asset_id)
    assert store._load_any(viewable.asset_id).items == []


async def test_the_add_to_dialog_groups_new_and_recent_targets_and_remembers_a_report(
    store, monkeypatch
):
    board = store.create_asset("alice", "Board")
    weekly = store.create_asset("alice", "Weekly", kind=REPORT_KIND)
    _, run, feed, opened = await _feed(store, monkeypatch)
    card = _card(feed, run, "twice")
    assert feed._placement_in("chat", card) is not None
    assert feed._placement_in("dashboard", card) is None
    assert feed._placement_in("report", card) is None
    assert await feed.actions.invoke("add_to_dashboard", feed._placement(card)) == (
        "Pick the dashboard or report to add it to."
    )
    dialog = feed.add_target
    assert dialog.dialog.title == "Add to…"
    assert dialog.target.groups == {
        "New": {"New dashboard": NEW_DASHBOARD, "New report": NEW_REPORT},
        "Recent dashboards": {"Board": board.asset_id},
        "Recent reports": {"Weekly": weekly.asset_id},
    }
    assert dialog.target.value == NEW_DASHBOARD and dialog.title.visible
    dialog.target.value = NEW_REPORT
    assert dialog.title.visible and dialog.title.value == "How windy is it?"
    dialog.title.value = "Gusts"
    await dialog.submit()
    (made,) = [m for m in store.all_assets(REPORT_KIND) if m.title == "Gusts"]
    assert _shown(store._load_any(made.asset_id)) == ["twice"]
    assert dialog.status.object == "Added twice to Gusts."
    assert dialog.open_button.label == "Open report" and dialog.open_button.visible
    # The card offers to open the report, under the report's label only.
    assert feed._openable_as(REPORT_KIND, card) == {"asset_id": made.asset_id, "kind": REPORT_KIND}
    assert feed._openable_as("dashboard", card) is None
    dialog.open_result()
    assert opened == [f"/asset/{made.asset_id}"]
    # Next time the new report is the pick, as the chat remembers it.
    await feed.actions.invoke("add_to_dashboard", feed._placement(_card(feed, run, "again")))
    assert dialog.target.value == made.asset_id and not dialog.title.visible
    assert dialog.target.groups["Recent reports"] == {
        "Gusts": made.asset_id,
        "Weekly": weekly.asset_id,
    }
    await dialog.submit()
    assert _shown(store._load_any(made.asset_id)) == ["twice", "again"]
    assert dialog.open_button.label == "Open report"


async def test_a_report_is_made_from_the_chosen_answers_in_their_order(store, monkeypatch):
    app, _, feed, _ = await _feed(store, monkeypatch)
    assert feed._make.label == "Make a dashboard"
    feed.make_dashboard()
    maker = feed.maker
    assert maker.kind.visible and maker.kind.value == "dashboard"
    maker.kind.value = REPORT_KIND
    await maker.submit()
    made = store._load_any(maker.done)
    assert made.kind == REPORT_KIND and made.title == "Wind speeds"
    assert _nodes(made) == ["again", "n", "twice"]
    assert _shown(made) == ["twice", "again"]
    assert maker.open_button.label == "Open report"
    chat = store._load_any(app._editor.dashboard.asset_id)
    assert chat.settings[MADE_SETTING] == [made.asset_id]
    feed.sync()
    (item,) = [i for i in feed._chat_bar.menu.items if i and i["action"] == "open"]
    assert item["icon"] == "article"


async def test_explore_on_an_open_report_adds_the_answer_as_a_block(store, monkeypatch):
    report = store.create_asset("alice", "Weekly", kind=REPORT_KIND)
    report.report = {"blocks": [{"heading": "Wind"}]}
    store.save_asset(report)
    app = _app(
        store, monkeypatch, user="alice", agent=_agent(), explore_agent=_TWO_ANSWERS, chats=True
    )
    app._load_dashboard_sync(report.asset_id, edit=True)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    feed = app._editor.explore_feed
    feed.shown = True
    card = _card(feed, session.explore_runner.run_id, "twice")
    assert feed._placement_in("report", card) is not None
    assert feed._placement_in("dashboard", card) is None
    result = await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert result == "Added twice to the report."
    editor = app._editor
    assert [b.get("node") or b.get("heading") for b in editor.report["blocks"]] == [
        "Wind",
        "twice",
    ]
    assert feed._placed_in("report", card) == "In report as twice"
    assert feed._placed_in("dashboard", card) is None
    assert not feed.add_target.dialog.open


async def test_an_answer_added_to_a_report_in_view_mode_is_handed_over_on_the_report(
    store, monkeypatch
):
    report = store.create_asset("alice", "Weekly", kind=REPORT_KIND)
    app = _app(store, monkeypatch, user="alice", agent=_agent(), explore_agent=_TWO_ANSWERS)
    app._load_dashboard_sync(report.asset_id, edit=False)
    session = app._agent_session
    await session.explore_runner.run("How windy is it?")
    feed = app._editor.explore_feed
    feed.shown = True
    card = _card(feed, session.explore_runner.run_id, "twice")
    result = await feed.actions.invoke("add_to_dashboard", feed._placement(card))
    assert result == "Added twice to the report."
    editor = app._editor
    assert editor.editable and editor.surface == "report"
    assert _shown(editor) == ["twice"]
    assert session.handover.notice.visible
    assert session.handover._text.object == "Added twice to the report"


async def test_the_palette_shows_a_component_added_to_a_report_as_a_block(store, monkeypatch):
    report = store.create_asset("alice", "Weekly", kind=REPORT_KIND)
    app = _app(store, monkeypatch, user="alice", agent=_agent(), chats=True)
    app._load_dashboard_sync(report.asset_id, edit=True)
    editor = app._editor
    first = editor._add_from_ui("T/number")
    second = editor._add_from_ui("T/doubler")
    assert editor.report["blocks"] == [{"node": first}, {"node": second}]
    # A component added to a dashboard still gets a tile and no report.
    board = store.create_asset("alice", "Board")
    app._load_dashboard_sync(board.asset_id, edit=True)
    added = app._editor._add_from_ui("T/number")
    assert app._editor.report is None or {"node": added} not in app._editor.report["blocks"]
    assert any(i["instance_id"] == added for i in app._editor._tile_items)


async def test_chat_kind_is_never_a_target(store, monkeypatch):
    store.create_asset("alice", "Other chat", kind=CHAT_KIND)
    app, run = await _chat(store, monkeypatch)
    ops = app._agent_session.explorations
    assert ops.add_targets() == []
    with pytest.raises(Exception, match="cannot be added to a new chat"):
        await ops.add_to_other(run, "twice", kind=CHAT_KIND)
