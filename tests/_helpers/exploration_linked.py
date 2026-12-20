from panel_flowdash import register
from tests._helpers.editors import COMPONENTS


@register(
    page=False,
    component=True,
    title="Picker",
    tags=["view"],
    requires=[{"key": "value", "type": "int", "required": True}],
    provides=[{"key": "picked", "type": "int"}],
)
def picker(config):
    """A view whose selection is an output, like a map's lasso."""

    def update(*_):
        config.picked = config.value

    config.param.watch(update, "value")
    update()
    return "picker"


LINKED = {**COMPONENTS, "T/picker": picker}
