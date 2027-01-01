"""Data freshness: recorded refreshes, stale-data warnings, Refresh now and refresh schedules."""

from __future__ import annotations

import asyncio
import datetime as dt
import gc
import getpass
import logging
import time
import weakref

import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import FlowDash, freshness
from panel_flowdash.admin.audit import describe
from panel_flowdash.admin.sources import SourcesAdmin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.freshness import FreshnessPolicy, parse_duration, record_refresh
from panel_flowdash.project import PROJECT_FILE, ProjectError, parse_project
from panel_flowdash.sources import SourceError, SourceRequest

from .fake_sources import PASSWORD, FakeRegistry

ME = getpass.getuser()

NOW = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def clean():
    freshness.clear_refreshes()
    yield
    freshness.clear_refreshes()


class Query(Viewer):
    """Reads a table of a source, as a SQL node does."""

    reads = param.List(default=[("warehouse", "orders")])

    @param.output(param.Number)
    def value(self):
        return 1.0

    def __flowdash_reads__(self):
        return self.reads

    def __panel__(self):
        return "query"


class Card(Viewer):
    value = param.Number(default=0)

    def __panel__(self):
        return "card"


class RefreshingRegistry(FakeRegistry):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.refreshed: list[tuple[str, str | None]] = []
        self.fail = False

    def refresh(self, name, person=None):
        if self.fail:
            raise SourceError("The warehouse is down.")
        self.refreshed.append((name, person))


def _project(text: str):
    return parse_project(text, "flowdash.yaml")


STALE_AFTER_6H = "freshness:\n  warehouse:\n    stale_after: 6h\n"


def test_the_schema_lists_the_keys_the_loader_accepts():
    assert set(freshness.SCHEMA["additionalProperties"]["properties"]) == set(freshness.KEYS)
    assert freshness.FRESHNESS.schema is freshness.SCHEMA


class TestDurations:
    @pytest.mark.parametrize(
        ("value", "seconds"),
        [("30m", 1800), ("6h", 21600), ("1.5d", 129600), ("2w", 1209600), (90, 90)],
    )
    def test_durations_are_read_with_units_or_as_seconds(self, value, seconds):
        assert parse_duration(value).total_seconds() == seconds

    @pytest.mark.parametrize("value", ["soon", "6 hours", 0, -5, True, None])
    def test_other_values_are_refused(self, value):
        with pytest.raises(ValueError, match="duration"):
            parse_duration(value)

    def test_durations_are_written_in_their_largest_whole_unit(self):
        assert freshness.duration_text(dt.timedelta(hours=6)) == "6h"
        assert freshness.duration_text(dt.timedelta(minutes=90)) == "90m"
        assert freshness.duration_text(dt.timedelta(days=7)) == "1w"
        assert freshness.duration_text(dt.timedelta(seconds=45)) == "45s"


class TestSection:
    def test_the_project_file_sets_a_policy_per_source(self):
        project = _project(
            "freshness:\n  warehouse:\n    stale_after: 6h\n    refresh_every: 1h\n  files: {}\n"
        )
        assert freshness.policies(project) == {
            "warehouse": FreshnessPolicy(dt.timedelta(hours=6), dt.timedelta(hours=1)),
            "files": FreshnessPolicy(),
        }

    def test_without_a_section_or_project_nothing_is_set(self):
        assert freshness.policies(_project("general: {}\n")) == {}
        assert freshness.policies(None) == {}

    @pytest.mark.parametrize(
        ("text", "message", "line"),
        [
            ("freshness:\n  warehouse:\n    stale_after: soon\n", "not a duration", 3),
            ("freshness:\n  warehouse:\n    stale: 6h\n", "Unknown freshness setting 'stale'", 3),
            ("freshness:\n  warehouse: 6h\n", "needs a mapping", 2),
        ],
    )
    def test_a_problem_is_reported_where_it_is_written(self, text, message, line):
        with pytest.raises(ProjectError) as info:
            _project(text)
        (problem,) = info.value.problems
        assert message in problem.message and problem.line == line

    def test_the_section_writes_back_what_it_read(self, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("general: {}\n")
        project = parse_project(path.read_text(), str(path))
        project.set("freshness", {"warehouse": FreshnessPolicy(dt.timedelta(hours=6))})
        assert "stale_after: 6h" in path.read_text()
        assert freshness.policies(project)["warehouse"].stale_after == dt.timedelta(hours=6)


class TestRefreshes:
    def test_a_table_is_as_fresh_as_its_own_or_its_sources_latest_refresh(self):
        assert freshness.last_refreshed("warehouse", "orders") is None
        record_refresh("warehouse", at=NOW - dt.timedelta(hours=3))
        assert freshness.last_refreshed("warehouse", "orders") == NOW - dt.timedelta(hours=3)
        record_refresh("warehouse", "orders", at=NOW - dt.timedelta(hours=1))
        assert freshness.last_refreshed("warehouse", "orders") == NOW - dt.timedelta(hours=1)
        assert freshness.last_refreshed("warehouse") == NOW - dt.timedelta(hours=3)
        assert freshness.refreshed_tables("warehouse") == {"orders": NOW - dt.timedelta(hours=1)}

    def test_an_older_time_is_ignored_and_a_naive_time_is_local(self):
        local = NOW.astimezone().replace(tzinfo=None)
        assert record_refresh("warehouse", at=local.isoformat()) == NOW
        assert record_refresh("warehouse", at=NOW - dt.timedelta(days=1)) == NOW
        assert freshness.last_refreshed("warehouse") == NOW

    def test_data_is_stale_only_past_the_policys_limit(self):
        policy = FreshnessPolicy(stale_after=dt.timedelta(hours=6))
        assert not freshness.check("warehouse", "orders", policy, NOW).stale
        record_refresh("warehouse", at=NOW - dt.timedelta(hours=7))
        assert not freshness.check("warehouse", "orders", None, NOW).stale
        state = freshness.check("warehouse", "orders", policy, NOW)
        assert state.stale
        assert state.text(NOW) == (
            "warehouse.orders was last refreshed 7 h ago (expected within 6h)."
        )
        record_refresh("warehouse", "orders", at=NOW - dt.timedelta(hours=1))
        assert not freshness.check("warehouse", "orders", policy, NOW).stale

    def test_the_reads_hook_takes_names_and_pairs_and_ignores_failures(self):
        class Reads:
            def __flowdash_reads__(self):
                return ["files", ("warehouse", "orders"), ("warehouse", ""), 42]

        class Broken:
            def __flowdash_reads__(self):
                raise RuntimeError("boom")

        assert freshness.call_reads_hook(Reads()) == [
            ("files", None),
            ("warehouse", "orders"),
            ("warehouse", None),
        ]
        assert freshness.call_reads_hook(Broken()) == []
        assert freshness.call_reads_hook(object()) == []


@pytest.fixture
def editor():
    editor = FlowDash(
        {"T/query": Query, "T/card": Card},
        include_builtin_components=False,
        notifications=False,
        project=_project(STALE_AFTER_6H),
    )
    editor.new_dashboard("Fresh")
    editor.add_component("T/query", instance_id="query")
    editor.add_component("T/card", instance_id="card")
    editor.connect("query", "value", "card", "value")
    yield editor
    editor.dispose()


def _warning(tile):
    note = tile.warning
    return None if note is None or {"kind": "warning"} not in tile.notes else note


class TestEditor:
    def test_a_view_reading_stale_data_warns_in_view_mode(self, editor):
        editor._rebuild_tile_grid()
        editor.editable = False
        tile = editor._inspect_tiles["card"]
        assert editor.check_freshness() == set() and _warning(tile) is None
        record_refresh("warehouse", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
        assert editor.check_freshness() == {"query", "card"}
        warning = editor.provenance_warning("card")
        assert (warning.label, warning.kind, warning.icon) == ("Stale data", "stale", "update")
        assert warning.detail == (
            "warehouse.orders was last refreshed 2 days ago (expected within 6h)."
        )
        note = _warning(tile)
        assert note.label == "Stale data" and "flowdash-provenance-stale" in note.css_classes
        record_refresh("warehouse", "orders")
        assert editor.check_freshness() == {"query", "card"}
        assert editor.provenance_warning("card") is None and _warning(tile) is None
        assert editor.check_freshness() == set()

    def test_sources_without_a_stale_after_never_warn(self, editor):
        record_refresh("files", at=NOW - dt.timedelta(days=30))
        editor._component_instances["query"].reads = ["files"]
        assert editor.stale_nodes() == {}
        editor.project = _project("general: {}\n")
        record_refresh("warehouse", at=NOW - dt.timedelta(days=30))
        editor._component_instances["query"].reads = [("warehouse", "orders")]
        assert editor.stale_nodes() == {}

    def test_stale_data_is_a_warning_and_not_the_label_of_the_numbers(self, editor):
        class Labelled(Query):
            def __flowdash_provenance__(self):
                return {"label": "Metric: revenue", "kind": "metric"}

        editor._component_instances["query"].__class__ = Labelled
        record_refresh("warehouse", at=NOW - dt.timedelta(days=2))
        assert editor.node_provenance("card")[0].label == "Metric: revenue"
        assert editor.provenance_warning("card").label == "Stale data"
        label, warning = editor._provenance_notes("card")
        assert label.label == "Metric: revenue" and freshness.is_stale(warning)

    def test_the_warning_follows_how_old_the_data_is(self, editor):
        record_refresh("warehouse", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
        assert editor.check_freshness() == {"query", "card"}
        record_refresh("warehouse", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=1))
        assert editor.check_freshness() == {"query", "card"}
        assert "1 day ago" in editor.provenance_warning("card").detail
        assert editor.check_freshness() == set()

    def test_the_timer_runs_only_while_a_stale_after_is_set(self, editor):
        editor._sync_freshness_timer()
        assert editor._freshness_timer is not None
        editor.project = _project("general: {}\n")
        editor.check_freshness()
        assert editor._freshness_timer is None
        editor._sync_freshness_timer()
        assert editor._freshness_timer is None

    def test_a_broken_section_is_logged_once_and_warns_nothing(self, editor, caplog):
        project = _project("general: {}\n")
        project.data["freshness"] = {"warehouse": {"stale_after": "soon"}}
        editor.project = project
        record_refresh("warehouse", at=NOW - dt.timedelta(days=2))
        assert editor.provenance_warning("card") is None
        assert editor.stale_nodes() == {}
        assert freshness.read_policies(project) is None
        assert caplog.text.count("freshness section is ignored") == 1


@pytest.fixture
def secret_env(monkeypatch):
    from panel_flowdash.secret_store import KEY_ENV, fernet_key

    pytest.importorskip("cryptography")
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))


def _app(tmp_path, registry, freshness_text="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n{freshness_text}")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
        source_registry=registry,
        **params,
    )


def _connect(registry):
    registry.connect(SourceRequest("warehouse", "warehouse", {"host": "db", "password": PASSWORD}))


def _row(view, name="warehouse"):
    return next(r for r in view._table.object if r["id"] == name)


@pytest.mark.usefixtures("secret_env")
class TestAdmin:
    def test_the_list_says_when_each_source_was_refreshed_and_whether_it_is_stale(self, tmp_path):
        registry = RefreshingRegistry()
        _connect(registry)
        app = _app(tmp_path, registry, STALE_AFTER_6H)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert _row(view)["refreshed"]["text"] == "Unknown"
        record_refresh("warehouse", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
        record_refresh("warehouse", "orders", at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1))
        view.refresh()
        cell = _row(view)["refreshed"]
        assert cell["text"] == "2 days ago"
        assert cell["badges"] == [{"label": "Stale", "tone": "warning"}]
        assert cell["title"].splitlines() == ["Stale after 6h.", "orders: 1 h ago"]
        assert _row(view)["refresh"]["action"] == "refresh"

    def test_refresh_now_refreshes_through_the_registry_and_records_it(self, tmp_path):
        registry = RefreshingRegistry()
        _connect(registry)
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert asyncio.run(view.refresh_now("warehouse"))
        assert registry.refreshed == [("warehouse", ME)]
        assert freshness.last_refreshed("warehouse") is not None
        assert _row(view)["refreshed"]["text"] == "just now"
        entry = [e for e in app._audit_trail().entries() if e["kind"] == "source"][-1]
        assert (entry["action"], entry["status"]) == ("refreshed", "ok")
        assert describe(entry) == "refreshed warehouse"

    def test_a_failed_refresh_is_reported_and_audited(self, tmp_path):
        registry = RefreshingRegistry()
        registry.fail = True
        _connect(registry)
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert not asyncio.run(view.refresh_now("warehouse"))
        assert freshness.last_refreshed("warehouse") is None
        entry = [e for e in app._audit_trail().entries() if e["kind"] == "source"][-1]
        assert (entry["action"], entry["status"]) == ("refreshed", "failed")

    def test_refresh_now_refuses_a_source_that_is_not_connected(self, tmp_path):
        registry = RefreshingRegistry()
        _connect(registry)
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert not asyncio.run(view.refresh_now("nowhere"))
        assert not asyncio.run(view.check("nowhere")).ok
        assert registry.refreshed == []
        assert freshness.last_refreshed("nowhere") is None

    def test_without_a_refresh_the_registry_offers_no_button(self, tmp_path):
        registry = FakeRegistry()
        _connect(registry)
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert _row(view)["refresh"] is None


class TestRefreshing:
    def test_a_registry_that_records_its_own_time_keeps_it(self):
        class Recording(RefreshingRegistry):
            def refresh(self, name, person=None):
                record_refresh(name, at=NOW)

        asyncio.run(freshness.refresh_source(Recording(), "warehouse"))
        assert freshness.last_refreshed("warehouse") == NOW

    def test_a_registry_that_records_its_tables_does_not_stamp_the_source(self):
        class PerTable(RefreshingRegistry):
            def refresh(self, name, person=None):
                record_refresh(name, "orders")

        asyncio.run(freshness.refresh_source(PerTable(), "warehouse"))
        assert freshness.last_refreshed("warehouse") is None
        assert freshness.last_refreshed("warehouse", "orders") is not None

    def test_a_source_is_refreshed_once_at_a_time(self):
        started, release = asyncio.Event(), asyncio.Event()

        class Slow(RefreshingRegistry):
            async def refresh(self, name, person=None):
                started.set()
                await release.wait()

        async def run():
            registry = Slow()
            first = asyncio.create_task(freshness.refresh_source(registry, "warehouse"))
            await started.wait()
            with pytest.raises(SourceError, match="already being refreshed"):
                await freshness.refresh_source(registry, "warehouse")
            release.set()
            await first

        asyncio.run(run())
        assert freshness.last_refreshed("warehouse") is not None

    def test_the_schedule_refreshes_each_source_with_a_refresh_every(self):
        class Async(RefreshingRegistry):
            # Async, so cancelling the schedule also cancels a refresh in flight;
            # a sync refresh in a worker thread would still finish after the stop.
            async def refresh(self, name, person=None):
                self.refreshed.append((name, person))

        registry = Async()

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            period = dt.timedelta(seconds=0.05)
            scheduler.update(
                {
                    "warehouse": FreshnessPolicy(refresh_every=period),
                    "files": FreshnessPolicy(stale_after=period),
                }
            )
            assert scheduler.scheduled == {"warehouse": period}
            deadline = time.monotonic() + 10
            while len(registry.refreshed) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            scheduler.update({})
            assert scheduler.scheduled == {}
            count = len(registry.refreshed)
            await asyncio.sleep(0.15)
            return count

        count = asyncio.run(run())
        assert count >= 2 and len(registry.refreshed) == count
        assert {name for name, _ in registry.refreshed} == {"warehouse"}
        assert registry.refreshed[0][1] is None

    def test_a_recent_refresh_delays_the_next_scheduled_one(self):
        registry = RefreshingRegistry()
        record_refresh("warehouse")

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            scheduler.update({"warehouse": FreshnessPolicy(refresh_every=dt.timedelta(hours=1))})
            await asyncio.sleep(0.05)
            scheduler.stop()

        asyncio.run(run())
        assert registry.refreshed == []

    @pytest.mark.usefixtures("secret_env")
    def test_app_sessions_share_one_schedule_per_source(self, tmp_path):
        registry = RefreshingRegistry()
        text = "freshness:\n  warehouse:\n    refresh_every: 1h\n"

        async def run():
            app = _app(tmp_path, registry, text)
            scheduler = freshness.scheduler(registry, app._settings_project().path)
            tasks = dict(scheduler._tasks)
            _app(tmp_path, registry, text)
            same = scheduler._tasks == tasks
            result = scheduler.scheduled, scheduler.registry, same
            scheduler.stop()
            return result

        scheduled, scheduled_registry, same = asyncio.run(run())
        assert scheduled == {"warehouse": dt.timedelta(hours=1)}
        assert scheduled_registry is registry and same

    @pytest.mark.usefixtures("secret_env")
    def test_two_apps_in_one_process_keep_their_own_schedules(self, tmp_path):
        first_dir, second_dir = tmp_path / "first", tmp_path / "second"
        first_dir.mkdir(), second_dir.mkdir()
        first, second = RefreshingRegistry(), RefreshingRegistry()

        async def run():
            one = _app(first_dir, first, "freshness:\n  warehouse:\n    refresh_every: 1h\n")
            two = _app(second_dir, second, "freshness: {}\n")
            ones = freshness.scheduler(first, one._settings_project().path)
            twos = freshness.scheduler(second, two._settings_project().path)
            result = ones.scheduled, twos.scheduled, ones.registry
            ones.stop()
            return result

        ones, twos, registry = asyncio.run(run())
        assert ones == {"warehouse": dt.timedelta(hours=1)} and twos == {}
        assert registry is first

    @pytest.mark.usefixtures("secret_env")
    def test_a_broken_section_or_refresh_schedules_off_leaves_the_schedules_alone(self, tmp_path):
        registry = RefreshingRegistry()
        text = "freshness:\n  warehouse:\n    refresh_every: {}\n"

        async def run():
            app = _app(tmp_path, registry, text.format("1h"))
            path = app._settings_project().path
            (tmp_path / PROJECT_FILE).write_text(
                f"general:\n  admins: [{ME}]\n" + text.format("soon")
            )
            _app(tmp_path, registry)
            (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\nfreshness: {{}}\n")
            _app(tmp_path, registry, refresh_schedules=False)
            scheduler = freshness.scheduler(registry, path)
            scheduled = scheduler.scheduled
            scheduler.stop()
            return scheduled

        assert asyncio.run(run()) == {"warehouse": dt.timedelta(hours=1)}

    def test_a_registry_that_cannot_refresh_schedules_nothing_and_warns_once(self, caplog):
        registry = FakeRegistry()
        policy = {"warehouse": FreshnessPolicy(refresh_every=dt.timedelta(seconds=0.01))}

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            scheduler.update(policy)
            scheduler.update(policy)
            await asyncio.sleep(0.05)
            return scheduler.scheduled

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.freshness"):
            assert asyncio.run(run()) == {}
        warnings = [r for r in caplog.records if "cannot refresh" in r.getMessage()]
        assert len(warnings) == 1 and "warehouse" in warnings[0].getMessage()
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    def test_a_failed_scheduled_refresh_waits_a_full_period_before_retrying(self, caplog):
        registry = RefreshingRegistry()
        registry.fail = True
        period = dt.timedelta(seconds=0.2)

        def failures():
            return [r for r in caplog.records if "scheduled refresh" in r.getMessage()]

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            scheduler.update({"warehouse": FreshnessPolicy(refresh_every=period)})
            deadline = time.monotonic() + 10
            while not failures() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            await asyncio.sleep(period.total_seconds() / 2)
            scheduler.stop()

        with caplog.at_level(logging.ERROR, logger="panel_flowdash.freshness"):
            asyncio.run(run())
        assert len(failures()) == 1
        assert freshness.last_refreshed("warehouse") is None

    def test_the_schedules_end_once_their_registry_is_gone(self):
        registry = RefreshingRegistry()
        ref = weakref.ref(registry)
        period = dt.timedelta(seconds=0.02)

        async def run():
            nonlocal registry
            scheduler = freshness.scheduler(registry)
            scheduler.update({"warehouse": FreshnessPolicy(refresh_every=period)})
            deadline = time.monotonic() + 10
            while not registry.refreshed and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert registry.refreshed
            del registry
            # A refresh running in a worker thread holds the registry until it returns.
            deadline = time.monotonic() + 10
            while (ref() is not None or scheduler.scheduled) and time.monotonic() < deadline:
                gc.collect()
                await asyncio.sleep(0.01)
            return ref() is None, scheduler.scheduled

        gone, scheduled = asyncio.run(run())
        assert gone
        assert scheduled == {}

    def test_a_long_schedule_ends_as_soon_as_its_registry_is_gone(self):
        registry = RefreshingRegistry()
        record_refresh("warehouse")

        async def run():
            nonlocal registry
            scheduler = freshness.scheduler(registry)
            scheduler.update({"warehouse": FreshnessPolicy(refresh_every=dt.timedelta(hours=1))})
            await asyncio.sleep(0)
            ((_, task),) = scheduler._tasks.values()
            del registry
            gc.collect()
            deadline = time.monotonic() + 5
            while not task.done() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            return task.cancelled(), scheduler.scheduled

        cancelled, scheduled = asyncio.run(run())
        assert cancelled
        assert scheduled == {}

    def test_a_scheduled_refresh_waits_while_a_manual_refresh_is_running(self):
        registry = RefreshingRegistry()
        record_refresh("warehouse", at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=2))

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            calls = 0
            orig_refresh = scheduler._refresh

            async def counting(name, period):
                nonlocal calls
                calls += 1
                if calls >= 50:
                    raise asyncio.CancelledError
                return await orig_refresh(name, period)

            scheduler._refresh = counting
            log = freshness.log_for(registry)
            log._start("warehouse")
            try:
                task = asyncio.create_task(scheduler._run("warehouse", dt.timedelta(hours=1)))
                await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                log._finish("warehouse")
            return calls

        assert asyncio.run(run()) == 1

    def test_a_scheduled_refresh_caps_the_wait_while_a_manual_refresh_is_running(
        self, monkeypatch
    ):
        registry = RefreshingRegistry()
        slept = []

        async def fake_sleep(delay):
            slept.append(delay)

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        scheduler = freshness.RefreshScheduler(registry)
        log = freshness.log_for(registry)
        log._start("warehouse")
        try:
            assert asyncio.run(scheduler._refresh("warehouse", dt.timedelta(days=1)))
        finally:
            log._finish("warehouse")
        assert slept == [60.0]


def _sales(registry):
    registry.connect(SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}))


@pytest.mark.usefixtures("secret_env")
class TestPerApp:
    """Two apps in one process, each reading a source called ``sales``, keep their own times."""

    def _apps(self, tmp_path):
        apps = []
        for name in ("a", "b"):
            directory = tmp_path / name
            directory.mkdir()
            registry = RefreshingRegistry()
            registry.freshness_log = freshness.FreshnessLog()
            _sales(registry)
            app = _app(directory, registry, "freshness:\n  sales:\n    stale_after: 6h\n")
            view = SourcesAdmin(app._settings_project(), app=app)
            asyncio.run(view.reload())
            apps.append((registry, view))
        return apps

    def test_refreshing_one_apps_source_leaves_the_others_stale(self, tmp_path):
        (a, view_a), (b, view_b) = self._apps(tmp_path)
        with freshness.use_log(b.freshness_log):
            record_refresh("sales", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
        assert asyncio.run(view_a.refresh_now("sales"))
        assert a.refreshed and not b.refreshed
        view_b.refresh()
        assert _row(view_a, "sales")["refreshed"]["text"] == "just now"
        cell = _row(view_b, "sales")["refreshed"]
        assert cell["text"] == "2 days ago"
        assert cell["badges"] == [{"label": "Stale", "tone": "warning"}]
        policy = FreshnessPolicy(stale_after=dt.timedelta(hours=6))
        assert not freshness.check("sales", policy=policy, log=a.freshness_log).stale
        assert freshness.check("sales", policy=policy, log=b.freshness_log).stale
        assert freshness.last_refreshed("sales") is None

    def test_a_refresh_the_data_layer_records_goes_to_its_apps_log(self, tmp_path):
        (a, _), (b, _) = self._apps(tmp_path)
        data_time = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)

        def refresh(name, person=None):
            # Runs in a worker thread, as a synchronous registry's refresh does.
            record_refresh(name, "orders", at=data_time)

        a.refresh = refresh
        asyncio.run(freshness.refresh_source(a, "sales"))
        assert a.freshness_log.refreshed_tables("sales") == {"orders": data_time}
        assert b.freshness_log.refreshed_tables("sales") == {}
        assert freshness.default_log().refreshed_tables("sales") == {}

    def test_the_admin_redraws_only_for_its_own_apps_refreshes(self, tmp_path):
        from types import SimpleNamespace
        from unittest.mock import patch

        from bokeh.document import Document
        from panel.io.state import set_curdoc

        (a, view_a), (b, _) = self._apps(tmp_path)
        doc = Document()
        redraws = []
        doc.add_next_tick_callback = redraws.append
        context = SimpleNamespace(request=None, server_context=None)
        with patch.object(Document, "session_context", context), set_curdoc(doc):
            view_a._follow_refreshes()
        b.freshness_log.record("sales")
        freshness.default_log().record("sales")
        assert redraws == []
        a.freshness_log.record("sales")
        assert len(redraws) == 1

    def test_a_scheduled_render_reads_its_apps_log(self, tmp_path):
        class Reader:
            def __flowdash_reads__(self):
                return ["sales"]

        registry = RefreshingRegistry()
        registry.freshness_log = log = freshness.FreshnessLog()
        log.record("sales", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
        app = FlowDashApp._without_session(
            {},
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            auth_config=AuthConfig(),
            source_registry=registry,
        )
        context = app._schedule_context()
        editor = context.make_editor(Identity(user=ME))
        assert editor.freshness_log is log
        policies = {"sales": FreshnessPolicy(stale_after=dt.timedelta(hours=1))}
        assert editor._stale_data(Reader(), policies) is not None
        with context.scope():
            assert freshness.current_log() is log

    def test_a_session_reads_its_apps_log(self, tmp_path):
        from bokeh.document import Document
        from panel.io.state import set_curdoc

        registry = RefreshingRegistry()
        registry.freshness_log = log = freshness.FreshnessLog()
        doc = Document()
        with set_curdoc(doc):
            _app(tmp_path, registry)
            record_refresh("sales")
            assert freshness.current_log() is log
        assert log.last_refreshed("sales") is not None
        assert freshness.last_refreshed("sales") is None

    def test_a_schedule_reads_and_writes_its_apps_log(self, tmp_path):
        registry = RefreshingRegistry()
        registry.freshness_log = log = freshness.FreshnessLog()
        log.record("sales", at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=2))

        async def run():
            scheduler = freshness.RefreshScheduler(registry)
            return await scheduler._refresh("sales", dt.timedelta(hours=1))

        assert asyncio.run(run())
        assert registry.refreshed == [("sales", None)]
        assert dt.datetime.now(dt.UTC) - log.last_refreshed("sales") < dt.timedelta(hours=1)
        assert freshness.last_refreshed("sales") is None

    def test_a_registry_without_a_log_shares_the_default(self):
        assert freshness.log_for(RefreshingRegistry()) is freshness.default_log()
        assert freshness.log_for(None) is freshness.default_log()
