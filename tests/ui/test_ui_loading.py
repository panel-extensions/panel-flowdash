"""UI tests that a dashboard or report shows placeholders while it loads, then its views."""

import threading
import time

import panel as pn
import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import AssetEdge, AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.states import ASSET_LOADING_CLASS, VIEW_LOADING_CLASS
from panel_flowdash.ui.tile import TILE_KEY_PREFIX

from .util import DASHBOARD_LOAD_TIMEOUT, PatchRecorder, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]

# Long enough for the placeholder of the whole page to be on screen for a while.
CREATE_DELAY = 1.0

# The slow views render once the test has seen their placeholders. A delay alone
# races a busy browser: one still building the page when the first view arrives
# never shows that view's placeholder.
RENDER = threading.Event()
RENDER.set()
#: Under 6x CPU throttling the test may take long to see a placeholder, and a slow
#: view must not render on this timeout before the test releases `RENDER`.
RENDER_TIMEOUT = 120
#: A CI runner with the CPU slowed 6x, shared with other test workers, takes a while to paint.
THROTTLED_LOAD_TIMEOUT = 90000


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
        return pn.ui.Select(label="picker control", options=["kW", "MW"], value=self.unit)


@register(page=False, component=True, title="Slow chart")
class SlowChart(Viewer):
    """A chart that takes a while to create and to render."""

    unit = param.String(default=None, allow_None=True)

    def __init__(self, **params):
        time.sleep(CREATE_DELAY)
        super().__init__(**params)

    def __panel__(self):
        return SlowPane(pn.bind(lambda unit: f"slow chart in {unit}", self.param.unit))


#: How long after its chart a captioned chart's caption arrives.
CAPTION_DELAY = 1000


@register(
    page=False,
    component=True,
    title="Captioned chart",
    default_size={"width": 480, "height": 320},
)
class CaptionedChart(Viewer):
    """A Vega chart sized by its tile, below a caption of a few lines that arrives after it is drawn."""

    def __panel__(self):
        spec = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": [{"plant": p, "output": i + 1} for i, p in enumerate("ABCDEF")]},
            "mark": "bar",
            "encoding": {
                "x": {"field": "output", "type": "quantitative"},
                "y": {"field": "plant", "type": "nominal"},
                "color": {"field": "plant", "type": "nominal", "legend": {"orient": "bottom"}},
            },
            "width": "container",
            "height": "container",
        }
        caption = pn.ui.Typography("", variant="caption", margin=0)

        def fill():
            caption.object = " ".join(["Output in kW."] * 30)

        pn.state.add_periodic_callback(fill, period=CAPTION_DELAY, count=1)
        return pn.Column(
            caption,
            pn.pane.Vega(spec, sizing_mode="stretch_both", min_height=80),
            sizing_mode="stretch_both",
        )


COMPONENTS = {"Test/picker": Picker, "Test/slow": SlowChart, "Test/captioned": CaptionedChart}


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


def _open(page, report=False, apps=None):
    store, asset_id = _store(report)

    def factory():
        # Creating the charts takes past the default deadline; these check the held load.
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            load_hold_deadline=None,
        )
        if apps is not None:
            apps.append(app)
        return app

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{asset_id}", wait=False
    )


# Samples the page on every animation frame from before it loads: how many
# placeholders show and where each tile or report block on screen is, by its key.
RECORDER = """
(() => {
  window.__fdFrames = [];
  const deep = (root, selector, out = []) => {
    out.push(...root.querySelectorAll(selector));
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) { deep(el.shadowRoot, selector, out); }
    }
    return out;
  };
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 ? [r.x, r.y, r.width, r.height].map(Math.round) : null;
  };
  const shown = (selector) => deep(document, selector).filter(rect).length;
  const key = (el, i) => [...el.classList].find((c) => c.startsWith("__PREFIX__")) || `block-${i}`;
  // Laid out: the grid moves no tile and no box or bar moved in the last frames,
  // with *fonts* also all loaded in them. A font swapped in later shapes the text
  // again, which can move the bar's actions by a fraction of a pixel.
  window.__fdSettled = (fonts) => {
    const last = window.__fdFrames.slice(-10);
    const layouts = last.map((frame) => JSON.stringify([frame.boxes, frame.bar]));
    return (
      last.length === 10 && new Set(layouts).size === 1 && JSON.stringify(last[0].boxes) !== "{}" &&
      (!fonts || last.every((frame) => frame.fonts)) &&
      deep(document, ".muuri-item-positioning").length === 0
    );
  };
  const sample = () => {
    if (document.body) {
      const boxes = {};
      deep(document, ".flowdash-tile, .fd-report-node").forEach((el, i) => {
        // The grid keeps a tile transparent at its own height until it lays the tile out.
        const r = el.checkVisibility({opacityProperty: true}) && rect(el);
        if (r) { boxes[key(el, i)] = r; }
      });
      window.__fdFrames.push({
        page: shown(".__ASSET__"),
        views: shown(".__VIEW__"),
        rendered: deep(document, "*").some((el) => el.textContent === "slow chart in kW" && rect(el)),
        bar: deep(document, ".fd-edit-button").map(rect).find(Boolean) || null,
        boxes,
        fonts: document.fonts.status === "loaded",
      });
    }
    requestAnimationFrame(sample);
  };
  requestAnimationFrame(sample);
})();
"""
for _name, _value in {
    "__PREFIX__": TILE_KEY_PREFIX,
    "__VIEW__": VIEW_LOADING_CLASS,
    "__ASSET__": ASSET_LOADING_CLASS,
}.items():
    RECORDER = RECORDER.replace(_name, _value)


def _loads_in_place(page, container, gapless=True, fonts=False, timeout=DASHBOARD_LOAD_TIMEOUT):
    """Check the page shows its outputs loading in their places, then each view in its placeholder's.

    With *gapless*, also that a placeholder or a view is on screen in every frame in between.
    With *fonts*, the page counts as laid out only once its fonts have loaded.
    Returns the frames sampled and the first once the page was laid out.
    """
    placeholders = page.locator(f"{container} .{VIEW_LOADING_CLASS}")
    expect(placeholders.first).to_be_visible(timeout=timeout)
    expect(page.get_by_text("slow chart in kW")).to_have_count(0)
    # Once laid out, while the components are still created and the views not rendered.
    page.wait_for_function("(fonts) => window.__fdSettled(fonts)", arg=fonts, timeout=timeout)
    settled = page.evaluate("() => window.__fdFrames.length")
    RENDER.set()

    expect(page.get_by_text("slow chart in kW")).to_have_count(2, timeout=timeout)
    expect(placeholders).to_have_count(0)
    frames = page.evaluate("() => window.__fdFrames")

    # One page loading: never the placeholder of the whole page, and from the
    # first placeholder until the last view renders always a placeholder or a
    # view on screen. A block may hold its room a frame before its placeholder.
    assert not any(frame["page"] for frame in frames)
    first = next(i for i, frame in enumerate(frames) if frame["page"] or frame["views"])
    last = max(i for i, frame in enumerate(frames) if frame["views"])
    assert not gapless or all(
        frame["page"] or frame["views"] or frame["rendered"] for frame in frames[first : last + 1]
    )

    # The boxes the page laid out while loading stay where they are as the views fill them.
    before, after = frames[settled]["boxes"], frames[-1]["boxes"]
    assert before
    for key, box in before.items():
        assert key in after, key
        assert all(abs(a - b) <= 1 for a, b in zip(box, after[key], strict=True)), (
            key,
            box,
            after[key],
        )
    return frames, settled


def test_a_dashboard_shows_its_tiles_loading_where_its_views_render(page):
    page.add_init_script(RECORDER)
    _open(page)
    _loads_in_place(page, ".flowdash-tile")
    expect(page.get_by_text("picker control").first).to_be_visible()


def test_a_report_shows_its_blocks_loading_where_its_views_render(page):
    page.add_init_script(RECORDER)
    _open(page, report=True)
    _loads_in_place(page, ".flowdash-report")


@pytest.mark.parametrize("report", [False, True], ids=["dashboard", "report"])
def test_its_bar_is_on_screen_with_its_outputs_loading_on_a_slow_machine(page, report):
    """With the CPU 6x slower, the dashboard bar shows from the first frame with tiles or blocks, and stays put once laid out."""
    page.add_init_script(RECORDER)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 6})
    try:
        _open(page, report=report)
        # A throttled browser sharing the CPU with other test workers can paint a frame
        # between a placeholder and its view, which the unthrottled tests check.
        frames, settled = _loads_in_place(
            page,
            ".flowdash-report" if report else ".flowdash-tile",
            gapless=False,
            fonts=True,
            timeout=THROTTLED_LOAD_TIMEOUT,
        )
    finally:
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
    first = next(i for i, frame in enumerate(frames) if frame["boxes"])
    assert all(frame["bar"] for frame in frames[first:])
    # Laid out with the page, its actions stay where they are once the dashboard has loaded.
    assert len({tuple(frame["bar"]) for frame in frames[settled:]}) == 1


# Stops drawing a control, leaving its wrapper as it is before its widget has drawn.
HIDE_WIDGET = """
(wrapper) => [...wrapper.shadowRoot.children]
  .filter((child) => !["STYLE", "LINK"].includes(child.tagName))
  .forEach((child) => { child.style.display = "none"; })
"""


def test_a_control_has_its_room_before_its_widget_has_drawn(page):
    """A slow machine paints a control's wrapper before its widget: the tiles below may not move."""
    RENDER.set()
    _open(page)
    wrapper = page.locator(".fd-control-row")
    below = page.locator(".flowdash-tile").first
    expect(page.get_by_text("slow chart in kW")).to_have_count(2, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(wrapper.get_by_text("picker control").first).to_be_visible()
    drawn = []

    def settled():
        drawn.append(below.bounding_box()["y"])
        return len(drawn) >= 3 and len(set(drawn[-3:])) == 1

    wait_until(settled, page)
    wrapper.evaluate(HIDE_WIDGET)
    expect(wrapper.get_by_text("picker control").first).to_be_hidden()
    assert abs(below.bounding_box()["y"] - drawn[-1]) <= 1


# The box of each chart drawn in a tile and of the tile it is in.
CHART_BOXES = """
() => {
  const deep = (root, selector, out = []) => {
    out.push(...root.querySelectorAll(selector));
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) { deep(el.shadowRoot, selector, out); }
    }
    return out;
  };
  const box = (el) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  return deep(document, ".flowdash-tile").flatMap((tile) =>
    deep(tile.shadowRoot || tile, ".vega-embed > svg, .vega-embed > canvas").map((chart) => [box(chart), box(tile)])
  );
}
"""


def test_a_chart_fits_its_tile_once_the_dashboard_has_loaded(page):
    """A chart sized by its tile is drawn again once a caption arriving above it has shrunk its box.

    Bokeh can miss the change of the chart's box: its column updates the boxes
    of its children before their own resize observers run.
    """
    RENDER.set()
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Charts")
    model.items = [
        AssetItem(instance_id=f"chart{i}", component_id="Test/captioned", x=0, y=200 * i)
        for i in range(2)
    ]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS), store=store, notifications=False
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    expect(page.get_by_text("Output in kW.").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    def fits():
        charts = page.evaluate(CHART_BOXES)
        return len(charts) == 2 and all(
            chart[2] <= tile[2] + 1 and chart[3] <= tile[3] + 1 for chart, tile in charts
        )

    wait_until(fits, page, timeout=10000)


@pytest.mark.parametrize("report", [False, True], ids=["dashboard", "report"])
def test_edit_stays_disabled_during_first_render_then_opens_edit_mode(page, report):
    """Under 6x CPU throttling, Edit is disabled while the first view loads, and enters edit mode once it has."""
    apps = []
    cdp = page.context.new_cdp_session(page)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 6})
    release = None
    try:
        _open(page, report=report, apps=apps)
        edit = page.get_by_role("button", name="Edit", exact=True)
        expect(edit).to_be_visible(timeout=THROTTLED_LOAD_TIMEOUT)
        expect(edit).to_be_disabled()
        # The slow views render shortly, and Edit enables only once none is left loading.
        release = threading.Timer(0.5, RENDER.set)
        release.start()
        expect(edit).to_be_enabled(timeout=THROTTLED_LOAD_TIMEOUT)
        expect(page.locator(f".{VIEW_LOADING_CLASS}")).to_have_count(0)
        edit.click(timeout=THROTTLED_LOAD_TIMEOUT)
        wait_until(lambda: apps[0]._editor.editable, page, timeout=8000)
        expect(page.get_by_role("button", name="Done", exact=True)).to_be_visible(
            timeout=THROTTLED_LOAD_TIMEOUT
        )
    finally:
        if release is not None:
            release.cancel()
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})


#: Holds back `HeldChart`'s component until the test has seen the other charts.
HOLD = threading.Event()


@register(page=False, component=True, title="Quick chart")
class QuickChart(Viewer):
    unit = param.String(default=None, allow_None=True)

    def __panel__(self):
        return pn.ui.Typography(pn.bind(lambda unit: f"quick chart in {unit}", self.param.unit))


@register(page=False, component=True, title="Held chart")
class HeldChart(Viewer):
    """A chart whose query takes until the test releases `HOLD`."""

    unit = param.String(default=None, allow_None=True)

    @param.depends("unit", watch=True)
    def _query(self):
        HOLD.wait(RENDER_TIMEOUT)

    def __panel__(self):
        return pn.ui.Typography(pn.bind(lambda unit: f"held chart in {unit}", self.param.unit))


def test_past_its_load_hold_deadline_a_dashboard_shows_its_ready_charts_first(page):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Held plant")
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="first", component_id="Test/quick", x=300, y=0),
        AssetItem(instance_id="second", component_id="Test/quick", x=300, y=200),
        AssetItem(instance_id="held", component_id="Test/held", x=300, y=400),
    ]
    model.edges = [
        AssetEdge("picker", "picked", iid, "unit") for iid in ("first", "second", "held")
    ]
    store.save_asset(model)
    components = {"Test/picker": Picker, "Test/quick": QuickChart, "Test/held": HeldChart}

    def factory():
        return FlowDashApp(
            registry=normalize_components(components),
            store=store,
            notifications=False,
            load_hold_deadline=0.2,
        )

    HOLD.clear()
    try:
        serve_component(
            page,
            {"/": factory, "/asset/[^/]+": factory},
            suffix=f"/asset/{model.asset_id}",
            wait=False,
        )
        expect(page.get_by_text("quick chart in kW")).to_have_count(
            2, timeout=DASHBOARD_LOAD_TIMEOUT
        )
        expect(page.get_by_text("held chart in kW")).to_have_count(0)
        expect(page.locator(f".flowdash-tile .{VIEW_LOADING_CLASS}")).to_have_count(1)
    finally:
        HOLD.set()
    expect(page.get_by_text("held chart in kW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(f".flowdash-tile .{VIEW_LOADING_CLASS}")).to_have_count(0)
    expect(page.get_by_text("quick chart in kW")).to_have_count(2)


@register(page=False, component=True, tags=["transform", "filter"], title="Unit filter")
class UnitFilter(Viewer):
    unit = param.String(default=None, allow_None=True)

    @param.output(param.String)
    @param.depends("unit")
    def filtered(self):
        return self.unit

    def __panel__(self):
        return pn.ui.Typography("unit filter")


def test_past_its_load_hold_deadline_a_tile_shows_its_view_and_its_padding_in_one_message(page):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Filtered plant")
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="quick", component_id="Test/quick", x=300, y=0),
        AssetItem(instance_id="filter", component_id="Test/filter", x=300, y=200),
        AssetItem(instance_id="held", component_id="Test/held", x=600, y=200),
    ]
    model.edges = [
        AssetEdge("picker", "picked", "quick", "unit"),
        AssetEdge("picker", "picked", "filter", "unit"),
        AssetEdge("filter", "filtered", "held", "unit"),
    ]
    store.save_asset(model)
    components = {
        "Test/picker": Picker,
        "Test/quick": QuickChart,
        "Test/filter": UnitFilter,
        "Test/held": HeldChart,
    }

    def factory():
        return FlowDashApp(
            registry=normalize_components(components),
            store=store,
            notifications=False,
            load_hold_deadline=0,
        )

    recorder = PatchRecorder(page)
    HOLD.clear()
    try:
        serve_component(
            page,
            {"/": factory, "/asset/[^/]+": factory},
            suffix=f"/asset/{model.asset_id}",
            wait=False,
        )
        expect(page.get_by_text("quick chart in kW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        expect(page.locator(f".flowdash-tile .{VIEW_LOADING_CLASS}")).to_have_count(1)
    finally:
        HOLD.set()
    expect(page.get_by_text("held chart in kW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".flowdash-tile-noted")).to_have_count(1)
    recorder.settle()

    # The held chart's loading tile has no notes; its view arrives with its filter
    # note, which moves the view down, clear of the note floating in its corner.
    padded = [events for events in recorder.since(0) if _changes(events, "body_margin")]
    margins = [e["new"] for events in padded for e in _changes(events, "body_margin")]
    assert margins == [[32, 12, 12, 12]]
    for events in padded:
        assert _changes(events, "object"), [e.get("attr") for e in events]
        assert _changes(events, "notes"), [e.get("attr") for e in events]


def _changes(events, attr):
    return [e for e in events if e.get("attr") == attr]
