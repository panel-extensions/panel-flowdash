import param
from panel.viewable import Viewer

from panel_flowdash import AssetEdge, AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests.ui.util import serve_component


@register(page=False, component=True, sidebar=True, title="Unit Picker")
class UnitPicker(Viewer):
    """A control publishing the unit to show."""

    unit = param.String(default="kW")

    @param.output(param.String)
    @param.depends("unit")
    def picked(self):
        return self.unit

    def __panel__(self):
        return "unit picker control"


@register(page=False, component=True, title="Output Chart")
class OutputChart(Viewer):
    """A tile that needs a unit before it can draw."""

    unit = param.String(default=None, allow_None=True, metadata={"flowdash": {"required": True}})

    def __panel__(self):
        return "output chart tile"


COMPONENTS = {"Test/picker": UnitPicker, "Test/chart": OutputChart}


def _store(description="", period=0, waiting=True, refresh_enabled=True):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="wired", component_id="Test/chart", x=300, y=0),
    ]
    if waiting:
        model.items.append(
            AssetItem(instance_id="waiting", component_id="Test/chart", x=300, y=200)
        )
    model.edges = [AssetEdge("picker", "picked", "wired", "unit")]
    model.settings = {
        "description": description,
        "refresh_enabled": refresh_enabled,
        "refresh_period": period,
    }
    store.save_asset(model)
    return store, model.asset_id


def _serve(page, store, dash, apps, notifications=False, header_layout="compact"):
    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            include_builtin_components=False,
            store=store,
            notifications=notifications,
            header_layout=header_layout,
        )
        apps.append(app)
        return app

    serve_component(page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{dash}")
    page.get_by_text("output chart tile").first.wait_for()
