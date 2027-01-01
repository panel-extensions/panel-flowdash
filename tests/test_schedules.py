"""Scheduled reports and KPI alerts: timing, the store, recipients, rendering and delivery."""

import datetime as dt
import email
import email.policy
import json
import re
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.auth import Permission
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

pytestmark = pytest.mark.usefixtures("allow_local_endpoints")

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
        if self.server.status == 302:
            self.send_header("Location", "/another-path")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def smtp():
    server = FakeSMTP()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def webhook():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
    server.posts = []
    server.status = 200
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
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


def _context(assets, smtp=None, webhook=None, hooks=None, people=None, **params):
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
        **{"stale_after": None, **params},
    )
    context.logged = audit
    return context


def _schedule(assets, **params):
    params.setdefault("subscribers", ["group:sales", "bob@example.com"])
    return Schedule(asset_id=assets.asset_id, owner="alice@example.com", **params)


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
    "timezone, after, expected",
    [
        # Lord Howe Island turns its clocks back 30 minutes at 02:00 on 5 April 2026
        # (15:00 UTC): 01:00 local was 14:00 UTC, and the next whole local hour is 02:00
        # at UTC+10:30.
        ("Australia/Lord_Howe", "2026-04-04T14:00:00", "2026-04-04T15:30:00"),
        # And forward 30 minutes at 02:00 on 4 October 2026 (15:30 UTC). 02:00 does not
        # exist that night, so after 01:00 the next run is 03:00 at UTC+11, like 02:00 in
        # Berlin on the last Sunday of March.
        ("Australia/Lord_Howe", "2026-10-03T14:30:00", "2026-10-03T16:00:00"),
        # Half-hour offsets without DST still run at the local minute.
        ("Asia/Kolkata", "2026-12-07T10:10:00", "2026-12-07T10:30:00"),
    ],
)
def test_hourly_next_run_advances_across_half_hour_offsets(timezone, after, expected):
    schedule = Schedule(
        asset_id="a", owner="o", timezone=timezone, frequency="hourly", time="00:00"
    )
    found = next_run(schedule, dt.datetime.fromisoformat(after).replace(tzinfo=UTC))
    assert found == dt.datetime.fromisoformat(expected).replace(tzinfo=UTC)


@pytest.mark.parametrize("timezone", ["Australia/Lord_Howe", "Europe/Berlin", "Asia/Kolkata"])
def test_hourly_runs_through_a_year_always_advance_by_at_most_ninety_minutes(timezone):
    schedule = Schedule(
        asset_id="a", owner="o", timezone=timezone, frequency="hourly", time="00:00"
    )
    run = dt.datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(366 * 24):
        following = next_run(schedule, run)
        assert dt.timedelta(0) < following - run <= dt.timedelta(hours=1, minutes=30)
        run = following
    assert run.year == 2027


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
    assert [(r.user, r.email, r.groups) for r in found] == [
        ("alice@example.com", "alice@example.com", {"sales"}),
        ("carol@example.com", "carol@example.com", frozenset()),
        ("dave", None, {"sales"}),
        ("Erin", "erin@example.com", frozenset()),
    ]


def test_a_user_name_that_is_an_address_is_always_sent_to_that_address():
    found = recipients_of(
        [
            '"alice@example.com" <bob@example.com>',
            "carol@example.com <bob@example.com>",
            "dave <dave@home.example>",
        ],
        PEOPLE,
    )
    assert [(r.user, r.email) for r in found] == [
        ("alice@example.com", "alice@example.com"),
        # Not an address at all, so nothing is sent.
        ("carol@example.com <bob@example.com>", None),
        ("dave", "dave@home.example"),
    ]


class _Section:
    def __init__(self, value):
        self.value = value


def test_delivery_rejects_unscoped_environment_and_invalid_urls():
    with pytest.raises(SectionError):
        load_delivery(_Section({"webhooks": {"ops": "${OTHER_KEY}"}}))
    with pytest.raises(SectionError):
        load_delivery(_Section({"webhooks": {"ops": "https://example.org/#path"}}))


def test_missing_delivery_credentials_fail_before_connecting(monkeypatch):
    from panel_flowdash.delivery import SMTPDelivery, WebhookDelivery

    monkeypatch.delenv("FLOWDASH_SMTP_MISSING", raising=False)
    monkeypatch.delenv("FLOWDASH_WEBHOOK_MISSING", raising=False)
    monkeypatch.setattr("smtplib.SMTP", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(DeliveryError, match="FLOWDASH_SMTP_MISSING"):
        SMTPDelivery(
            SMTPSettings("example.org", username="me", password="${FLOWDASH_SMTP_MISSING}")
        )._connect()
    with pytest.raises(DeliveryError, match="FLOWDASH_WEBHOOK_MISSING"):
        WebhookDelivery("${FLOWDASH_WEBHOOK_MISSING}")(None)


def test_the_delivery_section_wants_secrets_as_references(monkeypatch):
    monkeypatch.setenv("FLOWDASH_SMTP_ENV_VARS", "SMTP_PW")
    monkeypatch.setenv("FLOWDASH_WEBHOOK_ENV_VARS", "OPS_HOOK")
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


async def test_quiet_alert_does_not_export_a_document(assets, smtp):
    from panel_flowdash.export import build

    context = _context(assets, smtp=smtp)
    alert = {"node": "revenue", "output": "total", "op": ">", "threshold": 150}
    with patch.object(build._Builder, "build", side_effect=AssertionError("unexpected export")):
        record = await run_schedule(context, _schedule(assets, alert=alert, attach="md"))
    assert record is None
    assert not smtp.emails


@pytest.mark.parametrize("case", ["shared", "restricted", "custom_source", "empty_run"])
async def test_email_reuses_only_reports_with_the_same_rights(assets, smtp, case):
    from panel_flowdash.export import html
    from panel_flowdash.turns import AssetTurn

    if case != "custom_source":
        model = assets.load_asset("owner", assets.asset_id)
        model.remove_node("revenue")
        model.node("note").config["text"] = "Sales forecast"
        if case == "empty_run":
            model.turns.append(AssetTurn("t1", "agent", "2026-11-17T20:14:03Z", run=""))
        assets.save_asset(model)
    people = {**PEOPLE, "eve@example.com": {"groups": ["sales"]}}
    context = _context(assets, smtp=smtp, people=people)
    if case == "restricted":
        make_editor = context.make_editor

        def restricted(identity):
            editor = make_editor(identity)
            editor.authorize_component = lambda entry: identity.user != "eve@example.com"
            return editor

        context.make_editor = restricted
    with patch.object(html, "write_html", wraps=html.write_html) as write:
        record = await run_schedule(context, _schedule(assets))
    assert sorted(record["sent"]) == ["alice@example.com", "carol@example.com", "eve@example.com"]
    # Carol is also in ops. A project source can use current_dashboard().user.
    assert write.call_count == (2 if case == "shared" else 3)
    if case == "restricted":
        for (to,), message in smtp.emails:
            part = next(p for p in message.walk() if p.get_content_type() == "text/html")
            assert (b"Sales forecast" in part.get_payload(decode=True)) == (
                to != "eve@example.com"
            )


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


@pytest.mark.parametrize("status", [302, 500])
async def test_a_webhook_error_status_fails_the_delivery(assets, webhook, status):
    webhook.status = status
    context = _context(assets, webhook=webhook)
    record = await run_schedule(context, _schedule(assets, channel="webhook:ops"))
    assert record["status"] == "failed" and f"answered {status}" in record["error"]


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
    STATE["revenue"] = float("nan")
    failed = await run_schedule(context, context.schedules.get(schedule.id))
    assert failed["status"] == "failed"
    assert context.schedules.get(schedule.id).alert_state is True
    STATE["revenue"] = 100.0
    assert await run_schedule(context, context.schedules.get(schedule.id)) is None
    STATE["revenue"] = 300.0
    assert (await run_schedule(context, context.schedules.get(schedule.id)))["status"] == "sent"
    assert len(smtp.messages) == 2


async def test_unsent_alert_is_retried(assets):
    attempts = []

    async def flaky(message):
        attempts.append(message)
        if len(attempts) == 1:
            raise DeliveryError("temporarily down")

    context = _context(assets, hooks={"flaky": flaky})
    alert = {"node": "revenue", "output": "total", "op": ">", "threshold": 50}
    schedule = context.schedules.save(_schedule(assets, channel="flaky", alert=alert))
    assert (await run_schedule(context, schedule))["status"] == "failed"
    assert (await run_schedule(context, context.schedules.get(schedule.id)))["status"] == "sent"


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


def test_a_run_more_than_an_hour_late_is_recorded_as_missed_and_not_sent(assets):
    store = ScheduleStore()
    monday = dt.datetime(2026, 12, 7, 6, tzinfo=UTC)
    schedule = store.save(_schedule(assets, frequency="weekly", weekday=0), now=monday)
    assert schedule.next_run == "2026-12-07T08:00:00+00:00"

    # Within the hour it is still sent.
    assert [s.id for s in store.claim_due(dt.datetime(2026, 12, 7, 8, 40, tzinfo=UTC))] == [
        schedule.id
    ]
    # After a server was down from Sunday to Wednesday, Monday's run is not sent late.
    store.update(schedule.id, next_run="2026-12-14T08:00:00+00:00")
    wednesday = dt.datetime(2026, 12, 16, 17, tzinfo=UTC)
    assert store.claim_due(wednesday) == []
    (missed,) = store.history(schedule.id)
    assert missed["status"] == "missed"
    assert missed["error"] == (
        "Not sent: due at 2026-12-14T08:00:00+00:00, checked at 2026-12-16T17:00:00+00:00, "
        "more than an hour late."
    )
    stored = store.get(schedule.id)
    assert stored.last_status == "missed" and stored.next_run == "2026-12-21T08:00:00+00:00"


def test_an_unreadable_schedules_file_is_moved_aside_not_overwritten(tmp_path, assets):
    path = tmp_path / "schedules.json"
    path.write_text("{not json")
    store = ScheduleStore(path)
    assert store.all() == []
    (aside,) = tmp_path.glob("schedules.json.corrupt-*")
    assert aside.read_text() == "{not json"
    store.save(_schedule(assets))
    assert len(store.all()) == 1 and aside.exists()


def test_store_write_fsyncs_retries_sharing_and_keeps_private_mode(tmp_path, monkeypatch):
    import contextlib
    import os
    import stat

    import panel_flowdash.project as project_module
    import panel_flowdash.schedules as schedules_module

    path = tmp_path / "schedules.json"
    store = ScheduleStore(path)
    events = []
    real_fsync = os.fsync
    real_replace = os.replace
    replace_calls = 0

    def spy_fsync(fd):
        events.append("fsync")
        return real_fsync(fd)

    def flaky_replace(src, dst):
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls < 3:
            raise PermissionError(13, "Access is denied")
        events.append("replace")
        return real_replace(src, dst)

    is_posix = os.name != "nt"
    monkeypatch.setattr(schedules_module, "file_lock", lambda _path: contextlib.nullcontext())
    monkeypatch.setattr(schedules_module.os, "fsync", spy_fsync)
    monkeypatch.setattr(schedules_module.os, "replace", flaky_replace)
    monkeypatch.setattr(project_module.os, "name", "nt")
    monkeypatch.setattr(project_module.time, "sleep", lambda seconds: None)

    saved = store.save(Schedule(asset_id="a", owner="o", subscribers=["alice@example.com"]))
    assert events == ["fsync", "replace"]
    assert replace_calls == 3
    assert store.get(saved.id) is not None
    if is_posix:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".schedules.*")) == []


def test_saving_an_earlier_copy_keeps_what_the_scheduler_recorded(assets):
    store = ScheduleStore()
    alert = {"node": "revenue", "output": "total", "op": ">", "threshold": 150}
    loaded = store.save(_schedule(assets, alert=alert))
    store.update(loaded.id, alert_state=True, last_status="sent", last_run="2026-12-07T08:00:00")

    loaded.enabled = False
    store.save(loaded)
    loaded.enabled = True
    stored = store.save(loaded)
    assert stored.alert_state is True and stored.last_status == "sent"
    assert store.get(loaded.id).alert_state is True

    # A changed alert starts over.
    loaded.alert = {**alert, "threshold": 200}
    assert store.save(loaded).alert_state is None


async def test_without_a_group_lookup_groups_seen_long_ago_do_not_count(assets, smtp):
    now = dt.datetime(2026, 12, 7, 7, tzinfo=UTC)
    people = {
        "alice@example.com": {"groups": ["sales"], "last_seen": "2026-12-01T09:00:00+00:00"},
        "carol@example.com": {"groups": ["sales"], "last_seen": "2026-09-01T09:00:00+00:00"},
    }
    context = _context(assets, smtp=smtp, people=people, stale_after=dt.timedelta(days=30))
    schedule = context.schedules.save(_schedule(assets, subscribers=["group:sales"]))

    record = await run_schedule(context, schedule, now=now)

    assert record["sent"] == ["alice@example.com"]
    ((skipped),) = record["skipped"]
    assert skipped["user"] == "carol@example.com"
    assert "too long ago" in skipped["why"] and skipped["last_seen"].startswith("2026-09-01")


async def test_the_hosts_group_lookup_decides_who_is_in_a_group_now(assets, smtp):
    current = {"alice@example.com": ["sales"], "carol@example.com": ["ops"]}
    context = _context(assets, smtp=smtp, groups_of=current.get)
    schedule = context.schedules.save(
        _schedule(assets, subscribers=["group:sales", "bob@example.com"])
    )

    record = await run_schedule(context, schedule, now=dt.datetime(2026, 12, 7, 7, tzinfo=UTC))

    assert record["sent"] == ["alice@example.com"]
    assert {(s["user"], s["why"]) for s in record["skipped"]} == {
        ("carol@example.com", "no longer in sales"),
        ("dave", "no email address"),
        ("bob@example.com", "unknown to the sign-in provider"),
    }


async def test_someone_subscribed_through_two_groups_still_gets_it_after_leaving_one(assets, smtp):
    assets.set_permission(
        assets.asset_id, Permission.from_spec(allow_groups=["sales", "marketing"])
    )
    people = {"erin@example.com": {"groups": ["sales", "marketing"]}}
    current = {"alice@example.com": ["sales"], "erin@example.com": ["marketing"]}

    async def groups_of(user):
        return current.get(user)

    context = _context(assets, smtp=smtp, people=people, groups_of=groups_of)
    schedule = context.schedules.save(
        _schedule(assets, subscribers=["group:sales", "group:marketing"])
    )
    (recipient,) = recipients_of(schedule.subscribers, people)
    assert recipient.groups == {"sales", "marketing"}

    record = await run_schedule(context, schedule, now=dt.datetime(2026, 12, 7, 7, tzinfo=UTC))
    assert record["sent"] == ["erin@example.com"] and record["skipped"] == []

    current["erin@example.com"] = ["ops"]
    record = await run_schedule(context, schedule, now=dt.datetime(2026, 12, 7, 7, tzinfo=UTC))
    assert record["skipped"] == [
        {"user": "erin@example.com", "why": "no longer in marketing, sales"}
    ]


async def test_a_named_address_is_recorded_in_the_history_and_audit(assets, smtp):
    context = _context(assets, smtp=smtp)
    schedule = context.schedules.save(
        _schedule(assets, subscribers=["dave <someone@elsewhere.example>"])
    )
    record = await run_schedule(context, schedule)
    assert record["addresses"] == {"dave": "someone@elsewhere.example"}
    assert context.logged[0]["addresses"] == record["addresses"]


@pytest.mark.parametrize(
    "host, security, allowed",
    [
        ("smtp.example.com", "none", False),
        ("localhost", "none", True),
        ("127.0.0.1", "none", True),
        ("smtp.example.com", "starttls", True),
    ],
)
def test_signing_in_without_encryption_is_only_allowed_on_this_machine(host, security, allowed):
    section = _Section({"smtp": {"host": host, "security": security, "username": "reports"}})
    if allowed:
        assert load_delivery(section).smtp.host == host
    else:
        with pytest.raises(SectionError, match="unencrypted"):
            load_delivery(section)


@register(
    page=False,
    component=True,
    title="Margin",
    allow_groups=["finance"],
    provides=[{"key": "total", "type": "float"}],
)
def margin(config):
    config.total = 42.0
    return "margin"


RESTRICTED_DOC = """\
flowdash: 1
title: Weekly sales
nodes:
  revenue: {component: S/revenue, position: [0, 0]}
  margin: {component: S/margin, position: [0, 200]}
  note:
    component: Text/Markdown
    config: {text: 'Revenue is **{{ value:,.0f }}**'}
    position: [300, 0]
  secret:
    component: Text/Markdown
    config: {text: 'Margin is **{{ value:,.0f }}**'}
    position: [300, 200]
edges:
- {from: revenue.total, to: note.value}
- {from: margin.total, to: secret.value}
layout:
  tiles:
  - {node: note}
  - {node: secret}
"""


async def test_each_recipients_copy_leaves_out_the_components_they_may_not_use(
    tmp_path, monkeypatch, smtp
):
    from dataclasses import replace

    from panel_flowdash import ai, app as app_module, audit
    from panel_flowdash.component_library import normalize_components
    from panel_flowdash.delivery import SMTPDelivery

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(audit, "_TRAILS", {})
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    store = MemoryAssetStore()
    registry = normalize_components({**COMPONENTS, "S/margin": margin})
    editor = FlowDash(components=registry, store=store, user="owner", notifications=False)
    model = editor.new_dashboard("Weekly sales")
    editor.import_dashboard(RESTRICTED_DOC)
    editor.save()
    editor.dispose()

    app = app_module.FlowDashApp._without_session(registry, store=store, project_dir=tmp_path)
    people = {
        "fiona@example.com": {"groups": ["finance"]},
        "sam@example.com": {"groups": ["sales"]},
    }
    email = SMTPDelivery(SMTPSettings("127.0.0.1", smtp.server_address[1], security="none"))
    context = replace(
        app._schedule_context(),
        people=lambda: people,
        channels=lambda: {"email": email},
        stale_after=None,
        render_timeout=2.0,
    )
    schedule = Schedule(
        asset_id=model.asset_id,
        owner="fiona@example.com",
        subscribers=["fiona@example.com", "sam@example.com"],
    )

    record = await run_schedule(context, schedule)

    assert sorted(record["sent"]) == ["fiona@example.com", "sam@example.com"]
    pages = {}
    for (to,), message in smtp.emails:
        html = next(p for p in message.walk() if p.get_content_type() == "text/html")
        pages[to] = html.get_payload(decode=True).decode()
    assert "Revenue is <strong>120</strong>" in pages["sam@example.com"]
    assert "Margin is <strong>42</strong>" in pages["fiona@example.com"]
    assert "Margin is <strong>42</strong>" not in pages["sam@example.com"]


async def test_the_hosts_verified_address_wins_over_one_written_after_a_login(assets, smtp):
    addresses = {"dave": "dave@company.example"}
    context = _context(assets, smtp=smtp, email_of=addresses.get)
    schedule = context.schedules.save(
        _schedule(assets, subscribers=["dave <bob@attacker.example>", "Erin <erin@example.com>"])
    )

    record = await run_schedule(context, schedule, now=dt.datetime(2026, 12, 7, 7, tzinfo=UTC))

    assert record["sent"] == ["dave"]
    assert record["addresses"] == {"dave": "dave@company.example"}
    assert [to for (to,), _ in smtp.emails] == ["dave@company.example"]


async def test_an_alert_tells_each_recipient_only_the_value_they_may_see(
    tmp_path, monkeypatch, smtp
):
    from dataclasses import replace

    from panel_flowdash import ai, app as app_module, audit
    from panel_flowdash.component_library import normalize_components
    from panel_flowdash.delivery import SMTPDelivery

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(audit, "_TRAILS", {})
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    store = MemoryAssetStore()
    registry = normalize_components({**COMPONENTS, "S/margin": margin})
    editor = FlowDash(components=registry, store=store, user="owner", notifications=False)
    model = editor.new_dashboard("Weekly sales")
    editor.import_dashboard(RESTRICTED_DOC)
    editor.save()
    editor.dispose()

    app = app_module.FlowDashApp._without_session(registry, store=store, project_dir=tmp_path)
    people = {
        "fiona@example.com": {"groups": ["finance"]},
        "sam@example.com": {"groups": ["sales"]},
    }
    email = SMTPDelivery(SMTPSettings("127.0.0.1", smtp.server_address[1], security="none"))
    context = replace(
        app._schedule_context(),
        people=lambda: people,
        channels=lambda: {"email": email},
        stale_after=None,
        render_timeout=2.0,
    )
    alert = {"node": "margin", "output": "total", "op": ">", "threshold": 10}
    schedule = Schedule(
        asset_id=model.asset_id,
        owner="fiona@example.com",
        subscribers=["fiona@example.com", "sam@example.com"],
        alert=alert,
    )

    record = await run_schedule(context, schedule)
    assert record["sent"] == ["fiona@example.com"]
    assert record["skipped"] == [
        {"user": "sam@example.com", "why": "the alert does not hold in their copy"}
    ]

    manual = await run_schedule(context, schedule, reason="manual")
    assert sorted(manual["sent"]) == ["fiona@example.com", "sam@example.com"]

    texts = {}
    for (to,), message in smtp.emails:
        text = next(p for p in message.walk() if p.get_content_type() == "text/plain")
        texts.setdefault(to, []).append(text.get_payload(decode=True).decode())
    # The "Generated HH:MM" line can itself contain 42.
    unstamped = [re.sub(r"\*Generated .*?\*", "", text) for text in texts["sam@example.com"]]
    assert all("42" not in text for text in unstamped)
    assert "does not hold now (None)" in texts["sam@example.com"][0]
    assert "margin.total above 10: the value is now 42.0" in texts["fiona@example.com"][0]
