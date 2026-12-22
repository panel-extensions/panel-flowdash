"""UI tests that FlowDash works the same on the server's root and under a URL prefix."""

import getpass
import json
import re
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import PROJECT_FILE, FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.routing import trailing_slash_redirect
from panel_flowdash.turns import AssetTurn
from tests._helpers.ui.view_header import COMPONENTS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, wait_for_page

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

PREFIXES = ["", "/w/x"]

# Every link on the page, across shadow roots, as written in its href.
_HREFS = """() => {
  const found = []
  const walk = (root) => root.querySelectorAll("*").forEach((el) => {
    if (el.tagName === "A" && el.getAttribute("href")) found.push(el.getAttribute("href"))
    if (el.shadowRoot) walk(el.shadowRoot)
  })
  walk(document)
  return found
}"""


def _serve(page, tmp_path, prefix, path="/"):
    # A project with settings beyond its admins, so no page redirects to the setup wizard.
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\ntheme:\n  title: Fleet\n"
    )
    me = resolve_identity().user
    store = MemoryAssetStore()
    assets = {
        "dashboard": store.create_asset(me, "Plant"),
        "report": store.create_asset(me, "Board deck", kind=REPORT_KIND),
        "chat": store.create_asset(me, "Turbine growth", kind=CHAT_KIND),
    }
    chat = assets["chat"]
    chat.turns = [AssetTurn(id="t1", actor=me, question="Turbine growth", summary="Up 12%.")]
    store.save_asset(chat)
    routes = FlowDashApp.build_routes(
        registry=normalize_components(COMPONENTS),
        store=store,
        project_dir=tmp_path,
        chats=True,
        notifications=False,
    )
    responses = []
    page.on("response", lambda response: responses.append(response))
    serve_component(
        page,
        routes,
        suffix=prefix + path,
        prefix=prefix,
        extra_patterns=[trailing_slash_redirect()],
    )
    return {kind: model.asset_id for kind, model in assets.items()}, responses


def _path(page):
    return urlparse(page.url).path


def _goto(page, prefix, path):
    origin = urlparse(page.url)._replace(path="", query="", fragment="").geturl()
    page.goto(f"{origin}{prefix}{path}")
    wait_for_page(page)


def _current_crumb(page):
    return page.locator("nav.MuiBreadcrumbs-root").locator('[aria-current="page"] .nb-label')


def _cards(page):
    return page.locator(".flowdash-dashboard-card")


def _expect_under(page, prefix, responses):
    expect(page.get_by_text("This page does not exist")).to_have_count(0)
    links = [href for href in page.evaluate(_HREFS) if href.startswith("/")]
    assert links
    for href in links:
        assert href == prefix or href.startswith(f"{prefix}/"), f"{href} leaves {prefix!r}"
    host = urlparse(page.url).netloc
    for response in responses:
        if urlparse(response.url).netloc != host:
            continue
        path = urlparse(response.url).path
        assert path.startswith(f"{prefix}/"), f"{path} is not under {prefix!r}"
        assert response.status < 400, f"{response.status} {path}"


@pytest.mark.parametrize("prefix", PREFIXES)
def test_every_page_opens_from_its_link(page, tmp_path, prefix):
    ids, responses = _serve(page, tmp_path, prefix)
    expect(_cards(page).first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    _expect_under(page, prefix, responses)

    for kind, title in (("dashboard", "Plant"), ("report", "Board deck")):
        _goto(page, prefix, f"/asset/{ids[kind]}")
        expect(_current_crumb(page)).to_have_text(title, timeout=DASHBOARD_LOAD_TIMEOUT)
        _expect_under(page, prefix, responses)

    _goto(page, prefix, f"/asset/{ids['chat']}")
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    _expect_under(page, prefix, responses)

    _goto(page, prefix, "/admin/general")
    expect(page.locator(".flowdash-admin")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    _expect_under(page, prefix, responses)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_back_and_forward_keep_the_prefix(page, tmp_path, prefix):
    ids, _ = _serve(page, tmp_path, prefix)
    _cards(page).get_by_text("Plant", exact=True).click()
    wait_until(lambda: _path(page) == f"{prefix}/asset/{ids['dashboard']}", page)
    expect(_current_crumb(page)).to_have_text("Plant", timeout=DASHBOARD_LOAD_TIMEOUT)

    page.get_by_role("button", name="Admin").click()
    wait_until(lambda: _path(page).startswith(f"{prefix}/admin"), page)
    expect(page.locator(".flowdash-admin")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    page.go_back()
    wait_until(lambda: _path(page) == f"{prefix}/asset/{ids['dashboard']}", page)
    expect(_current_crumb(page)).to_have_text("Plant", timeout=DASHBOARD_LOAD_TIMEOUT)
    page.go_back()
    wait_until(lambda: _path(page).rstrip("/") == prefix, page)
    expect(_cards(page).first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.go_forward()
    wait_until(lambda: _path(page) == f"{prefix}/asset/{ids['dashboard']}", page)
    expect(_current_crumb(page)).to_have_text("Plant", timeout=DASHBOARD_LOAD_TIMEOUT)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_the_site_name_links_to_the_apps_home(page, tmp_path, prefix):
    _serve(page, tmp_path, prefix, "/admin")
    expect(page.locator(".flowdash-admin")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    page.locator(".header .site").click()
    wait_until(lambda: _path(page).rstrip("/") == prefix, page)
    expect(_cards(page).first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_the_share_link_and_download_work_under_the_prefix(page, tmp_path, prefix):
    ids, _ = _serve(page, tmp_path, prefix)
    origin = urlparse(page.url)._replace(path="", query="", fragment="").geturl()

    page.get_by_role("button", name="More actions for Plant").click()
    page.get_by_role("menu").get_by_role("menuitem", name="Share").click()
    dialog = page.get_by_role("dialog")
    link = f"{origin}{prefix}/asset/{ids['dashboard']}"
    expect(dialog.get_by_label("Link")).to_have_value(link)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()

    with page.expect_download() as info:
        page.get_by_role("button", name="More actions for Plant").click()
        page.get_by_role("menu").get_by_role("menuitem", name="Download as file").click()
    assert info.value.suggested_filename == "Plant.json"
    with open(info.value.path(), encoding="utf-8") as f:
        assert json.load(f)["title"] == "Plant"

    page.goto(link)
    wait_for_page(page)
    expect(_current_crumb(page)).to_have_text("Plant", timeout=DASHBOARD_LOAD_TIMEOUT)
    assert re.fullmatch(rf"{re.escape(prefix)}/asset/\w+", _path(page))


def _serve_two(page, tmp_path, prefix, path):
    me = resolve_identity().user
    routes, ids = {}, {}
    for name in ("a", "b"):
        project = tmp_path / name
        project.mkdir()
        (project / PROJECT_FILE).write_text(
            f"general:\n  admins: [{getpass.getuser()}]\ntheme:\n  title: Fleet {name}\n"
        )
        store = MemoryAssetStore()
        ids[name] = store.create_asset(me, f"Plant {name}").asset_id
        routes.update(
            FlowDashApp.build_routes(
                registry=normalize_components(COMPONENTS),
                store=store,
                project_dir=project,
                notifications=False,
                mount=f"/{name}",
                url_prefix=prefix,
            )
        )
    responses = []
    page.on("response", lambda response: responses.append(response))
    serve_component(
        page,
        routes,
        suffix=prefix + path,
        prefix=prefix,
        subpaths=True,
        extra_patterns=[trailing_slash_redirect()],
    )
    return ids, responses


def _expect_mounted(page, prefix, mount, responses):
    # Links stay in the app's mount; Panel's resources are the server's, under its prefix.
    _expect_under(page, f"{prefix}{mount}", [])
    host = urlparse(page.url).netloc
    for response in responses:
        if urlparse(response.url).netloc != host:
            continue
        path = urlparse(response.url).path
        assert path == prefix or path.startswith(f"{prefix}/"), f"{path} leaves {prefix!r}"
        assert response.status < 400, f"{response.status} {path}"


@pytest.mark.parametrize("prefix", PREFIXES)
def test_two_apps_in_one_server_each_stay_on_their_mount(page, tmp_path, prefix):
    ids, responses = _serve_two(page, tmp_path, prefix, "/a")
    expect(_cards(page).get_by_text("Plant a", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(_cards(page).get_by_text("Plant b", exact=True)).to_have_count(0)
    _expect_mounted(page, prefix, "/a", responses)

    _cards(page).get_by_text("Plant a", exact=True).click()
    wait_until(lambda: _path(page) == f"{prefix}/a/asset/{ids['a']}", page)
    expect(_current_crumb(page)).to_have_text("Plant a", timeout=DASHBOARD_LOAD_TIMEOUT)
    _expect_mounted(page, prefix, "/a", responses)
    page.go_back()
    wait_until(lambda: _path(page).rstrip("/") == f"{prefix}/a", page)
    expect(_cards(page).first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    page.go_forward()
    wait_until(lambda: _path(page) == f"{prefix}/a/asset/{ids['a']}", page)
    expect(_current_crumb(page)).to_have_text("Plant a", timeout=DASHBOARD_LOAD_TIMEOUT)

    responses.clear()
    _goto(page, prefix, "/b/dashboards")
    expect(_cards(page).get_by_text("Plant b", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(_cards(page).get_by_text("Plant a", exact=True)).to_have_count(0)
    _expect_mounted(page, prefix, "/b", responses)
    _cards(page).get_by_text("Plant b", exact=True).click()
    wait_until(lambda: _path(page) == f"{prefix}/b/asset/{ids['b']}", page)
    page.go_back()
    wait_until(lambda: _path(page) == f"{prefix}/b/dashboards", page)
    expect(_cards(page).get_by_text("Plant b", exact=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
