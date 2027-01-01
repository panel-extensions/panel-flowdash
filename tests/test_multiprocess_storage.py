"""Several processes on one host share the asset store, the usage ledger and the audit log.

Each test starts ``PROCESSES`` spawned workers that write at once, like
``panel serve --num-procs`` or several servers behind a proxy, and checks
that nothing is lost, torn or refused with ``database is locked``.
"""

import json
import multiprocessing
import sqlite3
import threading
from functools import partial
from pathlib import Path

import pytest

from panel_flowdash import asset_store
from panel_flowdash.ai import ModelEntry, UsageLedger, select_model
from panel_flowdash.asset_store import (
    BUSY_TIMEOUT,
    CHAT_KIND,
    AssetConflictError,
    AssetItem,
    AssetStore,
)
from panel_flowdash.audit import AuditTrail
from panel_flowdash.turns import AssetTurn
from tests._helpers.processes import run_workers

PROCESSES = 6
SHARED_CHAT = "shared-chat"
_run = partial(run_workers, count=PROCESSES, timeout=120)


def _store_work(tmp_path: Path, index: int, rounds: int) -> None:
    store = AssetStore(tmp_path / "assets.db")
    user = f"user{index}"
    for n in range(rounds):
        model = store.create_asset(user, f"Dashboard {n}")
        model.items.append(AssetItem(instance_id=f"n{n}", component_id="text"))
        store.save_asset(model)
        store.append_history(model.asset_id, {"round": n, "process": index})
        assert store.rename_asset(user, model.asset_id, f"Renamed {n}")
        if n % 3 == 0:
            assert store.delete_asset(user, model.asset_id)
        _add_turn(store, SHARED_CHAT, f"{index}-{n}")
    store.close()


def _add_turn(store: AssetStore, chat_id: str, turn_id: str) -> None:
    """Add a turn to the shared chat as the app does: load, change, save, reload on a conflict."""
    while True:
        chat = store._load_any(chat_id)
        chat.turns.append(
            AssetTurn(id=turn_id, actor="user", at="2026-12-06T00:00:00Z", question=turn_id)
        )
        try:
            store.save_asset(chat)
        except AssetConflictError:
            continue
        store.append_history(chat_id, {"turn": turn_id})
        return


def test_processes_sharing_the_asset_store_lose_no_writes(tmp_path):
    rounds = 15
    store = AssetStore(tmp_path / "assets.db")
    chat = store.create_asset("owner", "Shared", kind=CHAT_KIND)
    chat.asset_id = SHARED_CHAT
    store.save_asset(chat)
    start = chat.revision
    store.close()

    _run(_store_work, tmp_path, rounds)

    store = AssetStore(tmp_path / "assets.db")
    for index in range(PROCESSES):
        kept = store.list_assets(f"user{index}")
        expected = {f"Renamed {n}" for n in range(rounds) if n % 3}
        assert sorted(m.title for m in kept) == sorted(expected)
        assert all(len(m.items) == 1 for m in kept)
        for model in kept:
            assert [r["process"] for r in store.load_history(model.asset_id)] == [index]
    chat = store._load_any(SHARED_CHAT)
    expected_turns = {f"{i}-{n}" for i in range(PROCESSES) for n in range(rounds)}
    assert sorted(turn.id for turn in chat.turns) == sorted(expected_turns)
    assert chat.revision == start + PROCESSES * rounds
    assert len(store.load_history(SHARED_CHAT)) == PROCESSES * rounds
    with store._get_conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


FRESH_DATABASES = 25


def _open_stores(tmp_path: Path, index: int, barrier) -> None:
    """Open each of FRESH_DATABASES new databases at the same moment as the other processes."""
    for n in range(FRESH_DATABASES):
        barrier.wait(60)
        store = AssetStore(tmp_path / f"fresh-{n}.db")
        store.create_asset(f"user{index}", "First")
        store.close()


def test_processes_opening_a_new_database_at_once_all_start(tmp_path):
    barrier = multiprocessing.get_context("spawn").Barrier(PROCESSES)
    _run(_open_stores, tmp_path, barrier)
    for n in range(FRESH_DATABASES):
        store = AssetStore(tmp_path / f"fresh-{n}.db")
        assert len(store.all_assets()) == PROCESSES
        with store._get_conn() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        store.close()


def test_threads_opening_a_new_database_at_once_all_start(tmp_path):
    # Connections in one process lock the file as separate processes do, so
    # threads race the first open many times in the time one spawn takes.
    threads, rounds = 16, 40
    for n in range(rounds):
        path = tmp_path / f"fresh-{n}.db"
        barrier = threading.Barrier(threads)
        errors = []

        def open_store(index, path=path, barrier=barrier, errors=errors):
            barrier.wait(60)
            try:
                store = AssetStore(path)
                store.create_asset(f"user{index}", "First")
                store.close()
            except Exception as e:
                errors.append(e)

        workers = [threading.Thread(target=open_store, args=(i,)) for i in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(120)
        assert not errors, errors[0]
        store = AssetStore(path)
        assert len(store.all_assets()) == threads
        store.close()


class _LockedConnection:
    """Stands in for a connection whose WAL switch another connection is racing."""

    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = 0

    def execute(self, sql):
        self.calls += 1
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return _Result(failure)
        return _Result("wal")


class _Result:
    def __init__(self, mode):
        self.mode = mode

    def fetchone(self):
        return (self.mode,)


def test_the_wal_switch_is_retried_while_another_connection_holds_the_lock(monkeypatch):
    monkeypatch.setattr(asset_store.time, "sleep", lambda _: None)
    locked = sqlite3.OperationalError("database is locked")
    conn = _LockedConnection([locked, locked, "delete"])
    asset_store._enable_wal(conn, "assets.db")
    assert conn.calls == 4


def test_the_wal_switch_gives_up_after_the_busy_timeout(monkeypatch):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(asset_store.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(asset_store.time, "sleep", lambda _: None)
    conn = _LockedConnection([sqlite3.OperationalError("database is locked")] * 100)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        asset_store._enable_wal(conn, "assets.db")
    assert conn.calls <= BUSY_TIMEOUT / 10 + 1


def test_the_wal_switch_does_not_retry_other_errors():
    conn = _LockedConnection([sqlite3.OperationalError("disk I/O error")])
    with pytest.raises(sqlite3.OperationalError, match="disk"):
        asset_store._enable_wal(conn, "assets.db")
    assert conn.calls == 1


def _refusing(monkeypatch, refusals):
    """Make SQLite refuse the next write transactions at once, one error of *refusals* each."""
    left = list(refusals)

    class Refusing(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE" and left:
                raise left.pop(0)
            return super().execute(sql, *args)

    connect = sqlite3.connect
    monkeypatch.setattr(
        asset_store.sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Refusing, **kw)
    )
    return left


def test_a_store_opens_and_writes_while_sqlite_refuses_its_transactions_at_once(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(asset_store.time, "sleep", lambda _: None)
    locked = sqlite3.OperationalError("database is locked")
    left = _refusing(monkeypatch, [locked, locked])
    store = AssetStore(tmp_path / "assets.db")
    assert not left
    model = store.create_asset("alice", "Sales")
    left.extend([locked, locked])
    assert store.update_comments(model.asset_id, lambda document: document) is not None
    assert not left
    assert store.load_asset("alice", model.asset_id).title == "Sales"
    store.close()


def test_a_write_transaction_gives_up_after_the_busy_timeout(monkeypatch):
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(asset_store.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(asset_store.time, "sleep", lambda _: None)
    conn = _LockedConnection([sqlite3.OperationalError("database is locked")] * 100)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        asset_store._begin_immediate(conn)
    assert conn.calls <= BUSY_TIMEOUT / 10 + 1


def test_a_write_transaction_does_not_retry_other_errors(tmp_path, monkeypatch):
    _refusing(monkeypatch, [sqlite3.OperationalError("disk I/O error")])
    with pytest.raises(sqlite3.OperationalError, match="disk"):
        AssetStore(tmp_path / "assets.db")


def _spend(tmp_path: Path, index: int, requests: int) -> None:
    ledger = UsageLedger(tmp_path / ".flowdash" / "usage.json")
    for _ in range(requests):
        ledger.add("openai:luna", 0.25, user=f"user{index % 2}")


def test_processes_sharing_the_ledger_add_up_exactly(tmp_path):
    requests = 40
    _run(_spend, tmp_path, requests)
    ledger = UsageLedger(tmp_path / ".flowdash" / "usage.json")
    usd, count = ledger.month("openai:luna")
    assert count == PROCESSES * requests
    assert usd == PROCESSES * requests * 0.25
    people = ledger.people_spent("openai:luna")
    assert people == {"user0": usd / 2, "user1": usd / 2}


LIMIT = 10.0
COST = 0.5


def _spend_under_limit(tmp_path: Path, index: int) -> None:
    """Make requests as the agent session does: pick a model under its limit, then count the cost."""
    ledger = UsageLedger(tmp_path / ".flowdash" / "usage.json")
    entries = {
        "openai:luna": ModelEntry(id="openai:luna", monthly_limit=LIMIT, fallback="openai:mini"),
        "openai:mini": ModelEntry(id="openai:mini"),
    }
    refused_main = 0
    while refused_main < 5:
        chosen, _note = select_model(entries, "openai:luna", ledger.spent)
        if chosen != "openai:luna":
            refused_main += 1
        ledger.add(chosen, COST)
    assert ledger.spent("openai:luna") >= LIMIT


def test_a_monthly_limit_holds_across_processes(tmp_path):
    _run(_spend_under_limit, tmp_path)
    ledger = UsageLedger(tmp_path / ".flowdash" / "usage.json")
    usd, _count = ledger.month("openai:luna")
    # Each process checks the limit before its request and counts the cost
    # after it, so at most one request per other process can be in flight
    # when the limit is reached, and none starts after.
    assert LIMIT <= usd <= LIMIT + (PROCESSES - 1) * COST
    _mini, fallbacks = ledger.month("openai:mini")
    assert fallbacks == PROCESSES * 5


def _audit(tmp_path: Path, index: int, entries: int) -> None:
    trail = AuditTrail(tmp_path / "audit.jsonl")
    # Long entries, so each line is larger than one buffered write.
    padding = "x" * 3000
    for n in range(entries):
        trail.record(
            "tool_call",
            person=f"user{index}",
            asset={"id": f"a{index}", "title": "T", "kind": "dashboard"},
            n=n,
            **{f"field{k}": padding for k in range(6)},
        )


def test_processes_sharing_the_audit_log_write_whole_lines(tmp_path):
    entries = 60
    _run(_audit, tmp_path, entries)
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == PROCESSES * entries
    records = [json.loads(line) for line in lines]
    for index in range(PROCESSES):
        mine = [r["n"] for r in records if r["person"] == f"user{index}"]
        assert mine == list(range(entries))


def test_the_store_waits_for_another_writer_rather_than_failing(tmp_path):
    store = AssetStore(tmp_path / "assets.db")
    with store._get_conn() as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT * 1000


def test_a_ledger_read_that_fails_does_not_reset_the_ledger(tmp_path, monkeypatch):
    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.add("openai:luna", 5.0)
    read_bytes = Path.read_bytes

    def sharing_violation(self):
        if self.name == "usage.json":
            raise PermissionError("in use by another process")
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", sharing_violation)
    assert ledger.spent("openai:luna") == float("inf")
    ledger.add("openai:luna", 1.0)
    monkeypatch.undo()
    assert ledger.month("openai:luna") == (5.0, 1)


def test_a_non_utf8_ledger_blocks_capped_requests_and_survives_writes(tmp_path, caplog):
    path = tmp_path / "usage.json"
    original = b'\xff\xfe{"x":'
    path.write_bytes(original)
    ledger = UsageLedger(path)
    model = ModelEntry(id="openai:luna", monthly_limit=LIMIT)
    ledger.add(model.id, 1.0)
    assert path.read_bytes() == original
    assert "Invalid usage ledger" in caplog.text
    assert select_model({model.id: model}, model.id, ledger.spent)[0] is None


def test_the_audit_log_skips_a_line_another_process_is_still_writing(tmp_path, caplog):
    trail = AuditTrail(tmp_path / "audit.jsonl")
    trail.record("tool_call", person="me")
    with (tmp_path / "audit.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"kind": "tool_ca')
    assert [e["kind"] for e in trail.entries()] == ["tool_call"]
    assert "not JSON" not in caplog.text


def test_an_audit_line_cut_short_by_a_crash_does_not_swallow_the_next(tmp_path):
    trail = AuditTrail(tmp_path / "audit.jsonl")
    trail.record("tool_call", person="me")
    with (tmp_path / "audit.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"kind": "tool_ca')
    trail.record("query", person="me")
    assert [e["kind"] for e in trail.entries()] == ["tool_call", "query"]
