"""The Add to picker's and the gallery's bundles are current and hold none of React or MUI."""

import hashlib
import pathlib
import socket
import sys
from types import SimpleNamespace

import panel as pn
import pytest
from panel_material_ui.base import MaterialUIComponent
from tornado.httpclient import AsyncHTTPClient

from panel_flowdash.ui.add_to_menu import AddToPicker
from panel_flowdash.ui.compiled import CompiledComponent
from panel_flowdash.ui.gallery import GalleryBrowser

COMPONENTS = [AddToPicker, GalleryBrowser]


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_the_bundle_was_compiled_from_the_current_source(cls):
    source = pathlib.Path(sys.modules[cls.__module__].__file__).parent / cls._esm
    first = cls._bundle.read_text(encoding="utf-8").partition("\n")[0]
    digest = hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]

    assert first == f"// source {digest}", "Recompile with `python scripts/compile_components.py`"


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_the_bundle_leaves_react_and_material_ui_out(cls):
    bundle = cls._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 30_000
    assert "useSyncExternalStore" not in bundle
    assert 'from"react"' in bundle.replace(" ", "")
    assert "createTheme" not in bundle
    assert "MuiButtonBase" not in bundle


def test_every_compiled_component_anchors_its_import_map_the_same_way():
    # The page keeps the first import map it is given for the shared bundle,
    # so one component resolving it against the page breaks every other one.
    root = pathlib.Path(__file__).parents[1] / "scripts"
    sys.path.insert(0, str(root))
    try:
        import compile_components
    finally:
        sys.path.remove(str(root))

    assert all(issubclass(cls, CompiledComponent) for cls in compile_components.COMPONENTS)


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
    ],
    ids=["plain", "prefix", "root_path", "prefix_and_root_path"],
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
        urls.append(CompiledComponent._shared_bundle_url(pn.state.curdoc, None))
        return pn.pane.Markdown("x")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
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
        response = await AsyncHTTPClient().fetch(f"http://127.0.0.1:{port}{request_path}")
    finally:
        server.stop()

    assert response.code == 200
    assert len(urls) == 1 and urls[0].startswith(expected), urls


def test_outside_a_server_session_the_shared_bundle_url_is_left_alone(monkeypatch):
    monkeypatch.setattr(
        MaterialUIComponent, "_shared_bundle_url", classmethod(lambda cls, doc, comm: "./x.js")
    )

    assert CompiledComponent._shared_bundle_url(_Doc(server=False), None) == "./x.js"
    assert CompiledComponent._shared_bundle_url(None, None) == "./x.js"
