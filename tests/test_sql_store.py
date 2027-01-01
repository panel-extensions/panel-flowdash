"""The asset store, usage ledger and audit log in a database, through SQLAlchemy.

The SQLAlchemy store runs the full asset store contract in test_asset_store
and selected persistence and concurrency cases in test_save_conflicts,
test_chats and test_history. These tests hold its ledger and audit log to the
files' semantics, check that several processes sharing the database lose
nothing, and cover configuring the database and copying a project into it.

They run on a SQLite file unless ``FLOWDASH_TEST_DATABASE_URL`` names
another database, e.g. a PostgreSQL server's; ``pixi run -e test-postgres
test-postgres`` starts a throwaway one and runs them on it. Each test makes
tables of its own (a random prefix) and drops them when it ends.
"""

import datetime as dt
import json
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sa = pytest.importorskip("sqlalchemy")

from panel_flowdash import (
    ai,
    app as app_module,
    sql_store,
)
from panel_flowdash.ai import ModelEntry, UsageLedger, select_model
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    MODEL_VERSION,
    AssetConflictError,
    AssetItem,
    AssetModel,
    AssetStore,
    AssetStoreError,
    MemoryAssetStore,
)
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import Permission
from panel_flowdash.command import main
from panel_flowdash.command.serve import _resolve_store
from panel_flowdash.database import DATABASE_ENV, database_config
from panel_flowdash.project import ProjectError, parse_project
from panel_flowdash.sql_store import (
    SCHEMA_VERSION,
    Database,
    SQLAssetStore,
    SQLAuditTrail,
    SQLUsageLedger,
    migrate,
)
from panel_flowdash.turns import AssetTurn
from tests._helpers.processes import run_workers

from .conftest import sql_test_url

MARCH = dt.datetime(2026, 3, 5, tzinfo=dt.UTC)


@pytest.fixture(params=["file", "sql"])
def ledger(request, tmp_path):
    if request.param == "file":
        return UsageLedger(tmp_path / "usage.json")
    return SQLUsageLedger(request.getfixturevalue("sql_database"))


@pytest.fixture(autouse=True)
def _no_database_env(monkeypatch):
    monkeypatch.delenv(DATABASE_ENV, raising=False)


@pytest.fixture(autouse=True)
def _fresh_databases(monkeypatch):
    """Give each test its own cached databases, closed when it ends."""
    from panel_flowdash import database

    monkeypatch.setattr(sql_store, "_DATABASES", {})
    monkeypatch.setattr(database, "_STORES", {})
    yield
    for db in sql_store._DATABASES.values():
        db.dispose()


@pytest.fixture
def cwd(monkeypatch, tmp_path_factory):
    """Work in an empty directory of its own, to check that nothing is written there."""
    directory = tmp_path_factory.mktemp("cwd")
    monkeypatch.chdir(directory)
    monkeypatch.setattr(app_module, "_working_settings_dir", Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    return directory


# --------------------------------------------------------------------------
# The usage ledger, held to the file's semantics
# --------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [-1.0, float("nan"), float("inf")])
def test_invalid_spend_is_rejected(ledger, amount):
    with pytest.raises(ValueError):
        ledger.add("openai:luna", amount)


def test_spend_adds_up_by_model_month_and_person(ledger):
    ledger.add("openai:luna", 0.25, user="ada")
    ledger.add("openai:luna", 0.5, user="bob")
    ledger.add("openai:luna", None)
    ledger.add("openai:luna", 1.0, when=MARCH, user="ada")
    ledger.add("openai:mini", 0.1)
    assert ledger.month("openai:luna") == (0.75, 3)
    assert ledger.spent("openai:luna") == 0.75
    assert ledger.people_spent("openai:luna") == {"ada": 0.25, "bob": 0.5}
    assert ledger.person_spent("openai:luna", "ada") == 0.25
    assert ledger.person_spent("openai:luna", None) == 0.0
    assert ledger.month("openai:luna", MARCH) == (1.0, 1)
    assert ledger.month("openai:unknown") == (0.0, 0)


def test_visits_keep_the_persons_preferences(ledger):
    ledger.see("ada", ["analysts", "admins"], when=MARCH)
    ledger.set_preference("ada", "rail", False)
    ledger.see("ada", ["analysts"])
    ada = ledger.people()["ada"]
    assert ada["groups"] == ["analysts"]
    assert ada["last_seen"] > MARCH.isoformat()
    assert ledger.preference("ada", "rail") is False
    assert ledger.preference("ada", "missing", "x") == "x"
    assert ledger.preference("bob", "rail", True) is True


def test_dashboard_opens_keep_the_latest_and_are_forgotten(ledger):
    ledger.opened("d1", when=MARCH)
    ledger.opened("d1", when=MARCH - dt.timedelta(days=1))
    ledger.opened("d2", when=MARCH)
    assert ledger.dashboards()["d1"] == {"last_opened": MARCH.isoformat(timespec="seconds")}
    ledger.flush_opens()
    ledger.opened("d1", when=MARCH + dt.timedelta(days=1))
    ledger.flush_opens()
    later = (MARCH + dt.timedelta(days=1)).isoformat(timespec="seconds")
    assert ledger.dashboards() == {
        "d1": {"last_opened": later},
        "d2": {"last_opened": MARCH.isoformat(timespec="seconds")},
    }
    ledger.forget_dashboards(["d1"])
    assert set(ledger.dashboards()) == {"d2"}


def test_the_admin_log_keeps_the_latest_entries(ledger, monkeypatch):
    monkeypatch.setattr(ai, "ADMIN_LOG_SIZE", 3)
    monkeypatch.setattr(sql_store, "ADMIN_LOG_SIZE", 3)
    for n in range(5):
        ledger.record("ada", "delete", [{"id": f"d{n}", "title": "T"}], n=n)
    assert [entry["n"] for entry in ledger.admin_log()] == [2, 3, 4]
    assert ledger.admin_log()[0]["assets"] == [{"id": "d2", "title": "T"}]


def test_a_database_that_fails_does_not_end_the_request(sql_database, caplog):
    ledger = SQLUsageLedger(sql_database)
    sql_database.metadata.drop_all(sql_database.engine)
    with caplog.at_level("ERROR", logger="panel_flowdash.sql_store"):
        ledger.add("openai:luna", 1.0, user="ada")
    assert "Could not record the spend of openai:luna ($1.0 by ada)" in caplog.text
    assert ledger.month("openai:luna") == (0.0, 0)
    assert ledger.people_spent("openai:luna") == {}


def test_while_the_spend_cannot_be_read_a_limited_model_gives_way(sql_database):
    ledger = SQLUsageLedger(sql_database)
    sql_database.metadata.drop_all(sql_database.engine)
    entries = {
        "openai:luna": ModelEntry(id="openai:luna", monthly_limit=50, fallback="openai:mini"),
        "openai:mini": ModelEntry(id="openai:mini"),
        "openai:solo": ModelEntry(id="openai:solo", person_limit=5),
    }
    assert ledger.spent("openai:luna") == float("inf")
    assert ledger.person_spent("openai:luna", "ada") == float("inf")
    assert ledger.person_spent("openai:luna", None) == 0.0
    person = lambda m: ledger.person_spent(m, "ada")
    assert select_model(entries, "openai:luna", ledger.spent, person)[0] == "openai:mini"
    assert select_model(entries, "openai:mini", ledger.spent, person) == ("openai:mini", None)
    assert select_model(entries, "openai:solo", ledger.spent, person)[0] is None


def test_a_budget_decision_reads_only_the_totals_and_the_person(sql_database):
    ledger = SQLUsageLedger(sql_database)
    for n in range(20):
        ledger.add("openai:luna", 1.0, user=f"user{n}")
    ledger.add("openai:mini", 2.0, user="user3")
    rows = []

    def fetched(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            rows.append(statement)

    sa.event.listen(sql_database.engine, "after_cursor_execute", fetched)
    try:
        spend = ledger.snapshot("user3")
        assert spend.spent("openai:luna") == 20.0
        assert spend.person_spent("openai:luna") == 1.0
        assert spend.spent("openai:mini") == 2.0
        assert spend.person_spent("openai:mini") == 2.0
        assert spend.person_spent("openai:other") == 0.0
    finally:
        sa.event.remove(sql_database.engine, "after_cursor_execute", fetched)
    assert len(rows) == 1
    totals, people = ledger._month_spend("user3")
    assert totals == {"openai:luna": 20.0, "openai:mini": 2.0}
    assert people == {"openai:luna": 1.0, "openai:mini": 2.0}


def test_a_run_counts_its_requests_in_one_write(ledger):
    ledger.add("openai:luna", 0.75, user="ada", requests=3)
    assert ledger.month("openai:luna") == (0.75, 3)
    assert ledger.person_spent("openai:luna", "ada") == 0.75


@pytest.mark.parametrize("requests", [-3, True, 1.5, "2"])
def test_a_request_count_must_be_a_non_negative_integer(ledger, requests):
    ledger.add("openai:luna", 0.5, requests=5)
    with pytest.raises(ValueError, match="non-negative integer"):
        ledger.add("openai:luna", 0.25, requests=requests)
    assert ledger.month("openai:luna") == (0.5, 5)


# --------------------------------------------------------------------------
# The audit log
# --------------------------------------------------------------------------


def test_audit_retention_is_opt_in(sql_database):
    trail = SQLAuditTrail(sql_database, max_entries=2)
    for table in ("one", "two", "three"):
        trail.record("data_access", person="ada", table=table)
    assert [entry["table"] for entry in trail.entries()] == ["two", "three"]


def test_the_audit_log_lists_entries_oldest_first(sql_database):
    trail = SQLAuditTrail(sql_database)
    for n in range(5):
        trail.record(
            "data_access",
            person="ada",
            asset={"id": "d1", "title": "T", "kind": "dashboard"},
            table=str(n),
            api_key="sk-secret",
        )
    entries = trail.entries()
    assert [e["table"] for e in entries] == ["0", "1", "2", "3", "4"]
    assert entries[0]["asset"] == "d1" and entries[0]["api_key"] != "sk-secret"
    assert [e["table"] for e in trail.entries(limit=2)] == ["3", "4"]
    # Another process reads what this one wrote.
    assert [e["table"] for e in SQLAuditTrail(sql_database).entries()] == ["0", "1", "2", "3", "4"]
    assert trail.path is None and trail.sink is None
    assert trail.database == str(sql_database)


def test_a_failing_audit_write_does_not_raise(sql_database):
    trail = SQLAuditTrail(sql_database)
    sql_database.metadata.drop_all(sql_database.engine)
    assert trail.record("tool_call", person="ada", tool="x")["tool"] == "x"


# --------------------------------------------------------------------------
# The schema
# --------------------------------------------------------------------------


def test_the_tables_carry_the_prefix_and_the_schema_version(sql_database):
    names = set(sa.inspect(sql_database.engine).get_table_names())
    assert {table.name for table in sql_database.tables.values()} <= names
    assert all(t.name.startswith(sql_database.prefix) for t in sql_database.tables.values())
    schema = sql_database.tables["schema"]
    with sql_database.begin() as conn:
        assert conn.execute(sa.select(schema.c.version)).scalar() == SCHEMA_VERSION


def test_opening_the_database_again_keeps_what_it_holds(sql_database):
    store = SQLAssetStore(sql_database)
    model = store.create_asset("ada", "Sales")
    again = Database(sql_database.url, prefix=sql_database.prefix)
    try:
        assert SQLAssetStore(again)._load_any(model.asset_id).title == "Sales"
    finally:
        again.dispose()


def test_tables_of_a_newer_release_are_refused(sql_database):
    schema = sql_database.tables["schema"]
    with sql_database.begin(write=True) as conn:
        conn.execute(sa.update(schema).values(version=SCHEMA_VERSION + 1))
    with pytest.raises(AssetStoreError, match="newer"):
        Database(sql_database.url, prefix=sql_database.prefix)


def test_the_password_is_not_shown(sql_database, tmp_path):
    db = object.__new__(Database)
    db.url = sa.engine.make_url("postgresql+psycopg://flowdash:hunter2@db.internal/flowdash")
    db.tables = sql_database.tables
    assert "hunter2" not in str(db) and "db.internal" in str(db)
    assert "hunter2" not in repr(SQLAssetStore(db))
    assert "hunter2" not in SQLAuditTrail(db).database
    config = database_config(sql_database.url)
    _, description = _resolve_store(None, tmp_path, None, config)
    password = sql_database.url.password
    assert not password or password not in description


@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
def test_existing_invites_index_is_dropped(monkeypatch, dialect):
    ddl = []
    conn = sa.create_mock_engine(
        f"{dialect}+pymysql://",
        lambda statement, *a, **kw: ddl.append(
            str(statement.compile(dialect=conn.dialect)).strip()
        ),
    )
    db = Database("sqlite://")
    inspector = Mock()
    inspector.get_indexes.return_value = [{"name": "flowdash_invites_pending"}]
    monkeypatch.setattr(sa, "inspect", lambda connection: inspector)
    monkeypatch.setattr(db, "begin", lambda write: nullcontext(conn))
    monkeypatch.setattr(db, "run", lambda check, **kw: None)
    try:
        db.create()
    finally:
        db.engine.dispose()
    inspector.get_indexes.assert_called_once_with("flowdash_invites")
    assert "DROP INDEX flowdash_invites_pending ON flowdash_invites" in ddl


def test_mysql_invites_allow_multiple_consumed_rows():
    from sqlalchemy import create_mock_engine

    ddl = []
    engine = create_mock_engine(
        "mysql+pymysql://",
        lambda statement, *a, **kw: ddl.append(str(statement.compile(dialect=engine.dialect))),
    )
    metadata, _ = sql_store._tables("flowdash_")
    metadata.create_all(engine)
    assert not any("UNIQUE INDEX flowdash_invites_pending" in sql for sql in ddl)


def test_mysql_compares_owners_ids_and_titles_byte_for_byte():
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    _, tables = sql_store._tables("flowdash_")
    for name, columns in {
        "assets": ("asset_id", "user_id", "title"),
        "people": ("user",),
        "spend": ("model_id", "person"),
    }.items():
        ddl = str(CreateTable(tables[name]).compile(dialect=mysql.dialect()))
        for column in columns:
            line = next(row for row in ddl.splitlines() if row.strip().startswith(column))
            assert "COLLATE utf8mb4_bin" in line, line


def test_only_a_unique_key_violation_runs_a_transaction_again():
    import sqlite3

    def error(message):
        return sa.exc.IntegrityError("INSERT", {}, sqlite3.IntegrityError(message))

    assert sql_store._retryable(error("UNIQUE constraint failed: t.id"), unique=True)
    assert not sql_store._retryable(error("UNIQUE constraint failed: t.id"))
    assert not sql_store._retryable(error("NOT NULL constraint failed: t.title"), unique=True)
    assert not sql_store._retryable(error("FOREIGN KEY constraint failed"), unique=True)


def _duplicate_insert(tmp_path, monkeypatch, request):
    db = Database(f"sqlite:///{tmp_path / 'flowdash.db'}")
    request.addfinalizer(db.dispose)
    backoffs = []
    monkeypatch.setattr(Database, "_backoff", staticmethod(backoffs.append))
    people = db.tables["people"]
    db.run(lambda conn: conn.execute(sa.insert(people).values(user="ada", data_json="{}")))
    calls = []

    def work(conn):
        calls.append(None)
        if len(calls) == 1:
            conn.execute(sa.insert(people).values(user="ada", data_json="{}"))
        return len(calls)

    return db, work, calls, backoffs


def test_a_duplicate_key_fails_at_once_unless_the_work_reads_before_it_inserts(
    tmp_path, monkeypatch, request
):
    db, work, calls, backoffs = _duplicate_insert(tmp_path, monkeypatch, request)
    with pytest.raises(sa.exc.IntegrityError):
        db.run(work)
    assert (len(calls), backoffs) == (1, [])

    calls.clear()
    # A read-or-insert that lost the race finds the row when it runs again.
    assert db.run(work, retry_unique=True) == 2
    assert backoffs == [0]


def test_a_database_that_cannot_be_opened_is_reported(tmp_path):
    url = f"sqlite:///{tmp_path / 'missing' / 'x.db'}"
    with pytest.raises(AssetStoreError, match="Could not open the database"):
        Database(url)
    with pytest.raises(AssetStoreError, match="Could not open the database"):
        _resolve_store(None, tmp_path, None, database_config(url))


def test_a_server_connection_times_out(monkeypatch):
    seen = []
    monkeypatch.setattr(Database, "create", lambda self: None)
    monkeypatch.setattr(
        sql_store.sa, "create_engine", lambda url, **options: seen.append(options) or object()
    )
    Database("postgresql+psycopg://u:p@h/db")
    Database("postgresql+psycopg://u:p@h/db?connect_timeout=30")
    Database("mysql+pymysql://u:p@h/db", engine_options={"connect_args": {"connect_timeout": 3}})
    assert seen[0]["connect_args"] == {"connect_timeout": sql_store.CONNECT_TIMEOUT}
    assert "connect_timeout" not in seen[1].get("connect_args", {})
    assert seen[2]["connect_args"] == {"connect_timeout": 3}


@pytest.mark.parametrize("change", ["rename", "share", "transfer"])
def test_save_checks_metadata_even_when_the_revision_is_unchanged(sql_database, change):
    store = SQLAssetStore(sql_database)
    model = store.create_asset("ada", "Sales")
    model._expected_metadata = model._metadata()
    if change == "rename":
        store.rename_asset("ada", model.asset_id, "New sales")
    elif change == "share":
        store.set_permission(model.asset_id, Permission.from_spec(allow_users=["bob"]))
    else:
        store.set_owner(model.asset_id, "bob")
    updated = store.get_asset(model.asset_id)
    assert updated.revision == model.revision
    with pytest.raises(AssetConflictError):
        store.save_asset(model)
    assert store.get_asset(model.asset_id) == updated


def test_a_save_based_on_an_old_revision_is_refused(sql_database):
    first, second = SQLAssetStore(sql_database), SQLAssetStore(sql_database)
    model = first.create_asset("ada", "Sales")
    stale = second._load_any(model.asset_id)
    model.title = "Sales 2"
    first.save_asset(model)
    stale.title = "Mine"
    with pytest.raises(AssetConflictError):
        second.save_asset(stale)
    assert first._load_any(model.asset_id).title == "Sales 2"


# --------------------------------------------------------------------------
# Several processes sharing the database
# --------------------------------------------------------------------------

PROCESSES = 4
SHARED_CHAT = "shared-chat"
_run = partial(run_workers, count=PROCESSES, timeout=180)


def _store_work(tmp_path: Path, index: int, url: str, prefix: str, rounds: int) -> None:
    store = SQLAssetStore(Database(url, prefix=prefix))
    user = f"user{index}"
    for n in range(rounds):
        model = store.create_asset(user, f"Dashboard {n}")
        model.items.append(AssetItem(instance_id=f"n{n}", component_id="text"))
        store.save_asset(model)
        store.append_history(model.asset_id, {"round": n, "process": index})
        assert store.rename_asset(user, model.asset_id, f"Renamed {n}")
        if n % 3 == 0:
            assert store.delete_asset(user, model.asset_id)
        while True:
            chat = store._load_any(SHARED_CHAT)
            chat.turns.append(
                AssetTurn(id=f"{index}-{n}", actor="user", at="2026-12-06T00:00:00Z", question="q")
            )
            try:
                store.save_asset(chat)
            except AssetConflictError:
                continue
            store.append_history(SHARED_CHAT, {"turn": f"{index}-{n}"})
            break
    store.close()


def test_processes_sharing_the_asset_store_lose_no_writes(sql_database, tmp_path):
    rounds = 10
    store = SQLAssetStore(sql_database)
    chat = store.create_asset("owner", "Shared", kind=CHAT_KIND)
    chat.asset_id = SHARED_CHAT
    store.save_asset(chat)
    start = chat.revision

    _run(
        _store_work,
        tmp_path,
        sql_database.url.render_as_string(hide_password=False),
        sql_database.prefix,
        rounds,
    )

    for index in range(PROCESSES):
        kept = store.list_assets(f"user{index}")
        assert sorted(m.title for m in kept) == sorted(
            f"Renamed {n}" for n in range(rounds) if n % 3
        )
        assert all(len(m.items) == 1 for m in kept)
        for model in kept:
            assert [r["process"] for r in store.load_history(model.asset_id)] == [index]
    chat = store._load_any(SHARED_CHAT)
    expected = {f"{i}-{n}" for i in range(PROCESSES) for n in range(rounds)}
    assert sorted(turn.id for turn in chat.turns) == sorted(expected)
    assert chat.revision == start + PROCESSES * rounds
    assert len(store.load_history(SHARED_CHAT)) == PROCESSES * rounds


def _spend(tmp_path: Path, index: int, url: str, prefix: str, requests: int) -> None:
    ledger = SQLUsageLedger(Database(url, prefix=prefix))
    for _ in range(requests):
        ledger.add("openai:luna", 0.25, user=f"user{index % 2}")


def test_processes_sharing_the_ledger_add_up_exactly(sql_database, tmp_path):
    requests = 30
    _run(
        _spend,
        tmp_path,
        sql_database.url.render_as_string(hide_password=False),
        sql_database.prefix,
        requests,
    )
    ledger = SQLUsageLedger(sql_database)
    usd, count = ledger.month("openai:luna")
    assert count == PROCESSES * requests
    assert usd == PROCESSES * requests * 0.25
    assert ledger.people_spent("openai:luna") == {"user0": usd / 2, "user1": usd / 2}


LIMIT = 10.0
COST = 0.5


def _spend_under_limit(tmp_path: Path, index: int, url: str, prefix: str) -> None:
    """Make requests as the agent session does: pick a model under its limit, then count the cost."""
    ledger = SQLUsageLedger(Database(url, prefix=prefix))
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


def test_a_monthly_limit_holds_across_processes(sql_database, tmp_path):
    _run(
        _spend_under_limit,
        tmp_path,
        sql_database.url.render_as_string(hide_password=False),
        sql_database.prefix,
    )
    ledger = SQLUsageLedger(sql_database)
    usd, _count = ledger.month("openai:luna")
    # Each process checks the limit before its request and counts the cost
    # after it, so at most one request per other process can be in flight
    # when the limit is reached, and none starts after.
    assert LIMIT <= usd <= LIMIT + (PROCESSES - 1) * COST
    assert ledger.month("openai:mini")[1] == PROCESSES * 5


def _audit(tmp_path: Path, index: int, url: str, prefix: str, entries: int) -> None:
    trail = SQLAuditTrail(Database(url, prefix=prefix))
    for n in range(entries):
        trail.record("tool_call", person=f"user{index}", n=n, padding="x" * 3000)


def test_processes_sharing_the_audit_log_keep_every_entry(sql_database, tmp_path):
    entries = 30
    _run(
        _audit,
        tmp_path,
        sql_database.url.render_as_string(hide_password=False),
        sql_database.prefix,
        entries,
    )
    records = SQLAuditTrail(sql_database).entries()
    assert len(records) == PROCESSES * entries
    for index in range(PROCESSES):
        assert [r["n"] for r in records if r["person"] == f"user{index}"] == list(range(entries))


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


def _project(text: str):
    return parse_project(text, "flowdash.yaml", lazy=True)


def test_the_url_comes_from_code_then_the_environment_then_the_project_file(tmp_path):
    project = parse_project(
        "database:\n  url: sqlite:///file.db\n  prefix: fd_\n",
        tmp_path / "flowdash.yaml",
        lazy=True,
    )
    directory = tmp_path.resolve()
    env = {DATABASE_ENV: "sqlite:///env.db"}
    config = database_config("sqlite:///code.db", project, env)
    assert config.url == f"sqlite:///{directory / 'code.db'}"
    assert database_config(None, project, env).url == "sqlite:///env.db"
    config = database_config(None, project, {})
    assert (config.url, config.prefix) == (f"sqlite:///{directory / 'file.db'}", "fd_")
    assert database_config(None, None, {}) is None
    assert database_config(None, _project("general: {}\n"), {}) is None


def test_the_project_files_url_reads_the_password_from_the_environment():
    project = _project("database:\n  url: postgresql://fd:${DB_PASSWORD}@db/fd\n")
    config = database_config(None, project, {"DB_PASSWORD": "pw"})
    assert config.url == "postgresql://fd:pw@db/fd"
    assert project.raw("database")["url"].endswith("${DB_PASSWORD}@db/fd")
    with pytest.raises(ValueError, match="DB_PASSWORD"):
        database_config(None, project, {})


def test_a_database_prefix_that_skipped_the_file_check_is_still_refused():
    project = SimpleNamespace(
        path=None, get=lambda name: {"url": "sqlite:///x.db", "prefix": "fd; DROP"}
    )
    with pytest.raises(ValueError):
        database_config(None, project, {})


@pytest.mark.parametrize(
    "text",
    [
        "database: [1]\n",
        "database:\n  host: db\n",
        "database:\n  url: 3\n",
        'database:\n  url: sqlite:///x.db\n  prefix: "fd; DROP TABLE users; --"\n',
        "database:\n  url: sqlite:///x.db\n  prefix: 1fd_\n",
    ],
)
def test_a_malformed_database_section_is_reported(text):
    with pytest.raises(ProjectError):
        database_config(None, _project(text), {})


def test_the_app_keeps_assets_ledger_and_audit_log_in_the_database(tmp_path, cwd):
    url = f"sqlite:///{tmp_path / 'app.db'}"
    app = FlowDashApp(registry={}, database_url=url)
    assert isinstance(app.store, SQLAssetStore)
    assert isinstance(app._usage_ledger(), SQLUsageLedger)
    assert isinstance(app._audit_trail(), SQLAuditTrail)
    app._audit("data_access", source="wh", table="t")
    assert [e["table"] for e in app._audit_trail().entries()] == ["t"]
    other = FlowDashApp(registry={}, database_url=url)
    assert other.store is app.store
    assert list(cwd.iterdir()) == []


def test_a_store_given_in_code_keeps_the_assets(tmp_path, cwd):
    store = MemoryAssetStore()
    app = FlowDashApp(registry={}, store=store, database_url=f"sqlite:///{tmp_path / 'a.db'}")
    assert app.store is store
    assert isinstance(app._usage_ledger(), SQLUsageLedger)


def test_the_app_reads_the_database_from_the_project_file(tmp_path, cwd, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    monkeypatch.setenv("FD_TEST_DB", str(tmp_path / "file.db"))
    (project_dir / "flowdash.yaml").write_text(
        "database:\n  url: sqlite:///${FD_TEST_DB}\n  prefix: proj_\n"
    )
    app = FlowDashApp(registry={}, project_dir=str(project_dir))
    assert isinstance(app.store, SQLAssetStore)
    assert app.store.db.prefix == "proj_"
    assert (tmp_path / "file.db").is_file()


def test_serve_uses_the_configured_database(tmp_path):
    config = database_config(f"sqlite:///{tmp_path / 'serve.db'}")
    store, description = _resolve_store(None, tmp_path, None, config)
    assert isinstance(store, SQLAssetStore)
    assert "serve.db" in description
    assert not (tmp_path / "assets.db").exists()
    with pytest.raises(SystemExit):
        _resolve_store(None, tmp_path, str(tmp_path / "other.db"), config)


# --------------------------------------------------------------------------
# flowdash store migrate
# --------------------------------------------------------------------------


def _sqlite_project(directory: Path) -> tuple[str, str]:
    store = AssetStore(directory / "assets.db")
    dashboard = store.create_asset("ada", "Sales")
    dashboard.items.append(AssetItem(instance_id="n1", component_id="text"))
    store.save_asset(dashboard)
    store.append_history(dashboard.asset_id, {"version": 1})
    store.append_history(dashboard.asset_id, {"version": 2})
    store.update_comments(dashboard.asset_id, lambda _: {"viewers_comment": True})
    chat = store.create_asset("bob", "Question", kind=CHAT_KIND)
    store.close()
    ledger = UsageLedger(directory / ".flowdash" / "usage.json")
    ledger.add("openai:luna", 1.5, user="ada")
    ledger.see("ada", ["analysts"])
    ledger.opened(dashboard.asset_id, when=MARCH)
    ledger.flush_opens()
    ledger.record("ada", "delete", [{"id": "old", "title": "Old"}])
    trail = AuditTrail(directory / ".flowdash" / "audit.jsonl")
    trail.record("tool_call", person="ada", tool="run_sql")
    trail.record("model_call", person="bob", model="openai:luna")
    return dashboard.asset_id, chat.asset_id


def test_migrate_copies_a_project_into_the_database(sql_database, tmp_path, capsys):
    dashboard_id, chat_id = _sqlite_project(tmp_path)
    url = sql_database.url.render_as_string(hide_password=False)
    args = ["store", "migrate", str(tmp_path), "--to", url, "--prefix", sql_database.prefix]
    main(args)

    store = SQLAssetStore(sql_database)
    copied = store._load_any(dashboard_id)
    original = AssetStore(tmp_path / "assets.db")._load_any(dashboard_id)
    assert copied.to_dict() == original.to_dict()
    assert copied.updated_at == original.updated_at
    assert store._load_any(chat_id).kind == CHAT_KIND
    assert store.load_history(dashboard_id) == [{"version": 1}, {"version": 2}]
    assert store.load_comments(dashboard_id) == {"viewers_comment": True}
    # Saving the copy continues from its revision.
    copied.title = "Sales 2"
    store.save_asset(copied)
    assert copied.revision == original.revision + 1

    ledger = SQLUsageLedger(sql_database)
    assert ledger.month("openai:luna") == (1.5, 1)
    assert ledger.people_spent("openai:luna") == {"ada": 1.5}
    assert ledger.people()["ada"]["groups"] == ["analysts"]
    assert ledger.dashboards()[dashboard_id]["last_opened"] == MARCH.isoformat(timespec="seconds")
    assert [e["action"] for e in ledger.admin_log()] == ["delete"]
    audit = SQLAuditTrail(sql_database).entries()
    assert [(e["kind"], e["person"]) for e in audit] == [
        ("tool_call", "ada"),
        ("model_call", "bob"),
    ]
    assert "Copied 2 assets with 2 history records." in capsys.readouterr().out

    # Run again, it copies nothing twice.
    main(args)
    out = capsys.readouterr().out
    assert "2 were there already" in out
    assert "usage ledger has entries already" in out
    assert "audit log has entries already" in out
    assert ledger.month("openai:luna") == (1.5, 1)
    assert len(SQLAuditTrail(sql_database).entries()) == 2


def test_migrate_copies_a_json_folder(sql_database, tmp_path):
    from panel_flowdash.json_store import JSONFolderAssetStore

    folder = JSONFolderAssetStore(tmp_path / "dashboards")
    model = folder.create_asset("ada", "Sales")
    url = sql_database.url.render_as_string(hide_password=False)
    main(
        [
            "store",
            "migrate",
            str(tmp_path),
            "--to",
            url,
            "--prefix",
            sql_database.prefix,
            "--json-folder",
            str(tmp_path / "dashboards"),
        ]
    )
    assert SQLAssetStore(sql_database)._load_any(model.asset_id).title == "Sales"


def test_migrate_leaves_out_an_asset_a_newer_release_saved(sql_database, tmp_path, capsys):
    from panel_flowdash.json_store import JSONFolderAssetStore

    folder = JSONFolderAssetStore(tmp_path / "dashboards")
    newer = folder.create_asset("ada", "Newer")
    current = folder.create_asset("ada", "Current")
    path = tmp_path / "dashboards" / f"{newer.asset_id}.json"
    fields = json.loads(path.read_text())
    path.write_text(json.dumps({**fields, "version": MODEL_VERSION + 2, "added_later": True}))
    url = sql_database.url.render_as_string(hide_password=False)
    args = ["store", "migrate", str(tmp_path), "--to", url, "--prefix", sql_database.prefix]
    with pytest.raises(SystemExit) as exc:
        main([*args, "--json-folder", str(tmp_path / "dashboards")])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert f"Left out {newer.asset_id}" in captured.out
    assert "newer FlowDash" in captured.err
    store = SQLAssetStore(sql_database)
    assert store._load_any(newer.asset_id) is None
    assert store.load_history(newer.asset_id) == []
    assert store._load_any(current.asset_id).title == "Current"


def test_importing_a_newer_model_is_refused(sql_database):
    store = SQLAssetStore(sql_database)
    model = AssetModel(asset_id="d1", user_id="ada", title="Newer", version=MODEL_VERSION + 2)
    with pytest.raises(AssetStoreError, match="newer FlowDash"):
        store.import_asset(model, [{"version": 1}])
    assert store._load_any("d1") is None
    assert store.load_history("d1") == []


def test_migrate_skips_a_newer_asset_the_database_holds_and_refuses_an_absent_one(
    sql_database, tmp_path, capsys
):
    from panel_flowdash.json_store import JSONFolderAssetStore

    folder = JSONFolderAssetStore(tmp_path / "dashboards")
    held = folder.create_asset("ada", "Held")
    absent = folder.create_asset("ada", "Absent")
    for asset in (held, absent):
        path = tmp_path / "dashboards" / f"{asset.asset_id}.json"
        fields = json.loads(path.read_text())
        path.write_text(json.dumps({**fields, "version": MODEL_VERSION + 2}))
    store = SQLAssetStore(sql_database)
    existing = AssetModel(asset_id=held.asset_id, user_id="ada", title="Existing")
    assert store.import_asset(existing, [{"version": 1}]) is True
    newer = folder.load_asset("ada", held.asset_id)
    assert store.import_asset(newer, []) is False
    with pytest.raises(AssetStoreError, match="newer FlowDash"):
        store.import_asset(folder.load_asset("ada", absent.asset_id), [])
    assert store._load_any(absent.asset_id) is None

    counts = migrate(folder, sql_database)
    assert (counts["skipped"], counts["refused"], counts["assets"]) == (1, 1, 0)
    kept = SQLAssetStore(sql_database)
    assert kept._load_any(held.asset_id).title == "Existing"
    assert kept.load_history(held.asset_id) == [{"version": 1}]
    assert kept._load_any(absent.asset_id) is None


def test_migrate_needs_a_database(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["store", "migrate", str(tmp_path)])
    assert "--to" in capsys.readouterr().err


def test_migrate_reads_the_database_from_the_environment(tmp_path, monkeypatch):
    url = sql_test_url(tmp_path)
    if not url.startswith("sqlite"):
        pytest.skip("Uses the default prefix, so only on a database of its own.")
    _sqlite_project(tmp_path)
    monkeypatch.setenv(DATABASE_ENV, url)
    main(["store", "migrate", str(tmp_path)])
    db = sql_store.database(url)
    assert len(SQLAssetStore(db).all_assets()) == 2
    assert json.loads(json.dumps(SQLUsageLedger(db).month("openai:luna"))) == [1.5, 1]
