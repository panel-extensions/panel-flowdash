import asyncio
import threading
import time

import param
from panel.viewable import Viewer

from panel_flowdash import CheckWarning, current_dashboard, register

CALLS = []


def _problems_of(config, inputs):
    sql = config["sql"]
    if "BROKEN" in sql:
        raise ValueError("syntax error near 'BROKEN'")
    if "BUG" in sql:
        raise RuntimeError("bug in the check")
    if "MANY" in sql:
        return ["first problem", "second problem"]
    if "WARN_AND_FAIL" in sql:
        return [CheckWarning("The probe timed out."), "", "rows must be positive"]
    if "WARN" in sql:
        return CheckWarning("Could not verify the query: the probe timed out.")
    limit = inputs.get("limit")
    if limit is not None and config["rows"] > limit:
        return f"rows must be at most {limit}"
    if "DROP" in sql:
        return "Only SELECT statements are allowed."
    return None


HANG = threading.Event()


THREADS = []


def check_sql(config, inputs):
    CALLS.append((dict(config), dict(inputs), current_dashboard()))
    THREADS.append(threading.current_thread().name)
    sql = config["sql"]
    if "SLOW" in sql:
        time.sleep(0.5)
    if "HANG" in sql:
        HANG.wait(5)
    if "PAUSE" in sql:
        time.sleep(0.3)
    if "OWN_TIMEOUT" in sql:
        raise TimeoutError("the database timed out")
    for word, result in (("INT", 5), ("DICT", {"a": 1}), ("NONES", ["", None]), ("EMPTY", [])):
        if word in sql:
            return result
    if "X" in sql and config["rows"] > 5:
        return "X needs at most 5 rows"
    return _problems_of(config, inputs)


async def check_sql_async(config, inputs):
    await asyncio.sleep(0)
    CALLS.append((dict(config), dict(inputs), current_dashboard()))
    if "SLOW" in config["sql"]:
        await asyncio.sleep(0.5)
    return _problems_of(config, inputs)


@register(page=False, component=True, title="Limit", config=["n"])
class Limit(Viewer):
    n = param.Integer(default=5)

    @param.output(param.Integer)
    @param.depends("n")
    def limit(self):
        return self.n

    def __panel__(self):
        return "limit"


@register(
    page=False, component=True, title="Query", config=["sql", "rows"], check_config=check_sql
)
class Query(Viewer):
    limit = param.Integer(
        default=None, allow_None=True, metadata={"flowdash": {"required": False}}
    )
    sql = param.String(default="SELECT 1")
    rows = param.Integer(default=10)

    @param.output(param.Integer)
    @param.depends("rows")
    def result(self):
        return self.rows

    def __panel__(self):
        return "query"


@register(
    page=False,
    component=True,
    title="Async query",
    config=["sql", "rows"],
    check_config=check_sql_async,
)
class AsyncQuery(Query):
    pass


@register(page=False, component=True, title="Plain", config=["sql"])
class Plain(Viewer):
    sql = param.String(default="DROP")

    def __panel__(self):
        return "plain"


@register(
    page=False, component=True, title="Drop query", config=["sql", "rows"], check_config=check_sql
)
class DropQuery(Query):
    sql = param.String(default="DROP t")


@register(
    page=False,
    component=True,
    title="Capped query",
    config=["sql", "rows"],
    check_config=check_sql,
    port_aliases={"cap": "limit"},
)
class CappedQuery(Query):
    limit = param.Integer(default=3, allow_None=True, metadata={"flowdash": {"required": False}})


def check_items(config, inputs):
    CALLS.append((dict(config), dict(inputs), None))
    if config["need_items"] and not inputs.get("items"):
        return "items must not be empty"
    return None


@register(
    page=False, component=True, title="Items", config=["need_items"], check_config=check_items
)
class Items(Viewer):
    items = param.List(default=["default_item"], metadata={"flowdash": {"required": False}})
    need_items = param.Boolean(default=False)

    def __panel__(self):
        return "items"


LIMIT, QUERY, ASYNC, PLAIN, DROP = "T/limit", "T/query", "T/async_query", "T/plain", "T/drop"


SUM, CAPPED, ITEMS = "T/sum", "T/capped_query", "T/items"


COMPONENTS = {
    LIMIT: Limit,
    QUERY: Query,
    ASYNC: AsyncQuery,
    PLAIN: Plain,
    DROP: DropQuery,
    CAPPED: CappedQuery,
    ITEMS: Items,
}
