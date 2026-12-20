"""Tests that FlowDash's multi-selects keep the height of the single-value fields beside them."""

import ast
import pathlib

import pytest

from panel_flowdash.ui.choice_widgets import ChoiceMultiSelect
from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.multi_choice import ChipsMultiChoice, OneLineMultiChoice, one_line_label
from panel_flowdash.widgets import MultiChoice

SRC = pathlib.Path(__file__).parents[1] / "src" / "panel_flowdash"
_MULTI = {"MultiChoice", "MultiSelect", "CrossSelector"}


def _is_panel(module):
    return module is not None and module.split(".")[0] == "panel"


def _bare_multi_selects(path):
    """Return the lines where *path* builds, or subclasses, one of Panel's multi-selects directly."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and _is_panel(node.module)
        for alias in node.names
        if alias.name in _MULTI
    }
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            targets = [node.func]
        elif isinstance(node, ast.ClassDef):
            targets = node.bases
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in imported:
                found.append(node.lineno)
            elif (
                isinstance(target, ast.Attribute)
                and target.attr in _MULTI
                and ast.unparse(target.value).split(".")[0] in {"pn", "panel"}
            ):
                found.append(node.lineno)
    return found


def test_multi_selects_are_one_line_or_capped_chips():
    # Panel's own MultiChoice grows a row per chip; FlowDash builds its one-line or capped kinds.
    offenders = [
        f"{path.relative_to(SRC)}:{line}"
        for path in sorted(SRC.rglob("*.py"))
        if path.name != "multi_choice.py"
        for line in _bare_multi_selects(path)
    ]
    assert offenders == []


@pytest.mark.parametrize(
    "source",
    [
        "import panel as pn\nx = pn.ui.MultiChoice()",
        "import panel\nx = panel.widgets.MultiSelect()",
        "from panel.ui import MultiChoice\nx = MultiChoice()",
        "from panel.ui import MultiChoice as MC\nclass A(MC): pass",
        "import panel as pn\nclass A(Mixin, pn.ui.CrossSelector): pass",
    ],
)
def test_the_guard_finds_direct_multi_selects(source, tmp_path):
    path = tmp_path / "mod.py"
    path.write_text(source)
    assert _bare_multi_selects(path)


def test_one_line_label_shows_the_first_pick_and_how_many_more():
    widget = OneLineMultiChoice(options=["Atlas", "Blue Ridge", "Cobalt"], placeholder="All")
    assert widget.chip is False
    assert widget.value_label == ""

    widget.value = ["Blue Ridge"]
    assert widget.value_label == ""

    widget.value = ["Cobalt", "Atlas", "Blue Ridge"]
    assert widget.value_label == "3 selected: Cobalt"

    widget.value = []
    assert widget.value_label == ""


def test_one_line_label_uses_the_options_labels():
    widget = OneLineMultiChoice(options={"First quarter": 1, "Second quarter": 2}, value=[2, 1])
    assert widget.value_label == "2 selected: Second quarter"
    assert one_line_label(OneLineMultiChoice(options=[], value=[])) == ""


def test_the_tile_widget_is_one_line():
    tile = MultiChoice(default_options=["a", "b", "c"])
    assert isinstance(tile._widget, OneLineMultiChoice)
    tile.value = ["a", "b"]
    assert tile._widget.value_label == "2 selected: a"


def test_form_multi_selects_keep_capped_chips():
    widget = ChoiceMultiSelect(options=["a", "b"])
    assert isinstance(widget, ChipsMultiChoice)
    assert widget.chip is True
    assert stylesheet("multichoice-chips") in widget.stylesheets
