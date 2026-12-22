from panel_flowdash import register


@register(page=False, component=True, title="Secret", provides=[{"key": "value", "type": "str"}])
def secret(config):
    return "secret"


@register(page=False, component=True, title="Source", provides=[{"key": "value", "type": "str"}])
def source(config):
    return "source"


@register(
    page=False,
    component=True,
    title="Sink",
    requires=[{"key": "value", "type": "str"}, {"key": "many", "type": "list"}],
)
def sink(config):
    return "sink"


COMPONENTS = {"T/secret": secret, "T/source": source, "T/sink": sink}
