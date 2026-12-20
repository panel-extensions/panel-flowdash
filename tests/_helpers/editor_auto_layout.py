from panel_flowdash import register


@register(
    page=False,
    component=True,
    title="Pick",
    tags=["widget"],
    provides=[{"key": "value", "type": "int"}],
    default_size={"width": 360, "height": 90},
)
def pick(config):
    config.value = 2
    return "pick"


@register(
    page=False,
    component=True,
    title="Headline",
    requires=[{"key": "value", "type": "int", "required": False}],
    default_size={"width": 280, "height": 130},
)
def headline(config):
    return "headline"


@register(
    page=False,
    component=True,
    title="Chart",
    tags=["view", "chart"],
    requires=[{"key": "value", "type": "int", "required": False}],
    default_size={"width": 560, "height": 320},
)
def chart(config):
    return "chart"


@register(
    page=False,
    component=True,
    title="Table",
    tags=["view", "table"],
    requires=[{"key": "value", "type": "int", "required": False}],
    default_size={"width": 560, "height": 360},
)
def table(config):
    return "table"


@register(
    page=False,
    component=True,
    title="Combine",
    provides=[{"key": "out", "type": "int"}],
    requires=[
        {"key": "value", "type": "int", "required": False},
        {"key": "factor", "type": "int", "required": False},
    ],
)
def combine(config):
    return "combine"


VIEWS = {"V/headline": headline, "V/chart": chart, "V/table": table}


EXTRA = {"T/pick": pick, "T/combine": combine, **VIEWS}


GRAPH = [
    ("add_node", {"component": "V/chart", "name": "trend"}),
    ("add_node", {"component": "T/number", "name": "source"}),
    ("add_node", {"component": "V/headline", "name": "kpi"}),
    ("add_node", {"component": "T/pick", "name": "factor"}),
    ("add_node", {"component": "T/combine", "name": "combined"}),
    ("add_node", {"component": "V/table", "name": "rows"}),
    ("add_node", {"component": "V/chart", "name": "split"}),
    ("connect", {"source": "source.value", "target": "combined.value"}),
    ("connect", {"source": "factor.value", "target": "combined.factor"}),
    ("connect", {"source": "combined.out", "target": "kpi.value"}),
    ("connect", {"source": "combined.out", "target": "trend.value"}),
    ("connect", {"source": "combined.out", "target": "split.value"}),
    ("connect", {"source": "combined.out", "target": "rows.value"}),
]


def _tiles(editor):
    return sorted(editor.layout, key=lambda e: e.get("index", 0))
