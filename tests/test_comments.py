import multiprocessing
import threading

import pytest

from panel_flowdash import comments as comments_module
from panel_flowdash.asset_store import AssetStore, MemoryAssetStore
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import Identity
from panel_flowdash.comments import (
    MAX_BODY,
    CommentError,
    Comments,
    Rights,
    build_threads,
    check_anchor,
    decode_comments,
    open_counts,
    parse_mentions,
)
from panel_flowdash.json_store import JSONFolderAssetStore

OWNER = Identity(user="olga")
EDITOR = Identity(user="ed")
VIEWER = Identity(user="vic")
STRANGER = Identity(user="sam")

RIGHTS = {
    "olga": Rights(view=True, edit=True, administer=True),
    "ed": Rights(view=True, edit=True),
    "vic": Rights(view=True),
}
PEOPLE = {"olga": ["admins"], "ed": ["analysts"], "vic": ["analysts", "field-ops"]}


@pytest.fixture(params=["memory", "sqlite", "json", "sql"])
def store(request, tmp_path):
    if request.param == "memory":
        return MemoryAssetStore()
    if request.param == "sql":
        sql = _open_store("sql", tmp_path / "sql.db")
        request.addfinalizer(sql.close)
        return sql
    if request.param == "sqlite":
        return AssetStore(tmp_path / "assets.db")
    return JSONFolderAssetStore(tmp_path / "assets")


@pytest.fixture
def asset(store):
    return store.create_asset("olga", "Sales")


def service(store, identity, audit=None, hook=None, **kwargs):
    return Comments(
        store,
        identity,
        rights=lambda model: RIGHTS.get(identity.user, Rights()),
        people=lambda: PEOPLE,
        audit=audit,
        hook=hook,
        **kwargs,
    )


def test_a_comment_and_its_replies_form_one_thread(store, asset):
    olga, ed = service(store, OWNER), service(store, EDITOR)
    first = olga.add(asset.asset_id, "Is Q3 right?", anchor={"node": "revenue"})
    reply = ed.add(asset.asset_id, "Yes, checked.", reply_to=first.id)
    [thread] = ed.threads(asset.asset_id)
    assert thread.root.id == first.id
    assert [c.body for c in thread.replies] == ["Yes, checked."]
    assert reply.anchor == {"kind": "node", "id": "revenue"}
    assert olga.counts(asset.asset_id) == {"node:revenue": 1}


def test_a_reply_to_a_reply_joins_the_thread(store, asset):
    olga = service(store, OWNER)
    first = olga.add(asset.asset_id, "One")
    reply = olga.add(asset.asset_id, "Two", reply_to=first.id)
    olga.add(asset.asset_id, "Three", reply_to=reply.id)
    [thread] = olga.threads(asset.asset_id)
    assert [c.body for c in thread.comments] == ["One", "Two", "Three"]


def test_comments_stay_beside_the_asset_and_survive_saving_it(store, asset):
    olga = service(store, OWNER)
    olga.add(asset.asset_id, "Note")
    model = store.load_asset("olga", asset.asset_id)
    model.title = "Sales 2026"
    store.save_asset(model)
    assert [t.root.body for t in olga.threads(asset.asset_id)] == ["Note"]
    assert "comments" not in model.to_dict()


def test_history_requires_an_existing_asset(store, asset):
    aid = asset.asset_id
    assert store.delete_asset_unless_discussed("olga", aid)
    store.replace_history(aid, [{"version": 1}])
    store.rewrite_history(aid, lambda rows: [*rows, {"version": 2}])
    assert store.load_history(aid) == []


def test_deleting_the_asset_deletes_its_comments(store, asset):
    service(store, OWNER).add(asset.asset_id, "Note")
    assert store.delete_asset("olga", asset.asset_id)
    assert store.load_comments(asset.asset_id) == {}


def test_a_missing_asset_takes_no_comments(store):
    with pytest.raises(CommentError, match="no longer exists"):
        service(store, OWNER).add("nope", "Hello")
    assert store.update_comments("nope", lambda d: {"comments": []}) is None


def test_resolving_and_reopening_a_thread_changes_the_counts(store, asset):
    olga, ed = service(store, OWNER), service(store, EDITOR)
    first = olga.add(asset.asset_id, "Check this", anchor={"kind": "group", "id": "g1"})
    reply = ed.add(asset.asset_id, "Done", reply_to=first.id)
    ed.resolve(asset.asset_id, reply.id)
    [thread] = olga.threads(asset.asset_id)
    assert thread.resolved and thread.root.resolved_by == "ed"
    assert olga.counts(asset.asset_id) == {}
    olga.resolve(asset.asset_id, first.id, resolved=False)
    assert olga.counts(asset.asset_id) == {"group:g1": 1}


def test_people_edit_and_delete_only_their_own_comments(store, asset):
    olga, ed = service(store, OWNER), service(store, EDITOR)
    mine = ed.add(asset.asset_id, "Typo")
    edited = ed.edit(asset.asset_id, mine.id, "Fixed")
    assert edited.body == "Fixed" and edited.edited
    olgas = olga.add(asset.asset_id, "Olga's")
    with pytest.raises(CommentError, match="your own"):
        ed.edit(asset.asset_id, olgas.id, "Changed")
    with pytest.raises(CommentError, match="your own"):
        ed.delete(asset.asset_id, olgas.id)
    ed.delete(asset.asset_id, mine.id)
    assert [t.root.body for t in olga.threads(asset.asset_id)] == ["Olga's"]


def test_an_administrator_may_delete_anyones_comment_but_not_edit_it(store, asset):
    olga, ed = service(store, OWNER), service(store, EDITOR)
    comment = ed.add(asset.asset_id, "Off topic")
    with pytest.raises(CommentError):
        olga.edit(asset.asset_id, comment.id, "Changed")
    olga.delete(asset.asset_id, comment.id)
    assert olga.threads(asset.asset_id) == []


def test_deleting_a_thread_with_replies_keeps_the_replies(store, asset):
    olga, ed = service(store, OWNER), service(store, EDITOR)
    first = olga.add(asset.asset_id, "Question")
    ed.add(asset.asset_id, "Answer", reply_to=first.id)
    olga.delete(asset.asset_id, first.id)
    [thread] = ed.threads(asset.asset_id)
    assert thread.root.deleted and thread.root.body == ""
    assert [c.body for c in thread.replies] == ["Answer"]
    with pytest.raises(CommentError, match="deleted"):
        ed.add(asset.asset_id, "More", reply_to=first.id)


def test_viewers_comment_only_when_the_asset_allows_it(store, asset):
    olga, vic = service(store, OWNER), service(store, VIEWER)
    assert vic.access(asset.asset_id).read
    assert not vic.access(asset.asset_id).write
    with pytest.raises(CommentError, match="may not comment"):
        vic.add(asset.asset_id, "Hi")
    with pytest.raises(CommentError, match="administrators"):
        vic.set_viewers_comment(asset.asset_id, True)
    olga.set_viewers_comment(asset.asset_id, True)
    assert vic.access(asset.asset_id).write
    first = vic.add(asset.asset_id, "Hi")
    olga.set_viewers_comment(asset.asset_id, False)
    with pytest.raises(CommentError):
        vic.add(asset.asset_id, "Again", reply_to=first.id)


def test_the_app_default_lets_viewers_comment_until_the_asset_says_otherwise(store, asset):
    vic = service(store, VIEWER, viewers_comment=True)
    assert vic.access(asset.asset_id).write
    service(store, OWNER).set_viewers_comment(asset.asset_id, False)
    assert not vic.access(asset.asset_id).write


def test_people_who_may_not_open_the_asset_see_no_comments(store, asset):
    service(store, OWNER).add(asset.asset_id, "Private")
    sam = service(store, STRANGER)
    assert sam.access(asset.asset_id).read is False
    with pytest.raises(CommentError):
        sam.threads(asset.asset_id)
    assert sam.counts(asset.asset_id) == {}


def test_mentions_name_people_and_groups():
    assert parse_mentions("@ana and @field-ops, cc @ana. Mail ana@example.com") == [
        "ana",
        "field-ops",
    ]
    assert parse_mentions("@a") == ["a"]


def test_the_hook_tells_mentioned_people_and_group_members_but_not_the_author(store, asset):
    events = []
    ed = service(store, EDITOR, hook=events.append)
    ed.add(asset.asset_id, "@vic and @analysts, see @nobody")
    [event] = events
    assert event["action"] == "add"
    assert event["asset"] == {"id": asset.asset_id, "title": "Sales", "kind": "dashboard"}
    assert event["mentions"] == ["vic", "analysts", "nobody"]
    assert event["recipients"] == ["nobody", "olga", "vic"]


def test_the_hook_leaves_out_people_who_may_not_open_the_asset(store, asset):
    events = []
    ed = service(store, EDITOR, hook=events.append, may_open=lambda model, name: name != "vic")
    ed.add(asset.asset_id, "@vic look")
    assert events[0]["recipients"] == ["olga"]


def test_a_reply_tells_the_threads_participants(store, asset):
    events = []
    first = service(store, VIEWER, viewers_comment=True).add(asset.asset_id, "Why?")
    service(store, EDITOR, hook=events.append).add(asset.asset_id, "Because", reply_to=first.id)
    assert events[0]["action"] == "reply"
    assert events[0]["recipients"] == ["vic"]


def test_a_failing_hook_does_not_lose_the_comment(store, asset):
    def hook(event):
        raise RuntimeError("mail server down")

    service(store, OWNER, hook=hook).add(asset.asset_id, "Still here")
    assert len(service(store, OWNER).threads(asset.asset_id)) == 1


def test_every_change_is_audited_without_its_text(store, asset):
    trail = AuditTrail()
    olga = service(store, OWNER, audit=lambda kind, **f: trail.record(kind, person="olga", **f))
    first = olga.add(asset.asset_id, "secret plan @ed", anchor={"node": "n1"})
    olga.edit(asset.asset_id, first.id, "plan")
    olga.resolve(asset.asset_id, first.id)
    olga.resolve(asset.asset_id, first.id, resolved=False)
    olga.delete(asset.asset_id, first.id)
    entries = trail.entries()
    assert [e["action"] for e in entries] == ["add", "edit", "resolve", "reopen", "delete"]
    assert entries[0]["kind"] == "comment"
    assert entries[0]["anchor"] == "node:n1"
    assert entries[0]["mentions"] == ["ed"]
    assert entries[0]["asset"] == asset.asset_id
    assert all("plan" not in str(e) for e in entries)


@pytest.mark.parametrize("body", ["", "   ", "x" * (MAX_BODY + 1)])
def test_empty_or_overlong_comments_are_refused(store, asset, body):
    with pytest.raises(CommentError):
        service(store, OWNER).add(asset.asset_id, body)


def test_anchors_are_checked():
    assert check_anchor({"answer": "r1:n1"}) == {"kind": "answer", "id": "r1:n1"}
    assert check_anchor({"kind": "node", "id": "n", "label": " Sales "}) == {
        "kind": "node",
        "id": "n",
        "label": "Sales",
    }
    for anchor in (
        {"tile": "x"},
        {"node": ""},
        {"node": "a", "group": "b"},
        "node",
        {"kind": "x"},
    ):
        with pytest.raises(CommentError):
            check_anchor(anchor)


def test_malformed_stored_comments_are_skipped():
    document = {
        "comments": [
            {"id": "a", "author": "olga", "body": "ok", "created": "2026-01-01T00:00:00"},
            {"id": "b", "body": "no author", "created": "2026-01-01T00:00:01"},
            {"id": "c", "author": "x", "body": "bad", "created": "t", "anchor": {"tile": 1}},
            "junk",
        ]
    }
    comments = decode_comments(document)
    assert [c.id for c in comments] == ["a"]
    assert open_counts(build_threads(comments)) == {"": 1}
    assert decode_comments({"comments": "junk"}) == []


def test_concurrent_comments_are_all_kept(store, asset):
    olga = service(store, OWNER)

    def post(i):
        olga.add(asset.asset_id, f"comment {i}")

    threads = [threading.Thread(target=post, args=(i,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(olga.threads(asset.asset_id)) == 20


def _open_store(kind, path):
    if kind == "sql":
        from panel_flowdash.sql_store import Database, SQLAssetStore

        return SQLAssetStore(Database(f"sqlite:///{path}"))
    return AssetStore(path) if kind == "sqlite" else JSONFolderAssetStore(path)


def _post_from_another_process(kind, path, asset_id, count):
    store = _open_store(kind, path)
    for i in range(count):
        service(store, OWNER).add(asset_id, f"from child {i}")


@pytest.mark.parametrize("kind", ["sqlite", "json", "sql"])
def test_processes_sharing_the_store_keep_every_comment(kind, tmp_path, request):
    path = tmp_path / ("assets.db" if kind == "sqlite" else "assets")
    store = _open_store(kind, path)
    if kind == "sql":
        request.addfinalizer(store.close)
    asset = store.create_asset("olga", "Sales")
    context = multiprocessing.get_context("spawn")
    children = [
        context.Process(target=_post_from_another_process, args=(kind, path, asset.asset_id, 10))
        for _ in range(3)
    ]
    for child in children:
        child.start()
    for child in children:
        child.join(60)
    assert [c.exitcode for c in children] == [0, 0, 0]
    assert len(service(store, OWNER).threads(asset.asset_id)) == 30


def test_a_read_only_store_shows_comments_but_takes_none(tmp_path):
    writable = JSONFolderAssetStore(tmp_path / "assets")
    asset = writable.create_asset("olga", "Sales")
    first = service(writable, OWNER).add(asset.asset_id, "Is Q3 right?")
    olga = service(JSONFolderAssetStore(tmp_path / "assets", read_only=True), OWNER)
    access = olga.access(asset.asset_id)
    assert access.read and not (access.write or access.resolve or access.moderate)
    assert not access.configure
    assert [t.id for t in olga.threads(asset.asset_id)] == [first.id]
    for attempt in (
        lambda: olga.add(asset.asset_id, "More"),
        lambda: olga.edit(asset.asset_id, first.id, "Changed"),
        lambda: olga.delete(asset.asset_id, first.id),
        lambda: olga.resolve(asset.asset_id, first.id),
        lambda: olga.set_viewers_comment(asset.asset_id, True),
    ):
        with pytest.raises(CommentError, match="read-only"):
            attempt()


def test_deleting_the_last_reply_under_a_deleted_comment_drops_the_thread(store, asset):
    olga = service(store, OWNER)
    first = olga.add(asset.asset_id, "One")
    reply = olga.add(asset.asset_id, "Two", reply_to=first.id)
    olga.delete(asset.asset_id, first.id)
    olga.delete(asset.asset_id, reply.id)
    assert olga.threads(asset.asset_id) == []
    assert store.load_comments(asset.asset_id)["comments"] == []


def test_an_asset_keeps_at_most_max_comments(store, asset, monkeypatch):
    monkeypatch.setattr(comments_module, "MAX_COMMENTS", 3)
    olga = service(store, OWNER)
    first = olga.add(asset.asset_id, "one")
    two = olga.add(asset.asset_id, "two")
    olga.add(asset.asset_id, "three", reply_to=first.id)
    with pytest.raises(CommentError, match="the most it can keep"):
        olga.add(asset.asset_id, "four")
    with pytest.raises(CommentError, match="the most it can keep"):
        olga.add(asset.asset_id, "four", reply_to=first.id)
    assert len(decode_comments(store.load_comments(asset.asset_id))) == 3
    # Deleting one makes room again.
    olga.delete(asset.asset_id, two.id)
    olga.add(asset.asset_id, "four")
