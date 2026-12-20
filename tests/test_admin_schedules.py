"""Admin, Schedules: adding, editing, pausing, sending and deleting schedules, and the email settings."""

import datetime as dt
import pathlib
from types import SimpleNamespace

import panel as pn
import pytest

from panel_flowdash import MemoryAssetStore, ai, app as app_module, audit
from panel_flowdash.admin.form import using_app
from panel_flowdash.admin.schedules import SchedulesAdmin
from panel_flowdash.auth import Permission
from panel_flowdash.delivery import delivery_settings
from panel_flowdash.schedules import _STORES, Schedule

DOC = """\
flowdash: 1
title: Weekly sales
nodes:
  note:
    component: Text/Markdown
    config: {text: 'Sales are **up**'}
    position: [0, 0]
layout:
  tiles:
  - {node: note}
"""


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(audit, "_TRAILS", {})
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    _STORES.clear()
    yield
    _STORES.clear()


def _app(tmp_path, posts, admin=True):
    store = MemoryAssetStore()

    def capture(message):
        posts.append(message)

    app = app_module.FlowDashApp(
        registry={}, store=store, project_dir=tmp_path, deliveries={"capture": capture}
    )
    app._is_admin = app._admin_possible = app._admin_by_token = admin
    editor = app._editor
    model = editor.new_dashboard("Weekly sales")
    editor.import_dashboard(DOC)
    editor.save()
    app.asset_id = model.asset_id
    return app


def _section(app):
    with using_app(app):
        return SchedulesAdmin(app._settings_project())


def _schedule_entries(app, kind="schedule"):
    return [e for e in app._audit_trail().entries() if e["kind"] == kind]


def test_the_dialog_adds_a_schedule_that_is_listed_and_logged(tmp_path):
    app = _app(tmp_path, [])
    section = _section(app)
    assert section._table.object == []
    assert "Capture" in section._channels.object

    dialog = section.dialog
    dialog.open()
    assert list(dialog._report.options.values()) == [app.asset_id]
    assert dialog._channel.value == "capture"
    dialog._frequency.value = "daily"
    dialog._time.value = "07:30"
    dialog._timezone.value = "Europe/Berlin"
    dialog._subscribers.value = "alice@example.com,\ngroup:sales"
    saved = dialog.save()

    assert saved is not None and not dialog._dialog.open
    assert saved.owner == app._identity.user and saved.title == "Weekly sales"
    assert saved.subscribers == ["alice@example.com", "group:sales"]
    (row,) = section._table.object
    assert row["report"]["text"] == "Weekly sales"
    assert row["when"] == "Daily at 07:30 Europe/Berlin"
    assert row["next"]["value"] == saved.next_run
    assert row["last"] == {"text": "Not run yet"}
    (logged,) = _schedule_entries(app)
    assert logged["action"] == "added" and logged["when"] == "Daily at 07:30 Europe/Berlin"


def test_the_dialog_says_why_a_schedule_is_refused(tmp_path):
    app = _app(tmp_path, [])
    section = _section(app)
    dialog = section.dialog
    dialog.open()
    dialog._channel.options = {"Email": "email"}
    dialog._channel.value = "email"
    dialog._subscribers.value = ""
    assert dialog.save() is None
    assert dialog._message.visible and "at least one" in dialog._message.object
    dialog._subscribers.value = "a@example.com"
    dialog._time.value = "7 am"
    assert dialog.save() is None and "HH\\:MM" in dialog._message.object
    assert section._table.object == []


def test_an_owner_who_may_not_open_the_report_cannot_schedule_it(tmp_path):
    app = _app(tmp_path, [])
    app.store.set_permission(app.asset_id, Permission.from_spec(allow_users=["someone"]))
    section = _section(app)
    with pytest.raises(PermissionError, match="may not open"):
        section.save(Schedule(asset_id=app.asset_id, owner="bob", channel="capture"))


def test_editing_pausing_and_deleting(tmp_path):
    app = _app(tmp_path, [])
    section = _section(app)
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture"), new=True
    )
    section._on_action(schedule.id, "edit")
    assert section.dialog.editing.id == schedule.id
    assert section.dialog._dialog.title == "Edit schedule"
    section.dialog._kind.value = "alert"
    section.dialog._node.value = "note"
    section.dialog._output.value = "value"
    section.dialog._threshold.value = 10
    edited = section.dialog.save()
    assert edited.id == schedule.id and edited.alert["threshold"] == 10.0
    assert "alert when note.value above 10" in section._table.object[0]["when"]

    section._on_edit(schedule.id, "enabled", False)
    row = section._table.object[0]
    assert row["enabled"]["value"] is False and row["next"]["text"] == "Paused"
    section._on_action(schedule.id, "delete")
    assert section._table.object == []
    actions = [e["action"] for e in _schedule_entries(app)]
    assert actions == ["added", "changed", "paused", "deleted"]


async def test_send_now_delivers_and_shows_it_in_the_history(tmp_path):
    posts = []
    app = _app(tmp_path, posts)
    section = _section(app)
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture"), new=True
    )
    record = await section.send_now(schedule.id)

    assert record["status"] == "sent"
    (message,) = posts
    assert message.reason == "manual" and "Sales are **up**" in message.text
    (row,) = section._history.object
    assert row["status"]["label"] == "Sent" and row["reason"]["text"] == "Sent now"
    assert section._table.object[0]["last"]["label"] == "Sent"
    (logged,) = _schedule_entries(app, "delivery")
    assert logged["person"] == app._identity.user and logged["action"] == "manual"


def test_someone_no_longer_admin_sees_and_changes_nothing(tmp_path):
    app = _app(tmp_path, [], admin=False)
    section = _section(app)
    assert section._alert.visible and "Only admins" in section._alert.object
    with pytest.raises(PermissionError):
        section.save(Schedule(asset_id=app.asset_id, owner="x", channel="capture"))


def test_the_email_settings_dialog_writes_the_smtp_section(tmp_path, monkeypatch):
    app = _app(tmp_path, [])
    section = _section(app)
    dialog = section.email_dialog
    dialog.open()
    dialog._host.value = "smtp.example.com"
    dialog._port.value = 2525
    dialog._security.value = "none"
    dialog._username.value = "reports"
    dialog._password.value = "${SMTP_PASSWORD}"
    dialog._sender.value = "Reports <reports@example.com>"
    dialog._base_url.value = "https://dash.example.com"
    # Signing in without encryption would send the password in the clear.
    assert not dialog.save()
    assert "unencrypted" in dialog._message.object
    assert not (tmp_path / "flowdash.yaml").exists()
    dialog._security.value = "starttls"
    assert dialog.save()

    settings = delivery_settings(app._settings_project())
    assert settings.smtp.host == "smtp.example.com" and settings.smtp.port == 2525
    assert settings.smtp.password == "${SMTP_PASSWORD}"
    assert settings.base_url == "https://dash.example.com"
    assert "email" in app._delivery_channels()
    assert "Email" in section._channels.object
    text = (tmp_path / "flowdash.yaml").read_text()
    assert "${SMTP_PASSWORD}" in text

    # Leaving the password empty keeps the stored one for the same server.
    dialog.open()
    assert dialog._password.placeholder.startswith("Stored")
    dialog._sender.value = "Sales <sales@example.com>"
    assert dialog.save()
    assert delivery_settings(app._settings_project()).smtp.password == "${SMTP_PASSWORD}"


@pytest.mark.parametrize(
    "field, value",
    [("_host", "smtp.elsewhere.example"), ("_port", 25), ("_security", "ssl")],
)
def test_the_stored_smtp_password_is_never_sent_to_another_server(tmp_path, field, value):
    app = _app(tmp_path, [])
    project = app._settings_project()
    (tmp_path / "flowdash.yaml").write_text(
        "delivery:\n  smtp:\n    host: smtp.example.com\n    username: reports\n"
        "    password: ${SMTP_PASSWORD}\n"
    )
    dialog = _section(app).email_dialog
    dialog.open()
    getattr(dialog, field).value = value
    assert not dialog.save()
    assert "enter its password again" in dialog._message.object
    assert delivery_settings(project).smtp.host == "smtp.example.com"

    dialog._password.value = "${SMTP_PASSWORD}"
    assert dialog.save()
    assert getattr(delivery_settings(project).smtp, field[1:]) == value


def test_the_smtp_password_is_cleared_and_never_logged(tmp_path, caplog):
    app = _app(tmp_path, [])
    dialog = _section(app).email_dialog
    dialog.open()
    # Panel's logger does not propagate, so listen to it directly.
    panel_logger = dialog._password._logger
    caplog.set_level("DEBUG", logger=panel_logger.name)
    panel_logger.addHandler(caplog.handler)
    try:
        dialog._password._process_events({"value_input": "hunter2", "value": "hunter2"})
    finally:
        panel_logger.removeHandler(caplog.handler)
    assert "received events" in caplog.text
    assert "hunter2" not in caplog.text
    # Escape or a click beside the dialog closes it without `close`.
    dialog._dialog.open = False
    assert dialog._password.value == "" and dialog._password.value_input == ""


def test_a_typed_password_is_stored_encrypted(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    from cryptography.fernet import Fernet

    monkeypatch.setenv("FLOWDASH_SECRET_KEY", Fernet.generate_key().decode())
    app = _app(tmp_path, [])
    section = _section(app)
    dialog = section.email_dialog
    dialog.open()
    dialog._host.value = "smtp.example.com"
    dialog._username.value = "reports"
    dialog._password.value = "hunter2"
    assert dialog.save()
    assert "hunter2" not in (tmp_path / "flowdash.yaml").read_text()
    stored = delivery_settings(app._settings_project()).smtp.password
    assert set(stored) == {"encrypted", "key_id"}
    assert dialog._password.value == ""


def test_pausing_and_resuming_keeps_the_alerts_state(tmp_path):
    app = _app(tmp_path, [])
    section = _section(app)
    alert = {"node": "note", "output": "value", "op": ">", "threshold": 1}
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture", alert=alert),
        new=True,
    )
    # The scheduler finds the alert crossed after the section loaded the schedule.
    store = section._store()
    store.update(schedule.id, alert_state=True, last_status="sent")

    section._on_edit(schedule.id, "enabled", False)
    section._on_edit(schedule.id, "enabled", True)

    stored = store.get(schedule.id)
    assert stored.enabled and stored.alert_state is True and stored.last_status == "sent"


async def test_a_served_app_runs_due_schedules_before_anyone_opens_it(tmp_path):
    posts = []
    app = _app(tmp_path, posts)
    schedule = _section(app).save(
        Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture"), new=True
    )
    _STORES.clear()

    scheduler = app_module.FlowDashApp.start_schedules(
        project_dir=tmp_path,
        registry={},
        store=app.store,
        deliveries={"capture": posts.append},
    )

    assert scheduler is not None and scheduler.context is not None
    pn.state.cancel_task(scheduler.name)
    (record,) = await scheduler.tick(dt.datetime.fromisoformat(schedule.next_run))
    assert record["status"] == "sent"
    (message,) = posts
    assert message.reason == "schedule" and "Sales are **up**" in message.text


def test_starting_schedules_is_off_without_schedule_reports(tmp_path):
    assert (
        app_module.FlowDashApp.start_schedules(
            project_dir=tmp_path, registry={}, store=MemoryAssetStore(), schedule_reports=False
        )
        is None
    )


def test_another_admin_who_changes_what_a_schedule_sends_becomes_its_owner(tmp_path):
    app = _app(tmp_path, [])
    section = _section(app)
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner="alice", channel="capture", subscribers=["x"]),
        new=True,
    )
    assert schedule.owner == "alice"

    # A change to when it runs leaves it Alice's.
    section.dialog.open(section._store().get(schedule.id))
    section.dialog._time.value = "09:00"
    assert section.dialog.save().owner == "alice"

    # A change to whom it goes, or what it sends, makes it the admin's.
    section.dialog.open(section._store().get(schedule.id))
    section.dialog._subscribers.value = "x, someone@example.com"
    saved = section.dialog.save()
    assert saved.owner == app._identity.user != "alice"

    # Nor can a caller name another owner for an existing schedule.
    changed = Schedule.from_dict({**saved.to_dict(), "owner": "alice"})
    assert section.save(changed).owner == app._identity.user


@pytest.mark.parametrize("field", ["asset_id", "channel", "alert", "attach"])
def test_another_admin_who_changes_what_is_sent_or_where_becomes_its_owner(tmp_path, field):
    app = _app(tmp_path, [])
    app.deliveries = {**app.deliveries, "other": lambda message: None}
    section = _section(app)
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner="alice", channel="capture", subscribers=["x"]),
        new=True,
    )
    if field == "asset_id":
        editor = app._editor
        other = editor.new_dashboard("Monthly sales")
        editor.import_dashboard(DOC)
        editor.save()
        value = other.asset_id
    else:
        value = {
            "channel": "other",
            "alert": {"node": "note", "output": "value", "op": ">", "threshold": 1},
            "attach": "md",
        }[field]
    changed = Schedule.from_dict({**schedule.to_dict(), field: value})
    assert section.save(changed).owner == app._identity.user != "alice"


def test_an_admin_schedules_only_reports_they_may_open(tmp_path):
    app = _app(tmp_path, [])
    app.store.set_permission(app.asset_id, Permission.from_spec(deny_users=[app._identity.user]))
    section = _section(app)
    assert section.report_options() == {}
    with pytest.raises(PermissionError, match="You may not open"):
        section.save(Schedule(asset_id=app.asset_id, owner="alice", channel="capture"), new=True)


async def test_send_now_needs_an_admin_who_may_open_the_report(tmp_path):
    posts = []
    app = _app(tmp_path, posts)
    section = _section(app)
    schedule = section.save(
        Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture"), new=True
    )
    app.store.set_permission(app.asset_id, Permission.from_spec(deny_users=[app._identity.user]))
    assert await section.send_now(schedule.id) is None
    assert posts == [] and "may not open" in section._alert.object


def test_the_schedule_context_reads_a_logins_address_from_the_user_directory(
    tmp_path, monkeypatch
):
    app = _app(tmp_path, [])
    people = [
        SimpleNamespace(login="alice", email="alice@company.example"),
        SimpleNamespace(login=None, email="carol@company.example"),
    ]

    class Directory:
        def person(self, email):
            return next((p for p in people if p.email == email), None)

        def everyone(self):
            return people

    monkeypatch.setattr(app, "_user_directory", lambda create=False: Directory())
    email_of = app._schedule_context().email_of
    assert email_of("alice") == "alice@company.example"
    assert email_of("carol@company.example") == "carol@company.example"
    assert email_of("mallory") is None
    monkeypatch.setattr(app, "_user_directory", lambda create=False: None)
    assert email_of("alice") is None
