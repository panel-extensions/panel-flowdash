"""The shell's inspector slot: what features hand it and what it does with it."""

import panel as pn
from panel_splitjs import HSplit

from panel_flowdash.ui.inspector_slot import InspectorAction, InspectorSlot


def _labels(row):
    return [getattr(obj, "description", None) for obj in row]


def test_show_replaces_the_view_and_tells_the_previous_one_it_left():
    slot = InspectorSlot()
    left = []
    first, second = pn.ui.Typography("first"), pn.ui.Typography("second")
    slot.show(first, title="One", caption="Source", on_close=lambda: left.append(slot.opened))
    assert slot.opened and slot.body.objects == [first]
    assert (slot.title, slot.caption) == ("One", "Source")

    slot.show(second, title="Two")
    # The previous view leaves while the slot stays open with the new one.
    assert left == [True]
    assert slot.body.objects == [second] and (slot.title, slot.caption) == ("Two", "")
    assert slot._revision == 1

    slot.close()
    assert not slot.opened and slot.body.objects == [] and slot.title == ""
    assert left == [True]


def test_close_runs_the_views_callback_once_after_it_is_removed():
    slot = InspectorSlot()
    seen = []
    slot.show(
        pn.ui.Typography("x"), on_close=lambda: seen.append((slot.opened, slot.body.objects))
    )
    slot.close()
    slot.close()
    assert seen == [(False, [])]


def test_a_phone_shows_two_actions_and_puts_the_rest_in_a_menu():
    slot = InspectorSlot()
    called = []
    actions = [
        InspectorAction(icon, label, lambda label=label: called.append(label))
        for icon, label in [
            ("chevron_left", "Previous source"),
            ("chevron_right", "Next source"),
            ("open_in_new", "Open in Data"),
            ("download", "Download"),
        ]
    ]
    slot.show(pn.ui.Typography("x"), actions=actions)
    assert _labels(slot.actions) == [a.label for a in actions]
    *buttons, menu = slot.compact_actions
    assert _labels(buttons) == ["Previous source", "Next source"]
    assert [item["label"] for item in menu.items] == ["Open in Data", "Download"]

    buttons[1].clicks += 1
    menu._handle_msg({"type": "click", "item": 1})
    slot.actions[2].clicks += 1
    assert called == ["Next source", "Download", "Open in Data"]


def test_the_phone_menu_runs_the_chosen_action_and_never_a_disabled_one():
    slot = InspectorSlot()
    called = []
    actions = [
        InspectorAction("star", label, lambda i=i: called.append(i), disabled=disabled)
        for i, (label, disabled) in enumerate(
            [("A", False), ("B", False), ("Same", False), ("Off", True), ("Same", False)]
        )
    ]
    slot.show(pn.ui.Typography("x"), actions=actions)
    *_, menu = slot.compact_actions
    assert [item["label"] for item in menu.items] == ["Same", "Same"]

    menu._handle_msg({"type": "click", "item": 0})
    menu._handle_msg({"type": "click", "item": 1})
    menu._handle_msg({"type": "click", "item": 7})
    assert called == [2, 4]


def test_a_menu_of_only_disabled_actions_is_left_out():
    slot = InspectorSlot()
    actions = [
        InspectorAction("star", f"Action {i}", lambda: None, disabled=i >= 2) for i in range(4)
    ]
    slot.show(pn.ui.Typography("x"), actions=actions)
    assert _labels(slot.compact_actions) == ["Action 0", "Action 1"]


def test_a_third_action_alone_stays_a_button_rather_than_a_menu_of_one():
    slot = InspectorSlot()
    actions = [InspectorAction("star", f"Action {i}", lambda: None) for i in range(3)]
    slot.show(pn.ui.Typography("x"), actions=actions)
    assert _labels(slot.compact_actions) == [a.label for a in actions]


def test_close_and_escape_from_the_browser_dismiss_only_while_open():
    slot = InspectorSlot()
    dismissed = []
    slot.on_dismiss = lambda: dismissed.append(True)
    slot._handle_msg("close")
    assert dismissed == []
    slot.opened = True
    slot._handle_msg("close")
    assert dismissed == [True]

    plain = InspectorSlot()
    plain.show(pn.ui.Typography("x"))
    plain._handle_msg("close")
    assert not plain.opened


def test_resize_requests_are_bounded_and_ignored_while_closed():
    slot = InspectorSlot()
    slot.split = HSplit(pn.ui.Row(), slot, sizes=(62, 38))
    initial = slot.split.sizes
    slot._handle_msg(50)
    assert slot.split.sizes == initial

    slot.opened = True
    slot._handle_msg(True)
    assert slot.split.sizes == initial
    slot._handle_msg(-1)
    assert slot.split.sizes == (10, 90)
    slot._handle_msg(101)
    assert slot.split.sizes == (90, 10)
