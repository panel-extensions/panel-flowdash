"""UI tests that the Report view scrolls below its controls, its contents list in view beside it."""

import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

PROSE = " ".join(["The plant ran steadily through the month, within its planned band."] * 6)


@register(page=False, component=True, title="Panel", default_size={"width": 600, "height": 360})
def panel(config):
    return "panel tile"


def serve_long_report(page, sections=30, width=1600, height=900, scheme="light"):
    """Serve a dashboard with a control and a report of *sections* headed sections in the app shell."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": height})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id="level", component_id="Widgets/Slider", config={"label": "Level"}),
        AssetItem(instance_id="panel", component_id="Test/panel", x=300),
    ]
    blocks = []
    for i in range(sections):
        blocks += [{"heading": f"Section {i + 1}"}, {"text": PROSE}]
    model.report = {"title": "Plant review", "blocks": blocks}
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components({"Test/panel": panel}),
            store=store,
            notifications=False,
            page_options={"dark_theme": scheme == "dark"},
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.get_by_text("panel tile").first.wait_for(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.get_by_role("button", name="Report", exact=True).click()
    expect(page.locator(".fd-report-title")).to_have_text("Plant review")


def _contents(page):
    return page.locator("nav.fd-contents-list")


def _side(page):
    return page.locator(".fd-report-side")


def _active(page):
    return _contents(page).locator(".fd-contents-item.fd-active")


def _in_view(page, locator):
    """Whether *locator* lies wholly below the controls and inside the window."""
    box = locator.bounding_box()
    controls = page.locator(".fd-report-controls").bounding_box()
    viewport = page.viewport_size
    return (
        box is not None
        and box["y"] >= controls["y"] + controls["height"] - 1
        and box["y"] + box["height"] <= viewport["height"] + 1
    )


def test_scrolling_the_report_keeps_its_contents_in_view(page):
    serve_long_report(page)
    contents = _contents(page)
    expect(contents).to_be_visible()
    expect(_active(page)).to_have_text("Section 1")
    assert _in_view(page, _side(page))
    controls = page.locator(".fd-report-controls").bounding_box()
    scroller = page.locator(".fd-report-scroll")

    page.mouse.move(800, 600)
    page.mouse.wheel(0, 4000)
    wait_until(lambda: scroller.evaluate("el => el.scrollTop") > 3000, page)
    # The report scrolled, not the page: the controls and the contents list stay where they were.
    assert page.evaluate("() => document.scrollingElement.scrollTop") == 0
    assert page.locator(".fd-report-controls").bounding_box() == controls
    assert _in_view(page, _side(page))
    wait_until(lambda: _active(page).inner_text() not in ("", "Section 1"), page)

    # The list is longer than the space beside the report: it scrolls itself, to keep the
    # marked section in view and, at the end of the report, its last item.
    assert _side(page).evaluate("el => el.scrollHeight > el.clientHeight")
    assert _in_view(page, _active(page))
    page.mouse.wheel(0, 100000)
    expect(_active(page)).to_have_text("Section 30")
    assert _in_view(page, _active(page))
    assert page.locator(".fd-report-controls").bounding_box() == controls

    # A click scrolls its section to the top of the report and marks it.
    contents.locator(".fd-contents-item", has_text="Section 7").click()
    heading = page.locator(".fd-report-article").get_by_text("Section 7", exact=True)
    wait_until(lambda: _in_view(page, heading), page)
    expect(_active(page)).to_have_text("Section 7")
    assert page.evaluate("() => document.scrollingElement.scrollTop") == 0


def test_the_marked_contents_item_has_a_bar_and_its_label_stays_in_line(page):
    serve_long_report(page)
    expect(_active(page)).to_have_text("Section 1")
    active = _active(page)
    other = (
        _contents(page).locator(".fd-contents-item").filter(has_text=re.compile(r"^Section 2$"))
    )

    def edge(item):
        box = item.bounding_box()
        clip = {"x": box["x"], "y": box["y"] + box["height"] / 2, "width": 2, "height": 1}
        return page.screenshot(clip=clip)

    assert edge(active) != edge(other)
    # The label itself, padding and any border left out: a bar that took space would move it.
    text_x = "el => { const r = document.createRange(); r.selectNodeContents(el); return r.getBoundingClientRect().left; }"
    assert active.evaluate(text_x) == other.evaluate(text_x)
