"""The simple dataflow example's selector drives its display once they are wired."""

import sys
from pathlib import Path

import panel as pn
import panel_material_ui as pmui
import pytest

from panel_flowdash import FlowDash, MemoryAssetStore

EXAMPLE = Path(__file__).parent.parent / "examples" / "simple_dataflow"


@pytest.fixture
def editor(monkeypatch):
    # FlowDash puts the project on sys.path and imports its sections as top-level packages.
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield FlowDash(str(EXAMPLE), store=MemoryAssetStore())
    for name in list(sys.modules):
        if name.split(".")[0] == "Components":
            del sys.modules[name]


def tile_view(editor, instance_id):
    index = [item["instance_id"] for item in editor._tile_items].index(instance_id)
    return editor._tile_objects[index]


def shown(editor, instance_id):
    return "\n".join(
        str(p.object) for p in tile_view(editor, instance_id).select(pn.pane.Markdown)
    )


def test_category_selector_drives_the_display(editor):
    selector = editor.add_component("Components/selector")
    display = editor.add_component("Components/display")

    assert editor.connect(selector, "category", display, "category") is True
    assert editor.graph.get_state(display).category == "Electronics"
    assert "Selected: Electronics" in shown(editor, display)

    (select,) = tile_view(editor, selector).select(pmui.Select)
    select.value = "Books"
    assert editor.graph.get_state(display).category == "Books"
    assert "Selected: Books" in shown(editor, display)
