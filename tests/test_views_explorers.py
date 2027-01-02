"""The optional Perspective and GraphicWalker explorer views."""

from __future__ import annotations

import sys
import types

import narwhals as nw
import pandas as pd
import panel as pn
import pytest

from panel_flowdash import FlowDash
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.export.build import ExportContext
from panel_flowdash.export.document import Placeholder, Table
from panel_flowdash.views import extensions as ext
from tests._helpers.view_sources import source_of

DF = pd.DataFrame({"state": ["TX", "CA", "TX", "NY"], "capacity": [10, 20, 30, 40]})
CHART = {"visId": "c1", "name": "Capacity", "encodings": {"rows": []}, "config": {}, "layout": {}}


@pytest.fixture
def walker_view():
    pytest.importorskip("panel_gwalker")
    return ext._build_graphic_walker_view()


@pytest.fixture
def perspective_view(monkeypatch):
    stub = types.ModuleType("panel_perspective")
    stub.Perspective = pn.pane.Perspective  # panel.ui re-exports the same class
    monkeypatch.setitem(sys.modules, "panel_perspective", stub)
    return ext._build_perspective_view()


def _dashboard(view_cls, component_id, spec=None, **params):
    source = source_of(DF, "Explorer Source")
    editor = FlowDash({"Test/Src": source, component_id: view_cls}, notifications=False, **params)
    ops = DashboardOps(editor)
    ops.add_node("Test/Src", {}, name="src")
    ops.add_node(component_id, {"spec": spec or {}}, name="view")
    ops.connect("src.data", "view.data")
    return editor, editor._component_instances[ops._instance("view")]


def _reload(editor, view_cls, component_id):
    model = editor.to_model("Explorer")
    source = source_of(DF, "Explorer Source")
    loaded = FlowDash({"Test/Src": source, component_id: view_cls}, notifications=False)
    loaded.load_model(model)
    view = next(i for i in loaded._component_instances.values() if isinstance(i, view_cls))
    return model, loaded, view


def _saved_config(model, component_id):
    return next(item.config for item in model.items if item.component_id == component_id)


class TestGraphicWalkerSpec:
    @pytest.mark.parametrize(
        ("spec", "match"),
        [
            ({"stylesheets": ["x"]}, "may not set stylesheets"),
            ({"kernel_computation": True}, "may not set kernel_computation"),
            ({"charts": "https://example.com/spec.json"}, "list of charts"),
            ({"charts": ["/etc/passwd"]}, "list of charts"),
            ({"charts": [dict(CHART, html="<img onerror=x>")]}, "may not set html"),
            ({"theme_key": "custom"}, "theme_key"),
            ({"tab": "code"}, "tab"),
            ({"charts": [dict(CHART, name=float("nan"))]}, "plain JSON"),
        ],
    )
    def test_a_spec_outside_the_allowlist_is_refused(self, walker_view, spec, match):
        with pytest.raises(ValueError, match=match):
            walker_view.check_spec(spec, [])

    def test_a_refused_spec_never_reaches_the_pane(self, walker_view):
        view = walker_view(data=DF, spec={"charts": "https://example.com/spec.json"})
        assert "list of charts" in view._error
        assert view._pane is None

    def test_an_allowed_spec_passes(self, walker_view):
        spec = {"charts": [CHART], "theme_key": "g2", "tab": "vis"}
        assert walker_view.check_spec(spec, []) == spec


class TestGraphicWalkerView:
    def test_it_registers_only_when_panel_gwalker_imports(self, monkeypatch):
        monkeypatch.setattr(ext, "_is_available", lambda package: package != "panel_gwalker")
        assert "Views/GraphicWalker" not in ext.optional_extension_views()

    def test_it_renders_client_side_with_the_saved_charts(self, walker_view):
        view = walker_view(data=DF, spec={"charts": [CHART], "theme_key": "g2"})
        pane = view._pane
        assert pane.kernel_computation is False
        assert pane.renderer == "explorer"
        assert pane.spec == [CHART]
        assert pane.theme_key == "g2"
        assert list(pane.object.columns) == ["state", "capacity"]

    def test_server_side_compute_messages_are_dropped(self, walker_view):
        view = walker_view(data=DF)
        pane = view._pane
        computed, sent = [], []
        pane._compute = lambda payload: computed.append(payload)
        pane._send_msg = sent.append
        pane._handle_msg({"action": "compute", "id": "1", "payload": {"workflow": []}})
        assert not computed and not sent

    def test_the_row_limit_caps_the_rows_and_says_so(self, walker_view):
        view = walker_view(data=DF, row_limit=2)
        assert len(view._pane.object) == 2
        assert "first 2 rows" in view.truncation_note
        assert view._container.objects[-1].object == view.truncation_note

    def test_global_filters_reach_the_rows_it_explores(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
        assert sorted(view._pane.object["capacity"]) == [10, 30]
        editor.dispose()

    def test_it_follows_the_dark_theme(self, walker_view):
        view = walker_view(data=DF)
        view._follow_theme(True)
        assert view._pane.appearance == "dark"
        view._follow_theme(False)
        assert view._pane.appearance == "light"

    def test_an_export_leaves_it_out_as_interactive(self, walker_view):
        view = walker_view(data=DF)
        block = view.__export__(ExportContext(format="html"))
        assert isinstance(block, Placeholder)
        assert block.reason == (
            "A GraphicWalker chart explorer, interactive only, not included in this export."
        )


class TestGraphicWalkerSave:
    async def test_an_editor_saves_the_charts_and_a_reload_restores_them(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker", {"theme_key": "g2"})
        pane = view._pane

        async def export_chart(mode, scope, timeout=5000):
            assert (mode, scope) == ("spec", "all")
            return [dict(CHART, extra="dropped")]

        pane.export_chart = export_chart
        assert await view.save_view()
        assert view.spec == {"theme_key": "g2", "charts": [CHART]}
        assert view._pane is pane, "saving must not rebuild the explorer"
        assert editor.dirty

        model, loaded, restored = _reload(editor, walker_view, "Views/GraphicWalker")
        assert _saved_config(model, "Views/GraphicWalker")["spec"] == {
            "theme_key": "g2",
            "charts": [CHART],
        }
        assert restored._pane.spec == [CHART]
        editor.dispose()
        loaded.dispose()

    async def test_a_viewer_explores_but_cannot_save(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        editor.read_only = True
        button = view._rendered.objects[0]
        assert button.label == "Save view"
        assert not button.visible

        async def export_chart(mode, scope, timeout=5000):
            return [CHART]

        view._pane.export_chart = export_chart
        assert not await view.save_view()
        assert view.spec == {}
        editor.dispose()

    def test_the_save_button_shows_for_editors(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        assert view._rendered.objects[0].visible
        editor.preview = True
        assert not view._rendered.objects[0].visible
        editor.dispose()


class TestPerspectiveView:
    async def test_an_editor_saves_the_pivot_and_a_reload_restores_it(self, perspective_view):
        editor, view = _dashboard(perspective_view, "Views/Perspective")
        pane = view._pane
        pane.param.update(group_by=["state"], columns=["capacity"], plugin="d3_y_bar")
        assert await view.save_view()
        assert view.spec == {"plugin": "d3_y_bar", "columns": ["capacity"], "group_by": ["state"]}
        assert view._pane is pane

        model, loaded, restored = _reload(editor, perspective_view, "Views/Perspective")
        assert _saved_config(model, "Views/Perspective")["spec"] == view.spec
        assert restored._pane.group_by == ["state"]
        assert restored._pane.plugin == "d3_y_bar"
        editor.dispose()
        loaded.dispose()

    async def test_a_viewer_cannot_save_the_pivot(self, perspective_view):
        editor, view = _dashboard(perspective_view, "Views/Perspective")
        editor.read_only = True
        view._pane.group_by = ["state"]
        assert not await view.save_view()
        assert view.spec == {}
        editor.dispose()

    def test_it_follows_the_dark_theme_unless_the_spec_sets_one(self, perspective_view):
        view = perspective_view(data=DF)
        view._follow_theme(True)
        assert view._pane.theme == "pro-dark"
        themed = perspective_view(data=DF, spec={"theme": "dracula"})
        themed._follow_theme(False)
        assert themed._pane.theme == "dracula"

    def test_global_filters_reach_the_grid(self, perspective_view):
        editor, view = _dashboard(perspective_view, "Views/Perspective")
        editor.set_filters([{"column": "state", "label": "State", "value": ["CA"]}])
        assert list(view._pane.object["capacity"]) == [20]
        editor.dispose()

    def test_a_grid_exports_as_a_table_and_a_pivot_as_interactive(self, perspective_view):
        view = perspective_view(data=DF, spec={"columns": ["capacity"]})
        block = view.__export__(ExportContext(format="html"))
        assert isinstance(block, Table)
        assert block.columns == ["capacity"]
        pivot = perspective_view(data=DF, spec={"group_by": ["state"]})
        block = pivot.__export__(ExportContext(format="html"))
        assert isinstance(block, Placeholder)
        assert "interactive only" in block.reason


def test_the_frame_reaches_the_explorers_as_pandas(walker_view):
    view = walker_view(data=nw.from_native(pd.DataFrame({"a": [1]})).lazy())
    assert isinstance(view._pane.object, pd.DataFrame)
