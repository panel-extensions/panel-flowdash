"""The user directory, invites, access modes and the sign-in gate (panel_flowdash.users)."""

from __future__ import annotations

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
    assert signed_in_email({"email": "Ada@Example.com"}) == "ada@example.com"
    assert signed_in_email({"email": "ada@example.com", "email_verified": False}) is None
    assert signed_in_email({"email": "ada@example.com", "email_verified": "false"}) is None
    assert signed_in_email({}, "Ada@Example.com") == "ada@example.com"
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
    assert person is not None and person.role is None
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
    info = {"email": "eve@example.com"}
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
    assert gate.authorize({"email": "ADA@example.com", "name": "Ada"}, "/") is True
    assert directory.invites() == []
    assert directory.person("ada@example.com").active
    assert [e["action"] for e in trail.entries()] == ["invite used"]
    # Revoked: the next request is refused.
    directory.revoke("ada@example.com")
    assert gate.authorize({"email": "ada@example.com"}, "/") == users.NO_ACCESS_ROUTE


def test_the_gate_lets_admins_in_with_an_empty_directory(oauth, directory):
    gate = _gate(directory, {"access": INVITED}, admin=True)
    assert gate.authorize({"email": "philipp@example.com"}, "/") is True


def test_the_gate_uses_the_mode_saved_from_admin(oauth, directory):
    gate = _gate(directory)
    assert gate.authorize({"email": "eve@example.com"}, "/") is True
    # Someone an open mode let in becomes a member, so revoking them works.
    assert directory.person("eve@example.com").role == MEMBER
    directory.set_access(mode=DOMAINS, domains=["example.org"])
    assert gate.authorize({"email": "fay@example.com"}, "/") == users.NO_ACCESS_ROUTE
    assert gate.authorize({"email": "gus@example.org"}, "/") is True


def test_the_gate_fails_closed_without_a_directory(oauth):
    gate = AccessGate(directory=lambda: None, settings_section=lambda: {"access": INVITED})
    assert gate.authorize({"email": "ada@example.com"}, "/") == users.NO_ACCESS_ROUTE
    admin = AccessGate(
        directory=lambda: None,
        settings_section=lambda: {"access": INVITED},
        is_admin=lambda: True,
    )
    assert admin.authorize({"email": "ada@example.com"}, "/") is True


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
    assert callback({"email": "ada@example.com"}, "/") is True
    assert callback({"email": "eve@example.org"}, "/") is False
    assert seen == ["ada@example.com", "eve@example.org"]
    # Installing again replaces the gate, not the host's callback.
    again = _gate(directory, {"access": INVITED})
    install_gate(again)
    assert installed_gate() is again
    assert pn.config.authorize_callback({"email": "eve@example.com"}, "/") == (
        users.NO_ACCESS_ROUTE
    )
    assert seen == ["ada@example.com", "eve@example.org"]
