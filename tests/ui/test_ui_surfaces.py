"""UI tests that the controls sidebar, inspector rows, start card, report notices and transform editor keep to the surface tokens in dark mode."""

import importlib.util
import sys
from pathlib import Path

import pytest

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.registry import build_registry

from .util import brightness, in_session, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

EXAMPLE = Path(__file__).parents[2] / "examples" / "energy_transition"
SECTIONS = {"_energy", "Sources", "Controls", "Transforms", "Views", "Explore"}
LOAD_TIMEOUT = 45000

pytestmark = [
    pytest.mark.ui,
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "countries.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]

# The colour an element shows: its own background or, when that is
# transparent, the first one behind it, across shadow roots. Next to it the
# values the tokens resolve to on the page.
_SURFACE = """el => {
  const resolve = (value) => {
    const probe = document.createElement("div")
    probe.style.backgroundColor = value
    document.body.appendChild(probe)
    const color = getComputedStyle(probe).backgroundColor
    probe.remove()
    return color
  }
  const radius = (value) => {
    const probe = document.createElement("div")
    probe.style.borderTopLeftRadius = value
    document.body.appendChild(probe)
    const length = getComputedStyle(probe).borderTopLeftRadius
    probe.remove()
    return length
  }
  const style = getComputedStyle(el)
  let node = el
  let shown = "rgba(0, 0, 0, 0)"
  while (node) {
    if (node.nodeType === 1) {
      const bg = getComputedStyle(node).backgroundColor
      if (bg !== "rgba(0, 0, 0, 0)") { shown = bg; break }
    }
    node = node.parentNode ?? node.host
  }
  return {
    own: style.backgroundColor,
    shown,
    shadow: style.boxShadow,
    right: [style.borderRightWidth, style.borderRightColor],
    left: style.borderLeftWidth,
    radius: style.borderTopLeftRadius,
    page: resolve("var(--mui-palette-background-default)"),
    card: resolve("var(--fd-surface-card)"),
    divider: resolve("var(--mui-palette-divider)"),
    info: resolve("var(--mui-palette-Alert-infoStandardBg)"),
    radiusSm: radius("var(--fd-radius-sm)"),
    radiusMd: radius("var(--fd-radius-md)"),
  }
}"""

_EDGE_MIDDLE = """path => {
  const point = path.getPointAtLength(path.getTotalLength() / 2);
  const m = path.getScreenCTM();
  return [point.x * m.a + point.y * m.c + m.e, point.x * m.b + point.y * m.d + m.f];
}"""

TRANSPARENT = "rgba(0, 0, 0, 0)"


@pytest.fixture
def serve_dark(page, tmp_path, monkeypatch):
    monkeypatch.setenv("ENERGY_DB", str(tmp_path / "dashboards.db"))
    monkeypatch.setattr(sys, "path", [str(EXAMPLE), *sys.path])
    spec = importlib.util.spec_from_file_location(
        "energy_transition_init", EXAMPLE / "__init__.py"
    )
    project = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(project)
    project.store.close()
    store = MemoryAssetStore()
    user = resolve_identity().user
    project.seed_dashboards(store, user)
    empty = store.create_asset(user, "Empty")
    store.save_asset(empty)
    registry = build_registry(EXAMPLE)

    apps = []

    def serve(asset_id=None, **params):
        def app():
            instance = FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard=asset_id or empty.asset_id,
                notifications=False,
                editor_options=project.editor_options,
                page_options={**project.page_options, "dark_theme": True},
                **params,
            )
            apps.append(instance)
            return instance

        serve_component(page, app)
        return apps[-1]

    yield serve
    for name in list(sys.modules):
        if name.split(".")[0] in SECTIONS:
            del sys.modules[name]


def _surface(locator):
    locator.wait_for(timeout=LOAD_TIMEOUT)
    return locator.evaluate(_SURFACE)


def _edit(page):
    page.get_by_role("button", name="Edit").filter(visible=True).first.click()


def test_the_controls_sidebar_and_the_report_notice_in_dark_mode(page, serve_dark):
    # The example keeps its controls in the top bar; these surfaces are the left panel's.
    app = serve_dark("clean-electricity", controls_position="left")

    sidebar = _surface(page.locator(".fd-controls-panel .MuiPaper-root").first)
    assert sidebar["page"] != "rgb(255, 255, 255)"
    assert sidebar["own"] == TRANSPARENT
    assert sidebar["shown"] == sidebar["page"]
    assert sidebar["right"] == ["1px", sidebar["divider"]]

    in_session(page, app._editor, lambda: setattr(app._editor, "surface", "report"))
    notice = _surface(page.locator(".fd-report-derived .MuiPaper-root").first)
    assert notice["own"] == notice["info"]
    assert notice["shadow"] == "none"
    assert notice["left"] == "0px"
    assert notice["radius"] == notice["radiusSm"]


def test_the_phone_sidebar_is_a_raised_surface_in_dark_mode(page, serve_dark):
    page.set_viewport_size({"width": 390, "height": 844})
    serve_dark("clean-electricity", controls_position="left")

    page.get_by_role("button", name="Show sidebar").filter(visible=True).first.click()
    panel = page.locator(".fd-controls-panel").first
    expect(panel).to_be_visible(timeout=LOAD_TIMEOUT)
    # In dark mode MUI raises a surface with a lighter overlay, not with
    # background.paper, which is the page's colour.
    image = panel.evaluate("el => getComputedStyle(el).backgroundImage")
    assert image.startswith("linear-gradient")


def test_the_inspector_rows_and_the_transform_editor_in_dark_mode(page, serve_dark):
    serve_dark("energy-overview")
    _edit(page)
    page.get_by_role("button", name="Dataflow", exact=True).click()

    page.locator(".react-flow__node[data-id='changes']").click(force=True, timeout=LOAD_TIMEOUT)
    row = _surface(page.locator(".fd-input-row").first)
    assert row["own"] == TRANSPARENT
    assert row["shown"] == row["page"]
    assert row["left"] == "0px"

    path = page.locator(".react-flow__edge-path").first
    page.mouse.click(*path.evaluate(_EDGE_MIDDLE))
    page.get_by_role("button", name="Add step").click()
    operations = _surface(page.locator(".fd-transform-operations .MuiPaper-root").first)
    assert brightness(operations["card"]) > brightness(operations["page"])
    assert operations["own"] == operations["card"]
    assert operations["shadow"] == "none"

    page.locator(".fd-transform-operations button:not([disabled])").first.click()
    step = _surface(page.locator(".fd-transform-step .MuiPaper-root").first)
    assert step["own"] == step["card"]
    assert step["shadow"] == "none"


def test_the_start_card_in_dark_mode(page, serve_dark):
    serve_dark()
    _edit(page)
    page.get_by_role("button", name="Dataflow", exact=True).click()

    card = _surface(page.locator(".flowdash-start-card .MuiPaper-root").first)
    assert brightness(card["card"]) > brightness(card["page"])
    assert card["own"] == card["card"]
    assert card["radius"] == card["radiusMd"]


def test_framed_tiles_and_the_report_sheet_are_raised_off_the_page_in_dark_mode(page, serve_dark):
    app = serve_dark("clean-electricity")

    # A raised surface is lighter than the page in dark mode, never darker.
    tile = _surface(page.locator(".flowdash-tile-framed").first)
    assert tile["own"] == tile["card"]
    assert brightness(tile["card"]) > brightness(tile["page"]) + 5

    in_session(page, app._editor, lambda: setattr(app._editor, "surface", "report"))
    sheet = _surface(page.locator(".fd-report-article .MuiPaper-root").first)
    assert sheet["own"] == sheet["card"]
    # A framed block is a line around content on the sheet, not a darker well in it.
    block = _surface(page.locator(".fd-report-node .MuiPaper-root").first)
    assert block["own"] == TRANSPARENT
    assert block["shown"] == sheet["card"]


def test_the_report_editor_draws_no_darker_wells_on_the_sheet_in_dark_mode(page, serve_dark):
    app = serve_dark("clean-electricity")
    _edit(page)

    in_session(page, app._editor, lambda: setattr(app._editor, "surface", "report"))
    report = page.locator(".flowdash-report").filter(visible=True).first
    customize = report.get_by_role("button", name="Customize")
    start = report.get_by_role("button", name="Insert a block at the start")
    expect(customize.or_(start)).to_be_visible(timeout=LOAD_TIMEOUT)
    if customize.is_visible():
        customize.click()
    start.click()
    bar = _surface(report.locator(".fd-report-insert-bar").first)
    assert bar["own"] == TRANSPARENT
    assert bar["shown"] == bar["card"]

    report.locator(".fd-report-insert-bar").get_by_role("button", name="Text").click()
    area = _surface(report.locator(".fd-md .CodeMirror").first)
    assert area["own"] == TRANSPARENT
    assert area["shown"] == area["card"]
    toolbar = _surface(report.locator(".fd-md .editor-toolbar").first)
    assert toolbar["own"] == TRANSPARENT
    assert toolbar["shown"] == toolbar["card"]
