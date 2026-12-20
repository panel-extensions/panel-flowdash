import re

from panel_flowdash import register
from panel_flowdash.editor import FlowDash


@register(
    page=False,
    component=True,
    title="Prices",
    provides=[{"key": "prices", "type": "DataFrame"}],
)
def prices(config):
    return "prices"


@register(
    page=False,
    component=True,
    title="Price Chart",
    requires=[{"key": "prices", "type": "DataFrame"}],
)
def price_chart(config):
    return "chart"


@register(
    page=False,
    component=True,
    title="Table",
    provides=[{"key": "rows", "type": "DataFrame"}],
    palette_presets=lambda context: [
        {
            "title": f"{table} (sales)",
            "tooltip": f"Source sales, table {table}",
            "config": {"table": table},
        }
        for table in context.get("tables", [])
    ],
)
def table(config):
    return "table"


COMPONENTS = {"Test/prices": prices, "Test/chart": price_chart, "Test/table": table}


def _editor():
    return FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)


def _search(page):
    return page.get_by_placeholder("Search components")


def _item(page, title):
    """The palette entry titled *title*; port summaries may mention other titles."""
    primary = page.locator(".MuiListItemText-primary", has_text=re.compile(f"^{title}$"))
    return page.locator(".MuiListItemButton-root", has=primary)
