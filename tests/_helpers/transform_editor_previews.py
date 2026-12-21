import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register, transform_editor as transform_editor_module
from panel_flowdash.editor import FlowDash

FRAME = pd.DataFrame({"state": ["TX", "CA", "IA"], "t_cap": [1500, 3000, 2500]})


@register(
    page=False,
    component=True,
    title="Rows",
    provides=[{"key": "rows", "type": "DataFrame"}],
)
class Rows(Viewer):
    frame = param.DataFrame(default=FRAME)

    @param.output(param.DataFrame)
    @param.depends("frame")
    def rows(self):
        return self.frame

    def __panel__(self):
        return "rows"


@register(page=False, component=True, title="Table")
class Table(Viewer):
    rows = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return "table"


@pytest.fixture
def checks(monkeypatch):
    calls = []
    original = transform_editor_module.check_steps

    def counting(steps, value):
        calls.append(value)
        return original(steps, value)

    monkeypatch.setattr(transform_editor_module, "check_steps", counting)
    return calls


def _edges(count):
    editor = FlowDash(
        {"T/rows": Rows, "T/table": Table}, notifications=False, include_builtin_components=False
    )
    src = editor.add_component("T/rows")
    for _ in range(count):
        dst = editor.add_component("T/table")
        assert editor.connect(src, "rows", dst, "rows", [{"op": "head", "n": 2}]) is True
    return editor, editor._component_instances[src], list(editor._edge_id_map)
