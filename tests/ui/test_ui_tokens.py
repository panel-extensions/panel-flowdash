"""UI tests that the design tokens reach every component and follow the colour scheme."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Panel")
def panel(config):
    return "panel tile"


def _serve(page):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(instance_id="panel", component_id="Test/panel")]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components({"Test/panel": panel}),
            store=store,
            notifications=False,
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    toggle = page.get_by_role("button", name="Toggle theme").filter(visible=True).first
    toggle.wait_for()
    return toggle


def _root(page, *names):
    return page.evaluate(
        "names => names.map(n => getComputedStyle(document.documentElement)"
        ".getPropertyValue(n).trim())",
        list(names),
    )


def test_the_tokens_reach_components_inside_shadow_roots(page):
    page.emulate_media(color_scheme="light")
    toggle = _serve(page)
    assert _root(page, "--fd-space-5", "--fd-radius-md") == ["16px", "8px"]
    inside = toggle.evaluate(
        "el => ['--fd-space-5', '--fd-text-md'].map(n => getComputedStyle(el).getPropertyValue(n).trim())"
    )
    assert inside == ["16px", "0.8125rem"]


def test_colour_tokens_follow_the_scheme(page):
    page.emulate_media(color_scheme="light")
    toggle = _serve(page)
    muted, mui_muted, card, paper = _root(
        page,
        "--fd-muted",
        "--mui-palette-text-secondary",
        "--fd-surface-card",
        "--mui-palette-background-paper",
    )
    assert muted == mui_muted
    assert card == paper

    toggle.click()
    wait_until(lambda: _root(page, "--fd-muted", "--mui-palette-text-secondary")[0] != muted, page)
    dark_muted, dark_mui_muted, dark_card, page_bg = _root(
        page,
        "--fd-muted",
        "--mui-palette-text-secondary",
        "--fd-surface-card",
        "--mui-palette-background-default",
    )
    assert dark_muted == dark_mui_muted
    assert dark_card == page_bg
