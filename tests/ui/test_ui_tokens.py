"""UI tests that the design tokens reach every component and follow the colour scheme."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import brightness, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Panel")
def panel(config):
    return "panel tile"


def _serve(page, **params):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(instance_id="panel", component_id="Test/panel")]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components({"Test/panel": panel}),
            store=store,
            notifications=False,
            **params,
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


_COLOURS = {
    "page": "var(--fd-surface-page)",
    "card": "var(--fd-surface-card)",
    "overlay": "var(--fd-surface-overlay)",
    "paper": "var(--mui-palette-background-paper)",
}


def _colours(page, *names):
    """The colours the surface tokens resolve to on the page, as computed backgrounds."""
    return page.evaluate(
        """(values) => values.map((value) => {
            const el = document.createElement("div");
            el.style.backgroundColor = value;
            document.body.appendChild(el);
            const color = getComputedStyle(el).backgroundColor;
            el.remove();
            return color;
        })""",
        [_COLOURS[name] for name in names],
    )


def _radius(page, name):
    return page.evaluate(
        """name => {
            const el = document.createElement('div');
            el.style.borderRadius = `var(${name})`;
            document.body.appendChild(el);
            const value = getComputedStyle(el).borderTopLeftRadius;
            el.remove();
            return value;
        }""",
        name,
    )


def test_the_tokens_reach_components_inside_shadow_roots(page):
    page.emulate_media(color_scheme="light")
    toggle = _serve(page)
    assert _root(page, "--fd-space-5") == ["16px"]
    assert _radius(page, "--fd-radius-md") == "8px"
    space, text = toggle.evaluate(
        "el => ['--fd-space-5', '--fd-text-md'].map(n => getComputedStyle(el).getPropertyValue(n).trim())"
    )
    assert space == "16px"
    assert text.endswith("rem")
    assert float(text.removesuffix("rem")) == 0.8125


def test_radii_follow_the_corner_radius_setting(page):
    _serve(page, page_options={"theme_config": {"shape": {"borderRadius": 8}}})
    radii = [_radius(page, f"--fd-radius-{k}") for k in ("sm", "md", "lg")]
    assert radii == ["8px", "16px", "24px"]


def test_colour_tokens_follow_the_scheme(page):
    page.emulate_media(color_scheme="light")
    toggle = _serve(page)
    muted, mui_muted = _root(page, "--fd-muted", "--mui-palette-text-secondary")
    assert muted == mui_muted
    # On light mode's white paper a raised surface is the paper itself.
    card, overlay, paper = (brightness(c) for c in _colours(page, "card", "overlay", "paper"))
    assert card == overlay == paper == 255

    toggle.click()
    wait_until(lambda: _root(page, "--fd-muted", "--mui-palette-text-secondary")[0] != muted, page)
    dark_muted, dark_mui_muted = _root(page, "--fd-muted", "--mui-palette-text-secondary")
    assert dark_muted == dark_mui_muted
    # In dark mode each raised surface is lighter than the one it sits on.
    page_bg, card, overlay = (brightness(c) for c in _colours(page, "page", "card", "overlay"))
    assert page_bg < card < overlay
