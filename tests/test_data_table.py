import hashlib
import pathlib
import re

import pytest

from panel_flowdash.admin.ai import MODEL_COLUMNS
from panel_flowdash.admin.assets import ASSET_COLUMNS
from panel_flowdash.admin.audit import AUDIT_COLUMNS
from panel_flowdash.admin.components import COMPONENT_COLUMNS
from panel_flowdash.admin.permissions import PEOPLE_COLUMNS, RULE_COLUMNS, SENSITIVE_COLUMNS
from panel_flowdash.ui.data_table import KINDS, DataTable

SOURCE = pathlib.Path(__file__).parents[1] / "src" / "panel_flowdash" / "ui" / "data_table.jsx"


@pytest.fixture
def table():
    table = DataTable(rows=[{"id": "a", "name": "A"}], columns=[{"key": "name", "label": "Name"}])
    events = []
    table.on_action(lambda row, action: events.append(("action", row, action)))
    table.on_click(lambda row: events.append(("click", row)))
    table.on_edit(lambda row, key, value: events.append(("edit", row, key, value)))
    return table, events


def test_messages_reach_their_callbacks(table):
    table, events = table

    table._handle_msg({"type": "action", "row": "a", "action": "open"})
    table._handle_msg({"type": "click", "row": "a"})
    table._handle_msg({"type": "edit", "row": "a", "key": "on", "value": False})

    assert events == [("action", "a", "open"), ("click", "a"), ("edit", "a", "on", False)]


def test_unknown_messages_are_ignored(table):
    table, events = table

    table._handle_msg({"type": "drag", "row": "a"})
    table._handle_msg("open")

    assert events == []


def test_a_row_id_reaches_python_as_text(table):
    table, events = table

    table._handle_msg({"type": "click", "row": 3})

    assert events == [("click", "3")]


def test_it_stretches_and_has_no_margin_by_default():
    table = DataTable()

    assert table.sizing_mode == "stretch_width"
    assert table.margin == 0


@pytest.mark.parametrize(
    "columns",
    [
        ASSET_COLUMNS,
        AUDIT_COLUMNS,
        COMPONENT_COLUMNS,
        MODEL_COLUMNS,
        PEOPLE_COLUMNS,
        RULE_COLUMNS,
        SENSITIVE_COLUMNS,
    ],
)
def test_the_admin_tables_use_known_kinds_and_widths(columns):
    for column in columns:
        assert column.get("kind", "text") in KINDS
        assert re.fullmatch(r"\d+(\.\d+)?(px|fr)", column["width"])


def test_the_bundle_was_compiled_from_the_current_source():
    first = DataTable._bundle.read_text(encoding="utf-8").partition("\n")[0]
    source = SOURCE.read_bytes().replace(b"\r\n", b"\n")

    assert first == f"// source {hashlib.sha256(source).hexdigest()[:16]}", (
        "Recompile with `python scripts/compile_components.py`"
    )


def test_the_bundle_leaves_react_and_material_ui_out():
    bundle = DataTable._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 40_000
    assert "useSyncExternalStore" not in bundle
    assert 'from"react"' in bundle.replace(" ", "")
