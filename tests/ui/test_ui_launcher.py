"""UI tests for the launcher: dashboard cards, their actions menu, filters and empty state."""

import json
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, AssetModel, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetStore
from panel_flowdash.auth import AuthConfig, resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.editor import export_model

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# Opening a dialog or menu after the page loaded can reach Bokeh as a model it
# already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Gauge", icon="speed")
def gauge(config):
    return "gauge"


def _user():
    return resolve_identity(AuthConfig()).user


def _serve(page, tmp_path, dashboards=(), *, pages=None):
    """Serve the app's launcher over a store holding *dashboards* (title, owner) pairs.

    The dashboards are stored as last edited one minute apart, the first most recently.
    """
    store = AssetStore(tmp_path / "launcher.db")
    for age, (title, owner) in enumerate(dashboards):
        model = store.create_asset(owner or _user(), title)
        model.items = [AssetItem(instance_id="g1", component_id="Test/gauge")]
        store.save_asset(model)
        with store._get_conn() as conn:
            conn.execute(
                "UPDATE assets SET updated_at = datetime('now', ?) WHERE asset_id = ?",
                (f"-{age} minutes", model.asset_id),
            )
    routes = FlowDashApp.build_routes(
        tmp_path,
        registry=normalize_components({"Test/gauge": gauge, **(pages or {})}),
        store=store,
        notifications=False,
    )
    serve_component(page, routes)
    return store


def _cards(page):
    return page.locator(".flowdash-dashboard-card")


def _open_menu(page, title):
    page.get_by_role("button", name=f"More actions for {title}").click()
    return page.get_by_role("menu")


def test_page_cards_share_a_row_on_desktop(page, tmp_path):
    @register(page=True, component=False, title="Overview")
    def overview(config):
        return "overview"

    @register(page=True, component=False, title="Forecast")
    def forecast(config):
        return "forecast"

    page.set_viewport_size({"width": 1280, "height": 800})
    _serve(page, tmp_path, pages={"Test/overview": overview, "Test/forecast": forecast})
    cards = page.locator(".flowdash-page-card")
    expect(cards.first).to_be_visible()
    expect(cards.nth(1)).to_be_visible()
    left, right = (card.bounding_box() for card in cards.all())
    assert left["y"] == right["y"]
    assert right["x"] - left["x"] - left["width"] == pytest.approx(16, abs=1)


def test_card_menu_lists_actions(page, tmp_path):
    _serve(page, tmp_path, [("Sales", None)])

    menu = _open_menu(page, "Sales")

    # Each item's text starts with its icon's ligature name. The card opens, so there is no Open.
    labels = [
        "Edit",
        "Rename",
        "Duplicate",
        "Share",
        "Download as file",
        "Download as YAML",
        "Delete",
    ]
    expect(menu.get_by_role("menuitem")).to_have_text(
        [re.compile(f"{label}$") for label in labels]
    )
    expect(menu.get_by_role("separator")).to_have_count(1)
    color = menu.get_by_role("menuitem", name="Delete").evaluate("e => getComputedStyle(e).color")
    edit_color = menu.get_by_role("menuitem", name="Edit").evaluate(
        "e => getComputedStyle(e).color"
    )
    assert color != edit_color


def test_duplicate_adds_a_card(page, tmp_path):
    store = _serve(page, tmp_path, [("Sales", None)])

    _open_menu(page, "Sales").get_by_role("menuitem", name="Duplicate").click()

    expect(_cards(page)).to_have_count(2)
    expect(_cards(page).get_by_text("Sales copy", exact=True)).to_be_visible()
    wait_until(lambda: "Sales copy" in [m.title for m in store.list_assets(_user())], page)


def test_download_saves_the_dashboard_file(page, tmp_path):
    store = _serve(page, tmp_path, [("Sales", None)])
    (model,) = store.list_assets(_user())

    for _ in range(2):
        with page.expect_download() as info:
            _open_menu(page, "Sales").get_by_role("menuitem", name="Download as file").click()
        download = info.value
        assert download.suggested_filename == "Sales.json"
        with open(download.path(), encoding="utf-8") as f:
            assert json.load(f) == export_model(model)


def test_rename_opens_rename_dialog(page, tmp_path):
    _serve(page, tmp_path, [("Sales", None)])

    _open_menu(page, "Sales").get_by_role("menuitem", name="Rename").click()

    expect(page.get_by_role("dialog")).to_be_visible()


def test_card_opens_dashboard(page, tmp_path):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    store = _serve(page, tmp_path, [("Sales", None)])
    (model,) = store.list_assets(_user())

    _cards(page).get_by_text("Sales", exact=True).click()

    wait_until(lambda: page.url.endswith(f"/asset/{model.asset_id}"), page)
    expect(page.get_by_text("gauge", exact=True)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(_cards(page)).to_have_count(0)
    # The breadcrumb is shown by the click and renamed by the load.
    expect(
        page.locator(
            'header.MuiAppBar-root nav.MuiBreadcrumbs-root [aria-current="page"] .nb-label'
        )
    ).to_have_text("Sales")
    assert errors == []


def test_filters_and_sort(page, tmp_path):
    _serve(page, tmp_path, [("beta", None), ("Alpha", "maya"), ("gamma", None)])
    titles = page.locator(".flowdash-dashboard-card .title")

    expect(page.get_by_role("button", name="All 3")).to_be_visible()
    expect(titles).to_have_text(["beta", "Alpha", "gamma"])

    page.get_by_role("button", name="Last edited").click()
    page.get_by_role("menuitem", name="Name", exact=True).click()
    expect(titles).to_have_text(["Alpha", "beta", "gamma"])

    page.get_by_role("button", name="Anyone").click()
    page.get_by_role("menuitem", name="Me", exact=True).click()
    expect(titles).to_have_text(["beta", "gamma"])

    page.get_by_role("button", name="Me", exact=True).click()
    page.get_by_role("menuitem", name="Shared with me", exact=True).click()
    expect(titles).to_have_text(["Alpha"])
    card = page.locator(".flowdash-dashboard-card")
    expect(card.locator(".meta")).to_have_text("Edited 1 minute ago")
    # Owners differ between the cards, so each card names its owner.
    expect(card.locator(".who")).to_contain_text("maya")


def _chip_boxes(page):
    chips = page.locator(".MuiChip-root")
    expect(chips).to_have_count(3)
    return [
        (chip.bounding_box(), chip.locator(".MuiChip-label").bounding_box())
        for chip in chips.all()
    ]


def test_filter_chips_line_up(page, tmp_path):
    _serve(page, tmp_path, [("beta", None), ("Alpha", "maya"), ("gamma", None)])
    selected = page.locator(".MuiChip-root").filter(has_text="All 3")
    expect(selected.locator(".MuiChip-icon")).to_be_visible()

    boxes = _chip_boxes(page)
    chips, labels = zip(*boxes, strict=True)
    assert {chip["height"] for chip in chips} == {chips[0]["height"]}
    centres = [label["y"] + label["height"] / 2 for label in labels]
    assert max(centres) - min(centres) <= 1
    icon = selected.locator(".MuiChip-icon").bounding_box()
    assert icon["height"] == 18
    assert abs(icon["y"] + icon["height"] / 2 - centres[0]) <= 1

    # Selecting another chip moves the check without shifting any chip.
    page.locator(".MuiChip-root").filter(has_text="Reports 0").click()
    expect(
        page.locator(".MuiChip-root").filter(has_text="Reports 0").locator(".MuiChip-icon")
    ).to_be_visible()
    wait_until(lambda: [box for box, _ in _chip_boxes(page)] == list(chips), page)


def test_list_view(page, tmp_path):
    _serve(page, tmp_path, [("Sales", None)])

    page.get_by_role("button", name="List view").click()

    row = page.locator(".flowdash-dashboard-card .card.row")
    expect(row).to_have_count(1)
    head = page.locator(".flowdash-browse-list-head")
    expect(head).to_have_text(re.compile("Name.*Kind.*Owner.*Last edited.*Sharing"))
    # One list with dividers: a rule under each row and no outline around it.
    assert row.evaluate("e => getComputedStyle(e.parentElement).borderTopWidth") == "0px"
    assert row.evaluate("e => getComputedStyle(e).borderBottomWidth") == "1px"
    # The list starts at the column's edge, as the header does.
    title = page.locator(".flowdash-browse-header h1").bounding_box()
    assert abs(row.bounding_box()["x"] - title["x"]) <= 1
    _open_menu(page, "Sales")
    expect(page.get_by_role("menuitem", name="Edit")).to_be_visible()


def test_long_title_does_not_reach_the_menu(page, tmp_path):
    title = "Fleet Repowering Candidates Across Texas and Oklahoma Wind Farms"
    _serve(page, tmp_path, [(title, None)])

    title_box = page.locator(".flowdash-dashboard-card .title").bounding_box()
    menu_box = page.get_by_role("button", name=f"More actions for {title}").bounding_box()

    assert title_box["x"] + title_box["width"] <= menu_box["x"]


def test_empty_state(page, tmp_path):
    _serve(page, tmp_path)

    empty = page.locator(".flowdash-launcher-empty")
    expect(empty).to_contain_text("No assets yet")
    # Nothing to filter yet, and New stays in the header, so the empty state has no buttons.
    expect(empty.get_by_role("button")).to_have_count(0)
    expect(page.locator(".flowdash-browse-search")).to_have_count(0)
    expect(page.locator(".flowdash-browse-count")).to_have_text("0")

    page.locator(".flowdash-browse-header").get_by_role("button", name="New").click()
    page.get_by_role("menuitem", name="Dashboard").click()

    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page.get_by_role("dialog")).to_contain_text("Create dashboard")


def test_import_a_file(page, tmp_path):
    store = _serve(page, tmp_path)
    model = AssetModel(
        asset_id="x",
        user_id="someone",
        title="Imported",
        items=[AssetItem(instance_id="g1", component_id="Test/gauge")],
    )
    content = json.dumps(export_model(model)).encode()

    page.get_by_role("button", name="New", exact=True).click()
    page.get_by_role("menuitem", name="Import a file").click()
    expect(page.get_by_role("dialog")).to_contain_text("Import a file")
    page.locator(".flowdash-import input[type=file]").set_input_files(
        {"name": "imported.json", "mimeType": "application/json", "buffer": content}
    )

    wait_until(lambda: [m.title for m in store.list_assets(_user())] == ["Imported"], page)
    (stored,) = store.list_assets(_user())
    wait_until(lambda: page.url.endswith(f"/asset/{stored.asset_id}"), page)
    expect(page.get_by_text("gauge", exact=True)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(_cards(page)).to_have_count(0)


def _models(page):
    return page.evaluate("() => Bokeh.documents[0].all_models.size")


def test_search_sort_and_toggle_add_no_models(page, tmp_path):
    _serve(page, tmp_path, [("beta", None), ("Alpha", "maya"), ("gamma", None)])
    titles = page.locator(".flowdash-dashboard-card .title")
    expect(titles).to_have_count(3)
    models = _models(page)

    search = page.locator(".flowdash-browse-search input")
    search.fill("A")
    expect(titles).to_have_text(["beta", "Alpha", "gamma"])
    search.fill("")
    # Typed one key at a time, so an echo of an older value would clobber the field.
    search.press_sequentially("alp")
    expect(search).to_have_value("alp")
    expect(titles).to_have_text(["Alpha"])
    search.fill("ALP")
    expect(titles).to_have_text(["Alpha"])
    page.locator(".flowdash-browse-search input").fill("nothing")
    no_match = page.locator(".flowdash-launcher-no-match")
    expect(no_match).to_contain_text("Nothing matches \u201cnothing\u201d")
    search.press("Escape")
    expect(titles).to_have_count(3)
    search.fill("nothing")
    no_match.get_by_role("button", name="Clear search").click()
    expect(titles).to_have_count(3)
    expect(search).to_have_value("")

    page.locator(".flowdash-browse-sort").click()
    page.get_by_role("menuitem", name="Name", exact=True).click()
    expect(titles).to_have_text(["Alpha", "beta", "gamma"])
    page.locator(".flowdash-browse-owner").click()
    page.get_by_role("menuitem", name="Me", exact=True).click()
    expect(titles).to_have_text(["beta", "gamma"])
    page.locator(".flowdash-browse-owner").click()
    page.get_by_role("menuitem", name="Shared with me", exact=True).click()
    expect(titles).to_have_text(["Alpha"])
    page.locator(".flowdash-browse-owner").click()
    page.get_by_role("menuitem", name="Anyone", exact=True).click()
    page.locator(".flowdash-browse-sort").click()
    page.get_by_role("menuitem", name="Last edited", exact=True).click()
    expect(titles).to_have_text(["beta", "Alpha", "gamma"])

    page.get_by_role("button", name="List view").click()
    expect(page.locator(".flowdash-dashboard-card .card.row")).to_have_count(3)
    page.get_by_role("button", name="Grid view").click()
    expect(titles).to_have_count(3)

    assert _models(page) == models


def test_arrow_keys_move_between_cards_and_enter_opens_one(page, tmp_path):
    _serve(page, tmp_path, [("Sales", None), ("Costs", None), ("Plans", None)])
    cards = page.locator(".flowdash-dashboard-card [role=button]")
    expect(cards).to_have_count(3)

    page.locator(".flowdash-browse-search input").press("ArrowDown")
    expect(cards.nth(0)).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(cards.nth(1)).to_be_focused()
    page.keyboard.press("End")
    expect(cards.nth(2)).to_be_focused()
    page.keyboard.press("Home")
    expect(cards.nth(0)).to_be_focused()
    # Only the focused card is a tab stop, then its menu button.
    assert [c.get_attribute("tabindex") for c in cards.all()] == ["0", "-1", "-1"]
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="More actions for Sales")).to_be_focused()

    cards.nth(1).focus()
    page.keyboard.press("Shift+F10")
    expect(page.get_by_role("menuitem", name="Edit")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)

    cards.nth(1).focus()
    page.keyboard.press("Enter")
    expect(page.locator(".header").get_by_role("button", name="Costs")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )


def test_on_a_phone_the_cards_stack_and_the_list_drops_its_columns(page, tmp_path):
    page.set_viewport_size({"width": 390, "height": 800})
    _serve(page, tmp_path, [("Sales", None), ("Costs", "maya")])
    cards = page.locator(".flowdash-dashboard-card")
    expect(cards).to_have_count(2)

    first, second = (card.bounding_box() for card in cards.all())
    assert first["x"] == second["x"] and second["y"] > first["y"]
    assert first["x"] + first["width"] <= 390
    search = page.locator(".flowdash-browse-search").bounding_box()
    assert search["width"] > 300

    page.get_by_role("button", name="List view").click()
    row = page.locator(".flowdash-dashboard-card .card.row").first
    expect(row.locator(".who")).to_be_hidden()
    expect(row.locator(".name")).to_be_visible()
