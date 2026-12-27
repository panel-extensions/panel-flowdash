"""An about page with reactive content."""

import panel as pn

from panel_flowdash import register


@register(page=True, title="About")
def app():
    counter = pn.ui.IntInput(label="Visit count", value=0, start=0)
    message = pn.ui.Markdown()

    def _update(event):
        message.object = f"You've clicked **{event.new}** times."

    counter.param.watch(_update, "value")
    message.object = "You've clicked **0** times."

    return pn.ui.Column(
        "## About This App",
        "Built with **panel-flowdash**, a dataflow dashboard framework for Panel.",
        counter,
        message,
    )
