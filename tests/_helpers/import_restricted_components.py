import pytest

from panel_flowdash import MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetEdge, AssetItem
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import FlowDash


@register(
    page=False,
    component=True,
    title="Restricted",
    allow_groups=["finance"],
    provides=[{"key": "out"}],
)
def restricted(config):
    return "restricted"


@register(page=False, component=True, title="Open", requires=[{"key": "x", "required": False}])
def open_(config):
    return "open"


COMPONENTS = {"T/restricted": restricted, "T/open": open_}


SECRET = {"api_query": "SELECT secret"}


def _editor(store=None, allowed=False):
    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        store=store,
        user="alice",
        authorize_component=lambda entry: allowed or entry.app_id != "T/restricted",
    )


def _items(model):
    return [(i.instance_id, i.component_id, i.config) for i in model.items]


def _edges(model):
    return [(e.source, e.target) for e in model.edges]


@pytest.fixture
def store():
    store = MemoryAssetStore()
    model = store.create_asset("alice", "Plant")
    model.items = [
        AssetItem(instance_id="r1", component_id="T/restricted", config=SECRET),
        AssetItem(instance_id="o1", component_id="T/open"),
    ]
    model.edges = [AssetEdge(source="r1", source_port="out", target="o1", target_port="x")]
    store.save_asset(model)
    return store


def _loaded(store, allowed=False):
    editor = _editor(store, allowed)
    (model,) = store._all_assets()
    editor.load_model(store._load_any(model.asset_id))
    return editor, model.asset_id


def _app(store, monkeypatch):
    identity = Identity(user="alice", oauth_user="alice")
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _config: identity)
    return FlowDashApp(
        registry=normalize_components(COMPONENTS),
        store=store,
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
    )
