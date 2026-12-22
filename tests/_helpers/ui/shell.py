from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests.ui.util import serve_component


def _store_with(*titles, component="Test/note"):
    store = MemoryAssetStore()
    user = resolve_identity().user
    ids = []
    for title in titles:
        model = store.create_asset(user, title)
        model.items = [AssetItem(instance_id="n1", component_id=component, x=0, y=0)]
        store.save_asset(model)
        ids.append(model.asset_id)
    return store, ids


def _model():
    from pydantic_ai.models.function import FunctionModel

    async def stream(messages, info):
        yield "There are 12 turbines."

    return FunctionModel(stream_function=stream, model_name="answering")


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/note": note}


def _overflow(page):
    """The dashboard bar's overflow menu button."""
    return page.get_by_role("button", name="More actions")


def _serve_app(page, store, suffix, apps=None, *, components=COMPONENTS, **params):
    params.setdefault("include_builtin_components", False)

    def factory():
        app = FlowDashApp(
            registry=normalize_components(components), store=store, notifications=False, **params
        )
        if apps is not None:
            apps.append(app)
        return app

    routes = {
        "/": factory,
        "/components": factory,
        "/browse": factory,
        "/dashboards": factory,
        "/asset/[^/]+": factory,
    }
    serve_component(page, routes, suffix=suffix)
