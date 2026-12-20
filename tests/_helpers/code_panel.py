import asyncio
import re
import time

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    CheckDiagnostic,
    FlowDash,
    register,
    register_converter,
    register_port_type,
)
from panel_flowdash.port_types import single_number

TURBINES = pd.DataFrame(
    {
        "p_year": [2014, 2015, 2015, 2016, 2016, 2016],
        "p_name": ["a", "b", "c", "d", "e", "f"],
        "p_cap": [1.5, 2.0, 2.5, 1.0, 3.0, 2.0],
    }
)


@register(
    page=False, component=True, title="Turbines", provides=[{"key": "data", "type": "DataFrame"}]
)
class Turbines(Viewer):
    @param.output(param.DataFrame)
    def data(self):
        return TURBINES

    def __panel__(self):
        return "turbines"


def check_query(config, inputs):
    data = inputs.get("data")
    expr = config["expr"]
    if data is None or not expr.strip():
        return None
    for row, line in enumerate(expr.splitlines(), start=1):
        for match in re.finditer(r"[A-Za-z_]\w*", line):
            word = match.group()
            if word in data.columns or word in {"and", "or", "not", "in"}:
                continue
            close = [c for c in data.columns if sorted(c) == sorted(word)]
            return CheckDiagnostic(
                f"There is no column {word}.",
                field="expr",
                line=row,
                column=match.start() + 1,
                end_column=match.end() + 1,
                suggestion=close[0] if close else None,
            )
    return None


@register(
    page=False,
    component=True,
    title="Query",
    icon="code",
    config=["expr", "limit"],
    check_config=check_query,
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
    provides=[{"key": "rows", "type": "DataFrame"}],
)
class Query(Viewer):
    data = param.DataFrame(default=None, allow_None=True)
    expr = param.String(
        default="p_year > 2014", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )
    limit = param.Integer(default=100, bounds=(1, None))

    @param.output(param.DataFrame)
    @param.depends("data", "expr", "limit")
    def rows(self):
        if self.data is None:
            return None
        frame = self.data.query(self.expr) if self.expr.strip() else self.data
        return frame.head(self.limit)

    def __panel__(self):
        return "query"


@register(page=False, component=True, title="Note", config=["text"])
class Note(Viewer):
    text = param.String(
        default="# Hi", metadata={"flowdash": {"widget": "code", "language": "markdown"}}
    )

    def __panel__(self):
        return self.text


@register(
    page=False,
    component=True,
    title="Lazy query",
    icon="code",
    config=["expr"],
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
    provides=[{"key": "pipeline"}, {"key": "rows", "type": "DataFrame"}],
)
class LazyQuery(Viewer):
    """A query with a lazy output beside its table, as a Lumen SQL node has."""

    data = param.DataFrame(default=None, allow_None=True)
    expr = param.String(
        default="p_year > 2014", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )

    @param.output(param.String)
    @param.depends("expr")
    def pipeline(self):
        return f"query({self.expr!r})"

    @param.output(param.DataFrame)
    @param.depends("data", "expr")
    def rows(self):
        return None if self.data is None else self.data.query(self.expr)

    def __panel__(self):
        return "lazy"


@register(
    page=False,
    component=True,
    title="Defined",
    config=["table"],
    provides=[{"key": "data", "type": "DataFrame"}],
)
class Defined(Viewer):
    """A source without a spec field that shows its spec through ``__flowdash_definition__``."""

    table = param.String(default="turbines")

    @param.output(param.DataFrame)
    @param.depends("table")
    def data(self):
        return TURBINES

    def __flowdash_definition__(self):
        return ("yaml", f"type: file\ntables:\n  {self.table}: turbines.csv\n")

    def __panel__(self):
        return "defined"


class Fetched:
    """A result fetched on demand, as a Lumen pipeline is."""

    def __init__(self, frame):
        self.frame = frame


class Named:
    def __init__(self, fetched):
        self.fetched = fetched


register_port_type("test.Fetched")
register_port_type("test.Named")
register_converter("test.Fetched", "DataFrame", lambda fetched: fetched.frame)
register_converter("test.Fetched", "Number", lambda fetched: single_number(fetched.frame))
register_converter(
    "test.Fetched", "test.Named", Named, describe=lambda _: "it as table `<i>by_category</i>`"
)


@register(
    page=False,
    component=True,
    title="One result",
    icon="code",
    config=["expr"],
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
    provides=[{"key": "result", "type": "test.Fetched", "label": "Result"}],
)
class OneResult(Viewer):
    """A query with one output, converted for each input it feeds."""

    data = param.DataFrame(default=None, allow_None=True)
    expr = param.String(
        default="p_year > 2014", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )

    @param.output(param.Parameter)
    @param.depends("data", "expr")
    def result(self):
        if self.data is None:
            return None
        frame = self.data.query(self.expr) if "=" in self.expr or ">" in self.expr else None
        if frame is None:
            frame = self.data.agg({self.expr: "sum"}).to_frame().T
        return Fetched(frame)

    def __panel__(self):
        return "one"


@register(page=False, component=True, title="Total")
class Total(Viewer):
    value = param.Number(default=None, allow_None=True)

    def __panel__(self):
        return str(self.value)


@register(
    page=False,
    component=True,
    title="Named",
    requires=[{"key": "source", "type": "test.Named"}],
)
class NamedSource(Viewer):
    source = param.Parameter(default=None)

    def __panel__(self):
        return "named"


@register(page=False, component=True, title="Rows")
class Rows(Viewer):
    data = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return "rows"


COMPONENTS = {
    "D/turbines": Turbines,
    "D/query": Query,
    "D/note": Note,
    "D/lazy": LazyQuery,
    "D/defined": Defined,
    "D/one": OneResult,
    "D/total": Total,
    "D/rows": Rows,
    "D/named": NamedSource,
}


def make_one_result_editor(expr="p_year > 2014", consumers=("D/rows",), **params):
    """An editor with a node of one output that converts, feeding *consumers*."""
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False, **params)
    source = editor.add_component("D/turbines", position=(0, 0))
    query = editor.add_component("D/one", position=(320, 0), config={"expr": expr})
    editor.connect(source, "data", query, "data")
    for index, component in enumerate(consumers):
        target = editor.add_component(
            component, instance_id=component.split("/")[1], position=(640, index * 160)
        )
        port = {"D/total": "value", "D/named": "source"}.get(component, "data")
        assert editor.connect(query, "result", target, port) is True
    return editor, query


def make_editor(**params):
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False, **params)
    source = editor.add_component("D/turbines", position=(0, 0))
    query = editor.add_component("D/query", position=(320, 0))
    editor.connect(source, "data", query, "data")
    return editor, query


def make_lazy_editor(**params):
    """An editor with a node whose code panel offers two outputs, a pipeline and a table."""
    editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False, **params)
    source = editor.add_component("D/turbines", position=(0, 0))
    query = editor.add_component("D/lazy", position=(320, 0))
    editor.connect(source, "data", query, "data")
    return editor, query


async def settle(panel, seconds=3.0):
    deadline = time.monotonic() + seconds
    await asyncio.sleep(0.05)
    while time.monotonic() < deadline:
        draft = panel._draft
        if draft is None or not draft.busy:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


@pytest.fixture
def setup():
    return make_editor()


def _upper(text):
    return "\n".join(line.strip().upper() for line in text.split(";") if line.strip())


@register(page=False, component=True, title="Formatted", icon="code", config=["sql"])
class Formatted(Viewer):
    sql = param.String(
        default="select 1; select 2",
        metadata={"flowdash": {"widget": "code", "language": "sql", "formatter": _upper}},
    )

    def __panel__(self):
        return "formatted"


def make_format_editor():
    editor = FlowDash(
        {**COMPONENTS, "D/formatted": Formatted},
        notifications=False,
        include_builtin_components=False,
    )
    node = editor.add_component("D/formatted", position=(0, 0))
    return editor, node


class Opaque:
    """An output no JSON pane can show, as a Lumen pipeline is."""

    def __repr__(self):
        return "Opaque()"


@register(
    page=False,
    component=True,
    title="Opaque query",
    icon="code",
    config=["expr"],
    requires=[{"key": "data", "type": "DataFrame", "required": True}],
    provides=[{"key": "rows", "type": "DataFrame"}, {"key": "pipeline"}, {"key": "result"}],
)
class OpaqueQuery(Viewer):
    data = param.DataFrame(default=None, allow_None=True)
    expr = param.String(
        default="p_year > 2014", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )
    hook = True

    @param.output(param.DataFrame)
    @param.depends("data", "expr")
    def rows(self):
        return None if self.data is None else self.data.query(self.expr)

    @param.output(param.Parameter)
    def pipeline(self):
        return Opaque()

    @param.output(param.Parameter)
    def result(self):
        return {"pipeline": Opaque()}

    def __flowdash_preview__(self, output=None):
        if output == "pipeline" and self.hook:
            return TURBINES.head(2)
        return None

    def __panel__(self):
        return "opaque"


def make_opaque_editor():
    editor = FlowDash(
        {**COMPONENTS, "D/opaque": OpaqueQuery},
        notifications=False,
        include_builtin_components=False,
    )
    source = editor.add_component("D/turbines", position=(0, 0))
    node = editor.add_component("D/opaque", position=(320, 0))
    editor.connect(source, "data", node, "data")
    return editor, node
