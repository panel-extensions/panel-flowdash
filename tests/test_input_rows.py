"""The inspector's input rows and issues, each drawn as one component."""

import hashlib
import pathlib

import pytest

from panel_flowdash.ui.input_rows import InputRows, IssueList

from .test_input_literals import _inspect, _placed, editor  # noqa: F401

HERE = pathlib.Path(__file__).parents[1] / "src" / "panel_flowdash" / "ui"

WIRED = {"name": "a", "label": "A", "wired": True, "origin": "", "summary": "", "ignored": None}
FREE = {"name": "b", "label": "B", "wired": False, "optional": True, "editor": 0, "set": False}


def _actions(view):
    heard = []
    view.on_action(lambda action, name: heard.append((action, name)))
    return heard


def test_a_row_runs_only_the_actions_its_input_offers():
    view = InputRows(rows=[WIRED, FREE])
    heard = _actions(view)

    for msg in [
        {"type": "edge", "name": "a"},
        {"type": "source", "name": "a"},
        {"type": "disconnect", "name": "a"},
        {"type": "clear", "name": "b"},
        {"type": "edge", "name": "b"},
        {"type": "clear", "name": "a"},
        {"type": "edge", "name": "missing"},
        {"type": "remove", "name": "a"},
        "edge",
    ]:
        view._handle_msg(msg)

    assert heard == [("edge", "a"), ("source", "a")]


def test_disconnect_and_clear_run_once_there_is_a_value_to_use():
    view = InputRows(rows=[{**WIRED, "ignored": "30"}, {**FREE, "set": True}])
    heard = _actions(view)

    view._handle_msg({"type": "disconnect", "name": "a"})
    view._handle_msg({"type": "clear", "name": "b"})

    assert heard == [("disconnect", "a"), ("clear", "b")]


def test_rows_rewritten_by_the_browser_offer_nothing_new():
    view = InputRows()
    view.show([WIRED, FREE])
    heard = _actions(view)

    view.rows = [{**WIRED, "ignored": "1"}, {**FREE, "set": True}, {**FREE, "name": "c"}]
    for msg in [
        {"type": "disconnect", "name": "a"},
        {"type": "clear", "name": "b"},
        {"type": "clear", "name": "c"},
        {"type": "edge", "name": ["a"]},
    ]:
        view._handle_msg(msg)

    assert heard == []


def test_updating_a_row_changes_what_it_offers():
    view = InputRows()
    view.show([WIRED, FREE], connected="1 of 2 connected")
    heard = _actions(view)

    view.update_row("b", set=True)
    view._handle_msg({"type": "clear", "name": "b"})

    assert view.rows[1]["set"] and view.connected == "1 of 2 connected"
    assert heard == [("clear", "b")]


def test_only_an_issue_with_a_target_can_be_opened():
    view = IssueList(
        issues=[
            {"label": "Table: Needs Rows", "severity": "warning", "target": True},
            {"label": "Connection: gone", "severity": "info", "target": False},
        ]
    )
    heard = []
    view.on_select(heard.append)

    for index in [0, 1, 2, -1, "0", None]:
        view._handle_msg({"type": "issue", "index": index})

    assert heard == [0]

    view.issues = [{**issue, "target": True} for issue in view.issues * 2]
    for index in [1, 2]:
        view._handle_msg({"type": "issue", "index": index})

    assert heard == [0]


@pytest.mark.parametrize("cls", [InputRows, IssueList], ids=lambda cls: cls.__name__)
def test_the_bundle_was_compiled_from_the_current_source(cls):
    first = cls._bundle.read_text(encoding="utf-8").partition("\n")[0]
    source = (HERE / cls._esm).read_bytes().replace(b"\r\n", b"\n")

    assert first == f"// source {hashlib.sha256(source).hexdigest()[:16]}", (
        "Recompile with `python scripts/compile_components.py`"
    )


@pytest.mark.parametrize("cls", [InputRows, IssueList], ids=lambda cls: cls.__name__)
def test_the_bundle_leaves_react_and_material_ui_out(cls):
    bundle = cls._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 20_000
    assert 'from"react"' in bundle.replace(" ", "")
    assert "createTheme" not in bundle
    assert "MuiButtonBase" not in bundle


class TestInspectorRows:
    async def test_the_rows_hold_the_wiring_and_the_value_fields(self, editor):  # noqa: F811
        num, show = _placed(editor)
        editor.connect(num, "value", show, "value")
        inspector = await _inspect(editor, show)
        rows = {row["name"]: row for row in inspector._inputs.rows}

        assert rows["value"]["wired"]
        assert rows["value"]["origin"] == "from Num, value"
        assert "5" in rows["value"]["summary"]
        edited = [row["editor"] for row in rows.values() if row.get("editor") is not None]
        assert edited == list(range(len(inspector._inputs.editors))) and edited
        assert inspector._inputs.connected == f"1 of {len(rows)} connected"

    async def test_a_row_selects_its_connection_or_its_source(self, editor):  # noqa: F811
        num, show = _placed(editor)
        editor.connect(num, "value", show, "value")
        inspector = await _inspect(editor, show)
        (edge_id,) = editor._edge_id_map

        inspector._inputs._handle_msg({"type": "edge", "name": "value"})
        assert inspector._shown == ("edge", edge_id)

        await _inspect(editor, show)
        inspector._inputs._handle_msg({"type": "source", "name": "value"})
        assert inspector._shown == ("node", num)

    async def test_a_forged_row_does_not_disconnect_an_input(self, editor):  # noqa: F811
        num, show = _placed(editor)
        editor.connect(num, "value", show, "value")
        inspector = await _inspect(editor, show)
        view = inspector._inputs

        view.rows = [{**row, "ignored": "1"} if row["wired"] else row for row in view.rows]
        view._handle_msg({"type": "disconnect", "name": "value"})

        assert len(editor._edge_id_map) == 1

    async def test_clearing_a_value_updates_its_row(self, editor):  # noqa: F811
        _, show = _placed(editor)
        inspector = await _inspect(editor, show)
        inspector._literal_editors["value"]._holder.value = 30
        row = next(r for r in inspector._inputs.rows if r["name"] == "value")
        assert row["set"] and row["caption"].startswith("Set here")

        inspector._inputs._handle_msg({"type": "clear", "name": "value"})

        assert editor.input_values(show) == {}
        row = next(r for r in inspector._inputs.rows if r["name"] == "value")
        assert not row["set"] and not row["caption"].startswith("Set here")

    async def test_a_field_stays_while_another_input_is_wired(self, editor):  # noqa: F811
        num, show = _placed(editor)
        inspector = await _inspect(editor, show)
        fields = dict(inspector._literal_editors)
        assert "value" in fields and len(fields) > 1

        editor.connect(num, "value", show, "value")

        assert "value" not in inspector._literal_editors
        for name, literal in inspector._literal_editors.items():
            assert literal is fields[name]
