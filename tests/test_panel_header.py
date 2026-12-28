"""PanelHeader, MetaLine and IconActions: their parameters, variants and callbacks."""

import panel as pn
import pytest

import panel_flowdash.ui as ui
from panel_flowdash.ui.panel_header import (
    STATUSES,
    IconActions,
    MetaLine,
    PanelHeader,
    action_items,
    meta_items,
)

ACTIONS = [
    {"name": "edit", "icon": "edit", "label": "Edit"},
    {"name": "delete", "icon": "delete_outline", "label": "Delete", "danger": True, "menu": True},
]


def test_the_components_are_public():
    assert ui.PanelHeader is PanelHeader
    assert ui.MetaLine is MetaLine
    assert ui.IconActions is IconActions


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("3 rows", {"text": "3 rows"}),
        (("schedule", "Today"), {"icon": "schedule", "text": "Today"}),
        ({"status": "ok", "text": "Live"}, {"status": "ok", "text": "Live"}),
        (
            {"text": "orders.csv", "mono": True, "chip": True},
            {"text": "orders.csv", "mono": True, "chip": True},
        ),
    ],
)
def test_meta_items_take_strings_pairs_and_dicts(item, expected):
    assert meta_items([item]) == [expected]


def test_empty_meta_items_are_left_out():
    assert meta_items(["", "a", {"text": ""}]) == [{"text": "a"}]


@pytest.mark.parametrize(
    "item",
    [
        {"text": "a", "colour": "red"},
        {"text": "a", "status": "busy"},
        {"text": "a", "tone": "loud"},
        3,
    ],
)
def test_meta_items_refuse_what_they_cannot_draw(item):
    with pytest.raises((ValueError, TypeError)):
        meta_items([item])


@pytest.mark.parametrize(
    "actions",
    [
        [{"name": "a", "icon": "edit"}],
        [{"name": "a", "icon": "edit", "label": "A", "style": "red"}],
        [{"name": "a", "icon": "edit", "label": "A"}, {"name": "a", "icon": "add", "label": "B"}],
    ],
)
def test_action_items_refuse_missing_unknown_or_repeated_keys(actions):
    with pytest.raises(ValueError):
        action_items(actions)


def test_a_menu_action_needs_no_icon():
    assert action_items([{"name": "a", "label": "A", "menu": True}]) == [
        {"name": "a", "label": "A", "menu": True}
    ]


def test_meta_line_normalises_items_set_later():
    line = MetaLine(["a"])
    line.items = [("schedule", "Today")]
    assert line.items == [{"icon": "schedule", "text": "Today"}]
    assert line.wrap is False and line.tone == "secondary"


@pytest.mark.parametrize("cls", [IconActions, PanelHeader])
def test_an_action_calls_back_with_its_name(cls):
    obj = cls(actions=ACTIONS)
    chosen = []
    obj.on_action(chosen.append)
    obj._handle_msg({"type": "action", "name": "delete"})
    obj.trigger("edit")
    assert chosen == ["delete", "edit"]


@pytest.mark.parametrize("cls", [IconActions, PanelHeader])
def test_an_unknown_or_disabled_action_is_ignored(cls):
    obj = cls(
        actions=[*ACTIONS, {"name": "off", "icon": "block", "label": "Off", "disabled": True}]
    )
    chosen = []
    obj.on_action(chosen.append)
    for msg in (
        {"type": "action", "name": "nope"},
        {"type": "action", "name": "off"},
        {"type": "other"},
        "x",
    ):
        obj._handle_msg(msg)
    assert chosen == []


def test_panel_header_checks_its_meta_and_actions():
    header = PanelHeader(title="T", meta=["a", ("edit", "b")], actions=ACTIONS)
    assert header.meta == [{"text": "a"}, {"icon": "edit", "text": "b"}]
    with pytest.raises(ValueError):
        header.actions = [{"name": "x"}]
    with pytest.raises(ValueError):
        PanelHeader(meta=[{"text": "a", "status": "busy"}])


@pytest.mark.parametrize("status", [None, *STATUSES])
def test_panel_header_takes_each_status(status):
    assert PanelHeader(status=status).status == status


@pytest.mark.parametrize(
    ("param", "value"), [("size", "xl"), ("variant", "card"), ("layout", "grid")]
)
def test_panel_header_refuses_unknown_variants(param, value):
    with pytest.raises(ValueError):
        PanelHeader(**{param: value})


def test_panel_header_follows_its_extras_visibility():
    shown, hidden = pn.ui.Button(label="a"), pn.ui.Button(label="b", visible=False)
    header = PanelHeader(extras=[shown, hidden])
    assert header.visible_extras == [True, False]
    hidden.visible = True
    assert header.visible_extras == [True, True]
    other = pn.ui.Button(label="c", visible=False)
    header.extras = [other]
    assert header.visible_extras == [False]
    shown.visible = False
    assert header.visible_extras == [False]
