"""UI tests that every page sits on one of the page widths and the top bars switch at MUI's breakpoints."""

import getpass
from urllib.parse import urlparse

import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import AssetEdge, AssetItem, MemoryAssetStore
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.ui.tokens import BREAKPOINTS, GUTTER, WIDTH
from tests._helpers.ui.view_header import COMPONENTS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, wait_for_page

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _model():
    async def stream(messages, info):
        yield "Twelve."

    return FunctionModel(stream_function=stream, model_name="answering")


def _store():
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Fleet")
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="wired", component_id="Test/chart", x=300, y=0),
    ]
    model.edges = [AssetEdge("picker", "picked", "wired", "unit")]
    store.save_asset(model)
    rep = store.create_asset(resolve_identity().user, "Fleet review", kind=REPORT_KIND)
    rep.report = {"title": "Fleet review", "blocks": [{"text": "The fleet ran steadily."}]}
    store.save_asset(rep)
    store.create_asset(resolve_identity().user, "Notes", kind=CHAT_KIND)
    return store, model.asset_id, rep.asset_id


def _serve(page, tmp_path, width, suffix="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store, dash, rep = _store()
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        project_dir=tmp_path,
        notifications=False,
        home="explore",
        agent=Agent(_model(), deps_type=FlowDashDeps),
        explore_agent=create_explore_agent(_model()),
        chats=True,
        **params,
    )
    page.set_viewport_size({"width": width, "height": 900})
    serve_component(page, routes, suffix=suffix.format(dash=dash, report=rep))
    url = urlparse(page.url)
    return f"{url.scheme}://{url.netloc}", dash, rep


def _goto(page, base, path):
    page.goto(base + path)
    wait_for_page(page)


# Each page's one column, the width it has and what sits beside it: Admin's section list.
PAGES = [
    ("/", ".flowdash-home-ask", "reading", 0),
    ("/?view=browse", ".flowdash-launcher", "wide", 0),
    # The asset pages share the wide column.
    ("/chats", ".flowdash-launcher", "wide", 0),
    ("/reports", ".flowdash-launcher", "wide", 0),
    ("/admin/general", ".flowdash-admin-content", "reading", 240),
    ("/admin/assets", ".flowdash-admin-content", "wide", 240),
    ("/components", ".fd-gallery-column", "wide", 0),
]

# The column's width, its content's, its parent's and how much more room it has on its left than on its right.
_COLUMN = """(el) => {
  const box = el.getBoundingClientRect()
  // The nearest ancestor with a box: Panel wraps its children in boxless elements.
  let node = el, parent
  do {
    node = node.parentElement || node.getRootNode().host
    parent = node.getBoundingClientRect()
  } while (parent.width === 0)
  const style = getComputedStyle(el)
  const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
  return {
    maxWidth: style.maxWidth,
    width: box.width,
    content: box.width - padding,
    parent: parent.width,
    offCentre: parseFloat(style.marginLeft) - parseFloat(style.marginRight),
  }
}"""


def test_each_page_column_has_its_width_at_1440(page, tmp_path):
    base, _, _ = _serve(page, tmp_path, 1440)

    for path, selector, width, beside in PAGES:
        _goto(page, base, path)
        column = page.locator(selector).first
        expect(column).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        box = column.evaluate(_COLUMN)
        expected = WIDTH[width] + 2 * GUTTER["wide"]
        assert box["maxWidth"] == f"{expected}px", (path, box)
        room = box["parent"] - beside
        assert box["width"] == pytest.approx(min(expected, room), abs=1), (path, box)
        assert box["content"] <= WIDTH[width] + 1, (path, box)
        assert abs(box["offCentre"]) <= 1, (path, box)


# How far an element's centre is from its nearest boxed ancestor's, and its width.
_CENTRE = """(el) => {
  const box = el.getBoundingClientRect()
  let node = el, parent
  do {
    node = node.parentElement || node.getRootNode().host
    parent = node.getBoundingClientRect()
  } while (parent.width === 0)
  return {
    maxWidth: getComputedStyle(el).maxWidth,
    width: box.width,
    parent: parent.width,
    offCentre: (box.left + box.width / 2) - (parent.left + parent.width / 2),
  }
}"""


def test_chat_report_and_dashboard_have_their_widths_at_1440(page, tmp_path):
    base, dash, rep = _serve(page, tmp_path, 1440)

    # A chat is a reading column: its composer is no wider than the reading width.
    _goto(page, base, "/chats")
    page.get_by_text("Notes", exact=True).first.click()
    composer = page.locator(".flowdash-explore textarea").first
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    assert composer.bounding_box()["width"] <= WIDTH["reading"] + 1

    # A dashboard is full width: its grid spans the window beside the rail.
    _goto(page, base, f"/asset/{dash}")
    expect(page.locator(".flowdash-tile").filter(visible=True).first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    grid = page.locator('[class*="fd-grid-"]').filter(visible=True).first
    assert grid.bounding_box()["width"] > WIDTH["wide"], grid.bounding_box()

    # A report is a reading column, centred in the body.
    _goto(page, base, f"/asset/{rep}")
    article = page.locator(".fd-report-article")
    expect(article).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    box = article.evaluate(_CENTRE)
    assert box["maxWidth"] == f"{WIDTH['reading']}px", box
    assert box["width"] == pytest.approx(WIDTH["reading"], abs=1), box
    assert abs(box["offCentre"]) <= 1, box


def _sidebar_overlays(page) -> bool:
    """Whether the controls bar is in its narrow layout: its sidebar starts closed, and opens over the grid."""
    show = page.get_by_role("button", name="Show sidebar")
    if not show.is_visible():
        return False
    show.click()
    panel = page.locator(".fd-controls-panel")
    expect(panel).to_be_visible()
    return panel.evaluate("el => getComputedStyle(el).position") == "absolute"


# The full layout's bar is a row beside the rail, narrower than the window by the rail.
@pytest.mark.parametrize("layout", ["compact", "full"])
@pytest.mark.parametrize(
    "width", [BREAKPOINTS["md"] - 1, BREAKPOINTS["md"], BREAKPOINTS["md"] + 80]
)
def test_header_dashboard_bar_and_controls_bar_switch_at_the_same_breakpoint(
    page, tmp_path, width, layout
):
    narrow = width < BREAKPOINTS["md"]
    base, _, _ = _serve(
        page,
        tmp_path,
        width,
        suffix="/asset/{dash}",
        controls_position="left",
        header_layout=layout,
    )
    expect(page.locator(".flowdash-tile").filter(visible=True).first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )

    # The dashboard bar moves Full screen into its menu and the health chip keeps its dot.
    full_screen = page.get_by_role("button", name="Full screen").filter(visible=True)
    expect(full_screen).to_have_count(0 if narrow else 1)
    bar = ".MuiAppBar-root" if layout == "compact" else ".fd-dashboard-bar"
    chip = page.locator(f"{bar} .MuiButton-root", has_text="up to date").first
    assert (chip.evaluate("el => getComputedStyle(el).fontSize") == "0px") is narrow

    # The controls bar's sidebar starts closed and lies over the grid.
    assert _sidebar_overlays(page) is narrow

    # The header's search field narrows, on a page without a dashboard's actions beside it.
    _goto(page, base, "/?view=browse")
    field = page.locator(".pmui-command-palette-trigger").first
    expect(field).to_be_visible()
    field_width = field.bounding_box()["width"]
    assert (field_width == pytest.approx(240, abs=1)) is narrow, field_width
