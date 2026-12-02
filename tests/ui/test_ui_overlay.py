"""UI tests that an embedder's dialog in `FlowDashApp.overlay` opens in the page's palette."""

import panel_material_ui as pmui
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import DashboardItem, MemoryDashboardStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Panel")
def panel(config):
    return "panel tile"


# The paper and text colours of Material UI's default light and dark palettes.
PALETTES = {
    "light": ("rgb(255, 255, 255)", "rgba(0, 0, 0, 0.87)"),
    "dark": ("rgb(18, 18, 18)", "rgb(255, 255, 255)"),
}


def _serve(page, scheme, route, nav_variant):
    page.emulate_media(color_scheme=scheme)
    store = MemoryDashboardStore()
    model = store.create_dashboard(resolve_identity().user, "Plant")
    model.items = [DashboardItem(instance_id="panel", component_id="Test/panel")]
    store.save_dashboard(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components({"Test/panel": panel}),
            store=store,
            notifications=False,
            nav_variant=nav_variant,
        )
        app.overlay.append(pmui.Dialog("Embedder content", title="Embedder dialog", open=False))
        apps.append(app)
        return app

    suffix = f"/dash/{model.dashboard_id}" if route == "dashboard" else "/browse"
    serve_component(
        page, {"/": factory, "/browse": factory, "/dash/[^/]+": factory}, suffix=suffix
    )
    wait_until(lambda: apps and apps[-1]._page.dark_theme is (scheme == "dark"), page)
    return apps[-1]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("route", ["dashboard", "browse"])
# Only `left` has a primary-coloured header, so only it would catch the dialog
# moving into the header; `rail` guards the layout the rail shell builds.
@pytest.mark.parametrize("nav_variant", ["left", "rail"])
def test_an_overlay_dialog_opens_over_the_page_in_its_palette(page, scheme, route, nav_variant):
    app = _serve(page, scheme, route, nav_variant)
    app.overlay[0].open = True

    dialog = page.get_by_role("dialog", name="Embedder dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Embedder content")
    paper, text = PALETTES[scheme]
    expect(dialog).to_have_css("background-color", paper)
    expect(dialog.get_by_text("Embedder dialog")).to_have_css("color", text)
