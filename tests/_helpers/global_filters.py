import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register

FLEET = pd.DataFrame(
    {
        "state": ["TX", "OK", "TX", "CA", "IA"],
        "year": [2001, 2005, 2010, 2020, 2021],
        "mw": [1.0, 2.0, 3.0, 4.0, 5.0],
    }
)


BY_REGION = pd.DataFrame({"region": ["South", "West"], "mw": [6.0, 4.0]})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class Fleet(Viewer):
    data = param.DataFrame(default=FLEET)

    def __panel__(self):
        return pn.ui.Str("fleet")


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class Regions(Viewer):
    data = param.DataFrame(default=BY_REGION)

    def __panel__(self):
        return pn.ui.Str("regions")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "table", "type": "DataFrame"}]
)
class Table(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.ui.Str("table")


@register(
    component=True,
    page=False,
    tags=["transform", "filter"],
    requires=[{"key": "data", "type": "DataFrame"}],
    provides=[{"key": "filtered", "type": "DataFrame"}],
)
class Recent(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    @param.output(param.DataFrame)
    @param.depends("data")
    def filtered(self):
        return None if self.data is None else self.data[self.data["year"] >= 2010]

    def __panel__(self):
        return pn.ui.Str("recent")


@register(component=True, page=False, tags=["view"])
class Query(Viewer):
    """A view filtering in its own query, as a SQL-backed component would."""

    received = param.List(default=[])

    def __flowdash_columns__(self):
        return ["state", "year"]

    def __flowdash_apply_filters__(self, filters):
        self.received = [*self.received, dict(filters)]

    def __flowdash_column_values__(self, column):
        return ["NM"] if column == "state" else None

    def __panel__(self):
        return pn.ui.Str("query")


@register(component=True, page=False, provides=[{"key": "spec", "type": "dict"}])
class Spec(Viewer):
    """A source handing on a query, not a DataFrame, as a Lumen pipeline would."""

    spec = param.Dict(default={"columns": []})

    def __panel__(self):
        return pn.ui.Str("spec")


@register(component=True, page=False, tags=["view"], requires=[{"key": "spec", "type": "dict"}])
class LateQuery(Viewer):
    """A view filtering itself whose columns are known only once its query arrives."""

    spec = param.Dict(default=None, allow_None=True)
    extra = param.List(default=[])
    received = param.List(default=[])
    unsupported = param.Dict(default={})

    def __flowdash_columns__(self):
        if self.spec is None and not self.extra:
            return None
        return [*(self.spec or {}).get("columns", []), *self.extra]

    def __flowdash_apply_filters__(self, filters):
        self.received = [*self.received, dict(filters)]
        if self.unsupported == {"raise": True}:
            raise RuntimeError("the query is broken")
        if self.unsupported == {"refuse": True}:
            raise PermissionError("You do not have permission to access table 'salaries'.")
        return {c: r for c, r in self.unsupported.items() if c in filters}

    def __panel__(self):
        return pn.ui.Str("late")


COMPONENTS = {
    "T/Spec": Spec,
    "T/LateQuery": LateQuery,
    "T/Fleet": Fleet,
    "T/Regions": Regions,
    "T/Table": Table,
    "T/Recent": Recent,
    "T/Query": Query,
}


def rows(ops, name):
    table = ops.editor._component_instances[ops._instance(name)].table
    return None if table is None else table["mw"].tolist()
