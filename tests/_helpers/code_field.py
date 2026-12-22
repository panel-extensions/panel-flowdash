import time

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.ui.code_field import CodeField

SQL = {"flowdash": {"widget": "code", "language": "sql"}}


@register(page=False, component=True, title="Query", config=["sql", "notes", "title"])
class Query(Viewer):
    sql = param.String(default="SELECT 1", metadata=SQL)
    notes = param.String(default=None, allow_None=True, metadata={"flowdash": {"widget": "code"}})
    title = param.String(default="")

    def __panel__(self):
        return self.sql


def checked(config, inputs):
    if "SLOW" in config["sql"]:
        time.sleep(0.3)
    return ["SQL must start with SELECT"] if not config["sql"].startswith("SELECT") else []


@register(page=False, component=True, title="Checked query", config=["sql"], check_config=checked)
class CheckedQuery(Viewer):
    sql = param.String(default="SELECT 1", metadata=SQL)

    def __panel__(self):
        return self.sql


@register(
    page=False,
    component=True,
    title="Schema query",
    config_schema={
        "properties": {
            "sql": {"type": "string", "default": "", "x-flowdash": SQL["flowdash"]},
            "limit": {"type": "integer", "default": 10},
        }
    },
)
def schema_query(config):
    return "schema"


def custom_form(values, schema, *, id, type, on_patch):
    field = CodeField(label="Sql", language="sql", value=values["sql"])
    field.param.watch(lambda event: on_patch({"sql": event.new}), "value")
    return pn.ui.Column(field)


@register(
    page=False,
    component=True,
    title="Custom form query",
    config=["sql"],
    config_editor=custom_form,
    check_config=checked,
)
class CustomFormQuery(Viewer):
    sql = param.String(default="SELECT 1", metadata=SQL)

    def __panel__(self):
        return self.sql


COMPONENTS = {
    "D/query": Query,
    "D/checked": CheckedQuery,
    "D/schema": schema_query,
    "D/custom_form": CustomFormQuery,
}
