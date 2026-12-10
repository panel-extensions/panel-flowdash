"""The asset store, usage ledger and audit log in one database, through SQLAlchemy.

A deployment spread over several hosts can't share ``assets.db``,
``usage.json`` or ``audit.jsonl``: SQLite and the file locks only work on one
machine. Pointing FlowDash at a database URL (see
:mod:`panel_flowdash.database`) keeps all three in that database instead,
e.g. PostgreSQL, MySQL or SQLite, with the same semantics as the files:

- a save checks the asset's revision and writes in one transaction, so two
  sessions never silently overwrite each other;
- spend is added in the database (``usd = usd + cost``), so every process
  and host counts every request and a monthly limit holds;
- an audit entry is one row, so entries are never torn.

Needs the ``sql`` extra (SQLAlchemy) and the database's driver, e.g.
``psycopg`` for ``postgresql+psycopg://`` URLs.

The tables are created when missing, named with a prefix (``flowdash_`` by
default) so they can share a database with other applications, and a
``<prefix>schema`` row records their version.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import math
import os
import random
import threading
import time
import typing as t
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError

from panel_flowdash.ai import ADMIN_LOG_SIZE, UsageLedger, month_key
from panel_flowdash.asset_store import (
    BUSY_TIMEOUT,
    DASHBOARD_KIND,
    MALFORMED_ERRORS,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
    _enable_wal,
    check_revision,
)
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import Identity, Permission

logger = logging.getLogger(__name__)

#: The version of the tables this release writes, kept in the ``<prefix>schema`` table.
SCHEMA_VERSION = 1

#: The prefix of the tables' names unless one is given.
DEFAULT_PREFIX = "flowdash_"

# How often a transaction that lost a race (a concurrent insert of the same
# key, a deadlock or a serialization failure) is run again.
_ATTEMPTS = 20

#: Seconds to wait for a PostgreSQL or MySQL server to accept a connection,
#: unless the URL's ``?connect_timeout=`` or ``engine_options`` give another.
CONNECT_TIMEOUT = 10

_LONG_TEXT = sa.Text().with_variant(mysql.LONGTEXT(), "mysql", "mariadb")
# MySQL and MariaDB compare text case- and accent-insensitively by default,
# so "ada" would match "Ada"'s assets: keys and titles compare as bytes there.
_KEY = sa.String(191).with_variant(mysql.VARCHAR(191, collation="utf8mb4_bin"), "mysql", "mariadb")
_TITLE = sa.Text().with_variant(mysql.TEXT(collation="utf8mb4_bin"), "mysql", "mariadb")
_TIME = sa.DateTime(timezone=True).with_variant(mysql.DATETIME(fsp=6), "mysql", "mariadb")
_SEQ = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _utc(value: t.Any) -> dt.datetime | None:
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, dt.datetime):
        return None
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def _tables(prefix: str) -> tuple[sa.MetaData, dict[str, sa.Table]]:
    metadata = sa.MetaData()
    tables = {
        "schema": sa.Table(
            f"{prefix}schema",
            metadata,
            sa.Column("name", _KEY, primary_key=True),
            sa.Column("version", sa.Integer, nullable=False),
        ),
        "assets": sa.Table(
            f"{prefix}assets",
            metadata,
            sa.Column("asset_id", _KEY, primary_key=True),
            sa.Column("user_id", _KEY, nullable=False, index=True),
            sa.Column("title", _TITLE, nullable=False),
            sa.Column("kind", sa.String(32), nullable=False, default=DASHBOARD_KIND),
            sa.Column("revision", sa.Integer, nullable=False, default=0),
            # The model as `AssetModel.to_dict` writes it, as the JSON folder store does.
            sa.Column("model_json", _LONG_TEXT, nullable=False),
            # Changed without a save, so kept apart from the model.
            sa.Column("permission_json", sa.Text, nullable=False),
            sa.Column("created_at", _TIME, nullable=False),
            sa.Column("updated_at", _TIME, nullable=False),
        ),
        "history": sa.Table(
            f"{prefix}asset_history",
            metadata,
            sa.Column("seq", _SEQ, primary_key=True, autoincrement=True),
            sa.Column("asset_id", _KEY, nullable=False, index=True),
            sa.Column("record_json", _LONG_TEXT, nullable=False),
        ),
        "spend": sa.Table(
            f"{prefix}usage_spend",
            metadata,
            sa.Column("month", sa.String(7), primary_key=True),
            sa.Column("model_id", _KEY, primary_key=True),
            # Empty for the model's total, else the person the row counts.
            sa.Column("person", _KEY, primary_key=True),
            sa.Column("usd", sa.Double, nullable=False, default=0.0),
            sa.Column("requests", sa.Integer, nullable=False, default=0),
        ),
        "people": sa.Table(
            f"{prefix}usage_people",
            metadata,
            sa.Column("user", _KEY, primary_key=True),
            sa.Column("data_json", sa.Text, nullable=False),
        ),
        "opened": sa.Table(
            f"{prefix}usage_assets",
            metadata,
            sa.Column("asset_id", _KEY, primary_key=True),
            sa.Column("last_opened", sa.String(40), nullable=False),
        ),
        "admin_log": sa.Table(
            f"{prefix}admin_log",
            metadata,
            sa.Column("seq", _SEQ, primary_key=True, autoincrement=True),
            sa.Column("entry_json", _LONG_TEXT, nullable=False),
        ),
        "audit": sa.Table(
            f"{prefix}audit_log",
            metadata,
            sa.Column("seq", _SEQ, primary_key=True, autoincrement=True),
            sa.Column("time", sa.String(40), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("person", _KEY),
            sa.Column("entry_json", _LONG_TEXT, nullable=False),
        ),
        "oauth_connections": sa.Table(
            f"{prefix}oauth_connections",
            metadata,
            sa.Column("conn_key", _KEY, primary_key=True),
            sa.Column("server_id", _KEY, nullable=False),
            sa.Column("user_id", _KEY, nullable=False, index=True),
            sa.Column("issuer", sa.Text, nullable=False),
            sa.Column("client_id", sa.Text, nullable=False),
            sa.Column("token_endpoint", sa.Text, nullable=False),
            sa.Column("revocation_endpoint", sa.Text),
            sa.Column("resource", sa.Text),
            sa.Column("scopes", sa.Text, nullable=False, default=""),
            sa.Column("remote_principal", sa.Text),
            sa.Column("remote_display_name", sa.Text),
            sa.Column("access_token_enc", _LONG_TEXT),
            sa.Column("access_expires_at", _TIME),
            sa.Column("refresh_token_enc", _LONG_TEXT),
            sa.Column("authorized_at", _TIME, nullable=False),
            sa.Column("grant_expires_at", _TIME),
            sa.Column("generation", sa.Integer, nullable=False, default=1),
            sa.Column("status", sa.String(32), nullable=False, default="active"),
            sa.Column("signed_in", sa.Boolean, nullable=False, default=False),
            sa.Column("refresh_lease_owner", _KEY),
            sa.Column("refresh_lease_until", _TIME),
            sa.Column("updated_at", _TIME, nullable=False),
        ),
        "oauth_states": sa.Table(
            f"{prefix}oauth_states",
            metadata,
            sa.Column("state_hash", _KEY, primary_key=True),
            sa.Column("user_id", _KEY, nullable=False),
            sa.Column("server_id", _KEY, nullable=False),
            sa.Column("mode", sa.String(16), nullable=False),
            sa.Column("scopes", sa.Text, nullable=False, default=""),
            sa.Column("code_verifier_enc", _LONG_TEXT, nullable=False),
            sa.Column("redirect_uri", sa.Text, nullable=False),
            sa.Column("expected_issuer", sa.Text, nullable=False),
            sa.Column("iss_required", sa.Boolean, nullable=False, default=False),
            sa.Column("client_id", sa.Text, nullable=False),
            sa.Column("token_endpoint", sa.Text, nullable=False),
            sa.Column("revocation_endpoint", sa.Text),
            sa.Column("resource", sa.Text),
            sa.Column("return_to", sa.Text, nullable=False),
            sa.Column("nonce_cookie_hash", _KEY, nullable=False),
            sa.Column("whoami_url", sa.Text),
            sa.Column("grant_lifetime_days", sa.Double),
            sa.Column("signed_in", sa.Boolean, nullable=False, default=False),
            sa.Column("expires_at", _TIME, nullable=False),
        ),
    }
    return metadata, tables


def _unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    if getattr(orig, "sqlstate", None) == "23505" or getattr(orig, "pgcode", None) == "23505":
        return True
    args = getattr(orig, "args", ())
    if args and args[0] == 1062:
        return True
    return "UNIQUE constraint failed" in str(orig)


def _retryable(exc: BaseException) -> bool:
    """Whether *exc* means the transaction lost a race and running it again may succeed."""
    if isinstance(exc, IntegrityError):
        # A concurrent insert of the same key; other violations would fail again.
        return _unique_violation(exc)
    if not isinstance(exc, DBAPIError):
        return False
    orig = exc.orig
    # PostgreSQL's serialization failure and deadlock.
    if getattr(orig, "sqlstate", None) in ("40001", "40P01") or getattr(orig, "pgcode", None) in (
        "40001",
        "40P01",
    ):
        return True
    # MySQL's deadlock and lock wait timeout.
    args = getattr(orig, "args", ())
    if args and args[0] in (1205, 1213):
        return True
    message = str(orig)
    return "database is locked" in message or "deadlock" in message.lower()


class Database:
    """A database holding FlowDash's tables, shared by its asset store, ledger and audit log.

    *url* is a SQLAlchemy URL, e.g. ``postgresql+psycopg://user:pw@host/db``
    or ``sqlite:///path/flowdash.db``; *prefix* starts every table's name.
    *engine_options* are passed on to ``sqlalchemy.create_engine``. The
    tables are created when missing.

    Use :func:`database` to share one per URL in a process.
    """

    def __init__(
        self,
        url: str | URL,
        *,
        prefix: str = DEFAULT_PREFIX,
        engine_options: Mapping[str, t.Any] | None = None,
    ):
        self.url = make_url(url)
        self.prefix = prefix
        self.metadata, self.tables = _tables(prefix)
        self._pid = os.getpid()
        try:
            self.engine = self._create_engine(dict(engine_options or {}))
        except SQLAlchemyError as exc:
            raise AssetStoreError(f"Could not open the database {self}: {exc}") from exc
        try:
            self.create()
        except SQLAlchemyError as exc:
            self.engine.dispose()
            reason = getattr(exc, "orig", None) or exc
            raise AssetStoreError(f"Could not open the database {self}: {reason}") from exc
        except BaseException:
            self.engine.dispose()
            raise

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    def __str__(self) -> str:  # noqa: D105
        return self.url.render_as_string(hide_password=True)

    def _create_engine(self, options: dict[str, t.Any]) -> Engine:
        options.setdefault("pool_pre_ping", True)
        backend = self.url.get_backend_name()
        if backend != "sqlite":
            if (
                backend in ("postgresql", "mysql", "mariadb")
                and "connect_timeout" not in self.url.query
            ):
                # Store calls run on the server's thread: an unreachable host
                # must not stall every session for the OS's connect timeout.
                connect_args = options.setdefault("connect_args", {})
                connect_args.setdefault("connect_timeout", CONNECT_TIMEOUT)
            return sa.create_engine(self.url, **options)
        connect_args = options.setdefault("connect_args", {})
        connect_args.setdefault("timeout", BUSY_TIMEOUT)
        connect_args.setdefault("check_same_thread", False)
        engine = sa.create_engine(self.url, **options)
        path = self.url.database or ":memory:"

        @sa.event.listens_for(engine, "connect")
        def connect(dbapi_connection, _record):
            # SQLAlchemy starts the transactions below, not the driver.
            dbapi_connection.isolation_level = None
            _enable_wal(dbapi_connection, path)
            dbapi_connection.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT * 1000)}")

        @sa.event.listens_for(engine, "begin")
        def begin(conn):
            # A write takes the database's write lock before it reads, so the
            # revision or history it reads cannot change before it commits.
            write = conn.get_execution_options().get("flowdash_write")
            conn.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

        return engine

    def create(self) -> None:
        """Create the tables that are missing and check the schema version."""
        # A database that can't be reached fails once, not once per attempt below.
        with self.engine.connect():
            pass
        for attempt in range(_ATTEMPTS):
            try:
                with self.begin(write=True) as conn:
                    self.metadata.create_all(conn, checkfirst=True)
                break
            except SQLAlchemyError:
                # Another process creating the same tables at the same moment.
                if attempt == _ATTEMPTS - 1:
                    raise
                self._backoff(attempt)
        schema = self.tables["schema"]

        def check(conn: Connection) -> None:
            row = conn.execute(
                sa.select(schema.c.version).where(schema.c.name == "tables")
            ).first()
            if row is None:
                conn.execute(sa.insert(schema).values(name="tables", version=SCHEMA_VERSION))
            elif row.version > SCHEMA_VERSION:
                raise AssetStoreError(
                    f"The database {self} holds FlowDash tables of version {row.version}, "
                    f"newer than this release reads ({SCHEMA_VERSION}). Upgrade panel-flowdash."
                )

        self.run(check)

    def dispose(self) -> None:
        """Close the pooled connections; the next use opens new ones."""
        self.engine.dispose()

    @contextmanager
    def begin(self, write: bool = False) -> Iterator[Connection]:
        """Yield a connection in a transaction that commits when the block ends."""
        pid = os.getpid()
        if pid != self._pid:
            # A forked child must not use the parent's pooled connections.
            self.engine.dispose(close=False)
            self._pid = pid
        with self.engine.connect() as conn:
            if write:
                conn.execution_options(flowdash_write=True)
            with conn.begin():
                yield conn

    def run(self, work: Callable[[Connection], t.Any], write: bool = True) -> t.Any:
        """Return what *work* returns, run in one transaction, again if it lost a race."""
        for attempt in range(_ATTEMPTS):
            try:
                with self.begin(write=write) as conn:
                    return work(conn)
            except DBAPIError as exc:
                if attempt == _ATTEMPTS - 1 or not _retryable(exc):
                    raise
            self._backoff(attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(attempt: int) -> None:
        time.sleep(min(0.002 * 2**attempt, 0.2) * (1 + random.random()))

    def lock(self, table: sa.Table, *where: t.Any) -> sa.Select:
        """Select the rows of *table* matching *where*, locking them until the transaction ends.

        SQLite has no row locks, but a write transaction there holds the
        whole database already.
        """
        query = sa.select(table).where(*where)
        return query if self.dialect == "sqlite" else query.with_for_update()


_DATABASES: dict[tuple[str, str, int], Database] = {}
_DATABASES_LOCK = threading.Lock()


def database(url: str | URL, prefix: str = DEFAULT_PREFIX) -> Database:
    """Return this process's `Database` for *url*, made the first time it is asked for."""
    key = (make_url(url).render_as_string(hide_password=False), prefix, os.getpid())
    with _DATABASES_LOCK:
        if key not in _DATABASES:
            _DATABASES[key] = Database(url, prefix=prefix)
        return _DATABASES[key]


def _as_database(db: Database | str | URL, prefix: str) -> Database:
    return db if isinstance(db, Database) else database(db, prefix)


class SQLAssetStore(BaseAssetStore):
    """An asset store in a database, through SQLAlchemy.

    *db* is a `Database` or its URL. Each asset is one row holding the model
    as `AssetModel.to_dict` writes it, so the stored format is the JSON
    folder store's; its owner, title, kind, permission and revision are
    columns of their own.
    """

    def __init__(self, db: Database | str | URL, *, prefix: str = DEFAULT_PREFIX):
        self.db = _as_database(db, prefix)
        self._assets = self.db.tables["assets"]
        self._history = self.db.tables["history"]
        self._warned: set[tuple[t.Any, ...]] = set()

    def __repr__(self) -> str:  # noqa: D105
        return f"{type(self).__name__}({str(self.db)!r})"

    def close(self) -> None:
        """Close the database's pooled connections."""
        self.db.dispose()

    # -- reading -----------------------------------------------------------

    def _select(self, *where: t.Any) -> list[AssetModel]:
        query = sa.select(self._assets).where(*where).order_by(self._assets.c.updated_at.desc())
        with self.db.begin() as conn:
            rows = conn.execute(query).all()
        return [model for model in map(self._decode, rows) if model is not None]

    def _decode(self, row: t.Any) -> AssetModel | None:
        """Decode one row, or log (once per revision) and return None if it is malformed."""
        try:
            data = json.loads(row.model_json)
            data.update(
                asset_id=row.asset_id,
                user_id=row.user_id,
                title=row.title,
                kind=row.kind,
                revision=row.revision,
                permission=json.loads(row.permission_json),
            )
            model = AssetModel.from_dict(data)
        except MALFORMED_ERRORS as exc:
            key = (row.asset_id, row.revision)
            if key not in self._warned:
                self._warned.add(key)
                logger.warning("Skipping malformed asset row %r (%r)", row.asset_id, exc)
            return None
        model.updated_at = _utc(row.updated_at)
        return model

    def _load_any(self, asset_id: str) -> AssetModel | None:
        found = self._select(self._assets.c.asset_id == asset_id)
        return found[0] if found else None

    def _all_assets(self) -> list[AssetModel]:
        return self._select()

    def all_assets(self, kind: str | None = None) -> list[AssetModel]:
        if kind is None:
            return self._all_assets()
        return self._select(self._assets.c.kind == kind)

    def list_assets(self, user_id: str, kind: str | None = DASHBOARD_KIND) -> list[AssetModel]:
        where = [self._assets.c.user_id == user_id]
        if kind is not None:
            where.append(self._assets.c.kind == kind)
        return self._select(*where)

    def load_asset(self, user_id: str, asset_id: str) -> AssetModel | None:
        found = self._select(
            self._assets.c.asset_id == asset_id, self._assets.c.user_id == user_id
        )
        return found[0] if found else None

    def title_exists(
        self,
        user_id: str,
        title: str,
        exclude_id: str | None = None,
        kind: str = DASHBOARD_KIND,
    ) -> bool:
        c = self._assets.c
        query = sa.select(c.asset_id).where(c.user_id == user_id, c.title == title, c.kind == kind)
        if exclude_id:
            query = query.where(c.asset_id != exclude_id)
        with self.db.begin() as conn:
            return conn.execute(query.limit(1)).first() is not None

    def find_by_id_or_title(
        self, ref: str, identity: Identity | None = None, *, default_allow: bool = True
    ) -> AssetModel | None:
        model = self._load_any(ref)
        if model is not None:
            return model
        titled = self._select(self._assets.c.title == ref, self._assets.c.kind == DASHBOARD_KIND)
        return self._pick_titled(titled, identity, default_allow)

    # -- writing -----------------------------------------------------------

    def save_asset(self, dashboard: AssetModel) -> None:
        c = self._assets.c
        data = dashboard.to_dict()
        values = {
            "user_id": dashboard.user_id,
            "title": dashboard.title,
            "kind": dashboard.kind,
            "permission_json": json.dumps(data.pop("permission")),
        }

        def save(conn: Connection) -> int:
            row = conn.execute(
                self.db.lock(self._assets, c.asset_id == dashboard.asset_id)
            ).first()
            revision = check_revision(dashboard, None if row is None else row.revision)
            model_json = json.dumps({**data, "revision": revision})
            now = _now()
            if row is None:
                conn.execute(
                    sa.insert(self._assets).values(
                        asset_id=dashboard.asset_id,
                        revision=revision,
                        model_json=model_json,
                        created_at=now,
                        updated_at=now,
                        **values,
                    )
                )
            else:
                # The owner only changes through `set_owner`.
                conn.execute(
                    sa.update(self._assets)
                    .where(c.asset_id == dashboard.asset_id)
                    .values(
                        title=values["title"],
                        kind=values["kind"],
                        permission_json=values["permission_json"],
                        revision=revision,
                        model_json=model_json,
                        updated_at=now,
                    )
                )
            return revision

        dashboard.revision = self.db.run(save)

    def _update(self, values: dict[str, t.Any], *where: t.Any) -> bool:
        def update(conn: Connection) -> bool:
            return (
                conn.execute(sa.update(self._assets).where(*where).values(**values)).rowcount > 0
            )

        return self.db.run(update)

    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        c = self._assets.c
        return self._update(
            {"title": new_title, "updated_at": _now()},
            c.asset_id == asset_id,
            c.user_id == user_id,
        )

    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        return self._update(
            {"permission_json": json.dumps(permission.to_dict()), "updated_at": _now()},
            self._assets.c.asset_id == asset_id,
        )

    def set_owner(self, asset_id: str, owner: str) -> bool:
        return self._update({"user_id": owner}, self._assets.c.asset_id == asset_id)

    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        c = self._assets.c

        def delete(conn: Connection) -> bool:
            deleted = conn.execute(
                sa.delete(self._assets).where(c.asset_id == asset_id, c.user_id == user_id)
            ).rowcount
            if deleted:
                conn.execute(sa.delete(self._history).where(self._history.c.asset_id == asset_id))
            return deleted > 0

        return self.db.run(delete)

    # -- history -----------------------------------------------------------

    def _read_history(self, conn: Connection, asset_id: str) -> list[dict[str, t.Any]]:
        h = self._history.c
        rows = conn.execute(
            sa.select(h.record_json).where(h.asset_id == asset_id).order_by(h.seq)
        ).all()
        records = []
        for row in rows:
            try:
                record = json.loads(row.record_json)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records

    def _write_history(
        self, conn: Connection, asset_id: str, records: list[dict[str, t.Any]]
    ) -> None:
        conn.execute(sa.delete(self._history).where(self._history.c.asset_id == asset_id))
        if records:
            conn.execute(
                sa.insert(self._history),
                [{"asset_id": asset_id, "record_json": json.dumps(r)} for r in records],
            )

    def _lock_asset(self, conn: Connection, asset_id: str) -> bool:
        """Lock the asset's row, so its history changes one transaction at a time."""
        query = self.db.lock(self._assets, self._assets.c.asset_id == asset_id)
        return conn.execute(query.with_only_columns(self._assets.c.asset_id)).first() is not None

    def load_history(self, asset_id: str) -> list[dict[str, t.Any]]:
        with self.db.begin() as conn:
            return self._read_history(conn, asset_id)

    def append_history(self, asset_id: str, record: dict[str, t.Any]) -> None:
        def append(conn: Connection) -> None:
            if self._lock_asset(conn, asset_id):
                conn.execute(
                    sa.insert(self._history).values(
                        asset_id=asset_id, record_json=json.dumps(record)
                    )
                )

        self.db.run(append)

    def replace_history(self, asset_id: str, records: list[dict[str, t.Any]]) -> None:
        def replace(conn: Connection) -> None:
            self._lock_asset(conn, asset_id)
            self._write_history(conn, asset_id, records)

        self.db.run(replace)

    def delete_history(self, asset_id: str) -> None:
        def delete(conn: Connection) -> None:
            conn.execute(sa.delete(self._history).where(self._history.c.asset_id == asset_id))

        self.db.run(delete)

    def rewrite_history(self, asset_id, rewrite):
        # Most loads drop nothing, so they read without taking a lock.
        records = self.load_history(asset_id)
        kept = rewrite(records)
        if kept is records:
            return kept

        def change(conn: Connection) -> list[dict[str, t.Any]]:
            self._lock_asset(conn, asset_id)
            records = self._read_history(conn, asset_id)
            kept = rewrite(records)
            if kept is not records:
                self._write_history(conn, asset_id, kept)
            return kept

        return self.db.run(change)

    # -- copying -----------------------------------------------------------

    def import_asset(
        self,
        model: AssetModel,
        history: t.Sequence[dict[str, t.Any]] = (),
    ) -> bool:
        """Add *model* with its *history* as it is, keeping its revision; False if its id is taken.

        `flowdash store migrate` copies another store's assets with it.
        """
        data = model.to_dict()
        permission = data.pop("permission")
        when = model.updated_at or _now()

        def add(conn: Connection) -> bool:
            if self._lock_asset(conn, model.asset_id):
                return False
            conn.execute(
                sa.insert(self._assets).values(
                    asset_id=model.asset_id,
                    user_id=model.user_id,
                    title=model.title,
                    kind=model.kind,
                    revision=model.revision or 0,
                    model_json=json.dumps(data),
                    permission_json=json.dumps(permission),
                    created_at=when,
                    updated_at=when,
                )
            )
            if history:
                self._write_history(conn, model.asset_id, list(history))
            return True

        return self.db.run(add)


class SQLUsageLedger(UsageLedger):
    """The usage ledger in a database: spend, visits, dashboard opens and the admin log.

    Spend is added in the database, one transaction per request, so the
    totals of every process and host add up and a monthly limit holds for
    all of them.
    """

    def __init__(self, db: Database | str | URL, *, prefix: str = DEFAULT_PREFIX):
        super().__init__(None)
        self.db = _as_database(db, prefix)
        self._t = self.db.tables

    def __repr__(self) -> str:  # noqa: D105
        return f"{type(self).__name__}({str(self.db)!r})"

    def _safely(
        self,
        what: str,
        work: Callable[[Connection], t.Any],
        default: t.Any = None,
        level: int = logging.WARNING,
    ):
        try:
            return self.db.run(work)
        except SQLAlchemyError as exc:
            logger.log(level, "Could not %s: %s", what, exc)
            return default

    def _read(self, work: Callable[[Connection], t.Any], default: t.Any) -> t.Any:
        try:
            with self.db.begin() as conn:
                return work(conn)
        except SQLAlchemyError as exc:
            logger.warning("Could not read the usage ledger in %s: %s", self.db, exc)
            return default

    def add(
        self,
        model_id: str,
        cost: float | None,
        when: dt.datetime | None = None,
        user: str | None = None,
    ) -> None:
        spend = self._t["spend"]
        c = spend.c
        month = month_key(when)
        amount = round(cost or 0.0, 6)

        def add(conn: Connection) -> None:
            for person in ("", user) if user else ("",):
                key = (c.month == month, c.model_id == model_id, c.person == person)
                updated = conn.execute(
                    sa.update(spend)
                    .where(*key)
                    .values(usd=c.usd + amount, requests=c.requests + 1)
                ).rowcount
                if not updated:
                    # A concurrent first request of the month inserts too; the
                    # loser's transaction is run again and then updates.
                    conn.execute(
                        sa.insert(spend).values(
                            month=month, model_id=model_id, person=person, usd=amount, requests=1
                        )
                    )

        self._safely(
            f"record the spend of {model_id} (${amount}{f' by {user}' if user else ''})",
            add,
            level=logging.ERROR,
        )

    def _rows(self, model_id: str, when: dt.datetime | None) -> list[t.Any] | None:
        """Return the month's spend rows of *model_id*, or None if the database can't be read."""
        c = self._t["spend"].c
        query = sa.select(c.person, c.usd, c.requests).where(
            c.month == month_key(when), c.model_id == model_id
        )
        return self._read(lambda conn: conn.execute(query).all(), None)

    @staticmethod
    def _total(rows: list[t.Any]) -> tuple[float, int]:
        for row in rows:
            if row.person == "":
                return round(float(row.usd), 6), int(row.requests)
        return 0.0, 0

    def month(self, model_id: str, when: dt.datetime | None = None) -> tuple[float, int]:
        return self._total(self._rows(model_id, when) or [])

    def people_spent(self, model_id: str, when: dt.datetime | None = None) -> dict[str, float]:
        return {
            row.person: round(float(row.usd), 6)
            for row in self._rows(model_id, when) or []
            if row.person
        }

    # The limits read the spend through these two. While the database can't
    # be read the spend is unknown, so a model with a limit counts as over it
    # (and gives way to its fallback) rather than spending without one.

    def spent(self, model_id: str) -> float:
        rows = self._rows(model_id, None)
        return math.inf if rows is None else self._total(rows)[0]

    def person_spent(self, model_id: str, user: str | None) -> float:
        if not user:
            return 0.0
        rows = self._rows(model_id, None)
        if rows is None:
            return math.inf
        return next((round(float(r.usd), 6) for r in rows if r.person == user), 0.0)

    def _change_person(self, user: str, change: Callable[[dict[str, t.Any]], None]):
        people = self._t["people"]

        def update(conn: Connection) -> None:
            row = conn.execute(self.db.lock(people, people.c.user == user)).first()
            try:
                person = json.loads(row.data_json) if row is not None else {}
            except ValueError:
                person = {}
            if not isinstance(person, dict):
                person = {}
            change(person)
            if row is None:
                conn.execute(sa.insert(people).values(user=user, data_json=json.dumps(person)))
            else:
                conn.execute(
                    sa.update(people)
                    .where(people.c.user == user)
                    .values(data_json=json.dumps(person))
                )

        return update

    def see(
        self, user: str, groups: t.Iterable[str] = (), when: dt.datetime | None = None
    ) -> None:
        stamp = (when or _now()).isoformat(timespec="seconds")
        groups = sorted(groups)

        def change(person: dict[str, t.Any]) -> None:
            person.update(last_seen=stamp, groups=groups)

        self._safely("record a visit", self._change_person(user, change))

    def set_preference(self, user: str, key: str, value: t.Any) -> None:
        def change(person: dict[str, t.Any]) -> None:
            preferences = person.get("preferences")
            if not isinstance(preferences, dict):
                preferences = person["preferences"] = {}
            preferences[key] = value

        self._safely(f"remember a choice of {user}", self._change_person(user, change))

    def people(self) -> dict[str, dict[str, t.Any]]:
        people = self._t["people"]
        rows = self._read(lambda conn: conn.execute(sa.select(people)).all(), [])
        result = {}
        for row in rows:
            try:
                person = json.loads(row.data_json)
            except ValueError:
                continue
            if isinstance(person, dict):
                result[row.user] = person
        return result

    def flush_opens(self) -> None:
        with self._opens_lock:
            opens, self._opens = self._opens, {}
            self._opens_flushed = time.monotonic()
        if not opens:
            return
        opened = self._t["opened"]
        c = opened.c

        def flush(conn: Connection) -> None:
            for asset_id, stamp in opens.items():
                row = conn.execute(self.db.lock(opened, c.asset_id == asset_id)).first()
                if row is None:
                    conn.execute(sa.insert(opened).values(asset_id=asset_id, last_opened=stamp))
                elif stamp > row.last_opened:
                    conn.execute(
                        sa.update(opened).where(c.asset_id == asset_id).values(last_opened=stamp)
                    )

        self._safely("record which dashboards were opened", flush)

    def dashboards(self) -> dict[str, dict[str, t.Any]]:
        opened = self._t["opened"]
        rows = self._read(lambda conn: conn.execute(sa.select(opened)).all(), [])
        result = {row.asset_id: {"last_opened": row.last_opened} for row in rows}
        with self._opens_lock:
            pending = dict(self._opens)
        for asset_id, stamp in pending.items():
            previous = (result.get(asset_id) or {}).get("last_opened")
            if not isinstance(previous, str) or stamp > previous:
                result[asset_id] = {"last_opened": stamp}
        return result

    def forget_dashboards(self, asset_ids: t.Iterable[str]) -> None:
        ids = set(asset_ids)
        with self._opens_lock:
            for asset_id in ids:
                self._opens.pop(asset_id, None)
        if not ids:
            return
        opened = self._t["opened"]

        def forget(conn: Connection) -> None:
            conn.execute(sa.delete(opened).where(opened.c.asset_id.in_(ids)))

        self._safely("update the record of opened dashboards", forget)

    def record(
        self,
        user: str,
        action: str,
        dashboards: t.Sequence[t.Mapping[str, str]] = (),
        when: dt.datetime | None = None,
        **details: t.Any,
    ) -> dict[str, t.Any]:
        entry = {
            "when": (when or _now()).isoformat(timespec="seconds"),
            "user": user,
            "action": action,
            "assets": [dict(d) for d in dashboards],
            **details,
        }
        logger.info(
            "Admin %s: %s %s", user, action, ", ".join(d.get("id", "") for d in dashboards)
        )
        log = self._t["admin_log"]

        def append(conn: Connection) -> None:
            conn.execute(sa.insert(log).values(entry_json=json.dumps(entry, default=str)))
            oldest = conn.execute(
                sa.select(log.c.seq).order_by(log.c.seq.desc()).offset(ADMIN_LOG_SIZE - 1).limit(1)
            ).scalar()
            if oldest is not None:
                conn.execute(sa.delete(log).where(log.c.seq < oldest))

        self._safely("write the admin log", append)
        return entry

    def admin_log(self) -> list[dict[str, t.Any]]:
        log = self._t["admin_log"]
        rows = self._read(
            lambda conn: conn.execute(sa.select(log.c.entry_json).order_by(log.c.seq)).all(), []
        )
        entries = []
        for row in rows:
            try:
                entry = json.loads(row.entry_json)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    def import_usage(self, data: Mapping[str, t.Any]) -> None:
        """Add a ``usage.json`` file's spend, visits, opens and admin log, as `flowdash store migrate` does."""
        spend, people, opened, log = (
            self._t[name] for name in ("spend", "people", "opened", "admin_log")
        )
        rows = []
        for month, models in (data.get("spend") or {}).items():
            for model_id, spent in (models or {}).items():
                if not isinstance(spent, dict):
                    continue
                rows.append(
                    {
                        "month": month,
                        "model_id": model_id,
                        "person": "",
                        "usd": float(spent.get("usd", 0.0)),
                        "requests": int(spent.get("requests", 0)),
                    }
                )
                for person, usd in (spent.get("people") or {}).items():
                    if person:
                        rows.append(
                            {
                                "month": month,
                                "model_id": model_id,
                                "person": person,
                                "usd": float(usd),
                                "requests": 0,
                            }
                        )
        visitors = [
            {"user": user, "data_json": json.dumps(person)}
            for user, person in (data.get("people") or {}).items()
            if isinstance(person, dict)
        ]
        opens = [
            {"asset_id": asset_id, "last_opened": info["last_opened"]}
            for asset_id, info in (data.get("assets") or data.get("dashboards") or {}).items()
            if isinstance(info, dict) and isinstance(info.get("last_opened"), str)
        ]
        entries = [
            {"entry_json": json.dumps(entry, default=str)}
            for entry in (data.get("admin_log") or [])
            if isinstance(entry, dict)
        ]

        def add(conn: Connection) -> None:
            for table, values in (
                (spend, rows),
                (people, visitors),
                (opened, opens),
                (log, entries),
            ):
                if values:
                    conn.execute(sa.insert(table), values)

        self.db.run(add)


class SQLAuditTrail(AuditTrail):
    """The audit log in a database: one row per entry, newest last."""

    def __init__(self, db: Database | str | URL, *, prefix: str = DEFAULT_PREFIX):
        super().__init__(None)
        self.db = _as_database(db, prefix)
        self._table = self.db.tables["audit"]

    def __repr__(self) -> str:  # noqa: D105
        return f"{type(self).__name__}({str(self.db)!r})"

    @property
    def database(self) -> str:
        """The database the log is kept in, its password hidden."""
        return str(self.db)

    def _row(self, entry: Mapping[str, t.Any]) -> dict[str, t.Any]:
        return {
            "time": str(entry.get("time") or ""),
            "kind": str(entry.get("kind") or ""),
            "person": entry.get("person"),
            "entry_json": json.dumps(entry, default=str),
        }

    def _write(self, entry: dict[str, t.Any]):
        try:
            self.db.run(lambda conn: conn.execute(sa.insert(self._table).values(self._row(entry))))
        except Exception:
            # Logging must never end an agent run or a query.
            logger.exception("Could not write an audit entry")

    def entries(self, limit: int | None = None) -> list[dict[str, t.Any]]:
        c = self._table.c
        query = sa.select(c.entry_json).order_by(c.seq.desc())
        if limit:
            query = query.limit(limit)
        try:
            with self.db.begin() as conn:
                rows = conn.execute(query).all()
        except SQLAlchemyError as exc:
            logger.warning("Could not read the audit log in %s: %s", self.db, exc)
            return []
        entries = []
        for row in reversed(rows):
            try:
                entries.append(json.loads(row.entry_json))
            except ValueError:
                logger.warning("Skipping an audit entry in %s that is not JSON", self.db)
        return entries

    def import_entries(self, entries: t.Iterable[Mapping[str, t.Any]]) -> int:
        """Add *entries* as they are, oldest first, and return how many."""
        rows = [self._row(entry) for entry in entries]
        if rows:
            self.db.run(lambda conn: conn.execute(sa.insert(self._table), rows))
        return len(rows)


class SQLOAuthStore:
    """OAuth 2.1 token and state store backed by SQLAlchemy with atomic DB refresh leases."""

    def __init__(
        self,
        db: Database | str | URL,
        *,
        prefix: str = DEFAULT_PREFIX,
        lease_seconds: float = 15.0,
    ):
        self.db = _as_database(db, prefix)
        self._conns = self.db.tables["oauth_connections"]
        self._states = self.db.tables["oauth_states"]
        self.lease_seconds = float(lease_seconds)
        self._scope = f"sql:{self.db}:{self.db.prefix}"

    def __repr__(self) -> str:  # noqa: D105
        return f"{type(self).__name__}({str(self.db)!r})"

    @staticmethod
    def _row_to_conn(row):
        from panel_flowdash.oauth import StoredOAuthConnection

        return StoredOAuthConnection(
            conn_key=row.conn_key,
            server_id=row.server_id,
            user_id=row.user_id,
            issuer=row.issuer,
            client_id=row.client_id,
            token_endpoint=row.token_endpoint,
            revocation_endpoint=row.revocation_endpoint,
            resource=row.resource,
            scopes=tuple(s for s in (row.scopes or "").split(" ") if s),
            remote_principal=row.remote_principal,
            remote_display_name=row.remote_display_name,
            access_token_enc=row.access_token_enc,
            access_expires_at=_utc(row.access_expires_at),
            refresh_token_enc=row.refresh_token_enc,
            authorized_at=_utc(row.authorized_at) or _now(),
            grant_expires_at=_utc(row.grant_expires_at),
            generation=int(row.generation),
            status=row.status,
            signed_in=bool(row.signed_in),
            updated_at=_utc(row.updated_at) or _now(),
        )

    @staticmethod
    def _row_to_state(row):
        from panel_flowdash.oauth import StoredOAuthState

        return StoredOAuthState(
            state_hash=row.state_hash,
            user_id=row.user_id,
            server_id=row.server_id,
            mode=row.mode,
            scopes=tuple(s for s in (row.scopes or "").split(" ") if s),
            code_verifier_enc=row.code_verifier_enc,
            redirect_uri=row.redirect_uri,
            expected_issuer=row.expected_issuer,
            iss_required=bool(row.iss_required),
            client_id=row.client_id,
            token_endpoint=row.token_endpoint,
            revocation_endpoint=row.revocation_endpoint,
            resource=row.resource,
            return_to=row.return_to,
            nonce_cookie_hash=row.nonce_cookie_hash,
            whoami_url=row.whoami_url,
            grant_lifetime_days=(
                float(row.grant_lifetime_days) if row.grant_lifetime_days is not None else None
            ),
            signed_in=bool(row.signed_in),
            expires_at=_utc(row.expires_at) or _now(),
        )

    def save_state(self, state) -> None:
        values = {
            "state_hash": state.state_hash,
            "user_id": state.user_id,
            "server_id": state.server_id,
            "mode": state.mode,
            "scopes": " ".join(state.scopes),
            "code_verifier_enc": state.code_verifier_enc,
            "redirect_uri": state.redirect_uri,
            "expected_issuer": state.expected_issuer,
            "iss_required": bool(state.iss_required),
            "client_id": state.client_id,
            "token_endpoint": state.token_endpoint,
            "revocation_endpoint": state.revocation_endpoint,
            "resource": state.resource,
            "return_to": state.return_to,
            "nonce_cookie_hash": state.nonce_cookie_hash,
            "whoami_url": state.whoami_url,
            "grant_lifetime_days": state.grant_lifetime_days,
            "signed_in": bool(state.signed_in),
            "expires_at": state.expires_at,
        }

        def op(conn: Connection):
            conn.execute(
                sa.delete(self._states).where(self._states.c.state_hash == state.state_hash)
            )
            conn.execute(sa.insert(self._states).values(values))

        self.db.run(op)

    def consume_state(self, state_hash: str):
        def op(conn: Connection):
            row = conn.execute(
                sa.select(self._states).where(self._states.c.state_hash == state_hash)
            ).first()
            if row is not None:
                conn.execute(
                    sa.delete(self._states).where(self._states.c.state_hash == state_hash)
                )
            return row

        row = self.db.run(op)
        return self._row_to_state(row) if row is not None else None

    def purge_expired_states(self, now: dt.datetime | None = None) -> int:
        cutoff = _now() if now is None else now

        def op(conn: Connection):
            res = conn.execute(sa.delete(self._states).where(self._states.c.expires_at <= cutoff))
            return int(res.rowcount or 0)

        return int(self.db.run(op))

    def save_connection(self, record) -> None:
        values = {
            "conn_key": record.conn_key,
            "server_id": record.server_id,
            "user_id": record.user_id,
            "issuer": record.issuer,
            "client_id": record.client_id,
            "token_endpoint": record.token_endpoint,
            "revocation_endpoint": record.revocation_endpoint,
            "resource": record.resource,
            "scopes": " ".join(record.scopes),
            "remote_principal": record.remote_principal,
            "remote_display_name": record.remote_display_name,
            "access_token_enc": record.access_token_enc,
            "access_expires_at": record.access_expires_at,
            "refresh_token_enc": record.refresh_token_enc,
            "authorized_at": record.authorized_at,
            "grant_expires_at": record.grant_expires_at,
            "generation": record.generation,
            "status": record.status,
            "signed_in": bool(record.signed_in),
            "refresh_lease_owner": None,
            "refresh_lease_until": None,
            "updated_at": record.updated_at,
        }

        def op(conn: Connection):
            c = self._conns.c
            updated = conn.execute(
                sa.update(self._conns)
                .where(c.conn_key == record.conn_key)
                .values({k: v for k, v in values.items() if k != "conn_key"})
            )
            if not updated.rowcount:
                conn.execute(sa.insert(self._conns).values(values))

        self.db.run(op)

    def get_connection(self, conn_key: str):
        with self.db.begin() as conn:
            row = conn.execute(
                sa.select(self._conns).where(self._conns.c.conn_key == conn_key)
            ).first()
            return self._row_to_conn(row) if row is not None else None

    def list_connections(self, user_id: str):
        with self.db.begin() as conn:
            rows = conn.execute(
                sa.select(self._conns).where(self._conns.c.user_id == user_id)
            ).all()
            return [self._row_to_conn(r) for r in rows]

    def update_tokens(
        self,
        conn_key: str,
        *,
        access_token_enc: str,
        access_expires_at: dt.datetime,
        refresh_token_enc: str | None,
        generation: int,
        updated_at: dt.datetime,
    ) -> None:
        c = self._conns.c

        def op(conn: Connection):
            conn.execute(
                sa.update(self._conns)
                .where(c.conn_key == conn_key)
                .values(
                    access_token_enc=access_token_enc,
                    access_expires_at=access_expires_at,
                    refresh_token_enc=refresh_token_enc,
                    generation=generation,
                    status="active",
                    updated_at=updated_at,
                )
            )

        self.db.run(op)

    def mark_status(
        self,
        conn_key: str,
        status: t.Literal["active", "revoked", "expired"],
        *,
        clear_tokens: bool = False,
        updated_at: dt.datetime | None = None,
    ) -> None:
        when = _now() if updated_at is None else updated_at
        values: dict[str, t.Any] = {"status": status, "updated_at": when}
        if clear_tokens:
            values["access_token_enc"] = None
            values["refresh_token_enc"] = None
        c = self._conns.c
        self.db.run(
            lambda conn: conn.execute(
                sa.update(self._conns).where(c.conn_key == conn_key).values(values)
            )
        )

    def delete_connection(self, conn_key: str) -> bool:
        c = self._conns.c

        def op(conn: Connection):
            res = conn.execute(sa.delete(self._conns).where(c.conn_key == conn_key))
            return bool(res.rowcount)

        return bool(self.db.run(op))

    def _try_acquire_lease(self, conn_key: str, owner: str) -> bool:
        now = _now()
        until = now + dt.timedelta(seconds=self.lease_seconds)
        c = self._conns.c

        def op(conn: Connection):
            exists = conn.execute(sa.select(c.conn_key).where(c.conn_key == conn_key)).first()
            if exists is None:
                return True
            res = conn.execute(
                sa.update(self._conns)
                .where(
                    c.conn_key == conn_key,
                    sa.or_(
                        c.refresh_lease_until.is_(None),
                        c.refresh_lease_until < now,
                        c.refresh_lease_owner == owner,
                    ),
                )
                .values(refresh_lease_owner=owner, refresh_lease_until=until)
            )
            return bool(res.rowcount)

        return bool(self.db.run(op))

    def _release_lease(self, conn_key: str, owner: str) -> None:
        c = self._conns.c

        def op(conn: Connection):
            conn.execute(
                sa.update(self._conns)
                .where(c.conn_key == conn_key, c.refresh_lease_owner == owner)
                .values(refresh_lease_owner=None, refresh_lease_until=None)
            )

        self.db.run(op)

    @contextlib.asynccontextmanager
    async def refresh_lock(self, conn_key: str) -> AsyncIterator[None]:
        from panel_flowdash.oauth import (
            _acquire_thread_lock_async,
            _async_lock_for,
            _thread_lock_for,
        )

        async with _async_lock_for(self._scope, conn_key):
            tlock = _thread_lock_for(self._scope, conn_key)
            owner = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"
            async with _acquire_thread_lock_async(tlock):
                guard = threading.Lock()
                aborted = False
                held = False

                def _try_acquire_guarded() -> bool:
                    nonlocal held
                    with guard:
                        if aborted:
                            return False
                    ok = self._try_acquire_lease(conn_key, owner)
                    if not ok:
                        return False
                    with guard:
                        if aborted:
                            try:
                                self._release_lease(conn_key, owner)
                            except Exception:
                                logger.debug(
                                    "Ignoring error releasing cancelled OAuth lease for %r",
                                    conn_key,
                                )
                            return False
                        held = True
                    return True

                deadline = time.monotonic() + max(self.lease_seconds * 2.0, 20.0)
                try:
                    while True:
                        if await asyncio.to_thread(_try_acquire_guarded):
                            break
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out waiting for OAuth refresh lease on {conn_key!r}."
                            )
                        await asyncio.sleep(0.05)
                except BaseException:
                    need_release = False
                    with guard:
                        aborted = True
                        if held:
                            need_release = True
                            held = False
                    if need_release:
                        try:
                            self._release_lease(conn_key, owner)
                        except Exception:
                            logger.debug(
                                "Ignoring error releasing cancelled OAuth lease for %r", conn_key
                            )
                    raise
                try:
                    yield
                finally:
                    try:
                        await asyncio.shield(
                            asyncio.to_thread(self._release_lease, conn_key, owner)
                        )
                    except asyncio.CancelledError:
                        try:
                            self._release_lease(conn_key, owner)
                        except Exception:
                            logger.debug("Ignoring error releasing OAuth lease for %r", conn_key)
                    except Exception:
                        logger.debug("Ignoring error releasing OAuth lease for %r", conn_key)


def _empty(db: Database, *names: str) -> bool:
    with db.begin() as conn:
        return all(
            conn.execute(sa.select(sa.func.count()).select_from(db.tables[name])).scalar() == 0
            for name in names
        )


def migrate(
    source: BaseAssetStore | None,
    db: Database,
    *,
    usage: str | os.PathLike | None = None,
    audit: str | os.PathLike | None = None,
    echo: Callable[[str], t.Any] = lambda _message: None,
) -> dict[str, int]:
    """Copy the assets of *source*, a ``usage.json`` and an ``audit.jsonl`` into *db*.

    Assets whose id *db* holds already are left as they are, so running it
    again copies only what is new. The usage ledger and the audit log are
    copied only into empty tables, so they are never counted twice. Returns
    how many assets, history records and audit entries were copied.
    """
    counts = {"assets": 0, "skipped": 0, "history": 0, "audit": 0}
    if source is not None:
        target = SQLAssetStore(db)
        for model in source.all_assets(None):
            history = source.load_history(model.asset_id)
            if target.import_asset(model, history):
                counts["assets"] += 1
                counts["history"] += len(history)
            else:
                counts["skipped"] += 1
        echo(
            f"Copied {counts['assets']} assets with {counts['history']} history records"
            + (f"; {counts['skipped']} were there already." if counts["skipped"] else ".")
        )
    if usage is not None and Path(usage).is_file():
        if _empty(db, "spend", "people", "opened", "admin_log"):
            data = UsageLedger(usage)._locked_read()
            SQLUsageLedger(db).import_usage(data)
            echo(f"Copied the usage ledger {usage}.")
        else:
            echo(f"Left out {usage}: the database's usage ledger has entries already.")
    if audit is not None and Path(audit).is_file():
        if _empty(db, "audit"):
            counts["audit"] = SQLAuditTrail(db).import_entries(AuditTrail(audit).entries())
            echo(f"Copied {counts['audit']} audit entries from {audit}.")
        else:
            echo(f"Left out {audit}: the database's audit log has entries already.")
    return counts


__all__ = [
    "DEFAULT_PREFIX",
    "SCHEMA_VERSION",
    "Database",
    "SQLAssetStore",
    "SQLAuditTrail",
    "SQLOAuthStore",
    "SQLUsageLedger",
    "database",
    "migrate",
]
