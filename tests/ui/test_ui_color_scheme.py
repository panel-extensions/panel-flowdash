"""UI tests that the app shell follows the browser's colour scheme until the user toggles it."""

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


def _serve(page, **options):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(instance_id="panel", component_id="Test/panel")]
    store.save_asset(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components({"Test/panel": panel}),
            store=store,
            notifications=False,
            **options,
        )
        apps.append(app)
        return app

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    _toggle(page).wait_for()
    return apps


def _toggle(page):
    return page.get_by_role("button", name="Toggle theme").filter(visible=True).first


DARK_BODY = "rgb(18, 18, 18)"
LIGHT_BODY = "rgb(255, 255, 255)"


def _expect_body(page, color):
    wait_until(
        lambda: page.evaluate("getComputedStyle(document.body).backgroundColor") == color, page
    )


def _dark(apps):
    return apps[-1]._page.dark_theme


def test_the_shell_follows_the_system_scheme_until_the_user_toggles(page):
    page.emulate_media(color_scheme="dark")
    apps = _serve(page)
    wait_until(lambda: _dark(apps) is True, page)
    _expect_body(page, DARK_BODY)

    page.emulate_media(color_scheme="light")
    wait_until(lambda: _dark(apps) is False, page)
    _expect_body(page, LIGHT_BODY)
    page.emulate_media(color_scheme="dark")
    wait_until(lambda: _dark(apps) is True, page)
    _expect_body(page, DARK_BODY)

    _toggle(page).click()
    wait_until(lambda: _dark(apps) is False, page)
    _expect_body(page, LIGHT_BODY)
    page.emulate_media(color_scheme="light")
    wait_until(lambda: apps[-1]._color_scheme.system_dark is False, page)
    page.emulate_media(color_scheme="dark")
    wait_until(lambda: apps[-1]._color_scheme.system_dark is True, page)
    assert _dark(apps) is False

    # The pick is kept on the next visit.
    page.reload()
    _toggle(page).wait_for()
    wait_until(
        lambda: (
            len(apps) == 2
            and apps[-1]._color_scheme.choice == "light"
            and apps[-1]._color_scheme.system_dark is True
        ),
        page,
    )
    assert _dark(apps) is False
    _expect_body(page, LIGHT_BODY)


def test_a_scheme_set_in_code_wins_over_the_system(page):
    page.emulate_media(color_scheme="dark")
    apps = _serve(page, page_options={"dark_theme": False})
    wait_until(lambda: apps[-1]._color_scheme.system_dark is True, page)
    assert _dark(apps) is False
