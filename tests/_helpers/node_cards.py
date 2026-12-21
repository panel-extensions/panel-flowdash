import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.ui.node_card import NodeCard


class Measured(Viewer):
    """Reports where its number comes from."""

    label = param.String(default="Metric: capacity")

    kind = param.String(default="metric")

    icon = param.String(default=None, allow_None=True)

    level = param.String(default=None, allow_None=True)

    @param.output(param.Number)
    def value(self):
        return 1.0

    def __flowdash_provenance__(self):
        if not self.label:
            return None
        return {
            "label": self.label,
            "detail": "Installed capacity",
            "kind": self.kind,
            "icon": self.icon,
            "level": self.level,
        }

    def __panel__(self):
        return "measured"


class _LazyPipeline:
    """Opaque lazy pipeline stand-in whose str() is a Python repr."""

    def __repr__(self):
        return "<Pipeline turbines_by_year>"


@register(page=False, component=True, title="Lumen SQL", icon="code")
class MultiOutputSQL(Viewer):
    source = param.Parameter(default=None, metadata={"flowdash": {"required": True}})

    @param.output(param.Parameter)
    @param.depends("source")
    def pipeline(self):
        return _LazyPipeline()

    @param.output(param.DataFrame)
    @param.depends("source")
    def data(self):
        return pd.DataFrame(
            {
                "p_year": [2014, 2015, 2016, 2017, 2018],
                "turbines": [2470, 3712, 3820, 3302, 3511],
                "capacity_mw": [4854, 8598, 8203, 7017, 7588],
                "extra": ["a", "b", "c", "d", "e"],
            }
        )

    def __panel__(self):
        return "sql"


@register(page=False, component=True, title="Output Aware Hook", icon="code")
class OutputAwareHook(Viewer):
    @param.output(param.Parameter)
    def pipeline(self):
        return _LazyPipeline()

    @param.output(param.DataFrame)
    def data(self):
        return pd.DataFrame({"a": [1, 2]})

    def __flowdash_preview__(self, output=None):
        if output == "pipeline":
            return "Lazy SQL query on turbines"
        return pd.DataFrame({"year": [2020, 2021], "mw": [100, 200]})

    def __panel__(self):
        return "hook"


@register(page=False, component=True, title="Join State", icon="merge")
class ManyOptionalInputs(Viewer):
    turbines = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )
    population = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )
    opt_a = param.String(default=None, allow_None=True)
    opt_b = param.List(default=None, allow_None=True)
    opt_c = param.Number(default=None, allow_None=True)

    @param.output(param.DataFrame)
    @param.depends("turbines")
    def joined(self):
        return pd.DataFrame({"state": ["TX", "IA"], "mw": [12000, 8000]})

    def __panel__(self):
        return "join"


@register(page=False, component=True, title="KPI Card", icon="speed")
class KPIComponent(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    def __flowdash_preview__(self):
        return {
            "__flowdash_preview_kind__": "kpi",
            "value": "150.4",
            "unit": "GW",
            "label": "Installed capacity, all years",
            "delta": "+6.5 GW in 2023",
            "caption": "sum(capacity_mw)",
        }

    def __panel__(self):
        return "kpi"


@register(page=False, component=True, title="Vega View", icon="bar_chart", config=["spec"])
class VegaView(Viewer):
    data = param.DataFrame(default=None, allow_None=True)
    spec = param.Dict(
        default={
            "mark": {"type": "line", "point": True},
            "encoding": {"x": {"field": "year"}, "y": {"field": "mw"}},
        },
        metadata={"flowdash": {"widget": "code", "language": "json"}},
    )

    def __flowdash_preview__(self):
        df = pd.DataFrame({"year": [2018, 2019, 2020, 2021], "mw": [4854, 8598, 16913, 13413]})
        return {
            "__flowdash_preview_kind__": "chart",
            "format": "vega-lite",
            "spec": self.spec,
            "data": df,
            "caption": "line · 4 points",
        }

    def __panel__(self):
        return "vega"


@register(page=False, component=True, title="Source", icon="storage")
class SimpleSource(Viewer):
    @param.output(param.DataFrame)
    def table(self):
        return pd.DataFrame({"x": range(120), "y": range(120)})

    def __panel__(self):
        return "src"


COMPONENTS = {
    "Demo/src": SimpleSource,
    "Demo/sql": MultiOutputSQL,
    "Demo/hook": OutputAwareHook,
    "Demo/join": ManyOptionalInputs,
    "Demo/kpi": KPIComponent,
    "Demo/vega": VegaView,
}


def _card(editor, instance_id) -> NodeCard:
    return next(n["view"] for n in editor._flow.nodes if n["id"] == instance_id)
