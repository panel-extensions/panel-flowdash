"""Scheduled reports and KPI alerts: render a dashboard's report on a schedule and deliver it.

A :class:`Schedule` names a dashboard or report, when to send it (hourly,
daily, on weekdays, weekly or monthly, at a time in a timezone), the
channel to send it through (see :mod:`panel_flowdash.delivery`) and its
subscribers: people (``alice@example.com``, or ``Alice <alice@example.com>``
for a user name that is not an address) and groups (``group:sales``, the
people the app has seen in that group).

Each run renders the report with the HTML export, as it is at that time,
with the outputs computed afresh. Email is rendered for each recipient with
their own rights, and a recipient who may not open the report gets nothing;
a webhook or a host's channel gets one message rendered as the schedule's
owner. A schedule with an ``alert`` is a KPI alert instead: each run reads
one output of one node and delivers only when the value crosses the
threshold, i.e. the condition holds now and did not at the last check.

Schedules and the latest deliveries are kept in ``.flowdash/schedules.json``
beside the usage ledger, or in memory for an app without a project
directory. Every process of one host may run the scheduler: a run is
claimed under the file's lock before it starts, so each is sent once. A
deployment over several hosts needs that claim in its shared database; until
then, run the scheduler on one host only (``FlowDashApp.schedule_reports``).
Each delivery is also a ``"delivery"`` entry in the audit log.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import datetime as dt
import inspect
import json
import logging
import math
import os
import tempfile
import threading
import typing as t
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from email.utils import parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from panel_flowdash.asset_store import CHAT_KIND, may_view
from panel_flowdash.auth import Identity
from panel_flowdash.delivery import (
    EMAIL,
    DeliveryError,
    DeliveryHook,
    DeliveryMessage,
    Recipient,
    is_personal,
    send,
)
from panel_flowdash.project import _retry_sharing, file_lock

if t.TYPE_CHECKING:
    from panel_flowdash.asset_store import AssetModel, BaseAssetStore
    from panel_flowdash.editor import FlowDash
    from panel_flowdash.export import ExportFile

logger = logging.getLogger(__name__)

SCHEDULES_FILE = Path(".flowdash") / "schedules.json"

FREQUENCIES = {
    "hourly": "Every hour",
    "daily": "Every day",
    "weekdays": "Every weekday",
    "weekly": "Every week",
    "monthly": "Every month",
}

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

#: The comparisons an alert can make, with how they read.
OPERATORS = {
    ">": "above",
    ">=": "at or above",
    "<": "below",
    "<=": "at or below",
}

#: The formats a schedule can attach, besides the report in the message itself.
ATTACHMENTS = ("html", "pdf", "docx", "md")

#: How many deliveries the history keeps.
HISTORY_SIZE = 500

#: How often the scheduler looks for due schedules, in seconds.
TICK_SECONDS = 30

#: How long a run waits for the report's outputs, in seconds.
RENDER_TIMEOUT = 60.0

#: How late a run may start before it counts as missed and is not sent.
MISSED_AFTER = dt.timedelta(hours=1)

#: The same for an hourly schedule.
MISSED_AFTER_HOURLY = dt.timedelta(minutes=30)

#: Without a host's group lookup, people last seen longer ago get nothing.
STALE_AFTER = dt.timedelta(days=30)

#: The fields the scheduler keeps up to date, which an edit does not overwrite.
RUN_FIELDS = ("last_run", "last_status", "alert_state")

GROUP_PREFIX = "group:"


class ScheduleError(ValueError):
    """A schedule's settings are not valid; the text says which and why."""


def now_utc() -> dt.datetime:
    """Return the time now, in UTC."""
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def _iso(value: dt.datetime | None) -> str | None:
    return value.astimezone(dt.UTC).isoformat(timespec="seconds") if value else None


def _parse(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


@dataclass
class Schedule:
    """When to render which report and to whom it goes.

    *time* is ``"HH:MM"`` in *timezone*; *weekday* (0 is Monday) applies to
    weekly schedules and *day* to monthly ones, the last day of a shorter
    month standing in for 29 to 31. An hourly schedule runs at *time*'s
    minute. *alert*, if set, is ``{node, output, op, threshold}``.
    """

    asset_id: str
    owner: str
    channel: str = EMAIL
    subscribers: list[str] = field(default_factory=list)
    frequency: str = "weekly"
    time: str = "08:00"
    weekday: int = 0
    day: int = 1
    timezone: str = "UTC"
    attach: str | None = None
    alert: dict[str, t.Any] | None = None
    enabled: bool = True
    title: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str | None = None
    next_run: str | None = None
    last_run: str | None = None
    last_status: str | None = None
    alert_state: bool | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, t.Any]) -> Schedule:
        """Return the schedule *data* holds, ignoring keys it does not know."""
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def to_dict(self) -> dict[str, t.Any]:
        """Return the schedule as the store keeps it."""
        return asdict(self)

    def check(self) -> Schedule:
        """Raise :class:`ScheduleError` if the settings are not valid; return the schedule."""
        if self.frequency not in FREQUENCIES:
            raise ScheduleError(f"The frequency is one of {', '.join(FREQUENCIES)}.")
        _clock(self.time)
        zone(self.timezone)
        if not (isinstance(self.weekday, int) and 0 <= self.weekday <= 6):
            raise ScheduleError("The weekday is 0 (Monday) to 6 (Sunday).")
        if not (isinstance(self.day, int) and 1 <= self.day <= 31):
            raise ScheduleError("The day of the month is 1 to 31.")
        if self.attach is not None and self.attach not in ATTACHMENTS:
            raise ScheduleError(f"The attachment is one of {', '.join(ATTACHMENTS)}.")
        if not self.subscribers and is_personal(self.channel):
            raise ScheduleError("Add at least one person or group to send it to.")
        if self.alert:
            alert = self.alert
            if not alert.get("node") or not alert.get("output"):
                raise ScheduleError("An alert names the node and the output it watches.")
            if alert.get("op") not in OPERATORS:
                raise ScheduleError(f"The alert's comparison is one of {', '.join(OPERATORS)}.")
            threshold = alert.get("threshold")
            if not isinstance(threshold, int | float) or isinstance(threshold, bool):
                raise ScheduleError("The alert's threshold is a number.")
        return self

    def describe(self) -> str:
        """Return when the schedule runs, as the admin view says it."""
        when = self.time
        if self.frequency == "hourly":
            text = f"Every hour at :{self.time[-2:]}"
        elif self.frequency == "weekly":
            text = f"{WEEKDAYS[self.weekday]}s at {when}"
        elif self.frequency == "monthly":
            text = f"Day {self.day} of each month at {when}"
        elif self.frequency == "weekdays":
            text = f"Weekdays at {when}"
        else:
            text = f"Daily at {when}"
        return f"{text} {self.timezone}" if self.frequency != "hourly" else text

    def describe_alert(self) -> str:
        """Return the alert's condition, e.g. ``kpi.value above 100``; empty for a schedule."""
        if not self.alert:
            return ""
        a = self.alert
        return f"{a['node']}.{a['output']} {OPERATORS.get(a['op'], a['op'])} {a['threshold']:g}"


def zone(name: str) -> ZoneInfo:
    """Return the timezone called *name*; raises :class:`ScheduleError` for an unknown one."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ScheduleError(
            f"Unknown timezone {name!r}; use a name such as Europe/Berlin."
        ) from None


def _clock(text: str) -> tuple[int, int]:
    try:
        hours, minutes = (int(p) for p in str(text).split(":"))
    except ValueError:
        raise ScheduleError("The time is HH:MM, e.g. 08:30.") from None
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ScheduleError("The time is HH:MM, e.g. 08:30.")
    return hours, minutes


def _month_days(year: int, month: int) -> int:
    first_of_next = dt.date(year + month // 12, month % 12 + 1, 1)
    return (first_of_next - dt.timedelta(days=1)).day


def _runs_on(schedule: Schedule, day: dt.date) -> bool:
    if schedule.frequency == "weekdays":
        return day.weekday() < 5
    if schedule.frequency == "weekly":
        return day.weekday() == schedule.weekday
    if schedule.frequency == "monthly":
        return day.day == min(schedule.day, _month_days(day.year, day.month))
    return True


def next_run(schedule: Schedule, after: dt.datetime) -> dt.datetime:
    """Return the first time after *after* that *schedule* runs, in UTC."""
    tz = zone(schedule.timezone)
    hours, minutes = _clock(schedule.time)
    local = after.astimezone(tz)
    if schedule.frequency == "hourly":
        # Step whole hours in UTC and snap each to the minute in local time. Snapping can land
        # on the previous candidate across a 30 minute DST shift (Lord Howe Island), so the
        # stepping must not start from the snapped time.
        start = after.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0)
        for step in range(-1, 49):
            hour = (start + dt.timedelta(hours=step)).astimezone(tz)
            candidate = hour.replace(minute=minutes, second=0, microsecond=0).astimezone(dt.UTC)
            if candidate > after:
                return candidate
        raise ScheduleError("The schedule never runs.")
    day = local.date()
    for _ in range(400):
        if _runs_on(schedule, day):
            candidate = dt.datetime(day.year, day.month, day.day, hours, minutes, tzinfo=tz)
            if candidate.astimezone(dt.UTC) > after:
                return candidate.astimezone(dt.UTC)
        day += dt.timedelta(days=1)
    raise ScheduleError("The schedule never runs.")


def crossed(value: t.Any, op: str, threshold: float) -> bool | None:
    """Whether *value* meets ``value <op> threshold``; None when it is not a number."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number):
        return None
    return {
        ">": number > threshold,
        ">=": number >= threshold,
        "<": number < threshold,
        "<=": number <= threshold,
    }[op]


class ScheduleStore:
    """The schedules and the latest deliveries, in one JSON file (or in memory without a path)."""

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path is not None else None
        self._memory: dict[str, t.Any] = {}
        self._thread_lock = threading.RLock()
        self._scheduler: ReportScheduler | None = None

    @contextlib.contextmanager
    def _lock(self):
        with self._thread_lock:
            if self.path is None:
                yield
                return
            with file_lock(self.path.with_name(self.path.name + ".lock")):
                yield

    def _read(self) -> dict[str, t.Any]:
        """Return the stored data; a file that cannot be read is moved aside, not overwritten."""
        if self.path is None:
            return json.loads(json.dumps(self._memory))
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
        aside = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        os.replace(self.path, aside)
        logger.error("%s could not be read, so it was moved to %s", self.path, aside)
        return {}

    def _write(self, data: dict[str, t.Any]) -> None:
        if self.path is None:
            self._memory = json.loads(json.dumps(data))
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".schedules.")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            _retry_sharing(lambda: os.replace(temporary, self.path))
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def all(self) -> list[Schedule]:
        """Return every schedule, oldest first."""
        with self._lock():
            raw = self._read().get("schedules") or {}
        found = []
        for data in raw.values():
            try:
                found.append(Schedule.from_dict(data))
            except TypeError:
                logger.warning("Skipping a schedule that cannot be read: %r", data)
        return sorted(found, key=lambda s: s.created_at or "")

    def get(self, schedule_id: str) -> Schedule | None:
        """Return the schedule *schedule_id*, if there is one."""
        return next((s for s in self.all() if s.id == schedule_id), None)

    def save(self, schedule: Schedule, now: dt.datetime | None = None) -> Schedule:
        """Check and store *schedule*, working out its next run from *now*.

        The fields the scheduler keeps (:data:`RUN_FIELDS`) are taken from
        the stored copy, so saving one read earlier does not undo a run in
        between; the alert's state starts over when the alert changed.
        """
        schedule.check()
        now = now or now_utc()
        schedule.created_at = schedule.created_at or _iso(now)
        schedule.next_run = _iso(next_run(schedule, now)) if schedule.enabled else None
        with self._lock():
            data = self._read()
            schedules = data.setdefault("schedules", {})
            stored = schedules.get(schedule.id)
            if stored is not None:
                for name in RUN_FIELDS:
                    setattr(schedule, name, stored.get(name))
                if stored.get("alert") != schedule.alert:
                    schedule.alert_state = None
            schedules[schedule.id] = schedule.to_dict()
            self._write(data)
        return schedule

    def update(
        self, schedule_id: str, *, expected_alert=None, **changes: t.Any
    ) -> Schedule | None:
        """Change fields of the stored schedule *schedule_id*, without checking them."""
        with self._lock():
            data = self._read()
            stored = (data.get("schedules") or {}).get(schedule_id)
            if stored is None:
                return None
            if expected_alert is not None and stored.get("alert") != expected_alert:
                return None
            stored.update(changes)
            self._write(data)
        return Schedule.from_dict(stored)

    def delete(self, schedule_id: str) -> bool:
        """Remove the schedule *schedule_id*; its deliveries stay in the history."""
        with self._lock():
            data = self._read()
            found = (data.get("schedules") or {}).pop(schedule_id, None)
            if found is not None:
                self._write(data)
        return found is not None

    def claim_due(self, now: dt.datetime | None = None) -> list[Schedule]:
        """Return the enabled schedules due by *now*, moving each one's next run on first.

        Under the file's lock, so of several processes only one gets each run.
        A run more than :data:`MISSED_AFTER` late (:data:`MISSED_AFTER_HOURLY`
        for an hourly schedule), e.g. because no server was running, is not sent: it is
        recorded as missed and the schedule waits for its next run.
        """
        now = now or now_utc()
        claimed = []
        changed = False
        with self._lock():
            data = self._read()
            for stored in (data.get("schedules") or {}).values():
                due = _parse(stored.get("next_run"))
                if not stored.get("enabled", True) or due is None or due > now:
                    continue
                schedule = Schedule.from_dict(stored)
                try:
                    stored["next_run"] = _iso(next_run(schedule, now))
                except ScheduleError:
                    stored["next_run"] = None
                changed = True
                if now - due > _grace(schedule):
                    stored["last_status"] = "missed"
                    self._append(data, _missed(schedule, due, now))
                    continue
                stored["last_run"] = _iso(now)
                claimed.append(schedule)
            if changed:
                self._write(data)
        return claimed

    @staticmethod
    def _append(data: dict[str, t.Any], delivery: Mapping[str, t.Any]) -> None:
        history = data.setdefault("deliveries", [])
        history.append(dict(delivery))
        del history[:-HISTORY_SIZE]

    def record(self, delivery: Mapping[str, t.Any]) -> None:
        """Add *delivery* to the history, keeping the latest :data:`HISTORY_SIZE`."""
        with self._lock():
            data = self._read()
            self._append(data, delivery)
            stored = (data.get("schedules") or {}).get(delivery.get("schedule"))
            if stored is not None:
                stored["last_status"] = delivery.get("status")
                stored["last_run"] = delivery.get("at")
            self._write(data)

    def history(self, schedule_id: str | None = None) -> list[dict[str, t.Any]]:
        """Return the deliveries, of *schedule_id* only if given, newest first."""
        with self._lock():
            history = self._read().get("deliveries") or []
        found = [d for d in history if schedule_id is None or d.get("schedule") == schedule_id]
        return found[::-1]


def _grace(schedule: Schedule) -> dt.timedelta:
    return MISSED_AFTER_HOURLY if schedule.frequency == "hourly" else MISSED_AFTER


def _late_text(schedule: Schedule) -> str:
    minutes = int(_grace(schedule).total_seconds() // 60)
    return "an hour" if minutes == 60 else f"{minutes} minutes"


def _missed(schedule: Schedule, due: dt.datetime, now: dt.datetime) -> dict[str, t.Any]:
    return {
        "id": uuid.uuid4().hex[:12],
        "schedule": schedule.id,
        "at": _iso(now),
        "reason": "schedule",
        "channel": schedule.channel,
        "by": None,
        "sent": [],
        "skipped": [],
        "status": "missed",
        "error": f"Not sent: due at {_iso(due)}, checked at {_iso(now)}, more than "
        f"{_late_text(schedule)} late.",
        "asset": {"id": schedule.asset_id, "title": schedule.title, "kind": None},
    }


_STORES: dict[str, ScheduleStore] = {}
_STORES_LOCK = threading.Lock()


def schedules_for(directory: str | os.PathLike | None) -> ScheduleStore:
    """Return the schedule store of the project in *directory* (in memory without one)."""
    key = str(Path(directory).resolve() / SCHEDULES_FILE) if directory is not None else ""
    with _STORES_LOCK:
        if key not in _STORES:
            _STORES[key] = ScheduleStore(key or None)
        return _STORES[key]


def recipients_of(
    subscribers: Iterable[str], people: Mapping[str, Mapping[str, t.Any]]
) -> list[Recipient]:
    """Return who *subscribers* name: people, and the people seen in each ``group:``, once each.

    A person's address is their user name when it is one, or the address
    after it in ``Name <address>``. A user name that is an address is
    always sent to that address: ``alice@example.com <bob@example.com>``
    is Alice, and her report goes to her, never to Bob.
    """
    found: dict[str, Recipient] = {}

    named: set[str] = set()

    def add(user: str, email: str | None = None, group: str | None = None):
        if not user:
            return
        if group is None:
            named.add(user)
        if user not in found:
            groups = frozenset() if group is None else frozenset([group])
            own = user if "@" in user and parseaddr(user)[1] == user else None
            found[user] = Recipient(user, email or own, groups)
        elif user in named:
            found[user] = replace(found[user], groups=frozenset())
        else:
            found[user] = replace(found[user], groups=found[user].groups | {group})

    for entry in subscribers:
        entry = str(entry).strip()
        if entry.startswith(GROUP_PREFIX):
            group = entry[len(GROUP_PREFIX) :]
            for user, person in sorted(people.items()):
                groups = person.get("groups") if isinstance(person, Mapping) else None
                if isinstance(groups, list | tuple) and group in groups:
                    add(user, group=group)
            continue
        name, address = parseaddr(entry)
        if address and "<" in entry:
            name = name.strip()
            add(name or address, None if "@" in name else address)
        else:
            add(entry)
    return list(found.values())


def identity_of(user: str, people: Mapping[str, Mapping[str, t.Any]]) -> Identity:
    """Return the identity *user* had when the app last saw them, with their groups then."""
    person = people.get(user)
    groups = person.get("groups") if isinstance(person, Mapping) else None
    return Identity(user=user, groups=frozenset(groups or ()))


def last_seen(user: str, people: Mapping[str, Mapping[str, t.Any]]) -> str | None:
    """Return when the app last saw *user*, as stored, or None."""
    person = people.get(user)
    return person.get("last_seen") if isinstance(person, Mapping) else None


async def current_identity(
    context: ScheduleContext,
    user: str,
    people: Mapping[str, Mapping[str, t.Any]],
    now: dt.datetime,
) -> tuple[Identity | None, str | None]:
    """Return *user*'s identity for a delivery now, and a note on how far it is trusted.

    With the host's ``groups_of`` lookup, their groups are the current
    ones, and someone it does not know gets nothing (None). Without it they
    are the groups the app saw last; for someone not seen for longer than
    the context's ``stale_after`` they are left out, so a group revoked at
    the sign-in provider stops applying within that time, and the note says
    why.
    """
    workspace = context.workspace_groups(user) if context.workspace_groups else set()
    if workspace is None:
        return None, "no longer a workspace member"
    if context.groups_of is not None:
        try:
            groups = context.groups_of(user)
            if inspect.isawaitable(groups):
                groups = await groups
        except Exception:
            logger.exception("Could not look up the groups of %s", user)
            return None, "their groups could not be looked up"
        if groups is None:
            return None, "unknown to the sign-in provider"
        return Identity(user=user, groups=frozenset(groups) | workspace), None
    identity = identity_of(user, people)
    if context.workspace_groups:
        provider = people.get(user, {}).get("provider_groups", identity.groups)
        identity = Identity(user=user, groups=frozenset(provider))
    when = _parse(last_seen(user, people))
    if (
        context.stale_after is not None
        and identity.groups
        and (when is None or now - when > context.stale_after)
    ):
        seen = when.date().isoformat() if when else "never"
        return Identity(
            user=user, groups=frozenset(workspace)
        ), f"last seen {seen}, too long ago to count their groups"
    return Identity(user=user, groups=identity.groups | workspace), None


@dataclass
class Rendered:
    """A report rendered for one person: the page, its text and the attachment."""

    title: str
    html: str
    text: str
    attachment: ExportFile | None = None
    value: t.Any = None


@dataclass
class ScheduleContext:
    """What the scheduler needs from the app, without holding on to any session.

    *make_editor* builds a read-only editor acting as an identity;
    *channels* returns the channels by name as configured now; *audit*
    records an entry like ``AuditTrail.record``.
    """

    assets: BaseAssetStore
    schedules: ScheduleStore
    make_editor: Callable[[Identity], FlowDash]
    channels: Callable[[], Mapping[str, DeliveryHook]]
    people: Callable[[], Mapping[str, Mapping[str, t.Any]]] = dict
    audit: Callable[..., t.Any] | None = None
    default_allow: bool | Callable[[], bool] = True
    base_url: Callable[[], str | None] = lambda: None
    render_timeout: float = RENDER_TIMEOUT
    #: The host's lookup of a user's current groups (None for someone unknown), sync or async.
    groups_of: Callable[[str], Iterable[str] | Awaitable[Iterable[str] | None] | None] | None = (
        None
    )
    #: Without *groups_of*, how long ago someone may have been seen to get a report.
    stale_after: dt.timedelta | None = STALE_AFTER
    #: Called before each run, e.g. to read the project file's settings again.
    refresh: Callable[[], None] | None = None
    workspace_groups: Callable[[str], set[str] | None] | None = None
    #: The host's verified address of a user, which wins over one written in ``Name <address>``.
    email_of: Callable[[str], str | None] | None = None
    #: Entered around each run, e.g. so it reads its app's environment and refresh times.
    scope: Callable[[], t.ContextManager[t.Any]] | None = None

    def allow_by_default(self) -> bool:
        """Whether a report without sharing rules is open to everyone, as configured now."""
        allow = self.default_allow
        return bool(allow() if callable(allow) else allow)


async def render(
    context: ScheduleContext,
    identity: Identity,
    asset_id: str,
    attach: str | None = None,
    alert: Mapping[str, t.Any] | None = None,
    *,
    document: bool = True,
) -> Rendered:
    """Render the report of *asset_id* as *identity* sees it, its outputs computed afresh."""
    editor = context.make_editor(identity)
    try:
        return await _render(
            editor, asset_id, context.render_timeout, attach, alert, document=document
        )
    finally:
        editor.dispose()


async def _render(
    editor: FlowDash,
    asset: str | AssetModel,
    timeout: float,
    attach: str | None,
    alert: Mapping[str, t.Any] | None,
    *,
    document: bool = True,
) -> Rendered:
    from panel_flowdash.export import check_format, export_filename, write
    from panel_flowdash.export.build import build_document_async, wait_for_outputs
    from panel_flowdash.export.html import write_html
    from panel_flowdash.export.markdown import write_markdown
    from panel_flowdash.report import output_value

    if isinstance(asset, str):
        editor.load(asset)
    else:
        editor.load_model(copy.deepcopy(asset))
    await wait_for_outputs(editor, timeout=timeout)
    value = None
    if alert:
        value = output_value(editor, str(alert["node"]), str(alert["output"]))
    if not document:
        return Rendered("", "", "", value=value)
    report = await build_document_async(editor, "html")
    html = write_html(report)
    text = write_markdown(report)
    attachment = None
    if attach:
        from panel_flowdash.export import ExportFile

        spec = check_format(attach)
        if spec.name == "html":
            data = html.encode("utf-8")
        else:
            attached = await build_document_async(editor, spec.name)
            data = await asyncio.to_thread(write, attached, spec.name)
        attachment = ExportFile(data, export_filename(report.title, spec.name), spec.mime, report)
    return Rendered(report.title, html, text, attachment, value)


def _asset_info(model: AssetModel | None, schedule: Schedule) -> dict[str, t.Any]:
    if model is None:
        return {"id": schedule.asset_id, "title": schedule.title, "kind": None}
    return {"id": model.asset_id, "title": model.title, "kind": model.kind}


def _link(context: ScheduleContext, asset_id: str) -> str | None:
    base = context.base_url()
    return f"{base.rstrip('/')}/asset/{asset_id}" if base else None


def _text(rendered: Rendered, url: str | None, note: str | None) -> str:
    parts = [p for p in (note, f"Open it in FlowDash: {url}" if url else None) if p]
    parts.append(rendered.text)
    return "\n\n".join(parts)


async def run_schedule(
    context: ScheduleContext,
    schedule: Schedule,
    reason: str = "schedule",
    by: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, t.Any] | None:
    """Run *schedule* once in the context's `ScheduleContext.scope`; see `_run_schedule`."""
    with context.scope() if context.scope is not None else contextlib.nullcontext():
        return await _run_schedule(context, schedule, reason, by, now)


async def _run_schedule(
    context: ScheduleContext,
    schedule: Schedule,
    reason: str = "schedule",
    by: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, t.Any] | None:
    """Run *schedule* once: render, check its alert, deliver, and record what happened.

    *reason* is ``"schedule"`` for a timed run or ``"manual"`` for Send now,
    which delivers an alert's report whatever its value. Returns the
    delivery recorded in the history, or None for an alert check that sent
    nothing.
    """
    now = now or now_utc()
    record: dict[str, t.Any] = {
        "id": uuid.uuid4().hex[:12],
        "schedule": schedule.id,
        "at": _iso(now),
        "reason": reason,
        "channel": schedule.channel,
        "by": by,
        "sent": [],
        "skipped": [],
        "status": "failed",
        "error": None,
    }
    model = context.assets._load_any(schedule.asset_id)
    record["asset"] = _asset_info(model, schedule)
    try:
        if context.refresh is not None:
            context.refresh()
        await _deliver(context, schedule, model, record, reason, now)
        if schedule.alert and record["sent"]:
            alert = schedule.alert
            if crossed(record["alert"]["value"], alert["op"], float(alert["threshold"])):
                context.schedules.update(schedule.id, alert_state=True, expected_alert=alert)
    except Exception as error:
        logger.exception("Schedule %s failed", schedule.id)
        record["error"] = str(error) if isinstance(error, DeliveryError) else type(error).__name__
    if record.get("quiet"):
        context.schedules.update(schedule.id, last_status="checked", last_run=record["at"])
        return None
    if record["error"] is None:
        record["status"] = (
            "partial"
            if record["skipped"] and record["sent"]
            else ("sent" if record["sent"] else "skipped")
        )
    record.pop("quiet", None)
    context.schedules.record(record)
    if context.audit is not None:
        try:
            context.audit(
                "delivery",
                person=by,
                asset=record["asset"],
                action=reason,
                schedule=schedule.id,
                channel=schedule.channel,
                status=record["status"],
                recipients=len(record["sent"]),
                addresses=record.get("addresses") or None,
                skipped=len(record["skipped"]),
                error=record["error"],
            )
        except Exception:
            logger.exception("Could not log the delivery")
    return record


def _render_key(editor: FlowDash, model: AssetModel, identity: Identity) -> tuple | None:
    from panel_flowdash.editor import FlowDash
    from panel_flowdash.widgets import BUILTIN_COMPONENTS, TEXT_COMPONENTS, VIEW_COMPONENTS

    # Project code can read current_dashboard().user even without a declared
    # permission. Only share known presentation components, never arbitrary sources.
    if (
        type(editor) is not FlowDash
        or not editor.read_only
        or any(turn.run is not None for turn in model.turns)
    ):
        return None
    for item in model.nodes():
        entry = editor._component_entries.get(item.component_id)
        if entry is None or entry.app is None:
            return None
        cid = entry.app_id
        if (
            cid not in TEXT_COMPONENTS
            and cid not in VIEW_COMPONENTS
            and not cid.startswith("Widgets/")
        ):
            return None
        if entry.app is not BUILTIN_COMPONENTS.get(cid):
            return None
        meta = entry.metadata
        if meta.allow_users or meta.deny_users or meta.authorize is not None or meta.auth_pending:
            return None
    return (identity.groups, frozenset(editor._restricted_ids(model, unknown=True)))


async def _deliver(
    context: ScheduleContext,
    schedule: Schedule,
    model: AssetModel | None,
    record: dict[str, t.Any],
    reason: str,
    now: dt.datetime,
) -> None:
    if model is None or model.kind == CHAT_KIND:
        raise DeliveryError("The report is gone.")
    people = context.people()
    owner, why = await current_identity(context, schedule.owner, people, now)
    if owner is None:
        raise DeliveryError(f"Not sent as {schedule.owner}: {why}.")
    if not may_view(model, owner, default_allow=context.allow_by_default()):
        reason = f" ({why})" if why else ""
        raise DeliveryError(f"{schedule.owner} may no longer open this report{reason}.")
    hook = context.channels().get(schedule.channel)
    if hook is None:
        raise DeliveryError(f"The channel {schedule.channel!r} is not configured.")
    url = _link(context, model.asset_id)
    note = None
    alert_info = None
    if schedule.alert:
        a = schedule.alert
        checked = await render(context, owner, model.asset_id, alert=a, document=False)
        state = crossed(checked.value, a["op"], float(a["threshold"]))
        previous = schedule.alert_state
        if state is None and reason != "manual":
            raise DeliveryError("The alert value is unavailable.")
        if state is False:
            context.schedules.update(schedule.id, alert_state=False, expected_alert=a)
        alert_info = {**a, "value": _plain(checked.value)}
        record["alert"] = alert_info
        if reason != "manual" and not (state and not previous):
            record["quiet"] = True
            return
        note = _alert_note(schedule, checked.value, state)
    title = model.title
    subject = f"Alert: {title}" if alert_info and reason != "manual" else title
    recipients = recipients_of(schedule.subscribers, people)
    stamp = record["at"]
    asset = record["asset"]
    if not is_personal(schedule.channel):
        rendered = await render(context, owner, model.asset_id, schedule.attach)
        message = DeliveryMessage(
            schedule.id,
            asset,
            subject,
            _text(rendered, url, note),
            rendered.html,
            recipients,
            reason,
            url,
            rendered.attachment,
            alert_info,
            stamp,
        )
        await send(hook, message)
        record["sent"] = [schedule.channel]
        return
    cache: dict[tuple, Rendered] = {}
    errors = []
    allow = context.allow_by_default()
    for recipient in recipients:
        if context.email_of is not None and (verified := context.email_of(recipient.user)):
            recipient = replace(recipient, email=verified)
        if not recipient.email:
            record["skipped"].append({"user": recipient.user, "why": "no email address"})
            continue
        identity, caveat = await current_identity(context, recipient.user, people, now)
        why = caveat
        if identity is None:
            pass
        elif recipient.groups and not recipient.groups & identity.groups:
            identity, why = None, caveat or f"no longer in {', '.join(sorted(recipient.groups))}"
        elif not may_view(model, identity, default_allow=allow):
            identity, why = None, caveat or "may not open the report"
        if identity is None:
            seen = last_seen(recipient.user, people)
            record["skipped"].append(
                {"user": recipient.user, "why": why, **({"last_seen": seen} if seen else {})}
            )
            continue
        editor = context.make_editor(identity)
        try:
            key = _render_key(editor, model, identity)
            if key is None:
                rendered = await _render(
                    editor, model.asset_id, context.render_timeout, schedule.attach, schedule.alert
                )
            else:
                if key not in cache:
                    cache[key] = await _render(
                        editor, model, context.render_timeout, schedule.attach, schedule.alert
                    )
                rendered = cache[key]
        finally:
            editor.dispose()
        own_note, own_alert = note, alert_info
        if schedule.alert:
            # The owner's value decides whether the alert fires, but each
            # recipient is only told the value they may see themselves.
            a = schedule.alert
            own_state = crossed(rendered.value, a["op"], float(a["threshold"]))
            if reason != "manual" and not own_state:
                record["skipped"].append(
                    {"user": recipient.user, "why": "the alert does not hold in their copy"}
                )
                continue
            own_note = _alert_note(schedule, rendered.value, own_state)
            own_alert = {**a, "value": _plain(rendered.value)}
        message = DeliveryMessage(
            schedule.id,
            asset,
            subject,
            _text(rendered, url, own_note),
            rendered.html,
            [recipient],
            reason,
            url,
            rendered.attachment,
            own_alert,
            stamp,
        )
        try:
            await send(hook, message)
        except DeliveryError as error:
            errors.append(str(error))
            record["skipped"].append({"user": recipient.user, "why": str(error)})
            continue
        record["sent"].append(recipient.user)
        if recipient.email != recipient.user:
            record.setdefault("addresses", {})[recipient.user] = recipient.email
    if errors and not record["sent"]:
        raise DeliveryError(errors[0])


def _alert_note(schedule: Schedule, value: t.Any, state: bool | None) -> str:
    if state:
        return f"{schedule.describe_alert()}: the value is now {_plain(value)}."
    return f"Sent on request; {schedule.describe_alert()} does not hold now ({_plain(value)})."


def _plain(value: t.Any) -> t.Any:
    if isinstance(value, bool | int | str) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)[:200]


class ReportScheduler:
    """Runs the due schedules of one store, every :data:`TICK_SECONDS` while the server runs."""

    def __init__(self, schedules: ScheduleStore):
        self.schedules = schedules
        self.context: ScheduleContext | None = None
        self.name = f"flowdash-reports-{uuid.uuid4().hex[:8]}"
        self._busy = False
        # One callable for the life of the scheduler, so scheduling it again is a no-op.
        self.callback = self.tick

    async def tick(self, now: dt.datetime | None = None) -> list[dict[str, t.Any] | None]:
        """Run every schedule due by *now*, one after the other."""
        context = self.context
        if context is None or self._busy:
            return []
        self._busy = True
        try:
            done = []
            for schedule in self.schedules.claim_due(now):
                try:
                    done.append(await run_schedule(context, schedule, now=now))
                except Exception:
                    logger.exception("Schedule %s failed", schedule.id)
            return done
        finally:
            self._busy = False


def scheduler_for(
    context: ScheduleContext, start: bool = True, replace: bool = False
) -> ReportScheduler:
    """Return the scheduler of *context*'s store; *start* runs it on the server.

    The scheduler keeps the first context it is given unless *replace*.
    """
    store = context.schedules
    scheduler = getattr(store, "_scheduler", None)
    if scheduler is None:
        scheduler = store._scheduler = ReportScheduler(store)
    if scheduler.context is None or replace:
        scheduler.context = context
    if start:
        import panel as pn

        pn.state.schedule_task(scheduler.name, scheduler.callback, period=f"{TICK_SECONDS}s")
    return scheduler


__all__ = [
    "ATTACHMENTS",
    "FREQUENCIES",
    "OPERATORS",
    "ReportScheduler",
    "Schedule",
    "ScheduleContext",
    "ScheduleError",
    "ScheduleStore",
    "crossed",
    "current_identity",
    "next_run",
    "recipients_of",
    "render",
    "run_schedule",
    "scheduler_for",
    "schedules_for",
]
