"""ListRow and ListGroup: their parameters, checks and callbacks."""

import pytest

import panel_flowdash.ui as ui
from panel_flowdash.ui.list_row import ListGroup, ListRow, chip_item, row_items

ACTIONS = [{"name": "remove", "icon": "delete_outline", "label": "Remove", "danger": True}]


def test_the_components_are_public():
    assert ui.ListRow is ListRow
    assert ui.ListGroup is ListGroup


def test_rows_normalise_their_meta_and_actions():
    (row,) = row_items(
        [{"name": "a", "title": "Orders", "meta": ["3 rows", ""], "actions": ACTIONS}]
    )
    assert row["meta"] == [{"text": "3 rows"}]
    assert row["actions"] == ACTIONS


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"title": "No name"}], "name is a non-empty string"),
        ([{"name": "a"}, {"name": "a"}], "Two rows are named 'a'"),
        ([{"name": "a", "avatar": "round"}], "Unknown avatar"),
        ([{"name": "a", "color": "red; background: url(x)"}], "hex colour"),
        ([{"name": "a", "style": "bold"}], "Unknown row keys"),
        ([{"name": "a", "actions": [{"name": "x"}]}], "An action needs"),
    ],
)
def test_rows_are_checked(rows, message):
    with pytest.raises(ValueError, match=message):
        ListGroup(rows)


def test_a_row_color_is_a_hex_colour():
    row = ListRow(color="#10a37f")
    with pytest.raises(ValueError, match="hex colour"):
        row.color = "url(evil)"
    with pytest.raises(ValueError, match="hex colour"):
        ListRow(color="blue")


@pytest.mark.parametrize(
    ("tone", "status"),
    [("success", "ok"), ("error", "error"), ("warning", "warning"), ("info", "running")],
)
def test_a_toned_chip_is_coloured_by_its_status(tone, status):
    assert chip_item("Connected", tone) == {"text": "Connected", "chip": True, "status": status}


@pytest.mark.parametrize("tone", ["", "outlined", "primary"])
def test_other_chips_are_plain(tone):
    assert chip_item("HTTP", tone) == {"text": "HTTP", "chip": True}


def test_a_row_is_clickable_once_it_has_a_callback():
    row = ListRow(title="Orders")
    clicks = []
    row.click()
    row._handle_msg({"type": "click"})
    assert clicks == [] and not row.clickable
    row.on_click(lambda: clicks.append("clicked"))
    assert row.clickable
    row._handle_msg({"type": "click"})
    assert clicks == ["clicked"]


def test_a_row_calls_back_with_its_offered_actions_only():
    row = ListRow(
        title="Orders",
        actions=[*ACTIONS, {"name": "off", "icon": "x", "label": "Off", "disabled": True}],
    )
    chosen = []
    row.on_action(chosen.append)
    for name in ("remove", "off", "missing"):
        row._handle_msg({"type": "action", "name": name})
    assert chosen == ["remove"]


def test_the_browser_cannot_change_what_a_row_shows():
    row = ListRow(title="Orders", clickable=False)
    props = row._process_property_change(
        {"title": "Hacked", "clickable": True, "actions": ACTIONS}
    )
    assert "title" not in props and "clickable" not in props and "actions" not in props
    group = ListGroup([{"name": "a", "title": "A"}])
    assert "items" not in group._process_property_change(
        {"items": [{"name": "b", "clickable": True}]}
    )


def test_a_group_calls_back_for_clickable_rows_and_their_actions():
    group = ListGroup(
        [
            {"name": "a", "title": "A", "clickable": True, "actions": ACTIONS},
            {"name": "b", "title": "B"},
        ]
    )
    clicks, actions = [], []
    group.on_click(clicks.append)
    group.on_action(lambda row, name: actions.append((row, name)))
    for msg in (
        {"type": "click", "row": "a"},
        {"type": "click", "row": "b"},
        {"type": "click", "row": "missing"},
        {"type": "click"},
        {"type": "action", "row": "a", "name": "remove"},
        {"type": "action", "row": "b", "name": "remove"},
        {"type": "action", "row": "a", "name": "rename"},
    ):
        group._handle_msg(msg)
    assert clicks == ["a"]
    assert actions == [("a", "remove")]
