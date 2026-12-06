"""The Add to picker's and the gallery's bundles are current and hold none of React or MUI."""

import hashlib
import pathlib
import sys

import pytest

from panel_flowdash.ui.add_to_menu import AddToPicker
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
