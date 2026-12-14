"""The Users section of the admin view: access checks, groups, errors, mail and audit rows."""

from __future__ import annotations

import asyncio
import getpass
from pathlib import Path

import panel as pn
import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import MemoryAssetStore, delivery, users
from panel_flowdash.admin import ADMIN_ROUTE, users as users_admin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE, load_project

ME = getpass.getuser()
SECRET = "password=hunter2 postgresql://u:p@h/db"


@pytest.fixture
def store():
    return MemoryAssetStore()


@pytest.fixture
def app(tmp_path, store):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=store,
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
    )


@pytest.fixture
def section(app):
    return app._admin_view(f"{ADMIN_ROUTE}/users").view("users")


@pytest.fixture
def demote(section, monkeypatch):
    def apply():
        monkeypatch.setattr(section._app, "_still_admin", lambda: False)

    return apply


def _actions(section):
    return [e for e in section._app._audit_trail().entries() if e["kind"] == "access"]


def _owners(store):
    return sorted(m.owner for m in store._all_assets())


def _file_people(section):
    return (load_project(section.project.path).get("permissions") or {}).get("people")


def test_a_demoted_admin_cannot_commit_an_ownership_transfer(section, store, demote):
    section.directory(create=True).add_member("tom@example.com")
    store.create_asset("tom@example.com", "Fleet")
    section.refresh()
    section.open_revoke("tom@example.com")
    dialog = section._dialog_slot[0]
    assert dialog is not None
    demote()
    assert not section.revoke("tom@example.com", take_ownership=True)
    assert _owners(store) == ["tom@example.com"]
    assert section.directory().person("tom@example.com").active
    assert _actions(section) == []
    assert len(section._dialog_slot) == 0
    assert section._people.object == []


def test_a_failed_revoke_moves_no_dashboards(section, store, monkeypatch):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    store.create_asset("tom@example.com", "Fleet")

    def boom(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(users.UserDirectory, "revoke", boom)
    assert not section.revoke("tom@example.com", take_ownership=True)
    assert _owners(store) == ["tom@example.com"]
    assert _actions(section) == []
    assert SECRET not in section._alert.object and "hunter2" not in section._alert.object


def test_a_failed_revoke_of_an_observed_nonmember_grants_nothing(section, store, monkeypatch):
    directory = section.directory(create=True)
    directory.see("sam@example.com")
    store.create_asset("sam@example.com", "Fleet")
    monkeypatch.setattr(users.UserDirectory, "revoke", lambda *a, **k: False)
    assert not section.revoke("sam@example.com", take_ownership=True)
    assert directory.person("sam@example.com").role is None
    assert _owners(store) == ["sam@example.com"]
    assert _actions(section) == []


def test_a_revoke_moves_and_counts_the_dashboards(section, store):
    section.directory(create=True).add_member("tom@example.com")
    store.create_asset("tom@example.com", "Fleet")
    assert section.revoke("tom@example.com", take_ownership=True)
    assert _owners(store) == [ME]
    assert _actions(section)[-1]["details"] == f"moved 1 to {ME}"


def test_searching_after_a_demotion_shows_nothing(section, demote):
    section.directory(create=True).add_member("tom@example.com")
    section.refresh()
    assert section._people.object
    demote()
    section.search = "tom"
    assert section._people.object == [] and section._invites.object == []
    assert section._alert.visible
    section.status = "all"
    assert section._people.object == []


def test_demotion_closes_open_dialogs(section, demote):
    section.open_invite()
    assert len(section._dialog_slot) == 1
    demote()
    assert section.open_access() is None
    assert len(section._dialog_slot) == 0


def test_file_groups_are_editable_and_code_groups_stay_fixed(section, app):
    section._update_file_person("dana", groups=["ops", "qa"])
    app._code_auth_config = AuthConfig(user_groups={"dana": ("code",)})
    person = section.people()["dana"]
    assert person["groups"] == ["ops", "qa"] and person["fixed_groups"] == ["code"]

    assert section.set_groups("dana", ["qa", "new"])
    assert _file_people(section) == {"dana": {"groups": ["new", "qa"]}}
    assert section.set_groups("dana", [])
    assert _file_people(section) is None
    assert _actions(section)[0]["details"] == "+ new - ops"


def test_groups_of_an_email_account_go_to_the_directory(section):
    section._update_file_person("ada@example.com", groups=["ops"])
    # Without a membership, the groups stay in the project file.
    assert section.set_groups("ada@example.com", ["ops", "qa"])
    assert section.directory() is None or section.directory().person("ada@example.com") is None
    assert _file_people(section)["ada@example.com"]["groups"] == ["ops", "qa"]
    section.set_groups("ada@example.com", ["ops"])
    section.directory(create=True).add_member("ada@example.com")
    assert section.set_groups("ada@example.com", ["ops", "dev"])
    assert section.directory().person("ada@example.com").groups == ("dev",)
    assert _file_people(section)["ada@example.com"]["groups"] == ["ops"]
    assert section.set_groups("ada@example.com", ["dev"])
    assert _file_people(section) is None


def test_last_visit_groups_are_not_fixed(section, app, monkeypatch):
    ledger = app._usage_ledger()
    monkeypatch.setattr(ledger, "people", lambda: {"eve": {"groups": ["idp"], "last_seen": None}})
    assert section.people()["eve"]["fixed_groups"] == []


def test_a_person_only_the_project_file_names_can_be_removed(section):
    section.set_assistant("dana", False)
    assert _file_people(section) == {"dana": {"assistant": False}}
    assert [i["action"] for i in section._menu("dana", section.people()["dana"], 1, False)] == [
        "audit",
        "unfile",
    ]
    assert section.remove("dana")
    assert _file_people(section) is None
    assert _actions(section)[-1]["action"] == "remove"


def test_a_failed_save_shows_a_fixed_message(section, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(section.project, "set", boom)
    assert not section.set_assistant("dana", False)
    assert section._alert.object == users_admin.SAVE_FAILED
    assert _actions(section) == []


def test_a_failed_delivery_shows_only_the_address(section, monkeypatch):
    async def fail(hook, message):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(delivery, "send", fail)
    monkeypatch.setattr(delivery, "SMTPDelivery", lambda smtp: object())
    monkeypatch.setattr(section, "_smtp", lambda: object())
    scheduled = []
    monkeypatch.setattr(pn.state, "execute", scheduled.append)

    made, _ = section.invite(["ada@example.com"])
    assert len(made) == 1 and len(scheduled) == 1
    failed = asyncio.run(scheduled[0]())
    assert failed == ["ada@example.com"]
    assert "ada@example.com" in section._alert.object
    assert "hunter2" not in section._alert.object
    assert "hunter2" not in repr(_actions(section))


def test_a_batch_invite_is_audited_per_address(section):
    made, _ = section.invite(["a@example.com", "b@example.com", "c@example.com"], groups=["ops"])
    assert len(made) == 3
    rows = [e for e in _actions(section) if e["action"] == "invite"]
    assert sorted(e["target"] for e in rows) == [
        "a@example.com",
        "b@example.com",
        "c@example.com",
    ]


@pytest.mark.parametrize(
    ("provider", "text"),
    [
        ("google", "sign in with Google"),
        ("github", "sign in with GitHub"),
        ("azure", "sign in with Microsoft"),
        ("generic", "sign in with your organization's sign-in"),
        (None, "sign in using"),
    ],
)
def test_the_invite_names_the_configured_provider(monkeypatch, provider, text):
    monkeypatch.setattr(pn.config, "oauth_provider", provider)
    message = users_admin.invite_message("Ada", "Demo", "https://x/invite/1", personal=True)
    assert text in message
    if provider != "google":
        assert "Google" not in message


def test_an_unreachable_directory_is_shown_not_hidden(section, app, monkeypatch):
    unavailable = getattr(users, "DirectoryUnavailable", None)
    if unavailable is None:
        pytest.skip("DirectoryUnavailable isn't in panel_flowdash.users yet")

    def raises(create=False):
        raise unavailable(SECRET)

    monkeypatch.setattr(users_admin, "_UNAVAILABLE", unavailable)
    monkeypatch.setattr(app, "_user_directory", raises)
    monkeypatch.setattr(app, "_still_admin", lambda: True)
    assert section.directory() is None
    assert "can't be reached" in section._alert.object
    assert "hunter2" not in section._alert.object
    section.settings()
    assert section._alert.visible
    assert not section.set_role("tom@example.com", users.ADMIN)
    assert "can't be reached" in section._alert.object


def test_a_removed_person_stays_off_the_list_despite_a_ledger_visit(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")
    directory.revoke("tom@example.com")
    assert section.remove("tom@example.com")
    ledger = app._usage_ledger()
    monkeypatch.setattr(
        ledger, "people", lambda: {"tom@example.com": {"groups": [], "last_seen": None}}
    )
    assert "tom@example.com" not in section.people()


def test_a_login_and_its_verified_email_are_one_person(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.see("ann@example.com", login="ann-gh")
    directory.add_member("ann@example.com")
    ledger = app._usage_ledger()
    monkeypatch.setattr(ledger, "people", lambda: {"ann-gh": {"groups": [], "last_seen": None}})
    section._update_file_person("ann-gh", groups=["sales"])
    people = section.people()
    assert "ann-gh" not in people
    ann = people["ann@example.com"]
    assert (ann["principal"], ann["file_groups"]) == ("ann-gh", ["sales"])
    assert section.set_assistant("ann@example.com", False)
    assert _file_people(section)["ann-gh"] == {"groups": ["sales"], "assistant": False}
    assert section.revoke("ann@example.com")
    assert section.remove("ann@example.com")
    assert "ann@example.com" not in section.people()


def test_an_observed_login_with_file_groups_can_still_be_revoked(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.see("eve@example.com", login="eve-gh")
    ledger = app._usage_ledger()
    monkeypatch.setattr(ledger, "people", lambda: {"eve-gh": {"groups": [], "last_seen": None}})
    section._update_file_person("eve-gh", groups=["ops"])
    eve = section.people()["eve@example.com"]
    actions = [i["action"] for i in section._menu("eve@example.com", eve, 1, False)]
    assert "revoke" in actions and actions[-1] == "unfile"
    section._on_person_action("eve@example.com", "unfile")
    assert _file_people(section) is None
    assert section.people()["eve@example.com"]["role"] == "member"


def test_a_login_named_admin_in_the_file_is_one_locked_person(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.see("eve@example.com", login="eve-gh")
    ledger = app._usage_ledger()
    monkeypatch.setattr(ledger, "people", lambda: {"eve-gh": {"groups": [], "last_seen": None}})
    path = Path(section.project.path)
    path.write_text(path.read_text().replace("admins: [", "admins: [auth:eve-gh, "))
    people = section.people()
    assert "eve-gh" not in people
    assert people["eve@example.com"]["locked"] == "general.admins in the project file"


def test_an_admin_through_a_provider_group_is_locked_and_not_revoked(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.add_member("ops@example.com")
    ledger = app._usage_ledger()
    monkeypatch.setattr(
        ledger,
        "people",
        lambda: {"ops@example.com": {"groups": ["operators"], "last_seen": None}},
    )
    monkeypatch.setattr(app, "_admin_groups", lambda: frozenset({"operators"}))
    person = section.people()["ops@example.com"]
    assert person["role"] == users.ADMIN
    assert "sign-in provider" in person["locked"]
    assert not section.revoke("ops@example.com")
    assert directory.person("ops@example.com").active
    assert _actions(section) == []


def test_unreadable_settings_show_no_mode_and_cannot_be_edited(section, app, monkeypatch):
    def raises(create=False):
        raise users.DirectoryUnavailable(SECRET)

    monkeypatch.setattr(app, "_user_directory", raises)
    monkeypatch.setattr(app, "_still_admin", lambda: True)
    assert section.settings() is None
    section.refresh()
    summary = section._summary.object
    assert "can't be read" in summary
    assert not any(label in summary for label in ("Anyone", "Invited", "invited"))
    assert section._change.disabled
    assert section.open_access() is None
    assert not section.save_access(users.SIGNED_IN)


def test_a_failing_audit_log_does_not_report_a_saved_change_as_failed(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.add_member("tom@example.com")

    def broken():
        raise RuntimeError(SECRET)

    monkeypatch.setattr(app, "_audit_trail", broken)
    assert section.revoke("tom@example.com")
    assert not directory.person("tom@example.com").active
    assert "saved but couldn't be written to the audit log" in section._alert.object
    made, _ = section.invite(["new@example.com"])
    assert [i.email for i in made] == ["new@example.com"]


def test_an_observed_account_shows_the_name_it_signed_in_with(section, app, monkeypatch):
    directory = section.directory(create=True)
    directory.see("eve@example.com", name="Eve")
    ledger = app._usage_ledger()
    monkeypatch.setattr(
        ledger, "people", lambda: {"eve@example.com": {"groups": [], "last_seen": None}}
    )
    assert section.people()["eve@example.com"]["name"] == "Eve"


def test_a_directory_move_keeps_the_groups_the_provider_gives(monkeypatch):
    import types

    from panel_flowdash.admin.transfer import _without_directory_groups
    from panel_flowdash.auth import Identity

    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    monkeypatch.setattr(type(pn.state), "user", property(lambda self: "ops@example.com"))
    monkeypatch.setattr(
        type(pn.state), "user_info", property(lambda self: {"email": "ops@example.com"})
    )
    directory_gate = types.SimpleNamespace(groups_for=lambda *a: frozenset({"ops", "sales"}))
    monkeypatch.setattr(users, "installed_gate", lambda *a: directory_gate)
    app = types.SimpleNamespace(_access_gate_now=lambda: directory_gate, trusted_proxies=())
    config = AuthConfig(resolve_groups=lambda identity: {"ops"})
    signed_in = Identity(
        user="ops@example.com", oauth_user="ops@example.com", groups=frozenset({"ops", "sales"})
    )
    identity = _without_directory_groups(app, config, signed_in)
    assert identity.groups == {"ops"}


def test_a_user_name_is_added_to_the_project_file_without_a_membership(section):
    dialog = section.open_add_file_person()
    dialog.principal.value = "local:ana"
    dialog.groups.value = ["sales"]
    assert dialog.save()
    assert _file_people(section) == {"local:ana": {"groups": ["sales"]}}
    directory = section.directory()
    assert directory is None or directory.person("local:ana") is None
    person = section.people()["local:ana"]
    assert person["in_file"] and person["file_groups"] == ["sales"]
    assert _actions(section)[-1]["target"] == "local:ana"
    assert not section.add_file_person("ana@example.com", ["sales"])
