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


class PackagePerspective(pn.ui.Perspective):
    """Stands in for panel-perspective's pane, which the test environments don't install."""


def _use_perspective(monkeypatch, backend):
    if backend == "panel_perspective":
        stub = types.ModuleType("panel_perspective")
        stub.Perspective = PackagePerspective
        monkeypatch.setitem(sys.modules, "panel_perspective", stub)
    else:
        # A None entry makes ``import panel_perspective`` raise ImportError.
        monkeypatch.setitem(sys.modules, "panel_perspective", None)
    return ext._build_perspective_view()


@pytest.fixture(params=["panel_perspective", "panel"])
def perspective_view(request, monkeypatch):
    return _use_perspective(monkeypatch, request.param)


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
            ({"theme_key": None}, "theme_key"),
            ({"tab": None}, "tab"),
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

    def test_only_replies_to_its_own_exports_are_taken(self, walker_view):
        view = walker_view(data=DF)
        pane = view._pane
        pane._handle_msg({"action": "export", "id": "unknown", "data": [CHART]})
        assert "unknown" not in pane._exports
        pane._exports["mine"] = None
        pane._handle_msg({"action": "export", "id": "mine"})
        assert pane._exports["mine"] is None
        pane._handle_msg({"action": "export", "id": "mine", "data": [CHART]})
        assert pane._exports["mine"] == [CHART]

    # pygwalker's field inference trips a pandas deprecation warning when the model is built.
    @pytest.mark.filterwarnings("ignore:For backward compatibility")
    @pytest.mark.parametrize("target", ["file", "http://169.254.169.254/latest/meta-data/"])
    def test_the_browser_cannot_point_the_spec_at_a_file_or_url(
        self, walker_view, monkeypatch, tmp_path, target
    ):
        from bokeh.document import Document

        gwalker = sys.modules[type(walker_view(data=DF)._pane).__module__]
        read = []
        monkeypatch.setattr(gwalker, "process_spec", lambda spec: read.append(spec) or spec)
        secret = tmp_path / "secret.json"
        secret.write_text('[{"secret": "token"}]')
        view = walker_view(data=DF, spec={"charts": [CHART]})
        pane = view._pane
        root = pane.get_root(Document())
        read.clear()
        for value in (str(secret) if target == "file" else target, True):
            attr = "kernel_computation" if value is True else "spec"
            setattr(root.data, attr, value)
        assert not read
        assert pane.spec == [CHART]
        assert pane.kernel_computation is False
        pane._cleanup(root)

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

    def test_a_rebuilt_pane_keeps_the_theme_it_followed(self, walker_view):
        view = walker_view(data=DF)
        view._follow_theme(True)
        view.data = DF.iloc[:2]
        assert view._pane.appearance == "dark"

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

    @pytest.mark.parametrize(
        "params", [{"read_only": True}, {"preview": True}, {"editable": False}]
    )
    async def test_a_viewer_explores_but_cannot_save(self, walker_view, params):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        editor.param.update(**params)
        button = view._rendered.objects[0]
        assert button.label == "Save view"
        assert not button.visible

        async def export_chart(mode, scope, timeout=5000):
            return [CHART]

        view._pane.export_chart = export_chart
        assert not await view.save_view()
        assert view.spec == {}
        editor.dispose()

    async def test_a_save_is_dropped_when_the_pane_is_rebuilt_while_it_reports(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")

        async def export_chart(mode, scope, timeout=5000):
            editor.set_filters([{"column": "state", "label": "State", "value": ["TX"]}])
            return [CHART]

        old = view._pane
        old.export_chart = export_chart
        assert not await view.save_view()
        assert view._pane is not old
        assert view.spec == {}
        editor.dispose()

    async def test_a_save_is_dropped_when_edit_rights_go_while_it_reports(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")

        async def export_chart(mode, scope, timeout=5000):
            editor.read_only = True
            return [CHART]

        view._pane.export_chart = export_chart
        assert not await view.save_view()
        assert view.spec == {}
        editor.dispose()

    async def test_nothing_is_saved_once_the_data_is_gone(self, walker_view):
        view = walker_view(data=DF)
        view.data = None
        assert view._pane is None
        assert not await view.save_view()

    async def test_an_export_that_times_out_saves_nothing(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        notes = []
        editor.notify = lambda severity, message, **kw: notes.append((severity, message))

        async def export_chart(mode, scope, timeout=5000):
            raise TimeoutError("Exporting all chart(s) timed out.")

        view._pane.export_chart = export_chart
        await view._on_save()
        assert view.spec == {}
        assert notes and notes[0][0] == "warning"
        editor.dispose()

    def test_the_save_button_shows_for_editors(self, walker_view):
        editor, view = _dashboard(walker_view, "Views/GraphicWalker")
        assert view._rendered.objects[0].visible
        editor.preview = True
        assert not view._rendered.objects[0].visible
        editor.dispose()


class TestPerspectiveBackend:
    @pytest.mark.parametrize(
        ("backend", "pane_cls"),
        [("panel_perspective", PackagePerspective), ("panel", pn.ui.Perspective)],
    )
    def test_it_uses_panel_perspective_and_falls_back_on_panels_pane(
        self, monkeypatch, backend, pane_cls
    ):
        view = _use_perspective(monkeypatch, backend)(data=DF)
        assert type(view._pane) is pane_cls

    def test_it_is_offered_without_panel_perspective(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "panel_perspective", None)
        assert "Views/Perspective" in ext.optional_extension_views()

    def test_it_is_hidden_when_neither_pane_exists(self, monkeypatch):
        import panel.ui

        monkeypatch.setitem(sys.modules, "panel_perspective", None)
        monkeypatch.delattr(panel.ui, "Perspective")
        assert "Views/Perspective" not in ext.optional_extension_views()

    @pytest.mark.parametrize(
        ("saved_with", "loaded_with"),
        [("panel_perspective", "panel"), ("panel", "panel_perspective")],
    )
    async def test_a_view_saved_with_one_pane_loads_with_the_other(
        self, monkeypatch, saved_with, loaded_with
    ):
        saving = _use_perspective(monkeypatch, saved_with)
        editor, view = _dashboard(saving, "Views/Perspective")
        view._pane.param.update(group_by=["state"], columns=["capacity"], plugin="d3_y_bar")
        assert await view.save_view()
        model = editor.to_model("Explorer")

        loading = _use_perspective(monkeypatch, loaded_with)
        loaded = FlowDash(
            {"Test/Src": source_of(DF, "Explorer Source"), "Views/Perspective": loading},
            notifications=False,
        )
        loaded.load_model(model)
        restored = next(i for i in loaded._component_instances.values() if isinstance(i, loading))
        assert restored.spec == view.spec
        assert restored._pane.group_by == ["state"]
        assert restored._pane.columns == ["capacity"]
        assert restored._pane.plugin == "d3_y_bar"
        editor.dispose()
        loaded.dispose()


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

    async def test_clearing_a_saved_pivot_and_saving_removes_it(self, perspective_view):
        editor, view = _dashboard(perspective_view, "Views/Perspective", {"title": "Fleet"})
        pane = view._pane
        pane.param.update(
            group_by=["state"], sort=[["capacity", "desc"]], filters=[["state", "==", "TX"]]
        )
        assert await view.save_view()
        assert {"group_by", "sort", "filters"} <= set(view.spec)
        pane.param.update(group_by=[], sort=[], filters=[])
        assert await view.save_view()
        assert not {"group_by", "sort", "filters"} & set(view.spec)
        assert view.spec["title"] == "Fleet"

        model, loaded, restored = _reload(editor, perspective_view, "Views/Perspective")
        assert not {"group_by", "sort", "filters"} & set(
            _saved_config(model, "Views/Perspective")["spec"]
        )
        assert not restored._pane.group_by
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

    @pytest.mark.parametrize(
        "spec",
        [
            {"filters": [["state", "==", "TX"]]},
            {"sort": [["capacity", "desc"]]},
            {"expressions": {"double": '"capacity" * 2'}},
            {"split_by": ["state"]},
        ],
    )
    def test_a_grid_the_browser_reshapes_exports_as_interactive(self, perspective_view, spec):
        view = perspective_view(data=DF, spec=spec)
        block = view.__export__(ExportContext(format="html"))
        assert isinstance(block, Placeholder)

    def test_repeated_columns_export_once(self, perspective_view):
        view = perspective_view(data=DF, spec={"columns": ["capacity", "state", "capacity"]})
        block = view.__export__(ExportContext(format="html"))
        assert block.columns == ["capacity", "state"]


def test_the_frame_reaches_the_explorers_as_pandas(walker_view):
    view = walker_view(data=nw.from_native(pd.DataFrame({"a": [1]})).lazy())
    assert isinstance(view._pane.object, pd.DataFrame)
