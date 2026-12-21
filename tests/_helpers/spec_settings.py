import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import SpecSetting, register
from panel_flowdash.spec_settings import problems


def _mark_type(spec):
    mark = spec.get("mark")
    return mark.get("type") if isinstance(mark, dict) else mark


def _set_mark_type(spec, value):
    if isinstance(spec.get("mark"), dict):
        spec["mark"]["type"] = value
    else:
        spec["mark"] = value


SETTINGS = [
    SpecSetting(
        "mark.type",
        label="Mark",
        widget="radio",
        options={"Bar": "bar", "Line": "line", "Point": "point"},
        group="Chart",
        get=_mark_type,
        set=_set_mark_type,
        covers=("mark",),
    ),
    SpecSetting("encoding.x.field", label="X", widget="select", choices="columns", of="data"),
    SpecSetting("encoding.y.field", label="Y", widget="select", choices="columns", of="data"),
    SpecSetting(
        "encoding.x.type",
        label="X type",
        widget="select",
        options=["nominal", "ordinal", "quantitative", "temporal"],
    ),
    SpecSetting(
        "encoding.y.type",
        label="Y type",
        widget="select",
        options=["nominal", "ordinal", "quantitative", "temporal"],
    ),
    SpecSetting("title", label="Title", group="Labels"),
    SpecSetting("encoding.x.title", label="X title", group="Labels"),
    SpecSetting("encoding.y.title", label="Y title", group="Labels"),
    SpecSetting("width", label="Width", widget="integer", group="Size"),
]


SPEC_META = {"flowdash": {"widget": "spec", "settings": SETTINGS}}


SPEC = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "year", "type": "ordinal", "axis": {"labelAngle": -45}},
        "y": {"field": "capacity", "type": "quantitative"},
    },
    "transform": [{"filter": "datum.year >= 2000"}],
}


def check(config, inputs):
    return problems(config["spec"], SETTINGS)


@register(page=False, component=True, title="Chart", config=["spec"], check_config=check)
class Chart(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    spec = param.Dict(default=SPEC, metadata=SPEC_META)

    def __panel__(self):
        return pn.ui.JSON(self.param.spec)


@register(page=False, component=True, title="Plain chart", config=["spec"])
class PlainChart(Viewer):
    spec = param.Dict(default=SPEC, metadata=SPEC_META)

    def __panel__(self):
        return pn.ui.JSON(self.param.spec)


@register(page=False, component=True, title="JSON", config=["spec"])
class JSONOnly(Viewer):
    spec = param.Dict(default={"a": 1}, metadata={"flowdash": {"widget": "spec"}})

    def __panel__(self):
        return pn.ui.JSON(self.param.spec)


@register(
    page=False, component=True, title="Frame", provides=[{"key": "data", "type": "DataFrame"}]
)
class Frame(Viewer):
    data = param.DataFrame(default=pd.DataFrame({"year": [2000], "capacity": [1.5]}))

    def __panel__(self):
        return pn.ui.Str("frame")


@register(page=False, component=True, title="Query chart", config=["sql", "spec", "limit"])
class QueryChart(Viewer):
    sql = param.String(
        default="SELECT 1", metadata={"flowdash": {"widget": "code", "language": "sql"}}
    )
    spec = param.Dict(default=SPEC, metadata=SPEC_META)
    limit = param.Integer(default=10)

    def __panel__(self):
        return pn.ui.JSON(self.param.spec)


COMPONENTS = {
    "D/chart": Chart,
    "D/plain": PlainChart,
    "D/json": JSONOnly,
    "D/frame": Frame,
    "D/both": QueryChart,
}
