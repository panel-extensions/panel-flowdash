import hashlib
import pathlib

import pytest

from panel_flowdash.ui.asset_browser import AssetBrowser

SOURCE = pathlib.Path(__file__).parents[1] / "src" / "panel_flowdash" / "ui" / "asset_browser.jsx"


@pytest.fixture
def browser():
    browser = AssetBrowser(items=[{"id": "a", "title": "A", "menu": []}])
    events = []
    browser.on_action(lambda asset_id, action: events.append(("action", asset_id, action)))
    browser.on_new(lambda new: events.append(("new", new)))
    return browser, events


def test_messages_reach_their_callbacks(browser):
    browser, events = browser

    browser._handle_msg({"type": "action", "id": "a", "action": "Rename"})
    browser._handle_msg({"type": "new", "new": "report"})

    assert events == [("action", "a", "Rename"), ("new", "report")]


def test_unknown_messages_are_ignored(browser):
    browser, events = browser

    browser._handle_msg({"type": "drag", "id": "a"})
    browser._handle_msg("open")

    assert events == []


def test_an_id_reaches_python_as_text(browser):
    browser, events = browser

    browser._handle_msg({"type": "action", "id": 3, "action": "Open"})

    assert events == [("action", "3", "Open")]


def test_it_stretches_and_has_no_margin_by_default():
    browser = AssetBrowser()

    assert browser.sizing_mode == "stretch_width"
    assert browser.margin == 0


def test_the_bundle_was_compiled_from_the_current_source():
    first = AssetBrowser._bundle.read_text(encoding="utf-8").partition("\n")[0]
    source = SOURCE.read_bytes().replace(b"\r\n", b"\n")

    assert first == f"// source {hashlib.sha256(source).hexdigest()[:16]}", (
        "Recompile with `python scripts/compile_components.py`"
    )


def test_the_bundle_leaves_react_and_material_ui_out():
    bundle = AssetBrowser._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 40_000
    assert "useSyncExternalStore" not in bundle
    assert 'from"react"' in bundle.replace(" ", "")
    # Material UI's own source, which the externals list keeps out.
    assert "createTheme" not in bundle
    assert "MuiButtonBase" not in bundle
