import pytest

from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity, Permission
from panel_flowdash.comments import Comments, Rights
from panel_flowdash.ui.comments import comment_html
from panel_flowdash.ui.tile import Tile


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def make_app(monkeypatch, user="olga", groups=(), **params):
    identity = Identity(user=user, groups=frozenset(groups))
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: identity)
    params.setdefault(
        "auth_config",
        AuthConfig(
            user_groups={"olga": frozenset(), "ed": frozenset({"analysts"}), "vic": frozenset()}
        ),
    )
    app = FlowDashApp(registry={}, **params)
    # Comments is a view-mode action, as the app shows a dashboard first.
    app._editor.editable = False
    return app


def test_the_comments_button_follows_the_open_asset(cwd, monkeypatch):
    store = MemoryAssetStore()
    app = make_app(monkeypatch, store=store)
    assert not app._comments_badge.visible
    model = store.create_asset("olga", "Sales")
    app._current_dashboard = store.load_asset("olga", model.asset_id)
    assert app._comments_badge.visible
    assert app._editor.on_comments is not None and app._editor.can_comment
    app._editor.editable = True
    assert not app._comments_badge.visible
    app._editor.editable = False
    assert app._comments_badge.visible
    app._current_dashboard = None
    assert not app._comments_badge.visible
    assert app._editor.on_comments is None


def test_commenting_on_a_tile_counts_it_on_the_tile_and_the_button(cwd, monkeypatch):
    store = MemoryAssetStore()
    events = []
    app = make_app(monkeypatch, store=store, comment_hook=events.append)
    model = store.create_asset("olga", "Sales")
    app._current_dashboard = store.load_asset("olga", model.asset_id)
    app._editor.open_comments({"kind": "node", "id": "revenue", "label": "Revenue"})
    panel = app._comments_panel
    assert app._comments_drawer.open
    assert panel.scope["id"] == "revenue"
    panel.post("Is this net? @ed @analysts")
    assert app._editor.comment_counts == {"node:revenue": 1}
    assert app._comments_badge.content == 1
    [event] = events
    assert event["recipients"] == ["ed"]
    entries = app._audit_trail().entries()
    assert entries[-1]["kind"] == "comment" and entries[-1]["person"] == "olga"
    assert entries[-1]["asset_title"] == "Sales"


@pytest.mark.parametrize("close_first", [True, False])
def test_switching_assets_counts_comments_but_waits_to_render_them(cwd, monkeypatch, close_first):
    store = MemoryAssetStore()
    app = make_app(monkeypatch, store=store)
    sales = store.create_asset("olga", "Sales")
    costs = store.create_asset("olga", "Costs")
    app._current_dashboard = sales
    app._open_comments(None)
    panel = app._comments_panel
    panel.post("Check sales")
    if close_first:
        panel.close_button.clicks += 1

    app._comments_service.add(costs.asset_id, "Check costs", anchor={"node": "fees"})
    app._current_dashboard = costs
    assert not app._comments_drawer.open
    assert app._editor.comment_counts == {"node:fees": 1}
    assert not panel._threads.objects

    app._open_comments(None)
    assert panel.asset_id == costs.asset_id
    assert len(panel._threads.objects) == 1


def test_a_viewer_reads_but_does_not_comment_until_allowed(cwd, monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("olga", "Sales")
    Comments(store, Identity(user="olga"), rights=lambda m: Rights(True, True, True)).add(
        model.asset_id, "Hello"
    )
    app = make_app(monkeypatch, user="vic", store=store)
    app._current_dashboard = store._load_any(model.asset_id)
    assert app._comments_badge.visible and app._comments_badge.content == 1
    assert not app._comments_drawer.objects
    assert not app._editor.can_comment
    app._open_comments(None)
    assert not app._comments_panel._composer.visible
    assert app._comments_panel._read_only.visible


def test_the_app_default_lets_viewers_comment(cwd, monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("olga", "Sales")
    app = make_app(monkeypatch, user="vic", store=store, comment_viewers=True)
    app._current_dashboard = store._load_any(model.asset_id)
    assert app._editor.can_comment


def test_people_who_may_not_open_the_asset_get_no_comments(cwd, monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("olga", "Sales")
    store.set_permission(model.asset_id, Permission(allow_users=frozenset({"olga"})))
    app = make_app(monkeypatch, user="vic", store=store)
    app._current_dashboard = store._load_any(model.asset_id)
    assert not app._comments_badge.visible
    assert app._editor.on_comments is None


def test_comments_can_be_turned_off(cwd, monkeypatch):
    store = MemoryAssetStore()
    app = make_app(monkeypatch, store=store, comments=False)
    model = store.create_asset("olga", "Sales")
    app._current_dashboard = store.load_asset("olga", model.asset_id)
    assert not app._comments_badge.visible


def test_the_mention_picker_offers_people_then_groups(cwd, monkeypatch):
    app = make_app(monkeypatch, store=MemoryAssetStore())
    assert app._comment_mentionable() == [
        ("ed", "person"),
        ("olga", "person"),
        ("vic", "person"),
        ("analysts", "group"),
    ]


def test_a_tile_shows_its_open_comments_and_offers_comment():
    opened = []
    tile = Tile(None, title="Revenue", label="Revenue", on_comments=lambda: opened.append(1))
    tile.set_comments(2, offer=True)
    [note] = [n for n in tile.notes if n["kind"] == "comments"]
    assert note["count"] == 2 and note["label"] == "2 open comments"
    assert {"label": "Comment", "icon": "add_comment", "action": "comment"} in tile.menu
    tile._handle_msg({"type": "note", "action": "comments"})
    tile._handle_msg({"type": "menu", "action": "comment"})
    assert opened == [1, 1]
    tile.set_comments(0, offer=False)
    assert not [n for n in tile.notes if n["kind"] == "comments"]
    assert all(item["action"] != "comment" for item in tile.menu)


def test_comment_text_is_escaped_and_mentions_are_marked():
    from panel_flowdash.comments import Comment

    comment = Comment(
        id="a",
        author="<b>x</b>",
        body="<script>@ana</script>\nok",
        created="2026-12-06T10:00:00+00:00",
    )
    text = comment_html(comment)
    assert "<script>" not in text and "&lt;b&gt;x&lt;/b&gt;" in text
    assert '<span class="fd-comment-mention">@ana</span>' in text
    assert "6 Dec 2026, 10:00 UTC" in text and "<br />" in text


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ("plain words\nnext line", "<p>plain words<br />\nnext line</p>"),
        ("**bold** and *it*", "<p><strong>bold</strong> and <em>it</em></p>"),
        ("- a\n- b", "<ul>\n<li>a</li>\n<li>b</li>\n</ul>"),
        ("run `x = 1`", "<p>run <code>x = 1</code></p>"),
        ("```\n@ana <b>\n```", "<pre><code>@ana &lt;b&gt;\n</code></pre>"),
        (
            "[docs](https://example.com)",
            '<p><a href="https://example.com" target="_blank" '
            'rel="noopener noreferrer nofollow">docs</a></p>',
        ),
        ("[x](javascript:alert(1))", "<p>[x](javascript:alert(1))</p>"),
        ("![pic](https://evil.test/a.png)", "<p>pic</p>"),
        ("<img src=x onerror=alert(1)>", "<p>&lt;img src=x onerror=alert(1)&gt;</p>"),
    ],
)
def test_comment_bodies_are_sanitized_markdown(body, shown):
    from panel_flowdash.comments import Comment

    comment = Comment(id="a", author="ana", body=body, created="2026-12-06T10:00:00+00:00")
    text = comment_html(comment)
    assert shown in text
    assert "<img" not in text and "<script" not in text
    assert "evil.test" not in text


def test_an_answer_card_offers_comment_in_its_menu():
    from panel_flowdash.ui.answer_card import AnswerCard

    opened = []
    card = AnswerCard(title="Revenue", kind="chart", main=None, comment=lambda: opened.append(1))
    assert {"label": "Comment", "icon": "add_comment", "action": "comment"} in card._more_items
    card._handle_msg({"type": "action", "action": "comment"})
    assert opened == [1]
    assert all(
        item is None or item.get("action") != "comment"
        for item in AnswerCard(title="Revenue", kind="chart", main=None)._more_items
    )


def test_an_answer_card_offers_comment_only_while_it_may_comment():
    from panel_flowdash.ui.answer_card import AnswerCard

    allowed = [False]
    opened = []
    card = AnswerCard(
        title="Revenue",
        kind="chart",
        main=None,
        comment=lambda: opened.append(1),
        may_comment=lambda: allowed[0],
    )
    assert all(item is None or item.get("action") != "comment" for item in card._more_items)
    card._handle_msg({"type": "action", "action": "comment"})
    assert opened == []
    allowed[0] = True
    card.refresh()
    assert {"label": "Comment", "icon": "add_comment", "action": "comment"} in card._more_items


def test_anchor_labels_and_names_in_the_panel_are_escaped(cwd, monkeypatch):
    store = MemoryAssetStore()
    app = make_app(monkeypatch, store=store)
    model = store.create_asset("olga", "Sales")
    app._current_dashboard = store.load_asset("olga", model.asset_id)
    label = "<img src=x onerror=alert(1)>"
    app._editor.open_comments({"kind": "answer", "id": "r:n", "label": label})
    panel = app._comments_panel
    panel.post("Where is this from?")
    [thread] = app._comments_service.threads(model.asset_id)
    app._comments_service.resolve(model.asset_id, thread.id)
    panel.param.update(scope=None, show_resolved=True)
    texts = [panel._scope_text.object]
    paper = panel._threads.objects[0]
    texts += [o.object for o in paper.objects if hasattr(o, "object")]
    panel._start_reply(thread)
    texts.append(panel._context.object)
    assert not any("<img" in text for text in texts)
    assert any("&lt;img src=x onerror=alert(1)&gt;" in text for text in texts)


def test_comment_settings_changed_on_the_app_take_effect(cwd, monkeypatch):
    store = MemoryAssetStore()
    model = store.create_asset("olga", "Sales")
    app = make_app(monkeypatch, user="vic", store=store)
    app._current_dashboard = store._load_any(model.asset_id)
    assert not app._editor.can_comment
    app.comment_viewers = True
    assert app._editor.can_comment
    events = []
    app.comment_hook = events.append
    app._comments_service.add(model.asset_id, "Hello")
    assert [e["action"] for e in events] == ["add"]
