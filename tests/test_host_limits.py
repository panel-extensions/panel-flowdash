"""Sizing limits and FlexBox alignment survive Material (``pn.ui``) layouts.

Panel's ESM components, which every ``pn.ui`` component is, write ``styles``
inline on their host and clear the inline min/max sizes whenever a sizing
parameter changes, so limits must go in a ``:host`` stylesheet
(``host_limits``). Material layouts also give each child an ``align-self``
that overrides a FlexBox's ``align_items`` unless the box uses
``aligned_children``.
"""

import ast
from pathlib import Path

import pytest

from panel_flowdash.ui.tokens import HOST_LIMITS, aligned_children, host_limits

SRC = Path(__file__).parents[1] / "src" / "panel_flowdash"
_LIMIT_KEYS = {name.replace("_", "-") for name in HOST_LIMITS}
_UNALIGNED = {"flex-start", "start"}


def _modules():
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC), ast.parse(path.read_text(encoding="utf-8"))


def test_size_limits_are_never_given_as_styles():
    found = []
    for path, tree in _modules():
        for node in ast.walk(tree):
            keys = []
            if isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                keys = [node.slice.value]
            if any(key in _LIMIT_KEYS for key in keys):
                found.append(f"{path}:{node.lineno}")
    assert not found, (
        "Use stylesheets=[host_limits(...)] for min/max sizes; pn.ui components drop them "
        "from styles when their size changes:\n" + "\n".join(found)
    )


def test_flexboxes_that_align_their_items_use_aligned_children():
    found = []
    for path, tree in _modules():
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "pn.ui.FlexBox"):
                continue
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            align = kwargs.get("align_items")
            if align is None or (isinstance(align, ast.Constant) and align.value in _UNALIGNED):
                continue
            sx = kwargs.get("sx")
            if not (isinstance(sx, ast.Call) and ast.unparse(sx.func) == "aligned_children"):
                found.append(f"{path}:{node.lineno}")
    assert not found, "Pass sx=aligned_children(...) with align_items:\n" + "\n".join(found)


@pytest.mark.parametrize(
    ("limits", "css"),
    [
        ({"min_width": 0}, ":host { min-width: 0 !important; }"),
        ({"max_height": 120}, ":host { max-height: 120px !important; }"),
        (
            {"min_width": "10%", "max_width": "max(320px, 50vw)"},
            ":host { min-width: 10% !important; max-width: max(320px, 50vw) !important; }",
        ),
    ],
)
def test_host_limits_pins_each_limit(limits, css):
    assert host_limits(**limits) == css


def test_host_limits_refuses_other_properties():
    with pytest.raises(ValueError, match="width"):
        host_limits(width=10)


def test_aligned_children_keeps_the_callers_sx():
    sx = aligned_children({"gap": "8px"})
    assert sx == {"& > * > *": {"alignSelf": "auto !important"}, "gap": "8px"}
