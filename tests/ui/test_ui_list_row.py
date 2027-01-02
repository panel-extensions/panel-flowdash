"""UI tests for ListRow and ListGroup: keyboard focus, accessible names and callbacks."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash.ui import ListGroup, ListRow
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 10000

REMOVE = [{"name": "remove", "icon": "delete_outline", "label": "Remove", "danger": True}]


def _serve(page, obj, dark=False):
    page.set_viewport_size({"width": 600, "height": 600})
    serve_component(page, pn.ui.Page(main=[obj], dark_theme=dark))


def _outline(locator):
    return locator.evaluate("el => getComputedStyle(el).outlineStyle")


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_a_clickable_row_is_one_named_focus_stop_before_its_actions(page, dark):
    group = ListGroup(
        [
            {"name": "orders", "title": "Orders", "icon": "table_chart", "meta": ["3 rows"],
             "clickable": True, "actions": REMOVE},
            {"name": "sales", "title": "Sales", "icon": "table_chart", "clickable": True},
        ],
        frame="outlined",
    )  # fmt: skip
    clicks, actions = [], []
    group.on_click(clicks.append)
    group.on_action(lambda row, name: actions.append((row, name)))
    _serve(page, group, dark=dark)

    orders = page.get_by_role("button", name="Orders", exact=True)
    remove = page.get_by_role("button", name="Remove")
    expect(orders).to_be_visible(timeout=TIMEOUT)
    expect(orders).to_have_accessible_description("3 rows")

    # From the row's action back to the row: the text inside the row takes no stop.
    remove.focus()
    page.keyboard.press("Shift+Tab")
    expect(orders).to_be_focused()
    assert _outline(orders) == "solid"
    page.keyboard.press("Enter")
    wait_until(lambda: clicks == ["orders"], timeout=TIMEOUT)

    page.keyboard.press("Tab")
    expect(remove).to_be_focused()
    page.keyboard.press("Enter")
    wait_until(lambda: actions == [("orders", "remove")], timeout=TIMEOUT)
    assert clicks == ["orders"]

    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="Sales", exact=True)).to_be_focused()
    page.keyboard.press(" ")
    wait_until(lambda: clicks == ["orders", "sales"], timeout=TIMEOUT)


def test_a_row_without_a_callback_takes_no_focus_and_a_label_names_a_clickable_one(page):
    plain = ListRow(title="Settings file", icon="description", description="flowdash.yaml")
    linked = ListRow(title="About", icon="article", avatar="tinted", label="Open the About page")
    opened = []
    linked.on_click(lambda: opened.append(True))
    _serve(page, pn.ui.Column(plain, linked))

    expect(page.get_by_text("Settings file")).to_be_visible(timeout=TIMEOUT)
    expect(page.locator(".fd-list-row").get_by_role("button")).to_have_count(1)
    about = page.get_by_role("button", name="Open the About page")
    about.click()
    wait_until(lambda: opened == [True], timeout=TIMEOUT)


def test_a_solid_avatar_draws_its_colour_and_rows_line_up_past_the_icon(page):
    group = ListGroup(
        [
            {"name": "openai", "title": "OpenAI", "initial": "O", "avatar": "solid", "color": "#10a37f"},
            {"name": "more", "title": "and 2 more"},
        ]
    )  # fmt: skip
    _serve(page, group)
    avatar = page.locator(".fd-list-row-avatar-solid")
    expect(avatar).to_have_css("background-color", "rgb(16, 163, 127)", timeout=TIMEOUT)
    titles = page.locator(".fd-list-row-title")
    left = [titles.nth(i).bounding_box()["x"] for i in range(2)]
    assert left[0] == pytest.approx(left[1], abs=1)
