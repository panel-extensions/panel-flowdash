"""UI tests for the inspector's input rows and issues, each drawn as one component."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash.editor import FlowDash
from tests.test_ui_inspector import ROWS, TABLE, TABLE_COMPONENTS
from tests.ui.util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# The models reachable from the input rows' model.
_ROWS_MODELS = """() => {
  const isModel = (x) => x && typeof x === "object" && x.id && x.properties && x.type
  const reach = (root) => {
    const acc = new Set()
    const stack = [root]
    while (stack.length) {
      const m = stack.pop()
      if (!isModel(m) || acc.has(m)) continue
      acc.add(m)
      for (const p of Object.values(m.properties)) {
        let v
        try { v = p.get_value() } catch (e) { continue }
        const s = [v]
        while (s.length) {
          const x = s.pop()
          if (isModel(x)) stack.push(x)
          else if (Array.isArray(x)) s.push(...x)
          else if (x instanceof Map) for (const [a, b] of x) s.push(a, b)
          else if (x && typeof x === "object" && x.constructor === Object) s.push(...Object.values(x))
        }
      }
    }
    return acc
  }
  const rows = [...Bokeh.documents[0].all_models].find((m) => (m.css_classes || []).includes("fd-input-rows"))
  const models = reach(rows)
  const sheets = [...models].filter(m => typeof m.url === 'string' && m.url.includes('/panel-flowdash/css/'))
  return [models.size - sheets.length, sheets.map(m => m.url.split('?')[0].split('/').pop())]
}"""


def _editor():
    editor = FlowDash(TABLE_COMPONENTS, notifications=False, include_builtin_components=False)
    src = editor.add_component(ROWS, position=(0, 0))
    table = editor.add_component(TABLE, position=(320, 0))
    return editor, src, table


def _node(page, instance_id):
    return page.locator(f".react-flow__node[data-id='{instance_id}']")


def test_a_connected_row_selects_its_source_and_its_connection(page):
    editor, src, table = _editor()
    editor.connect(src, "rows", table, "rows")
    (edge_id,) = editor._edge_id_map
    serve_component(page, editor)

    _node(page, table).click()
    row = page.locator(".fd-input-rows .fd-input-row")
    expect(row.locator(".fd-input-summary")).to_contain_text("3 rows")
    # The row is data. Count the two shared imports separately from the component,
    # its data model and Panel's own sheets.
    count, sheets = page.evaluate(_ROWS_MODELS)
    assert sorted(sheets) == ["column-icon.css", "input-rows.css"]
    assert count <= 5

    row.get_by_role("button", name="Inspect this connection").click()
    wait_until(lambda: editor._inspector._shown == ("edge", edge_id), timeout=8000)

    _node(page, table).click()
    wait_until(lambda: editor._inspector._shown == ("node", table), timeout=8000)
    page.locator(".fd-input-rows").get_by_role("button", name="from Rows, rows").click()
    wait_until(lambda: editor._inspector._shown == ("node", src), timeout=8000)
    wait_until(lambda: editor._flow.selection["nodes"] == [src], timeout=8000)


def test_an_issue_selects_its_component(page):
    editor, src, table = _editor()
    serve_component(page, editor)

    issues = page.locator(".fd-issue-list")
    expect(issues.get_by_text("Issues (1)")).to_be_visible(timeout=8000)
    issues.get_by_role("button", name="Table: Needs Rows").click()
    wait_until(lambda: editor._inspector._shown == ("node", table), timeout=8000)

    editor.connect(src, "rows", table, "rows")
    page.locator(".react-flow__pane").click(position={"x": 10, "y": 400})
    expect(page.locator(".fd-issue-list").get_by_text("All outputs up to date.")).to_be_visible(
        timeout=8000
    )
