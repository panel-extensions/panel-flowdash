import hashlib
import pathlib

import panel as pn
import param

from panel_flowdash.ui.tile import Tile
from panel_flowdash.ui.warning_note import WarningNote

SOURCE = pathlib.Path(__file__).parents[1] / "src" / "panel_flowdash" / "ui" / "tile.jsx"


def _tile(**params):
    calls = []
    tile = Tile(
        pn.pane.Markdown("view"),
        title="Fleet",
        label="Fleet",
        on_inspect=lambda: calls.append("inspect"),
        on_show_in_editor=lambda: calls.append("editor"),
        on_how_made=lambda: calls.append("how_made"),
        on_node_action=lambda key: calls.append(f"node:{key}"),
        **params,
    )
    return tile, calls


def test_messages_from_the_browser_reach_their_callbacks():
    tile, calls = _tile()
    tile.set_actions(
        inspect=True,
        show_in_editor=True,
        how_made=True,
        node_actions=[("test.save", "Save", None)],
    )

    tile._handle_msg({"type": "inspect"})
    for action in ("editor", "how_made", "node:test.save"):
        tile._handle_msg({"type": "menu", "action": action})
    tile._handle_msg("not a dict")
    tile._handle_msg({"type": "unknown"})

    assert calls == ["inspect", "editor", "how_made", "node:test.save"]


def test_messages_for_actions_the_tile_does_not_offer_are_dropped():
    tile, calls = _tile()
    tile.set_actions(inspect=False, show_in_editor=False)

    tile._handle_msg({"type": "inspect"})
    for action in ("editor", "how_made", "node:test.save", None):
        tile._handle_msg({"type": "menu", "action": action})
    tile.set_actions(inspect=True, show_in_editor=True)
    tile.set_chrome(False)
    tile._handle_msg({"type": "inspect"})
    tile._handle_msg({"type": "menu", "action": "editor"})
    tile._handle_msg({"type": "expand"})

    assert calls == []
    assert not tile.expanded


def test_a_reactive_title_follows_its_expression():
    class Config(param.Parameterized):
        title = param.String(default="One")

    config = Config()
    tile = Tile(pn.pane.Markdown("view"), title=config.param.title.rx(), label="x")

    assert tile.title == "One"
    config.title = "Two"
    assert tile.title == "Two"


def test_a_bound_function_title_follows_its_dependencies():
    class Config(param.Parameterized):
        title = param.String(default="One")

    config = Config()
    tile = Tile(
        pn.pane.Markdown("view"), title=param.bind(str.upper, config.param.title), label="x"
    )

    assert tile.title == "ONE"
    config.title = "Two"
    assert tile.title == "TWO"


def test_the_chrome_is_data_and_only_the_view_and_a_warning_are_models():
    tile, _ = _tile()
    tile.set_style(framed=True, titled=True)
    tile.set_status("failed")
    tile.set_stale("draft")
    tile.set_filters([("f", "State")], hint="Not filtered by Year")
    tile.set_actions(inspect=True, show_in_editor=True, how_made=True)

    assert [n["kind"] for n in tile.notes] == ["filter", "hint"]
    assert (tile.status_color, tile.status_label, tile.stale) == ("error", "Failed", "Not run")
    assert [item["action"] for item in tile.menu] == ["editor", "how_made"]
    assert tile.warning is None and tile.dialog is None

    warning = type(
        "W", (), {"label": "First 10 rows", "detail": "Cut", "icon": None, "kind": "limit"}
    )
    tile.set_provenance(None, warning())

    assert isinstance(tile.warning, WarningNote)
    assert [n["kind"] for n in tile.notes] == ["warning", "filter", "hint"]
    assert "flowdash-tile-noted" in tile.css_classes
    assert tile.styles["--fd-tile-notes-width"].startswith("calc(")


def test_the_bundle_was_compiled_from_the_current_source():
    first = Tile._bundle.read_text(encoding="utf-8").partition("\n")[0]

    assert first == f"// source {hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]}", (
        "Recompile with `python scripts/compile_components.py`"
    )


def test_the_bundle_leaves_react_and_material_ui_out():
    bundle = Tile._bundle.read_text(encoding="utf-8")

    assert len(bundle) < 20_000
    assert "useSyncExternalStore" not in bundle
