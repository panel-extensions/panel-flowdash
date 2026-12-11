"""UI tests that the browser tab's title names the page shown and the app."""

import getpass
import re

import pytest

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# A click on a dialog that opened after the page loaded can reach Bokeh as a
# model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


REGISTRY = normalize_components({"Test/note": note})


def _store_with(title, owner=None, kind=None):
    store = MemoryAssetStore()
    kwargs = {"kind": kind} if kind else {}
    model = store.create_asset(owner or resolve_identity().user, title, **kwargs)
    model.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
    store.save_asset(model)
    return store, model.asset_id


def test_the_tab_title_follows_navigation_the_theme_and_renames(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\ntheme:\n  title: LUAD Targets\n"
    )
    store, asset_id = _store_with("Cell atlas")
    routes = FlowDashApp.build_routes(
        tmp_path, registry=REGISTRY, store=store, notifications=False
    )
    serve_component(page, routes, suffix="/")
    expect(page).to_have_title("LUAD Targets")

    page.get_by_text("Cell atlas", exact=True).first.click()
    expect(page).to_have_url(re.compile(f"/asset/{asset_id}$"))
    expect(page).to_have_title("Cell atlas · LUAD Targets")

    page.get_by_role("button", name="Admin").click()
    expect(page).to_have_title("General · Admin · LUAD Targets", timeout=10000)

    page.locator(".flowdash-admin-nav").get_by_role("button", name="Theme").click()
    expect(page).to_have_title("Theme · Admin · LUAD Targets", timeout=10000)
    title = page.locator(".flowdash-setting-title input")
    title.fill("Tumour Atlas")
    title.press("Tab")
    page.get_by_role("button", name="Save").click()
    expect(page).to_have_title("Theme · Admin · Tumour Atlas")

    page.get_by_role("button", name="Home", exact=True).last.click()
    expect(page).to_have_title("Tumour Atlas", timeout=10000)
    page.get_by_text("Cell atlas", exact=True).first.click()
    expect(page).to_have_title("Cell atlas · Tumour Atlas", timeout=10000)

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Settings").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Name").fill("Lung atlas")
    dialog.get_by_role("button", name="Save settings").click()
    expect(page).to_have_title("Lung atlas · Tumour Atlas")


def _served_title(page):
    """The ``<title>`` of the HTML the server sent for the current URL."""
    html = page.request.get(page.url).text()
    return re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()


@pytest.mark.parametrize(
    ("project", "serve_title", "expected"),
    [
        ("", None, "FlowDash"),
        ("theme:\n  title: LUAD Targets\n", None, "LUAD Targets"),
        ("", "Host App", "Host App"),
        ("theme:\n  title: LUAD Targets\n", "Host App", "LUAD Targets"),
    ],
    ids=["default", "project", "host", "project-over-host"],
)
def test_pn_serve_routes_title_the_tab_after_the_app(
    page, tmp_path, project, serve_title, expected
):
    if project:
        (tmp_path / PROJECT_FILE).write_text(project)
    store, asset_id = _store_with("Cell atlas")
    routes = FlowDashApp.build_routes(
        tmp_path, registry=REGISTRY, store=store, notifications=False
    )
    kwargs = {"title": serve_title} if serve_title else {}
    serve_component(page, routes, suffix=f"/asset/{asset_id}", **kwargs)
    expect(page).to_have_title(f"Cell atlas · {expected}")
    assert _served_title(page) == expected


def test_an_apps_default_title_names_the_tab_until_the_theme_names_it(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    routes = FlowDashApp.build_routes(
        tmp_path,
        registry=REGISTRY,
        store=MemoryAssetStore(),
        notifications=False,
        default_title="Lumen",
    )
    serve_component(page, routes, suffix="/admin/theme")
    expect(page).to_have_title("Theme · Admin · Lumen", timeout=10000)

    title = page.locator(".flowdash-setting-title input")
    expect(title).to_have_value("")
    expect(title).to_have_attribute("placeholder", "Lumen")
    title.fill("Wind Platform")
    title.press("Tab")
    page.get_by_role("button", name="Save").click()
    expect(page).to_have_title("Theme · Admin · Wind Platform")

    title.fill("")
    title.press("Tab")
    page.get_by_role("button", name="Save").click()
    expect(page).to_have_title("Theme · Admin · Lumen")


def test_the_tab_title_follows_navigation_without_the_rail(page, tmp_path):
    store, asset_id = _store_with("Cell atlas")
    routes = FlowDashApp.build_routes(
        tmp_path, registry=REGISTRY, store=store, notifications=False, nav_variant="left"
    )
    serve_component(page, routes, suffix=f"/asset/{asset_id}")
    expect(page).to_have_title("Cell atlas · FlowDash")

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Settings").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Name").fill("Lung atlas")
    dialog.get_by_role("button", name="Save settings").click()
    expect(page).to_have_title("Lung atlas · FlowDash")

    page.goto(page.url.split("/asset/")[0] + "/reports")
    expect(page).to_have_title("Reports · FlowDash", timeout=10000)

    page.goto(page.url.split("/reports")[0] + "/browse")
    expect(page).to_have_title("FlowDash", timeout=10000)


def test_a_chat_titles_the_tab_after_the_chat(page, tmp_path):
    store, chat_id = _store_with("Turbine growth", kind=CHAT_KIND)
    routes = FlowDashApp.build_routes(
        tmp_path, registry=REGISTRY, store=store, notifications=False, chats=True
    )
    serve_component(page, routes, suffix=f"/asset/{chat_id}")
    expect(page).to_have_title("Turbine growth · FlowDash", timeout=10000)


@pytest.mark.parametrize(
    ("project", "kind"),
    [("permissions:\n  default_allow: false\n", None), ("", CHAT_KIND)],
    ids=["unshared-dashboard", "someone-elses-chat"],
)
def test_the_tab_never_names_an_asset_the_visitor_cannot_open(page, tmp_path, project, kind):
    if project:
        (tmp_path / PROJECT_FILE).write_text(project)
    store, asset_id = _store_with("Secret plan", owner="ana", kind=kind)
    routes = FlowDashApp.build_routes(
        tmp_path, registry=REGISTRY, store=store, notifications=False, chats=True
    )
    serve_component(page, routes, suffix=f"/asset/{asset_id}")
    expect(page.get_by_text("Secret plan")).to_have_count(0)
    expect(page).to_have_title("FlowDash")
    assert _served_title(page) == "FlowDash"
