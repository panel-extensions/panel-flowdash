"""Scheduled reports and KPI alerts: timing, the store, recipients, rendering and delivery."""

import datetime as dt
import email
import email.policy
import json
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.delivery import (
    DeliveryError,
    DeliverySettings,
    SMTPSettings,
    channels,
    delivery_settings,
    dump_delivery,
    load_delivery,
)
from panel_flowdash.project import SectionError, load_project
from panel_flowdash.schedules import (
    HISTORY_SIZE,
    ReportScheduler,
    Schedule,
    ScheduleContext,
    ScheduleError,
    ScheduleStore,
    crossed,
    next_run,
    recipients_of,
    run_schedule,
)

UTC = dt.UTC

STATE = {"revenue": 120.0}


@register(
    page=False,
    component=True,
    title="Revenue",
    provides=[{"key": "total", "type": "float"}],
)
def revenue(config):
    config.total = STATE["revenue"]
    return "revenue"


COMPONENTS = {"S/revenue": revenue}

DOC = """\
flowdash: 1
title: Weekly sales
nodes:
  revenue: {component: S/revenue, position: [0, 0]}
  note:
    component: Text/Markdown
    config: {text: 'Revenue is **{{ value:,.0f }}**'}
    position: [300, 0]
edges:
- {from: revenue.total, to: note.value}
layout:
  tiles:
  - {node: note}
"""

PEOPLE = {
    "alice@example.com": {"groups": ["sales"]},
    "carol@example.com": {"groups": ["sales", "ops"]},
    "dave": {"groups": ["sales"]},
    "bob@example.com": {"groups": ["support"]},
}


# A fake SMTP server and webhook, each keeping what it was sent.


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        def reply(text):
            self.wfile.write(f"{text}\r\n".encode())

        reply("220 fake")
        lines: list[str] | None = None
        recipients: list[str] = []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            text = raw.decode().rstrip("\r\n")
            if lines is not None:
                if text == ".":
                    self.server.messages.append((recipients, "\r\n".join(lines)))
                    lines, recipients = None, []
                    reply("250 OK")
                else:
                    lines.append(text[1:] if text.startswith("..") else text)
                continue
            command = text[:4].upper()
            if command == "RCPT":
                recipients.append(text.split(":", 1)[1].strip(" <>"))
                reply("250 OK")
            elif command == "DATA":
                if self.server.refuse:
                    reply("554 refused")
                    continue
                lines = []
                reply("354 go on")
            elif command == "QUIT":
                reply("221 bye")
                return
            else:
                reply("250 OK")


class FakeSMTP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _SMTPHandler)
        self.messages = []
        self.refuse = False

    @property
    def emails(self):
        return [
            (to, email.message_from_string(data, policy=email.policy.default))
            for to, data in self.messages
        ]


class _HookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append(json.loads(body))
        self.send_response(self.server.status)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def smtp():
    server = FakeSMTP()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def webhook():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
    server.posts = []
    server.status = 200
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def revenue_state():
    STATE["revenue"] = 120.0
    yield


@pytest.fixture
def assets():
    store = MemoryAssetStore()
    editor = FlowDash(components=COMPONENTS, store=store, user="owner", notifications=False)
    model = editor.new_dashboard("Weekly sales")
    editor.import_dashboard(DOC)
    editor.save()
    store.set_permission(model.asset_id, Permission.from_spec(allow_groups=["sales"]))
    editor.dispose()
    store.asset_id = model.asset_id
    return store


def _context(assets, smtp=None, webhook=None, hooks=None, people=None):
    settings = DeliverySettings(
        base_url="https://dash.example.com",
        smtp=SMTPSettings("127.0.0.1", smtp.server_address[1], security="none") if smtp else None,
        webhooks={"ops": {"url": f"http://127.0.0.1:{webhook.server_address[1]}/"}}
        if webhook
        else {},
    )
    audit = []

    def make_editor(identity):
        return FlowDash(
            components=COMPONENTS,
            store=assets,
            user=identity.user,
            notifications=False,
            read_only=True,
        )

    context = ScheduleContext(
        assets=assets,
        schedules=ScheduleStore(),
        make_editor=make_editor,
        channels=lambda: channels(settings, hooks),
        people=lambda: PEOPLE if people is None else people,
        audit=lambda kind, **fields: audit.append({"kind": kind, **fields}),
        default_allow=False,
        base_url=lambda: settings.base_url,
        render_timeout=2.0,
    )
    context.logged = audit
    return context


def _schedule(assets, **params):
    params.setdefault("subscribers", ["group:sales", "bob@example.com"])
    return Schedule(asset_id=assets.asset_id, owner="alice@example.com", **params)


# When a schedule runs.


@pytest.mark.parametrize(
    "params, after, expected",
    [
        # Mondays at 08:00 in Berlin, which is 07:00 UTC in winter.
        ({"frequency": "weekly", "weekday": 0}, "2026-12-07T06:59:00", "2026-12-07T07:00:00"),
        ({"frequency": "weekly", "weekday": 0}, "2026-12-07T07:00:00", "2026-12-14T07:00:00"),
        ({"frequency": "daily"}, "2026-12-07T09:00:00", "2026-12-08T07:00:00"),
        # Friday after the time: the next weekday is Monday.
        ({"frequency": "weekdays"}, "2026-12-11T08:00:00", "2026-12-14T07:00:00"),
        # Day 31 falls on the last day of a shorter month.
        ({"frequency": "monthly", "day": 31}, "2027-02-01T00:00:00", "2027-02-28T07:00:00"),
        ({"frequency": "hourly", "time": "00:15"}, "2026-12-07T10:20:00", "2026-12-07T11:15:00"),
        # Summer time: 08:00 in Berlin is 06:00 UTC.
        ({"frequency": "daily"}, "2027-07-01T00:00:00", "2027-07-01T06:00:00"),
    ],
)
def test_next_run_follows_the_frequency_in_the_schedules_timezone(params, after, expected):
    schedule = Schedule(asset_id="a", owner="o", timezone="Europe/Berlin", **params)
    found = next_run(schedule, dt.datetime.fromisoformat(after).replace(tzinfo=UTC))
    assert found == dt.datetime.fromisoformat(expected).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    "params, message",
    [
        ({"frequency": "yearly"}, "frequency"),
        ({"time": "25:00"}, "HH:MM"),
        ({"timezone": "Mars/Base"}, "Unknown timezone"),
        ({"subscribers": []}, "at least one"),
        ({"alert": {"node": "n", "output": "o", "op": "!=", "threshold": 1}}, "comparison"),
        ({"alert": {"node": "n", "output": "o", "op": ">", "threshold": "1"}}, "number"),
        ({"attach": "xlsx"}, "attachment"),
    ],
)
def test_invalid_settings_are_refused_with_a_reason(params, message):
    schedule = Schedule(asset_id="a", owner="o", **{"subscribers": ["x@example.com"], **params})
    with pytest.raises(ScheduleError, match=message):
        schedule.check()


def test_a_webhook_schedule_needs_no_subscribers():
    Schedule(asset_id="a", owner="o", channel="webhook:ops").check()


def test_crossed_compares_numbers_only():
    assert crossed(101, ">", 100) is True
    assert crossed("99.5", "<=", 100) is True
    assert crossed(100, ">", 100) is False
    assert crossed(None, ">", 1) is None
    assert crossed(True, ">", 0) is None
    assert crossed(float("nan"), "<", 1) is None


# The store.


def test_the_store_keeps_schedules_in_a_file_and_claims_each_run_once(tmp_path):
    path = tmp_path / ".flowdash" / "schedules.json"
    store = ScheduleStore(path)
    now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
    schedule = store.save(
        Schedule(asset_id="a", owner="o", subscribers=["x@example.com"], frequency="daily"),
        now=now,
    )
    assert schedule.next_run == "2026-12-07T08:00:00+00:00"
    other = ScheduleStore(path)
    assert [s.id for s in other.all()] == [schedule.id]

    assert store.claim_due(now) == []
    due = dt.datetime(2026, 12, 7, 8, 0, 30, tzinfo=UTC)
    (claimed,) = other.claim_due(due)
    assert claimed.id == schedule.id
    # Another process looking at the same moment finds it already claimed.
    assert store.claim_due(due) == []
    assert store.get(schedule.id).next_run == "2026-12-08T08:00:00+00:00"


def test_a_paused_schedule_is_never_due():
    store = ScheduleStore()
    schedule = store.save(
        Schedule(asset_id="a", owner="o", subscribers=["x@example.com"], enabled=False)
    )
    assert schedule.next_run is None
    assert store.claim_due(dt.datetime(2030, 1, 1, tzinfo=UTC)) == []


def test_the_history_keeps_the_latest_deliveries_newest_first():
    store = ScheduleStore()
    for index in range(HISTORY_SIZE + 5):
        store.record({"schedule": "s", "at": str(index), "status": "sent"})
    history = store.history("s")
    assert len(history) == HISTORY_SIZE
    assert history[0]["at"] == str(HISTORY_SIZE + 4)
    assert store.history("other") == []


def test_subscribers_name_people_addresses_and_groups_once_each():
    found = recipients_of(
        ["group:sales", "carol@example.com", "Erin <erin@example.com>", "group:nobody"], PEOPLE
    )
    assert [(r.user, r.email) for r in found] == [
        ("alice@example.com", "alice@example.com"),
        ("carol@example.com", "carol@example.com"),
        ("dave", None),
        ("Erin", "erin@example.com"),
    ]


# Delivery settings.


class _Section:
    def __init__(self, value):
        self.value = value


def test_the_delivery_section_wants_secrets_as_references():
    with pytest.raises(SectionError, match="secret"):
        load_delivery(
            _Section({"smtp": {"host": "smtp.example.com", "username": "me", "password": "x"}})
        )
    settings = load_delivery(
        _Section(
            {
                "base_url": "https://dash.example.com",
                "smtp": {"host": "smtp.example.com", "username": "me", "password": "${SMTP_PW}"},
                "webhooks": {
                    "ops": "${OPS_HOOK}",
                    "plain": {"url": "https://hooks.example.com/x"},
                },
            }
        )
    )
    assert settings.smtp.password == "${SMTP_PW}" and settings.smtp.port == 587
    assert settings.webhooks == {
        "ops": {"url": "${OPS_HOOK}"},
        "plain": {"url": "https://hooks.example.com/x"},
    }
    assert sorted(channels(settings)) == ["email", "webhook:ops", "webhook:plain"]
    assert load_delivery(_Section(dump_delivery(settings))) == settings


def test_a_webhook_url_must_be_http():
    with pytest.raises(SectionError, match="http"):
        load_delivery(_Section({"webhooks": {"x": {"url": "file:///etc/passwd"}}}))


def test_the_project_file_section_is_read_through_the_project(tmp_path):
    file = tmp_path / "flowdash.yaml"
    file.write_text("delivery:\n  smtp: {host: smtp.example.com, port: 2525, security: none}\n")
    settings = delivery_settings(load_project(file))
    assert settings.smtp.host == "smtp.example.com" and settings.smtp.port == 2525


def test_load_delivery_reads_an_empty_section_as_no_channels():
    assert channels(load_delivery(_Section(None))) == {}


# Running a schedule.


async def test_email_goes_to_each_recipient_who_may_open_the_report(assets, smtp):
    context = _context(assets, smtp=smtp)
    schedule = context.schedules.save(_schedule(assets))

    record = await run_schedule(context, schedule, now=dt.datetime(2026, 12, 7, 7, tzinfo=UTC))

    assert record["status"] == "partial"
    assert record["sent"] == ["alice@example.com", "carol@example.com"]
    assert {(s["user"], s["why"]) for s in record["skipped"]} == {
        ("dave", "no email address"),
        ("bob@example.com", "may not open the report"),
    }
    assert sorted(to for (to,), _ in smtp.emails) == ["alice@example.com", "carol@example.com"]
    _, message = smtp.emails[0]
    assert message["Subject"] == "Weekly sales"
    html = next(p for p in message.walk() if p.get_content_type() == "text/html")
    assert "Revenue is <strong>120</strong>" in html.get_payload(decode=True).decode()
    text = next(p for p in message.walk() if p.get_content_type() == "text/plain")
    assert (
        f"https://dash.example.com/asset/{assets.asset_id}"
        in text.get_payload(decode=True).decode()
    )
    assert context.schedules.history(schedule.id)[0]["id"] == record["id"]
    assert context.schedules.get(schedule.id).last_status == "partial"
    (logged,) = context.logged
    assert logged["kind"] == "delivery" and logged["recipients"] == 2 and logged["skipped"] == 2
    assert logged["asset"]["id"] == assets.asset_id


async def test_an_attachment_is_added_in_the_format_asked_for(assets, smtp):
    context = _context(assets, smtp=smtp)
    schedule = _schedule(assets, attach="md", subscribers=["alice@example.com"])
    await run_schedule(context, schedule)
    ((_, message),) = smtp.emails
    (attachment,) = list(message.iter_attachments())
    assert attachment.get_filename() == "Weekly_sales.md"
    assert "Revenue is **120**" in attachment.get_payload(decode=True).decode()


async def test_a_refused_send_is_recorded_as_failed(assets, smtp):
    smtp.refuse = True
    context = _context(assets, smtp=smtp)
    record = await run_schedule(context, _schedule(assets, subscribers=["alice@example.com"]))
    assert record["status"] == "failed"
    assert "refused" in record["error"]


async def test_a_missing_channel_or_report_fails_without_sending(assets):
    context = _context(assets)
    record = await run_schedule(context, _schedule(assets))
    assert record["status"] == "failed" and "not configured" in record["error"]
    record = await run_schedule(context, Schedule(asset_id="gone", owner="o", subscribers=["x"]))
    assert record["error"] == "The report is gone."


async def test_an_owner_who_lost_access_sends_nothing(assets, smtp):
    context = _context(assets, smtp=smtp)
    schedule = _schedule(assets)
    schedule.owner = "bob@example.com"
    record = await run_schedule(context, schedule)
    assert record["status"] == "failed" and "may no longer open" in record["error"]
    assert smtp.messages == []


async def test_a_webhook_gets_one_post_rendered_as_the_owner(assets, webhook):
    context = _context(assets, webhook=webhook)
    schedule = _schedule(assets, channel="webhook:ops", subscribers=[])
    record = await run_schedule(context, schedule, reason="manual", by="admin")
    assert record["status"] == "sent" and record["sent"] == ["webhook:ops"]
    (post,) = webhook.posts
    assert post["event"] == "flowdash.report" and post["reason"] == "manual"
    assert post["asset"]["title"] == "Weekly sales"
    assert "Revenue is **120**" in post["text"]


async def test_a_webhook_error_status_fails_the_delivery(assets, webhook):
    webhook.status = 500
    context = _context(assets, webhook=webhook)
    record = await run_schedule(context, _schedule(assets, channel="webhook:ops"))
    assert record["status"] == "failed" and "answered 500" in record["error"]


async def test_a_host_channel_gets_the_message(assets):
    got = []

    async def slack(message):
        got.append(message)

    context = _context(assets, hooks={"slack": slack})
    record = await run_schedule(context, _schedule(assets, channel="slack"))
    assert record["status"] == "sent"
    (message,) = got
    assert message.subject == "Weekly sales" and message.html.startswith("<!doctype html>")


async def test_an_alert_sends_only_when_the_value_crosses_its_threshold(assets, smtp):
    context = _context(assets, smtp=smtp)
    alert = {"node": "revenue", "output": "total", "op": ">", "threshold": 150}
    schedule = context.schedules.save(
        _schedule(assets, subscribers=["alice@example.com"], alert=alert, frequency="hourly")
    )

    assert await run_schedule(context, schedule) is None
    assert smtp.messages == [] and context.schedules.history() == []
    assert context.schedules.get(schedule.id).last_status == "checked"

    STATE["revenue"] = 200.0
    record = await run_schedule(context, context.schedules.get(schedule.id))
    assert record["status"] == "sent" and record["alert"]["value"] == 200.0
    ((_, message),) = smtp.emails
    assert message["Subject"] == "Alert: Weekly sales"
    text = next(p for p in message.walk() if p.get_content_type() == "text/plain")
    assert (
        "revenue.total above 150: the value is now 200.0" in text.get_payload(decode=True).decode()
    )

    # Still above: no second alert until it falls back and crosses again.
    assert await run_schedule(context, context.schedules.get(schedule.id)) is None
    STATE["revenue"] = 100.0
    assert await run_schedule(context, context.schedules.get(schedule.id)) is None
    STATE["revenue"] = 300.0
    assert (await run_schedule(context, context.schedules.get(schedule.id)))["status"] == "sent"
    assert len(smtp.messages) == 2


async def test_send_now_delivers_an_alert_whatever_its_value(assets, smtp):
    context = _context(assets, smtp=smtp)
    alert = {"node": "revenue", "output": "total", "op": ">", "threshold": 150}
    schedule = _schedule(assets, subscribers=["alice@example.com"], alert=alert)
    record = await run_schedule(context, schedule, reason="manual")
    assert record["status"] == "sent"
    ((_, message),) = smtp.emails
    assert message["Subject"] == "Weekly sales"


async def test_the_scheduler_runs_what_is_due_once(assets, webhook):
    context = _context(assets, webhook=webhook)
    now = dt.datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
    context.schedules.save(
        _schedule(assets, channel="webhook:ops", frequency="daily", timezone="UTC"), now=now
    )
    scheduler = ReportScheduler(context.schedules)
    scheduler.context = context
    assert await scheduler.tick(now) == []
    later = dt.datetime(2026, 12, 7, 8, 0, 10, tzinfo=UTC)
    (record,) = await scheduler.tick(later)
    assert record["status"] == "sent"
    assert await scheduler.tick(later) == []
    assert len(webhook.posts) == 1


def test_delivery_error_is_a_runtime_error():
    assert issubclass(DeliveryError, RuntimeError)
    assert Identity(user="x").groups == frozenset()
