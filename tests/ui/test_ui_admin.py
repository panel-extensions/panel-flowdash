"""UI tests for the admin view at /admin."""

import getpass
import logging
import re
from urllib.parse import urlparse

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore, RoutingAssetStore, register
from panel_flowdash.admin import access, kit
from panel_flowdash.admin.ai import AISettings
from panel_flowdash.admin.page import admin_sections
from panel_flowdash.ai import ledger_for
from panel_flowdash.app import FlowDashApp
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE, load_project

from ..fake_sources import FakeRegistry
from .util import brightness, past_right_edge, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _serve(page, tmp_path, suffix="/admin", admin=True, store=None, registry=None, **params):
    store = store if store is not None else MemoryAssetStore()
    if admin:
        (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")

    def factory():
        return FlowDashApp(
            registry=registry or {},
            project_dir=tmp_path,
            store=store,
            notifications=False,
            include_builtin_components=False,
            **params,
        )

    routes = {
        "/": factory,
        "/components": factory,
        "/admin": factory,
        "/admin/[^/]+": factory,
        "/asset/[^/]+": factory,
        "/dash/[^/]+": factory,
    }
    serve_component(page, routes, suffix=suffix)


def _rail(page, label):
    # Within the rail: the admin section list repeats some labels, e.g. Components.
    rail = page.get_by_role("navigation").filter(
        has=page.get_by_role("button", name="Home", exact=True)
    )
    return (
        rail.get_by_role("button", name=label, exact=True)
        .or_(rail.get_by_role("link", name=label, exact=True))
        .first
    )


def test_admin_cells_load_one_external_sheet_after_navigation(page):
    def app():
        show = pn.ui.Button(label="Show cells")
        column = pn.Column(show)
        show.on_click(
            lambda event: column.extend([kit.cell(kit.chip("First")), kit.cell("Second")])
        )
        return column

    serve_component(page, {"app": app}, prefix="/dash", suffix="/dash/app")
    # The browser can already be on a deeper route when it receives the first cell.
    page.evaluate("history.pushState({}, '', '/dash/asset/abc')")
    with page.expect_response(
        re.compile(r"/dash/static/extensions/panel-flowdash/css/admin-kit\.css\?v=[0-9a-f]+$")
    ) as response:
        page.get_by_role("button", name="Show cells").click()
    assert response.value.ok
    chip = page.get_by_text("First", exact=True)
    expect(chip).to_have_css("display", "inline-block")
    assert not chip.evaluate(
        "el => [...el.getRootNode().querySelectorAll('style')].some(s => s.textContent.includes('.k .chip'))"
    )


def test_the_admin_link_claims_the_admin_view(page, tmp_path, monkeypatch):
    monkeypatch.delenv(access.TOKEN_ENV, raising=False)
    access.reset_admin_token()
    token = access.admin_token()
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    _serve(page, tmp_path, suffix=f"/#token={token}", admin=False)

    admin = _rail(page, "Admin")
    expect(admin).to_be_visible()
    assert admin.bounding_box()["y"] < _rail(page, "Help").bounding_box()["y"]
    # The fragment is gone from the address bar and was never sent to the server.
    wait_until(lambda: "token" not in page.url, page)
    assert not [url for url in requests if token in url]
    user = getpass.getuser()
    assert load_project(tmp_path / PROJECT_FILE).get("general") == {"admins": [f"local:{user}"]}

    admin.click()
    wait_until(lambda: urlparse(page.url).path == "/admin", page)
    expect(page.locator(".flowdash-admin-content")).to_contain_text("General")
    expect(page.locator(".flowdash-setting-admins")).to_contain_text(user)
    assert "token" not in page.url

    page.locator(".flowdash-admin-nav").get_by_role("button", name="Theme").click()
    wait_until(lambda: urlparse(page.url).path == "/admin/theme", page)
    expect(page.locator(".flowdash-admin-content")).to_contain_text("Colour scheme")
    expect(page.locator(".flowdash-theme-preview")).to_be_visible()
    access.reset_admin_token()


def test_a_wrong_token_is_refused(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin#token=wrong", admin=False)
    expect(page.get_by_text("You don't have access to Admin")).to_be_visible()
    expect(_rail(page, "Help")).to_be_visible()
    expect(_rail(page, "Admin")).to_have_count(0)
    assert not (tmp_path / PROJECT_FILE).exists()


def test_save_writes_the_project_file_and_shows_field_errors(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/theme")
    save = page.get_by_role("button", name="Save")
    expect(save).to_be_disabled()

    field = page.locator(".flowdash-setting-primary_color input")
    field.fill("teal")
    field.press("Enter")
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    save.click()
    row = page.locator(".flowdash-setting-primary_color")
    expect(row.get_by_role("alert")).to_contain_text("is a hex colour")
    assert "theme" not in load_project(tmp_path / PROJECT_FILE)

    field.fill("#006D77")
    field.press("Enter")
    save.click()
    expect(page.get_by_text("All changes saved")).to_be_visible()
    expect(row.get_by_role("alert")).to_have_count(0)
    assert load_project(tmp_path / PROJECT_FILE).get("theme") == {"primary_color": "#006D77"}


def test_settings_set_in_code_are_locked(page, tmp_path):
    _serve(
        page,
        tmp_path,
        suffix="/admin/theme",
        title="Wind",
        settings_sources={"title": "__init__.py"},
    )
    row = page.locator(".flowdash-setting-title")
    expect(row).to_contain_text("title in __init__.py")
    expect(row.locator("input")).to_be_disabled()
    expect(row.locator("input")).to_have_value("Wind")


def test_locked_edit_workspace_shows_split(page, tmp_path):
    _serve(
        page,
        tmp_path,
        editor_options={"mode": "dashboard", "split": True},
        settings_sources={"editor_options": "__init__.py"},
    )
    row = page.locator(".flowdash-setting-edit_workspace")
    expect(row).to_contain_text("editor_options in __init__.py")
    split = row.get_by_role("button", name="Split", exact=True)
    expect(split).to_be_disabled()
    expect(split).to_have_attribute("aria-pressed", "true")


def test_leaving_with_unsaved_settings_asks_first(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/general")
    page.locator(".flowdash-setting-tile_titles .MuiSwitch-root").click()
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    _rail(page, "Components").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("General settings")
    dialog.get_by_role("button", name="Save and leave").click()
    wait_until(lambda: urlparse(page.url).path == "/components", page)
    assert load_project(tmp_path / PROJECT_FILE).get("general")["tile_titles"] is True


SECRET = "sk-or-v1-typed-in-the-browser-0123456789"


def test_a_key_typed_in_the_dialog_is_stored_encrypted_and_never_sent_back(
    page, tmp_path, monkeypatch, caplog
):
    from panel_flowdash.secret_store import KEY_ENV, fernet_key, resolve_secret

    pytest.importorskip("cryptography")
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    sent = []

    async def fetch(url, headers):
        # The key is tested after saving; answer for OpenRouter rather than calling it.
        sent.append(headers.get("Authorization"))
        return 200, "OK"

    monkeypatch.setattr("panel_flowdash.ai._fetch", fetch)
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "ai:\n  models:\n    - id: openrouter:ibm/granite\n      label: Granite\n"
    )
    _serve(page, tmp_path, suffix="/admin/ai", admin=False)
    card = page.locator(".flowdash-admin-provider-openrouter")
    expect(card).to_contain_text("Not set up")
    card.get_by_role("button", name="Set up").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Replace the OpenRouter key")
    dialog.get_by_text("Read the key from an environment variable").click()
    dialog.get_by_label("API key").fill(SECRET)
    dialog.get_by_role("button", name="Save key").click()
    expect(dialog).to_be_hidden()

    def stored():
        ai = load_project(tmp_path / PROJECT_FILE).get("ai") or {}
        return (ai.get("providers") or {}).get("openrouter", {}).get("api_key")

    wait_until(lambda: isinstance(stored(), dict), page)
    assert resolve_secret(stored()) == SECRET
    assert SECRET not in (tmp_path / PROJECT_FILE).read_text()
    expect(card).to_contain_text(f"ends in {SECRET[-4:]}")
    expect(card).to_contain_text("Connected")
    assert sent == [f"Bearer {SECRET}"]
    assert SECRET not in page.content()
    card.get_by_role("button", name="Replace key").click()
    expect(dialog.get_by_label("API key")).to_have_value("")
    assert SECRET not in caplog.text


@pytest.mark.parametrize("with_key", [False, True])
def test_with_sign_in_a_key_is_stored_only_with_flowdash_secret_key(
    page, tmp_path, monkeypatch, with_key
):
    from panel_flowdash.secret_store import KEY_ENV, fernet_key

    pytest.importorskip("cryptography")
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    monkeypatch.setattr("panel_flowdash.admin.ai.has_sign_in", lambda identity: True)
    if with_key:
        monkeypatch.setenv(KEY_ENV, fernet_key())
    else:
        monkeypatch.delenv(KEY_ENV, raising=False)
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "ai:\n  models:\n    - id: openrouter:ibm/granite\n      label: Granite\n"
    )
    _serve(page, tmp_path, suffix="/admin/ai", admin=False)
    card = page.locator(".flowdash-admin-provider-openrouter")
    card.get_by_role("button", name="Set up").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Replace the OpenRouter key")
    switch = dialog.get_by_text("Read the key from an environment variable")
    note = dialog.get_by_text("Set FLOWDASH_SECRET_KEY to store keys encrypted")
    if with_key:
        expect(switch).to_be_visible()
        expect(note).to_have_count(0)
    else:
        expect(note).to_be_visible()
        expect(switch).to_be_hidden()
        expect(dialog.get_by_label("API key")).to_be_hidden()
        expect(dialog.get_by_role("textbox", name="Variable")).to_be_visible()


def test_an_approval_rule_added_on_the_agent_tab_is_saved(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/permissions")
    page.get_by_role("tab", name="Agent").click()
    rules = page.locator(".flowdash-admin-rules")
    expect(rules).to_contain_text("save_dashboard")
    page.get_by_placeholder("Tool, e.g. run_sql").fill("run_sql")
    page.get_by_role("button", name="Add rule").click()
    expect(rules).to_contain_text("run_sql")
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_text("All changes saved")).to_be_visible()
    permissions = load_project(tmp_path / PROJECT_FILE).get("permissions")
    assert permissions == {"approval_rules": [{"tool": "run_sql"}]}


def test_a_project_file_whose_permissions_cannot_be_read_denies_access(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text("permissions:\n  default_allow: false\n<<<<<<< HEAD\n")
    _serve(page, tmp_path, suffix="/", admin=False)
    expect(page.get_by_text("Access is denied.")).to_be_visible()
    expect(page.get_by_text("cannot be read")).to_be_visible()


@register(page=False, component=True, title="Turbine Map", tags=["map"])
def turbine_map(config):
    return "turbine map"


@register(page=False, component=True, title="Image", tags=["media"])
def image(config):
    return "image"


REGISTRY = normalize_components({"Views/turbine_map": turbine_map, "Views/image": image})


def _components(tmp_path):
    return load_project(tmp_path / PROJECT_FILE).get("components")


def test_turning_a_component_off_hides_it_from_the_component_list(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/components", registry=REGISTRY)
    table = page.locator(".flowdash-admin-components")
    expect(table).to_contain_text("Turbine Map")
    page.locator(".flowdash-admin-row-views-image .MuiSwitch-root").click()
    wait_until(lambda: _components(tmp_path) == {"Views/image": {"enabled": False}}, page)
    expect(page.locator(".filter-off")).to_contain_text("Off 1")

    _rail(page, "Components").click()
    wait_until(lambda: urlparse(page.url).path == "/components", page)
    cards = page.locator(".flowdash-gallery-card")
    expect(cards.filter(has_text="Turbine Map")).to_have_count(1)
    expect(cards.filter(has_text="Image")).to_have_count(0)


def test_the_component_drawer_saves_who_needs_approval(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/components", registry=REGISTRY)
    page.locator(".flowdash-admin-row-views-turbine-map").get_by_text("Turbine Map").click()
    drawer = page.locator(".flowdash-admin-component-drawer")
    expect(drawer).to_be_visible()
    expect(drawer).to_contain_text("Views/turbine_map")
    expect(drawer).to_contain_text("No presets")
    drawer.locator(".MuiSwitch-root").click()
    drawer.get_by_role("button", name="Done").click()
    expect(drawer).to_be_hidden()
    wait_until(lambda: _components(tmp_path) == {"Views/turbine_map": {"approval": True}}, page)
    expect(page.locator(".flowdash-admin-row-views-turbine-map")).to_contain_text("Approval")


def _dashboards(*specs):
    store = MemoryAssetStore()
    models = [store.create_asset(owner, title) for owner, title in specs]
    return store, models


def _row(page, model):
    return page.locator(f".flowdash-admin-row-{model.asset_id}")


@pytest.mark.parametrize("routing", [True, False])
def test_assets_show_their_store_only_with_routing(page, tmp_path, routing):
    local, (a,) = _dashboards(("ana", "Sales forecast"))
    if not routing:
        _serve(page, tmp_path, suffix="/admin/assets", store=local)
        expect(_row(page, a)).to_contain_text("Sales forecast")
        expect(_row(page, a)).not_to_contain_text("Store:")
        return
    shared, (b,) = _dashboards(("ben", "Fleet overview"))
    store = RoutingAssetStore({"local": local, "shared": shared}, [{"default": "shared"}])
    _serve(page, tmp_path, suffix="/admin/assets", store=store)
    expect(page.get_by_text("Stores: local, shared")).to_be_visible()
    expect(_row(page, a)).to_contain_text("Store: local")
    expect(_row(page, b)).to_contain_text("Store: shared")


def test_bulk_delete_asks_first_and_deletes_for_everyone(page, tmp_path):
    store, (a, b, keep) = _dashboards(("ana", "Fleet"), ("bo", "Old ops"), ("cy", "Keep"))
    _serve(page, tmp_path, suffix="/admin/assets", store=store)
    for model in (a, b):
        _row(page, model).locator("input[type=checkbox]").check()
    bulk = page.locator(".flowdash-admin-bulk")
    expect(bulk).to_contain_text("2 selected")

    bulk.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Delete 2 assets?")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    assert len(store._all_assets()) == 3

    bulk.get_by_role("button", name="Delete").click()
    dialog.get_by_role("button", name="Delete 2 assets").click()
    expect(_row(page, a)).to_have_count(0)
    expect(_row(page, keep)).to_be_visible()
    assert [m.asset_id for m in store._all_assets()] == [keep.asset_id]
    expect(page.locator(".flowdash-admin-assets-section")).to_contain_text(
        f"{getpass.getuser()} deleted"
    )


def test_change_owner_and_prune_history_from_the_bulk_bar(page, tmp_path):
    store, (model,) = _dashboards(("ana", "Fleet"))
    for i in range(5):
        store.append_history(
            model.asset_id,
            {"type": "ARTIFACT_PUBLISHED", "value": "x", "metadata": {"version_id": f"v{i}"}},
        )
    _serve(page, tmp_path, suffix="/admin/assets", store=store)
    row = _row(page, model)
    expect(row).to_contain_text("ana")
    row.locator("input[type=checkbox]").check()
    bulk = page.locator(".flowdash-admin-bulk")

    bulk.get_by_role("button", name="Change owner").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("New owner").fill("bo")
    dialog.get_by_role("button", name="Change owner").click()
    expect(dialog).to_be_hidden()
    wait_until(lambda: store.get_owner(model.asset_id) == "bo", page)
    expect(row).to_contain_text("bo")

    row.locator("input[type=checkbox]").check()
    bulk.get_by_role("button", name="Prune history").click()
    dialog.get_by_label("Versions to keep").fill("2")
    dialog.get_by_role("button", name="Prune history").click()
    expect(dialog).to_be_hidden()
    wait_until(lambda: len(store.load_history(model.asset_id)) == 2, page)


def test_a_row_menu_action_duplicates_the_dashboard(page, tmp_path):
    store, (fleet,) = _dashboards(("ana", "Fleet"))
    _serve(page, tmp_path, suffix="/admin/assets", store=store)

    _row(page, fleet).locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-duplicate").click()

    expect(page.locator(".flowdash-admin-assets-section")).to_contain_text("Fleet copy")
    wait_until(lambda: len(store._all_assets()) == 2, page)


def _people(tmp_path):
    return (load_project(tmp_path / PROJECT_FILE).get("permissions") or {}).get("people")


def test_the_people_table_saves_groups_the_assistant_switch_and_removal(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/permissions")
    page.get_by_placeholder("User name").fill("dana")
    page.get_by_placeholder("User name").press("Enter")
    row = page.locator(".flowdash-admin-people .flowdash-admin-row-dana")
    expect(row).to_be_visible()

    row.locator(".fd-cell-groups input").fill("analysts")
    row.locator(".fd-cell-groups input").press("Enter")
    row.get_by_label("Assistant for dana").click()
    expect(row.get_by_label("Assistant for dana")).not_to_be_checked()
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    wait_until(
        lambda: _people(tmp_path) == {"dana": {"groups": ["analysts"], "assistant": False}}, page
    )

    row.locator(".fd-table-button-remove").click()
    expect(row).to_have_count(0)
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: _people(tmp_path) is None, page)


def test_on_a_phone_a_new_group_is_given_to_a_person_without_enter(page, tmp_path):
    page.set_viewport_size({"width": PHONE, "height": 844})
    _serve(page, tmp_path, suffix="/admin/permissions")
    page.get_by_placeholder("User name").fill("dana")
    page.get_by_role("button", name="Add person").click()
    row = page.locator(".flowdash-admin-people .flowdash-admin-row-dana")
    expect(row).to_be_visible()

    add = page.locator(".flowdash-people-add-group button")
    expect(add).to_be_disabled()
    page.get_by_placeholder("New group").click()
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Input.imeSetComposition", {"text": "analysts", "selectionStart": 8, "selectionEnd": 8}
    )
    expect(add).to_be_enabled()
    expect(add).to_be_in_viewport(ratio=1)
    add.click()
    expect(page.get_by_placeholder("New group")).to_have_value("")

    row.locator(".fd-cell-groups input").click()
    page.get_by_role("option", name="analysts").click()
    expect(row.locator(".fd-cell-groups .MuiChip-label")).to_have_text(["analysts"])
    expect(page.get_by_text("Unsaved changes")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: _people(tmp_path) == {"dana": {"groups": ["analysts"]}}, page)


def _admin_groups(tmp_path):
    return (load_project(tmp_path / PROJECT_FILE).get("permissions") or {}).get("admin_groups")


def test_on_a_phone_an_admin_group_is_added_with_the_button_beside_its_field(page, tmp_path):
    page.set_viewport_size({"width": PHONE, "height": 844})
    _serve(page, tmp_path, suffix="/admin/permissions")
    setting = page.locator(".flowdash-setting-admin_groups")
    field = setting.get_by_placeholder("Add a group")
    add = setting.locator(".flowdash-names-add button")
    expect(add).to_be_disabled()
    field_box, add_box = field.bounding_box(), add.bounding_box()
    assert abs(field_box["y"] + field_box["height"] / 2 - add_box["y"] - add_box["height"] / 2) < 2
    assert add_box["x"] + add_box["width"] <= PHONE

    # A phone keyboard holds the word being typed as an open composition; Enter then is dropped.
    field.click()
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "ops", "selectionStart": 3, "selectionEnd": 3})
    expect(add).to_be_enabled()
    add.click()
    expect(setting.locator(".MuiChip-label")).to_have_text(["ops"])
    expect(field).to_have_value("")
    expect(add).to_be_disabled()
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: _admin_groups(tmp_path) == ["ops"], page)


def test_on_a_phone_enter_still_adds_an_admin_group(page, tmp_path):
    page.set_viewport_size({"width": PHONE, "height": 844})
    _serve(page, tmp_path, suffix="/admin/permissions")
    setting = page.locator(".flowdash-setting-admin_groups")
    field = setting.get_by_placeholder("Add a group")
    field.fill("eng")
    field.press("Enter")
    expect(setting.locator(".MuiChip-label")).to_have_text(["eng"])
    expect(field).to_have_value("")
    page.get_by_role("button", name="Save").click()
    wait_until(lambda: _admin_groups(tmp_path) == ["eng"], page)


def test_download_yaml_asks_first_and_is_logged(page, tmp_path):
    store, (model,) = _dashboards(("ana", "Fleet"))
    _serve(page, tmp_path, suffix="/admin/assets", store=store)
    _row(page, model).locator("input[type=checkbox]").check()
    bulk = page.locator(".flowdash-admin-bulk")

    bulk.get_by_role("button", name="Download YAML").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Download 1 asset as YAML?")
    expect(dialog).to_contain_text("admin log")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    section = page.locator(".flowdash-admin-assets-section")
    expect(section).not_to_contain_text("downloaded")

    bulk.get_by_role("button", name="Download YAML").click()
    with page.expect_download() as info:
        dialog.get_by_role("button", name="Download", exact=True).click()
    assert info.value.suggested_filename.endswith(".yaml")
    expect(dialog).to_be_hidden()
    expect(section).to_contain_text(f"{getpass.getuser()} downloaded Fleet")


def test_without_sign_in_admin_is_refused_to_a_proxied_visitor(page, tmp_path):
    # Behind a reverse proxy that is not trusted, no visitor counts as local.
    page.set_extra_http_headers({"X-Forwarded-For": "203.0.113.5"})
    _serve(page, tmp_path, suffix="/admin/general")
    expect(page.get_by_text("Admin opens only on the server's machine")).to_be_visible()
    expect(_rail(page, "Admin")).to_have_count(0)
    expect(page.locator(".flowdash-admin")).to_have_count(0)


def test_someone_who_is_not_an_admin_cannot_open_the_dashboards_section(page, tmp_path):
    store, _models = _dashboards(("ana", "Secret plans"))
    (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [someone-else]\n")
    _serve(page, tmp_path, suffix="/admin/assets", admin=False, store=store)
    expect(page.get_by_text("You don't have access to Admin")).to_be_visible()
    expect(page.get_by_text("Secret plans")).to_have_count(0)


@pytest.mark.filterwarnings("ignore:The /admin/dashboards route:FutureWarning")
def test_the_kind_filter_lists_chats_and_the_old_route_opens_assets(page, tmp_path):
    store, (dash,) = _dashboards(("ana", "Fleet"))
    chat = store.create_asset("ana", "Wind question", kind="chat")
    _serve(page, tmp_path, suffix="/admin/dashboards", store=store)
    # The old route redirects in the browser, so wait for the URL rather than read it once.
    expect(page).to_have_url(re.compile(r"/admin/assets$"))
    expect(_row(page, dash)).to_be_visible()
    expect(_row(page, chat)).to_have_count(0)
    page.locator(".kind-filter").get_by_role("combobox").click()
    page.get_by_role("option", name="Chats").click()
    expect(_row(page, chat)).to_be_visible()
    expect(_row(page, dash)).to_have_count(0)


@pytest.mark.filterwarnings("ignore:The /dash/<id> route:FutureWarning")
def test_an_old_dash_link_opens_the_dashboard_at_its_asset_route(page, tmp_path):
    store, (dash,) = _dashboards((getpass.getuser(), "Fleet"))
    _serve(page, tmp_path, suffix=f"/dash/{dash.asset_id}", store=store)
    expect(page).to_have_url(
        f"{urlparse(page.url).scheme}://{urlparse(page.url).netloc}/asset/{dash.asset_id}"
    )
    expect(page.get_by_text("Fleet", exact=True).filter(visible=True).first).to_be_visible()


PHONE = 390
TABLES = ["flowdash-admin-table-body", "fd-table-body"]


def _fits(page):
    """Wait until nothing reaches past the window's right edge, outside the tables that scroll."""
    try:
        wait_until(lambda: past_right_edge(page, TABLES) == [], page)
    except TimeoutError:
        pass  # The assert below fails with the elements that still overflow.
    assert past_right_edge(page, TABLES) == []


_HORIZONTAL_SCROLL = """() => {
  const walk = (root, pred) => {
    for (const el of root.querySelectorAll("*")) {
      if (pred(el)) return el;
      if (el.shadowRoot) {
        const hit = walk(el.shadowRoot, pred);
        if (hit) return hit;
      }
    }
    return null;
  };
  const content = walk(document, (el) => el.classList?.contains("flowdash-admin-content"));
  const mainScroll = walk(document, (el) => el.classList?.contains("main-scroll"));
  const rect = content ? content.getBoundingClientRect() : null;
  return {
    docScrollWidth: document.documentElement.scrollWidth,
    mainScrollWidth: mainScroll ? mainScroll.scrollWidth : null,
    mainClientWidth: mainScroll ? mainScroll.clientWidth : null,
    contentWidth: rect ? rect.width : null,
    contentScrollWidth: content ? content.scrollWidth : null,
    contentClientWidth: content ? content.clientWidth : null,
  };
}"""


def _assert_fits_phone(page, section_name):
    _fits(page)
    metrics = page.evaluate(_HORIZONTAL_SCROLL)
    assert metrics["docScrollWidth"] <= PHONE, f"{section_name}: {metrics}"
    assert metrics["mainScrollWidth"] <= metrics["mainClientWidth"], f"{section_name}: {metrics}"
    assert metrics["contentWidth"] <= PHONE + 1, f"{section_name}: {metrics}"
    assert metrics["contentScrollWidth"] <= PHONE, f"{section_name}: {metrics}"
    assert metrics["contentScrollWidth"] <= metrics["contentClientWidth"], (
        f"{section_name}: {metrics}"
    )


@pytest.mark.parametrize("docked", [False, True], ids=["page", "docked"])
def test_every_admin_section_fits_a_phone(page, tmp_path, docked):
    page.set_viewport_size({"width": PHONE, "height": 844})
    store, _models = _dashboards(("ana", "Fleet overview across every site"), ("bo", "Old ops"))
    # With a model, Admin is docked inside AgentDrawer; the source registry mounts Sources too.
    _serve(
        page,
        tmp_path,
        suffix="/admin/general",
        registry=REGISTRY,
        store=store,
        source_registry=FakeRegistry(used=["Sales overview"]),
        **({"agent_models": ["test"]} if docked else {}),
    )
    content = page.locator(".flowdash-admin-content")
    expect(content).to_be_visible()
    # The section list gives way to the breadcrumb's menu, and a wide table scrolls inside its box.
    trail = page.locator("nav.MuiBreadcrumbs-root")
    title = content.locator("h5").first

    for index, section in enumerate(admin_sections()):
        if index > 0:
            current_btn = trail.get_by_role("button", name=re.compile(".+")).first
            expect(current_btn).to_be_visible()
            current_btn.click()
            page.get_by_role("menuitem", name=section.label, exact=True).click()
            wait_until(lambda name=section.name: urlparse(page.url).path == f"/admin/{name}", page)
        expect(title).to_have_text(section.label)
        _assert_fits_phone(page, section.name)
        if section.name == "general":
            save = page.get_by_role("button", name="Save")
            expect(save).to_be_visible()
            save_box = save.bounding_box()
            assert save_box["x"] + save_box["width"] <= PHONE + 1
            # Showing "Unsaved changes" beside Setup wizard, Discard and Save must still fit.
            page.locator(".flowdash-setting-tile_titles .MuiSwitch-root").click()
            expect(page.get_by_text("Unsaved changes")).to_be_visible()
            _assert_fits_phone(page, "general (dirty)")
            page.get_by_role("button", name="Discard").click()
            expect(page.get_by_text("Unsaved changes")).to_have_count(0)
        elif section.name == "permissions":
            page.get_by_role("tab", name="Agent").click()
            expect(page.get_by_placeholder("Tool, e.g. run_sql")).to_be_visible()
            _assert_fits_phone(page, "permissions (agent)")


def test_narrow_admin_switches_sections_through_the_breadcrumb(page, tmp_path):
    page.set_viewport_size({"width": 800, "height": 900})
    _serve(page, tmp_path, suffix="/admin/general", registry=REGISTRY)
    expect(page.locator(".flowdash-admin-nav")).to_be_hidden()

    trail = page.locator("nav.MuiBreadcrumbs-root")
    current = trail.get_by_role("button", name="General")
    expect(current).to_be_visible()
    current.click()

    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    expect(menu.locator(".MuiListSubheader-root")).to_contain_text(["App"])
    expect(menu.locator('[aria-current="page"]')).to_contain_text("General")

    menu.get_by_role("menuitem", name=re.compile("Theme")).click()
    wait_until(lambda: urlparse(page.url).path == "/admin/theme", page, timeout=10000)
    expect(trail.get_by_role("button", name="Theme")).to_be_visible()
    expect(page.locator(".flowdash-admin-content")).to_contain_text("Colour scheme")


def _open_component_drawer(page):
    page.locator(".flowdash-admin-row-views-turbine-map").get_by_text("Turbine Map").click()


@pytest.mark.parametrize(
    "section, open_drawer, drawer_class",
    [
        ("components", _open_component_drawer, "flowdash-admin-component-drawer"),
        (
            "ai",
            lambda page: page.get_by_role("button", name="Add model").click(),
            "flowdash-admin-model-drawer",
        ),
        (
            "mcp",
            lambda page: page.locator(".flowdash-mcp-add").click(),
            "flowdash-admin-mcp-drawer",
        ),
    ],
    ids=["component", "model", "mcp"],
)
def test_every_admin_drawer_fits_a_phone(page, tmp_path, section, open_drawer, drawer_class):
    page.set_viewport_size({"width": PHONE, "height": 844})
    _serve(page, tmp_path, suffix=f"/admin/{section}", registry=REGISTRY)
    open_drawer(page)
    drawer = page.locator(f".{drawer_class}")
    expect(drawer).to_be_visible()
    _fits(page)
    box = drawer.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= PHONE + 1


def test_an_admin_s_first_visit_to_a_new_project_opens_the_setup_wizard(page, tmp_path):
    _serve(page, tmp_path, suffix="/")
    wait_until(lambda: urlparse(page.url).path == "/admin/setup", page)
    expect(page.locator(".flowdash-wizard-content")).to_be_visible()
    page.goto(page.url.split("/admin")[0] + "/")
    expect(_rail(page, "Admin")).to_be_visible()
    expect(page.get_by_text("No assets yet")).to_be_visible()
    assert urlparse(page.url).path == "/"


def test_the_model_drawer_saves_a_per_person_limit(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "ai:\n  models:\n    - id: openai:gpt-6-luna\n      label: Luna\n"
    )
    ledger_for(tmp_path).add("openai:gpt-6-luna", 3.0, user="ana")
    _serve(page, tmp_path, suffix="/admin/ai", admin=False)
    page.locator(".flowdash-admin-models .fd-table-link .fd-main", has_text="Luna").click()
    drawer = page.locator(".flowdash-admin-model-drawer")
    expect(drawer).to_contain_text("most by ana ($3.00)")
    drawer.get_by_label("Per person, monthly ($)").fill("2")
    drawer.get_by_role("button", name="Save").click()
    expect(drawer).not_to_be_visible()
    expect(page.locator(".flowdash-admin-models")).to_contain_text("$2.00 per person")
    (model,) = load_project(tmp_path / PROJECT_FILE).get("ai")["models"]
    assert model["person_limit"] == 2.0


def test_an_app_without_a_project_dir_says_where_its_settings_are_saved(
    page, settings_outside_the_repo
):
    settings = settings_outside_the_repo / PROJECT_FILE
    settings.write_text(f"general:\n  admins: [{getpass.getuser()}]\n")

    def factory():
        return FlowDashApp(
            registry={},
            store=MemoryAssetStore(),
            notifications=False,
            include_builtin_components=False,
        )

    serve_component(page, {"/admin": factory, "/admin/[^/]+": factory}, suffix="/admin")

    note = page.locator(".flowdash-admin-saved-in")
    expect(note).to_contain_text(f"Saved in {settings.resolve()}.")
    nav = page.locator(".flowdash-admin-nav").bounding_box()
    box = note.bounding_box()
    assert box["x"] + box["width"] <= nav["x"] + nav["width"] + 1


@pytest.mark.parametrize("nav_variant", ["rail", "left"])
def test_switching_sections_swaps_the_section_without_remounting_the_page(
    page, tmp_path, nav_variant
):
    # Docked beside the assistant, as an app with a model shows it.
    _serve(
        page,
        tmp_path,
        suffix="/admin/general",
        agent_models=["test"],
        nav_variant=nav_variant,
    )
    nav = page.locator(".flowdash-admin-nav")
    title = page.locator(".flowdash-admin-content h5").first
    expect(title).to_have_text("General")
    # Watch every frame: a remount takes the nav out of the document for a frame or more.
    nav.evaluate(
        """el => {
            window.adminNav = el;
            window.navLostFrames = 0;
            const watch = () => {
                if (!window.adminNav.isConnected) window.navLostFrames += 1;
                requestAnimationFrame(watch);
            };
            requestAnimationFrame(watch);
        }"""
    )
    for label in ["Theme", "Assets", "General"]:
        path = f"/admin/{label.lower()}"
        nav.get_by_role("button", name=label, exact=True).click()
        wait_until(lambda path=path: urlparse(page.url).path == path, page)
        expect(title).to_have_text(label)
    # The navigation settles after the URL changes; a remount took up to about 1.1s.
    page.wait_for_timeout(1200)
    assert page.evaluate("window.navLostFrames") == 0
    assert nav.evaluate("el => el === window.adminNav")


def test_the_selected_section_keeps_its_label_in_line_with_the_others(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/general")
    nav = page.locator(".flowdash-admin-nav")
    selected = nav.locator(".MuiListItemButton-root.Mui-selected").first
    other = nav.get_by_role("button", name="Theme", exact=True)
    expect(selected).to_contain_text("General")

    def label_x(item):
        return item.locator(".MuiListItemText-root").bounding_box()["x"]

    assert label_x(selected) == label_x(other)
    # The selected item's bar is an inset shadow on its left edge, in the primary colour.
    shadow = selected.evaluate("el => getComputedStyle(el).boxShadow")
    assert "inset" in shadow and "3px 0px 0px" in shadow
    assert other.evaluate("el => getComputedStyle(el).boxShadow") == "none"


# The left edge of an element's first text and the right edge of its last, past a
# button's padding and icon.
_TEXT_LEFT = """el => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (!node.textContent.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        return range.getBoundingClientRect().left;
    }
    return null;
}"""

_TEXT_RIGHT = """el => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let right = null;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (!node.textContent.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        right = range.getBoundingClientRect().right;
    }
    return right;
}"""


def _middle(box):
    return box["y"] + box["height"] / 2


@pytest.mark.parametrize("width", [1280, 900])
def test_the_ai_section_lines_up_on_its_content_edges(page, tmp_path, monkeypatch, width):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000")
    original = AISettings._card

    # A margin on the card's model must not inset it from the section's content edges.
    def card_with_margin(self, ai, name):
        paper = original(self, ai, name)
        paper.margin = 10
        return paper

    monkeypatch.setattr(AISettings, "_card", card_with_margin)
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "ai:\n  models:\n    - id: openai:gpt-6-luna\n      label: Luna\n      monthly_limit: 5\n"
        "    - id: anthropic:claude-opus-5-5\n      label: Opus\n"
    )
    page.set_viewport_size({"width": width, "height": 900})
    _serve(page, tmp_path, suffix="/admin/ai", admin=False)
    section = page.locator(".flowdash-admin-ai")
    cards = section.locator(".flowdash-admin-provider")
    expect(cards).to_have_count(2)
    table = section.locator(".flowdash-admin-models").bounding_box()
    providers = section.get_by_text("Providers", exact=True)
    expect(providers).to_be_visible()
    note = section.get_by_text("Keys are environment variables", exact=False)

    # Headings, cards and table share the section's left and right edges.
    lefts = [
        section.get_by_text(t, exact=True).bounding_box()["x"] for t in ("Providers", "Models")
    ]
    boxes = [cards.nth(i).bounding_box() for i in range(2)]
    lefts.append(min(b["x"] for b in boxes))
    rights = [max(b["x"] + b["width"] for b in boxes)]
    note_box = note.bounding_box()
    rights.append(note_box["x"] + note_box["width"])
    for left in lefts:
        assert left == pytest.approx(table["x"], abs=1)
    for right in rights:
        assert right == pytest.approx(table["x"] + table["width"], abs=1)

    # The caption beside the heading sits on the heading's line.
    assert _middle(note_box) == pytest.approx(_middle(providers.bounding_box()), abs=1.5)

    # A card's text buttons start their labels on the card's content edge.
    card = cards.first
    content_left = card.locator(".avatar").bounding_box()["x"]
    replace = card.get_by_role("button", name="Replace key")
    assert replace.evaluate(_TEXT_LEFT) == pytest.approx(content_left, abs=1)

    # The models toolbar centres its caption on the Add model button.
    caption_box = section.get_by_text("Click a model to change", exact=False).bounding_box()
    add = section.get_by_role("button", name="Add model").bounding_box()
    assert _middle(caption_box) == pytest.approx(_middle(add), abs=1)

    # Each row's cells are centred on one line: the default's radio, the two-line name,
    # the status chip and this month's amount with its bar.
    row = section.locator(".flowdash-admin-models .flowdash-admin-row").first
    keys = ("default", "model", "provider", "status", "spend")
    middles = [_middle(row.locator(f".fd-cell-{key}").bounding_box()) for key in keys]
    assert max(middles) - min(middles) <= 1.5


def test_toolbars_centre_their_items_and_edge_controls_end_on_the_edge(page, tmp_path):
    page.set_viewport_size({"width": 1280, "height": 900})
    _serve(page, tmp_path, suffix="/admin/schedules")
    content = page.locator(".flowdash-admin-content")
    table = content.locator(".flowdash-admin-schedules").bounding_box()
    note = content.get_by_text("No channel set up yet").bounding_box()
    refresh = content.get_by_role("button", name="Refresh")
    assert _middle(note) == pytest.approx(_middle(refresh.bounding_box()), abs=1)
    label_right = refresh.evaluate(_TEXT_RIGHT)
    assert label_right == pytest.approx(table["x"] + table["width"], abs=1)

    # A setting's switch ends its track on its row's edge, as a choice does in its row.
    page.locator(".flowdash-admin-nav").get_by_role("button", name="General", exact=True).click()
    settings = page.locator(".flowdash-setting")
    for part in (".MuiSwitch-track", ".MuiToggleButtonGroup-root"):
        row = settings.filter(has=page.locator(part)).first
        expect(row).to_be_visible()
        edge = row.bounding_box()
        box = row.locator(part).first.bounding_box()
        assert box["x"] + box["width"] == pytest.approx(edge["x"] + edge["width"], abs=1.5)


def test_admin_cards_and_tables_are_raised_off_the_page_in_dark_mode(page, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0000")
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "ai:\n  models:\n    - id: openai:gpt-6-luna\n      label: Luna\n"
    )
    _serve(page, tmp_path, suffix="/admin/ai", admin=False, page_options={"dark_theme": True})
    section = page.locator(".flowdash-admin-ai")
    card = section.locator(".flowdash-admin-provider .MuiPaper-root").first
    expect(card).to_be_visible()

    def background(element):
        return element.evaluate("el => getComputedStyle(el).backgroundColor")

    assert brightness(background(card)) > brightness(background(page.locator("body"))) + 5
    # The models table draws no surface of its own: its rows sit on the page.
    assert background(section.locator(".flowdash-admin-models")) == "rgba(0, 0, 0, 0)"
