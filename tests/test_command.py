"""Tests for the CLI and app builder."""

import argparse
import gc
import importlib
import subprocess
import sys
import types
from pathlib import Path

import panel as pn
import pytest
from panel.command.serve import Serve as PanelServe

from panel_flowdash.app import FlowDashApp, build_registry
from panel_flowdash.asset_store import AssetStore, MemoryAssetStore
from panel_flowdash.command.serve import Serve, _load_project_init, _resolve_store
from panel_flowdash.editor import FlowDash
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.namespaces import forget_directory, register_directory
from panel_flowdash.registry import RegistryEntry
from panel_flowdash.widgets import BUILTIN_COMPONENTS
from tests._helpers.projects import _create_project


def _create_restricted_project(tmp_path: Path):
    _create_project(tmp_path)
    section = tmp_path / "Analytics"
    (section / "restricted.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Restricted', allow_groups=['finance'],"
        " deny_users=['bob'])\n"
        "def app():\n"
        "    return 'secret'\n"
    )
    # Should be ignored
    (section / "_private.py").write_text("app = None\n")


class TestBuildRegistry:
    def test_module_that_is_not_utf8_is_skipped_with_a_warning(self, tmp_path, caplog):
        _create_restricted_project(tmp_path)
        (tmp_path / "Analytics" / "broken.py").write_bytes(
            b"# na\xefve\nfrom panel_flowdash import register\n"
        )

        with caplog.at_level("WARNING", logger="panel_flowdash.registry"):
            registry = build_registry(tmp_path)

        assert "Analytics/selector" in registry
        assert "Analytics/broken" not in registry
        assert "broken.py" in caplog.text

    async def test_scans_sections(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            registry = build_registry(tmp_path)
        finally:
            sys.path.remove(str(tmp_path))

        assert "Analytics/selector" in registry
        assert "Analytics/chart" in registry
        assert "Analytics/page" in registry
        assert "Analytics/_private" not in registry

    async def test_metadata_extracted(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            registry = build_registry(tmp_path)
        finally:
            sys.path.remove(str(tmp_path))

        selector = registry["Analytics/selector"]
        assert selector.metadata.component is True
        assert selector.metadata.provides == ["company"]

        page = registry["Analytics/page"]
        assert page.metadata.page is True
        assert page.title == "Overview"

    async def test_placeholder_captured_by_ast(self, tmp_path):
        section = tmp_path / "Analytics"
        section.mkdir()
        (section / "chart.py").write_text(
            "from panel_flowdash import register\n\n"
            "@register(component=True, placeholder='Pick a company')\n"
            "def app(): pass\n"
        )

        registry = build_registry(tmp_path)

        assert registry["Analytics/chart"].metadata.placeholder == "Pick a company"

    async def test_permission_fields_captured_by_ast(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            registry = build_registry(tmp_path)
        finally:
            sys.path.remove(str(tmp_path))

        restricted = registry["Analytics/restricted"]
        assert restricted.metadata.allow_groups == ["finance"]
        assert restricted.metadata.deny_users == ["bob"]
        perm = restricted.metadata.permission
        assert perm.allow_groups == frozenset({"finance"})
        assert perm.deny_users == frozenset({"bob"})

        # A page with no permission kwargs yields an empty permission.
        assert registry["Analytics/page"].metadata.permission.is_empty

    async def test_ignores_dot_dirs(self, tmp_path):
        _create_restricted_project(tmp_path)
        hidden = tmp_path / ".hidden"
        hidden.mkdir()
        (hidden / "mod.py").write_text(
            "from panel_flowdash import register\n\n@register(component=True)\ndef app(): pass\n"
        )
        sys.path.insert(0, str(tmp_path))
        try:
            registry = build_registry(tmp_path)
        finally:
            sys.path.remove(str(tmp_path))

        assert not any(".hidden" in k for k in registry)


@pytest.fixture
def package_project(tmp_path, monkeypatch):
    """A project laid out as an importable package, its parent already on sys.path.

    Package and section names are unique to this fixture so modules cached in
    ``sys.modules`` by other tests cannot shadow it.
    """
    package = "flowdash_pkg_catalogue"
    project_dir = tmp_path / "src" / package
    section = project_dir / "PkgSection"
    section.mkdir(parents=True)
    (project_dir / "__init__.py").write_text(
        "from panel_flowdash import MemoryAssetStore\n\nstore = MemoryAssetStore()\n"
    )
    (section / "__init__.py").write_text("")
    (section / "chart.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, requires=['company'])\n"
        "def app(config):\n"
        "    return 'chart'\n"
    )
    (section / "overview.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Overview')\n"
        "def app():\n"
        "    return 'page content'\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    yield package, project_dir
    for name in [m for m in sys.modules if m == package or m.startswith(f"{package}.")]:
        del sys.modules[name]


class TestBuildRegistryPackage:
    async def test_default_names_modules_under_the_namespace_package(self, tmp_path):
        _create_restricted_project(tmp_path)
        registry = build_registry(tmp_path)
        package = register_directory(tmp_path)
        assert package == f"flowdash_ns.{registry['Analytics/chart'].namespace}"
        assert registry["Analytics/chart"].module_name == f"{package}.Analytics.chart"
        forget_directory(tmp_path)

    async def test_names_modules_under_package(self, package_project):
        package, project_dir = package_project
        registry = build_registry(project_dir, package=package)

        assert set(registry) == {"PkgSection/chart", "PkgSection/overview"}
        entry = registry["PkgSection/chart"]
        assert entry.module_name == f"{package}.PkgSection.chart"
        assert entry.section == "PkgSection"
        assert entry.name == "chart"

    async def test_load_shares_the_module_with_the_package(self, package_project):
        package, project_dir = package_project
        sys_path = list(sys.path)
        entry = build_registry(project_dir, package=package)["PkgSection/chart"]
        app = entry.load()

        module = importlib.import_module(f"{package}.PkgSection.chart")
        assert app is module.app
        assert "PkgSection.chart" not in sys.modules
        assert sys.path == sys_path

    async def test_live_app_maps_to_the_scanned_id(self, package_project):
        package, project_dir = package_project
        registry = build_registry(project_dir, package=package)
        module = importlib.import_module(f"{package}.PkgSection.chart")

        assert RegistryEntry.from_app(module.app).app_id in registry

    async def test_package_resolving_elsewhere_is_rejected(self, package_project):
        _, project_dir = package_project
        with pytest.raises(ValueError, match="not to the project directory"):
            build_registry(project_dir, package="json")

    async def test_unimportable_package_is_rejected(self, package_project):
        _, project_dir = package_project
        with pytest.raises(ValueError, match="not importable"):
            build_registry(project_dir, package="flowdash_no_such_package")

    async def test_app_threads_package_to_the_registry(self, package_project):
        package, project_dir = package_project
        app = FlowDashApp(project_dir=project_dir, package=package, store=MemoryAssetStore())
        assert app._registry["PkgSection/chart"].module_name == f"{package}.PkgSection.chart"

    async def test_build_routes_threads_package_to_the_registry(self, package_project):
        package, project_dir = package_project
        routes = FlowDashApp.build_routes(
            project_dir=project_dir, package=package, store=MemoryAssetStore()
        )
        assert routes["/"]()._is_route("/PkgSection/overview")

    async def test_serve_imports_project_init_as_the_package(self, package_project):
        package, project_dir = package_project
        init_mod = _load_project_init(project_dir, package)

        assert init_mod is importlib.import_module(package)
        assert isinstance(init_mod.store, MemoryAssetStore)

    def test_serve_invoke_uses_the_package(self, package_project, monkeypatch):
        package, project_dir = package_project
        with (project_dir / "__init__.py").open("a") as f:
            f.write("\ndef configure_layout(app):\n    pass\n")

        build_routes = FlowDashApp.build_routes
        route_kwargs = {}

        def record_build_routes(**kwargs):
            route_kwargs.update(kwargs)
            return build_routes(**kwargs)

        monkeypatch.setattr(FlowDashApp, "build_routes", record_build_routes)
        monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.chdir(project_dir.parent)

        parser = argparse.ArgumentParser()
        serve = Serve(parser)
        args = parser.parse_args([str(project_dir), "--package", package])
        sys_path = list(sys.path)
        serve.invoke(args)

        assert sys.path == sys_path
        assert route_kwargs["package"] == package
        assert route_kwargs["registry"]["PkgSection/chart"].module_name == (
            f"{package}.PkgSection.chart"
        )
        init_mod = importlib.import_module(package)
        assert route_kwargs["store"] is init_mod.store
        assert route_kwargs["configure_layout"] is init_mod.configure_layout

    def test_serve_builds_the_app_without_collecting_and_freezes_what_it_made(
        self, package_project, monkeypatch
    ):
        package, project_dir = package_project
        build_routes = FlowDashApp.build_routes
        seen = {}

        def record_build_routes(**kwargs):
            seen["building"] = gc.isenabled()
            return build_routes(**kwargs)

        def serving(self, args):
            seen["serving"] = gc.isenabled()
            seen["frozen"] = gc.get_freeze_count()

        monkeypatch.setattr(FlowDashApp, "build_routes", record_build_routes)
        monkeypatch.setattr(PanelServe, "invoke", serving)
        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.chdir(project_dir.parent)

        parser = argparse.ArgumentParser()
        Serve(parser).invoke(parser.parse_args([str(project_dir), "--package", package]))

        assert seen["building"] is False
        assert seen["serving"] is True
        assert seen["frozen"] > 0

    def test_serve_collects_again_when_the_project_fails_to_load(self, tmp_path, monkeypatch):
        monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
        parser = argparse.ArgumentParser()
        with pytest.raises(SystemExit):
            Serve(parser).invoke(parser.parse_args([str(tmp_path / "missing")]))
        assert gc.isenabled()
        assert gc.get_freeze_count() == 0

    def test_serve_leaves_collection_off_when_the_caller_disabled_it(self, tmp_path, monkeypatch):
        monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
        parser = argparse.ArgumentParser()
        gc.disable()
        try:
            with pytest.raises(SystemExit):
                Serve(parser).invoke(parser.parse_args([str(tmp_path / "missing")]))
            assert not gc.isenabled()
        finally:
            gc.enable()

    def test_serve_on_several_loops(self, package_project, monkeypatch):
        from panel.io.loops import validate_options

        package, project_dir = package_project
        served = []

        def invoke(self, args):
            validate_options(
                args.num_loops,
                server=args.server,
                num_procs=args.num_procs,
                ssl_certfile=args.ssl_certfile,
                unix_socket=args.unix_socket,
                reuse_sessions=args.reuse_sessions,
                autoreload=args.autoreload or args.dev,
            )
            served.append(args)

        monkeypatch.setattr(PanelServe, "invoke", invoke)
        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.chdir(project_dir.parent)

        parser = argparse.ArgumentParser()
        serve = Serve(parser)
        serve.invoke(
            parser.parse_args([str(project_dir), "--package", package, "--num-loops", "2"])
        )

        assert served[0].server == "tornado"


class TestFlowDashApp:
    async def test_creates_viewer_instance(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            db_path = tmp_path / "test.db"
            store = AssetStore(db_path)
            app = FlowDashApp(project_dir=tmp_path, store=store, title="Test App")
        finally:
            sys.path.remove(str(tmp_path))

        assert app.title == "Test App"
        assert app.home_dashboard is None
        assert len(app._component_entries) == 2 + len(BUILTIN_COMPONENTS)
        assert len(app._page_entries) == 2

    async def test_builtin_widgets_can_be_disabled(self, tmp_path):
        _create_restricted_project(tmp_path)
        app = FlowDashApp(
            project_dir=tmp_path,
            store=AssetStore(tmp_path / "widgets.db"),
            include_builtin_components=False,
        )
        assert len(app._component_entries) == 2

    async def test_editor_options_reach_editor(self, tmp_path):
        _create_restricted_project(tmp_path)

        def value_repr(value):
            return f"custom: {value}"

        extra = pn.ui.Button(label="Extra")
        app = FlowDashApp(
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            editor_options={
                "value_repr": value_repr,
                "breakpoints": [600],
                "toolbar_extra": [extra],
            },
        )

        assert app._editor.value_repr is value_repr
        assert app._editor.breakpoints == [600]
        assert app._editor.toolbar_extra == [app._comments_badge, app._share_button, extra]

    @pytest.mark.parametrize("key", ["components", "include_page_dialog", "store", "user"])
    async def test_editor_options_reject_app_owned_keys(self, tmp_path, key):
        _create_restricted_project(tmp_path)
        with pytest.raises(ValueError, match=f"editor_options may not set '{key}'"):
            FlowDashApp(
                project_dir=tmp_path,
                store=MemoryAssetStore(),
                editor_options={key: None},
            )

    async def test_editor_class_substitution(self, tmp_path):
        _create_restricted_project(tmp_path)

        class CustomFlowDash(FlowDash):
            pass

        app = FlowDashApp(
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            editor_class=CustomFlowDash,
            editor_options={"popup_trigger": "click"},
        )

        assert type(app._editor) is CustomFlowDash
        assert app._editor.popup_trigger == "click"
        assert len(app._component_entries) == 2 + len(BUILTIN_COMPONENTS)

    @pytest.mark.failures
    async def test_propagate_failures_reaches_the_editor(self, tmp_path):
        _create_restricted_project(tmp_path)
        store = AssetStore(tmp_path / "failures.db")

        assert FlowDashApp(project_dir=tmp_path, store=store)._editor.propagate_failures is False
        app = FlowDashApp(project_dir=tmp_path, store=store, propagate_failures=True)
        assert app._editor.propagate_failures is True
        assert app._editor.graph.propagate_failures is True

    @pytest.mark.parametrize("backend", [MemoryAssetStore, JSONFolderAssetStore])
    async def test_accepts_any_store_backend(self, tmp_path, backend):
        _create_restricted_project(tmp_path)
        store = backend() if backend is MemoryAssetStore else backend(tmp_path / "json")
        store.create_asset("local", "Sales")
        app = FlowDashApp(project_dir=tmp_path, store=store)

        assert app.store is store
        assert [d.title for d in app.store.list_accessible(app._identity)] == ["Sales"]

    async def test_home_dashboard_param_passthrough(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            store = AssetStore(tmp_path / "test.db")
            app = FlowDashApp(project_dir=tmp_path, store=store, home_dashboard="Sales")
        finally:
            sys.path.remove(str(tmp_path))

        assert app.home_dashboard == "Sales"

    async def test_build_routes(self, tmp_path):
        _create_restricted_project(tmp_path)
        sys.path.insert(0, str(tmp_path))
        try:
            db_path = tmp_path / "test.db"
            store = AssetStore(db_path)
            routes = FlowDashApp.build_routes(project_dir=tmp_path, store=store)
        finally:
            sys.path.remove(str(tmp_path))

        assert list(routes) == ["/"]
        app = routes["/"]()
        for path in ("/", "/components", "/asset/abc", "/admin/general", "/Analytics/page"):
            assert app._is_route(path), path
        assert not app._is_route("/nowhere")

    async def test_db_defaults_to_project_dir(self, tmp_path):
        _create_restricted_project(tmp_path)
        db_path = tmp_path / "assets.db"
        AssetStore(db_path)
        assert db_path.exists()


class TestResolveStore:
    def test_defaults_to_sqlite_in_project_dir(self, tmp_path):
        store, description = _resolve_store(None, tmp_path, None)
        assert isinstance(store, AssetStore)
        assert (tmp_path / "assets.db").exists()
        assert str(tmp_path / "assets.db") in description

    def test_db_path_overrides_the_default_location(self, tmp_path):
        db_path = tmp_path / "elsewhere.db"
        store, _ = _resolve_store(types.SimpleNamespace(), tmp_path, str(db_path))
        assert isinstance(store, AssetStore)
        assert db_path.exists()

    def test_project_store_is_used(self, tmp_path):
        mine = JSONFolderAssetStore(tmp_path / "dashboards")
        store, description = _resolve_store(types.SimpleNamespace(store=mine), tmp_path, None)
        assert store is mine
        assert "JSONFolderAssetStore" in description
        assert not (tmp_path / "assets.db").exists()

    def test_project_store_must_be_a_store(self, tmp_path, capsys):
        with pytest.raises(SystemExit):
            _resolve_store(types.SimpleNamespace(store="dashboards.db"), tmp_path, None)
        assert "must be a BaseAssetStore" in capsys.readouterr().err

    def test_db_path_conflicts_with_project_store(self, tmp_path, capsys):
        init_mod = types.SimpleNamespace(store=MemoryAssetStore())
        with pytest.raises(SystemExit):
            _resolve_store(init_mod, tmp_path, str(tmp_path / "x.db"))
        assert "--db-path conflicts" in capsys.readouterr().err


class TestCLI:
    def test_excludes_file_args(self):
        arg_names = {name for name, _ in Serve.args}
        assert "files" not in arg_names
        assert "--args" not in arg_names

    def test_has_flowdash_args(self):
        arg_names = {name for name, _ in Serve.args}
        for expected in ("directory", "--db-path", "--package", "--title", "--home-dashboard"):
            assert expected in arg_names, f"missing FlowDash arg: {expected}"

    def test_version(self):
        result = subprocess.run(
            [sys.executable, "-m", "panel_flowdash", "--version"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        version = result.stdout.strip()
        assert version != "unknown", "panel_flowdash has no package metadata"
        assert version == importlib.import_module("panel_flowdash").__version__

    def test_help(self):
        result = subprocess.run(
            [sys.executable, "-m", "panel_flowdash", "serve", "--help"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        # FlowDash specific
        assert "directory" in result.stdout
        assert "--db-path" in result.stdout
        assert "--port" in result.stdout
        # Panel specific (non exhaustive)
        assert "--dev" in result.stdout
        assert "--admin" in result.stdout
        assert "--profiler" in result.stdout
        assert "--num-threads" in result.stdout
        assert "--allow-websocket-origin" in result.stdout
        assert "--oauth-provider" in result.stdout

    def test_package_mismatch_fails_before_serving(self, tmp_path):
        _create_restricted_project(tmp_path)
        result = subprocess.run(
            [sys.executable, "-m", "panel_flowdash", "serve", str(tmp_path), "--package", "json"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 1
        assert "not to the project directory" in result.stderr

    def test_missing_directory(self):
        result = subprocess.run(
            [sys.executable, "-m", "panel_flowdash", "serve", "/nonexistent/path"],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0


class _CountingStore(MemoryAssetStore):
    def __init__(self):
        super().__init__()
        self.loads = 0

    def _load_any(self, asset_id):
        self.loads += 1
        return super()._load_any(asset_id)


class TestDashboardListings:
    @pytest.fixture
    async def app(self, tmp_path):
        _create_restricted_project(tmp_path)
        store = _CountingStore()
        for n in range(5):
            store.create_asset("someone", f"Dash {n}")
        app = FlowDashApp(project_dir=tmp_path, store=store)
        store.loads = 0
        return app

    async def test_menus_check_admin_rights_without_reloading_each_dashboard(self, app):
        items = app._get_dashboard_menu_items()
        app._build_menu_bar_items()
        app._build_launcher()

        assert len([item for item in items if item["label"].startswith("Dash")]) == 5
        assert app.store.loads == 0

    async def test_menus_follow_the_stores_admin_rule(self, app):
        app.store.can_administer_model = lambda identity, dashboard, admin_groups: False
        items = app._get_dashboard_menu_items()
        viewer_actions = list(app._dashboard_actions(False))
        for item in items:
            if item["label"].startswith("Dash"):
                assert item.get("actions", []) == viewer_actions
