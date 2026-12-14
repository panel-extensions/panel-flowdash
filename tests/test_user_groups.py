"""Groups in the user directory, admin groups at sign-in and the grants the sign-in provider gives."""

from __future__ import annotations

import getpass
import os

import pytest

pytest.importorskip("sqlalchemy")

import panel as pn

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.admin import ADMIN_ROUTE
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import (
    AuthConfig,
    EntraGraphConfig,
    GroupSources,
    Identity,
    regroup,
    resolve_identity,
)
from panel_flowdash.permissions import project_permissions
from panel_flowdash.project import PROJECT_FILE

ME = getpass.getuser()


@pytest.fixture
def sign_in(monkeypatch):
    """Sign in with Google: ``sign_in(email, **claims)`` returns the account's user info."""
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    users._REFUSED.clear()
    state: dict = {}
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: state.get("user")))
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: state.get("info")))

    def signed_in(email, **claims):
        state["user"] = email
        state["info"] = {"email": email, "email_verified": True, **claims}
        return state["info"]

    yield signed_in
    users._REFUSED.clear()


def _serve(tmp_path, text, **params):
    """Write the project file and build the app's routes; return its path and the gate."""
    path = tmp_path / PROJECT_FILE
    path.write_text(text)
    FlowDashApp.build_routes(registry={}, project_dir=tmp_path, **params)
    return path, users.installed_gate()


def _app(tmp_path, **params):
    params.setdefault("auth_config", AuthConfig())
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


def _keep_stamp(path, text):
    """Rewrite *path* keeping its timestamp, as an edit within the clock's resolution does."""
    stamp = path.stat()
    path.write_text(text)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


INVITED_OPS = "users:\n  access: invited\npermissions:\n  admin_groups: [ops]\n"


# ---------------------------------------------------------------------------
# Admin groups at the gate
# ---------------------------------------------------------------------------


def test_an_admin_group_from_the_sign_in_lets_them_in(sign_in, tmp_path):
    _, gate = _serve(tmp_path, INVITED_OPS)
    callback = pn.config.authorize_callback
    kim = sign_in("kim@example.com", groups=["ops"])
    assert callback(kim, "/") is True
    assert gate.check(kim, "kim@example.com").reason == "admin"
    eve = sign_in("eve@example.com", groups=["sales"])
    assert callback(eve, "/") == users.NO_ACCESS_ROUTE


def test_a_removed_admin_grant_is_not_kept_from_a_warm_cache(sign_in, tmp_path):
    path, gate = _serve(tmp_path, INVITED_OPS)
    kim = sign_in("kim@example.com", groups=["ops"])
    assert gate.check(kim, "kim@example.com").reason == "admin"
    assert project_permissions(path)["admin_groups"] == ["ops"]
    _keep_stamp(path, "users:\n  access: invited\npermissions:\n  admin_groups: []\n")
    # The cache keyed by timestamp still has the grant; admission and Admin don't use it.
    assert project_permissions(path)["admin_groups"] == ["ops"]
    assert gate.check(kim, "kim@example.com").reason == "not_invited"
    assert not _app(tmp_path)._is_admin


@pytest.mark.parametrize(
    "broken", ["permissions:\n  admin_groups: 5\n", "permissions:\n  admin_groups: [ops\n"]
)
def test_unreadable_admin_groups_refuse_all_but_named_admins(sign_in, tmp_path, broken):
    path, gate = _serve(tmp_path, INVITED_OPS)
    kim = sign_in("kim@example.com", groups=["ops"])
    project_permissions(path)
    path.write_text("users:\n  access: invited\n" + broken)
    assert gate.check(kim, "kim@example.com").reason == "unavailable"
    assert not _app(tmp_path)._is_admin


def test_a_named_admin_gets_in_while_the_admin_groups_cant_be_read(sign_in, tmp_path):
    _, gate = _serve(
        tmp_path,
        "general:\n  admins: ['auth:ann@example.com']\nusers:\n  access: invited\n"
        "permissions:\n  admin_groups: 5\n",
    )
    ann = sign_in("ann@example.com")
    assert gate.check(ann, "ann@example.com").reason == "admin"


def test_untrusted_group_claims_no_longer_make_an_admin(sign_in, tmp_path):
    text = "permissions:\n  admin_groups: [ops]\n  group_claims: [{}]\n"
    path, gate = _serve(tmp_path, text.format("groups"))
    kim = sign_in("kim@example.com", groups=["ops"])
    app = _app(tmp_path)
    assert app._is_admin and app._still_admin()
    section = app._admin_view(f"{ADMIN_ROUTE}/users").view("users")
    _keep_stamp(path, text.format("roles"))
    assert gate.check(kim, "kim@example.com").reason == "signed_in"
    assert not app._still_admin()
    assert section.invite(["eve@example.com"]) == ([], [])
    assert section.directory(create=True).invites() == []


def test_the_first_session_after_a_claim_is_untrusted_is_no_admin(sign_in, tmp_path):
    text = "permissions:\n  admin_groups: [ops]\n  group_claims: [{}]\n"
    path, _ = _serve(tmp_path, text.format("groups"))
    sign_in("kim@example.com", groups=["ops"])
    # Only the cache read for page permissions has seen the file, not a strict read.
    project_permissions(path)
    _keep_stamp(path, text.format("roles"))
    assert not _app(tmp_path)._is_admin


def test_header_and_graph_groups_count_only_while_trusted():
    graph = EntraGraphConfig(
        tenant_id="contoso.onmicrosoft.com", client_id="id", client_secret="s"
    )
    identity = Identity(
        user="kim",
        oauth_user="kim",
        groups=frozenset({"ops", "g1"}),
        sources=GroupSources(header=("X-Groups", frozenset({"ops"})), graph=frozenset({"g1"})),
    )
    trusted = regroup(identity, AuthConfig(group_header="x-groups", entra_graph=graph))
    assert trusted.groups == {"ops", "g1"}
    assert trusted.provider_groups == {"ops", "g1"}
    assert regroup(identity, AuthConfig()).groups == frozenset()
    assert regroup(identity, AuthConfig(group_header="X-Other")).groups == frozenset()
    # Made without resolve_identity: nothing to build again from.
    given = Identity(user="kim", groups=frozenset({"ops"}))
    assert regroup(given, AuthConfig()) is given


def test_groups_a_callback_gives_as_an_iterator_count(sign_in, tmp_path):
    sign_in("kim@example.com")
    config = AuthConfig(admin_groups=frozenset({"ops"}), resolve_groups=lambda i: iter(["ops"]))
    app = _app(tmp_path, auth_config=config)
    assert "ops" in app._identity.groups
    assert app._identity.provider_groups == {"ops"}
    assert app._is_admin and app._still_admin()


# ---------------------------------------------------------------------------
# Groups in the directory
# ---------------------------------------------------------------------------


def test_directory_groups_count_for_permissions_and_admin(sign_in, tmp_path):
    _, gate = _serve(tmp_path, INVITED_OPS)
    directory = gate.directory(create=True)
    directory.add_member("kim@example.com", users.MEMBER, ["sales", " sales", ""])
    kim = sign_in("kim@example.com")
    assert directory.person("kim@example.com").groups == ("sales",)
    assert resolve_identity(AuthConfig()).groups == {"sales"}
    assert gate.check(kim, "kim@example.com").reason == "member"
    directory.set_groups("kim@example.com", ["ops"])
    assert gate.check(kim, "kim@example.com").reason == "admin"
    app = _app(tmp_path)
    assert app._is_admin
    directory.set_groups("kim@example.com", [])
    assert not app._still_admin()
    directory.set_groups("kim@example.com", ["ops"])
    directory.revoke("kim@example.com")
    assert gate.groups_for(kim, "kim@example.com") == frozenset()
    assert gate.check(kim, "kim@example.com").reason == "revoked"


def test_unreadable_directory_groups_refuse_rather_than_drop(sign_in, tmp_path):
    import sqlalchemy as sa

    _, gate = _serve(tmp_path, INVITED_OPS)
    directory = gate.directory(create=True)
    directory.add_member("kim@example.com", users.MEMBER, ["ops"])
    members = directory._members
    directory.db.run(lambda conn: conn.execute(sa.update(members).values(groups_json="{bad")))
    kim = sign_in("kim@example.com")
    with pytest.raises(users.DirectoryUnavailable):
        gate.groups_for(kim, "kim@example.com", strict=True)
    assert gate.check(kim, "kim@example.com").reason == "unavailable"
    assert not _app(tmp_path)._is_admin


def test_an_invite_gives_its_groups_to_the_membership(sign_in, tmp_path):
    _, gate = _serve(tmp_path, "users:\n  access: invited\n")
    directory = gate.directory(create=True)
    (invite,) = directory.invite(["kim@example.com"], users.MEMBER, ["sales", "eng"])
    assert invite.groups == ("eng", "sales")
    assert directory.invites()[0].groups == ("eng", "sales")
    kim = sign_in("kim@example.com")
    assert pn.config.authorize_callback(kim, "/") is True
    assert directory.person("kim@example.com").groups == ("eng", "sales")


def test_the_ledger_keeps_the_sign_ins_groups_apart(tmp_path):
    from panel_flowdash.sql_store import Database, SQLUsageLedger

    for ledger in (
        UsageLedger(tmp_path / "usage.json"),
        SQLUsageLedger(Database(f"sqlite:///{tmp_path / 'usage.db'}")),
    ):
        ledger.see("kim", ["ops", "sales"], provider_groups=["ops"])
        person = ledger.people()["kim"]
        assert (person["groups"], person["provider_groups"]) == (["ops", "sales"], ["ops"])


# ---------------------------------------------------------------------------
# Apps sharing a process
# ---------------------------------------------------------------------------


def test_apps_with_different_group_policies_in_code_do_not_share_a_gate(sign_in, tmp_path):
    def build(config):
        FlowDashApp.build_routes(registry={}, project_dir=tmp_path, auth_config=config)
        return users.installed_gate()

    first = build(AuthConfig(admin_groups=frozenset({"ops"})))
    assert not build(AuthConfig(admin_groups=frozenset({"ops"}))).conflict
    assert not first.conflict
    assert build(AuthConfig(admin_groups=frozenset({"ops"}), resolve_groups=lambda i: ())).conflict


# ---------------------------------------------------------------------------
# Admin > Users
# ---------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path):
    path = tmp_path / PROJECT_FILE
    path.write_text(
        f"general:\n  admins: [{ME}]\npermissions:\n  admin_groups: [operators]\n"
        "  people:\n    tom@example.com:\n      groups: [eng]\n"
    )
    return path


@pytest.fixture
def section(project, tmp_path):
    app = _app(tmp_path)
    return app._admin_view(f"{ADMIN_ROUTE}/users").view("users")


def _row(section, email):
    return next(r for r in section._people.object if r["id"] == email)


def _locked(row):
    return isinstance(row["role"], list)


def test_groups_edited_in_users_are_saved_and_audited(section):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    section.refresh()
    row = _row(section, "tom@example.com")
    assert (row["groups"]["fixed"], row["groups"]["value"]) == (["eng"], [])
    assert not row["groups"]["disabled"]
    # The project file's group stays where it is: only the directory's are edited here.
    assert section.set_groups("tom@example.com", ["eng", "sales"])
    assert directory.person("tom@example.com").groups == ("sales",)
    assert _row(section, "tom@example.com")["groups"]["value"] == ["sales"]
    (entry,) = [e for e in section._app._audit_trail().entries() if e.get("action") == "groups"]
    assert (entry["target"], entry["details"]) == ("tom@example.com", "+ sales")
    assert "sales" in section._known_groups()


def test_invites_with_groups(section):
    made, _ = section.invite(["ann@example.com"], users.MEMBER, None, ["sales"])
    assert made[0].groups == ("sales",)
    assert section._invites.object[0]["groups"] == [{"label": "sales"}]
    dialog = section.open_invite()
    assert "operators" in dialog.groups.options
    dialog.emails.value = "bo@example.com"
    dialog.groups.value = ["eng"]
    (invite,) = dialog.create()
    assert invite.groups == ("eng",)


def test_visitors_and_the_revoked_have_no_groups_to_edit(section):
    directory = section.directory(create=True)
    directory.see("sam@example.com", name="Sam")
    directory.add_member("tom@example.com")
    directory.revoke("tom@example.com")
    section.refresh()
    for email in ("sam@example.com", "tom@example.com"):
        assert _row(section, email)["groups"]["disabled"]
        assert not section.set_groups(email, ["sales"])


def test_a_provider_admin_group_locks_the_row_and_refuses_revoke(section):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    section._app._usage_ledger().see(
        "tom@example.com", ["operators"], provider_groups=["operators"]
    )
    section.refresh()
    row = _row(section, "tom@example.com")
    assert _locked(row) and "from the sign-in" in row["role"][0]["title"]
    assert row["menu"] == []
    assert not section.revoke("tom@example.com")
    assert directory.person("tom@example.com").active


def test_a_group_taken_away_here_is_not_taken_for_the_providers(section):
    directory = section.directory(create=True)
    directory.add_member("ann@example.com", users.ADMIN)
    directory.add_member("tom@example.com", users.MEMBER, ["operators"])
    # The visit recorded the group, but it came from the directory, not the sign-in.
    section._app._usage_ledger().see("tom@example.com", ["operators"], provider_groups=[])
    section.refresh()
    row = _row(section, "tom@example.com")
    assert not _locked(row) and row["role"]["label"] == "Admin"
    assert [item["action"] for item in row["menu"]] == ["revoke"]
    assert section.set_groups("tom@example.com", [])
    row = _row(section, "tom@example.com")
    assert not _locked(row) and row["role"]["label"] == "Member"
    assert section.revoke("tom@example.com")


def test_a_newly_configured_admin_group_locks_a_recorded_provider_group(section, project):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    section._app._usage_ledger().see("tom@example.com", ["sales"], provider_groups=["sales"])
    section.refresh()
    assert not _locked(_row(section, "tom@example.com"))
    _keep_stamp(project, project.read_text().replace("[operators]", "[operators, sales]"))
    section.refresh()
    assert _locked(_row(section, "tom@example.com"))
    assert not section.revoke("tom@example.com")
    assert directory.person("tom@example.com").active


def test_a_group_from_two_sources_stays_after_removing_one(section):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com", users.MEMBER, ["operators"])
    section._app._usage_ledger().see(
        "tom@example.com", ["operators"], provider_groups=["operators"]
    )
    section.refresh()
    assert _locked(_row(section, "tom@example.com"))
    assert section.set_groups("tom@example.com", [])
    row = _row(section, "tom@example.com")
    assert _locked(row) and row["groups"]["fixed"] == ["eng", "operators"]
    assert not section.revoke("tom@example.com")


def test_the_last_admin_keeps_the_group_that_makes_them_one(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("permissions:\n  admin_groups: [ops]\n")
    app = _app(tmp_path)
    app._is_admin = app._admin_by_token = True
    section = app._admin_view(f"{ADMIN_ROUTE}/users").view("users")
    directory = section.directory(create=True)
    directory.add_member("tom@example.com", users.MEMBER, ["ops"])
    section.refresh()
    assert _row(section, "tom@example.com")["role"]["label"] == "Admin"
    assert not section.set_groups("tom@example.com", [])
    assert "last admin" in section._alert.object
    assert directory.person("tom@example.com").groups == ("ops",)


def test_a_role_admin_in_an_admin_group_keeps_their_role_controls(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("permissions:\n  admin_groups: [ops]\n")
    app = _app(tmp_path)
    app._is_admin = app._admin_by_token = True
    section = app._admin_view(f"{ADMIN_ROUTE}/users").view("users")
    directory = section.directory(create=True)
    directory.add_member("ann@example.com", users.ADMIN, ["ops"])
    directory.add_member("tom@example.com", users.ADMIN)
    section.refresh()
    row = _row(section, "ann@example.com")
    assert row["role"]["label"] == "Admin"
    assert "member" in [item["action"] for item in row["menu"]]
    directory.revoke("tom@example.com")
    section.refresh()
    # Their role keeps them admin, so the group can go even when they are the only admin.
    assert section.set_groups("ann@example.com", [])
    assert directory.person("ann@example.com").groups == ()
    assert _row(section, "ann@example.com")["role"]["label"] == "Admin"


def test_unreadable_permissions_change_nothing_in_users(section, project):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    project.write_text(f"general:\n  admins: [{ME}]\npermissions:\n  admin_groups: 5\n")
    assert section.people() is None
    assert not section.set_groups("tom@example.com", ["sales"])
    assert not section.revoke("tom@example.com")
    assert directory.person("tom@example.com").active
