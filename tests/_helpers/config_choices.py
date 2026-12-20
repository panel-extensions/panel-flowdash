import asyncio
import time

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import Choices, port_types, register


@pytest.fixture
def port_types_restored(monkeypatch):
    """Let a test register port types without leaving them registered for other tests."""
    for name in ("_ALIASES", "_SUPERTYPES", "_COLUMN_READERS"):
        registered = getattr(port_types, name)
        copied = {k: set(v) if isinstance(v, set) else v for k, v in registered.items()}
        monkeypatch.setattr(port_types, name, copied)


@register(
    page=False, component=True, title="Frame", provides=[{"key": "rows", "type": "DataFrame"}]
)
class FrameSource(Viewer):
    wide = param.Boolean(default=False)

    @param.output(param.DataFrame)
    @param.depends("wide")
    def rows(self):
        frame = pd.DataFrame({"state": ["TX"], "year": [2020], "capacity": [1.5]})
        if self.wide:
            frame["when"] = pd.to_datetime(["2020-01-01"])
        return frame

    def __panel__(self):
        return "frame"


@register(
    page=False,
    component=True,
    title="Pick",
    config=["column", "columns", "label"],
)
class Pick(Viewer):
    rows = param.DataFrame(default=None, allow_None=True)
    column = param.String(default="", metadata={"flowdash": {"choices": "columns", "of": "rows"}})
    columns = param.List(
        default=[], item_type=str, metadata={"flowdash": {"choices": "columns", "of": "rows"}}
    )
    label = param.String(default="")

    def __panel__(self):
        return self.column


def table_choices(config, inputs):
    source = inputs.get("source")
    if source is None:
        return {}
    return {"table": sorted(source), "label": Choices(["Totals", "Counts"], restrict=False)}


@register(
    page=False,
    component=True,
    title="Table pick",
    config=["table", "label"],
    config_choices=table_choices,
    requires=[{"key": "source", "type": "Dict", "required": False}],
)
class TablePick(Viewer):
    source = param.Dict(default=None, allow_None=True)
    table = param.String(default="")
    label = param.String(default="")

    def __panel__(self):
        return self.table


@register(page=False, component=True, title="Tables", provides=[{"key": "source", "type": "Dict"}])
class Tables(Viewer):
    @param.output(param.Dict)
    def source(self):
        return {"turbines": 1, "population": 2}

    def __panel__(self):
        return "tables"


CALLS = []


def counted_choices(config, inputs):
    CALLS.append(inputs.get("rows"))
    time.sleep(0.1)
    return {"column": ["a"]}


@register(
    page=False, component=True, title="Counted", config=["column"], config_choices=counted_choices
)
class Counted(Viewer):
    rows = param.DataFrame(default=None, allow_None=True)
    column = param.String(default="")

    def __panel__(self):
        return self.column


def slow_choices(config, inputs):
    time.sleep(0.6)
    return {"label": ["Slow"]}


@register(
    page=False,
    component=True,
    title="Slow pick",
    config=["column", "label"],
    config_choices=slow_choices,
)
class SlowPick(Viewer):
    rows = param.DataFrame(default=None, allow_None=True)
    column = param.String(default="", metadata={"flowdash": {"choices": "columns", "of": "rows"}})
    label = param.String(default="")

    def __panel__(self):
        return self.column


COMPONENTS = {
    "Demo/slow_pick": SlowPick,
    "Demo/counted": Counted,
    "Demo/frame": FrameSource,
    "Demo/pick": Pick,
    "Demo/table_pick": TablePick,
    "Demo/tables": Tables,
}


async def _settle(seconds=0.3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        await asyncio.sleep(0.01)
