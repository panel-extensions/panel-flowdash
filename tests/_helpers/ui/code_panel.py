import pytest

from tests.ui.util import serve_component

expect = pytest.importorskip("playwright.sync_api").expect


VIEWPORT = {"width": 1440, "height": 900}


def _open(page, editor, query):
    page.set_viewport_size(VIEWPORT)
    serve_component(page, editor)
    page.locator(f".react-flow__node[data-id='{query}']").click()
    header = page.locator(".fd-inspector-header")
    header.get_by_role("button", name="Dock at bottom").click(timeout=8000)
    header.locator(".fd-edit-spec").click(timeout=8000)
    panel = page.locator(".fd-code-panel")
    expect(panel).to_be_visible(timeout=8000)
    code = page.locator(".fd-code-panel-editor")
    expect(code.locator(".ace_content")).to_contain_text("p_year > 2014", timeout=8000)
    return panel, code


def _type_at_end(page, code, text):
    code.locator(".ace_content").click()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type(text, delay=60)


def _ace_text(page, selector):
    return page.evaluate(
        """(selector) => {
          function find(root) {
            for (const el of root.querySelectorAll('*')) {
              if (el.classList.contains('ace_editor') && el.env && root.host
                  && root.host.classList.contains(selector)) return el.env.editor.getValue()
              if (el.shadowRoot) { const hit = find(el.shadowRoot); if (hit != null) return hit }
            }
            return null
          }
          return find(document)
        }""",
        selector,
    )
