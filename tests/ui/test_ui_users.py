"""Admin → Users in the browser: inviting people, changing a role and revoking access."""

import getpass

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.app import FlowDashApp
from panel_flowdash.audit import trail_for
from panel_flowdash.project import PROJECT_FILE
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
    directory.add_member("ann@example.com", users.ADMIN)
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
    expect(row.locator(".fd-cell-role")).to_contain_text("Revoked")
    wait_until(lambda: not directory.person("tom.ellis@example.com").active, page)
    actions = [e["action"] for e in trail_for(tmp_path).entries() if e["kind"] == "access"]
    assert actions == ["role", "revoke"]


def _row(page, name):
    return page.locator(".flowdash-users-people .flowdash-admin-row", has_text=name)


def test_restoring_and_removing_a_revoked_person(page, tmp_path):
    directory = _directory(tmp_path)
    directory.add_member("tom.ellis@example.com", name="Tom Ellis")
    directory.revoke("tom.ellis@example.com")
    _serve(page, tmp_path)
    row = _row(page, "Tom Ellis")
    expect(row.locator(".fd-cell-role")).to_contain_text("Revoked")
    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-restore").click()
    expect(row.locator(".fd-cell-role")).to_contain_text("Member")
    wait_until(lambda: directory.person("tom.ellis@example.com").active, page)

    directory.revoke("tom.ellis@example.com")
    page.reload()
    row = _row(page, "Tom Ellis")
    row.locator(".fd-table-menu").click()
    page.locator(".fd-table-menu-item-remove").click()
    expect(row).to_have_count(0)
    wait_until(lambda: directory.everyone() == [], page)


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


def test_giving_and_taking_away_groups(page, tmp_path):
    directory = _directory(tmp_path)
    directory.add_member("tom.ellis@example.com", name="Tom Ellis")
    directory.add_member("ann@example.com", users.ADMIN)
    _serve(
        page,
        tmp_path,
        project="permissions:\n  admin_groups: [ops]\n  people:\n"
        "    tom.ellis@example.com:\n      groups: [eng]\n",
    )

    row = _row(page, "Tom Ellis")
    groups = row.locator(".fd-cell-groups")
    expect(groups).to_contain_text("eng")
    field = groups.locator("input")
    field.fill("sales")
    field.press("Enter")
    wait_until(lambda: directory.person("tom.ellis@example.com").groups == ("sales",), page)
    field.fill("ops")
    field.press("Enter")
    expect(row.locator(".fd-cell-role")).to_contain_text("Admin")
    wait_until(lambda: directory.person("tom.ellis@example.com").groups == ("ops", "sales"), page)

    sales = groups.locator(".MuiChip-root", has_text="sales")
    sales.locator(".MuiChip-deleteIcon").click()
    wait_until(lambda: directory.person("tom.ellis@example.com").groups == ("ops",), page)
    # The project file's group shows, but can't be taken away here.
    eng = groups.locator(".MuiChip-root", has_text="eng")
    expect(eng).to_be_visible()
    expect(eng.locator(".MuiChip-deleteIcon")).to_have_count(0)
    actions = [e["action"] for e in trail_for(tmp_path).entries() if e["kind"] == "access"]
    assert actions == ["groups", "groups", "groups"]


def test_inviting_people_into_groups(page, tmp_path):
    _serve(page, tmp_path, project="permissions:\n  admin_groups: [ops]\n")
    page.locator(".flowdash-users-invite").click()
    dialog = page.locator(".flowdash-users-invite-dialog")
    dialog.locator(".flowdash-users-emails textarea").first.fill("d.kim@gene.com")
    dialog.locator(".flowdash-users-groups [role=combobox]").click()
    page.get_by_role("option", name="ops").click()
    # Close the list of groups by clicking its backdrop, which leaves the dialog open.
    page.locator(".MuiMenu-root .MuiBackdrop-invisible").click()
    page.get_by_role("button", name="Create 1 invite and copy links").click()
    page.get_by_role("button", name="Done").click()

    invite = page.locator(".flowdash-users-invites .flowdash-admin-row", has_text="d.kim@gene.com")
    expect(invite.locator(".fd-cell-groups")).to_contain_text("ops")
    wait_until(lambda: [i.groups for i in _directory(tmp_path).invites()] == [("ops",)], page)
