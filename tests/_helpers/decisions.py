import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register

MODEL = "Models/Model"


@register(
    page=False, component=True, title="Genes", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Genes(Viewer):
    """Publishes a few genes, all of them or one subtype's."""

    subtype = param.String(default="All")

    @param.output(param.DataFrame)
    @param.depends("subtype")
    def rows(self):
        df = pd.DataFrame(
            {
                "gene": ["EGFR", "KRAS", "MET", "NKX2-1"],
                "hr": [0.95, 0.55, 0.91, 0.32],
                "kind": ["a", "b", "a", "b"],
            }
        )
        return df if self.subtype == "All" else df[df.kind == self.subtype].reset_index(drop=True)

    def __panel__(self):
        return "genes"


RUNS: list[str] = []


@register(
    page=False,
    component=True,
    title="Expensive",
    requires=[{"key": "value", "required": False, "blocking": False}],
    provides=[{"key": "out"}],
)
class Expensive(Viewer):
    """Counts its runs, standing in for a costly summary or query."""

    value = param.Parameter(default=None)
    out = param.Parameter(default=None)

    @param.depends("value", watch=True)
    def _run(self):
        RUNS.append(self.name)
        self.out = self.value

    def __panel__(self):
        return "expensive"


class Provider:
    """A calibrated decision provider: a Noul's p is a row's ``hr``, or a fixed value."""

    label = "Jev Calibrated"

    def __init__(self, p=0.9):
        self.p = p
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.rows is not None:
            return [{"p": row["hr"], "confidence": 0.8, "cost": 0.001} for row in request.rows]
        return [{"p": self.p, "confidence": 0.7, "cost": 0.002} for _ in request.items]
