"""Admin → Users in the browser: inviting people, changing a role and revoking access."""

import getpass

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.app import FlowDashApp
from panel_flowdash.audit import trail_for
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.ui.access_page import Branding, no_access_page

from .util import serve_component

pytest.importorskip("playwright")
pytest.importorskip("sqlalchemy")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _directory(tmp_path):
    url, prefix = users.directory_url({}, None, tmp_path, environ={})
    return users.open_directory(url, prefix)


def _serve(page, tmp_path, suffix="/admin/users", project="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n{project}")

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            notifications=False,
            include_builtin_components=False,
            **params,
        )

    routes = {"/": factory, "/admin": factory, "/admin/[^/]+": factory}
    serve_component(page, routes, suffix=suffix)


def test_inviting_people_shows_their_links_and_lists_them_as_pending(page, tmp_path):
    _serve(page, tmp_path)
    page.locator(".flowdash-users-invite").click()
    dialog = page.locator(".flowdash-users-invite-dialog")
    emails = dialog.locator(".flowdash-users-emails textarea").first
    emails.fill("Anna.Berg@karolinska.se, d.kim@gene.com\ns.ito@riken")
    expect(dialog.locator(".chip.error", has_text="s.ito@riken")).to_be_visible()
    create = page.get_by_role("button", name="Create 2 invites and copy links")
    expect(create).to_be_enabled()
    create.click()

    links = page.locator(".flowdash-users-links-dialog")
    expect(links.get_by_text("2 invites ready")).to_be_visible()
    expect(links.locator(".flowdash-users-link-row")).to_have_count(2)
    page.get_by_role("button", name="Done").click()

    invites = page.locator(".flowdash-users-invites")
    expect(invites.get_by_text("anna.berg@karolinska.se")).to_be_visible()
    expect(invites.get_by_text("d.kim@gene.com")).to_be_visible()
    wait_until(
        lambda: (
            sorted(i.email for i in _directory(tmp_path).invites())
            == ["anna.berg@karolinska.se", "d.kim@gene.com"]
        ),
        page,
    )
    actions = [e["action"] for e in trail_for(tmp_path).entries() if e["kind"] == "access"]
    assert actions == ["invite", "invite"]

    # Removing an invite takes it off the list.
    anna = invites.locator(".flowdash-admin-row", has_text="anna.berg@karolinska.se")
    anna.locator(".fd-table-button-remove").click()
    expect(invites.get_by_text("anna.berg@karolinska.se")).to_have_count(0)
    wait_until(lambda: len(_directory(tmp_path).invites()) == 1, page)


def test_changing_a_role_and_revoking_access(page, tmp_path):
    directory = _directory(tmp_path)
    directory.add_member("tom.ellis@example.com", name="Tom Ellis")
    _serve(page, tmp_path)

    row = page.locator(".flowdash-users-people .flowdash-admin-row", has_text="Tom Ellis")
    expect(row).to_be_visible()
    expect(row.locator(".fd-cell-role")).to_contain_text("Member")
    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-admin").click()
    expect(row.locator(".fd-cell-role")).to_contain_text("Admin")
    wait_until(lambda: directory.person("tom.ellis@example.com").role == users.ADMIN, page)

    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-revoke").click()
    dialog = page.locator(".flowdash-users-revoke-dialog")
    expect(dialog.get_by_text("Revoke access for Tom Ellis?")).to_be_visible()
    page.locator(".flowdash-users-revoke").click()
    # Revoked people leave the default list, and stay under Status: Revoked.
    expect(row).to_have_count(0)
    wait_until(lambda: not directory.person("tom.ellis@example.com").active, page)
    actions = [e["action"] for e in trail_for(tmp_path).entries() if e["kind"] == "access"]
    assert actions == ["role", "revoke"]


def _people(tmp_path):
    return (load_project(tmp_path / PROJECT_FILE).get("permissions") or {}).get("people")


def _row(page, name):
    return page.locator(".flowdash-users-people .flowdash-admin-row", has_text=name)


def test_editing_groups_and_toggling_the_assistant(page, tmp_path):
    directory = _directory(tmp_path)
    directory.add_member("tom.ellis@example.com", name="Tom Ellis")
    _serve(page, tmp_path)

    row = _row(page, "Tom Ellis")
    groups = row.locator(".fd-cell-groups")
    groups.locator("input").fill("analysts")
    groups.locator("input").press("Enter")
    expect(groups).to_contain_text("analysts")
    wait_until(lambda: directory.person("tom.ellis@example.com").groups == ("analysts",), page)

    groups.locator(".MuiChip-deleteIcon").first.click()
    expect(groups).not_to_contain_text("analysts")
    wait_until(lambda: directory.person("tom.ellis@example.com").groups == (), page)

    row.get_by_label("Assistant for tom.ellis@example.com").click()
    expect(row.get_by_label("Assistant for tom.ellis@example.com")).not_to_be_checked()
    wait_until(lambda: _people(tmp_path) == {"tom.ellis@example.com": {"assistant": False}}, page)
    wait_until(
        lambda: (
            [e["action"] for e in trail_for(tmp_path).entries() if e["kind"] == "access"]
            == ["groups", "groups", "assistant"]
        ),
        page,
    )


def test_a_person_only_the_project_file_names_gets_groups_and_can_be_removed(page, tmp_path):
    _serve(page, tmp_path, project="permissions:\n  people:\n    dana:\n      groups: [ops]\n")

    row = _row(page, "dana")
    groups = row.locator(".fd-cell-groups")
    expect(groups).to_contain_text("ops")
    groups.locator("input").fill("analysts")
    groups.locator("input").press("Enter")
    wait_until(lambda: _people(tmp_path) == {"dana": {"groups": ["analysts", "ops"]}}, page)

    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-remove").click()
    expect(row).to_have_count(0)
    wait_until(lambda: _people(tmp_path) is None, page)


def test_removing_a_revoked_person(page, tmp_path):
    directory = _directory(tmp_path)
    directory.add_member("tom.ellis@example.com", name="Tom Ellis")
    directory.revoke("tom.ellis@example.com")
    _serve(page, tmp_path)
    page.get_by_label("Status").click()
    page.get_by_role("option", name="Revoked").click()
    row = _row(page, "Tom Ellis")
    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-remove").click()
    expect(row).to_have_count(0)
    wait_until(lambda: "tom.ellis@example.com" not in [p.email for p in directory.people()], page)


def test_the_access_mode_is_saved_from_the_dialog(page, tmp_path):
    _serve(page, tmp_path)
    page.locator(".flowdash-users-change-mode").click()
    dialog = page.locator(".flowdash-users-access-dialog")
    dialog.get_by_text("Invited people only").click()
    page.locator(".flowdash-users-save-mode").click()
    expect(page.locator(".flowdash-users-mode")).to_contain_text("Invited people only.")
    wait_until(lambda: _directory(tmp_path).access().get("mode") == users.INVITED, page)


class _Refusing:
    url_prefix = ""

    def oauth_provider(self):
        return "google"

    def decide(self, *args, **kwargs):
        return users.Decision(False, "not_invited")

    def directory(self):
        return None

    def settings(self, directory=None):
        return users.AccessSettings(mode=users.INVITED, contact="Ada Lovelace <ada@example.com>")


def test_the_not_invited_page_shows_no_part_of_the_app(page, monkeypatch):
    import panel as pn

    monkeypatch.setattr(pn.config, "_oauth_provider", "google")

    def factory():
        return no_access_page(_Refusing(), Branding(title="LUAD Targets"))

    serve_component(page, factory)
    card = page.locator(".fd-access-not_invited")
    expect(card.get_by_text("You haven't been invited yet")).to_be_visible()
    expect(card).to_contain_text("LUAD Targets only lets in people who were invited.")
    expect(card).to_contain_text("Ask Ada Lovelace (ada@example.com) for an invite.")
    expect(page.get_by_role("link", name="Use another account")).to_have_attribute(
        "href", "/logout"
    )
    expect(page.locator(".flowdash-rail, .flowdash-topbar")).to_have_count(0)
