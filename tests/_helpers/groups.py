import param

from panel_flowdash import FlowDash, register


class TableConfig(param.Parameterized):
    columns = param.List(default=["a", "b"])


@register(
    page=False,
    component=True,
    title="Table",
    config_schema=TableConfig,
    provides=[{"key": "table", "type": "str"}],
)
def table(config, instance_config):
    config.table = ",".join(instance_config.columns)
    return "table"


class PickConfig(param.Parameterized):
    column = param.String(default="a")


@register(
    page=False,
    component=True,
    title="Pick",
    config_schema=PickConfig,
    provides=[{"key": "picked", "type": "str"}],
    requires=[{"key": "table", "type": "str", "required": True}],
)
def pick(config, instance_config):
    def update(*_):
        config.picked = (
            instance_config.column if instance_config.column in (config.table or "") else None
        )

    config.param.watch(update, "table")
    update()
    return "pick"


@register(
    page=False,
    component=True,
    title="Show",
    provides=[],
    requires=[{"key": "picked", "type": "str", "required": True}],
)
def show(config):
    return "show"


COMPONENTS = {"T/table": table, "T/pick": pick, "T/show": show}


DOC = """\
flowdash: 1
title: Picks
groups:
  picks: {label: Two picks, collapsed: true}
nodes:
  data: {component: T/table, config: {columns: [a, b, c]}, position: [0, 0]}
  first: {component: T/pick, group: picks, config: {column: a}, position: [300, 0]}
  second: {component: T/pick, group: picks, config: {column: c}, position: [300, 200]}
  out: {component: T/show, position: [700, 0]}
edges:
  - {from: data.table, to: first.table}
  - {from: data.table, to: second.table}
  - {from: first.picked, to: out.picked}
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
