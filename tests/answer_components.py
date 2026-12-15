"""Components and a scripted agent answering with a query, its chart and a KPI, for the answer card's tests."""

import pandas as pd
import panel as pn
import param

from panel_flowdash import register
from panel_flowdash.views.table import TABLE_ID, Table

YEARS = list(range(2010, 2023))
CAPACITY = [5214.5, 6810.2, 12936.0, 1089.4, 4855.0, 8590.1, 8203.3, 9142.7, 7588.0, 9137.6,
            17192.4, 13410.9, 3548.3]  # fmt: skip

SQL = (
    "SELECT p_year AS year_online, SUM(t_cap) / 1000 AS new_capacity_mw\n"
    "FROM turbines\nWHERE p_year >= 2010\nGROUP BY p_year\nORDER BY p_year"
)


def capacity_frame() -> pd.DataFrame:
    return pd.DataFrame({"year_online": YEARS, "new_capacity_mw": CAPACITY})


class _Table(param.Parameterized):
    table = param.String(default="turbines")


@register(
    page=False,
    component=True,
    title="Table",
    tags=["source"],
    config_schema=_Table,
    provides=[{"key": "result", "type": "DataFrame"}],
)
def table(config):
    config.result = capacity_frame()
    return "table"


class _Query(param.Parameterized):
    sql = param.String(default="")
    table = param.String(default="")


@register(
    page=False,
    component=True,
    title="SQL query",
    config_schema=_Query,
    requires=[{"key": "source", "type": "DataFrame", "required": True}],
    provides=[{"key": "result", "type": "DataFrame"}],
)
def query(config):
    def update(*_):
        config.result = None if config.source is None else config.source.copy()

    config.param.watch(update, "source")
    update()
    return "query"


class _Chart(param.Parameterized):
    title = param.String(default="")


@register(
    page=False,
    component=True,
    title="Line chart",
    tags=["view"],
    config_schema=_Chart,
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
)
def line_chart(config):
    def bars(data):
        if data is None:
            return "No data"
        top = max(data.iloc[:, 1]) or 1
        cells = "".join(
            f'<div title="{x}" style="flex:1;margin:0 2px;height:{180 * y / top:.0f}px;'
            f'background:var(--mui-palette-primary-main);opacity:.7;border-radius:3px 3px 0 0"></div>'
            for x, y in zip(data.iloc[:, 0], data.iloc[:, 1], strict=True)
        )
        return f'<div style="display:flex;align-items:flex-end;height:200px">{cells}</div>'

    return pn.pane.HTML(pn.bind(bars, config.param.data), sizing_mode="stretch_width")


@register(
    page=False,
    component=True,
    title="KPI",
    tags=["view"],
    config_schema=_Chart,
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
)
def kpi(config):
    def number(data):
        return "\u2013" if data is None else f"{data.iloc[:, 1].sum():,.0f} MW"

    return pn.pane.Markdown(pn.bind(number, config.param.data), styles={"font-size": "40px"})


@register(
    page=False,
    component=True,
    title="Top table",
    tags=["view", "table"],
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
)
def top_table(config):
    def top(data):
        return "No data" if data is None else data.nlargest(3, data.columns[1]).to_html()

    return pn.pane.HTML(pn.bind(top, config.param.data))


COMPONENTS = {
    "Test/top_table": top_table,
    "Test/table": table,
    "Test/sql": query,
    "Test/line": line_chart,
    "Test/kpi": kpi,
    TABLE_ID: Table,
}

#: The calls of an answer: a query on the table and a line chart of it, titled by the agent.
CHART_CALLS = (
    ("add_node", {"component": "Test/table", "name": "turbines"}),
    ("add_node", {"component": "Test/sql", "name": "capacity_by_year",
                  "config": {"sql": SQL, "table": "capacity_by_year"}}),
    ("connect", {"source": "turbines.result", "target": "capacity_by_year.source"}),
    ("add_node", {"component": "Test/line", "name": "capacity_chart",
                  "config": {"title": "New capacity by year online"}}),
    ("connect", {"source": "capacity_by_year.result", "target": "capacity_chart.data"}),
)  # fmt: skip

#: The calls of a table answer: the query alone.
TABLE_CALLS = CHART_CALLS[:3]

#: The calls of an answer drawn as FlowDash's Table view, sorted newest first with a titled column.
TABLE_VIEW_CALLS = (
    *TABLE_CALLS,
    ("add_node", {"component": "Views/Table", "name": "capacity_table",
                  "config": {"spec": {"sorters": [{"field": "year_online", "dir": "desc"}],
                                      "titles": {"new_capacity_mw": "Added (MW)"}}}}),
    ("connect", {"source": "capacity_by_year.result", "target": "capacity_table.data"}),
)  # fmt: skip

#: The calls of a follow-up refining the table answer: the rows since 2015.
FOLLOW_UP_CALLS = (
    ("add_node", {"component": "Test/sql", "name": "since_2015",
                  "config": {"sql": "SELECT * FROM capacity_by_year WHERE year_online >= 2015",
                             "table": "since_2015"}}),
    ("connect", {"source": "capacity_by_year.result", "target": "since_2015.source"}),
)  # fmt: skip


def by_question(runs):
    """A scripted model making the calls of the first of *runs* whose words the latest question has.

    *runs* maps a word to calls; the empty word matches any question.
    """
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    def model(messages, info):
        start = max(
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest) and any(isinstance(p, UserPromptPart) for p in m.parts)
        )
        prompt = next(p for p in messages[start].parts if isinstance(p, UserPromptPart))
        calls = next(c for word, c in runs.items() if word in str(prompt.content))
        done = [
            p
            for m in messages[start:]
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, (ToolReturnPart, RetryPromptPart))
        ]
        if len(done) < len(calls):
            name, args = calls[len(done)]
            return ModelResponse(
                parts=[ToolCallPart(name, args, tool_call_id=f"c{start}-{len(done)}")]
            )
        return ModelResponse(parts=[TextPart("Here it is.")])

    async def stream(messages, info):
        for i, part in enumerate(model(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {
                    i: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return FunctionModel(model, stream_function=stream)


#: The calls of an answer drawn by a table view that keeps only the top rows of its input.
TOP_TABLE_CALLS = (
    *TABLE_CALLS,
    ("add_node", {"component": "Test/top_table", "name": "top_years"}),
    ("connect", {"source": "capacity_by_year.result", "target": "top_years.data"}),
)
