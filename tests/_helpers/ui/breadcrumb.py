from datetime import UTC, datetime, timedelta

from panel_flowdash import (
    AssetItem,
    BreadcrumbItem,
    BreadcrumbSegment,
    MemoryAssetStore,
    SidebarSection,
    register,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests.ui.util import serve_component


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


@register(page=True, component=False, title="Overview")
def overview(config):
    return "overview page"


@register(page=True, component=False, title="Forecast")
def forecast(config):
    return "forecast page"


COMPONENTS = {
    "Test/note": note,
    "Analytics/overview": overview,
    "Operations/forecast": forecast,
}


METRICS = ["Carbon intensity", "CO2 emissions", "CO2 per person", "Energy use", "Renewables"]


def _store(*titles, kind=None, start=None):
    """A store with an asset per title, the first edited most recently."""
    store = start or MemoryAssetStore()
    user = resolve_identity().user
    ids = []
    now = datetime.now(UTC)
    for i, title in enumerate(titles):
        model = store.create_asset(user, title, **({"kind": kind} if kind else {}))
        model.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
        store.save_asset(model)
        store._dashboards[model.asset_id].updated_at = now - timedelta(hours=i)
        ids.append(model.asset_id)
    return store, ids


def _data_section():
    """A section like Lumen's Data: pages under it, and a metric or a source's table under those."""

    def view(ctx, subpath):
        return f"data:{subpath or 'tables'}"

    def crumbs(ctx, subpath, query):
        pages = [
            BreadcrumbItem("Tables", "/data", icon="table_chart", meta="2"),
            BreadcrumbItem("Metrics", "/data/metrics", icon="functions", meta=str(len(METRICS))),
        ]
        if subpath.startswith("metrics"):
            trail = [BreadcrumbSegment("Metrics", "/data/metrics", "functions", pages)]
            name = subpath.partition("/")[2]
            if name:
                items = [
                    BreadcrumbItem(m, f"/data/metrics/{m}", icon="functions") for m in METRICS
                ]
                trail.append(BreadcrumbSegment(name, f"/data/metrics/{name}", "functions", items))
            return trail
        trail = [BreadcrumbSegment("Tables", "/data", "table_chart", pages)]
        source = subpath.partition("/")[0]
        if source:
            trail.append(BreadcrumbSegment(source, f"/data/{source}", "storage"))
            table = subpath.partition("/")[2]
            if table:
                trail.append(BreadcrumbSegment(table, f"/data/{subpath}", "table_chart"))
        return trail

    return SidebarSection(
        id="data", label="Data", icon="storage", route="data", view=view, crumbs=crumbs
    )


def _serve(page, store, suffix, width=1440, apps=None, **params):
    page.set_viewport_size({"width": width, "height": 900 if width > 600 else 844})

    params.setdefault("include_builtin_components", False)

    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            sections=[_data_section()],
            **params,
        )
        if apps is not None:
            apps.append(app)
        return app

    routes = {
        "/": factory,
        "/browse": factory,
        "/dashboards": factory,
        "/chats": factory,
        "/reports": factory,
        "/components": factory,
        "/admin": factory,
        "/admin/[^/]+": factory,
        "/Analytics/overview": factory,
        "/Operations/forecast": factory,
        "/data(/.*)?": factory,
        "/nowhere": factory,
        "/asset/[^/]+": factory,
    }
    serve_component(page, routes, suffix=suffix)
    # Wait for bundled fonts and a layout pass so Roboto finishing later does
    # not resize the header mid-test and close an open folded menu.
    page.evaluate(
        "() => document.fonts.ready.then(() => "
        "new Promise((resolve) => requestAnimationFrame(() => "
        "document.fonts.ready.then(() => resolve(true)))))"
    )
