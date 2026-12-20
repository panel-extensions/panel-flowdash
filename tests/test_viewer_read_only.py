"""A viewer's session (``read_only``) refuses every change and download the page can ask for.

The page can send any message over the websocket, including actions its menus
do not show, so each test sends what a modified page could and checks that the
server refuses it, next to the same action by someone who may edit.
"""

import json
from types import SimpleNamespace

import panel as pn
import pytest

from panel_flowdash.asset_store import AssetItem, MemoryAssetStore
from panel_flowdash.auth import Permission
from panel_flowdash.editor import FlowDash
from panel_flowdash.turns import AssetTurn
from panel_flowdash.ui.launcher import send_download
from tests.test_code_panel import settle, setup  # noqa: F401
from tests.test_editor_role import BOB, COMPONENTS, DAVE, SOURCE, _app, location  # noqa: F401

SECRET_URL = "postgresql://scott:tiger@db.example.com/sales"


def _shared(viewers_can_inspect=False):
    """A dashboard of alice's that bob may edit and dave may only view."""
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Plant")
    model.items = [
        AssetItem(instance_id="s1", component_id=SOURCE, config={"url": SECRET_URL}),
        AssetItem(instance_id="s2", component_id=SOURCE),
    ]
    model.settings = {"viewers_can_inspect": viewers_can_inspect}
    model.turns = [AssetTurn(id="t1", actor="alice", run="r1", question="the merger plan")]
    store.save_asset(model)
    store.set_permission(
        model.asset_id, Permission.from_spec(allow_users=["dave"], allow_edit_users=["bob"])
    )
    return store, model.asset_id


async def _open(identity, **params):
    store, did = _shared(**params)
    app = _app(store, identity)
    await app._load_dashboard(did, edit=False)
    return app, store, did


def _editor(read_only=False):
    editor = FlowDash(COMPONENTS, notifications=False, read_only=read_only)
    model = MemoryAssetStore().create_asset("alice", "D")
    model.items = [
        AssetItem(instance_id="s1", component_id=SOURCE),
        AssetItem(instance_id="s2", component_id=SOURCE),
    ]
    editor.load_model(model)
    return editor


def _actions(bar):
    return bar._offered_actions()


class TestEditMode:
    @pytest.mark.parametrize(
        "identity,editable", [(DAVE, False), (BOB, True)], ids=["viewer", "editor"]
    )
    async def test_back_and_forward_to_edit_mode(self, location, identity, editable):  # noqa: F811
        app, _store, did = await _open(identity)
        location.pathname = f"/asset/{did}"
        location.search = "?edit=true"
        location.navigating = True

        app._on_history(SimpleNamespace(name="search", old="", new="?edit=true"))

        assert app._editor.editable is editable
        assert app._editor.read_only is not editable
        assert location.search == ("?edit=true" if editable else "")

    @pytest.mark.parametrize(
        "identity,editable", [(DAVE, False), (BOB, True)], ids=["viewer", "editor"]
    )
    async def test_mode_edit_from_the_bar(self, location, identity, editable):  # noqa: F811
        app, _store, _did = await _open(identity)

        app._on_dashboard_bar_mode("edit")

        assert app._editor.editable is editable

    async def test_viewer_menu_action_is_refused(self, location):  # noqa: F811
        app, _store, _did = await _open(DAVE)
        bar = app._editor._dashboard_bar

        bar._on_overflow({"action": "mode:edit"})

        assert not app._editor.editable
        assert "mode:edit" not in _actions(bar)

    def test_read_only_editor_does_not_start_editing(self):
        editor = _editor(read_only=True)
        editor.editable = False

        editor._start_edit("dataflow")

        assert not editor.editable


class TestCanvasChanges:
    """Messages from the wiring canvas, sent while the editor is read-only."""

    @pytest.mark.parametrize("read_only", [True, False], ids=["viewer", "editor"])
    def test_config_patch(self, read_only):
        editor = _editor(read_only=read_only)
        before = dict(editor._tile_items[0].get("config") or {})

        editor._flow._emit(
            "node_data_changed",
            {"type": "node_data_changed", "node_id": "s1", "patch": {"url": "x"}},
        )
        editor._apply_config_patch("s1", {"url": "y"})

        config = editor._tile_items[0].get("config") or {}
        assert (config == before) is read_only

    @pytest.mark.parametrize("read_only", [True, False], ids=["viewer", "editor"])
    def test_adding_a_component(self, read_only):
        editor = _editor(read_only=read_only)

        editor._on_palette_clicked({"component_id": SOURCE})

        assert (len(editor._tile_items) == 2) is read_only

    @pytest.mark.parametrize("read_only", [True, False], ids=["viewer", "editor"])
    def test_deleting_a_node(self, read_only):
        editor = _editor(read_only=read_only)

        editor._flow._emit("node_deleted", {"type": "node_deleted", "node_id": "s1"})

        assert ("s1" in [item["instance_id"] for item in editor._tile_items]) is read_only

    def test_wiring_is_refused(self):
        editor = _editor(read_only=True)
        sent = []
        editor._flow._send_msg = sent.append
        edge = {
            "id": "e1",
            "source": "s1",
            "sourceHandle": "value",
            "target": "s2",
            "targetHandle": "value",
        }

        editor._flow._emit("edge_added", {"type": "edge_added", "edge": edge})

        assert editor._edge_id_map == {}
        assert sent[-1]["type"] == "edge_rejected"

    @pytest.mark.parametrize("read_only", [True, False], ids=["viewer", "editor"])
    def test_dropping_a_dashboard_file(self, read_only):
        editor = _editor(read_only=read_only)
        content = json.dumps({"title": "Other", "items": []})

        editor._on_component_dropped(
            {"drop_type": "Files", "data": [{"name": "d.json", "content": content}]}
        )

        assert editor._import_dialog.open is not read_only

    @pytest.mark.parametrize("read_only", [True, False], ids=["viewer", "editor"])
    def test_clear_confirmation(self, read_only):
        editor = _editor(read_only=read_only)
        (confirm,) = [
            b for b in editor._clear_dialog.select(pn.ui.Button) if b.label == "Clear canvas"
        ]

        confirm.clicks += 1

        assert (len(editor._tile_items) == 2) is read_only


class TestCodePanel:
    async def test_run_is_refused_when_read_only(self, setup):  # noqa: F811
        editor, query = setup
        editor.open_code_panel(query, "expr")
        panel = editor.code_panel
        await settle(panel)
        editor.read_only = True

        panel.run("p_year == 2016")
        await settle(panel)

        assert editor._component_instances[query].expr == "p_year > 2014"


class TestOverflowActions:
    async def test_viewer_gets_no_edit_or_download_actions(self, location):  # noqa: F811
        app, _store, _did = await _open(DAVE)
        bar = app._editor._dashboard_bar

        offered = _actions(bar)

        assert not offered & {"download", "download_yaml", "import", "clear", "settings"}
        assert bar.download_button not in list(bar._actions)

    async def test_viewer_actions_the_menu_does_not_offer_do_nothing(self, location):  # noqa: F811
        app, _store, _did = await _open(DAVE)
        editor = app._editor
        bar = editor._dashboard_bar
        sent = []
        bar.download_button._transfer = lambda: sent.append(True)

        for action in ("download", "download_yaml", "import", "clear", "settings", "reset_view"):
            bar._on_overflow({"action": action})

        assert sent == []
        assert not editor._clear_dialog.open
        assert not editor._settings_view.dialog.open
        assert len(editor._tile_items) == 2

    async def test_editor_may_download_from_the_menu(self, location):  # noqa: F811
        app, _store, _did = await _open(BOB)
        bar = app._editor._dashboard_bar
        sent = []
        bar.download_button._transfer = lambda: sent.append(True)

        bar._on_overflow({"action": "download"})

        assert sent == [True]

    async def test_period_outside_the_menu_is_refused(self, location):  # noqa: F811
        app, _store, _did = await _open(DAVE)
        bar = app._editor._dashboard_bar

        bar._on_period_chosen({"label": "x", "period": 0.001})
        assert app._editor.settings.refresh_period == 0

        bar._on_period_chosen({"label": "Every minute", "period": 60})
        assert app._editor.settings.refresh_period == 60


class TestDownloads:
    async def test_hidden_download_button_refuses_a_viewer(self, location):  # noqa: F811
        app, _store, _did = await _open(DAVE)

        with pytest.raises(PermissionError):
            app._editor._download_callback()

    @pytest.mark.parametrize("extension", ["json", "yaml"])
    async def test_editor_download_masks_credentials(self, location, extension):  # noqa: F811
        app, _store, _did = await _open(BOB)
        app._editor._download_format = extension

        text = app._editor._download_callback().read()

        assert "tiger" not in text
        assert "db.example.com" in text
        if extension == "json":
            assert json.loads(text)["items"]

    async def test_launcher_download_masks_credentials_and_questions(self, location):  # noqa: F811
        store, did = _shared()
        downloader = pn.ui.FileDownload(visible=False)
        downloader.transfer = lambda download: None

        send_download(downloader, store._load_any(did), questions=False)
        text = downloader.callback().read()

        assert "tiger" not in text
        assert "the merger plan" not in text

    async def test_viewer_who_may_copy_downloads_without_questions(self, location):  # noqa: F811
        app, _store, did = await _open(DAVE, viewers_can_inspect=True)
        app._downloader.transfer = lambda download: None

        assert app._download_dashboard(did)

        text = app._downloader.callback().read()
        assert "the merger plan" not in text
        assert "tiger" not in text

    async def test_editor_download_keeps_questions(self, location):  # noqa: F811
        app, _store, did = await _open(BOB)
        app._downloader.transfer = lambda download: None

        assert app._download_dashboard(did)

        assert "the merger plan" in app._downloader.callback().read()
