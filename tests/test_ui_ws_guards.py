"""Components act on what the server decided, not on params or messages a modified browser sends.

Synced params can be rewritten by the browser and custom messages sent at any
time, so each test first changes the component the way a modified client
could (``_process_events`` is how browser changes arrive) and then checks the
change does not reach the dashboard.
"""

import asyncio
import json

import panel as pn
import pytest

from panel_flowdash import Permission, SpecSetting
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.chat_page import ChatBar
from panel_flowdash.ui.report_editing import BlockDrag, BlockResize, InsertBar, TextBlockEditor
from panel_flowdash.ui.settings_dialog import SharingAccess
from panel_flowdash.ui.spec_field import APPLY_DELAY, SpecEditor
from panel_flowdash.ui.text_editor import TextEditor
from panel_flowdash.ui.tile import Tile
from panel_flowdash.ui.tile_drag import TileDrag

SETTINGS = [SpecSetting("title", label="Title")]

SPEC = {"mark": "bar", "title": "Old"}


def _from_browser(component, **props):
    component._process_events(props)


# ----------------------------------------------------------------------
# SpecEditor
# ----------------------------------------------------------------------


class TestSpecEditor:
    async def test_a_disabled_editor_ignores_edits_from_the_browser(self):
        field = SpecEditor(value=dict(SPEC), settings=SETTINGS, live=True, disabled=True)
        _from_browser(field._controls["title"][1], value="Form")
        _from_browser(field.editor, value=json.dumps({"mark": "line"}))
        _from_browser(field.editor, value_input=json.dumps({"mark": "point"}))
        await asyncio.sleep(APPLY_DELAY + 0.3)
        assert field.flush()
        assert field.value == SPEC

    async def test_an_enabled_editor_takes_edits_from_the_browser(self):
        field = SpecEditor(value=dict(SPEC), settings=SETTINGS, live=True)
        _from_browser(field._controls["title"][1], value="Form")
        assert field.value["title"] == "Form"
        _from_browser(field.editor, value=json.dumps({"mark": "line"}))
        assert field.value == {"mark": "line"}
        _from_browser(field.editor, value_input=json.dumps({"mark": "point"}))
        await asyncio.sleep(APPLY_DELAY + 0.3)
        assert field.value == {"mark": "point"}


# ----------------------------------------------------------------------
# Tile
# ----------------------------------------------------------------------


def _tile():
    calls = []
    tile = Tile(
        pn.ui.Markdown("view"),
        title="Fleet",
        label="Fleet",
        on_inspect=lambda: calls.append("inspect"),
        on_show_in_editor=lambda: calls.append("editor"),
        on_how_made=lambda: calls.append("how_made"),
        on_node_action=lambda key: calls.append(f"node:{key}"),
        on_comments=lambda: calls.append("comments"),
    )
    return tile, calls


def _send_every_action(tile):
    tile._handle_msg({"type": "inspect"})
    tile._handle_msg({"type": "note", "action": "comments"})
    for action in ("editor", "how_made", "comment", "node:test.save"):
        tile._handle_msg({"type": "menu", "action": action})
    tile._handle_msg({"type": "expand"})


class TestTile:
    def test_actions_the_browser_turned_on_are_refused(self):
        tile, calls = _tile()
        tile.set_actions(inspect=False, show_in_editor=False)
        tile.set_chrome(False)
        _from_browser(
            tile,
            chrome=True,
            inspectable=True,
            menu=[
                {"label": "x", "icon": "x", "action": a}
                for a in ("editor", "how_made", "comment", "node:test.save")
            ],
            notes=[{"kind": "comments", "action": "comments"}],
        )
        _send_every_action(tile)
        assert calls == [] and not tile.expanded
        tile.set_chrome(True)
        _send_every_action(tile)
        assert calls == []

    def test_actions_the_server_offers_run(self):
        tile, calls = _tile()
        tile.set_actions(
            inspect=True,
            show_in_editor=True,
            how_made=True,
            node_actions=[("test.save", "Save", None)],
        )
        tile.set_comments(2, offer=True)
        _send_every_action(tile)
        assert calls == ["inspect", "comments", "editor", "how_made", "comments", "node:test.save"]
        assert tile.expanded


# ----------------------------------------------------------------------
# TileDrag, BlockDrag, BlockResize
# ----------------------------------------------------------------------


def _tile_drag():
    calls = []
    drag = TileDrag(
        on_move=lambda *args: calls.append(("move", *args)),
        on_refuse=lambda *args: calls.append(("refuse", *args)),
        on_release=lambda *args: calls.append(("release", *args)),
    )
    return drag, calls


def _drop(drag, area):
    for action in ("release", "refuse", "move"):
        drag._handle_msg({"action": action, "id": "n1", "area": area})


class TestTileDrag:
    def test_drags_the_browser_enabled_are_refused(self):
        drag, calls = _tile_drag()
        _from_browser(drag, enabled=True, areas=["top", "sidebar"])
        assert not drag.enabled and drag.areas == []
        _drop(drag, "grid")
        drag.param.update(enabled=True, areas=["top"])
        _from_browser(drag, areas=["top", "sidebar"])
        _drop(drag, "sidebar")
        _from_browser(drag, enabled=False)
        assert drag.enabled
        assert calls == []

    def test_drags_the_server_enabled_are_reported(self):
        drag, calls = _tile_drag()
        drag.param.update(enabled=True, areas=["top"])
        _drop(drag, "top")
        _drop(drag, "grid")
        assert calls == [
            ("release", "n1"),
            ("refuse", "n1", "top"),
            ("move", "n1", "top", None),
            ("release", "n1"),
            ("refuse", "n1", "grid"),
            ("move", "n1", "grid", None),
        ]


class TestBlockDragAndResize:
    def test_moves_and_resizes_the_browser_enabled_are_refused(self):
        calls = []
        drag = BlockDrag(on_move=lambda *args: calls.append(("move", *args)))
        resize = BlockResize(on_resize=lambda *args: calls.append(("resize", *args)))
        _from_browser(drag, enabled=True)
        _from_browser(resize, enabled=True)
        drag._handle_msg({"index": 0, "to": 1})
        resize._handle_msg({"index": 0, "height": 300})
        assert calls == [] and not drag.enabled and not resize.enabled

    def test_moves_and_resizes_the_server_enabled_run(self):
        calls = []
        drag = BlockDrag(on_move=lambda *args: calls.append(("move", *args)), enabled=True)
        resize = BlockResize(on_resize=lambda *args: calls.append(("resize", *args)), enabled=True)
        drag._handle_msg({"index": 0, "to": 1})
        resize._handle_msg({"index": 0, "height": 300})
        assert calls == [("move", 0, 1), ("resize", 0, 300, False)]


# ----------------------------------------------------------------------
# InsertBar
# ----------------------------------------------------------------------


class TestInsertBar:
    def test_ask_is_refused_while_it_is_not_enabled(self):
        asked = []
        bar = InsertBar(
            on_insert=lambda _block: None,
            on_ask=lambda *args: asked.append(args),
            on_close=lambda: None,
            ask_enabled=False,
        )
        _from_browser(bar.question, value_input="Add a chart")
        bar.question.param.trigger("enter_pressed")
        assert asked == []
        bar.ask_enabled = True
        bar.question.param.trigger("enter_pressed")
        assert asked == [("Add a chart", None)]


# ----------------------------------------------------------------------
# TextEditor and TextBlockEditor
# ----------------------------------------------------------------------


class TestTextEditor:
    @pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "enabled"])
    def test_typing_from_the_browser(self, disabled):
        editor = TextEditor(value="Hello", inline=False, disabled=disabled)

        _from_browser(editor._editor, value="Changed")

        assert (editor.value == "Hello") is disabled

    @pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "enabled"])
    def test_insert(self, disabled):
        editor = TextEditor(value="Hello", inline=True, disabled=disabled)

        editor.insert(" there")

        assert (editor.value == "Hello") is disabled


class TestTextBlockEditor:
    def _block(self, disabled):
        committed = []
        block = TextBlockEditor(
            "Hello",
            "<p>Hello</p>",
            on_commit=committed.append,
            choices=lambda: [{"label": "Value", "ref": "n1.val"}],
            disabled=disabled,
        )
        return block, committed

    @pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "enabled"])
    def test_insert_value_menu(self, disabled):
        block, _committed = self._block(disabled)

        block.insert_value.clicks += 1

        assert block.value_popup.open is not disabled

    @pytest.mark.parametrize("disabled", [True, False], ids=["disabled", "enabled"])
    def test_inserting_a_value(self, disabled):
        block, committed = self._block(disabled)

        block._on_value({"ref": "n1.val"})

        assert committed == ([] if disabled else ["Hello{{ n1.val }}"])


# ----------------------------------------------------------------------
# ChatBar
# ----------------------------------------------------------------------


class TestChatBar:
    def test_a_read_only_title_is_not_renamed(self):
        renamed = []
        bar = ChatBar(
            pn.ui.Button(label="Make"), on_rename=renamed.append, title="Old", editable=False
        )
        _from_browser(bar.field, visible=True, value_input="Hacked")
        bar.field.param.trigger("enter_pressed")
        bar.save_title.clicks += 1
        assert renamed == [] and bar.title == "Old"

    def test_an_editable_title_is_renamed(self):
        renamed = []
        bar = ChatBar(pn.ui.Button(label="Make"), on_rename=renamed.append, title="Old")
        bar.start_rename()
        _from_browser(bar.field, value_input="New")
        bar.save_title.clicks += 1
        assert renamed == ["New"]


# ----------------------------------------------------------------------
# SettingsDialog
# ----------------------------------------------------------------------


def _settings(access):
    editor = FlowDash({}, notifications=False)
    view = editor._settings_view
    deleted = []
    view.param.update(
        delete=lambda asset_id, title: deleted.append((asset_id, title)),
        sharing=lambda _asset_id: access,
    )
    view.show(asset_id="d1", title="Plant")
    return view, deleted


class TestSettingsDialogDelete:
    def test_delete_is_refused_without_access(self):
        view, deleted = _settings(None)
        assert not view._delete_button.visible
        _from_browser(view._delete_button, visible=True)
        view._delete_button.clicks += 1
        assert deleted == []

    @pytest.mark.parametrize("shareable", [True, False])
    def test_delete_runs_with_access(self, shareable):
        access = SharingAccess(owner="alice", permission=Permission(), shareable=shareable)
        view, deleted = _settings(access)
        assert view._delete_button.visible
        view._delete_button.clicks += 1
        assert deleted == [("d1", "Plant")]
