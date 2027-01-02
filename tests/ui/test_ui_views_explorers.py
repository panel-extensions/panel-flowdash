"""Playwright UI tests for the optional Perspective and GraphicWalker views."""

from __future__ import annotations

import re
import sys
import types

import pandas as pd
import panel as pn
import pytest

from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.editor import FlowDash
from panel_flowdash.views import extensions as ext
from tests._helpers.view_sources import source_of

from .util import serve_component, wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [
    pytest.mark.ui,
    # panel-gwalker infers its fields with select_dtypes("object"), which pandas 3 warns about.
    pytest.mark.filterwarnings("ignore:For backward compatibility, 'str' dtypes"),
]

# The button is named by its label, or by its tooltip ("Save this ... layout") once shown.
SAVE = re.compile("Save (view|this)")
DF = pd.DataFrame({"state": ["TX", "CA", "TX", "NY"], "capacity": [10, 20, 30, 40]})


@pytest.fixture
def walker_view():
    pytest.importorskip("panel_gwalker")
    return ext._build_graphic_walker_view()


@pytest.fixture
def perspective_view(monkeypatch):
    stub = types.ModuleType("panel_perspective")
    stub.Perspective = pn.ui.Perspective
    monkeypatch.setitem(sys.modules, "panel_perspective", stub)
    return ext._build_perspective_view()


def _editor(view_cls, component_id, spec=None, model=None):
    components = {"Test/Src": source_of(DF, "Explorer Source"), component_id: view_cls}
    editor = FlowDash(components, notifications=False)
    if model is not None:
        editor.load_model(model)
    else:
        ops = DashboardOps(editor)
        ops.add_node("Test/Src", {}, name="src")
        ops.add_node(component_id, {"spec": spec or {}}, name="view")
        ops.connect("src.data", "view.data")
    view = next(i for i in editor._component_instances.values() if isinstance(i, view_cls))
    return editor, view


def _serve(page, view, dark=False):
    serve_component(
        page,
        pn.ui.Page(
            main=[pn.ui.Column(view, height=560, sizing_mode="stretch_width")],
            dark_theme=dark,
        ),
    )


def _perspective_ready(page):
    page.locator("perspective-viewer regular-table td").first.wait_for(timeout=20000)


def _perspective_config(page):
    return page.locator("perspective-viewer").evaluate("async el => await el.save()")


def test_perspective_saves_the_pivot_built_in_the_browser_and_restores_it(page, perspective_view):
    editor, view = _editor(perspective_view, "Views/Perspective")
    _serve(page, view)
    _perspective_ready(page)
    page.locator("perspective-viewer").evaluate(
        "async el => await el.restore({group_by: ['state'], columns: ['capacity']})"
    )
    wait_until(lambda: view._pane.group_by == ["state"], page, timeout=10000)
    page.get_by_role("button", name=SAVE).click()
    wait_until(lambda: view.spec.get("group_by") == ["state"], page, timeout=10000)
    assert view.spec["columns"] == ["capacity"]
    model = editor.to_model("Explorer")
    editor.dispose()

    loaded, restored = _editor(perspective_view, "Views/Perspective", model=model)
    _serve(page, restored)
    _perspective_ready(page)
    wait_until(lambda: _perspective_config(page)["group_by"] == ["state"], page, timeout=10000)
    assert _perspective_config(page)["columns"] == ["capacity"]
    loaded.dispose()


def test_graphic_walker_saves_the_charts_from_the_browser_and_restores_them(page, walker_view):
    editor, view = _editor(walker_view, "Views/GraphicWalker")
    _serve(page, view)
    expect(page.get_by_text("capacity").first).to_be_visible(timeout=20000)
    page.get_by_role("button", name=SAVE).click()
    wait_until(lambda: bool(view.spec.get("charts")), page, timeout=10000)
    chart = view.spec["charts"][0]
    assert set(chart) <= ext.GRAPHIC_WALKER_CHART_KEYS
    assert "encodings" in chart
    model = editor.to_model("Explorer")
    editor.dispose()

    # Rename the saved chart, so the reload shows it came from the saved spec.
    item = next(i for i in model.items if i.component_id == "Views/GraphicWalker")
    item.config["spec"]["charts"][0]["name"] = "Capacity by state"
    loaded, restored = _editor(walker_view, "Views/GraphicWalker", model=model)
    _serve(page, restored)
    expect(page.get_by_text("Capacity by state").first).to_be_visible(timeout=20000)
    loaded.dispose()


@pytest.mark.parametrize("component_id", ["Views/Perspective", "Views/GraphicWalker"])
def test_a_viewer_gets_no_save_button(page, component_id, request):
    view_cls = request.getfixturevalue(
        "perspective_view" if component_id == "Views/Perspective" else "walker_view"
    )
    editor, view = _editor(view_cls, component_id)
    editor.read_only = True
    _serve(page, view)
    expect(page.get_by_text("capacity").first).to_be_attached(timeout=20000)
    expect(page.get_by_role("button", name=SAVE)).to_have_count(0)
    editor.read_only = False
    expect(page.get_by_role("button", name=SAVE)).to_be_visible()
    editor.dispose()


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_graphic_walker_follows_the_page_theme(page, walker_view, dark, tmp_path):
    editor, view = _editor(walker_view, "Views/GraphicWalker")
    _serve(page, view, dark=dark)
    expect(page.get_by_text("capacity").first).to_be_visible(timeout=20000)
    wait_until(lambda: view._pane.appearance == ("dark" if dark else "light"), page)
    page.screenshot(path=tmp_path / f"graphic-walker-{'dark' if dark else 'light'}.png")
    editor.dispose()


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_perspective_follows_the_page_theme(page, perspective_view, dark, tmp_path):
    editor, view = _editor(perspective_view, "Views/Perspective")
    _serve(page, view, dark=dark)
    _perspective_ready(page)
    wait_until(lambda: view._pane.theme == ("pro-dark" if dark else "pro"), page)
    expected = "Pro Dark" if dark else "Pro Light"
    wait_until(lambda: _perspective_config(page).get("theme") == expected, page, timeout=10000)
    page.screenshot(path=tmp_path / f"perspective-{'dark' if dark else 'light'}.png")
    editor.dispose()
