"""FlowDash component assets in servers, notebooks and exports."""

import hashlib
import socket
from types import SimpleNamespace
from unittest.mock import patch

import panel as pn
import pytest
from bokeh.embed.bundle import extension_dirs
from bokeh.models import ImportedStyleSheet
from panel.io import resources
from panel.io.resources import set_resource_mode
from panel.io.state import set_curdoc
from panel.models.markup import HTML
from panel.ui.base import MaterialUIComponent
from pyviz_comms import Comm
from tornado.httpclient import AsyncHTTPClient

from panel_flowdash.admin.kit import KIT_CSS, cell
from panel_flowdash.agent.camera import DashboardCamera
from panel_flowdash.editor import _GROUP_FRAME_PAD
from panel_flowdash.ui import compiled
from panel_flowdash.ui.add_to_menu import AddToPicker
from panel_flowdash.ui.command_palette import EditorShortcuts
from panel_flowdash.ui.compiled import DIST_PATH, CompiledComponent
from panel_flowdash.ui.dashboard_bar import PHONE_BREAKPOINT
from panel_flowdash.ui.dialogs import DialogFocus
from panel_flowdash.ui.flush_tables import FRAME_SURFACE
from panel_flowdash.ui.gallery import GalleryBrowser
from panel_flowdash.ui.node_preview import CHART_COLOR
from panel_flowdash.ui.report_view import ReportContents
from panel_flowdash.ui.sheet import ABOVE_SHEET_CLASS, BEHIND_SHEET_CLASS, INSPECTOR_SHEET_HEIGHT
from panel_flowdash.ui.tile import _NOTE_GAP, _NOTES_TOP
from panel_flowdash.ui.tokens import SURFACE_CARD
from panel_flowdash.views.deckgl import _DeckGLPane

from ._components import compiler

COMPONENTS = [AddToPicker, GalleryBrowser]


@pytest.fixture(autouse=True)
def reset_proxy_root(monkeypatch):
    # pn.serve(root_path=...) sets the process-wide default even after server.stop().
    monkeypatch.setattr(pn.state.param._base_url, "readonly", False)
    monkeypatch.setattr(pn.state.param._base_url, "constant", False)
    monkeypatch.setattr(pn.state, "_base_url", "/")


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_the_bundle_leaves_react_and_material_ui_out(cls):
    bundle = cls._bundle.read_text(encoding="utf-8")

    # With React or MUI bundled in it would be several hundred kB.
    assert len(bundle) < 100_000
    assert "useSyncExternalStore" not in bundle
    assert 'from"react"' in bundle.replace(" ", "")
    assert "createTheme" not in bundle
    assert "MuiButtonBase" not in bundle
    assert "@fontsource/roboto/" not in bundle
    assert "material-icons/iconfont/" not in bundle


class _Doc:
    def __init__(self, server=True):
        self.session_context = SimpleNamespace(server_context=object() if server else None)


@pytest.mark.parametrize(
    ("serve_kwargs", "request_path", "expected"),
    [
        ({}, "/asset/abc", "/static/extensions/panel-material-ui/"),
        ({"prefix": "dash"}, "/dash/asset/abc", "/dash/static/extensions/panel-material-ui/"),
        ({"root_path": "/proxy"}, "/asset/abc", "/proxy/static/extensions/panel-material-ui/"),
        (
            {"prefix": "dash", "root_path": "/proxy"},
            "/dash/asset/abc",
            "/proxy/dash/static/extensions/panel-material-ui/",
        ),
        (
            {"prefix": "dash", "use_xheaders": True},
            "/dash/asset/abc",
            "/proxy/dash/static/extensions/panel-material-ui/",
        ),
    ],
    ids=["plain", "prefix", "root_path", "prefix_and_root_path", "forwarded_prefix"],
)
async def test_the_shared_bundle_is_anchored_at_the_server_root(
    serve_kwargs, request_path, expected
):
    # Relative to the page, the shims would resolve against whatever path the
    # browser shows when the component first renders, e.g. /asset/<id> while
    # the server already routes to /components. Behind a proxy that strips
    # its path the request lacks the root path, which must still be kept.
    urls = []

    def app():
        doc = pn.state.curdoc
        picker = AddToPicker().get_root(doc)
        camera = DashboardCamera().get_root(doc)
        sheet = cell("x").get_root(doc).stylesheets[-1]
        shell = EditorShortcuts().get_root(doc)
        assert shell.esm == DialogFocus().get_root(doc).esm
        assert shell.bundle == "url" and not shell.importmap
        urls.append((picker.importmap["imports"], picker.esm, camera.esm, sheet.url, shell.esm))
        return pn.pane.Markdown("x")

    port = _free_port()
    server = pn.serve(
        {"asset/abc": app},
        port=port,
        address="127.0.0.1",
        show=False,
        start=False,
        **serve_kwargs,
    )
    server.start()
    try:
        headers = {"X-Forwarded-Prefix": "/proxy"} if serve_kwargs.get("use_xheaders") else {}
        response = await AsyncHTTPClient().fetch(
            f"http://127.0.0.1:{port}{request_path}", headers=headers
        )
    finally:
        server.stop()

    assert response.code == 200
    ((imports, picker, camera, sheet, shell),) = urls
    assert imports["react"].startswith(expected)
    assert imports["panel-material-ui"].startswith(expected)
    base = expected.replace("panel-material-ui", "panel-flowdash")
    assert picker.startswith(base + "AppComponents.bundle.js?v=")
    assert camera.startswith(base + "DashboardCamera.bundle.js?v=")
    assert shell.startswith(base + "Shell.bundle.js?v=")
    assert sheet.startswith(base + "css/admin.css?v=")


@pytest.fixture
def cdn(monkeypatch):
    root = "https://cdn.holoviz.org/panel-flowdash/v1.2.3"
    monkeypatch.setitem(resources.EXTENSION_CDN, DIST_PATH, root)
    return root


def test_a_document_whose_prefix_already_includes_the_proxy_root(monkeypatch, cdn):
    doc = _Doc()
    doc.session_context.request = SimpleNamespace(proxy_root_path="/proxy")
    monkeypatch.setitem(pn.state._base_urls, doc, "/proxy/dash/")
    with set_resource_mode("server"):
        url = compiled.asset_url(AddToPicker._bundle, doc)
        assert url.startswith(
            "/proxy/dash/static/extensions/panel-flowdash/AppComponents.bundle.js?v="
        )
    with set_resource_mode("cdn"):
        assert compiled.asset_url(AddToPicker._bundle, doc) == f"{cdn}/AppComponents.bundle.js"


def test_outside_a_server_session_the_shared_bundle_url_is_left_alone(monkeypatch):
    monkeypatch.setattr(
        MaterialUIComponent, "_shared_bundle_url", classmethod(lambda cls, doc, comm: "./x.js")
    )

    assert CompiledComponent._shared_bundle_url(_Doc(server=False), None) == "./x.js"
    assert CompiledComponent._shared_bundle_url(None, None) == "./x.js"


def test_a_missing_bundle_is_reported_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(compiled._Compiled, "_warned_missing", False)

    with caplog.at_level("WARNING", logger="panel_flowdash.ui.compiled"):
        for name in ("First", "Second"):
            type(name, (CompiledComponent,), {"_bundle": tmp_path / f"{name}.bundle.js"})

    assert [r.getMessage() for r in caplog.records] == [
        "panel-flowdash's compiled component bundles are missing "
        f"({tmp_path / 'First.bundle.js'}). Run `pixi run compile` or "
        "`python scripts/compile_components.py` in the checkout, or reinstall the package."
    ]


def test_component_groups_share_one_url():
    doc = _Doc()
    assert compiled.asset_url(AddToPicker._bundle, doc) == compiled.asset_url(
        GalleryBrowser._bundle, doc
    )


def test_autoreload_rechecks_an_already_resolved_asset(tmp_path, monkeypatch):
    monkeypatch.setattr(compiled, "DIST_PATH", tmp_path)
    path = tmp_path / "test.css"
    path.touch()
    index = tmp_path / "manifest.json"
    index.write_text('{"test.css": "first"}')
    assert compiled.asset_url(path, None).endswith("?v=first")
    index.write_text('{"test.css": "second"}')
    with pn.config.set(autoreload=True):
        assert compiled.asset_url(path, None).endswith("?v=second")
        path.unlink()
        with pytest.raises(FileNotFoundError, match=r"test\.css"):
            compiled.asset_url(path, None)


def test_asset_digest_is_cached_except_under_autoreload(tmp_path, monkeypatch):
    monkeypatch.setattr(compiled, "DIST_PATH", tmp_path)
    manifest = tmp_path / "manifest.json"
    sheet = tmp_path / "test.css"
    sheet.touch()
    manifest.write_text('{"test.css": "first"}', encoding="utf-8")
    with pn.config.set(autoreload=False):
        url = compiled.asset_url(sheet, None)
        assert url.endswith("test.css?v=first")
        with patch.object(type(sheet), "stat", side_effect=AssertionError("unexpected stat")):
            assert compiled.asset_url(sheet, None) == url
    manifest.write_text('{"test.css": "second"}', encoding="utf-8")
    with pn.config.set(autoreload=True):
        assert compiled.asset_url(sheet, None).endswith("test.css?v=second")


def test_a_stale_manifest_reports_how_to_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(compiled, "DIST_PATH", tmp_path)
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    sheet = tmp_path / "new.css"
    sheet.touch()
    with pytest.raises(FileNotFoundError, match=r"new.css.*pixi run compile"):
        compiled.asset_url(sheet, None)


def test_inline_styles_use_source_before_the_sheet_is_built(tmp_path, monkeypatch):
    """Modules that expose CSS constants must be importable before compilation."""
    monkeypatch.setattr(compiled, "DIST_PATH", tmp_path)
    source = compiler.PACKAGE / "css" / "column-icon.css"
    assert compiled.AssetSheet("column-icon").text() == source.read_text(encoding="utf-8")


def test_a_kit_sheet_requires_an_asset_aware_pane(monkeypatch):
    monkeypatch.delitem(resources.EXTENSION_CDN, DIST_PATH, raising=False)
    with pytest.raises(TypeError, match="stylesheets"):
        pn.pane.HTML("x", stylesheets=[KIT_CSS])

    pane = compiled.AssetHTML("x")
    model = pane.get_root()
    pane.stylesheets = [KIT_CSS]
    assert ".k .chip" in model.stylesheets[-1]
    assert pane.stylesheets == [KIT_CSS]


def test_report_class_sheet_precedes_caller_overrides_in_a_standalone_document(monkeypatch):
    monkeypatch.delitem(resources.EXTENSION_CDN, DIST_PATH, raising=False)
    override = ".fd-contents-list { display: none; }"
    contents = ReportContents(stylesheets=[override])
    sheets = contents.get_root().stylesheets
    assert sheets.index(compiled.AssetSheet("report-contents").text()) < sheets.index(override)
    assert contents.stylesheets == [override]


def test_widget_stylesheet_uses_the_current_server_document(monkeypatch):
    doc = _Doc()
    monkeypatch.setitem(pn.state._base_urls, doc, "/dash/")
    with set_resource_mode("server"), set_curdoc(doc):
        url = compiled.stylesheet("menus")
        assert url.startswith("/dash/static/extensions/panel-flowdash/css/shell.css?v=")
        assert url == compiled.AssetSheet("menus").url(doc)


def test_bundle_sharing_keeps_widget_scopes_separate():
    with set_resource_mode("server"), set_curdoc(_Doc()):
        phone = compiled.sheet_params("phone-only")
        desktop = compiled.sheet_params("off-phone")
        both = compiled.sheet_params("off-phone", "rail-align")
    assert phone["stylesheets"] == desktop["stylesheets"] == both["stylesheets"]
    assert len(both["stylesheets"]) == 1
    assert set(phone["css_classes"]).isdisjoint(desktop["css_classes"])
    assert len(both["css_classes"]) == 2


def test_changing_a_sheet_in_the_same_bundle_switches_the_active_rules(cdn):
    pane = compiled.AssetHTML("x", stylesheets=[compiled.AssetSheet("admin-kit")])
    with set_resource_mode("cdn"):
        model = pane.get_root()
        before = model.stylesheets[-1].url
        pane.stylesheets = [compiled.AssetSheet("admin-setting")]
        pane.css_classes = ["custom"]
    assert model.stylesheets[-1].url == before
    assert "fd-css-admin-kit" not in model.css_classes
    assert {"custom", "fd-css-admin-setting"} <= set(model.css_classes)


def test_widget_stylesheet_inlines_css_without_a_server():
    sheet = compiled.AssetSheet("menus")
    with set_resource_mode("inline"):
        assert sheet.url(None) is None
        assert compiled.stylesheet("menus") == sheet.text()


@pytest.mark.parametrize("name", ["../other", "nonexistent-sheet"])
def test_asset_sheet_requires_a_registered_name(name):
    with pytest.raises(ValueError, match="stylesheet name"):
        compiled.AssetSheet(name)


def test_add_sheet_resolves_asset_sheets_for_each_document(cdn):
    kit = compiled.AssetSheet("admin-kit")
    setting = compiled.AssetSheet("admin-setting")
    pane = compiled.AssetHTML("x", stylesheets=[kit])
    with set_resource_mode("cdn"):
        compiled.add_sheet(pane, kit.name)
        compiled.add_sheet(pane, setting.name)
        model = pane.get_root()
        urls = [s.url for s in model.stylesheets if isinstance(s, ImportedStyleSheet)]
        assert urls.count(f"{cdn}/css/admin.css") == 1
    assert pane.stylesheets == [kit, setting]
    assert {"fd-css-admin-kit", "fd-css-admin-setting"} <= set(model.css_classes)
    with set_resource_mode("inline"):
        sheets = pane.get_root().stylesheets
        assert sheets.count(kit.text()) == sheets.count(setting.text()) == 1


def test_repeated_asset_sheets_add_a_single_host_class():
    pane = compiled.AssetHTML(
        "x", stylesheets=[KIT_CSS, KIT_CSS], css_classes=["fd-css-admin-kit"]
    )
    assert pane.get_root().css_classes.count("fd-css-admin-kit") == 1


def test_shipped_styles_match_chart_and_layout_constants():
    css = compiler.PACKAGE / "css"
    card = (css / "node-card.css").read_text(encoding="utf-8")
    chart = (css / "chart-preview.css").read_text(encoding="utf-8")
    assert f"--fd-viz-1: {CHART_COLOR};" in card
    assert f"var(--fd-viz-1, {CHART_COLOR})" in chart

    canvas = (css / "canvas.css").read_text(encoding="utf-8")
    assert f"@media (max-width: {PHONE_BREAKPOINT - 0.05}px)" in canvas
    assert f"padding: 0 {_GROUP_FRAME_PAD}px {_GROUP_FRAME_PAD}px 0;" in canvas

    button = (css / "sheet-button.css").read_text(encoding="utf-8")
    assert f":host(.{ABOVE_SHEET_CLASS})" in button
    assert f"calc({INSPECTOR_SHEET_HEIGHT} + 16px)" in button
    assert f":host(.{BEHIND_SHEET_CLASS})" in button

    tile = (css / "tile.css").read_text(encoding="utf-8")
    assert f"{FRAME_SURFACE}: {SURFACE_CARD};" in tile
    assert f"background-color: {SURFACE_CARD};" in tile
    assert f"gap: {_NOTE_GAP}px;" in tile
    assert f"top: {_NOTES_TOP}px;" in tile


def test_the_bundles_are_compiled_into_the_extension_dist():
    assert extension_dirs["panel-flowdash"] == DIST_PATH
    assert DIST_PATH == compiler.PACKAGE / compiler.DIST
    for cls in COMPONENTS:
        assert cls._bundle_path == DIST_PATH / "AppComponents.bundle.js"


@pytest.mark.parametrize("serve_kwargs", [{}, {"prefix": "dash"}], ids=["plain", "prefix"])
async def test_a_served_app_loads_the_bundle_from_the_extensions_endpoint(serve_kwargs):
    assets = []
    first = cell("one", stylesheets=[".k { color: red; }"])

    def app():
        doc = pn.state.curdoc
        pane = first.get_root(doc)
        other = cell("two").get_root(doc)
        sheet = pane.stylesheets[-2]
        assert isinstance(sheet, ImportedStyleSheet)
        assert other.stylesheets[-1] is sheet
        assert pane.stylesheets[-1] == ".k { color: red; }"
        assert not any(".k .chip" in str(css) for css in pane.stylesheets)
        assets.extend([sheet.url, AddToPicker().get_root(doc).esm])
        return pn.pane.Markdown("x")

    port = _free_port()
    prefix = f"/{serve_kwargs['prefix']}" if serve_kwargs else ""
    server = pn.serve(
        {"app": app}, port=port, address="127.0.0.1", show=False, start=False, **serve_kwargs
    )
    server.start()
    try:
        page = await AsyncHTTPClient().fetch(f"http://127.0.0.1:{port}{prefix}/app")
        assert page.code == 200
        for name, url in zip(["css/admin.css", "AppComponents.bundle.js"], assets, strict=True):
            body = (DIST_PATH / name).read_bytes()
            digest = hashlib.sha256(body).hexdigest()[:16]
            assert url == f"{prefix}/static/extensions/panel-flowdash/{name}?v={digest}"
            response = await AsyncHTTPClient().fetch(f"http://127.0.0.1:{port}{url}")
            assert response.body == body
    finally:
        server.stop()


def test_the_jupyter_server_extension_finds_the_dist_without_importing_fd():
    jupyter = pytest.importorskip("panel.io.jupyter_server_extension")

    assert jupyter.find_extension_dist("panel-flowdash").resolve() == DIST_PATH.resolve()


def _notebook_sheet():
    root = cell("x").get_root(comm=Comm())
    return root.select_one({"type": HTML}).stylesheets[-1]


def _notebook_shortcuts():
    root = EditorShortcuts().get_root(comm=Comm())
    return root.select_one({"class_name": "EditorShortcuts"})


def test_a_notebook_prefers_the_jupyter_endpoint(monkeypatch, cdn):
    monkeypatch.setattr(resources, "NOTEBOOK_RESOURCES", True)
    with pn.config.set(notebook_resources="jupyter"), set_resource_mode("cdn"):
        model = AddToPicker().get_root(comm=Comm())
        sheet = _notebook_sheet()
        shell = _notebook_shortcuts()
    base = "/panel-preview/static/extensions/panel-flowdash/"
    assert shell.esm.startswith(base + "Shell.bundle.js?v=")
    assert model.bundle == "url"
    assert model.esm.startswith(base + "AppComponents.bundle.js?v=")
    assert sheet.url.startswith(base + "css/admin.css?v=")


@pytest.mark.parametrize(
    ("version", "enabled", "root", "expected"),
    [
        ("1.2.3", True, None, "https://cdn.holoviz.org/panel-flowdash/v1.2.3"),
        ("1.2.3rc4", True, "https://mirror.test/fd/v", "https://mirror.test/fd/v1.2.3rc4"),
        ("1.2.3", False, None, None),
        ("1.2.3.dev5", True, None, None),
        ("1.2.dev5", True, None, None),
        ("1.2.3+local", True, "https://mirror.test/v", None),
        ("0.0.0", True, None, None),
    ],
)
@patch.dict(resources.EXTENSION_CDN, clear=True)
def test_only_published_versions_register_with_panel(
    monkeypatch, version, enabled, root, expected
):
    monkeypatch.delenv("PANEL_FLOWDASH_CDN", raising=False)
    monkeypatch.delenv("PANEL_FLOWDASH_CDN_ROOT", raising=False)
    if enabled:
        monkeypatch.setenv("PANEL_FLOWDASH_CDN", "1")
    if root:
        monkeypatch.setenv("PANEL_FLOWDASH_CDN_ROOT", root)
    compiled._register_cdn(version)
    with set_resource_mode("cdn"):
        url = compiled.asset_url(AddToPicker._bundle, None)
    assert resources.EXTENSION_CDN.get(DIST_PATH) == expected
    if expected:
        assert url == f"{expected}/AppComponents.bundle.js"
        assert resources.resolve_resource_cdn(DIST_PATH / "css/admin.css") == (
            f"{expected}/css/admin.css"
        )
    else:
        assert url.startswith("./static/extensions/panel-flowdash/AppComponents.bundle.js?v=")


@pytest.mark.parametrize("mode", ["server", "cdn"])
def test_a_notebook_without_a_jupyter_endpoint_uses_the_registered_cdn(monkeypatch, cdn, mode):
    monkeypatch.setattr(resources, "NOTEBOOK_RESOURCES", False)
    with set_resource_mode(mode):
        model = AddToPicker().get_root(comm=Comm())
        sheet = _notebook_sheet()
        shell = _notebook_shortcuts()
    assert model.bundle == "url"
    assert model.esm == f"{cdn}/AppComponents.bundle.js"
    assert shell.esm == f"{cdn}/Shell.bundle.js"
    assert sheet.url == f"{cdn}/css/admin.css"


@pytest.mark.parametrize("notebook", ["cdn", "jupyter"])
def test_inline_save_shares_a_self_contained_script_bundle(tmp_path, cdn, monkeypatch, notebook):
    monkeypatch.setattr(resources, "NOTEBOOK_RESOURCES", True)
    path = tmp_path / "shortcuts.html"
    with pn.config.set(notebook_resources=notebook):
        pn.Column(EditorShortcuts(), DialogFocus()).save(path, resources="inline")
    html = path.read_text(encoding="utf-8")
    assert html.count(compiler.header("Shell")) == 1
    assert "Shell.bundle.js" not in html


def test_map_uses_the_cdn_unless_saved_inline(cdn):
    pane = _DeckGLPane({"layers": []})
    with set_resource_mode("cdn"):
        model = pane.get_root()
    (update,) = model.js_property_callbacks["change:tags"]
    assert update.args["url"] == f"{cdn}/Selection.bundle.js"
    assert update.module is True
    assert "import(new URL(url, document.baseURI))" in update.code

    with set_resource_mode("inline"):
        model = pane.get_root()
    (update,) = model.js_property_callbacks["change:tags"]
    assert update.module is True
    assert update.code == (DIST_PATH / "Selection.bundle.js").read_text(encoding="utf-8")
    assert "url" not in update.args


def test_inline_mode_ignores_the_registered_cdn(cdn):
    with set_resource_mode("inline"):
        model = AddToPicker().get_root(comm=Comm())
        sheet = _notebook_sheet()
    assert model.bundle == "url"
    assert model.esm.startswith("./static/extensions/panel-flowdash/AppComponents.bundle.js?v=")
    assert ".k .chip" in sheet


@pytest.mark.parametrize("mode", ["notebook", "inline", "save"])
def test_unserved_javascript_warns_once_about_missing_sidecars(
    mode, monkeypatch, caplog, tmp_path
):
    monkeypatch.delitem(resources.EXTENSION_CDN, DIST_PATH, raising=False)
    monkeypatch.setattr(resources, "NOTEBOOK_RESOURCES", False)
    compiled._warn_unserved.cache_clear()
    with (
        pn.config.set(inline=mode == "inline"),
        caplog.at_level("WARNING", logger=compiled.__name__),
    ):
        _notebook_sheet()
        assert not caplog.messages
        if mode == "save":
            pn.Column(AddToPicker(), DashboardCamera()).save(tmp_path / "app.html")
        else:
            AddToPicker().get_root(comm=Comm())
            DashboardCamera().get_root(comm=Comm())
    (warning,) = [r.getMessage() for r in caplog.records if r.name == compiled.__name__]
    assert "save_offline" in warning
    assert "Jupyter server extension" in warning
    assert "PANEL_FLOWDASH_CDN" in warning


def test_offline_export_embeds_the_cell_sheet_and_uses_bundle_sidecars(tmp_path, cdn, caplog):
    compiled._warn_unserved.cache_clear()
    path = tmp_path / "app.html"
    compiled.save_offline(
        pn.Column(cell("first"), AddToPicker(), DashboardCamera(), EditorShortcuts()), path
    )
    assert not any(r.name == compiled.__name__ for r in caplog.records)
    html = path.read_text(encoding="utf-8")
    assert ".k .chip" in html
    assert "admin.css" not in html
    assert cdn not in html
    assert compiled.MUI_CDN_DIST not in html
    assert 'href="https://cdn.holoviz.org/' not in html
    for name in (
        "panel-flowdash/AppComponents.bundle.js",
        "panel-flowdash/DashboardCamera.bundle.js",
        "panel-flowdash/Shell.bundle.js",
        "panel-material-ui/react-shim.js",
    ):
        assert f"./static/extensions/{name}" in html
        assert (tmp_path / "static/extensions" / name).is_file()


@pytest.mark.parametrize("component", [AddToPicker, DashboardCamera, EditorShortcuts])
def test_autoreload_keeps_using_compiled_urls(component):
    with pn.config.set(autoreload=True):
        model = component().get_root()
    assert model.bundle == "url"
    assert model.esm.startswith(f"./static/extensions/panel-flowdash/{component._bundle.name}?v=")
