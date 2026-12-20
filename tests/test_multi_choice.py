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


def _bare_multi_selects(path):
    """Return the lines where *path* builds one of Panel's multi-selects directly."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
        elif isinstance(node, ast.ClassDef):
            func = next((base for base in node.bases if isinstance(base, ast.Attribute)), None)
        else:
            continue
        if isinstance(func, ast.Attribute) and func.attr in _MULTI:
            owner = ast.unparse(func.value)
            if owner.startswith(("pn", "panel")):
                found.append(node.lineno)
    return found


@pytest.mark.parametrize(
    "path",
    [p for p in sorted(SRC.rglob("*.py")) if p.name != "multi_choice.py"],
    ids=lambda p: str(p.relative_to(SRC)),
)
def test_multi_selects_are_one_line_or_capped_chips(path):
    # Panel's own MultiChoice grows a row per chip; FlowDash builds its one-line or capped kinds.
    assert _bare_multi_selects(path) == []


def test_one_line_label_shows_the_first_pick_and_how_many_more():
    widget = OneLineMultiChoice(options=["Atlas", "Blue Ridge", "Cobalt"], placeholder="All")
    assert widget.chip is False
    assert widget.value_label == ""

    widget.value = ["Blue Ridge"]
    assert widget.value_label == ""

    widget.value = ["Cobalt", "Atlas", "Blue Ridge"]
    assert widget.value_label == "Cobalt +2"

    widget.value = []
    assert widget.value_label == ""


def test_one_line_label_uses_the_options_labels():
    widget = OneLineMultiChoice(options={"First quarter": 1, "Second quarter": 2}, value=[2, 1])
    assert widget.value_label == "Second quarter +1"
    assert one_line_label(OneLineMultiChoice(options=[], value=[])) == ""


def test_the_tile_widget_is_one_line():
    tile = MultiChoice(default_options=["a", "b", "c"])
    assert isinstance(tile._widget, OneLineMultiChoice)
    tile.value = ["a", "b"]
    assert tile._widget.value_label == "a +1"


def test_form_multi_selects_keep_capped_chips():
    widget = ChoiceMultiSelect(options=["a", "b"])
    assert isinstance(widget, ChipsMultiChoice)
    assert widget.chip is True
    assert stylesheet("multichoice-chips") in widget.stylesheets
