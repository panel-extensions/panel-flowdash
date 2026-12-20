"""UI tests that the URL path follows the page shown, with Back, Forward, reload and deep links."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash.app import FlowDashApp
from panel_flowdash.component_library import normalize_components
from panel_flowdash.routing import trailing_slash_redirect
from tests._helpers.ui.header import _store
from tests._helpers.ui.view_header import COMPONENTS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, wait_for_page

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TITLE = "Routed"


def _serve(page, suffix="/", prefix=""):
    store, dash = _store(TITLE)
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS), store=store, notifications=False
    )
    responses = []
    page.on("response", lambda response: responses.append(response))
    _, port = serve_component(
        page,
        routes,
        suffix=prefix + suffix.format(dash=dash),
        prefix=prefix,
        extra_patterns=[trailing_slash_redirect()],
    )
    return dash, port, responses


def _path(page):
    return urlparse(page.url).path


def _expect_home(page):
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(
        1, timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(page.locator(".flowdash-tile")).to_have_count(0)


def _expect_dashboard(page):
    expect(page.locator(".flowdash-tile").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(0)


def _open_from_home(page, dash, prefix=""):
    page.locator(".flowdash-dashboard-card").get_by_text(TITLE, exact=True).click()
    wait_until(lambda: _path(page) == f"{prefix}/asset/{dash}", page, timeout=10000)
    _expect_dashboard(page)


def _resources(responses, prefix=""):
    found = [r for r in responses if "/static/" in r.url]
    for response in found:
        path = urlparse(response.url).path
        assert path.startswith(f"{prefix}/static/"), f"{path} is not under the app's root"
        assert response.status < 400, f"{response.status} {path}"
    return found


def test_a_deep_link_opens_its_page(page):
    _serve(page, "/asset/{dash}")

    _expect_dashboard(page)


def test_opening_a_page_puts_its_path_in_the_url(page):
    dash, _, _ = _serve(page)
    _expect_home(page)

    _open_from_home(page, dash)


def test_back_and_forward_move_between_the_pages_opened(page):
    dash, _, _ = _serve(page)
    _expect_home(page)
    _open_from_home(page, dash)

    page.go_back()
    wait_until(lambda: _path(page) == "/", page)
    _expect_home(page)

    page.go_forward()
    wait_until(lambda: _path(page) == f"/asset/{dash}", page)
    _expect_dashboard(page)


def test_back_leaves_edit_mode_and_forward_returns_to_it(page):
    dash, _, _ = _serve(page, "/asset/{dash}")
    _expect_dashboard(page)

    page.get_by_role("button", name="Edit").click()
    wait_until(lambda: "edit=true" in urlparse(page.url).query, page)
    expect(page.get_by_role("button", name="Done")).to_be_visible()

    page.go_back()
    wait_until(lambda: urlparse(page.url).query == "", page)
    expect(page.get_by_role("button", name="Edit")).to_be_visible()

    page.go_forward()
    wait_until(lambda: "edit=true" in urlparse(page.url).query, page)
    expect(page.get_by_role("button", name="Done")).to_be_visible()
    assert _path(page) == f"/asset/{dash}"


def test_a_reload_keeps_the_page_navigated_to(page):
    dash, _, _ = _serve(page)
    _expect_home(page)
    _open_from_home(page, dash)

    page.reload(wait_until="domcontentloaded")
    wait_for_page(page)

    assert _path(page) == f"/asset/{dash}"
    _expect_dashboard(page)


def test_a_path_no_page_serves_is_not_found(page):
    _, port, _ = _serve(page)
    _expect_home(page)

    response = page.goto(f"http://127.0.0.1:{port}/nowhere/at/all", wait_until="domcontentloaded")

    assert response.status == 404
    expect(page.get_by_text("This page does not exist")).to_be_visible(timeout=10000)


def _go_home(page):
    page.get_by_role("button", name="Home", exact=True).first.click()


def test_the_resources_of_a_nested_path_load_from_the_root_after_navigation(page):
    dash, _, responses = _serve(page, "/asset/{dash}")
    _expect_dashboard(page)

    _go_home(page)
    wait_until(lambda: _path(page) == "/", page)
    _expect_home(page)
    _open_from_home(page, dash)

    assert _resources(responses)


def test_a_prefix_is_kept_in_every_path(page):
    dash, _, responses = _serve(page, "/asset/{dash}", prefix="/fd")
    _expect_dashboard(page)

    _go_home(page)
    wait_until(lambda: _path(page) == "/fd", page)
    _expect_home(page)
    _open_from_home(page, dash, prefix="/fd")

    page.go_back()
    wait_until(lambda: _path(page) == "/fd", page)
    _expect_home(page)
    page.reload(wait_until="domcontentloaded")
    wait_for_page(page)
    _expect_home(page)
    assert _resources(responses, prefix="/fd")


@pytest.mark.parametrize("prefix", ["", "/fd"])
def test_a_deep_link_with_a_trailing_slash_renders_its_page(page, prefix):
    dash, _, responses = _serve(page, "/asset/{dash}/", prefix=prefix)

    _expect_dashboard(page)
    assert _path(page) == f"{prefix}/asset/{dash}"
    assert _resources(responses, prefix=prefix)


def test_back_to_a_path_with_a_trailing_slash_keeps_forward(page):
    dash, _, _ = _serve(page, "/", prefix="/fd")
    _expect_home(page)
    _open_from_home(page, dash, prefix="/fd")
    entries = page.evaluate("history.length")

    page.go_back()
    _expect_home(page)
    assert page.evaluate("history.length") == entries
    page.go_forward()
    wait_until(lambda: _path(page) == f"/fd/asset/{dash}", page)
    _expect_dashboard(page)
