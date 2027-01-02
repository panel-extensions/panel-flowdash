"""PanelHeader, MetaLine and IconActions: their parameters, variants and callbacks."""

import panel as pn
import pytest
from bokeh.document import Document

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
        ({"text": "Connected", "newline": True}, {"text": "Connected", "newline": True}),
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


@pytest.mark.parametrize("cls", [IconActions, PanelHeader])
def test_the_browser_cannot_enable_or_invent_actions(cls):
    off = {"name": "off", "icon": "block", "label": "Off", "disabled": True}
    obj = cls(actions=[off])
    model = obj.get_root(Document())
    chosen = []
    obj.on_action(chosen.append)
    obj._process_events(
        {"actions": [{**off, "disabled": False}, {"name": "new", "icon": "x", "label": "New"}]}
    )
    for name in ("off", "new"):
        obj._handle_msg({"type": "action", "name": name})
    assert chosen == []
    assert obj.actions == [off]

    obj.actions = [{**off, "disabled": False}]
    assert model.data.actions == [{**off, "disabled": False}]
    obj._handle_msg({"type": "action", "name": "off"})
    assert chosen == ["off"]


def test_a_combined_update_is_checked_and_sent_once():
    header = PanelHeader()
    model = header.get_root(Document())
    sent = []
    header.param.watch(lambda event: sent.append(event.new), "meta")
    header.param.update(meta=["a", ("edit", "b")], actions=ACTIONS[:1])
    assert sent == [[{"text": "a"}, {"icon": "edit", "text": "b"}]]
    assert model.data.meta == sent[0]
    assert model.data.actions == ACTIONS[:1]


@pytest.mark.parametrize(
    ("cls", "name", "good", "bad"),
    [
        (IconActions, "actions", ACTIONS, [{"name": "bad"}]),
        (PanelHeader, "actions", ACTIONS, [{"name": 1, "icon": "x", "label": "X"}]),
        (MetaLine, "items", ["a"], [{"text": "a", "status": "busy"}]),
        (PanelHeader, "meta", ["a"], [object()]),
    ],
)
def test_a_rejected_change_leaves_the_prior_value(cls, name, good, bad):
    obj = cls(**{name: good})
    model = obj.get_root(Document())
    before = list(getattr(obj, name))
    with pytest.raises((TypeError, ValueError)):
        setattr(obj, name, bad)
    assert getattr(obj, name) == before
    assert getattr(model.data, name) == before
