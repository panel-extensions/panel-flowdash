"""UI tests that a dashboard or report shows placeholders while it loads, then its views."""

import threading
import time

import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import AssetEdge, AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.states import ASSET_LOADING_CLASS, VIEW_LOADING_CLASS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Long enough for the placeholder of the whole page to be on screen for a while.
CREATE_DELAY = 1.0

# The slow views render once the test has seen their placeholders. A delay alone
# races a busy browser: one still building the page when the first view arrives
# never shows that view's placeholder.
RENDER = threading.Event()
RENDER.set()
RENDER_TIMEOUT = 30


@pytest.fixture(autouse=True)
def _views_wait_for_the_test():
    RENDER.clear()
    yield
    RENDER.set()


class SlowPane(pn.pane.Markdown):
    """Markdown that takes a while to render, like a large chart."""

    # Below Markdown, so pn.panel never picks it for other tests' text once it is imported.
    priority = 0

    def _get_model(self, doc, root=None, parent=None, comm=None):
        RENDER.wait(RENDER_TIMEOUT)
        return super()._get_model(doc, root, parent, comm)


@register(page=False, component=True, sidebar=True, title="Picker")
class Picker(Viewer):
    unit = param.String(default="kW")

    @param.output(param.String)
    @param.depends("unit")
    def picked(self):
        return self.unit

    def __panel__(self):
        return "picker control"


@register(page=False, component=True, title="Slow chart")
class SlowChart(Viewer):
    """A chart that takes a while to create and to render."""

    unit = param.String(default=None, allow_None=True)

    def __init__(self, **params):
        time.sleep(CREATE_DELAY)
        super().__init__(**params)

    def __panel__(self):
        return SlowPane(pn.bind(lambda unit: f"slow chart in {unit}", self.param.unit))


COMPONENTS = {"Test/picker": Picker, "Test/slow": SlowChart}


def _store(report=False):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Slow plant")
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="first", component_id="Test/slow", x=300, y=0),
        AssetItem(instance_id="second", component_id="Test/slow", x=300, y=200),
    ]
    model.edges = [
        AssetEdge("picker", "picked", "first", "unit"),
        AssetEdge("picker", "picked", "second", "unit"),
    ]
    if report:
        model.kind = REPORT_KIND
        model.report = {
            "title": "Slow plant",
            "blocks": [{"heading": "Output"}, {"node": "first"}, {"node": "second"}],
        }
    store.save_asset(model)
    return store, model.asset_id


def _open(page, report=False):
    store, asset_id = _store(report)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS), store=store, notifications=False
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{asset_id}", wait=False
    )


def _shows_placeholders_then_views(page, container):
    # First the placeholder built from the saved model, while its components are created.
    expect(page.locator(f".{ASSET_LOADING_CLASS}")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.get_by_text("slow chart in kW")).to_have_count(0)

    # Then the page itself, its slow views still placeholders.
    placeholders = page.locator(f"{container} .{VIEW_LOADING_CLASS}")
    expect(placeholders.first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(f".{ASSET_LOADING_CLASS}")).to_have_count(0)
    RENDER.set()

    # Each view replaces its placeholder once it is rendered.
    expect(page.get_by_text("slow chart in kW")).to_have_count(2, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(placeholders).to_have_count(0)


def test_a_dashboard_shows_placeholders_until_its_views_render(page):
    _open(page)
    _shows_placeholders_then_views(page, ".flowdash-tile")
    expect(page.get_by_text("picker control").first).to_be_visible()


def test_a_report_shows_placeholders_until_its_views_render(page):
    _open(page, report=True)
    _shows_placeholders_then_views(page, ".flowdash-report")
