"""UI tests for config fields edited in a code editor."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash.editor import FlowDash
from tests._helpers.code_field import COMPONENTS
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_sql_is_edited_over_several_lines_and_applied_on_blur(page):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
    node = editor.add_component("D/query", position=(0, 0))
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    snippet = page.locator(".fd-code-snippet").first
    expect(snippet).to_contain_text("SELECT 1", timeout=8000)
    expect(snippet.locator(".fd-hk").first).to_have_text("SELECT")
    expect(page.locator(".fd-code-status").first).to_contain_text("1 line")

    page.locator(".fd-code-edit").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large.locator(".ace_content")).to_contain_text("SELECT 1", timeout=8000)
    expect(large.locator(".ace_keyword").first).to_have_text("SELECT")
    large.locator(".ace_content").click()
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    page.keyboard.type("FROM turbines")
    page.wait_for_timeout(300)
    assert editor._component_instances[node].sql == "SELECT 1", "not applied while typing"
    page.get_by_role("dialog").get_by_role("button", name="Done", exact=True).click()
    wait_until(
        lambda: editor._component_instances[node].sql.replace(" ", "") == "SELECT1\nFROMturbines",
        timeout=8000,
    )
    expect(snippet).to_contain_text("FROM turbines", timeout=8000)
    expect(page.locator(".fd-code-status").first).to_contain_text("2 lines")


def test_the_expand_button_opens_a_large_editor(page):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
    node = editor.add_component("D/query", position=(0, 0))
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    page.locator(".fd-code-expand").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large).to_have_count(1, timeout=8000)
    expect(large.locator(".ace_content")).to_contain_text("SELECT 1", timeout=8000)
    box = large.bounding_box()
    assert box["height"] >= 400 and box["width"] >= 600


def _saved_editor():
    from panel_flowdash import MemoryAssetStore

    editor = FlowDash(
        COMPONENTS,
        notifications=False,
        include_builtin_components=False,
        store=MemoryAssetStore(),
        mode="wiring",
    )
    editor.new_dashboard("Queries")
    return editor


def test_save_while_typing_stores_the_checked_text(page):
    editor = _saved_editor()
    node = editor.add_component("D/checked", position=(0, 0))
    editor.save()
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    expect(page.locator(".fd-code-status").first).to_contain_text("Check passed", timeout=8000)
    page.locator(".fd-code-edit").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large.locator(".ace_content")).to_contain_text("SELECT 1", timeout=8000)
    large.locator(".ace_content").click()
    page.keyboard.press("End")
    page.keyboard.type("0")
    page.get_by_role("dialog").get_by_role("button", name="Done", exact=True).click()
    save = page.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_enabled(timeout=8000)
    save.click()
    wait_until(
        lambda: (
            editor.store.load_asset(editor.user, editor.dashboard.asset_id)
            .items[0]
            .config.get("sql")
            == "SELECT 10"
        ),
        timeout=8000,
    )
    wait_until(lambda: not editor.dirty, timeout=8000)


def test_escape_then_tab_leaves_the_editor(page):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
    node = editor.add_component("D/query", position=(0, 0))
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    page.locator(".fd-code-edit").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large.locator(".ace_content")).to_contain_text("SELECT 1", timeout=8000)
    large.locator(".ace_content").click()
    page.wait_for_timeout(500)
    page.keyboard.press("Escape")
    page.keyboard.press("Tab")
    page.wait_for_timeout(300)
    inside = page.evaluate(
        """() => {
          let el = document.activeElement
          while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement
          return !!(el && el.closest && el.closest('.ace_editor'))
        }"""
    )
    assert not inside
    assert editor._component_instances[node].sql == "SELECT 1", "Tab inserted nothing"


def test_a_long_line_wraps_in_the_large_editor(page):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
    long_sql = "SELECT " + ", ".join(f"column_{i}" for i in range(60)) + " FROM turbines"
    node = editor.add_component("D/query", {"sql": long_sql}, position=(0, 0))
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    page.locator(".fd-code-edit").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large.locator(".ace_content")).to_contain_text("column_0", timeout=8000)
    # One line of text takes several screen rows, and nothing scrolls sideways.
    expect(large.locator(".ace_gutter-cell")).to_have_count(1)
    wait_until(lambda: large.locator(".ace_line").count() > 1, timeout=8000)
    assert not large.locator(".ace_scrollbar-h").is_visible()


def test_the_large_editor_closes_on_escape(page):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
    node = editor.add_component("D/query", position=(0, 0))
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    page.locator(".fd-code-expand").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large).to_have_count(1, timeout=8000)
    page.wait_for_timeout(500)
    page.keyboard.type("-- note\n")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(large).to_have_count(0, timeout=8000)
    # The cursor starts at the end of the text.
    wait_until(
        lambda: editor._component_instances[node].sql.startswith("SELECT 1-- note"),
        timeout=8000,
    )


def test_typing_then_deleting_leaves_save_disabled(page):
    editor = _saved_editor()
    node = editor.add_component("D/query", position=(0, 0))
    editor.save()
    # Where the code panel cannot edit a field, the inspector's code field edits it.
    editor._code_panel_allowed = lambda: False
    page.set_viewport_size({"width": 900, "height": 800})
    serve_component(page, editor)

    page.locator(f".react-flow__node[data-id='{node}']").click()
    page.locator(".fd-code-edit").first.click(timeout=8000)
    large = page.locator(".fd-code-field-large")
    expect(large.locator(".ace_content")).to_contain_text("SELECT 1", timeout=8000)
    large.locator(".ace_content").click()
    page.keyboard.press("End")
    page.keyboard.type("x")
    save = page.get_by_role("button", name="Save", exact=True)
    # The dialog hides the page from role queries, so Save is checked on the editor.
    wait_until(lambda: not editor._dashboard_bar.save_button.disabled, page, timeout=8000)
    page.keyboard.press("Backspace")
    page.get_by_role("dialog").get_by_role("button", name="Done", exact=True).click()
    expect(save).to_be_disabled(timeout=8000)
