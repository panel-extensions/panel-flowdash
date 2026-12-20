"""A transform editor only re-runs its edge's transform while it is shown."""

import panel as pn

from panel_flowdash.ui.status_bar import select_on_canvas
from panel_flowdash.ui.text import escape_markdown
from tests._helpers.transform_editor_previews import (
    FRAME,
    _edges,
    checks as checks,
)


def _texts(view):
    return [str(t.object) for t in view._body.select(pn.ui.Typography)]


async def test_hidden_transform_editors_do_not_rerun_their_transform(checks):
    editor, source, edge_ids = _edges(3)
    for edge_id in edge_ids:
        select_on_canvas(editor._flow, edge_id=edge_id)
    select_on_canvas(editor._flow)
    assert len(editor._transform_editors) == 3

    checks.clear()
    for n in range(10):
        source.frame = FRAME.head(n % 3 + 1)
    assert checks == []


async def test_only_the_shown_transform_editor_follows_the_source(checks):
    editor, source, (first, second) = _edges(2)
    select_on_canvas(editor._flow, edge_id=first)
    select_on_canvas(editor._flow, edge_id=second)

    checks.clear()
    source.frame = FRAME.head(1)
    assert len(checks) == 1
    assert escape_markdown("In: 1 row, 2 columns") in _texts(editor._transform_editors[second])


async def test_a_hidden_editor_catches_up_once_shown_again(checks):
    editor, source, (edge_id,) = _edges(1)
    select_on_canvas(editor._flow, edge_id=edge_id)
    view = editor._transform_editors[edge_id]
    select_on_canvas(editor._flow)
    for n in (1, 2, 1):
        source.frame = FRAME.head(n)

    checks.clear()
    select_on_canvas(editor._flow, edge_id=edge_id)
    assert len(checks) == 1
    assert escape_markdown("In: 1 row, 2 columns") in _texts(view)


async def test_hiding_the_inspector_hides_the_transform_editor(checks):
    editor, source, (edge_id,) = _edges(1)
    select_on_canvas(editor._flow, edge_id=edge_id)
    editor._inspector.visible = False

    checks.clear()
    source.frame = FRAME.head(1)
    assert checks == []
