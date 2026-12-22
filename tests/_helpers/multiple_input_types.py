from panel_flowdash import register


@register(page=False, component=True, title="Text", provides=[{"key": "text", "type": "str"}])
def text(config):
    config.text = "a"
    return "text"


@register(page=False, component=True, title="Count", provides=[{"key": "count", "type": "int"}])
def count(config):
    config.count = 1
    return "count"


@register(page=False, component=True, title="Anything", provides=["value"])
def anything(config):
    config.value = 3
    return "anything"


@register(
    page=False,
    component=True,
    title="Join",
    requires=[
        {"key": "texts", "type": "str", "multiple": True, "required": False},
        {"key": "things", "type": "object", "multiple": True, "required": False},
        {"key": "items", "type": "List", "required": False},
        {"key": "loose", "multiple": True, "required": False},
    ],
)
def join(config):
    return "join"


COMPONENTS = {"T/text": text, "T/count": count, "T/anything": anything, "T/join": join}
