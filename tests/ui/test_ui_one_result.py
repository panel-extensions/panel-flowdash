"""UI tests for a node with one output, converted for each input it feeds."""

import os

import pytest

from tests._helpers.code_panel import make_one_result_editor
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

VIEWPORT = {"width": 1440, "height": 900}
SHOTS = os.environ.get("FLOWDASH_ONE_RESULT_SHOTS")


def _open(page, editor, query, expr):
    page.set_viewport_size(VIEWPORT)
    serve_component(page, editor)
    page.locator(f".react-flow__node[data-id='{query}']").click()
    page.locator(".fd-edit-spec").first.click(timeout=8000)
    panel = page.locator(".fd-code-panel")
    expect(panel).to_be_visible(timeout=8000)
    expect(page.locator(".fd-code-panel-editor .ace_content")).to_contain_text(expr, timeout=8000)
    return panel.locator(".fd-code-panel-result")


def test_the_card_has_one_output_handle(page):
    editor, query = make_one_result_editor(expr="p_cap", consumers=("D/rows", "D/total"))
    page.set_viewport_size(VIEWPORT)
    serve_component(page, editor)
    card = page.locator(f".react-flow__node[data-id='{query}']")
    expect(card).to_be_visible(timeout=8000)
    expect(card.locator(".react-flow__handle-right")).to_have_count(1)
    expect(card.locator(".react-flow__handle-right[data-handleid='result']")).to_have_count(1)
    expect(page.locator(".react-flow__edge")).to_have_count(3)
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, "canvas.png"))


def test_the_result_shows_its_rows_and_what_each_consumer_gets(page):
    editor, query = make_one_result_editor(consumers=("D/rows",))
    result = _open(page, editor, query, "p_year > 2014")
    expect(result.locator(".fd-code-table")).to_contain_text("2016", timeout=15000)
    expect(result.locator(".fd-code-outputs")).to_be_hidden()
    expect(result.locator(".fd-cp-subheader .fd-cp-bar")).to_contain_text("rows", timeout=8000)
    consumers = result.locator(".fd-code-consumers")
    expect(consumers).to_contain_text("rows gets", timeout=8000)
    lines = consumers.locator("div")
    expect(lines).to_have_count(1)
    table = result.locator(".fd-code-table").first.bounding_box()
    line = lines.first.bounding_box()
    # The line sits above the table, its text on the table's left edge.
    assert line["y"] + line["height"] <= table["y"] + 1
    assert abs(line["x"] - table["x"]) <= 12
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, "table.png"))


def test_one_row_of_one_number_shows_the_number_over_its_table(page):
    editor, query = make_one_result_editor(expr="p_cap", consumers=("D/total", "D/rows"))
    result = _open(page, editor, query, "p_cap")
    number = result.locator(".fd-code-number")
    expect(number).to_be_visible(timeout=15000)
    expect(result.locator(".fd-code-consumers div")).to_have_count(2, timeout=8000)
    expect(result.locator(".fd-code-consumers")).to_contain_text("total gets")
    table = result.locator(".fd-code-scalar .fd-code-table").first
    expect(table).to_be_visible()
    assert number.bounding_box()["y"] + number.bounding_box()["height"] <= (
        table.bounding_box()["y"] + 1
    )
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, "number.png"))
