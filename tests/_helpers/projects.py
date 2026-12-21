import argparse
import sys
import textwrap
import uuid
from contextlib import contextmanager

import panel as pn
import pytest
from panel.command.serve import Serve as PanelServe
from panel.layout import Panel  # Layout base class, not exposed by panel.ui.

import panel_flowdash.command.serve as serve_module
from panel_flowdash.app import FlowDashApp
from panel_flowdash.command.serve import Serve


def _create_project(tmp_path):
    section = tmp_path / "Analytics"
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "selector.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, provides=['company'])\n"
        "def app(config):\n"
        "    return 'selector'\n"
    )
    (section / "chart.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True, requires=['company'])\n"
        "def app(config):\n"
        "    return 'chart'\n"
    )
    (section / "page.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Overview')\n"
        "def app():\n"
        "    return 'page content'\n"
    )


@contextmanager
def project_package(tmp_path):
    """Write `_create_project` as a uniquely named package and put it on ``sys.path``.

    Yields ``(project_dir, package)`` for ``FlowDashApp(project_dir=..., package=...)``.
    Other tests import their own projects as a top-level ``Analytics``, leave
    those modules cached against their directories, or delete them from
    ``sys.modules``; a unique package name is unaffected by any of that. The
    component ids stay ``Analytics/selector`` and so on.
    """
    package = f"flowdash_project_{uuid.uuid4().hex}"
    root = tmp_path / "src"
    project_dir = root / package
    project_dir.mkdir(parents=True)
    (project_dir / "__init__.py").write_text("")
    _create_project(project_dir)
    sys.path.insert(0, str(root))
    try:
        yield project_dir, package
    finally:
        sys.path.remove(str(root))
        for name in [m for m in sys.modules if m == package or m.startswith(f"{package}.")]:
            del sys.modules[name]


def _shows_progress(app):
    return any(
        "flowdash-loading" in obj.css_classes
        for main in app._page.main
        if isinstance(main, Panel)
        for obj in main.select(Panel)
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A served project directory with a single component, and no ``__init__.py`` yet."""
    section = tmp_path / "CfgSection"
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "cfg_chart.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=False, component=True)\n"
        "def app(config):\n"
        "    return 'chart'\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
    yield tmp_path
    for name in [m for m in sys.modules if m == "CfgSection" or m.startswith("CfgSection.")]:
        del sys.modules[name]


def _serve(project_dir, monkeypatch, *cli_args):
    """Run ``flowdash serve`` up to starting the server and return what it built."""
    calls = {}
    build_routes = FlowDashApp.build_routes

    def record_build_routes(**kwargs):
        calls["routes"] = kwargs
        calls["built"] = build_routes(**kwargs)
        return calls["built"]

    def record_build_applications(routes, title, location):
        calls["title"] = title
        return {}

    monkeypatch.setattr(FlowDashApp, "build_routes", record_build_routes)
    monkeypatch.setattr(serve_module, "build_applications", record_build_applications)
    parser = argparse.ArgumentParser()
    serve = Serve(parser)
    serve.invoke(parser.parse_args([str(project_dir), *cli_args]))
    calls["serve"] = serve
    return calls


def _write_init(project_dir, source):
    (project_dir / "__init__.py").write_text(textwrap.dedent(source))
