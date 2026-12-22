import numpy as np
import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.node_card import NodeCard


@register(page=False, component=True, title="Turbines", config=["size"])
class Turbines(Viewer):
    """A source publishing a table."""

    size = param.Integer(default=5)

    @param.output(param.DataFrame)
    @param.depends("size")
    def rows(self):
        return pd.DataFrame(
            {
                "state": ["TX", "IA", "OK", "KS", "IL", "CA"][: self.size],
                "capacity": [1.5, 2.3, 2.0, 3.1, 1.8, 2.7][: self.size],
                "year": [2001, 2008, 2012, 2015, 2019, 2021][: self.size],
                "model": ["GE", "Vestas", "Siemens", "GE", "Nordex", "Vestas"][: self.size],
            }
        )

    def __panel__(self):
        return "turbines"


@register(page=False, component=True, title="Filter")
class Filter(Viewer):
    """A transform keeping the rows above a capacity."""

    rows = param.DataFrame(default=None, allow_None=True)
    minimum = param.Number(default=0)

    @param.output(param.DataFrame)
    @param.depends("rows", "minimum")
    def kept(self):
        if self.rows is None:
            return None
        return self.rows[self.rows["capacity"] >= self.minimum]

    def __panel__(self):
        return "filter"


@register(page=False, component=True, title="Trend")
class Trend(Viewer):
    """A transform publishing a list of numbers."""

    rows = param.DataFrame(default=None, allow_None=True)

    @param.output(param.List)
    @param.depends("rows")
    def capacity(self):
        if self.rows is None:
            return None
        return [float(v) for v in np.sin(np.linspace(0, 6, 60)) * 2 + len(self.rows)]

    def __panel__(self):
        return "trend"


@register(page=False, component=True, title="States")
class States(Viewer):
    """A transform publishing a list of strings."""

    rows = param.DataFrame(default=None, allow_None=True)

    @param.output(param.List)
    @param.depends("rows")
    def states(self):
        return None if self.rows is None else list(self.rows["state"])

    def __panel__(self):
        return "states"


@register(page=False, component=True, title="Stats")
class Stats(Viewer):
    """A transform publishing a dict."""

    rows = param.DataFrame(default=None, allow_None=True)

    @param.output(param.Dict)
    @param.depends("rows")
    def stats(self):
        if self.rows is None:
            return None
        return {
            "count": len(self.rows),
            "mean": float(self.rows["capacity"].mean()),
            "states": list(self.rows["state"]),
            "first": int(self.rows["year"].min()),
        }

    def __panel__(self):
        return "stats"


@register(page=False, component=True, title="Table", default_size={"height": 300})
class Table(Viewer):
    """A view of one required table."""

    rows = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )

    def __panel__(self):
        return "table"


@register(page=False, component=True, title="Inverse")
class Inverse(Viewer):
    """A transform that fails for zero."""

    value = param.Number(default=0)

    @param.output(param.Number)
    @param.depends("value")
    def inverse(self):
        return 1 / self.value

    def __panel__(self):
        return "inverse"


@register(page=False, component=True, title="Note", config=["text"])
class Note(Viewer):
    """A component previewing its own text through the hook."""

    text = param.String(default="Capacity *grew* 12% <b>this</b> year.")

    def __flowdash_preview__(self):
        return self.text

    def __panel__(self):
        return pn.ui.Markdown(self.param.text)


@register(page=False, component=True, title="Raising", config=["text"])
class Raising(Viewer):
    """A component whose preview hook raises."""

    text = param.String(default="")

    @param.output(param.String)
    @param.depends("text")
    def echo(self):
        return self.text or "fallback"

    def __flowdash_preview__(self):
        raise RuntimeError("no preview")

    def __panel__(self):
        return "raising"


DEMO = {
    "Demo/turbines": Turbines,
    "Demo/filter": Filter,
    "Demo/trend": Trend,
    "Demo/states": States,
    "Demo/stats": Stats,
    "Demo/table": Table,
    "Demo/inverse": Inverse,
    "Demo/note": Note,
    "Demo/raising": Raising,
}


def demo_editor(**params) -> tuple[FlowDash, dict[str, str]]:
    """Place one component of each kind of preview, a failed one and a waiting one."""
    params.setdefault("node_previews", True)
    editor = FlowDash(DEMO, notifications=False, propagate_failures=True, **params)
    ids = {
        "turbines": editor.add_component("Demo/turbines", position=(0, 0)),
        "slider": editor.add_component(
            "Widgets/Slider",
            config={"default_start": 0, "default_end": 3, "step": 0.1, "default_value": 1.5},
            position=(0, 240),
        ),
        "filter": editor.add_component("Demo/filter", position=(320, 0)),
        "trend": editor.add_component("Demo/trend", position=(640, -150)),
        "states": editor.add_component("Demo/states", position=(640, 0)),
        "stats": editor.add_component("Demo/stats", position=(640, 130)),
        "table": editor.add_component("Demo/table", position=(960, 0)),
        "waiting": editor.add_component("Demo/table", position=(960, 200)),
        "zero": editor.add_component(
            "Widgets/Slider",
            config={"default_start": 0, "default_end": 1, "default_value": 1},
            position=(320, 330),
        ),
        "inverse": editor.add_component("Demo/inverse", position=(640, 330)),
        "note": editor.add_component("Demo/note", position=(960, 330)),
    }
    editor.connect(ids["turbines"], "rows", ids["filter"], "rows")
    editor.connect(ids["slider"], "selected", ids["filter"], "minimum")
    for name in ("trend", "states", "stats", "table"):
        editor.connect(ids["filter"], "kept", ids[name], "rows")
    editor.connect(ids["zero"], "selected", ids["inverse"], "value")
    editor._component_instances[ids["zero"]].value = 0
    return editor, ids


def card(editor, instance_id) -> NodeCard:
    return next(n["view"] for n in editor._flow.nodes if n["id"] == instance_id)
