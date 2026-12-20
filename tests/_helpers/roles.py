from panel_flowdash import register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import Identity
from panel_flowdash.component_library import normalize_components


@register(page=False, component=True, title="Source", provides=[{"key": "value", "type": "int"}])
def source(config):
    return "source"


@register(page=False, component=True, title="Bounded", min_size={"width": 240})
def bounded(config):
    return "bounded"


SOURCE = "Role/source"


BOUNDED = "Role/bounded"


COMPONENTS = {SOURCE: source, BOUNDED: bounded}


ALICE = Identity(user="alice", oauth_user="alice")


BOB = Identity(user="bob", oauth_user="bob")


DAVE = Identity(user="dave", oauth_user="dave")


def _app(store, identity, **params):
    params.setdefault("include_builtin_components", False)
    app = FlowDashApp(
        registry=normalize_components(COMPONENTS),
        store=store,
        notifications=False,
        **params,
    )
    app._identity = identity
    app._user_id = identity.user
    app._editor.user = identity.user
    return app
