"""A selector component that outputs a chosen category."""

import panel as pn

from panel_flowdash import register


@register(
    page=False,
    component=True,
    title="Category Selector",
    provides=[{"key": "category", "type": "str"}],
)
def app(config):
    widget = pn.ui.Select(
        label="Category",
        options=["Electronics", "Clothing", "Food", "Books"],
        value="Electronics",
    )
    config.category = widget.param.value
    return widget
