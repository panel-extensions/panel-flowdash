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


def test_roles_groups_revoke_restore_and_remove(directory):
    directory.add_member("bo@example.com", name="Bo")
    directory.add_member("bo@example.com", ADMIN)
    assert directory.person("bo@example.com").role == MEMBER
    assert directory.set_role("bo@example.com", ADMIN)
    assert directory.set_groups("bo@example.com", ["ops", "analysts", "ops"])
    person = directory.person("bo@example.com")
    assert (person.role, person.groups) == (ADMIN, ("analysts", "ops"))

    assert directory.revoke("bo@example.com", by="philipp@example.com")
    person = directory.person("bo@example.com")
    assert not person.active and person.revoked_by == "philipp@example.com"
    assert directory.restore("bo@example.com")
    assert directory.person("bo@example.com").active

    assert directory.remove("bo@example.com")
    person = directory.person("bo@example.com")
    # Dropped from the list, but still refused: removing is not a way back in.
    assert person is not None and person.removed_at is not None and not person.active
    assert person.revoked_at is not None
    assert directory.people() == []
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
        directory=lambda: directory,
        settings_section=lambda: section or {},
        is_admin=lambda: admin,
        audit=lambda: trail,
    )


def test_the_gate_sends_the_uninvited_to_the_no_access_page(oauth, directory):
    trail = AuditTrail()
    gate = _gate(directory, {"access": INVITED}, trail=trail)
    info = _info("eve@example.com")
    assert gate.authorize(info, "/") == users.NO_ACCESS_ROUTE
    assert gate.authorize(info, "/dash/abc") == users.NO_ACCESS_ROUTE
    assert gate.authorize(info, users.NO_ACCESS_ROUTE) is True
    # The invite page explains a mismatch itself.
    assert gate.authorize(info, f"{users.INVITE_ROUTE}/xyz") is True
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
    gate = AccessGate(directory=lambda: None, settings_section=lambda: {"access": INVITED})
    assert gate.authorize(_info("ada@example.com"), "/") == users.NO_ACCESS_ROUTE
    admin = AccessGate(
        directory=lambda: None,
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
    install_gate(gate)
    callback = pn.config.authorize_callback
    assert installed_gate() is gate
    assert callback(_info("ada@example.com"), "/") is True
    assert callback(_info("eve@example.org"), "/") is False
    assert seen == ["ada@example.com", "eve@example.org"]
    # Installing again replaces the gate, not the host's callback.
    again = _gate(directory, {"access": INVITED})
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

    def opened():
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


def test_unverified_and_login_only_accounts(oauth, directory):
    gate = _gate(directory, admin=True)
    # An admin entry matched on an unverified address is not trusted.
    unverified = {"email": "philipp@example.com", "email_verified": False}
    assert gate.check(unverified, "philipp@example.com").reason == "no_email"
    open_gate = _gate(directory)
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


def test_each_app_keeps_its_own_gate(oauth, directory, monkeypatch):
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    open_gate = AccessGate(directory=lambda: directory, routes=("/", "/sales"))
    closed = AccessGate(
        directory=lambda: directory,
        settings_section=lambda: {"access": INVITED},
        routes=("/", "/ops"),
        url_prefix="/internal",
    )
    install_gate(open_gate)
    install_gate(closed)
    callback = pn.config.authorize_callback
    assert callback(_info("eve@example.com"), "/sales") is True
    assert callback(_info("eve@example.com"), "/internal/ops") == "/internal/no-access"
    assert installed_gate("/sales") is open_gate
    # Only the gate's own pages are exempt, not what is below them.
    assert closed.authorize(_info("eve@example.com"), "/internal/invite/abc") is True
    assert closed.authorize(_info("eve@example.com"), "/internal/invite/abc/x") != True
    assert closed.authorize(_info("eve@example.com"), "/internal/no-access/x") != True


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


def test_two_apps_cannot_share_or_replace_a_gate(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.chdir(tmp_path)
    first = Project(None)
    FlowDashApp.build_routes(registry={}, project=first)
    # The same app's routes built again keep its one gate.
    FlowDashApp.build_routes(registry={}, project=first)
    assert len(pn.config.authorize_callback._flowdash_access_gates) == 1
    with pytest.raises(ValueError, match="same route"):
        FlowDashApp.build_routes(registry={}, project=Project(None))
    # A prefixed app below a route the root app serves.
    with pytest.raises(ValueError, match="same route"):
        FlowDashApp.build_routes(registry={}, project=Project(None), url_prefix="/admin")
    FlowDashApp.build_routes(registry={}, project=Project(None), url_prefix="/team")
    callback = pn.config.authorize_callback
    assert len(callback._flowdash_access_gates) == 2
    assert installed_gate("/admin/users") is not installed_gate("/team/admin/users")
    assert installed_gate("/team/admin/users") is not None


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


def test_the_gate_of_a_registry_only_app_uses_the_store_admin_writes(oauth, tmp_path, monkeypatch):
    from panel_flowdash import app as app_module
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.project import Project

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(app_module, "_working_settings_dir", lambda: tmp_path)
    routes = FlowDashApp.build_routes(registry={})
    assert users.INVITE_ROUTE in routes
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


@pytest.mark.parametrize(
    ("admins", "env", "directory_admin", "moves", "kept"),
    [
        ([], "", True, False, True),
        ([], "", True, True, False),
        ([], "ann@example.com", False, True, True),
        (["auth:ann@example.com"], "", False, True, True),
        ([], "", False, False, False),
    ],
)
def test_the_import_counts_every_admin_source_as_the_import_leaves_it(
    monkeypatch, admins, env, directory_admin, moves, kept
):
    import types

    from panel_flowdash.admin.transfer import ProjectTransfer
    from panel_flowdash.auth import Identity

    monkeypatch.setenv(users.ADMINS_ENV, env)
    identity = Identity(user="ann@example.com", oauth_user="ann@example.com")
    app = types.SimpleNamespace(
        _admin_by_token=False,
        _code_auth_config=None,
        _auth_code_fields=dict,
        _fresh_identity=lambda config: identity,
        _directory_admin=lambda identity: directory_admin,
        _access_gate_now=lambda: None,
    )
    section = types.SimpleNamespace(_app=app)
    assert ProjectTransfer._keeps_admin(section, admins, {}, directory_moves=moves) is kept


@pytest.mark.parametrize("moves", [False, True])
def test_an_admin_group_from_the_directory_left_behind_does_not_count(oauth, directory, moves):
    import types

    from panel_flowdash.admin.transfer import ProjectTransfer
    from panel_flowdash.auth import Identity

    directory.add_member("ann@example.com", groups=["ops"])
    gate = _gate(directory)
    identity = Identity(
        user="ann@example.com",
        oauth_user="ann@example.com",
        groups=frozenset({"ops"}),
        user_info=_info("ann@example.com"),
    )
    app = types.SimpleNamespace(
        _admin_by_token=False,
        _code_auth_config=None,
        _auth_code_fields=dict,
        _fresh_identity=lambda config: identity,
        _directory_admin=lambda identity: False,
        _access_gate_now=lambda: gate,
    )
    section = types.SimpleNamespace(_app=app)
    permissions = {"admin_groups": ["ops"]}
    kept = ProjectTransfer._keeps_admin(section, [], permissions, directory_moves=moves)
    assert kept is not moves


# ---------------------------------------------------------------------------
# Failing closed, revocation, gates per app and the MCP routes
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
    directory.remove("ann@example.com")
    assert directory.invites() == []
    assert not _gate(directory).check(_info("ann@example.com"), "ann").allowed


def test_an_invite_is_not_admitted_when_the_directory_is_gone(oauth, directory):
    directory.invite(["ann@example.com"])
    gone = iter([directory, None])
    gate = AccessGate(directory=lambda create=False: next(gone))
    decision = gate.decide(_info("ann@example.com"), "ann")
    assert (decision.allowed, decision.reason) == (False, "unavailable")


def _project_app(root, name):
    path = root / name
    path.mkdir()
    (path / "flowdash.yaml").write_text("users:\n  access: invited\n")
    return path


def test_another_app_with_the_same_routes_is_refused_and_a_prefix_separates_them(
    oauth, tmp_path, monkeypatch
):
    from panel_flowdash.app import FlowDashApp

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    first = _project_app(tmp_path, "a")
    second = _project_app(tmp_path, "b")
    FlowDashApp.build_routes(registry={}, project_dir=first)
    gates = pn.config.authorize_callback._flowdash_access_gates
    # The same app built again replaces its own gate.
    FlowDashApp.build_routes(registry={}, project_dir=first)
    assert len(pn.config.authorize_callback._flowdash_access_gates) == 1
    with pytest.raises(ValueError, match="same route"):
        FlowDashApp.build_routes(registry={}, project_dir=second)
    assert pn.config.authorize_callback._flowdash_access_gates[0].key == gates[0].key
    routes = FlowDashApp.build_routes(registry={}, project_dir=second, url_prefix="/b")
    assert len(pn.config.authorize_callback._flowdash_access_gates) == 2
    assert installed_gate("/b/").url_prefix == "/b"
    assert installed_gate("/").url_prefix == ""
    factory = routes["/"]
    assert not any(
        "url_prefix" in cell.cell_contents
        for cell in factory.__closure__
        if isinstance(cell.cell_contents, dict)
    )


def test_an_unclaimed_route_is_checked_by_every_gate_before_any_invite_is_used(
    oauth, directory, monkeypatch
):
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    directory.invite(["ann@example.com"])
    open_gate = AccessGate(directory=lambda create=False: directory, routes=("/",))
    closed = AccessGate(
        directory=lambda create=False: None,
        settings_section=lambda: {"access": INVITED},
        routes=("/",),
        url_prefix="/x",
    )
    install_gate(open_gate)
    install_gate(closed)
    assert installed_gate("/oauth/mcp/start") is None
    assert pn.config.authorize_callback(_info("ann@example.com"), "/oauth/mcp/start") != True
    assert len(directory.invites()) == 1


def test_mcp_routes_need_the_gate_and_the_host_and_a_used_invite(oauth, directory, monkeypatch):
    host_allows = {"ok": True}
    monkeypatch.setattr(pn.config, "authorize_callback", lambda info: host_allows["ok"])
    gate = _gate(directory, {"access": INVITED})
    gate.routes = ("/",)
    install_gate(gate)
    directory.invite(["ann@example.com"])
    decision = users.check_request(_info("ann@example.com"), "ann", "/oauth/mcp/start", gate)
    assert not decision.allowed
    assert len(directory.invites()) == 1
    directory.add_member("bob@example.com")
    assert users.check_request(_info("bob@example.com"), "bob", "/oauth/mcp/start", gate).allowed
    host_allows["ok"] = False
    decision = users.check_request(_info("bob@example.com"), "bob", "/oauth/mcp/start", gate)
    assert (decision.allowed, decision.reason) == (False, "host")


@pytest.mark.parametrize("a_first", [True, False])
@pytest.mark.parametrize("bound", [True, False])
def test_mcp_requests_take_groups_and_role_from_their_own_app(
    oauth, sql_database, monkeypatch, a_first, bound
):
    import types

    from panel_flowdash.oauth_routes import OAuthRouteContext, _resolve_request_identity

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "ann"))
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: _info("ann@example.com")))
    a_dir = users.UserDirectory(sql_database, workspace="a")
    b_dir = users.UserDirectory(sql_database, workspace="b")
    a_dir.add_member("ann@example.com", role=ADMIN, groups=["ops"])
    b_dir.add_member("ann@example.com")
    a = _gate(a_dir, {"access": INVITED})
    a.routes, a.url_prefix = ("/",), "/a"
    b = _gate(b_dir, {"access": INVITED})
    b.routes, b.url_prefix = ("/",), "/b"
    for gate in (a, b) if a_first else (b, a):
        install_gate(gate)

    def resolve(path, gate):
        request = types.SimpleNamespace(
            path=path, cookies={}, headers={}, remote_ip="203.0.113.5", connection=None
        )
        ctx = OAuthRouteContext(
            get_manager=lambda: None, get_servers=dict, get_gate=lambda: gate if bound else None
        )
        return _resolve_request_identity(types.SimpleNamespace(request=request), ctx)

    identity, signed_in, _, admin = resolve("/a/oauth/mcp/start", a)
    assert signed_in and admin and "ops" in identity.groups
    identity, signed_in, _, admin = resolve("/b/oauth/mcp/start", b)
    assert signed_in and not admin and "ops" not in identity.groups
    if not bound:
        # A path neither app serves, with nothing saying whose it is.
        assert resolve("/oauth/mcp/start", None)[0] is None


def test_refusals_after_a_decision_keep_its_mode(oauth, directory, monkeypatch):
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    trail = AuditTrail()
    gate = _gate(directory, {"access": INVITED}, trail=trail)
    gate.routes = ("/",)
    install_gate(gate)
    directory.invite(["ann@example.com"])
    # MCP: a pending invite is no admission yet.
    assert not users.check_request(_info("ann@example.com"), "ann", "/oauth/mcp", gate).allowed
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
    assert app._fresh_admin_groups(strict=True) == frozenset()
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
        lambda: app._fresh_admin_groups(strict=True),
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
    assert _admins_may_exist(lambda: AuthConfig(), path, tmp_path) is True


def _session(allowed):
    import types

    from panel_flowdash.app import FlowDashApp

    app = types.SimpleNamespace(ended=[], allowed=allowed)
    app._still_let_in = lambda: app.allowed["ok"]
    app._end_session = lambda: (app.ended.append(True), setattr(app, "_access_ended", True))
    app._guard_document = types.MethodType(FlowDashApp._guard_document, app)
    return app


def test_a_revoked_session_applies_nothing_the_browser_sends_afterwards():
    from bokeh.document import Document
    from bokeh.models import Div

    doc = Document()
    div = Div(text="before")
    doc.add_root(div)
    allowed = {"ok": True}
    app = _session(allowed)
    app._guard_document(doc)

    def change(text):
        return {
            "events": [
                {
                    "kind": "ModelChanged",
                    "model": {"id": div.id},
                    "attr": "text",
                    "new": text,
                }
            ]
        }

    doc.apply_json_patch(change("allowed"))
    assert div.text == "allowed"
    allowed["ok"] = False
    doc.apply_json_patch(change("after revoke"))
    assert div.text == "allowed"
    assert app.ended == [True]
    allowed["ok"] = True
    doc.apply_json_patch(change("still ended"))
    assert div.text == "allowed"


def test_a_group_taken_away_stops_applying_to_an_open_session(monkeypatch):
    import types

    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import Identity

    fresh = {"groups": frozenset({"viewers", "sales"})}
    app = types.SimpleNamespace(
        _identity=Identity(user="ann", groups=frozenset({"viewers", "sales"})),
        _code_auth_config=None,
        _read_permissions=lambda: None,
        _auth_code_fields=dict,
    )
    app._fresh_identity = lambda config: Identity(user="ann", groups=fresh["groups"])
    app._retire_session = lambda: setattr(app, "retired", True)
    monkeypatch.setattr(pn.state, "_location", None, raising=False)
    FlowDashApp._refresh_groups(app)
    assert app._identity.groups == {"viewers", "sales"}
    assert not hasattr(app, "retired")
    fresh["groups"] = frozenset({"sales"})
    FlowDashApp._refresh_groups(app)
    assert app._identity.groups == {"sales"}
    assert app.retired


def _retiring_session(doc, groups):
    import types

    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import Identity

    app = types.SimpleNamespace(
        _identity=Identity(user="ann", groups=frozenset({"ops"})),
        _code_auth_config=None,
        _read_permissions=lambda: None,
        _auth_code_fields=dict,
        _content_wrapper=None,
        _access_gate_now=lambda: None,
    )
    app._fresh_identity = lambda config: Identity(user="ann", groups=groups["now"])
    for name in ("_refresh_groups", "_retire_session", "_end_session", "_guard_document"):
        setattr(app, name, types.MethodType(getattr(FlowDashApp, name), app))
    app._still_let_in = lambda: (app._refresh_groups(), not app.__dict__.get("revoked"))[1]
    app._guard_document(doc)
    return app


def _change(model, text):
    return {
        "events": [
            {"kind": "ModelChanged", "model": {"id": model.id}, "attr": "text", "new": text}
        ]
    }


@pytest.mark.parametrize("lose", ["group", "access"])
def test_a_retired_session_runs_neither_the_change_nor_its_callbacks(monkeypatch, lose):
    from bokeh.document import Document
    from bokeh.models import Div

    doc = Document()
    div = Div(text="before")
    doc.add_root(div)
    from panel.io.state import set_curdoc

    ran = []
    div.on_change("text", lambda attr, old, new: ran.append("action"))
    doc.add_periodic_callback(lambda: ran.append("tick"), 1000)
    groups = {"now": frozenset({"ops"})}
    monkeypatch.setattr(pn.state, "_location", None, raising=False)
    with set_curdoc(doc):
        assert len(doc.session_callbacks) == 1
        app = _retiring_session(doc, groups)
        doc.apply_json_patch(_change(div, "allowed"))
        assert div.text == "allowed" and ran == ["action"]
        if lose == "group":
            groups["now"] = frozenset()
        else:
            app.revoked = True
        doc.apply_json_patch(_change(div, "after"))
    assert div.text == "allowed" and ran == ["action"]
    assert app._access_ended
    assert doc.session_callbacks == []
    assert not pn.state._periodic.get(doc)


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
    assert "value" in first_outcome or "value" in second_outcome
    assert len(first.invites()) == 1


def test_a_local_logo_is_embedded_in_the_sign_in_pages(tmp_path):
    from panel_flowdash.ui.access_page import Branding, _brand

    logo = tmp_path / "logo.svg"
    logo.write_text("<svg/>")
    brand = _brand(Branding(title="App", logo=str(logo)))
    assert "data:image/svg+xml;base64," in brand
    assert str(tmp_path) not in brand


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
    assert app._fresh_admin_groups(strict=True) == frozenset()
    stat = path.stat()
    path.write_text("general:\n  admins: []\npermissions:\n  admin_groups: [owner]\n")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert app._fresh_admin_groups(strict=True) == frozenset({"owner"})
    reset_admin_token()
    token = admin_token()
    outcome = claim_admin(
        app._settings_project(),
        "auth:eve@example.com",
        token,
        lambda: app._fresh_admin_groups(strict=True),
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


def test_two_apps_sharing_a_project_but_not_their_admins_do_not_replace_each_others_gate(
    oauth, tmp_path, monkeypatch
):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import AuthConfig

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    root = _project_app(tmp_path, "a")
    FlowDashApp.build_routes(registry={}, project_dir=root, auth_config=AuthConfig())
    callback = pn.config.authorize_callback
    assert callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE
    with pytest.raises(ValueError, match="same route"):
        FlowDashApp.build_routes(
            registry={},
            project_dir=root,
            auth_config=AuthConfig(admin_groups=frozenset({"everyone"})),
        )
    assert pn.config.authorize_callback is callback
    assert pn.config.authorize_callback(_info("eve@example.com"), "/") == users.NO_ACCESS_ROUTE


def test_every_variant_of_an_app_route_has_its_gate(oauth, tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp

    monkeypatch.setattr(pn.config, "authorize_callback", None)
    routes = FlowDashApp.build_routes(registry={}, project_dir=_project_app(tmp_path, "a"))
    gate = installed_gate("/")
    for path in (
        "/admin/users",
        "/admin/users/",
        "/admin/users/autoload.js",
        "/admin/users/ws",
        "/dashboards/",
        "/",
        "/ws",
    ):
        assert installed_gate(path) is gate, path
    from bokeh.document import Document
    from panel.io.state import set_curdoc

    doc = Document()
    with set_curdoc(doc):
        try:
            routes["/"]()
        except Exception:
            pass
    assert doc._flowdash_access_gate is gate


def _signed_in_session(**attrs):
    import types

    from panel_flowdash.auth import Identity

    app = types.SimpleNamespace(
        _access_ended=False,
        _identity=Identity(user="eve@example.com", oauth_user="eve@example.com"),
        _refresh_groups=lambda: None,
        _is_admin=False,
        _admin_by_token=False,
        _still_admin=lambda: False,
    )
    app._retire_session = lambda: setattr(app, "retired", True)
    app.__dict__.update(attrs)
    return app


def test_a_signed_in_session_no_gate_answers_for_is_not_let_in(oauth, monkeypatch):
    from panel_flowdash.app import FlowDashApp

    app = _signed_in_session(_access_gate_now=lambda: None)
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    assert FlowDashApp._still_let_in(app)
    gate = AccessGate(directory=lambda create=False: None, routes=("/other",))
    users.install_gate(gate)
    assert not FlowDashApp._still_let_in(app)


def test_an_admin_demoted_to_member_has_their_session_retired(oauth, monkeypatch):
    import types

    from panel_flowdash.app import FlowDashApp

    gate = types.SimpleNamespace(check=lambda *a: types.SimpleNamespace(allowed=True))
    admin = {"still": True}
    app = _signed_in_session(
        _access_gate_now=lambda: gate, _is_admin=True, _still_admin=lambda: admin["still"]
    )
    assert FlowDashApp._still_let_in(app)
    assert not hasattr(app, "retired")
    admin["still"] = False
    assert FlowDashApp._still_let_in(app)
    assert app.retired
