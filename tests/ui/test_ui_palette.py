"""UI tests for the searchable component palette."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash.editor import FlowDash
from tests._helpers.ui.palette import (
    COMPONENTS,
    _editor,
    _item,
    _search,
)

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui


def test_palette_groups_components_with_port_summaries(page):
    editor = _editor()
    editor.add_component("Test/prices", position=(0, 0))
    serve_component(page, editor)

    palette = page.locator(".MuiList-root").first
    expect(palette.get_by_text("Data sources", exact=True)).to_be_visible()
    expect(palette.get_by_text("Views", exact=True)).to_be_visible()
    expect(palette.get_by_text("in: prices (DataFrame)")).to_be_visible()
    prices_item = _item(page, "Prices")
    expect(prices_item).to_contain_text("Placed")
    expect(prices_item).to_contain_text("out: prices (DataFrame)")
    expect(page.get_by_text("drop on a port to add and connect")).to_be_visible()


def test_slash_focuses_search_and_typing_filters(page):
    editor = _editor()
    serve_component(page, editor)

    search = _search(page)
    expect(search).to_be_visible()
    page.locator("body").click(position={"x": 5, "y": 5})
    page.keyboard.press("/")
    expect(search).to_be_focused()
    page.keyboard.type("chart")
    wait_until(lambda: editor._palette_panel.query == "chart", page=page, timeout=8000)
    expect(_item(page, "Price Chart")).to_be_visible()
    expect(_item(page, "Prices")).to_have_count(0)
    # The key typed into the field is not swallowed by the shortcut.
    expect(search).to_have_value("chart")

    page.keyboard.type(" nothing")
    expect(page.get_by_text("No components match")).to_be_visible()

    page.keyboard.press("Escape")
    wait_until(lambda: editor._palette_panel.query == "", page=page, timeout=8000)
    expect(search).to_have_value("")
    expect(_item(page, "Prices")).to_be_visible()


def test_slash_in_another_field_is_typed_not_captured(page):
    editor = _editor()
    other = pn.ui.TextInput(label="Other", placeholder="Other field")
    serve_component(page, pn.Column(other, editor))

    field = page.get_by_placeholder("Other field")
    field.click()
    page.keyboard.type("a/b")
    expect(field).to_have_value("a/b")
    expect(_search(page)).not_to_be_focused()
    expect(_search(page)).to_have_value("")


def test_drag_from_filtered_palette_adds_node(page):
    editor = _editor()
    serve_component(page, editor)

    _search(page).fill("chart")
    wait_until(lambda: editor._palette_panel.query == "chart", page=page, timeout=8000)
    item = _item(page, "Price Chart")
    expect(item).to_be_visible()
    item.drag_to(page.locator(".react-flow__pane"), target_position={"x": 80, "y": 80})
    wait_until(lambda: len(editor._tile_items) == 1, page=page, timeout=8000)
    assert editor._tile_items[0]["component_id"] == "Test/chart"
    expect(item).to_contain_text("Placed")


def test_preset_entry_shows_its_tooltip_and_drags_in_with_its_config(page):
    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        context={"tables": ["orders", "regions"]},
    )
    serve_component(page, editor)

    item = _item(page, "orders \\(sales\\)")
    expect(item).to_be_visible()
    expect(_item(page, "regions \\(sales\\)")).to_be_visible()
    item.hover()
    expect(page.get_by_role("tooltip")).to_have_text("Source sales, table orders")

    item.drag_to(page.locator(".react-flow__pane"), target_position={"x": 80, "y": 80})
    wait_until(lambda: len(editor._tile_items) == 1, page=page, timeout=8000)
    assert editor._tile_items[0]["component_id"] == "Test/table"
    assert editor._tile_items[0]["config"] == {"table": "orders"}


def test_dragging_a_preset_several_times_places_a_node_each_time(page):
    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        context={"tables": ["orders", "regions"]},
    )
    serve_component(page, editor)

    pane = page.locator(".react-flow__pane")
    for n, (title, x) in enumerate(
        [("orders", 60), ("regions", 260), ("orders", 460), ("regions", 660)], start=1
    ):
        item = _item(page, f"{title} \\(sales\\)")
        item.drag_to(pane, target_position={"x": x, "y": 80 + 40 * n})
        wait_until(lambda n=n: len(editor._tile_items) == n, page=page, timeout=8000)
        assert editor._tile_items[-1]["config"] == {"table": title}
