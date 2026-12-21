import getpass

import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.audit import AuditTrail
from panel_flowdash.tool_node import NodeTool, ToolService, function_schema

ME = getpass.getuser()


TOOL = "Tools/Tool"


@register(
    page=False, component=True, title="Genes", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Genes(Viewer):
    """Publishes a few genes, all of them or one subtype's."""

    subtype = param.String(default="All")

    @param.output(param.DataFrame)
    @param.depends("subtype")
    def rows(self):
        df = pd.DataFrame({"gene": ["EGFR", "KRAS", "MET"], "kind": ["a", "b", "a"]})
        return df if self.subtype == "All" else df[df.kind == self.subtype]

    def __panel__(self):
        return "genes"


class Calls:
    def __init__(self):
        self.args = []

    def count(self, data: pd.DataFrame, label: str = "n") -> pd.DataFrame:
        """Count the rows of each kind."""
        self.args.append({"data": data, "label": label})
        return data.groupby("kind").size().rename(label).reset_index()


def _tools(calls, approval=False, **extra):
    tools = {
        "count": NodeTool(
            "count",
            calls.count,
            "Count rows",
            "Count the rows of each kind.",
            function_schema(calls.count),
            result="table",
            approval=approval,
        )
    }
    for name, func in extra.items():
        tools[name] = NodeTool(name, func, name, "", function_schema(func))
    return tools


def _service(tools, audited=None, rules=(), asset="dash", trail=None, user=ME, **params):
    trail = trail if trail is not None else AuditTrail()

    def audit(kind, **fields):
        entry = trail.record(kind, person=ME, asset={"id": asset}, **fields)
        audited.append(entry)
        return entry

    return ToolService(
        tools=tools,
        approval_rules=lambda: list(rules),
        user=user,
        audit=audit if audited is not None else None,
        history=trail.entries if audited is not None else None,
        asset=lambda: asset,
        **params,
    )
