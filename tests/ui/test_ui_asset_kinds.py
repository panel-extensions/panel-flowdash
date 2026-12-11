"""UI tests for turning kinds of asset off in Admin > General."""

import getpass
import re
from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")

from playwright.sync_api import expect
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore, register
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE, load_project

from .util import serve_component, wait_for_page

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


def _model():
    async def stream(messages, info):
        yield "ok"

    return FunctionModel(stream_function=stream, model_name="answering")


@pytest.fixture
def ledger(monkeypatch):
    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    return ledger


def _store():
    me = getpass.getuser()
    store = MemoryAssetStore()
    dashboard = store.create_asset(me, "Fleet overview")
    chat = store.create_asset(me, "How many turbines are there?", kind=CHAT_KIND)
    report = store.create_asset(me, "Board deck", kind=REPORT_KIND)
    return store, dashboard, chat, report


def _serve(page, tmp_path, store, general="", path="/", width=1440):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n{general}")
    page.set_viewport_size({"width": width, "height": 900 if width > 600 else 844})
    routes = FlowDashApp.build_routes(
        registry=normalize_components({"Test/note": note}),
        project_dir=tmp_path,
        store=store,
        home="explore",
        agent=Agent(_model(), deps_type=FlowDashDeps),
        explore_agent=create_explore_agent(_model()),
    )
    serve_component(page, routes)
    if path != "/":
        _goto(page, path)


def _goto(page, path):
    route, _, query = path.partition("?")
    page.goto(urlparse(page.url)._replace(path=route or "/", query=query).geturl())
    wait_for_page(page)


def _rail(page, label):
    rail = page.get_by_role("navigation").filter(
        has=page.get_by_role("button", name="Home", exact=True)
    )
    return (
        rail.get_by_role("button", name=label, exact=True)
        .or_(rail.get_by_role("link", name=label, exact=True))
        .first
    )


def test_an_admin_turns_reports_off_and_they_disappear(page, tmp_path, ledger):
    store, _dashboard, _chat, report = _store()
    # Select the Reports chip on Browse first so we verify same-session refresh resets it.
    _serve(page, tmp_path, store, path="/?view=browse")
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
    page.locator(".flowdash-browse-kind").filter(has_text=re.compile(r"Reports 1$")).click()
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(1)

    _rail(page, "Admin").click()
    expect(page.locator(".flowdash-setting-reports")).to_be_visible()
    expect(_rail(page, "Reports")).to_be_visible()
    page.locator(".flowdash-setting-reports .MuiSwitch-root").click()
    page.get_by_role("button", name="Save").click()
    wait_until(
        lambda: (
            (load_project(tmp_path / PROJECT_FILE).get("general") or {}).get("reports") is False
        ),
        page,
    )
    # The admin's own rail follows at once.
    expect(_rail(page, "Reports")).to_have_count(0)
    expect(_rail(page, "Chats")).to_be_visible()

    # Client-side navigation back to Home's Browse view resets the stale Reports filter.
    _rail(page, "Home").click()
    page.locator(".flowdash-home-switch").get_by_role("button", name="Browse").click()
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
    expect(page.locator(".flowdash-browse-kind")).to_have_text(
        [re.compile("All 2$"), re.compile("Dashboards 1$"), re.compile("Chats 1$")]
    )
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(2)
    expect(page.locator(".flowdash-report-card")).to_have_count(0)
    page.locator(".flowdash-browse-header .flowdash-browse-new").click()
    items = page.get_by_role("menu").get_by_role("menuitem")
    expect(items.first).to_be_visible()
    labels = [text.strip() for text in items.all_inner_texts()]
    assert not any(label.endswith("Report") for label in labels), labels
    page.keyboard.press("Escape")

    # Its page and its assets go to Home, which says why.
    for path in ("/reports", f"/asset/{report.asset_id}"):
        _goto(page, path)
        wait_until(lambda: urlparse(page.url).path == "/", page, timeout=10000)
        expect(page.get_by_text("Reports are turned off in this app.").first).to_be_visible()

    # Turning reports on again brings the report back.
    _rail(page, "Admin").click()
    expect(page.locator(".flowdash-setting-reports")).to_be_visible()
    page.locator(".flowdash-setting-reports .MuiSwitch-root").click()
    page.get_by_role("button", name="Save").click()
    expect(_rail(page, "Reports")).to_be_visible()
    _rail(page, "Reports").click()
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Reports")
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(1)


def test_dashboards_off_hides_dashboards_everywhere_and_admin_keeps_one_kind(
    page, tmp_path, ledger
):
    store, dashboard, _chat, _report = _store()
    _serve(page, tmp_path, store, general="  dashboards: false\n", path="/?view=browse")
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
    expect(_rail(page, "Dashboards")).to_have_count(0)
    expect(_rail(page, "Chats")).to_be_visible()
    expect(_rail(page, "Reports")).to_be_visible()
    expect(page.locator(".flowdash-browse-kind")).to_have_text(
        [re.compile("All 2$"), re.compile("Reports 1$"), re.compile("Chats 1$")]
    )
    expect(page.locator(".flowdash-dashboard-card")).to_have_count(2)
    page.locator(".flowdash-browse-header .flowdash-browse-new").click()
    items = page.get_by_role("menu").get_by_role("menuitem")
    expect(items.first).to_be_visible()
    labels = [text.strip() for text in items.all_inner_texts()]
    assert not any(label.endswith("Dashboard") for label in labels), labels
    page.keyboard.press("Escape")

    # Command palette does not list the disabled dashboard or the Dashboards page entry.
    page.keyboard.press("ControlOrMeta+k")
    palette_dialog = page.get_by_role("dialog", name="Command palette")
    expect(palette_dialog).to_be_visible()
    expect(palette_dialog.get_by_text("Fleet overview")).to_have_count(0)
    expect(palette_dialog.get_by_text("All dashboards")).to_have_count(0)
    page.keyboard.press("Escape")

    # Opening /dashboards or a dashboard's URL goes Home with a notice.
    for path in ("/dashboards", f"/asset/{dashboard.asset_id}"):
        _goto(page, path)
        wait_until(lambda: urlparse(page.url).path == "/", page, timeout=10000)
        expect(page.get_by_text("Dashboards are turned off in this app.").first).to_be_visible()

    # Admin refuses to turn off the remaining two kinds at once.
    _rail(page, "Admin").click()
    expect(page.locator(".flowdash-setting-chats")).to_be_visible()
    page.locator(".flowdash-setting-chats .MuiSwitch-root").click()
    page.locator(".flowdash-setting-reports .MuiSwitch-root").click()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Keep at least one kind of asset on.").first).to_be_visible()
    general = load_project(tmp_path / PROJECT_FILE).get("general") or {}
    assert general.get("chats") is not False and general.get("reports") is not False


@pytest.mark.parametrize("width", [1440, 390])
def test_without_chats_home_is_browse_without_the_switch(page, tmp_path, ledger, width):
    store, _dashboard, chat, _report = _store()
    _serve(page, tmp_path, store, general="  chats: false\n", width=width)
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
    expect(page.locator(".flowdash-home-switch")).to_be_hidden()
    expect(page.locator(".flowdash-home-composer")).to_have_count(0)
    expect(page.locator(".flowdash-browse-header .flowdash-browse-count")).to_have_text("2")
    if width > 600:
        expect(_rail(page, "Dashboards")).to_be_visible()
        expect(_rail(page, "Reports")).to_be_visible()
        expect(_rail(page, "Chats")).to_have_count(0)

    _goto(page, f"/asset/{chat.asset_id}")
    wait_until(lambda: urlparse(page.url).path == "/", page, timeout=10000)
    expect(page.locator(".flowdash-browse-header h1")).to_have_text("Browse")
