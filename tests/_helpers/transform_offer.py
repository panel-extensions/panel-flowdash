import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register


@register(
    page=False, component=True, title="Rows", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Rows(Viewer):
    @param.output(param.DataFrame)
    def rows(self):
        return pd.DataFrame({"state": ["TX", "CA"], "capacity": [1.5, 2.0], "count": [1, 2]})

    def __panel__(self):
        return "rows"


@register(
    page=False, component=True, title="Levels", provides=[{"key": "levels", "type": "Series"}]
)
class Levels(Viewer):
    @param.output(param.Series)
    def levels(self):
        return pd.Series([3, 4, 5])

    def __panel__(self):
        return "levels"


@register(page=False, component=True, title="Total")
class Total(Viewer):
    value = param.Number(default=None, allow_None=True)
    label = param.String(default="")

    def __panel__(self):
        return "total"


@register(
    page=False,
    component=True,
    title="Turbines",
    provides=[{"key": "rows", "type": "tests.Turbines"}],
)
class Turbines(Viewer):
    @param.output(param.DataFrame)
    def rows(self):
        return pd.DataFrame({"capacity": [1.0, 2.0]})

    def __panel__(self):
        return "turbines"


COMPONENTS = {"D/rows": Rows, "D/levels": Levels, "D/total": Total, "D/turbines": Turbines}


def _drop(editor, source, source_port, target, target_port):
    """Report an edge drawn in the browser, as panel-reactflow does."""
    edge = {
        "id": f"{source}-{target}",
        "source": source,
        "sourceHandle": source_port,
        "target": target,
        "targetHandle": target_port,
    }
    editor._flow._handle_msg({"type": "edge_added", "edge": edge})
