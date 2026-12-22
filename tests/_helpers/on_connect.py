from typing import ClassVar

import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register


@register(page=False, component=True, provides=[{"key": "table", "type": "str"}])
class Source(Viewer):
    table = param.String(default="orders")

    def __panel__(self):
        return self.table


def table_presets(context):
    return [{"title": "turbines table", "config": {"ref": "turbines"}}]


@register(page=False, component=True, config=["ref", "rows"], palette_presets=table_presets)
class Table(Viewer):
    """Reads a source by ``ref``, unless one is connected, as a Lumen table does."""

    source = param.String(default=None, allow_None=True)
    ref = param.String(default="")
    rows = param.Integer(default=10)

    calls: ClassVar[list] = []
    answer = None

    def on_connect(self, port, upstream):
        Table.calls.append((port, upstream))
        if Table.answer is not None:
            return Table.answer()
        if port == "source" and self.ref:
            return {"ref": ""}
        return None

    def __panel__(self):
        return self.source or self.ref


@register(page=False, component=True, provides=[{"key": "frame", "type": "DataFrame"}])
class Frame(Viewer):
    @param.output(param.DataFrame)
    def frame(self):
        return pd.DataFrame({"capacity": [1.5, 2.0]})

    def __panel__(self):
        return "frame"


@register(page=False, component=True, config=["label"])
class Total(Viewer):
    """A number input that a table only reaches through transform steps."""

    value = param.Number(default=None, allow_None=True)
    label = param.String(default="")

    calls: ClassVar[list] = []

    def on_connect(self, port, upstream):
        Total.calls.append((port, upstream.port))
        return {"label": ""}

    def __panel__(self):
        return self.label


COMPONENTS = {"T/source": Source, "T/table": Table, "T/frame": Frame, "T/total": Total}
