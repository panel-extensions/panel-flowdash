import param

from panel_flowdash import FlowDash, register

SECRET = "sk-live-0123456789abcdef"


class Credentials:
    """An object whose every textual form gives its secret away."""

    def __str__(self):
        return SECRET

    __repr__ = __str__

    def __format__(self, spec):
        return SECRET


class SecretStr(str):
    def __format__(self, spec):
        return SECRET

    def __str__(self):
        return SECRET


class MetricsConfig(param.Parameterized):
    total = param.Number(default=1234567.891)
    label = param.String(default="<b>EMEA</b>")


@register(
    page=False,
    component=True,
    title="Metrics",
    config_schema=MetricsConfig,
    provides=[
        {"key": "total", "type": "float"},
        {"key": "info", "type": "any"},
        {"key": "label", "type": "str"},
        {"key": "secret", "type": "any"},
        {"key": "nested", "type": "any"},
    ],
)
def metrics(config, instance_config):
    config.total = instance_config.total
    config.info = {"share": 0.256, "region": "EMEA"}
    config.label = instance_config.label
    config.secret = Credentials()
    config.nested = {"rows": [1, Credentials()], "name": SecretStr("x")}
    return "metrics"


@register(
    page=False,
    component=True,
    title="Chart",
    requires=[{"key": "value", "type": "any", "required": False}],
)
def chart(config):
    return "chart"


@register(page=False, component=True, title="Note", tags=["text"])
def note(config):
    return "note"


@register(
    page=False,
    component=True,
    sidebar=True,
    tags=["widget"],
    title="Region",
    provides=[{"key": "region", "type": "str"}],
)
def region(config):
    config.region = "EMEA"
    return "region"


COMPONENTS = {"R/metrics": metrics, "R/chart": chart, "R/note": note, "R/region": region}


DOC = """\
flowdash: 1
title: Revenue
turns:
- {id: t1, actor: user, at: '2026-11-22T10:00:00Z'}
- {id: t2, status: pending, question: Which products drove the drop}
groups:
  regional: {label: By region}
nodes:
  m: {component: R/metrics, origin: t1, position: [0, 0]}
  intro: {component: R/note, position: [0, 200]}
  east: {component: R/chart, group: regional, position: [300, 0]}
  west: {component: R/chart, group: regional, position: [300, 200]}
  solo: {component: R/chart, position: [600, 0]}
  pick: {component: R/region, position: [600, 200]}
edges:
- {from: m.total, to: east.value}
layout:
  tiles:
  - {node: intro}
  - {node: solo}
  - {node: west}
  - {node: east}
  - {node: m, visible: false}
"""


REPORT = """\
report:
  title: Q3 review
  blocks:
  - heading: Summary
    level: 1
  - text: Revenue is {{ m.total:,.0f }}.
    origin: t1
  - node: solo
    show: table
    caption: Solo, as a table
    height: 300
    page_break: true
  - group: regional
  - turn: t2
"""


def _editor(**params):
    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        user="alice",
        history_coalesce=0,
        **params,
    )
