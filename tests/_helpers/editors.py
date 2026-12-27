import pandas as pd
import param
import pytest

from panel_flowdash import FlowDash, register
from panel_flowdash.asset_store import AssetEdge, AssetItem


@register(
    page=False,
    component=True,
    title="Number",
    description="A fixed number.",
    tags=["source"],
    provides=[{"key": "value", "type": "int"}],
)
def number(config):
    config.value = 21
    return "number"


@register(
    page=False,
    component=True,
    title="Doubler",
    provides=[{"key": "doubled", "type": "int"}],
    requires=[{"key": "value", "type": "int", "required": True}],
)
def doubler(config):
    def update(*_):
        config.doubled = None if config.value is None else config.value * 2

    config.param.watch(update, "value")
    update()
    return "doubler"


class Scaled(param.Parameterized):
    factor = param.Integer(default=1, bounds=(1, 10))


@register(
    page=False,
    component=True,
    title="Scaled",
    config_schema=Scaled,
    provides=[{"key": "out", "type": "int"}],
    requires=[{"key": "value", "type": "int", "required": False}],
)
def scaled(config):
    return "scaled"


@register(
    page=False,
    component=True,
    title="Secret source",
    allow_groups=["finance"],
    provides=[{"key": "value", "type": "int"}],
)
def secret(config):
    config.value = 1_000_000
    return "secret"


COMPONENTS = {
    "T/number": number,
    "T/doubler": doubler,
    "T/scaled": scaled,
    "T/secret": secret,
}


def _editor(store=None, *, finance=False, access=None, **params):
    """An editor for alice; *access* maps a dashboard id to the access she has: view or edit."""

    def authorize_dashboard(model, needed):
        granted = (access or {}).get(model.asset_id, "edit")
        return granted == "edit" or needed == granted

    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
        authorize_component=lambda entry: finance or entry.app_id != "T/secret",
        authorize_dashboard=authorize_dashboard,
        **params,
    )


def _opened(store, **params):
    """Open the store's only dashboard in an editor for alice; return its DashboardOps and id."""
    from panel_flowdash.agent import DashboardOps

    editor = _editor(store, **params)
    (model,) = store._all_assets()
    ops = DashboardOps(editor)
    ops.open_dashboard(model.asset_id)
    return ops, model.asset_id


@pytest.fixture
def ops(store):
    from panel_flowdash.agent import DashboardOps

    editor = _editor(store)
    editor.new_dashboard("Mine")
    yield DashboardOps(editor)
    editor.dispose()


@pytest.fixture
def finance_store(store):
    model = store.create_asset("bob", "Finance")
    model.items = [
        AssetItem("secret", "T/secret", config={"query": "SELECT salary"}),
        AssetItem("double", "T/doubler"),
    ]
    model.edges = [AssetEdge("secret", "value", "double", "value")]
    store.save_asset(model)
    return store


class Holder(param.Parameterized):
    rows = param.Integer(default=2)


@register(
    page=False,
    component=True,
    title="Frame",
    config_schema=Holder,
    provides=[{"key": "df", "type": "DataFrame"}, {"key": "nothing", "type": "str"}],
)
def frame(config, instance_config):
    config.df = pd.DataFrame({"a": list(range(instance_config.rows))})
    config.nothing = None
    return "frame"


@register(
    page=False,
    component=True,
    title="Needs",
    provides=[{"key": "out", "type": "int"}],
    requires=[{"key": "x", "type": "int"}],
)
def needs(config):
    return "needs"
