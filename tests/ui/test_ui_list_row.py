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


def test_a_clipped_meta_line_in_a_clickable_row_takes_no_focus_stop(page):
    row = ListRow(
        title="Orders",
        icon="table_chart",
        meta=[f"column {i} of a long table" for i in range(12)],
        actions=REMOVE,
    )
    row.on_click(lambda: None)
    plain = ListRow(title="Sales", meta=[f"column {i} of a long table" for i in range(12)])
    page.set_viewport_size({"width": 390, "height": 600})
    serve_component(page, pn.ui.Page(main=[row, plain]))

    orders = page.get_by_role("button", name="Orders", exact=True)
    expect(orders).to_be_visible(timeout=TIMEOUT)
    # The plain row's clipped meta line stays a stop, so its tooltip can be read.
    expect(page.locator(".fd-list-row:not(.fd-clickable) .fd-list-row-meta")).to_have_attribute(
        "tabindex", "0", timeout=TIMEOUT
    )
    orders.focus()
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="Remove")).to_be_focused()


def test_a_wrapping_meta_line_keeps_every_chip_in_view(page):
    chips = [{"text": text, "chip": True} for text in ("HTTP", "OAuth", "Connected", "In code")]
    row = ListRow(
        title="docs", meta=[*chips, {"text": "Restricted", "chip": True}], meta_wrap=True
    )
    page.set_viewport_size({"width": 240, "height": 600})
    serve_component(page, pn.ui.Page(main=[row]))

    restricted = page.locator(".fd-meta-chip", has_text="Restricted")
    expect(restricted).to_be_in_viewport(ratio=1, timeout=TIMEOUT)
    expect(page.locator(".fd-list-row-meta")).not_to_contain_text("·")

    boxes = [page.locator(".fd-meta-chip").nth(i).bounding_box() for i in range(5)]
    rows = sorted({round(box["y"]) for box in boxes})
    assert len(rows) > 1
    first_row_bottom = max(box["y"] + box["height"] for box in boxes if round(box["y"]) == rows[0])
    assert rows[1] > first_row_bottom


@pytest.mark.parametrize(
    "detail",
    [
        [
            {"icon": "link", "text": "https://docs.internal/mcp", "mono": True},
            "Connected (2 tools), just now",
        ],
        [{"icon": "link", "text": "https://docs.internal/mcp/v1/servers", "mono": True}],
    ],
    ids=["with-status", "long-url"],
)
def test_a_wrapping_detail_keeps_an_icon_on_the_line_of_its_text(page, detail):
    row = ListRow(title="docs", initial="D", avatar="solid", detail=detail)
    page.set_viewport_size({"width": 390, "height": 600})
    # About the width of an MCP server card on a phone.
    serve_component(page, pn.ui.Page(main=[pn.ui.Column(row, width=280, sizing_mode="fixed")]))

    icon = page.locator(".fd-list-row-detail .fd-icon")
    expect(icon).to_be_visible(timeout=TIMEOUT)
    icon_top, text_top = icon.evaluate(
        """el => {
            const range = document.createRange();
            const text = el.parentElement.lastChild;
            range.setStart(text, 0);
            range.setEnd(text, 1);
            return [el.getBoundingClientRect().top, range.getBoundingClientRect().top];
        }"""
    )
    assert abs(icon_top - text_top) < 8


@pytest.mark.parametrize("width", [1440, 390])
def test_a_newline_detail_item_starts_its_own_line(page, width):
    status = "Stdio MCP servers are disabled by server policy"
    row = ListRow(
        title="files",
        initial="F",
        avatar="solid",
        detail=[
            {"text": "uvx mcp-server-files /srv/data", "mono": True},
            {"text": status, "newline": True},
        ],
    )
    page.set_viewport_size({"width": width, "height": 600})
    serve_component(page, pn.ui.Page(main=[row]))

    detail = page.locator(".fd-list-row-detail")
    expect(detail).to_contain_text(status, timeout=TIMEOUT)
    expect(detail).not_to_contain_text("·")
    command, status_box = (
        detail.get_by_text(text).bounding_box()
        for text in ("uvx mcp-server-files /srv/data", status)
    )
    assert status_box["y"] >= command["y"] + command["height"] - 1
    assert status_box["x"] <= command["x"] + 1
