"""Invite-only access at the sign-in boundary: served routes, signed-in browsers, Panel's authorize callback."""

import base64
import json
from types import SimpleNamespace

import panel as pn
import pytest
from panel.tests.util import serve_and_wait, wait_until

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.ai import ledger_for
from panel_flowdash.app import FlowDashApp
from panel_flowdash.project import PROJECT_FILE, load_project

from .util import wait_for_page

pytest.importorskip("playwright")
pytest.importorskip("sqlalchemy")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

SECRET = "flowdash-served-access-test"
ADMIN = "admin@example.com"
MEMBER = "ada@example.com"
STRANGER = "mallory@example.com"
BO = "bo@example.com"


def _sign_in(context, port, email):
    """Give *context* the cookies Panel's OAuth login sets for *email*, signed as Panel reads them."""
    from tornado.web import create_signed_value

    def b64(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    claims = {"email": email, "email_verified": True, "name": email.split("@")[0].title()}
    id_token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims)}."
    signed = {
        "user": create_signed_value(SECRET, "user", email).decode(),
        "id_token": create_signed_value(SECRET, "id_token", id_token).decode(),
    }
    context.add_cookies(
        [
            {"name": name, "value": value, "url": f"http://127.0.0.1:{port}"}
            for name, value in signed.items()
        ]
    )


@pytest.fixture
def served(page, tmp_path, monkeypatch, request):
    """Serve the app's routes behind a provider that trusts the signed ``user`` cookie."""
    from bokeh.server.auth_provider import AuthProvider
    from tornado.web import decode_signed_value

    class CookieAuth(AuthProvider):
        login_url = "/login"

        @property
        def get_user_async(self):
            async def get_user(handler):
                cookie = handler.request.cookies.get("user")
                raw = decode_signed_value(SECRET, "user", cookie.value) if cookie else None
                return raw.decode() if raw else None

            return get_user

    (tmp_path / PROJECT_FILE).write_text(
        f"users:\n  access: invited\ngeneral:\n  admins: [auth:{ADMIN}]\n"
    )
    project = load_project(tmp_path / PROJECT_FILE, {}, lazy=True)
    host_calls = []
    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    monkeypatch.setenv("PANEL_COOKIE_SECRET", SECRET)
    pn.config.authorize_callback = lambda user_info: host_calls.append(user_info) or True
    prefix = getattr(request, "param", "")
    routes = FlowDashApp.build_routes(
        registry={},
        url_prefix=prefix,
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
    )
    port = serve_and_wait(routes, page, auth_provider=CookieAuth(), prefix=prefix, subpaths=True)
    contexts = []

    def open_as(email, path="/"):
        context = page.context.browser.new_context()
        contexts.append(context)
        _sign_in(context, port, email)
        opened = context.new_page()
        opened.goto(f"http://127.0.0.1:{port}{prefix}{path}", wait_until="domcontentloaded")
        return opened

    yield SimpleNamespace(
        open_as=open_as,
        directory=users.directory_for(project, create=True),
        host_calls=host_calls,
        rail_choice=lambda email: ledger_for(tmp_path).preference(email, "rail"),
    )
    for context in contexts:
        context.close()


def _in_the_app(page):
    wait_for_page(page)
    assert not page.url.endswith("/no-access")


def test_an_uninvited_account_is_sent_to_the_no_access_page(served):
    page = served.open_as(STRANGER)
    expect(page.get_by_text("You haven't been invited yet")).to_be_visible(timeout=30000)
    assert page.url.endswith("/no-access")
    assert served.directory.person(STRANGER) is None


@pytest.mark.parametrize("served", ["", "/fd"], indirect=True)
def test_an_invite_link_shows_the_invite_without_admitting_the_member(served):
    (invite,) = served.directory.invite([MEMBER], invited_by=ADMIN, note="Come aboard")
    page = served.open_as(MEMBER, f"/invite/{invite.id}")
    expect(page.get_by_text("Come aboard")).to_be_visible(timeout=30000)
    assert served.directory.invite_for(MEMBER).id == invite.id
    assert served.host_calls == []


def test_an_admin_gets_in_without_an_invite_through_the_host_callback(served):
    page = served.open_as(ADMIN)
    _in_the_app(page)
    assert any(info["email"] == ADMIN for info in served.host_calls)


def test_an_invited_account_gets_in_and_its_invite_is_used_up(served):
    served.directory.invite([MEMBER], invited_by=ADMIN)
    page = served.open_as(MEMBER)
    _in_the_app(page)
    assert served.directory.invite_for(MEMBER) is None
    person = served.directory.person(MEMBER)
    assert person.active and person.role == users.MEMBER
    assert any(info["email"] == MEMBER for info in served.host_calls)


def test_a_revoked_members_idle_page_ends_and_stays_refused(served):
    served.directory.add_member(MEMBER)
    page = served.open_as(MEMBER)
    _in_the_app(page)
    opened = page.url
    assert served.directory.revoke(MEMBER, by=ADMIN)
    # The browser sends nothing: the session's periodic check ends it.
    expect(page.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    page.goto(opened)
    expect(page.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    assert page.url.endswith("/no-access")


def test_an_admin_invites_and_revokes_through_users(served):
    admin = served.open_as(ADMIN, "/admin/users")
    _in_the_app(admin)
    admin.locator(".flowdash-users-invite").click()
    dialog = admin.locator(".flowdash-users-invite-dialog")
    dialog.locator(".flowdash-users-emails textarea").first.fill(MEMBER)
    admin.get_by_role("button", name="Create 1 invite and copy links").click()
    expect(admin.locator(".flowdash-users-links-dialog")).to_contain_text("1 invite ready")
    admin.get_by_role("button", name="Done").click()

    member = served.open_as(MEMBER)
    _in_the_app(member)
    assert served.directory.invite_for(MEMBER) is None
    assert served.directory.person(MEMBER).active
    opened = member.url

    admin.reload()
    row = admin.locator(".flowdash-users-people .flowdash-admin-row", has_text=MEMBER)
    expect(row).to_be_visible(timeout=30000)
    row.locator(".fd-table-menu").click()
    admin.locator(".fd-table-menu-item-revoke").click()
    admin.locator(".flowdash-users-revoke").click()
    expect(row.locator(".fd-cell-role")).to_contain_text("Revoked")
    assert not served.directory.person(MEMBER).active

    expect(member.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    member.goto(opened)
    expect(member.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    assert member.url.endswith("/no-access")


def _mark(page):
    """Mark the page, to tell once it reloaded."""
    page.evaluate("window.__flowdash_marked = true")


def _reloaded(page):
    page.wait_for_function("window.__flowdash_marked === undefined", timeout=30000)


def _collapse_navigation(page):
    """A change that stays on the page and that the server saves: hiding the navigation rail."""
    page.get_by_role("button", name="Collapse navigation").click()


def test_a_member_revoked_in_users_has_no_effect_in_their_open_page(served):
    served.directory.add_member(MEMBER)
    member = served.open_as(MEMBER)
    _in_the_app(member)
    opened = member.url
    admin = served.open_as(ADMIN, "/admin/users")
    _in_the_app(admin)
    row = admin.locator(".flowdash-users-people .flowdash-admin-row", has_text=MEMBER)
    expect(row).to_be_visible(timeout=30000)
    row.locator(".fd-table-menu").click()
    admin.locator(".fd-table-menu-item-revoke").click()
    admin.locator(".flowdash-users-revoke").click()
    expect(row.locator(".fd-cell-role")).to_contain_text("Revoked")
    assert not served.directory.person(MEMBER).active

    _collapse_navigation(member)
    expect(member.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    assert member.url.endswith("/no-access")
    assert served.rail_choice(MEMBER) is None
    member.goto(opened)
    expect(member.get_by_text("Your access was removed")).to_be_visible(timeout=30000)
    _in_the_app(admin)


def test_a_group_taken_away_reloads_the_members_open_page(served):
    served.directory.add_member(MEMBER, users.MEMBER, ["sales"])
    member = served.open_as(MEMBER)
    _in_the_app(member)
    admin = served.open_as(ADMIN, "/admin/users")
    _in_the_app(admin)
    _mark(member)
    served.directory.set_groups(MEMBER, [])

    _collapse_navigation(member)
    _reloaded(member)
    _in_the_app(member)
    assert served.rail_choice(MEMBER) is None
    # The session the reload built has the groups as they are now, and saves the change.
    _collapse_navigation(member)
    expect(member.get_by_role("button", name="Show navigation")).to_be_visible()
    wait_until(lambda: served.rail_choice(MEMBER) is False, member)


def test_an_admin_demoted_in_users_loses_admin_in_their_open_page(served, monkeypatch):
    # Only the change Bo's open page sends can end it: the idle check waits longer than the test.
    monkeypatch.setattr(FlowDashApp, "_ACCESS_RECHECK", 3600)
    served.directory.add_member(BO, users.ADMIN)
    bo = served.open_as(BO, "/admin/users")
    _in_the_app(bo)
    expect(bo.locator(".flowdash-users-invite")).to_be_visible(timeout=30000)
    admin = served.open_as(ADMIN, "/admin/users")
    _in_the_app(admin)
    row = admin.locator(".flowdash-users-people .flowdash-admin-row", has_text=BO)
    expect(row).to_be_visible(timeout=30000)
    row.locator(".fd-table-menu").click()
    admin.locator(".fd-table-menu-item-member").click()
    expect(row.locator(".fd-cell-role")).to_contain_text("Member")
    _mark(bo)

    _collapse_navigation(bo)
    _reloaded(bo)
    assert served.rail_choice(BO) is None
    expect(bo.get_by_text("You don't have access to Admin")).to_be_visible(timeout=30000)
    assert not bo.url.endswith("/no-access")
