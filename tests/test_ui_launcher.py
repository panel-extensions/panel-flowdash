"""Tests for the launcher page and the dashboard actions it offers."""

import json
import sys
from datetime import UTC, datetime, timedelta

import panel as pn
import pytest

from panel_flowdash import register
from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    REPORT_KIND,
    AssetConflictError,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    AssetStoreError,
    MemoryAssetStore,
)
from panel_flowdash.auth import AuthConfig, Permission
from panel_flowdash.editor import export_model
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.registry import RegistryEntry
from panel_flowdash.ui.launcher import (
    Launcher,
    _thumbnail_boxes,
    _tile_boxes,
    chat_meta,
    chat_thumbnail,
    copy_dashboard,
    parse_dashboard_file,
    relative_time,
    thumbnail_html,
    thumbnail_tiles,
    unique_title,
)
from panel_flowdash.ui.roles import entry_icon

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)


def _create_launcher_project(tmp_path):
    section = tmp_path / "Analytics"
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "source.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, title='Source')\n"
        "def app(config):\n"
        "    return 'source'\n"
    )
    (section / "chart.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(component=True, title='Chart', icon='bar_chart')\n"
        "def app(config):\n"
        "    return 'chart'\n"
    )
    (section / "overview.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Overview', icon='wind_power')\n"
        "def app():\n"
        "    return 'page content'\n"
    )


@pytest.fixture
async def app(tmp_path, location):
    _create_launcher_project(tmp_path)
    sys.path.insert(0, str(tmp_path))
    try:
        yield FlowDashApp(
            project_dir=tmp_path, store=AssetStore(tmp_path / "test.db"), notifications=False
        )
    finally:
        sys.path.remove(str(tmp_path))


def _dashboard(app, title, owner=None, items=(), **fields):
    model = app.store.create_asset(owner or app._user_id, title)
    model.items = [
        AssetItem(instance_id=f"{cid}_{i}", component_id=cid) for i, cid in enumerate(items)
    ]
    for name, value in fields.items():
        setattr(model, name, value)
    app.store.save_asset(model)
    return model


def _card_titles(launcher):
    """The titles of the cards Browse shows, in order, as the browser filters and sorts them."""
    shown = {item["id"]: item["title"] for item in launcher._browser.items}
    return [shown[model.asset_id] for model in launcher.assets]


def _labels(items):
    return ["---" if item is None else item["label"] for item in items]


def _item(launcher, asset_id=None):
    items = launcher._browser.items
    if asset_id is None:
        (item,) = items
        return item
    return next(item for item in items if item["id"] == asset_id)


def _menu(launcher, asset_id=None):
    return _item(launcher, asset_id)["menu"]


def _pick(launcher, asset_id, label):
    """Pick a card menu item through the browser's message handler, as the frontend does."""
    entry = next(e for e in _menu(launcher, asset_id) if e and e["label"] == label)
    launcher._browser._handle_msg({"type": "action", "id": asset_id, "action": entry["action"]})


def _new(launcher, label):
    """Pick an item of New through the browser's message handler."""
    entry = next(e for e in launcher._browser.new_items if e and e["label"] == label)
    launcher._browser._handle_msg({"type": "new", "new": entry["new"]})


class TestRelativeTime:
    @pytest.mark.parametrize(
        ("delta", "expected"),
        [
            (timedelta(seconds=20), "just now"),
            (timedelta(minutes=1), "1 minute ago"),
            (timedelta(minutes=12), "12 minutes ago"),
            (timedelta(hours=1), "1 hour ago"),
            (timedelta(hours=5), "5 hours ago"),
            (timedelta(days=3), "3 days ago"),
        ],
    )
    def test_recent(self, delta, expected):
        assert relative_time(NOW - delta, NOW) == expected

    def test_older_than_a_week_names_the_date(self):
        when = NOW - timedelta(days=30)
        local = when.astimezone()
        assert relative_time(when, NOW) == f"on {local:%b} {local.day}"

    def test_previous_year_includes_the_year(self):
        when = NOW - timedelta(days=400)
        assert relative_time(when, NOW).endswith(f", {when.astimezone().year}")

    def test_missing_timestamp(self):
        assert relative_time(None, NOW) is None


class TestStoreTimestamps:
    def test_sqlite_store_reports_last_write(self, tmp_path):
        store = AssetStore(tmp_path / "t.db")
        model = store.create_asset("alice", "A")
        loaded = store.load_asset("alice", model.asset_id)
        assert loaded.updated_at is not None
        assert loaded.updated_at.tzinfo is UTC
        assert abs(datetime.now(UTC) - loaded.updated_at) < timedelta(minutes=1)

    def test_json_store_reports_file_time(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path / "dashboards")
        model = store.create_asset("alice", "A")
        (loaded,) = store.list_assets("alice")
        assert loaded.asset_id == model.asset_id
        assert abs(datetime.now(UTC) - loaded.updated_at) < timedelta(minutes=1)

    def test_memory_store_stamps_saves(self):
        store = MemoryAssetStore()
        model = store.create_asset("alice", "A")
        assert store.load_asset("alice", model.asset_id).updated_at is not None

    def test_timestamp_is_not_content(self):
        a = AssetModel(asset_id="d", user_id="u", title="T", updated_at=NOW)
        b = AssetModel(asset_id="d", user_id="u", title="T")
        assert a == b
        assert "updated_at" not in a.to_dict()


class TestCopyDashboard:
    def test_copies_contents_under_new_identity(self):
        store = MemoryAssetStore()
        source = store.create_asset("alice", "Sales")
        source.items = [
            AssetItem(instance_id="n1", component_id="A/source"),
            AssetItem(instance_id="n2", component_id="A/view"),
        ]
        source.edges = [AssetEdge("n1", "out", "n2", "in")]
        source.tile_layout = [{"instance_id": "n1", "width": 50, "height": 300}]
        source.settings = {"refresh_period": 5}
        source.permission = Permission.from_spec(allow_users=["carol"])
        store.save_asset(source)

        copy = copy_dashboard(store, store.load_asset("alice", source.asset_id), "bob", "X")

        stored = store.load_asset("bob", copy.asset_id)
        assert copy.asset_id != source.asset_id
        assert (stored.user_id, stored.title) == ("bob", "X")
        assert stored.permission == Permission()
        assert [(i.instance_id, i.component_id, i.config) for i in stored.items] == [
            (i.instance_id, i.component_id, i.config) for i in source.items
        ]
        for copied_item, orig_item in zip(stored.items, source.items, strict=True):
            assert copied_item.uid != orig_item.uid
            assert copied_item.copied_from == {"asset": source.asset_id, "uid": orig_item.uid}
        assert stored.edges == source.edges
        assert stored.tile_layout == source.tile_layout
        assert stored.settings == source.settings
        assert store.load_asset("alice", source.asset_id).title == "Sales"

    def test_json_store_copy(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path / "dashboards")
        source = store.create_asset("alice", "Sales")
        copy = copy_dashboard(store, source, "alice", "Sales copy")
        assert copy.asset_id == "sales-copy"
        assert store.load_asset("alice", "sales-copy").title == "Sales copy"

    def test_copy_conflict_preserves_a_replacement_at_the_same_slug(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path / "dashboards")
        source = store.create_asset("alice", "Sales")
        save = store.save_asset

        def replace_before_save(model):
            store.delete_asset("alice", model.asset_id)
            replacement = store.create_asset("alice", "Sales Copy")
            assert replacement.asset_id == model.asset_id
            save(model)

        monkeypatch.setattr(store, "save_asset", replace_before_save)
        with pytest.raises(AssetConflictError):
            copy_dashboard(store, source, "alice", "Sales copy")
        assert store.load_asset("alice", "sales-copy").title == "Sales Copy"

    def test_failed_save_leaves_no_empty_dashboard(self):
        class FailingStore(MemoryAssetStore):
            def save_asset(self, dashboard):
                if dashboard.items:
                    raise AssetStoreError("disk full")
                super().save_asset(dashboard)

        store = FailingStore()
        source = AssetModel(
            asset_id="s",
            user_id="alice",
            title="S",
            items=[AssetItem(instance_id="n1", component_id="A/source")],
        )
        with pytest.raises(AssetStoreError):
            copy_dashboard(store, source, "alice", "S copy")
        assert store.list_assets("alice") == []

    def test_unique_title_numbers_taken_titles(self):
        store = MemoryAssetStore()
        assert unique_title(store, "alice", "Sales copy") == "Sales copy"
        store.create_asset("alice", "Sales copy")
        store.create_asset("alice", "Sales copy 2")
        store.create_asset("bob", "Sales copy 3")
        assert unique_title(store, "alice", "Sales copy") == "Sales copy 3"


class TestParseDashboardFile:
    def test_round_trips_an_export(self):
        model = AssetModel(
            asset_id="d",
            user_id="alice",
            title="Sales",
            items=[AssetItem(instance_id="n1", component_id="A/source")],
        )
        parsed = parse_dashboard_file(json.dumps(export_model(model)), "bob")
        assert (parsed.user_id, parsed.title) == ("bob", "Sales")
        assert parsed.items == model.items
        assert parsed.revision is None

    def test_untitled_file(self):
        assert parse_dashboard_file('{"items": []}', "bob").title == "Untitled"

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            ("not json", "Not valid JSON"),
            ("[]", "Not a FlowDash dashboard export"),
            ('{"title": "x"}', "Not a FlowDash dashboard export"),
            ('{"items": [{"component_id": "a"}]}', "Malformed dashboard export"),
        ],
    )
    def test_rejects_invalid_files(self, content, message):
        with pytest.raises(ValueError, match=message):
            parse_dashboard_file(content, "bob")


class TestThumbnail:
    def _model(self, layout, items=("a", "b", "c"), edges=()):
        return AssetModel(
            asset_id="d",
            user_id="u",
            title="T",
            items=[AssetItem(instance_id=i, component_id=f"S/{i}") for i in items],
            edges=list(edges),
            tile_layout=layout,
        )

    def test_tiles_flow_into_rows_in_index_order(self):
        model = self._model(
            [
                {"instance_id": "a", "index": 2, "width": 100, "height": 200},
                {"instance_id": "b", "index": 0, "width": 60, "height": 300},
                {"instance_id": "c", "index": 1, "width": 40, "height": 250},
            ]
        )
        assert _tile_boxes(model) == [
            (0.0, 0.0, 60.0, 300.0, "b"),
            (60.0, 0.0, 40.0, 250.0, "c"),
            (0.0, 300.0, 100.0, 200.0, "a"),
        ]

    def test_hidden_tiles_are_skipped_and_missing_entries_use_defaults(self):
        model = self._model([{"instance_id": "a", "visible": False}])
        assert [box[4] for box in _tile_boxes(model)] == ["b", "c"]
        assert _tile_boxes(model)[0][2:4] == (50.0, 300.0)

    def test_controls_are_drawn_beside_the_grid_where_the_dashboard_puts_them(self):
        model = self._model(
            [
                {"instance_id": "a"},
                {"instance_id": "b", "width": 100, "height": 200},
                {"instance_id": "c", "area": "top"},
            ],
            items=("a", "b", "c", "d"),
        )
        model.settings["controls_position"] = "left"
        boxes = _thumbnail_boxes(model, controls={"S/a"})
        # a is a control in the left sidebar, c moved to the top row; the grid holds b and d.
        assert [box[4] for box in boxes if box[5]] == ["a", "c"]
        side, top = boxes[0], boxes[1]
        assert side[:3] == (0.0, 0.0, 18.0)
        assert top[0] == 18.0 and top[1] == 0.0
        grid = [box for box in boxes if not box[5]]
        assert [box[4] for box in grid] == ["b", "d"]
        assert all(box[0] >= 18.0 and box[1] >= top[3] for box in grid)
        assert grid[0][2] == pytest.approx(82.0)
        html = thumbnail_html(model, {}, {"S/a"})
        assert html.count('class="tile control"') == 2
        tiles = thumbnail_tiles(model, {}, {"S/a"})
        assert [tile["control"] for tile in tiles] == [True, True, False, False]
        assert tiles[0]["left"] == 0.0 and tiles[2]["width"] == pytest.approx(82.0)

    def test_controls_go_to_the_top_row_by_default_and_stay_off_the_grid(self):
        model = self._model([], items=("a", "b"))
        boxes = _thumbnail_boxes(model, controls={"S/a"})
        assert boxes[0][:2] == (0.0, 0.0) and boxes[0][4:] == ("a", True)
        assert boxes[1][4:] == ("b", False) and boxes[1][0] == 0.0 and boxes[1][1] > 0
        assert [box[4] for box in _thumbnail_boxes(model)] == ["a", "b"]

    def test_empty_dashboard(self):
        html = thumbnail_html(self._model([], items=()), {})
        assert "No components yet" in html

    def test_icons_from_metadata_then_wiring(self):
        model = self._model(
            [],
            edges=[AssetEdge("a", "out", "b", "in"), AssetEdge("b", "out", "c", "in")],
        )
        html = thumbnail_html(model, {"S/a": None, "S/b": None, "S/c": "map"})
        assert [icon in html for icon in ("storage", "filter_alt", "map")] == [True] * 3
        assert "help_outline" in thumbnail_html(model, {})


def _entry(**metadata):
    return RegistryEntry.from_app(
        register(page=False, component=True, **metadata)(lambda config: None), app_id="Demo/x"
    )


class TestComponentIcon:
    """The launcher picks icons using the rules the palette and gallery group components by."""

    @pytest.mark.parametrize(
        ("metadata", "icon"),
        [
            ({"provides": ["rows"]}, "storage"),
            ({"provides": ["rows"], "requires": ["query"]}, "filter_alt"),
            ({"requires": ["rows"]}, "insert_chart"),
            (
                {"requires": ["query"], "provides": ["rows"], "tags": ["source"]},
                "storage",
            ),
        ],
    )
    def test_declared_ports_and_tags(self, metadata, icon):
        entry = _entry(**metadata)
        assert entry_icon(entry, None) == icon

    def test_unknown_ports_get_no_icon(self):
        entry = _entry()
        assert entry_icon(entry, None) is None
        assert entry_icon(_entry(icon="map"), None) == "map"


class TestLauncher:
    async def test_build_launcher_reuses_one_instance(self, app):
        first = app._build_launcher()
        assert isinstance(first, Launcher)
        assert app._build_launcher() is first

    async def test_cards_sorted_by_last_edit(self, app):
        _dashboard(app, "Older")
        _dashboard(app, "Newer")
        with app.store._get_conn() as conn:
            conn.execute("UPDATE assets SET updated_at = datetime('now', '-1 day')")
            conn.execute("UPDATE assets SET updated_at = datetime('now') WHERE title = 'Newer'")
        assert _card_titles(app._build_launcher()) == ["Newer", "Older"]

    async def test_sort_by_name(self, app):
        for title in ("beta", "Alpha", "gamma"):
            _dashboard(app, title)
        launcher = app._build_launcher()
        launcher.sort = "name"
        assert _card_titles(launcher) == ["Alpha", "beta", "gamma"]
        assert launcher._browser.sort == "name"

    async def test_the_browser_sets_sort_filter_and_view(self, app):
        _dashboard(app, "A")
        launcher = app._build_launcher()
        assert launcher._browser.sort_labels == {"edited": "Last edited", "name": "Name"}
        launcher._browser.param.update(sort="name", owner="owned", view_mode="list")
        assert (launcher.sort, launcher.filter, launcher.view_mode) == ("name", "owned", "list")

    async def test_owner_filter(self, app):
        _dashboard(app, "Mine")
        _dashboard(app, "Theirs", owner="maya")
        launcher = app._build_launcher()
        assert sorted(_card_titles(launcher)) == ["Mine", "Theirs"]
        assert launcher._browser.owner_labels == {
            "all": "Anyone",
            "owned": "Me",
            "shared": "Shared with me",
        }
        assert {item["title"]: item["owned"] for item in launcher._browser.items} == {
            "Mine": True,
            "Theirs": False,
        }

        launcher._browser.owner = "owned"
        assert launcher.filter == "owned"
        assert _card_titles(launcher) == ["Mine"]

        launcher._browser.owner = "shared"
        assert _card_titles(launcher) == ["Theirs"]

    async def test_kind_chips_count_and_filter_each_kind(self, app):
        app.chats = True
        _dashboard(app, "Sales")
        _dashboard(app, "Board deck", kind=REPORT_KIND)
        _dashboard(app, "Wind overview", kind=REPORT_KIND)
        _dashboard(app, "Which state?", kind=CHAT_KIND)
        _dashboard(app, "Their chat", owner="maya", kind=CHAT_KIND)
        launcher = app._build_launcher()
        assert launcher._browser.kinds == [
            {"key": "all", "label": "All", "count": 4},
            {"key": "dashboard", "label": "Dashboards", "count": 1},
            {"key": "report", "label": "Reports", "count": 2},
            {"key": "chat", "label": "Chats", "count": 1},
        ]
        assert launcher._browser.kind == "all"

        launcher._browser.kind = "report"
        assert launcher.kind == "report"
        assert sorted(_card_titles(launcher)) == ["Board deck", "Wind overview"]

        launcher._browser.kind = "chat"
        assert _card_titles(launcher) == ["Which state?"]

    async def test_new_offers_a_chat_only_with_the_ask_home_and_a_model(self, app, monkeypatch):
        launcher = app._build_launcher()
        assert "chat" not in [i.get("new") for i in launcher._browser.new_items if i]
        app.home = "explore"
        monkeypatch.setattr(app, "_can_ask", lambda: True)
        launcher.refresh()
        assert launcher._browser.new_items[0] == {"label": "Chat", "icon": "forum", "new": "chat"}
        went = []
        monkeypatch.setattr(app, "_request_navigation", went.append)
        launcher.new("chat")
        assert went == ["/"]

    async def test_new_runs_only_what_its_menu_offers(self, app, monkeypatch):
        launcher = app._build_launcher()
        went = []
        monkeypatch.setattr(app, "_request_navigation", went.append)
        monkeypatch.setattr(app, "_show_ask_home", lambda: went.append("ask"))
        launcher._browser._handle_msg({"type": "new", "new": "chat"})
        launcher._browser._handle_msg({"type": "new", "new": "template"})
        assert went == []
        assert not launcher._import_dialog.open
        _new(launcher, "Import a file")
        assert launcher._import_dialog.open

    async def test_the_import_dialog_is_built_when_first_opened(self, app):
        launcher = app._build_launcher()
        assert launcher._import_dialog_obj is None
        assert not any(isinstance(o, pn.ui.Dialog) for o in launcher._layout.objects)
        _new(launcher, "Import a file")
        dialog = launcher._import_dialog_obj
        assert dialog is not None and dialog.open
        assert dialog in launcher._layout.objects
        launcher.refresh()
        assert dialog in launcher._layout.objects

    async def test_a_disabled_menu_item_does_not_run(self, app, monkeypatch):
        model = _dashboard(app, "Sales")
        launcher = app._build_launcher()
        entry = next(e for e in _menu(launcher, model.asset_id) if e and e["label"] == "Delete")
        disabled = [
            dict(item, disabled=True) if item and item["label"] == "Delete" else item
            for item in launcher._menu_items(model)
        ]
        monkeypatch.setattr(launcher, "_menu_items", lambda m: disabled)
        ran = []
        monkeypatch.setattr(app, "_on_dashboard_action", lambda *args: ran.append(args))
        launcher._browser._handle_msg(
            {"type": "action", "id": model.asset_id, "action": entry["action"]}
        )
        assert ran == []

    async def test_chats_are_left_out_unless_the_app_lists_them(self, app):
        _dashboard(app, "Sales")
        _dashboard(app, "A question", kind=CHAT_KIND)
        launcher = app._build_launcher()
        assert _card_titles(launcher) == ["Sales"]
        assert [(k["key"], k["count"]) for k in launcher._browser.kinds] == [
            ("all", 1),
            ("dashboard", 1),
            ("report", 0),
        ]

    async def test_search_keeps_titles_with_the_text(self, app):
        for title in ("Fleet overview", "Turbine health", "Wind overview"):
            _dashboard(app, title)
        launcher = app._build_launcher()
        launcher._browser.search = "OVERVIEW"
        assert launcher.search == "OVERVIEW"
        assert sorted(_card_titles(launcher)) == ["Fleet overview", "Wind overview"]

    async def test_python_filters_reach_the_browser(self, app):
        _dashboard(app, "Mine")
        launcher = app._build_launcher()
        launcher.param.update(filter="shared", kind="report", search="x", view_mode="list")
        browser = launcher._browser
        assert (browser.owner, browser.kind, browser.search, browser.view_mode) == (
            "shared",
            "report",
            "x",
            "list",
        )
        assert launcher.assets == []

    async def test_filter_survives_refresh(self, app):
        _dashboard(app, "Mine")
        launcher = app._build_launcher()
        launcher.filter = "owned"
        assert app._build_launcher().filter == "owned"

    async def test_list_view_fields(self, app):
        _dashboard(app, "Mine")
        item = _item(app._build_launcher())
        assert (item["kind_label"], item["owner_label"], item["sharing"]["text"]) == (
            "Dashboard",
            "You",
            "Everyone",
        )
        assert item["updated_text"] == "just now"

    async def test_card_text(self, app):
        theirs = _dashboard(app, "Theirs", owner="maya", items=["Analytics/chart"])
        _dashboard(app, "Empty one")
        launcher = app._build_launcher()
        # Who owns it has its own row; the meta line says what and when.
        assert {item["meta"] for item in launcher._browser.items} == {"Edited just now"}
        item = _item(launcher, theirs.asset_id)
        assert (item["kind_label"], item["kind_icon"], item["initials"]) == (
            "Dashboard",
            "space_dashboard",
            "MA",
        )
        assert [tile["icon"] for tile in item["thumb"]["tiles"]] == ["bar_chart"]

    async def test_the_items_carry_text_not_markup(self, app):
        _dashboard(app, "<b>Bold</b>")
        item = _item(app._build_launcher())
        assert item["title"] == "<b>Bold</b>"

    @pytest.mark.parametrize(
        ("permission", "default_allow", "expected"),
        [
            (
                Permission.from_spec(allow_users=["ak"], allow_groups=["ops"]),
                True,
                "Shared with 2",
            ),
            (Permission(), True, "Everyone"),
            (Permission(), False, "Only you"),
        ],
    )
    async def test_sharing_indicator(self, app, permission, default_allow, expected):
        _dashboard(app, "Mine", permission=permission)
        app.auth_config = AuthConfig(default_allow=default_allow)
        assert _item(app._build_launcher())["sharing"]["text"] == expected

    async def test_admin_menu(self, app):
        _dashboard(app, "Mine")
        menu = _menu(app._build_launcher())
        # The card itself opens, so its menu has no Open.
        assert _labels(menu) == [
            "Edit",
            "Rename",
            "Duplicate",
            "Share",
            "Download as file",
            "Download as YAML",
            "---",
            "Delete",
        ]
        assert [entry["label"] for entry in menu if entry and entry.get("color")] == ["Delete"]

    async def test_viewer_menu(self, app):
        _dashboard(app, "Theirs", owner="maya")
        menu = _menu(app._build_launcher())
        assert _labels(menu) == ["Duplicate", "Download as file", "Download as YAML"]
        assert not [entry for entry in menu if entry.get("color")]

    async def test_nav_menus_have_no_dividers(self, app):
        # pmui's MenuList fails to render item actions that contain a divider.
        _dashboard(app, "Mine")
        (item,) = [i for i in app._get_dashboard_menu_items() if i["label"] == "Mine"]
        assert None not in item["actions"]
        assert [a["label"] for a in item["actions"]][-1] == "Delete"

    async def test_editor_menu(self, app):
        _dashboard(app, "Theirs", owner="maya")
        app._can_edit_dashboard = lambda dashboard: True
        assert _labels(_menu(app._build_launcher())) == [
            "Edit",
            "Duplicate",
            "Download as file",
            "Download as YAML",
        ]

    async def test_card_click_opens_dashboard(self, app, location):
        model = _dashboard(app, "Mine")
        app._load_page_layout = lambda: None
        launcher = app._build_launcher()
        launcher._browser._handle_msg({"type": "open", "id": model.asset_id})
        assert location.pathname == f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert location.search == ""

    async def test_opening_an_asset_not_listed_does_nothing(self, app, location):
        app._load_page_layout = lambda: None
        launcher = app._build_launcher()
        location.pathname = "/browse"
        launcher._browser._handle_msg({"type": "open", "id": "missing"})
        assert location.pathname == "/browse"

    async def test_menu_open_navigates(self, app, location):
        model = _dashboard(app, "Mine")
        app._load_page_layout = lambda: None
        launcher = app._build_launcher()
        launcher._browser._handle_msg({"type": "action", "id": model.asset_id, "action": "Open"})
        assert location.pathname == f"{ASSET_ROUTE_PREFIX}{model.asset_id}"

    async def test_menu_share_opens_share_dialog(self, app):
        model = _dashboard(app, "Mine")
        _pick(app._build_launcher(), model.asset_id, "Share")
        assert app._share_dialog.open is True
        assert app._editor._settings_view._target_id == model.asset_id
        assert app._editor._settings_view.section == "sharing"

    async def test_share_dialog_is_mounted_on_the_launcher(self, app, location):
        location.pathname = "/"
        await app._load_page_layout()
        assert app._share_dialog_host in app._page.main
        assert app._share_dialog in app._share_dialog_host

    async def test_menu_delete_opens_delete_dialog(self, app):
        model = _dashboard(app, "Mine")
        _pick(app._build_launcher(), model.asset_id, "Delete")
        assert app._dialog.open is True
        assert app._dialog_context == {"action": "delete", "asset_id": model.asset_id}

    async def test_rename_refreshes_open_launcher(self, app):
        model = _dashboard(app, "Old")
        launcher = app._build_launcher()
        assert app._rename_dashboard(model.asset_id, "New")
        assert _card_titles(launcher) == ["New"]

    async def test_pages_section_lists_pages_but_not_components(self, app):
        _dashboard(app, "Mine")
        launcher = app._build_launcher()
        pages = _section(launcher, "flowdash-launcher-pages")
        html = " ".join(card[0].object.object for card in pages[1])
        assert "Overview" in html
        assert "Chart" not in html

    async def test_pages_section_appears_only_on_browse_not_reports_or_chats(self, app):
        _dashboard(app, "Mine")
        assert _section(app._build_launcher(), "flowdash-launcher-pages") is not None
        assert _section(app._reports_page(), "flowdash-launcher-pages") is None
        assert _section(app._chats_page(), "flowdash-launcher-pages") is None

    async def test_components_are_not_on_browse(self, app):
        _dashboard(app, "One", items=["Analytics/chart"])
        launcher = app._build_launcher()
        assert _section(launcher, "flowdash-launcher-components") is None


class TestEmptyState:
    async def test_first_run(self, app):
        launcher = app._build_launcher()
        browser = launcher._browser
        # The page says so in one line; New stays in the header, so there are no buttons.
        assert browser.items == []
        assert browser.empty == {
            "icon": "space_dashboard",
            "title": "No assets yet",
            "text": "Dashboards and reports you and your team make show up here.",
        }
        assert _section(launcher, "flowdash-launcher-empty") is None
        assert _section(launcher, "flowdash-launcher-components") is None
        assert _section(launcher, "flowdash-launcher-pages") is not None
        assert launcher._layout[0] is browser
        assert _labels(browser.new_items)[:2] == ["Dashboard", "Report"]

    async def test_first_run_names_chats_with_the_ask_home(self, app):
        app.home = "explore"
        launcher = app._build_launcher()
        assert launcher._browser.empty["text"] == (
            "Dashboards, reports and chats you and your team make show up here."
        )

    async def test_new_dashboard_opens_create_dialog(self, app):
        launcher = app._build_launcher()
        _new(launcher, "Dashboard")
        assert app._dialog.open is True
        assert app._dialog.title == "Create dashboard"
        assert app._dialog_context == {"action": "create"}
        assert app._template_picker.visible is False

    async def test_new_report_opens_create_dialog(self, app):
        launcher = app._build_launcher()
        _new(launcher, "Report")
        assert app._dialog.open is True
        assert app._dialog.title == "Create report"
        assert app._dialog_context == {"action": "create", "kind": "report"}
        assert app._template_picker.visible is False

    async def test_new_menu(self, app):
        launcher = app._build_launcher()
        assert _labels(launcher._browser.new_items) == [
            "Dashboard",
            "Report",
            "---",
            "From a template",
            "Import a file",
        ]
        _new(launcher, "From a template")
        assert app._dialog.open is True
        assert app._template_picker.visible is True
        _new(launcher, "Import a file")
        assert launcher._import_dialog.open is True

    async def test_browse_names_itself_and_offers_every_kind(self, app):
        _dashboard(app, "Mine")
        launcher = app._build_launcher()
        browser = launcher._browser
        assert (browser.title, browser.new_label, browser.new_primary) == ("Browse", "New", "")
        assert browser.show_kinds
        assert browser.columns == ["kind", "owner", "edited", "sharing"]
        assert launcher._layout.styles["max-width"].startswith("calc(var(--fd-width-wide")

    async def test_first_dashboard_replaces_empty_state(self, app):
        launcher = app._build_launcher()
        _dashboard(app, "First")
        app._refresh_sidebar_dashboards()
        assert _card_titles(launcher) == ["First"]


class TestDuplicate:
    async def test_duplicate_from_card(self, app):
        source = _dashboard(app, "Sales", items=["Analytics/chart"])
        launcher = app._build_launcher()
        _pick(launcher, source.asset_id, "Duplicate")
        (copy,) = [m for m in app.store.list_assets(app._user_id) if m.title == "Sales copy"]
        assert [(i.instance_id, i.component_id, i.config) for i in copy.items] == [
            (i.instance_id, i.component_id, i.config) for i in source.items
        ]
        assert copy.items[0].uid != source.items[0].uid
        assert copy.items[0].copied_from == {"asset": source.asset_id, "uid": source.items[0].uid}
        assert sorted(_card_titles(launcher)) == ["Sales", "Sales copy"]

    async def test_duplicate_twice_numbers_the_copy(self, app):
        source = _dashboard(app, "Sales")
        app._duplicate_dashboard(source.asset_id)
        app._duplicate_dashboard(source.asset_id)
        titles = sorted(m.title for m in app.store.list_assets(app._user_id))
        assert titles == ["Sales", "Sales copy", "Sales copy 2"]

    async def test_viewer_duplicates_into_own_unshared_dashboard(self, app):
        source = _dashboard(app, "Theirs", owner="maya")
        copy = app._duplicate_dashboard(source.asset_id)
        assert copy.user_id == app._user_id
        assert copy.permission == Permission()

    async def test_duplicate_inaccessible_dashboard_is_refused(self, app):
        source = _dashboard(app, "Private", owner="maya")
        app.store.set_permission(source.asset_id, Permission.from_spec(allow_users=["x"]))
        assert app._duplicate_dashboard(source.asset_id) is None
        assert app.store.list_assets(app._user_id) == []

    async def test_store_failure_is_reported(self, app):
        source = _dashboard(app, "Sales")
        messages = []
        app._notify = lambda severity, message, duration=3000: messages.append(message)

        def refuse(user_id, title):
            raise AssetStoreError("Quota reached.")

        app.store.create_asset = refuse
        assert app._duplicate_dashboard(source.asset_id) is None
        assert messages == ["Quota reached."]

    async def test_duplicate_from_nav_drawer(self, app):
        source = _dashboard(app, "Sales")
        app._refresh_sidebar_dashboards()
        app._on_nav_menu_action(
            "Duplicate", {"label": "Sales", "path": f"{ASSET_ROUTE_PREFIX}{source.asset_id}"}
        )
        assert any(m.title == "Sales copy" for m in app.store.list_assets(app._user_id))


class TestDownload:
    async def test_download_sends_the_editor_export(self, app):
        source = _dashboard(app, "Sales Q3/Q4", items=["Analytics/chart"])
        _pick(app._build_launcher(), source.asset_id, "Download as file")
        downloader = app._downloader
        assert downloader in app._page_dialogs
        assert downloader.filename == "Sales_Q3_Q4.json"
        assert downloader.data is not None
        payload = json.loads(downloader.callback().getvalue())
        stored = app.store.load_asset(app._user_id, source.asset_id)
        assert payload == export_model(stored)
        assert "asset_id" not in payload
        assert payload["items"][0]["component_id"] == "Analytics/chart"

    async def test_download_inaccessible_dashboard_is_refused(self, app):
        source = _dashboard(app, "Private", owner="maya")
        app.store.set_permission(source.asset_id, Permission.from_spec(allow_users=["x"]))
        assert app._download_dashboard(source.asset_id) is False
        assert app._downloader.data is None


class TestImport:
    def _export(self, title="Imported", items=("Analytics/chart",)):
        model = AssetModel(
            asset_id="x",
            user_id="someone",
            title=title,
            items=[AssetItem(instance_id=f"n{i}", component_id=c) for i, c in enumerate(items)],
        )
        return json.dumps(export_model(model)).encode()

    async def test_import_creates_and_opens_dashboard(self, app, location):
        app._load_page_layout = lambda: None
        launcher = app._build_launcher()
        launcher._import_input.param.update(filename="sales.json", value=self._export())
        (model,) = app.store.list_assets(app._user_id)
        assert model.title == "Imported"
        assert [item.component_id for item in model.items] == ["Analytics/chart"]
        assert location.pathname == f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert launcher._import_input.value is None

    async def test_import_keeps_titles_unique(self, app):
        _dashboard(app, "Imported")
        app._load_page_layout = lambda: None
        app._import_dashboard_file("x.json", self._export())
        titles = sorted(m.title for m in app.store.list_assets(app._user_id))
        assert titles == ["Imported", "Imported 2"]

    async def test_invalid_file_is_reported(self, app):
        messages = []
        app._notify = lambda severity, message, duration=3000: messages.append(message)
        assert app._import_dashboard_file("notes.json", b"not json") is None
        assert messages and messages[0].startswith("Could not import notes.json: Not valid JSON")
        assert app.store.list_assets(app._user_id) == []


def _section(launcher, css_class):
    return next((o for o in launcher._layout if css_class in o.css_classes), None)


class TestChatCards:
    def _chat(self, turns=(), items=(), scope=()):
        from panel_flowdash.home import SCOPE_SETTING
        from panel_flowdash.turns import AssetTurn

        return AssetModel(
            asset_id="c1",
            user_id="alice",
            title="How many turbines?",
            kind=CHAT_KIND,
            items=[
                AssetItem(instance_id=f"n{i}", component_id=c, origin=o)
                for i, (c, o) in enumerate(items)
            ],
            turns=[AssetTurn(**turn) for turn in turns],
            settings={SCOPE_SETTING: [{"id": f"db:{s}", "label": s} for s in scope]}
            if scope
            else {},
            updated_at=NOW - timedelta(hours=2),
        )

    def test_the_meta_counts_answers_and_names_the_data(self):
        chat = self._chat(
            turns=[
                {"id": "t1", "question": "How many turbines?"},
                {"id": "t2", "question": "By state?"},
                {"id": "t3", "question": "Planned", "status": "pending"},
            ],
            scope=["turbines", "sites"],
        )
        assert chat_meta(chat, NOW) == "2 answers · turbines, sites · 2 hours ago"
        assert chat_meta(self._chat(), NOW) == "2 hours ago"

    def test_the_thumbnail_shows_the_latest_question_and_answer(self):
        chat = self._chat(
            turns=[
                {"id": "t1", "question": "How many turbines?", "summary": "Added a count"},
                {"id": "t2", "question": "By state?", "summary": "Added a bar chart by state"},
            ],
            items=[("Count", "t1"), ("Bars", "t2")],
        )
        assert chat_thumbnail(chat, {"Bars": "bar_chart", "Count": "pin"}) == {
            "type": "chat",
            "question": "By state?",
            "icon": "bar_chart",
            "summary": "Added a bar chart by state",
        }

    def test_the_thumbnail_and_the_count_agree_when_nodes_are_gone(self):
        turns = [
            {"id": "t1", "question": "How many turbines?", "summary": "Added a count"},
            {"id": "t2", "question": "By state?", "summary": "Added a bar chart by state"},
        ]
        thumb = chat_thumbnail(self._chat(turns, items=[("Count", "t1")]), {"Count": "pin"})
        assert (thumb["question"], thumb["icon"], thumb["summary"]) == (
            "How many turbines?",
            "pin",
            "Added a count",
        )
        thumb = chat_thumbnail(self._chat(turns))
        assert (thumb["question"], thumb["icon"], thumb["summary"]) == (
            "By state?",
            "notes",
            "Added a bar chart by state",
        )

    def test_a_chat_without_answers_says_so(self):
        thumb = chat_thumbnail(self._chat())
        assert thumb["question"] == "How many turbines?"
        assert thumb["icon"] is None
