from panel_flowdash import FlowDash, register


def _errors(issues):
    return [str(i) for i in issues if i.severity == "error"]


@register(page=False, component=True, title="Number", provides=[{"key": "value", "type": "int"}])
def number(config):
    return "number"


@register(
    page=False,
    component=True,
    title="Label",
    provides=[{"key": "text", "type": "str"}],
    requires=[{"key": "value", "type": "int", "required": True}],
)
def label(config):
    return "label"


@register(page=False, component=True, title="Restricted", provides=[{"key": "out"}])
def restricted(config):
    return "restricted"


COMPONENTS = {"T/number": number, "T/label": label, "T/restricted": restricted}


def _editor(allowed=True, **params):
    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        user="alice",
        authorize_component=lambda entry: allowed or entry.app_id != "T/restricted",
        **params,
    )
