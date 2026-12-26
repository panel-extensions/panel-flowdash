import re

import panel as pn
import pytest

from panel_flowdash.admin.ai import MODEL_COLUMNS
from panel_flowdash.admin.assets import ASSET_COLUMNS
from panel_flowdash.admin.audit import AUDIT_COLUMNS
from panel_flowdash.admin.components import COMPONENT_COLUMNS
from panel_flowdash.admin.permissions import PEOPLE_COLUMNS, RULE_COLUMNS, SENSITIVE_COLUMNS
from panel_flowdash.admin.users import (
    INVITE_COLUMNS,
    PEOPLE_COLUMNS as USERS_PEOPLE_COLUMNS,
)
from panel_flowdash.ui._material import KINDS
from panel_flowdash.ui.data_table import DataTable


@pytest.fixture
def table():
    table = DataTable(
        [
            {
                "id": "a",
                "name": "A",
                "on": True,
                "menu": [
                    {"label": "Open", "action": "open"},
                    {"label": "Delete", "action": "delete", "disabled": True},
                ],
            },
            {"id": 3, "name": "C", "on": {"value": False, "disabled": True}, "menu": []},
        ],
        columns=[
            {"key": "name", "label": "Name"},
            {"key": "on", "label": "On", "kind": "switch"},
            {"key": "menu", "label": "", "kind": "actions"},
        ],
        clickable=True,
    )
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


@pytest.mark.parametrize(
    "msg",
    [
        {"type": "action", "row": "3", "action": "open"},
        {"type": "action", "row": "a", "action": "remove"},
        {"type": "action", "row": "a", "action": "delete"},
        {"type": "edit", "row": "3", "key": "on", "value": True},
        {"type": "edit", "row": "a", "key": "name", "value": "B"},
        {"type": "edit", "row": "a", "key": "on", "value": "yes"},
        {"type": "click", "row": "missing"},
    ],
    ids=[
        "action-not-offered",
        "unknown-action",
        "disabled-action",
        "disabled-switch",
        "not-editable-column",
        "not-a-bool",
        "unknown-row",
    ],
)
def test_a_message_for_a_cell_the_row_does_not_offer_is_ignored(table, msg):
    table, events = table

    table._handle_msg(msg)

    assert events == []


def test_a_click_on_a_table_that_is_not_clickable_is_ignored(table):
    table, events = table
    table.clickable = False

    table._handle_msg({"type": "click", "row": "a"})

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
        INVITE_COLUMNS,
        MODEL_COLUMNS,
        PEOPLE_COLUMNS,
        USERS_PEOPLE_COLUMNS,
        RULE_COLUMNS,
        SENSITIVE_COLUMNS,
    ],
)
def test_the_admin_tables_use_known_kinds_and_widths(columns):
    for column in columns:
        assert column.get("kind", "text") in KINDS
        assert re.fullmatch(r"\d+(\.\d+)?(px|fr)", column["width"])


def test_it_is_panel_material_uis_table_with_fd_class_names():
    table = DataTable()

    assert isinstance(table, pn.ui.Table)
    assert table.get_root().data.esm_constants["class_prefix"] == "fd"
