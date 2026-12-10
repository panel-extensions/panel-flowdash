"""A display component that receives and shows a category."""

import panel as pn

from panel_flowdash import register
from panel_flowdash.ui import escape_markdown


@register(
    page=False,
    component=True,
    title="Category Display",
    requires=[{"key": "category", "type": "str"}],
)
def app(config):
    def selected(category):
        # The value comes from another component, so it is shown as text, not Markdown.
        return f"## Selected: {escape_markdown(category or 'nothing selected')}"

    return pn.pane.Markdown(pn.bind(selected, config.param.category))
