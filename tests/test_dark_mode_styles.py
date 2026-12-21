"""The editor's stylesheets give React Flow, splitjs and Ace theme-aware colours."""

from panel_flowdash.ui.code_field import CodeField
from panel_flowdash.ui.code_panel import CodePanel
from panel_flowdash.ui.compiled import DIST_PATH
from panel_flowdash.ui.split_view import GUTTER_CSS, SplitView
from tests._helpers.code_panel import make_editor


def test_canvas_overrides_react_flow_dark_edge_and_attribution():
    css = (DIST_PATH / "css" / "canvas.css").read_text(encoding="utf-8")
    assert ".react-flow.dark {" in css
    assert "--xy-edge-stroke: var(--mui-palette-text-disabled" in css
    assert ".react-flow.dark .react-flow__attribution {" in css


def test_split_gutter_uses_the_palette_divider():
    view = SplitView()
    assert GUTTER_CSS in view.split.stylesheets
    assert "--mui-palette-divider" in GUTTER_CSS


def test_code_editors_share_the_ace_theme_css(served_stylesheets):
    field = CodeField(value="x", language="python")
    assert "/assets/ace-theme.css" in field._make_editor(100, []).stylesheets
    editor, _query = make_editor()
    panel = CodePanel(editor=editor)
    assert "/assets/ace-theme.css" in panel.code.stylesheets
    assert "/assets/ace-theme.css" in panel.definition.stylesheets
    assert "/assets/ace-diagnostics.css" in panel.code.stylesheets
    assert "/assets/ace-diagnostics.css" not in panel.definition.stylesheets
