"""The user directory, invites, access modes and the sign-in gate (panel_flowdash.users)."""

from __future__ import annotations

import os
import sys

import panel as pn
import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import users
from panel_flowdash.audit import AuditTrail
from panel_flowdash.users import (
    ADMIN,
    DOMAINS,
    INVITED,
    MEMBER,
    SIGNED_IN,
    AccessGate,
    AccessSettings,
    Person,
    access_settings,
    decide,
    directory_url,
    env_admins,
    install_gate,
    installed_gate,
    signed_in_email,
    split_emails,
)


@pytest.fixture
def directory(sql_database):
    """The directory in a database of this test's own: SQLite, or ``FLOWDASH_TEST_DATABASE_URL``'s."""
    return users.UserDirectory(sql_database)


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


def _person(**fields):
    return Person(id="u1", email="ada@example.com", **fields)


@pytest.mark.parametrize(
    ("mode", "kwargs", "allowed", "reason"),
    [
        (INVITED, {"admin": True}, True, "admin"),
        (INVITED, {}, False, "not_invited"),
        (INVITED, {"person": _person(role=MEMBER)}, True, "member"),
        (INVITED, {"person": _person(role=ADMIN)}, True, "member"),
        (INVITED, {"invite": users.Invite(id="i", email="ada@example.com")}, True, "invite"),
        (
            INVITED,
            {"person": _person(role=MEMBER, revoked_at=users._now())},
            False,
            "revoked",
        ),
        (
            SIGNED_IN,
            {"person": _person(role=MEMBER, revoked_at=users._now())},
            False,
            "revoked",
        ),
        (
            INVITED,
            {
                "person": _person(role=MEMBER, revoked_at=users._now()),
                "invite": users.Invite(id="i", email="ada@example.com"),
            },
            True,
            "invite",
        ),
        (INVITED, {"person": _person(role=MEMBER, disabled_at=users._now())}, False, "disabled"),
        (SIGNED_IN, {}, True, "signed_in"),
        (DOMAINS, {}, True, "domain"),
    ],
)
def test_the_decision(mode, kwargs, allowed, reason):
    settings = AccessSettings(mode=mode, domains=("example.com",))
    decision = decide("ada@example.com", settings, **kwargs)
    assert (decision.allowed, decision.reason) == (allowed, reason)


def test_domain_mode_refuses_other_domains_and_admins_always_pass():
    settings = AccessSettings(mode=DOMAINS, domains=("example.com",))
    assert decide("eve@example.org", settings).reason == "not_invited"
    assert decide("eve@sub.example.com", settings).reason == "not_invited"
    assert decide("eve@example.org", settings, admin=True).allowed
    assert decide(None, settings, admin=True).allowed
    assert decide(None, AccessSettings()).reason == "no_email"


def test_the_signed_in_email_must_be_verified():
    assert (
        signed_in_email({"email": "Ada@Example.com", "email_verified": True}) == "ada@example.com"
    )
    assert (
        signed_in_email({"email": "ada@example.com", "email_verified": "true"})
        == "ada@example.com"
    )
    # Without the claim only providers that hand out verified addresses only are trusted.
    assert signed_in_email({"email": "ada@example.com"}, provider="google") is None
    assert signed_in_email({"email": "ada@example.com"}, provider="github") == "ada@example.com"
    # A user name shaped like an address is not a verified email.
    assert signed_in_email({}, "ada@example.com", provider="github") is None
    assert signed_in_email({"email": "ada@example.com", "email_verified": False}) is None
    assert signed_in_email({"email": "ada@example.com", "email_verified": "false"}) is None
    assert signed_in_email({}, "ada") is None


def test_split_emails():
    pasted = "Anna <Anna.Berg@karolinska.se>, d.kim@gene.com\ns.ito@riken; ANNA.berg@karolinska.se"
    assert split_emails(pasted) == ["anna.berg@karolinska.se", "d.kim@gene.com", "s.ito@riken"]
    assert not users.is_email("s.ito@riken")


def test_env_admins():
    environ = {users.ADMINS_ENV: "philipp@example.com, local:root auth:ada@example.com"}
    assert env_admins(environ) == [
        "auth:philipp@example.com",
        "local:root",
        "auth:ada@example.com",
    ]
    assert env_admins({}) == []


def test_the_project_file_wins_over_saved_settings_and_is_locked():
    saved = {"mode": INVITED, "contact": "Ada", "domains": ["a.org"]}
    settings = access_settings({"access": DOMAINS, "domains": ["@Example.com"]}, saved)
    assert settings.mode == DOMAINS
    assert settings.domains == ("example.com",)
    assert settings.contact == "Ada"
    assert settings.locked == {"mode", "domains"}
    assert access_settings({}, {}).mode == SIGNED_IN


def test_the_directory_url(tmp_path, monkeypatch):
    monkeypatch.delenv(users.USERS_DATABASE_ENV, raising=False)
    assert directory_url({"url": "sqlite:///x.db"}) == ("sqlite:///x.db", "flowdash_")
    assert directory_url({}, environ={users.USERS_DATABASE_ENV: "sqlite:///y.db"})[0] == (
        "sqlite:///y.db"
    )

    class Database:
        url = "postgresql://db/fd"
        prefix = "fd_"

    assert directory_url({}, Database(), environ={}) == ("postgresql://db/fd", "fd_")
    url, _ = directory_url({}, None, tmp_path, environ={})
    assert url == f"sqlite:///{(tmp_path / '.flowdash' / 'users.db').resolve()}"
    assert directory_url({}, None, None, environ={}) is None


def test_the_users_section_is_checked(tmp_path):
    from panel_flowdash.project import ProjectError, load_project

    path = tmp_path / "flowdash.yaml"
    path.write_text("users:\n  access: invited\n  domains: [example.com]\n")
    assert load_project(path).get("users") == {"access": "invited", "domains": ["example.com"]}
    path.write_text("users:\n  access: everyone\n")
    with pytest.raises(ProjectError):
        load_project(path).get("users")
    path.write_text("users:\n  domains: [not a domain]\n")
    with pytest.raises(ProjectError):
        load_project(path).get("users")


# ---------------------------------------------------------------------------
# The directory
# ---------------------------------------------------------------------------


def test_an_invite_matches_ignoring_case_and_the_first_sign_in_uses_it(directory):
    (invite,) = directory.invite(
        ["Ada@Example.com"], ADMIN, ["analysts"], note="Hi", invited_by="philipp@example.com"
    )
    assert invite.email == "ada@example.com"
    assert [i.id for i in directory.invites()] == [invite.id]
    assert directory.invite_for("ADA@example.COM").id == invite.id
    assert directory.get_invite(invite.id).note == "Hi"

    used = directory.consume("ADA@EXAMPLE.COM", name="Ada")
    assert used.id == invite.id
    assert directory.consume("ada@example.com") is None
    assert directory.invites() == []
    assert directory.get_invite(invite.id).consumed_at is not None

    person = directory.person("ada@example.com")
    assert (person.role, person.groups, person.name, person.active) == (
        ADMIN,
        ("analysts",),
        "Ada",
        True,
    )
    assert person.invited_by == "philipp@example.com"
    assert [p.email for p in directory.people()] == ["ada@example.com"]


def test_inviting_again_replaces_the_open_invite(directory):
    (first,) = directory.invite(["ada@example.com"])
    (second,) = directory.invite(["ADA@example.com"], ADMIN)
    assert [(i.id, i.role) for i in directory.invites()] == [(second.id, ADMIN)]
    assert directory.remove_invite(first.id) is None
    assert directory.remove_invite(second.id).id == second.id
    assert directory.invites() == []


def test_invalid_addresses_are_not_invited(directory):
    made = directory.invite(["ada@example.com", "s.ito@riken", "nobody"])
    assert [i.email for i in made] == ["ada@example.com"]


def test_roles_revoke_restore_and_remove(directory):
    directory.add_member("bo@example.com", name="Bo")
    directory.add_member("bo@example.com", ADMIN)
    assert directory.person("bo@example.com").role == MEMBER
    assert directory.set_role("bo@example.com", ADMIN)
    assert directory.person("bo@example.com").role == ADMIN

    assert directory.revoke("bo@example.com", by="philipp@example.com")
    person = directory.person("bo@example.com")
    assert not person.active and person.revoked_by == "philipp@example.com"
    assert directory.restore("bo@example.com")
    assert directory.person("bo@example.com").active

    # Only someone revoked can be dropped from the list.
    assert not directory.remove("bo@example.com")
    assert directory.person("bo@example.com").active
    directory.revoke("bo@example.com")
    assert directory.remove("bo@example.com")
    person = directory.person("bo@example.com")
    # Dropped from the list, but still refused: removing is not a way back in.
    assert person is not None and person.removed_at is not None and not person.active
    assert person.revoked_at is not None
    assert directory.people() == [] and directory.everyone() == []
    assert not directory.set_role("nobody@example.com", ADMIN)
    with pytest.raises(ValueError):
        directory.set_role("bo@example.com", "owner")


def test_a_revoked_member_invited_again_gets_access_back(directory):
    directory.add_member("cy@example.com")
    directory.revoke("cy@example.com")
    directory.invite(["cy@example.com"], ADMIN, ["ops"])
    directory.consume("cy@example.com")
    person = directory.person("cy@example.com")
    assert (person.active, person.role, person.groups) == (True, ADMIN, ("ops",))


def test_the_access_settings_saved_from_admin(directory):
    assert directory.access() == {}
    directory.set_access(by="philipp", mode=INVITED)
    assert directory.set_access(contact="Philipp") == {"mode": INVITED, "contact": "Philipp"}


def test_memberships_are_per_workspace_and_people_global(directory):
    other = users.UserDirectory(directory.db, "energy")
    directory.add_member("ada@example.com", ADMIN)
    directory.invite(["bo@example.com"])
    assert other.person("ada@example.com").role is None
    assert other.people() == [] and other.invites() == []
    other.add_member("ada@example.com")
    assert other.person("ada@example.com").role == MEMBER
    assert directory.person("ada@example.com").role == ADMIN


def test_seeing_someone_notes_their_visit(directory):
    directory.see("Dee@Example.com", name="Dee")
    person = directory.person("dee@example.com")
    assert person.name == "Dee" and person.last_seen is not None and person.role is None


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


@pytest.fixture
def oauth(monkeypatch):
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    users._REFUSED.clear()
    yield
    users._REFUSED.clear()


def _info(email, **fields):
    return {"email": email, "email_verified": True, **fields}


def _gate(directory, section=None, admin=False, trail=None):
    return AccessGate(
        directory=lambda create=False: directory,
        settings_section=lambda: section or {},
        is_admin=lambda: admin,
        audit=lambda: trail,
    )


def test_gate_prefix_ends_at_path_boundary(directory):
    gate = AccessGate(directory=lambda create=False: directory, url_prefix="/app")
    assert gate.route("/app/page") == "/page"
    assert gate.route("/apple") == "/apple"


def test_the_gate_sends_the_uninvited_to_the_no_access_page(oauth, directory):
    trail = AuditTrail()
    gate = _gate(directory, {"access": INVITED}, trail=trail)
    info = _info("eve@example.com")
    assert gate.authorize(info, "/") == users.NO_ACCESS_ROUTE
    assert gate.authorize(info, "/dash/abc") == users.NO_ACCESS_ROUTE
    assert gate.authorize(info, users.NO_ACCESS_ROUTE) is True
    # The invite page explains a mismatch itself.
    assert gate.authorize(info, f"{users.INVITE_ROUTE}/xyz") is True
    assert gate.authorize(info, f"{users.INVITE_ROUTE}/xyz/other") == users.NO_ACCESS_ROUTE
    refused = [e for e in trail.entries() if e["action"] == "sign-in refused"]
    # One row per account per day.
    assert len(refused) == 1
    assert refused[0]["person"] == "eve@example.com"
    assert refused[0]["details"] == "Not invited (mode: invited people only)"


def test_the_gate_lets_an_invited_person_in_and_uses_up_the_invite(oauth, directory):
    trail = AuditTrail()
    gate = _gate(directory, {"access": INVITED}, trail=trail)
    directory.invite(["ada@example.com"], invited_by="philipp@example.com")
    assert gate.authorize(_info("ADA@example.com", name="Ada"), "/") is True
    assert directory.invites() == []
    assert directory.person("ada@example.com").active
    assert [e["action"] for e in trail.entries()] == ["invite used"]
    # Revoked: the next request is refused.
    directory.revoke("ada@example.com")
    assert gate.authorize(_info("ada@example.com"), "/") == users.NO_ACCESS_ROUTE


def test_the_gate_lets_admins_in_with_an_empty_directory(oauth, directory):
    gate = _gate(directory, {"access": INVITED}, admin=True)
    assert gate.authorize(_info("philipp@example.com"), "/") is True


def test_the_gate_uses_the_mode_saved_from_admin(oauth, directory):
    gate = _gate(directory)
    assert gate.authorize(_info("eve@example.com"), "/") is True
    # Someone an open mode let in is seen, not made a member.
    person = directory.person("eve@example.com")
    assert person.last_seen is not None and person.role is None
    directory.set_access(mode=DOMAINS, domains=["example.org"])
    assert gate.authorize(_info("fay@example.com"), "/") == users.NO_ACCESS_ROUTE
    assert gate.authorize(_info("gus@example.org"), "/") is True


def test_the_gate_fails_closed_without_a_directory(oauth):
    gate = AccessGate(
        directory=lambda create=False: None, settings_section=lambda: {"access": INVITED}
    )
    assert gate.authorize(_info("ada@example.com"), "/") == users.NO_ACCESS_ROUTE
    admin = AccessGate(
        directory=lambda create=False: None,
        settings_section=lambda: {"access": INVITED},
        is_admin=lambda: True,
    )
    assert admin.authorize(_info("ada@example.com"), "/") is True


def test_the_gate_does_nothing_without_sign_in(directory):
    gate = _gate(directory, {"access": INVITED})
    assert pn.config.oauth_provider is None
    assert gate.authorize({}, "/") is True


def test_the_gate_keeps_the_hosts_authorize_callback(oauth, directory, monkeypatch):
    seen = []

    def host(user_info):
        seen.append(user_info["email"])
        return user_info["email"].endswith("@example.com")

    monkeypatch.setattr(pn.config, "authorize_callback", host)
    gate = _gate(directory)
    gate.key = "app"
    install_gate(gate)
    callback = pn.config.authorize_callback
    assert installed_gate() is gate
    assert callback(_info("ada@example.com"), "/") is True
    assert callback(_info("eve@example.org"), "/") is False
    assert seen == ["ada@example.com", "eve@example.org"]
    # Installing again replaces the gate, not the host's callback.
    again = _gate(directory, {"access": INVITED})
    again.key = "app"
    install_gate(again)
    assert installed_gate() is again
    assert pn.config.authorize_callback(_info("eve@example.com"), "/") == (users.NO_ACCESS_ROUTE)
    assert seen == ["ada@example.com", "eve@example.org"]


# ---------------------------------------------------------------------------
# Failing closed, transient access and admission
# ---------------------------------------------------------------------------


class _Broken:
    def __init__(self, directory, broken):
        self._directory, self._broken = directory, broken

    def __getattr__(self, name):
        if name == self._broken:
            raise RuntimeError("database is down")
        return getattr(self._directory, name)


@pytest.mark.parametrize("broken", ["open", "access", "person", "invite_for", "section"])
def test_a_failing_read_refuses_everyone_but_admins(oauth, directory, broken):
    directory.set_access(mode=INVITED)
    directory.add_member("bo@example.com")
    directory.revoke("bo@example.com")

    def opened(create=False):
        if broken == "open":
            raise RuntimeError("database is down")
        return _Broken(directory, broken)

    def section():
        if broken == "section":
            raise OSError("project file unreadable")
        return {}

    gate = AccessGate(directory=opened, settings_section=section)
    for email in ("eve@example.com", "bo@example.com"):
        assert gate.check(_info(email), email).reason == "unavailable"
        assert gate.authorize(_info(email), "/") == users.NO_ACCESS_ROUTE
    admin = AccessGate(directory=opened, settings_section=section, is_admin=lambda: True)
    assert admin.authorize(_info("philipp@example.com"), "/") is True


def test_an_invalid_database_setting_does_not_fall_back_to_another_store(tmp_path, monkeypatch):
    from panel_flowdash import database

    def invalid(*args, **kwargs):
        raise ValueError("bad url")

    monkeypatch.setattr(database, "database_config", invalid)
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(None, project_dir=tmp_path)


def test_open_mode_access_ends_when_the_mode_is_limited(oauth, directory):
    gate = _gate(directory)
    assert gate.authorize(_info("eve@example.com"), "/") is True
    directory.set_access(mode=INVITED)
    assert gate.check(_info("eve@example.com"), "eve").reason == "not_invited"
    directory.set_access(mode=DOMAINS, domains=["example.com"])
    assert gate.check(_info("eve@example.com"), "eve").allowed
    directory.set_access(mode=DOMAINS, domains=["example.org"])
    assert not gate.check(_info("eve@example.com"), "eve").allowed


def test_a_host_refusal_leaves_the_invite_and_membership_alone(oauth, directory):
    directory.set_access(mode=INVITED)
    directory.invite(["ada@example.com"])
    gate = _gate(directory)
    assert gate.authorize(_info("ada@example.com"), "/", host=lambda: False) is False
    assert directory.invite_for("ada@example.com") is not None
    person = directory.person("ada@example.com")
    assert person is None or person.role is None
    assert gate.authorize(_info("ada@example.com"), "/", host=lambda: True) is True
    assert directory.person("ada@example.com").active


def test_an_invite_removed_before_it_is_used_admits_no_one(oauth, directory):
    directory.set_access(mode=INVITED)
    (invite,) = directory.invite(["ada@example.com"])
    gate = _gate(directory)
    decision = gate.check(_info("ada@example.com"), "ada")
    assert decision.reason == "invite"
    assert directory.remove_invite(invite.id) is not None
    assert not gate.admit(decision, _info("ada@example.com"), "ada").allowed
    # Used first: removing it then reports nothing removed.
    (again,) = directory.invite(["bo@example.com"])
    assert gate.authorize(_info("bo@example.com"), "/") is True
    assert directory.remove_invite(again.id) is None


@pytest.mark.parametrize("how", ["promote", "restore"])
def test_access_given_before_sign_in_retires_the_pending_invite(oauth, directory, how):
    directory.set_access(mode=INVITED)
    gate = _gate(directory)
    if how == "promote":
        directory.invite(["bo@example.com"])
        gate.authorize(_info("bo@example.com"), "/")
        directory.invite(["bo@example.com"])
        directory.set_role("bo@example.com", ADMIN)
    else:
        directory.add_member("bo@example.com", role=ADMIN)
        directory.revoke("bo@example.com")
        directory.invite(["bo@example.com"])
        directory.restore("bo@example.com")
    assert directory.invites()
    assert gate.authorize(_info("bo@example.com"), "/") is True
    assert directory.person("bo@example.com").role == ADMIN
    assert directory.invites() == []


def test_admit_returns_the_role_and_invite_it_consumed(oauth, directory):
    directory.set_access(mode=INVITED)
    directory.invite(["ada@example.com"], role=ADMIN)
    gate = _gate(directory)
    decision = gate.check(_info("ada@example.com"), "ada")
    assert decision.role == ADMIN
    (replacement,) = directory.invite(["ada@example.com"], role=MEMBER)
    admitted = gate.admit(decision, _info("ada@example.com"), "ada")
    assert admitted.allowed
    assert admitted.role == MEMBER == directory.person("ada@example.com").role
    assert admitted.invite.id == replacement.id
    assert directory.get_invite(replacement.id).consumed_at is not None


def test_one_pending_invite_per_address(directory):
    import sqlalchemy as sa
    from sqlalchemy.exc import IntegrityError

    directory.invite(["ada@example.com"])
    row = {
        "email": "ada@example.com",
        "workspace": users.WORKSPACE,
        "role": MEMBER,
        "groups_json": "[]",
        "created_at": users._now(),
    }
    with pytest.raises(IntegrityError):
        directory.db.run(
            lambda conn: conn.execute(sa.insert(directory._invites).values(id="x", **row)),
        )


def test_a_removed_person_stays_refused_until_invited_again(oauth, directory):
    gate = _gate(directory)
    directory.add_member("bo@example.com")
    directory.revoke("bo@example.com")
    directory.remove("bo@example.com")
    assert gate.check(_info("bo@example.com"), "bo").reason == "revoked"
    directory.invite(["bo@example.com"])
    assert gate.authorize(_info("bo@example.com"), "/") is True
    assert directory.person("bo@example.com").active


def test_unverified_and_login_only_accounts(oauth, directory, monkeypatch):
    gate = _gate(directory, admin=True)
    # An admin entry matched on an unverified address is not trusted.
    unverified = {"email": "philipp@example.com", "email_verified": False}
    assert gate.check(unverified, "philipp@example.com").reason == "no_email"
    open_gate = _gate(directory)
    # Google always gives an email: a sign-in there without one is refused.
    assert open_gate.check({"sub": "1"}, "octocat").reason == "no_email"
    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    # Login-only accounts keep working while anyone who signs in may.
    assert open_gate.check({"login": "octocat"}, "octocat").allowed
    assert not open_gate.check({}, "anonymous").allowed
    directory.set_access(mode=INVITED)
    assert open_gate.check({"login": "octocat"}, "octocat").reason == "no_email"


def test_refusals_are_logged_once_a_day_across_processes(oauth, directory):
    trail = AuditTrail()
    first = _gate(directory, {"access": INVITED}, trail=trail)
    second = _gate(directory, {"access": INVITED}, trail=trail)
    assert first.authorize(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    users._REFUSED.clear()
    assert second.authorize(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    assert first.authorize({}, "/") == users.NO_ACCESS_ROUTE
    refused = [e["target"] for e in trail.entries() if e["action"] == "sign-in refused"]
    assert refused == ["eve@example.com", "unknown"]


def test_the_visit_keeps_the_provider_and_subject(oauth, directory):
    import sqlalchemy as sa

    gate = _gate(directory)
    assert gate.authorize(_info("ada@example.com", sub="1234"), "/") is True
    users_table = directory._users
    row = directory.db.run(
        lambda conn: conn.execute(sa.select(users_table.c.provider, users_table.c.subject)).first()
    )
    assert (row.provider, row.subject) == ("google", "1234")


def test_a_loaded_gate_follows_a_database_change_made_elsewhere(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project
    from panel_flowdash.sql_store import database

    monkeypatch.delenv("FLOWDASH_DATABASE_URL", raising=False)
    monkeypatch.delenv("FLOWDASH_USERS_DATABASE_URL", raising=False)
    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: []\n")
    project = Project(str(path))
    assert project.get("database") is None
    gate, _, _ = FlowDashApp._access_gate({"project": project}, None)
    assert gate.check(_info("eve@example.com"), "eve").reason == "signed_in"
    shared = tmp_path / "shared.db"
    users.UserDirectory(database(f"sqlite:///{shared}")).set_access(mode=INVITED)
    # Another process points the project at the shared database.
    path.write_text(f"general:\n  admins: []\ndatabase:\n  url: sqlite:///{shared}\n")
    decision = gate.check(_info("eve@example.com"), "eve")
    assert (decision.allowed, decision.reason) == (False, "not_invited")
    path.write_text("general:\n  admins: []\ndatabase:\n  url: ${FLOWDASH_NOT_SET_HERE}\n")
    decision = gate.check(_info("eve@example.com"), "eve")
    assert (decision.allowed, decision.reason) == (False, "unavailable")


def test_build_routes_reserves_the_sign_in_pages(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.sidebar import SidebarSection

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="reserved"):
        FlowDashApp.build_routes(
            registry={},
            sections=[
                SidebarSection(
                    id="inv", label="Inv", icon="x", route="invite", view=lambda c, p: "x"
                )
            ],
        )


def test_a_registry_page_cannot_take_a_sign_in_route():
    from panel_flowdash import register
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.registry import RegistryEntry

    @register(page=True, title="Reports")
    def page():
        return "Reports"

    entry = RegistryEntry.from_app(page, app_id="no-access/reports")
    with pytest.raises(ValueError, match="reserved"):
        FlowDashApp.build_routes(registry={entry.app_id: entry})


def test_the_gate_of_a_registry_only_app_uses_the_store_admin_writes(oauth, tmp_path, monkeypatch):
    from panel_flowdash import app as app_module
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(app_module, "_working_settings_dir", lambda: tmp_path)
    routes = FlowDashApp.build_routes(registry={})
    assert set(routes) == {"/"}
    callback = pn.config.authorize_callback
    assert callback(_info("eve@example.com"), "/") is True
    # Admin, with no project file yet, writes the directory beside the file it would make.
    project = Project(str(tmp_path / "flowdash.yaml"))
    users.directory_for(project, create=True).set_access(mode=INVITED)
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE


def test_the_admin_link_is_taken_when_admins_exist_elsewhere(tmp_path):
    from panel_flowdash.admin.access import admin_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin
    from panel_flowdash.project import Project

    project = Project(str(tmp_path / "flowdash.yaml"))
    reset_admin_token()
    token = admin_token()
    assert (
        claim_admin(project, "auth:eve@example.com", token, other_admins=lambda: True) == "taken"
    )


def test_revoking_a_nonmember_leaves_a_revoked_membership_in_one_step(directory):
    directory.see("sam@example.com")
    assert directory.revoke("sam@example.com", by="ann")
    person = directory.person("sam@example.com")
    assert person.revoked_at is not None and not person.active


def test_a_failed_revoke_leaves_no_membership(directory, monkeypatch):
    directory.see("sam@example.com")
    monkeypatch.setattr(directory.db, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        directory.revoke("sam@example.com")
    monkeypatch.undo()
    assert directory.person("sam@example.com").role is None


def test_a_read_failure_of_the_users_section_is_not_open_access(tmp_path, monkeypatch):
    from panel_flowdash.project import load_project

    path = tmp_path / "flowdash.yaml"
    path.write_text("users:\n  access: invited\n")
    project = load_project(path, {}, lazy=True)
    original = type(path).read_text

    def fail(self, *args, **kwargs):
        if self == path:
            raise OSError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "read_text", fail)
    with pytest.raises(users.DirectoryUnavailable):
        users.users_section(project, strict=True)


def test_an_unknown_saved_mode_is_not_open_access():
    with pytest.raises(users.DirectoryUnavailable):
        users.access_settings({}, {"mode": "everyone"})


def test_opening_an_invite_page_changes_nothing(oauth, directory, monkeypatch):
    from panel_flowdash.ui.access_page import Branding, invite_page

    directory.invite(["ann@example.com"])
    gate = _gate(directory)
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: _info("ann@example.com")))
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "ann"))
    invite_page(gate, Branding(title="App"), None)
    assert len(directory.invites()) == 1
    assert directory.person("ann@example.com") is None


def test_the_invite_is_used_only_when_the_host_allows_it(oauth, directory):
    directory.invite(["ann@example.com"])
    gate = _gate(directory)
    assert gate.authorize(_info("ann@example.com"), "/", lambda: False) is False
    assert len(directory.invites()) == 1
    assert gate.authorize(_info("ann@example.com"), "/", lambda: True) is True
    assert directory.invites() == []


# ---------------------------------------------------------------------------
# Failing closed and revocation
# ---------------------------------------------------------------------------


def test_a_malformed_project_file_refuses_through_the_route_builder(oauth, tmp_path, monkeypatch):
    from panel_flowdash import app as app_module
    from panel_flowdash.app import FlowDashApp

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(app_module, "_working_settings_dir", lambda: tmp_path)
    (tmp_path / "flowdash.yaml").write_text("users:\n  access: [invited\n")
    FlowDashApp.build_routes(registry={})
    callback = pn.config.authorize_callback
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE


def test_a_local_directory_without_sqlalchemy_is_unavailable(tmp_path, monkeypatch):
    import sys

    from panel_flowdash.project import Project

    project = Project(str(tmp_path / "flowdash.yaml"))
    users.directory_for(project, create=True).set_access(mode=INVITED)
    monkeypatch.setitem(sys.modules, "sqlalchemy", None)
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(project, create=False)
    gate = AccessGate(directory=lambda create=False: users.directory_for(project, create=create))
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    assert gate.check(_info("eve@example.com"), "eve").reason == "unavailable"


def test_a_relative_sqlite_url_without_sqlalchemy_is_unavailable(tmp_path, monkeypatch):
    import sys

    from panel_flowdash.project import Project

    (tmp_path / "flowdash.yaml").write_text("database:\n  url: sqlite:///assets.db\n")
    for name in ("sqlalchemy", "sqlalchemy.engine"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(Project(str(tmp_path / "flowdash.yaml")), create=False)


def test_revoking_withdraws_older_invites_but_a_later_invite_works(oauth, directory):
    gate = _gate(directory)
    assert gate.authorize(_info("ann@example.com"), "/") is True
    directory.invite(["ann@example.com"])
    directory.revoke("ann@example.com")
    assert directory.invites() == []
    decision = gate.check(_info("ann@example.com"), "ann")
    assert (decision.allowed, decision.reason) == (False, "revoked")
    directory.invite(["ann@example.com"])
    assert gate.authorize(_info("ann@example.com"), "/") is True
    assert directory.person("ann@example.com").active


def test_removing_withdraws_pending_invites(oauth, directory):
    directory.add_member("ann@example.com")
    directory.invite(["ann@example.com"], role=ADMIN)
    # Removing someone with access is refused and withdraws nothing.
    assert not directory.remove("ann@example.com")
    assert [i.email for i in directory.invites()] == ["ann@example.com"]
    directory.revoke("ann@example.com")
    directory.invite(["ann@example.com"], role=ADMIN)
    assert directory.remove("ann@example.com")
    assert directory.invites() == []
    assert not _gate(directory).check(_info("ann@example.com"), "ann").allowed


def test_an_invite_is_not_admitted_when_the_directory_is_gone(oauth, directory):
    directory.invite(["ann@example.com"])
    gone = iter([directory, None])
    gate = AccessGate(directory=lambda create=False: next(gone))
    decision = gate.decide(_info("ann@example.com"), "ann")
    assert (decision.allowed, decision.reason) == (False, "unavailable")


def test_refusals_after_a_decision_keep_its_mode(oauth, directory, monkeypatch):
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    trail = AuditTrail()
    gate = _gate(directory, {"access": INVITED}, trail=trail)
    install_gate(gate)
    directory.invite(["ann@example.com"])
    assert gate.authorize(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    # The invite is withdrawn between the check and its use.
    directory.invite(["bob@example.com"])
    decision = gate.check(_info("bob@example.com"), "bob")
    directory.remove_invite(directory.invite_for("bob@example.com").id)
    refused = gate.admit(decision, _info("bob@example.com"), "bob")
    assert (refused.allowed, refused.mode) == (False, INVITED)
    gate.refuse(refused, "bob")
    details = [e["details"] for e in trail.entries() if e["action"] == "sign-in refused"]
    assert details == ["Not invited (mode: invited people only)"] * 2


def test_the_refusal_names_the_mode_saved_in_the_directory(oauth, directory):
    trail = AuditTrail()
    directory.set_access(mode=INVITED)
    gate = _gate(directory, trail=trail)
    assert gate.authorize(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    (entry,) = [e for e in trail.entries() if e["action"] == "sign-in refused"]
    assert entry["details"] == "Not invited (mode: invited people only)"


def test_a_failing_audit_log_does_not_stop_a_refusal(oauth, directory):
    def broken():
        raise RuntimeError("no sink")

    gate = AccessGate(
        directory=lambda create=False: directory,
        settings_section=lambda: {"access": INVITED},
        audit=broken,
    )
    assert gate.authorize(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE


@pytest.mark.parametrize(
    ("info", "user", "shown"),
    [
        ({"email": "Ann@Example.com"}, "ann", True),
        ({"email": "eve@example.com"}, "eve", False),
        ({}, "ann", False),
    ],
)
def test_the_invite_page_shows_the_invite_only_to_its_address(
    oauth, directory, monkeypatch, info, user, shown
):
    from panel_flowdash.ui.access_page import Branding, invite_page

    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    (invite,) = directory.invite(["ann@example.com"], note="See you there", invited_by="Bob")
    gate = _gate(directory)
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: info))
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: user))
    page = invite_page(gate, Branding(title="App"), invite.id)
    text = " ".join(str(getattr(o, "object", "")) for o in page.select())
    assert ("See you there" in text) is shown
    assert ("Bob invited you" in text) is shown


def test_the_admin_link_is_refused_while_an_admin_source_is_unreadable(tmp_path):
    from panel_flowdash.admin.access import admin_token, check_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin
    from panel_flowdash.project import Project

    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  title: App\n")
    project = Project(str(path))
    path.write_text("general: [broken\n")
    reset_admin_token()
    token = admin_token()
    assert claim_admin(project, "auth:eve@example.com", token) == "unreadable"
    assert check_token(token)

    def unreadable():
        raise users.DirectoryUnavailable("down")

    path.write_text("general:\n  admins: []\n")
    assert claim_admin(project, "auth:eve", token, other_admins=lambda: False) == "claimed"
    reset_admin_token()
    token = admin_token()
    path.write_text("general:\n  admins: []\n")
    assert claim_admin(project, "auth:eve", token, other_admins=unreadable) == "unreadable"
    assert claim_admin(project, "auth:eve", token, lambda: unreadable()) == "unreadable"
    assert check_token(token)


def test_a_warm_permissions_cache_does_not_let_an_admin_be_claimed(tmp_path):
    import os

    from panel_flowdash.admin.access import admin_token, check_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig
    from panel_flowdash.command.serve import _admins_may_exist, _project_auth_config

    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: []\npermissions: {}\n")
    current = _project_auth_config(AuthConfig(), {}, path, tmp_path)
    assert current().admin_groups == frozenset()
    app = FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
    )
    assert app._fresh_admin_groups() == frozenset()
    path.write_text("general:\n  admins: []\npermissions:\n  admin_groups: 5\n")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    # The last good permissions still serve requests, but not a first-admin claim.
    assert current().admin_groups == frozenset()
    assert _admins_may_exist(current, path, tmp_path) is True
    assert app._admins_may_exist() is True
    reset_admin_token()
    token = admin_token()
    outcome = claim_admin(
        app._settings_project(),
        "auth:eve@example.com",
        token,
        lambda: app._fresh_admin_groups(),
        other_admins=lambda: app._other_admins_exist(strict=True),
    )
    assert outcome == "unreadable"
    assert check_token(token)
    assert "eve" not in path.read_text()


def test_serve_withholds_the_admin_link_when_admin_groups_cannot_be_read(tmp_path):
    from panel_flowdash.auth import AuthConfig
    from panel_flowdash.command.serve import _admins_may_exist, _project_auth_config

    path = tmp_path / "flowdash.yaml"
    path.write_text("permissions:\n  admin_groups: {broken: [}\n")
    current = _project_auth_config(AuthConfig(), {}, path, tmp_path)
    assert _admins_may_exist(current, path, tmp_path) is True
    path.write_text("general:\n  admins: 5\n")
    current = _project_auth_config(AuthConfig(), {}, path, tmp_path)
    assert _admins_may_exist(current, path, tmp_path) is True


# ---------------------------------------------------------------------------
# Races, in independent PostgreSQL transactions
# ---------------------------------------------------------------------------


@pytest.fixture
def pg_directories(directory):
    if directory.db.engine.dialect.name != "postgresql":
        pytest.skip("Needs FLOWDASH_TEST_DATABASE_URL set to a PostgreSQL database")
    return users.UserDirectory(directory.db), users.UserDirectory(directory.db)


def _hold(directory, name, inside, wait=0.5):
    """Make *directory*'s *name* signal *inside* and hold its transaction open a moment."""
    import time

    original = getattr(directory, name)

    def held(*args, **kwargs):
        result = original(*args, **kwargs)
        inside.set()
        time.sleep(wait)
        return result

    setattr(directory, name, held)


def _run(target):
    import threading

    outcome = {}

    def work():
        try:
            outcome["value"] = target()
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=work)
    thread.start()
    return thread, outcome


def test_a_revoke_during_a_sign_in_that_uses_an_invite_holds(oauth, pg_directories):
    import threading

    signing_in, admin = pg_directories
    signing_in.invite(["ann@example.com"])
    inside = threading.Event()
    _hold(signing_in, "_user_id", inside)
    thread, outcome = _run(lambda: signing_in.consume("ann@example.com"))
    assert inside.wait(5)
    admin.revoke("ann@example.com")
    thread.join(5)
    assert outcome.get("value") is not None
    assert admin.invites() == []
    decision = _gate(admin).check(_info("ann@example.com"), "ann")
    assert (decision.allowed, decision.reason) == (False, "revoked")


def test_a_sign_in_during_a_revoke_uses_no_invite(oauth, pg_directories):
    import threading

    signing_in, admin = pg_directories
    signing_in.invite(["ann@example.com"])
    inside = threading.Event()
    _hold(admin, "_withdraw_invites", inside)
    thread, outcome = _run(lambda: admin.revoke("ann@example.com"))
    assert inside.wait(5)
    assert signing_in.consume("ann@example.com") is None
    thread.join(5)
    assert outcome.get("value") is True
    assert not _gate(signing_in).check(_info("ann@example.com"), "ann").allowed


def test_withdrawing_an_invite_during_its_sign_in_admits_one_way_only(oauth, pg_directories):
    import threading

    signing_in, admin = pg_directories
    (invite,) = admin.invite(["ann@example.com"])
    inside = threading.Event()
    _hold(signing_in, "_user_id", inside)
    thread, outcome = _run(lambda: signing_in.consume("ann@example.com"))
    assert inside.wait(5)
    removed = admin.remove_invite(invite.id)
    thread.join(5)
    used = outcome.get("value")
    # Either the sign-in used it and the withdrawal found nothing, or the reverse.
    assert (removed is None) == (used is not None)
    person = admin.person("ann@example.com")
    assert (person is not None and person.active) == (used is not None)


def test_a_revoke_during_a_replacement_invite_withdraws_the_new_invite(oauth, pg_directories):
    import threading

    inviting, admin = pg_directories
    admin.invite(["ann@example.com"])
    inside = threading.Event()
    _hold(inviting, "_withdraw_invites", inside)
    thread, outcome = _run(lambda: inviting.invite(["ann@example.com"], role=ADMIN))
    assert inside.wait(5)
    assert admin.revoke("ann@example.com") is True
    thread.join(5)
    assert len(outcome.get("value", [])) == 1
    assert admin.invites() == []
    decision = _gate(admin).check(_info("ann@example.com"), "ann")
    assert (decision.allowed, decision.reason) == (False, "revoked")
    # An invite made after the revocation still lets them back in.
    admin.invite(["ann@example.com"])
    assert _gate(admin).check(_info("ann@example.com"), "ann").allowed


def test_two_invites_at_once_leave_one_pending_invite(pg_directories):
    import threading

    first, second = pg_directories
    inside = threading.Event()
    _hold(first, "_withdraw_invites", inside)
    one, first_outcome = _run(lambda: first.invite(["ann@example.com"]))
    assert inside.wait(5)
    two, second_outcome = _run(lambda: second.invite(["ann@example.com"], role=ADMIN))
    one.join(10)
    two.join(10)
    assert "value" in first_outcome and "value" in second_outcome
    assert len(first.invites()) == 1


def test_a_local_logo_is_embedded_in_the_sign_in_pages(tmp_path):
    from panel_flowdash.ui.access_page import Branding, _brand

    logo = tmp_path / "logo.svg"
    logo.write_text("<svg/>")
    brand = _brand(Branding(title="App", logo=str(logo)))
    assert "data:image/svg+xml;base64," in brand
    assert str(tmp_path) not in brand


def test_the_sign_in_pages_embed_only_images(tmp_path):
    from panel_flowdash.ui.access_page import Branding, _brand

    secret = tmp_path / ".env"
    secret.write_text("FLOWDASH_SECRET_KEY=hunter2")
    disguised = tmp_path / "logo.png"
    disguised.write_text("FLOWDASH_SECRET_KEY=hunter2")
    for logo in (str(secret), str(disguised), "file:///etc/passwd", "javascript:alert(1)"):
        assert "<img" not in _brand(Branding(title="App", logo=logo))
    assert 'src="https://example.com/logo.png"' in _brand(
        Branding(title="App", logo="https://example.com/logo.png")
    )


def test_an_edit_keeping_the_timestamp_still_stops_an_admin_claim(tmp_path):
    import os

    from panel_flowdash.admin.access import admin_token, check_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig

    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: []\npermissions:\n  admin_groups: []\n")
    app = FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
    )
    assert app._fresh_admin_groups() == frozenset()
    stat = path.stat()
    path.write_text("general:\n  admins: []\npermissions:\n  admin_groups: [owner]\n")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert app._fresh_admin_groups() == frozenset({"owner"})
    reset_admin_token()
    token = admin_token()
    outcome = claim_admin(
        app._settings_project(),
        "auth:eve@example.com",
        token,
        lambda: app._fresh_admin_groups(),
        other_admins=lambda: app._other_admins_exist(strict=True),
    )
    assert outcome == "taken"
    assert check_token(token)


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX permissions")
def test_an_unreadable_local_directory_refuses_sign_in_and_enrollment(tmp_path):
    from panel_flowdash.project import load_project

    users.directory_for(None, project_dir=tmp_path).invite(
        ["eve@example.com"], invited_by="auth:admin"
    )
    flowdash = tmp_path / ".flowdash"
    flowdash.chmod(0)
    try:
        with pytest.raises(users.DirectoryUnavailable):
            users.directory_for(None, project_dir=tmp_path, create=False)
        with pytest.raises(users.DirectoryUnavailable):
            users.directory_url(None, None, tmp_path, create=False)
    finally:
        flowdash.chmod(0o755)
    assert users.directory_for(None, project_dir=tmp_path, create=False) is not None
    (tmp_path / "flowdash.yaml").write_text("general:\n  admins: []\n")
    project = load_project(tmp_path / "flowdash.yaml", {}, lazy=True)
    os.chmod(tmp_path, 0o600)
    try:
        with pytest.raises(OSError):
            from panel_flowdash.project import file_present

            file_present(tmp_path / "flowdash.yaml")
        with pytest.raises(users.DirectoryUnavailable):
            users.users_section(project, strict=True)
    finally:
        os.chmod(tmp_path, 0o755)


def test_a_directory_where_the_local_file_belongs_is_unavailable(tmp_path):
    (tmp_path / users.USERS_FILE).mkdir(parents=True)
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(None, project_dir=tmp_path, create=False)


# ---------------------------------------------------------------------------
# Saved settings that can't be trusted, and one gate per process
# ---------------------------------------------------------------------------


def _corrupt_access(directory, data):
    import sqlalchemy as sa

    directory.set_access(mode=INVITED)
    table = directory._access
    directory.db.run(lambda conn: conn.execute(sa.update(table).values(data_json=data)))


@pytest.mark.parametrize(
    "data",
    [
        "{not json",
        '{"mode": null}',
        '{"mode": ""}',
        '"invited"',
        '{"mode": "invited", "domains": "example.com"}',
        '{"mode": "invited", "extra": 1}',
    ],
)
def test_saved_settings_that_are_not_valid_refuse_everyone_but_named_admins(
    oauth, tmp_path, monkeypatch, data
):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: [auth:root@example.com]\n")
    project = Project(str(path))
    _corrupt_access(users.directory_for(project, create=True), data)
    FlowDashApp.build_routes(registry={}, project=project)
    callback = pn.config.authorize_callback
    gate = installed_gate()
    assert gate.check(_info("eve@example.com"), "eve@example.com").reason == "unavailable"
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "root@example.com"))
    assert callback(_info("root@example.com"), "/") is True


def test_saved_settings_that_are_not_valid_withhold_and_refuse_the_admin_link(tmp_path):
    from panel_flowdash.admin.access import admin_token, check_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig
    from panel_flowdash.command.serve import _admins_may_exist, _project_auth_config

    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: []\n")
    app = FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
    )
    FlowDashApp.build_routes(registry={}, project_dir=tmp_path)
    current = _project_auth_config(AuthConfig(), {}, path, tmp_path)
    assert app._admins_may_exist() is False
    assert _admins_may_exist(current, path, tmp_path) is False
    _corrupt_access(app._user_directory(create=True), '{"mode": null}')
    assert app._admins_may_exist() is True
    assert _admins_may_exist(current, path, tmp_path) is True
    reset_admin_token()
    token = admin_token()
    outcome = claim_admin(
        app._settings_project(),
        "auth:eve@example.com",
        token,
        lambda: app._fresh_admin_groups(),
        other_admins=lambda: app._other_admins_exist(strict=True),
    )
    assert outcome == "unreadable"
    assert check_token(token)
    assert "eve" not in path.read_text()


@pytest.mark.skipif(sys.platform == "win32", reason="Symbolic links need privileges on Windows")
def test_a_dangling_link_where_the_local_file_belongs_is_unavailable(oauth, tmp_path):
    target = tmp_path / "moved" / "users.db"
    link = tmp_path / users.USERS_FILE
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    assert not target.exists()
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(None, project_dir=tmp_path, create=False)
    gate = AccessGate(
        directory=lambda create=False: users.directory_for(
            None, project_dir=tmp_path, create=create
        )
    )
    assert gate.check(_info("eve@example.com"), "eve").reason == "unavailable"


def test_an_admin_named_in_an_unreadable_project_file_is_not_let_in(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "root@example.com"))
    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: [auth:root@example.com]\n")
    FlowDashApp.build_routes(registry={}, project=Project(str(path)))
    gate = installed_gate()
    assert gate.check(_info("root@example.com"), "root@example.com").reason == "admin"
    path.write_text("general:\n  admins: [auth:root@example.com\n")
    assert gate.check(_info("root@example.com"), "root@example.com").reason == "unavailable"
    path.write_text("general:\n  admins: []\n")
    assert gate.check(_info("root@example.com"), "root@example.com").reason == "signed_in"
    monkeypatch.setenv(users.ADMINS_ENV, "root@example.com")
    assert gate.check(_info("root@example.com"), "root@example.com").reason == "admin"


def test_a_directory_admin_gets_in_as_admin(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    path = tmp_path / "flowdash.yaml"
    path.write_text("users:\n  access: invited\n")
    project = Project(str(path))
    directory = users.directory_for(project, create=True)
    directory.invite(["ann@example.com"], ADMIN)
    FlowDashApp.build_routes(registry={}, project=project)
    callback = pn.config.authorize_callback
    assert callback(_info("ann@example.com"), "/") is True
    assert directory.person("ann@example.com").role == ADMIN
    gate = installed_gate()
    assert gate.check(_info("ann@example.com"), "ann@example.com").role == ADMIN


def test_another_apps_gate_in_the_same_process_refuses_everyone(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    first = Project(str(tmp_path / "one.yaml"))
    FlowDashApp.build_routes(registry={}, project=first)
    # The same app's routes built again keep it working.
    FlowDashApp.build_routes(registry={}, project=first)
    assert pn.config.authorize_callback(_info("eve@example.com"), "/") is True
    gate = installed_gate()
    FlowDashApp.build_routes(registry={}, project=Project(str(tmp_path / "two.yaml")))
    assert gate.conflict and installed_gate().conflict
    assert pn.config.authorize_callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    assert gate.check(_info("eve@example.com"), "eve").reason == "unavailable"
    # Without sign-in nothing is refused.
    monkeypatch.setattr(pn.config, "oauth_provider", None)
    assert pn.config.authorize_callback({}, "/") is True


def test_the_no_access_page_names_no_mode_it_cant_read(oauth, directory, monkeypatch):
    from panel_flowdash.ui.access_page import Branding, no_access_page

    _corrupt_access(directory, "{not json")
    gate = _gate(directory)
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: _info("eve@example.com")))
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "eve"))
    page = no_access_page(gate, Branding(title="App"))
    text = " ".join(str(getattr(o, "object", "")) for o in page.select())
    assert "Sign-in isn't available right now" in text


# ---------------------------------------------------------------------------
# Revocations without an email, broken mounts, first sign-ins and bad rows
# ---------------------------------------------------------------------------


def test_a_revoked_account_signing_in_without_its_email_stays_refused(
    oauth, directory, monkeypatch
):
    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    gate = _gate(directory)
    info = _info("ann@example.com", id=42)
    assert gate.authorize(info, "/") is True
    directory.revoke("ann@example.com")
    assert gate.check(info, "octo").reason == "revoked"
    # The next connection's claims leave the email out: the account is still known.
    assert gate.check({"id": 42}, "octo").reason == "revoked"
    assert gate.check(_info("new@example.com", id=42), "octo").reason == "revoked"
    monkeypatch.setattr(gate, "url_prefix", "/app")
    assert gate.route("/apple") == "/apple"
    monkeypatch.setattr(gate, "url_prefix", "")
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "octo"))
    assert gate.authorize({"id": 42}, "/") == users.NO_ACCESS_ROUTE
    # A different account of that provider is not caught by it.
    assert gate.check({"id": 7}, "someone").allowed


def test_a_revoked_login_is_matched_when_the_subject_is_missing(oauth, directory, monkeypatch):
    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    directory.see("ann@example.com", provider="github", login="octo")
    directory.revoke("ann@example.com")
    assert _gate(directory).check({}, "octo").reason == "revoked"


@pytest.mark.skipif(sys.platform == "win32", reason="Symbolic links need privileges on Windows")
def test_a_directory_mount_that_is_gone_is_not_a_new_project(oauth, tmp_path):
    from panel_flowdash.project import file_present

    (tmp_path / ".flowdash").symlink_to(tmp_path / "mount" / "gone")
    with pytest.raises(OSError):
        file_present(tmp_path / users.USERS_FILE)
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_for(None, project_dir=tmp_path, create=False)

    def opened(create=False):
        return users.directory_for(None, project_dir=tmp_path, create=create)

    gate = AccessGate(directory=opened)
    assert gate.check(_info("eve@example.com"), "eve").reason == "unavailable"
    # Admitting someone the decision let in reads the directory strictly too.
    decision = users.Decision(True, "signed_in", MEMBER, email="eve@example.com", mode=SIGNED_IN)
    assert gate.admit(decision, _info("eve@example.com"), "eve").reason == "unavailable"
    admin = users.Decision(True, "admin", ADMIN, email="root@example.com")
    assert gate.admit(admin, _info("root@example.com"), "root").allowed
    assert not (tmp_path / "mount").exists()


def test_a_project_whose_directory_mount_is_gone_offers_no_admin_link(tmp_path):
    from panel_flowdash.admin.access import admin_token
    from panel_flowdash.admin.sections import check_token, claim_admin
    from panel_flowdash.project import Project

    (tmp_path / ".flowdash").symlink_to(tmp_path / "mount" / "gone")
    path = tmp_path / "flowdash.yaml"
    path.write_text("general:\n  admins: []\n")
    project = Project(str(path))

    def directory_admins():
        return bool(users.directory_admins(users.directory_for(project, create=False)))

    token = admin_token()
    assert claim_admin(project, "auth:eve", token, other_admins=directory_admins) == "unreadable"
    assert check_token(token)


@pytest.mark.parametrize(
    "section, email, reason",
    [
        ({"access": DOMAINS, "domains": ["example.com"]}, "ann@example.com", "domain"),
        ({"access": DOMAINS, "domains": ["example.com"]}, "eve@example.org", "not_invited"),
        ({"access": INVITED}, "eve@example.org", "not_invited"),
    ],
)
def test_the_first_sign_in_of_a_new_project_gets_the_right_answer(
    oauth, tmp_path, section, email, reason
):
    gate = AccessGate(
        directory=lambda create=False: users.directory_for(
            None, project_dir=tmp_path, create=create
        ),
        settings_section=lambda: section,
    )
    assert not (tmp_path / users.USERS_FILE).exists()
    assert gate.check(_info(email), email).reason == reason


def _corrupt_role(directory, table, role):
    import sqlalchemy as sa

    table = getattr(directory, table)
    directory.db.run(lambda conn: conn.execute(sa.update(table).values(role=role)))


@pytest.mark.parametrize("role", ["", "owner"])
def test_a_stored_role_that_is_not_valid_grants_nothing(oauth, directory, role):
    from panel_flowdash.admin.access import admin_token
    from panel_flowdash.admin.sections import check_token, claim_admin
    from panel_flowdash.project import Project

    directory.set_access(mode=INVITED)
    directory.add_member("ann@example.com", ADMIN)
    _corrupt_role(directory, "_members", role)
    with pytest.raises(users.DirectoryUnavailable):
        directory.person("ann@example.com")
    assert _gate(directory).check(_info("ann@example.com"), "ann").reason == "unavailable"
    with pytest.raises(users.DirectoryUnavailable):
        users.directory_admins(directory)
    token = admin_token()
    outcome = claim_admin(
        Project(), "auth:eve", token, other_admins=lambda: bool(users.directory_admins(directory))
    )
    assert outcome == "unreadable" and check_token(token)
    directory.invite(["bo@example.com"])
    _corrupt_role(directory, "_invites", role)
    assert _gate(directory).check(_info("bo@example.com"), "bo").reason == "unavailable"


def test_the_last_admin_is_kept_in_one_transaction(directory):
    directory.add_member("ann@example.com", ADMIN)
    directory.add_member("bo@example.com", ADMIN)
    assert directory.set_role("ann@example.com", MEMBER, keep_admins=1)
    with pytest.raises(users.LastAdmin):
        directory.set_role("bo@example.com", MEMBER, keep_admins=1)
    with pytest.raises(users.LastAdmin):
        directory.revoke("bo@example.com", keep_admins=1)
    assert directory.person("bo@example.com").active
    # Admins named elsewhere let the last one in the directory go.
    assert directory.revoke("bo@example.com", keep_admins=0)


def test_saving_access_settings_changed_meanwhile_is_refused(directory):
    directory.set_access(mode=SIGNED_IN)
    directory.set_access(mode=INVITED)
    with pytest.raises(users.AccessChanged):
        directory.set_access(expected={"mode": SIGNED_IN}, contact="ops")
    assert directory.access() == {"mode": INVITED}
    directory.set_access(expected={"mode": INVITED, "contact": ""}, contact="ops")
    assert directory.access() == {"mode": INVITED, "contact": "ops"}


def test_two_demotions_at_once_keep_an_admin(pg_directories):
    import threading

    first, second = pg_directories
    first.add_member("ann@example.com", ADMIN)
    first.add_member("bo@example.com", ADMIN)
    inside = threading.Event()
    _hold(first, "_keep_admins", inside)
    one, first_outcome = _run(lambda: first.set_role("ann@example.com", MEMBER, keep_admins=1))
    assert inside.wait(5)
    two, second_outcome = _run(lambda: second.revoke("bo@example.com", keep_admins=1))
    one.join(10)
    two.join(10)
    assert first_outcome.get("value") is True
    assert isinstance(second_outcome.get("error"), users.LastAdmin)
    assert users.directory_admins(first) == ["bo@example.com"]


def test_an_invite_in_flight_does_not_demote_the_admin_it_became(oauth, directory):
    directory.add_member("kim@example.com", ADMIN)
    directory.see("bo@example.com")
    directory.invite(["bo@example.com"], MEMBER)
    gate = _gate(directory)
    decision = gate.check(_info("bo@example.com"), "bo")
    assert decision.reason == "invite"
    # Meanwhile, in Users: Bo is made admin and Kim a member, so Bo is the only admin.
    directory.add_member("bo@example.com", MEMBER)
    directory.set_role("bo@example.com", ADMIN, keep_admins=1)
    directory.set_role("kim@example.com", MEMBER, keep_admins=1)
    admitted = gate.admit(decision, _info("bo@example.com"), "bo")
    assert (admitted.allowed, admitted.role) == (True, ADMIN)
    assert users.directory_admins(directory) == ["bo@example.com"]
    # The invite is used up, not left to apply later.
    assert directory.invites() == []


def test_a_sign_in_during_a_restore_keeps_the_restored_admin(oauth, pg_directories):
    import threading

    signing_in, admin = pg_directories
    admin.add_member("kim@example.com", ADMIN)
    admin.add_member("bo@example.com", ADMIN)
    admin.revoke("bo@example.com")
    admin.invite(["bo@example.com"], MEMBER)
    decision = _gate(signing_in).check(_info("bo@example.com"), "bo")
    assert decision.reason == "invite"
    inside = threading.Event()
    # Bo is restored as admin while their first sign-in uses the older member invite.
    _hold(admin, "_lock_email", inside)
    thread, outcome = _run(lambda: admin.restore("bo@example.com"))
    assert inside.wait(5)
    admitted = _gate(signing_in).admit(decision, _info("bo@example.com"), "bo")
    thread.join(5)
    assert outcome.get("value") is True
    assert (admitted.allowed, admitted.role) == (True, ADMIN)
    assert admin.set_role("kim@example.com", MEMBER, keep_admins=1)
    assert users.directory_admins(admin) == ["bo@example.com"]
    assert admin.invites() == []


@pytest.mark.parametrize("created_later", [False, True])
def test_deleting_a_discovered_project_file_keeps_sign_in_limited(
    oauth, tmp_path, monkeypatch, created_later
):
    from panel_flowdash.app import FlowDashApp

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    path = tmp_path / "flowdash.yaml"
    if not created_later:
        path.write_text("users:\n  access: invited\n")
    FlowDashApp.build_routes(registry={}, project_dir=tmp_path)
    callback = pn.config.authorize_callback
    if created_later:
        assert callback(_info("eve@example.com"), "/") is True
        path.write_text("users:\n  access: invited\n")
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    path.unlink()
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    assert installed_gate().check(_info("eve@example.com"), "eve").reason == "unavailable"
