"""The Add to picker's and the gallery's bundles are current and hold none of React or MUI."""

import hashlib
import pathlib
import sys
from types import SimpleNamespace

import pytest
from panel.io.state import state
from panel_material_ui.base import MaterialUIComponent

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


class _Doc:
    def __init__(self, server=True):
        self.session_context = SimpleNamespace(server_context=object() if server else None)


@pytest.mark.parametrize(
    ("shared", "base", "expected"),
    [
        ("./static/extensions/x/bundle.js?v", "/", "/static/extensions/x/bundle.js?v"),
        ("../../static/extensions/x/bundle.js", "/", "/static/extensions/x/bundle.js"),
        ("static/extensions/x/bundle.js", "/dash/", "/dash/static/extensions/x/bundle.js"),
        ("https://cdn.example/x/bundle.js", "/", "https://cdn.example/x/bundle.js"),
    ],
)
def test_the_shared_bundle_is_anchored_at_the_server_root(monkeypatch, shared, base, expected):
    # Relative to the page, the shims would resolve against whatever path the
    # browser shows when the component first renders, e.g. /asset/<id> while
    # the server already routes to /components.
    monkeypatch.setattr(
        MaterialUIComponent, "_shared_bundle_url", classmethod(lambda cls, doc, comm: shared)
    )
    monkeypatch.setattr(type(state), "base_url", property(lambda self: base))

    assert CompiledComponent._shared_bundle_url(_Doc(), None) == expected


def test_outside_a_server_session_the_shared_bundle_url_is_left_alone(monkeypatch):
    monkeypatch.setattr(
        MaterialUIComponent, "_shared_bundle_url", classmethod(lambda cls, doc, comm: "./x.js")
    )

    assert CompiledComponent._shared_bundle_url(_Doc(server=False), None) == "./x.js"
    assert CompiledComponent._shared_bundle_url(None, None) == "./x.js"
