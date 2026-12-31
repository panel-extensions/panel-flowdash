"""How fresh the data of each source is, the warnings about stale data, and refreshing a source.

The host's data layer reports each refresh with `record_refresh`, e.g.
``record_refresh("warehouse")`` after reloading a whole source or
``record_refresh("warehouse", "orders")`` after one table. FlowDash keeps
the times in the process, in the `FreshnessLog` of the app's source
registry, and shows them in Admin > Sources. The times are not stored:
after a restart the data layer should report them again, e.g. from the
modified time of the files it loads.

The project file's ``freshness:`` section sets, per source, when its data
counts as stale and how often FlowDash refreshes it::

    freshness:
      warehouse:
        stale_after: 6h
        refresh_every: 1h

Both are off unless set. A duration is a number followed by ``s``, ``m``,
``h``, ``d`` or ``w``, or a number of seconds. A component says what it
reads by defining ``__flowdash_reads__(self)``, returning the source names
or ``(source, table)`` pairs it queries. Every view that reads such a node,
directly or through others, shows a "Stale data" warning while one of them
is stale, as it shows a warning `Provenance`, and so do reports and their
exports.

``refresh_every`` refreshes a source by calling the host registry's
`~panel_flowdash.sources.SourceRegistry.refresh`, as Admin > Sources does
with "Refresh now". The schedule runs on the server's event loop, in each
process that serves the app, from the first session on: with several
processes or hosts each one refreshes on its own schedule, so turn
``FlowDashApp.refresh_schedules`` off on all but one, or let the database
or a job outside the app refresh it and report the time with
`record_refresh`.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime as dt
import logging
import re
import threading
import typing as t
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from panel_flowdash.node_actions import Provenance
from panel_flowdash.project import ProjectSection, SectionError, register_section

if t.TYPE_CHECKING:
    from panel_flowdash.project import Project, Section
    from panel_flowdash.sources import SourceRegistry

logger = logging.getLogger(__name__)

READS_HOOK = "__flowdash_reads__"

SECTION = "freshness"

#: The `Provenance.kind` of the "Stale data" warning.
STALE_KIND = "stale"

__all__ = [
    "KEYS",
    "READS_HOOK",
    "SCHEMA",
    "SECTION",
    "STALE_KIND",
    "Freshness",
    "FreshnessLog",
    "FreshnessPolicy",
    "RefreshScheduler",
    "add_listener",
    "age_text",
    "bind_document",
    "call_reads_hook",
    "check",
    "clear_refreshes",
    "current_log",
    "default_log",
    "duration_text",
    "is_stale",
    "last_refreshed",
    "log_for",
    "parse_duration",
    "policies",
    "read_policies",
    "record_refresh",
    "refresh_source",
    "refreshed_tables",
    "scheduler",
    "stale_provenance",
    "use_log",
]

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*$")

_LOCK = threading.Lock()


class FreshnessLog:
    """When each source's data of one app was refreshed, and which sources are being refreshed now.

    Each app's source registry holds one (`log_for`); apps whose registry
    sets none share the process's default log, so a data layer that reports
    refreshes outside any session reaches them. Two apps in one process
    that each read a source called ``sales`` give their registries a log of
    their own, so refreshing one app's ``sales`` leaves the other's stale.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # (source, table) -> when it was last refreshed; table None for the whole source.
        self._refreshed: dict[tuple[str, str | None], dt.datetime] = {}
        self._listeners: list[Callable[[str, str | None], t.Any]] = []
        self._running: set[str] = set()

    def record(
        self, source: str, table: str | None = None, at: dt.datetime | str | None = None
    ) -> dt.datetime:
        """Record that *table* of *source*, or the whole source, was refreshed *at*; see `record_refresh`."""
        when = _utc(at)
        key = (source, table)
        with self._lock:
            previous = self._refreshed.get(key)
            if previous is not None and previous >= when:
                return previous
            self._refreshed[key] = when
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(source, table)
            except Exception:
                logger.exception("A freshness listener failed")
        return when

    def last_refreshed(self, source: str, table: str | None = None) -> dt.datetime | None:
        """Return when *table* of *source* was last refreshed; see `last_refreshed`."""
        with self._lock:
            times = [self._refreshed.get((source, None))]
            if table is not None:
                times.append(self._refreshed.get((source, table)))
        known = [t for t in times if t is not None]
        return max(known) if known else None

    def refreshed_tables(self, source: str) -> dict[str, dt.datetime]:
        """Return the tables of *source* refreshed on their own, with when each was last refreshed."""
        with self._lock:
            return {
                table: when
                for (s, table), when in self._refreshed.items()
                if s == source and table
            }

    def clear(self, source: str | None = None) -> None:
        """Forget the recorded refreshes of *source*, or of every source."""
        with self._lock:
            for key in [k for k in self._refreshed if source is None or k[0] == source]:
                del self._refreshed[key]

    def add_listener(self, listener: Callable[[str, str | None], t.Any]) -> Callable[[], None]:
        """Call *listener(source, table)* after each refresh recorded here; returns a function that removes it."""
        with self._lock:
            self._listeners.append(listener)

        def remove():
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return remove

    def running(self, source: str) -> bool:
        """Whether a refresh of *source* is running now."""
        with self._lock:
            return source in self._running

    def _start(self, source: str) -> bool:
        with self._lock:
            if source in self._running:
                return False
            self._running.add(source)
            return True

    def _finish(self, source: str) -> None:
        with self._lock:
            self._running.discard(source)

    def _snapshot(self, source: str) -> dict[tuple[str, str | None], dt.datetime]:
        with self._lock:
            return {key: when for key, when in self._refreshed.items() if key[0] == source}


_DEFAULT_LOG = FreshnessLog()
_CURRENT_LOG: contextvars.ContextVar[FreshnessLog | None] = contextvars.ContextVar(
    "flowdash_freshness_log", default=None
)
_DOCUMENT_LOG = "_flowdash_freshness_log"


def default_log() -> FreshnessLog:
    """Return the process's default log, which apps whose registry sets none share."""
    return _DEFAULT_LOG


def log_for(registry: SourceRegistry | None) -> FreshnessLog:
    """Return the log *registry* holds (its ``freshness_log``), or the default log."""
    log = getattr(registry, "freshness_log", None)
    if log is None:
        return _DEFAULT_LOG
    if not isinstance(log, FreshnessLog):
        raise TypeError(f"freshness_log is a FreshnessLog, not {type(log).__name__}.")
    return log


def current_log() -> FreshnessLog:
    """Return the log of the app running now: the one `use_log` set, else the session's, else the default."""
    log = _CURRENT_LOG.get()
    if log is not None:
        return log
    try:
        import panel as pn

        doc = pn.state.curdoc
    except Exception:
        doc = None
    if doc is not None and (log := getattr(doc, _DOCUMENT_LOG, None)) is not None:
        return log
    return _DEFAULT_LOG


@contextlib.contextmanager
def use_log(log: FreshnessLog) -> t.Iterator[FreshnessLog]:
    """Make *log* the current log inside the block, and in tasks and threads started from it."""
    token = _CURRENT_LOG.set(log)
    try:
        yield log
    finally:
        _CURRENT_LOG.reset(token)


def bind_document(doc: t.Any, log: FreshnessLog) -> None:
    """Make *log* the current log of the session of *doc*, for code that runs in it."""
    if doc is not None:
        # Kept on the document, as `users.set_session_mount` does, so it goes with the session.
        setattr(doc, _DOCUMENT_LOG, log)


def _utc(when: dt.datetime | str | None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(dt.UTC)
    if isinstance(when, str):
        when = dt.datetime.fromisoformat(when)
    return when.astimezone(dt.UTC)


def record_refresh(
    source: str, table: str | None = None, at: dt.datetime | str | None = None
) -> dt.datetime:
    """Report that *table* of *source*, or the whole source, was refreshed *at* (now by default).

    Call it from the data layer, from any thread. A naive *at* is taken as
    the server's local time, as ``datetime.fromtimestamp`` gives it. An
    older time than the one already recorded is ignored. Returns the time
    recorded. The time goes to the `current_log`: the app's own during its
    sessions, refreshes and schedules, else the default log.
    """
    return current_log().record(source, table, at)


def last_refreshed(source: str, table: str | None = None) -> dt.datetime | None:
    """Return when *table* of *source* was last refreshed: the later of its own refresh and its source's.

    Without *table*, when the whole source was. None when nothing was
    recorded. Reads the `current_log`.
    """
    return current_log().last_refreshed(source, table)


def refreshed_tables(source: str) -> dict[str, dt.datetime]:
    """Return the tables of *source* refreshed on their own, with when each was last refreshed."""
    return current_log().refreshed_tables(source)


def clear_refreshes(source: str | None = None) -> None:
    """Forget the recorded refreshes of *source*, or of every source, e.g. when it is disconnected."""
    current_log().clear(source)


def add_listener(listener: Callable[[str, str | None], t.Any]) -> Callable[[], None]:
    """Call *listener(source, table)* after each `record_refresh` to the `current_log`; returns a remover."""
    return current_log().add_listener(listener)


def parse_duration(value: t.Any) -> dt.timedelta:
    """Return the duration *value* gives: ``"30m"``, ``"6h"``, ``"1.5d"``, a number of seconds or a timedelta."""
    if isinstance(value, dt.timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, bool):
        raise ValueError(f"{value!r} is not a duration; write e.g. 30m, 6h or 1d.")
    elif isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str) and (match := _DURATION.match(value)):
        seconds = float(match.group(1)) * _UNITS[match.group(2)]
    else:
        raise ValueError(f"{value!r} is not a duration; write e.g. 30m, 6h or 1d.")
    if seconds <= 0:
        raise ValueError(f"{value!r} is not a positive duration.")
    return dt.timedelta(seconds=seconds)


def duration_text(duration: dt.timedelta) -> str:
    """Return *duration* as the project file would write it, e.g. ``6h`` or ``90m``."""
    seconds = duration.total_seconds()
    for unit in ("w", "d", "h", "m"):
        if seconds >= _UNITS[unit] and seconds % _UNITS[unit] == 0:
            return f"{int(seconds // _UNITS[unit])}{unit}"
    return f"{int(seconds)}s"


def age_text(when: dt.datetime, now: dt.datetime | None = None) -> str:
    """Return how long ago *when* was, e.g. ``"just now"``, ``"5 min ago"`` or ``"3 days ago"``."""
    seconds = (_utc(now) - _utc(when)).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    return f"{days} day{'s' if days != 1 else ''} ago"


@dataclass(frozen=True)
class FreshnessPolicy:
    """When a source's data counts as stale and how often it is refreshed; None is off."""

    stale_after: dt.timedelta | None = None
    refresh_every: dt.timedelta | None = None


@dataclass(frozen=True)
class Freshness:
    """How fresh *table* of *source* (or the whole source) is, against its policy."""

    source: str
    table: str | None
    refreshed_at: dt.datetime | None
    stale_after: dt.timedelta | None = None
    stale: bool = False

    @property
    def name(self) -> str:
        """The source, or ``source.table``."""
        return f"{self.source}.{self.table}" if self.table else self.source

    def text(self, now: dt.datetime | None = None) -> str:
        """Return a sentence saying when it was refreshed and when it counts as stale."""
        when = (
            f"was last refreshed {age_text(self.refreshed_at, now)}"
            if self.refreshed_at
            else "has no recorded refresh"
        )
        limit = f" (expected within {duration_text(self.stale_after)})" if self.stale_after else ""
        return f"{self.name} {when}{limit}."


#: The settings each source's entry in the ``freshness:`` section may have.
KEYS = ("stale_after", "refresh_every")


def _load(section: Section) -> dict[str, FreshnessPolicy]:
    value = section.value
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SectionError("`freshness` maps each source to its stale_after and refresh_every.")
    loaded = {}
    for source, spec in value.items():
        spec = spec or {}
        if not isinstance(spec, Mapping):
            raise SectionError(
                f"Source {source!r} needs a mapping with stale_after and/or refresh_every.",
                (source,),
            )
        unknown = set(spec) - set(KEYS)
        if unknown:
            raise SectionError(
                f"Unknown freshness setting {sorted(unknown)[0]!r}; use stale_after or refresh_every.",
                (source, sorted(unknown)[0]),
                key=True,
            )
        durations = {}
        for key in KEYS:
            if spec.get(key) is None:
                continue
            try:
                durations[key] = parse_duration(spec[key])
            except ValueError as exc:
                raise SectionError(str(exc), (source, key)) from None
        loaded[str(source)] = FreshnessPolicy(**durations)
    return loaded


def _dump(value: Mapping[str, FreshnessPolicy]) -> dict[str, dict[str, str]]:
    dumped = {}
    for source, policy in value.items():
        spec = {}
        if policy.stale_after:
            spec["stale_after"] = duration_text(policy.stale_after)
        if policy.refresh_every:
            spec["refresh_every"] = duration_text(policy.refresh_every)
        dumped[source] = spec
    return dumped


SCHEMA: dict[str, t.Any] = {
    "type": "object",
    "description": "Freshness settings per source name, e.g. `warehouse`.",
    "additionalProperties": {
        "type": ["object", "null"],
        "additionalProperties": False,
        "properties": {
            "stale_after": {
                "type": ["string", "number"],
                "description": (
                    "How long after its last recorded refresh the source's data counts as "
                    "stale, e.g. `30m`, `6h`, `1.5d` or a number of seconds; views that read "
                    'it then show a "Stale data" warning. Off when unset.'
                ),
            },
            "refresh_every": {
                "type": ["string", "number"],
                "description": (
                    "How often FlowDash refreshes the source through the host's source "
                    "registry, e.g. `1h`, counted from its last refresh. Off when unset."
                ),
            },
        },
    },
}

FRESHNESS = ProjectSection(
    SECTION,
    _load,
    title="Data freshness",
    icon="update",
    description="When each source's data counts as stale and how often it is refreshed.",
    dump=_dump,
    group="Data",
    schema=SCHEMA,
)
register_section(FRESHNESS)


_BROKEN: set[tuple[str | None, str]] = set()


def read_policies(project: Project | None) -> dict[str, FreshnessPolicy] | None:
    """Return the freshness policy of each source the *project* file sets one for; None if the section is broken.

    A broken section is logged once per project file and problem, as this
    is read on every render of a view.
    """
    if project is None:
        return {}
    try:
        return dict(project.get(SECTION) or {})
    except Exception as exc:
        key = (project.path, str(exc))
        with _LOCK:
            new = key not in _BROKEN
            _BROKEN.add(key)
        if new:
            logger.warning("The project file's freshness section is ignored: %s", exc)
        return None


def policies(project: Project | None) -> dict[str, FreshnessPolicy]:
    """Return the freshness policy of each source the *project* file sets one for; none if it is broken."""
    return read_policies(project) or {}


def check(
    source: str,
    table: str | None = None,
    policy: FreshnessPolicy | None = None,
    now: dt.datetime | None = None,
    log: FreshnessLog | None = None,
) -> Freshness:
    """Return how fresh *table* of *source* is; stale only when *policy* sets ``stale_after``.

    A source with a ``stale_after`` but no recorded refresh is not stale:
    the data layer may not report refreshes at all. Reads *log*, else the
    `current_log`.
    """
    refreshed = (current_log() if log is None else log).last_refreshed(source, table)
    limit = policy.stale_after if policy else None
    stale = bool(limit and refreshed and _utc(now) - refreshed > limit)
    return Freshness(source, table, refreshed, limit, stale)


def call_reads_hook(instance: t.Any) -> list[tuple[str, str | None]]:
    """Return the ``(source, table)`` pairs ``instance.__flowdash_reads__()`` names; empty without one or if it fails."""
    hook = getattr(instance, READS_HOOK, None)
    if hook is None:
        return []
    try:
        reads = hook()
    except Exception:
        logger.exception("The reads hook of %s failed", type(instance).__name__)
        return []
    pairs = []
    for read in reads or ():
        if isinstance(read, str):
            pairs.append((read, None))
        elif isinstance(read, (tuple, list)) and len(read) == 2 and isinstance(read[0], str):
            pairs.append((read[0], read[1] or None))
        else:
            logger.warning("The reads hook of %s returned %r", type(instance).__name__, read)
    return pairs


def is_stale(provenance: Provenance) -> bool:
    """Whether *provenance* is the "Stale data" warning of `stale_provenance`."""
    return provenance.kind == STALE_KIND and provenance.warning


def stale_provenance(
    stale: Iterable[Freshness], now: dt.datetime | None = None
) -> Provenance | None:
    """Return the warning a view shows about the *stale* data it reads, or None if there is none."""
    stale = [f for f in stale if f.stale]
    if not stale:
        return None
    detail = " ".join(f.text(now) for f in stale)
    return Provenance("Stale data", detail, kind=STALE_KIND, icon="update", level="warning")


async def refresh_source(
    registry: SourceRegistry,
    name: str,
    person: str | None = None,
    log: FreshnessLog | None = None,
) -> None:
    """Refresh source *name* through *registry* and record the time, unless a refresh of it is running.

    The registry's ``refresh`` may record the time itself, with
    `record_refresh`, e.g. when the data's own time is known; otherwise the
    time the refresh finished is recorded. Both go to *log*, by default the
    registry's (`log_for`). Raises what ``refresh`` raises.
    """
    from panel_flowdash.sources import SourceError, call

    log = log_for(registry) if log is None else log
    if not log._start(name):
        raise SourceError(f"{name} is already being refreshed.")
    try:
        before = log._snapshot(name)
        with use_log(log):
            await call(registry.refresh, name, person)
        if log._snapshot(name) == before:
            log.record(name)
    finally:
        log._finish(name)


class RefreshScheduler:
    """Refreshes each source with a ``refresh_every`` through a registry, on the event loop it starts on.

    `scheduler` gives each registry and project one. `update` starts,
    changes and stops the schedules to match the policies; a source
    refreshed recently, by hand or by the data layer, waits a full period
    from then. The registry is held weakly: once it is gone the schedules
    end.
    """

    def __init__(self, registry: SourceRegistry | None = None):
        self._registry = weakref.ref(registry, self._gone) if registry is not None else None
        self._tasks: dict[str, tuple[dt.timedelta, asyncio.Task]] = {}
        self._warned = False

    @property
    def registry(self) -> SourceRegistry | None:
        """The registry refreshes go through; None once it is gone."""
        return self._registry() if self._registry is not None else None

    @property
    def scheduled(self) -> dict[str, dt.timedelta]:
        """The sources refreshed on a schedule, with their periods."""
        return {name: period for name, (period, task) in self._tasks.items() if not task.done()}

    def update(self, source_policies: Mapping[str, FreshnessPolicy]) -> None:
        """Schedule the refreshes *source_policies* ask for on the running event loop, and stop the others.

        A registry that cannot refresh schedules nothing, with one warning.
        """
        from panel_flowdash.sources import can_refresh

        wanted = {n: p.refresh_every for n, p in source_policies.items() if p.refresh_every}
        registry = self.registry
        if wanted and not (registry is not None and can_refresh(registry)):
            if not self._warned:
                self._warned = True
                logger.warning(
                    "refresh_every is set for %s but the source registry cannot refresh sources; "
                    "the schedules are ignored.",
                    ", ".join(sorted(wanted)),
                )
            wanted = {}
        for name, (period, task) in list(self._tasks.items()):
            if wanted.get(name) != period or task.done():
                task.cancel()
                del self._tasks[name]
        for name, period in wanted.items():
            if name not in self._tasks:
                task = asyncio.get_running_loop().create_task(self._run(name, period))
                self._tasks[name] = (period, task)

    def _log(self) -> FreshnessLog:
        # Read each time, so a log the registry is given after this scheduler is made applies.
        return log_for(self.registry)

    def _gone(self, _ref: weakref.ref) -> None:
        # The collector may run this on any thread, so cancel on each task's own loop.
        for _period, task in list(self._tasks.values()):
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def stop(self) -> None:
        """Stop every schedule."""
        for _period, task in self._tasks.values():
            task.cancel()
        self._tasks.clear()

    async def _run(self, name: str, period: dt.timedelta) -> None:
        while True:
            last = self._log().last_refreshed(name)
            wait = period.total_seconds()
            if last is not None:
                wait = max(0.0, (last + period - dt.datetime.now(dt.UTC)).total_seconds())
            await asyncio.sleep(wait)
            if (last := self._log().last_refreshed(name)) and dt.datetime.now(
                dt.UTC
            ) - last < period:
                continue
            if not await self._refresh(name, period):
                return

    async def _refresh(self, name: str, period: dt.timedelta) -> bool:
        """Refresh *name* once on its schedule; False once the registry is gone.

        A method of its own so the loop in `_run` holds no reference to the
        registry while it sleeps.
        """
        registry = self.registry
        if registry is None:
            return False
        if self._log().running(name):
            delay = min(period.total_seconds(), 60.0)
        else:
            try:
                await refresh_source(registry, name)
                logger.info("Refreshed the source %r on its schedule.", name)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("The scheduled refresh of the source %r failed", name)
            else:
                return True
            delay = period.total_seconds()
        del registry
        await asyncio.sleep(delay)
        return True


_SCHEDULERS: weakref.WeakKeyDictionary[SourceRegistry, dict[str | None, RefreshScheduler]] = (
    weakref.WeakKeyDictionary()
)


def scheduler(registry: SourceRegistry, project: str | None = None) -> RefreshScheduler:
    """Return the `RefreshScheduler` of *registry* for the project file at *project*.

    Each app session asks for it with its own registry and project, so two
    apps in one process keep their own schedules, and the sessions of one
    app share theirs. Schedules run without a person (``refresh`` gets
    ``person=None``), so give the app one registry for the process, without
    per-user credentials; a registry built per session refreshes only while
    its session lives.
    """
    with _LOCK:
        per_project = _SCHEDULERS.setdefault(registry, {})
        if project not in per_project:
            per_project[project] = RefreshScheduler(registry)
        return per_project[project]
