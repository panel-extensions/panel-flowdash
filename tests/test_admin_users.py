"""The Users section of the admin view: access checks, roles, invites, errors and audit rows."""

from __future__ import annotations

import getpass
import json

import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.admin import ADMIN_ROUTE, users as users_admin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE, Project, load_project

ME = getpass.getuser()
SECRET = "password=hunter2 postgresql://u:p@h/db"


@pytest.fixture
def app(tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
    )


@pytest.fixture
def section(app):
    return app._admin_view(f"{ADMIN_ROUTE}/users").view("users")


@pytest.fixture
def demote(section, tmp_path):
    def apply():
        (tmp_path / PROJECT_FILE).write_text("general:\n  admins: []\n")

    return apply


def _actions(section):
    return [e for e in section._app._audit_trail().entries() if e["kind"] == "access"]


def _row(section, email):
    return next(r for r in section._people.object if r["id"] == email)


def test_inviting_lists_the_invite_and_audits_each_address(section):
    made, skipped = section.invite(["A@example.com", "b@example.com", "not an address"])
    assert sorted(i.email for i in made) == ["a@example.com", "b@example.com"]
    assert skipped == []
    assert sorted(r["person"]["name"] for r in section._invites.object) == [
        "a@example.com",
        "b@example.com",
    ]
    rows = [e for e in _actions(section) if e["action"] == "invite"]
    assert sorted(e["target"] for e in rows) == ["a@example.com", "b@example.com"]
    assert rows[0]["person"] == ME


def test_someone_with_access_is_not_invited_again(section):
    section.directory(create=True).add_member("tom@example.com")
    made, skipped = section.invite(["tom@example.com"])
    assert made == [] and skipped == ["tom@example.com"]


def test_roles_revoke_restore_and_remove(section):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    directory.add_member("ann@example.com", users.ADMIN)
    section.refresh()
    assert _row(section, "tom@example.com")["role"]["label"] == "Member"

    assert section.set_role("tom@example.com", users.ADMIN)
    assert directory.person("tom@example.com").role == users.ADMIN
    assert section.set_role("tom@example.com", users.MEMBER)
    assert section.revoke("tom@example.com")
    assert not directory.person("tom@example.com").active
    assert _row(section, "tom@example.com")["role"]["label"] == "Revoked"
    assert section.restore("tom@example.com")
    assert directory.person("tom@example.com").active
    assert section.revoke("tom@example.com")
    assert section.remove("tom@example.com")
    assert "tom@example.com" not in section.people()
    assert [e["action"] for e in _actions(section)] == [
        "role",
        "role",
        "revoke",
        "restore",
        "revoke",
        "remove",
    ]


def test_someone_an_open_mode_let_in_can_be_made_admin_or_revoked(section):
    directory = section.directory(create=True)
    directory.see("sam@example.com", name="Sam")
    directory.see("eve@example.com")
    section.refresh()
    assert _row(section, "sam@example.com")["person"]["name"] == "Sam"
    assert section.set_role("sam@example.com", users.ADMIN)
    assert directory.person("sam@example.com").role == users.ADMIN
    assert section.revoke("eve@example.com")
    assert directory.person("eve@example.com").revoked_at is not None


def test_removing_someone_restored_meanwhile_keeps_them(section, monkeypatch):
    directory = section.directory(create=True)
    directory.add_member("ann@example.com", users.ADMIN)
    directory.add_member("bo@example.com", users.ADMIN)
    directory.revoke("bo@example.com")
    section.refresh()
    remove = users.UserDirectory.remove

    def interleaved(self, email, by=None):
        # Bo is restored and Ann demoted, as the last admin but one, just before the write.
        self.restore("bo@example.com")
        self.set_role("ann@example.com", users.MEMBER, keep_admins=1)
        return remove(self, email, by=by)

    monkeypatch.setattr(users.UserDirectory, "remove", interleaved)
    assert not section.remove("bo@example.com")
    assert users.directory_admins(directory) == ["bo@example.com"]
    assert "restored meanwhile" in section._alert.object
    assert _actions(section) == []


def test_the_last_admin_is_neither_demoted_nor_revoked(section):
    directory = section.directory(create=True)
    directory.add_member("ann@example.com", users.ADMIN)
    section.refresh()
    assert not section.set_role("ann@example.com", users.MEMBER)
    assert "last admin" in section._alert.object
    assert not section.revoke("ann@example.com")
    assert directory.person("ann@example.com").active
    labels = [item["label"] for item in _row(section, "ann@example.com")["menu"]]
    assert labels == []


def test_admins_named_outside_the_directory_are_locked(section, monkeypatch, tmp_path):
    monkeypatch.setenv(users.ADMINS_ENV, "root@example.com")
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}, auth:Ann@example.com]\n")
    section.directory(create=True).add_member("ann@example.com")
    section.refresh()
    people = section.people()
    assert people["ann@example.com"]["locked"] == "general.admins in the project file"
    assert people["root@example.com"]["locked"] == "FLOWDASH_ADMINS"
    assert not section.set_role("ann@example.com", users.MEMBER)
    assert not section.revoke("root@example.com")
    assert _row(section, "ann@example.com")["menu"] == []


def test_a_demoted_admin_can_change_nothing(section, demote):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    (invite,) = directory.invite(["new@example.com"])
    section.refresh()
    section.open_invite()
    assert len(section._dialog_slot) == 1
    demote()
    assert not section.revoke("tom@example.com")
    assert not section.set_role("tom@example.com", users.ADMIN)
    assert section.invite(["eve@example.com"]) == ([], [])
    assert not section.remove_invite(invite.id)
    assert section.open_access() is None
    assert directory.person("tom@example.com").active
    assert [i.email for i in directory.invites()] == ["new@example.com"]
    assert _actions(section) == []
    assert section._people.object == [] and section._invites.object == []
    assert len(section._dialog_slot) == 0


def test_a_failed_save_shows_a_fixed_message(section, monkeypatch):
    section.directory(create=True).add_member("tom@example.com")

    def boom(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(users.UserDirectory, "revoke", boom)
    assert not section.revoke("tom@example.com")
    assert section._alert.object == users_admin.SAVE_FAILED
    assert _actions(section) == []


def test_saving_the_access_mode_keeps_what_the_project_file_sets(section, tmp_path):
    settings = section.settings()
    assert settings.mode == users.SIGNED_IN and not settings.locked
    assert section.save_access(settings, users.DOMAINS, ["Example.com"], "Ann <ann@example.com>")
    saved = section.directory().access()
    assert saved == {
        "mode": users.DOMAINS,
        "domains": ["example.com"],
        "contact": "Ann <ann@example.com>",
    }
    assert _actions(section)[-1]["details"] == (
        "anyone who signs in → anyone with an email at these domains"
    )
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{ME}]\nusers:\n  access: invited\n"
    )
    settings = section.settings()
    assert settings.mode == users.INVITED and settings.locked == {"mode"}
    dialog = section.open_access()
    assert dialog.mode.disabled
    assert section.save_access(settings, users.SIGNED_IN, [], "")
    assert section.directory().access()["mode"] == users.DOMAINS


@pytest.mark.parametrize(
    "data", ["{not json", json.dumps({"mode": None}), json.dumps({"mode": ""})]
)
def test_unreadable_saved_settings_show_no_mode_and_cannot_be_edited(section, data):
    import sqlalchemy as sa

    directory = section.directory(create=True)
    directory.set_access(mode=users.INVITED)
    table = directory._access
    directory.db.run(lambda conn: conn.execute(sa.update(table).values(data_json=data)))
    assert section.settings() is None
    section.refresh()
    summary = section._summary.object
    assert "can't be read" in summary
    assert not any(label in summary for label in ("Anyone", "Invited", "invited"))
    assert section._change.disabled and section._invite_button.disabled
    assert section.open_access() is None
    assert section.open_invite() is None


def test_a_dialog_opened_before_the_settings_became_unreadable_saves_nothing(section, monkeypatch):
    section.directory(create=True)
    dialog = section.open_access()
    assert dialog is not None

    def raises(create=False):
        raise users.DirectoryUnavailable(SECRET)

    monkeypatch.setattr(section._app, "_user_directory", raises)
    dialog.mode.value = users.INVITED
    assert not dialog.save()
    assert "hunter2" not in section._alert.object
    monkeypatch.undo()
    assert section.directory().access() == {}


def test_an_unreachable_directory_is_shown_not_hidden(section, app, monkeypatch):
    def raises(create=False):
        raise users.DirectoryUnavailable(SECRET)

    monkeypatch.setattr(app, "_user_directory", raises)
    assert section.directory() is None
    assert "can't be reached" in section._alert.object
    assert "hunter2" not in section._alert.object
    assert not section.set_role("tom@example.com", users.ADMIN)
    assert "can't be reached" in section._alert.object


def test_an_audit_log_that_cant_be_opened_does_not_report_a_saved_change_as_failed(
    section, app, monkeypatch
):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")

    def broken():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(app, "_audit_trail", broken)
    assert section.revoke("tom@example.com")
    assert not directory.person("tom@example.com").active
    assert section._alert.object == users_admin.AUDIT_FAILED
    made, _ = section.invite(["new@example.com"])
    assert [i.email for i in made] == ["new@example.com"]
    assert section._alert.object == users_admin.AUDIT_FAILED


def test_an_audit_log_that_cant_be_written_does_not_report_a_saved_change_as_failed(
    section, app, monkeypatch
):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")

    def sink(entry):
        raise OSError("disk full")

    monkeypatch.setattr(app, "_audit_trail", lambda: AuditTrail(sink))
    assert section.revoke("tom@example.com")
    assert not directory.person("tom@example.com").active
    assert section._alert.visible
    assert section._alert.object == users_admin.AUDIT_FAILED
    monkeypatch.undo()
    assert section.restore("tom@example.com")
    assert not section._alert.visible


def test_the_invite_link_names_the_provider(monkeypatch):
    import panel as pn

    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    message = users_admin.invite_message("Ada", "Demo", "https://x/invite/1")
    assert "sign in with GitHub" in message and "Google" not in message
    monkeypatch.setattr(pn.config, "oauth_provider", None)
    assert "Open https://x/invite/1 and sign in using" in users_admin.invite_message(
        "Ada", "Demo", "https://x/invite/1"
    )


def _app_for(project_or_dir):
    if isinstance(project_or_dir, Project):
        where = {"project": project_or_dir}
    else:
        where = {"project_dir": project_or_dir}
    return FlowDashApp(
        registry={},
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
        **where,
    )


def _corrupt(directory, data="{not json"):
    import sqlalchemy as sa

    directory.set_access(mode=users.SIGNED_IN)
    table = directory._access
    directory.db.run(lambda conn: conn.execute(sa.update(table).values(data_json=data)))


def test_removing_a_named_admin_stops_their_users_changes(section, tmp_path):
    assert section._app._still_admin()
    (tmp_path / PROJECT_FILE).write_text("general:\n  admins: []\n")
    assert not section._app._still_admin()
    assert section.invite(["eve@example.com"]) == ([], [])
    assert section.directory(create=True).invites() == []
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}\n")
    assert not section._app._still_admin()


def test_a_new_session_reads_the_admins_as_they_are_now(tmp_path):
    path = tmp_path / PROJECT_FILE
    path.write_text(f"general:\n  admins: [{ME}]\n")
    project = load_project(path, lazy=True)
    assert _app_for(project)._is_admin
    path.write_text("general:\n  admins: []\n")
    assert not _app_for(project)._is_admin
    path.write_text(f"general:\n  admins: [{ME}\n")
    assert not _app_for(project)._is_admin


def test_admin_groups_taken_out_of_the_file_are_not_kept(tmp_path, monkeypatch):
    import os

    from panel_flowdash.auth import Identity
    from panel_flowdash.permissions import PermissionsUnavailable

    path = tmp_path / PROJECT_FILE
    path.write_text("permissions:\n  admin_groups: [ops]\n")
    app = _app_for(tmp_path)
    monkeypatch.setattr(
        app, "_identity", Identity(user="kim", oauth_user="kim", groups=frozenset({"ops"}))
    )
    assert app._fresh_admin_groups() == {"ops"}
    assert app._admin_now()
    stamp = path.stat()
    path.write_text("permissions:\n  admin_groups: [opx]\n")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert app._fresh_admin_groups() == {"opx"}
    assert not app._admin_now()
    path.write_text("permissions:\n  admin_groups: [ops\n")
    with pytest.raises(PermissionsUnavailable):
        app._fresh_admin_groups()
    assert not app._admin_now()


def test_groups_taken_from_the_actor_stop_their_users_changes(tmp_path, monkeypatch):
    import os

    import panel as pn

    path = tmp_path / PROJECT_FILE
    granted = "permissions:\n  admin_groups: [ops]\n  people:\n    kim:\n      groups: [{}]\n"
    path.write_text(granted.format("ops"))
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "kim"))
    app = _app_for(tmp_path)
    assert app._is_admin and app._still_admin()
    section = app._admin_view(f"{ADMIN_ROUTE}/users").view("users")
    # The edit keeps the file's timestamp, so only a strict read sees it.
    stamp = path.stat()
    path.write_text(granted.format("abc"))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert app._fresh_admin_groups() == {"ops"}
    assert not app._still_admin()
    assert section.invite(["eve@example.com"]) == ([], [])
    assert section.directory(create=True).invites() == []
    assert not _app_for(tmp_path)._is_admin


def test_a_deleted_project_file_grants_no_admin(tmp_path, monkeypatch):
    import panel as pn

    from panel_flowdash.admin.sections import project_admins

    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    path = tmp_path / PROJECT_FILE
    path.write_text(
        "general:\n  admins: ['auth:alice@example.com']\n"
        "permissions:\n  admin_groups: [ops]\n  people:\n    alice@example.com:\n"
        "      groups: [ops]\n"
    )
    project = load_project(path, lazy=True)
    gate, _, _ = FlowDashApp._access_gate({"project": project}, None)
    users.directory_for(project, create=True).set_access(mode=users.INVITED)
    info = {"email": "alice@example.com", "email_verified": True}
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: "alice@example.com"))
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: info))
    assert gate.check(info, "alice@example.com").reason == "admin"
    app = _app_for(project)
    assert app._is_admin
    section = app._admin_view(f"{ADMIN_ROUTE}/users").view("users")
    path.unlink()
    assert gate.check(info, "alice@example.com").reason == "unavailable"
    assert not app._still_admin()
    assert section.invite(["eve@example.com"]) == ([], [])
    assert not _app_for(project)._is_admin
    # A project with no file yet has nothing to go stale.
    unsaved = Project(str(tmp_path / "other.yaml"), {"general": {"admins": ["auth:bob"]}})
    assert project_admins(unsaved, fresh=True, strict=True) == ["auth:bob"]


def test_a_deleted_project_file_refuses_the_admin_link(tmp_path):
    from panel_flowdash.admin.access import admin_token, check_token, reset_admin_token
    from panel_flowdash.admin.sections import claim_admin

    path = tmp_path / PROJECT_FILE
    path.write_text("general:\n  admins: ['auth:alice']\n")
    project = load_project(path, lazy=True)
    path.unlink()
    reset_admin_token()
    token = admin_token()
    assert claim_admin(project, "auth:eve", token) == "unreadable"
    assert check_token(token)


def test_a_dialog_opened_before_the_mode_was_limited_does_not_reopen_it(section):
    dialog = section.open_access()
    assert dialog.settings.mode == users.SIGNED_IN
    section.directory(create=True).set_access(mode=users.INVITED, by="someone else")
    dialog.contact.value = "ops@example.com"
    assert not dialog.save()
    assert section.directory().access() == {"mode": users.INVITED}
    assert "changed meanwhile" in section._alert.object
    assert _actions(section) == []


def test_people_an_open_mode_let_in_can_be_invited_before_it_is_limited(section):
    directory = section.directory(create=True)
    directory.see("sam@example.com", name="Sam")
    section.refresh()
    assert _row(section, "sam@example.com")["role"]["label"] == "Visitor"
    dialog = section.open_invite()
    dialog.emails.value = "sam@example.com"
    assert not dialog.submit.disabled
    made = dialog.create()
    assert [i.email for i in made] == ["sam@example.com"]
    access = section.open_access()
    access.mode.value = users.INVITED
    assert access.save()
    gate = users.AccessGate(directory=section._app._user_directory)
    info = {"email": "sam@example.com", "email_verified": True}
    assert gate.decide(info, "sam").reason == "invite"
    assert gate.check(info, "sam").reason == "member"


@pytest.mark.parametrize("role", ["", "owner"])
def test_access_waits_while_the_people_cant_be_read(section, role):
    import sqlalchemy as sa

    directory = section.directory(create=True)
    directory.set_access(mode=users.INVITED)
    directory.add_member("ann@example.com", users.ADMIN)
    section.refresh()
    dialog = section.open_access()
    assert not section._change.disabled
    members = directory._members
    directory.db.run(lambda conn: conn.execute(sa.update(members).values(role=role)))
    dialog.mode.value = users.SIGNED_IN
    assert not dialog.save()
    assert directory.access()["mode"] == users.INVITED
    assert section._change.disabled and section._invite_button.disabled
    assert section.open_access() is None
    assert not section.remove_invite("missing")
    assert _actions(section) == []


def test_changes_wait_while_the_access_settings_cant_be_read(section):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    (invite,) = directory.invite(["new@example.com"])
    section.refresh()
    dialog = section.open_invite()
    _corrupt(directory)
    dialog.emails.value = "eve@example.com"
    assert dialog.create() == []
    assert not section.revoke("tom@example.com")
    assert not section.set_role("tom@example.com", users.ADMIN)
    assert not section.remove_invite(invite.id)
    assert [i.email for i in directory.invites()] == ["new@example.com"]
    assert _actions(section) == []


def test_an_admin_named_by_sign_in_name_is_one_locked_row(section, monkeypatch):
    monkeypatch.setenv(users.ADMINS_ENV, "octocat")
    directory = section.directory(create=True)
    directory.see("ann@example.com", login="octocat")
    directory.add_member("ann@example.com")
    section.refresh()
    people = section.people()
    assert "octocat" not in people
    assert people["ann@example.com"]["locked"] == "FLOWDASH_ADMINS"
    assert not section.revoke("ann@example.com")
    assert directory.person("ann@example.com").active
