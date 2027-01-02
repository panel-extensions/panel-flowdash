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

import datetime as dt
import json
import logging
import os
import random
import threading
import time
import typing as t
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import URL, Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError

from panel_flowdash.ai import ADMIN_LOG_SIZE, UsageLedger, check_cost, check_requests, month_key
from panel_flowdash.asset_store import (
    BUSY_TIMEOUT,
    DASHBOARD_KIND,
    MALFORMED_ERRORS,
    STAMP_COLUMNS,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
    NewerModelError,
    _decode_comments,
    _enable_wal,
    _ModelCache,
    check_model_version,
    check_revision,
    decode_model,
)
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import Identity, Permission

logger = logging.getLogger(__name__)

#: The version of the tables this release writes, kept in the ``<prefix>schema`` table.
SCHEMA_VERSION = 1

#: The prefix of the tables' names unless one is given.
DEFAULT_PREFIX = "flowdash_"

# How often a transaction that lost a race (a deadlock, a serialization failure
# or, for `Database.run(retry_unique=True)`, a concurrent insert of the same
# key) is run again.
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
        "comments": sa.Table(
            f"{prefix}asset_comments",
            metadata,
            sa.Column("asset_id", _KEY, primary_key=True),
            sa.Column("document_json", _LONG_TEXT, nullable=False),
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
        # OAuth connections to MCP servers, their pending authorizations and
        # refresh leases, keyed by kind, server and user (see panel_flowdash.oauth).
        "oauth": sa.Table(
            f"{prefix}oauth",
            metadata,
            sa.Column("kind", sa.String(16), primary_key=True),
            sa.Column("server", _KEY, primary_key=True),
            sa.Column("user", _KEY, primary_key=True),
            sa.Column("data_json", _LONG_TEXT, nullable=False),
            sa.Column("expires_at", _TIME),
        ),
        # The user directory (see panel_flowdash.users). People are global; their
        # memberships, invites and the access settings are per workspace, "default"
        # while a server serves one project.
        "users": sa.Table(
            f"{prefix}users",
            metadata,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("email", _KEY, nullable=False, unique=True),
            sa.Column("name", sa.Text),
            sa.Column("provider", sa.String(64)),
            sa.Column("subject", _KEY),
            # The user name the app knows them by (owner of their assets, key in
            # the project file's permissions); their email for most providers.
            sa.Column("login", _KEY),
            sa.Column("created_at", _TIME, nullable=False),
            sa.Column("last_seen_at", _TIME),
            sa.Column("disabled_at", _TIME),
        ),
        "memberships": sa.Table(
            f"{prefix}memberships",
            metadata,
            sa.Column("user_id", sa.String(36), primary_key=True),
            sa.Column("workspace", _KEY, primary_key=True),
            sa.Column("role", sa.String(16), nullable=False),
            sa.Column("groups_json", sa.Text, nullable=False),
            sa.Column("invited_by", _KEY),
            sa.Column("created_at", _TIME, nullable=False),
            sa.Column("revoked_at", _TIME),
            sa.Column("revoked_by", _KEY),
            # Dropped from Admin's list; the revocation stays in force.
            sa.Column("removed_at", _TIME),
        ),
        "invites": sa.Table(
            f"{prefix}invites",
            metadata,
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("email", _KEY, nullable=False, index=True),
            sa.Column("workspace", _KEY, nullable=False),
            sa.Column("role", sa.String(16), nullable=False),
            sa.Column("groups_json", sa.Text, nullable=False),
            sa.Column("note", sa.Text),
            sa.Column("invited_by", _KEY),
            sa.Column("created_at", _TIME, nullable=False),
            sa.Column("consumed_at", _TIME),
            sa.Column("consumed_by", sa.String(36)),
        ),
        # One row per refused account and day, so every process logs a refusal once.
        "refusals": sa.Table(
            f"{prefix}refusals",
            metadata,
            sa.Column("workspace", _KEY, primary_key=True),
            sa.Column("account", _KEY, primary_key=True),
            sa.Column("day", sa.String(10), primary_key=True),
        ),
        "access": sa.Table(
            f"{prefix}access",
            metadata,
            sa.Column("workspace", _KEY, primary_key=True),
            sa.Column("data_json", sa.Text, nullable=False),
            sa.Column("updated_by", _KEY),
            sa.Column("updated_at", _TIME, nullable=False),
        ),
        # The workspaces one server serves (see panel_flowdash.workspaces): those of
        # workspaces.yaml, whose settings the file decides, and those made in the app.
        "workspaces": sa.Table(
            f"{prefix}workspaces",
            metadata,
            sa.Column("key", _KEY, primary_key=True),
            sa.Column("title", sa.Text, nullable=False),
            sa.Column("description", sa.Text),
            sa.Column("source", sa.String(16), nullable=False),
            sa.Column("settings_json", sa.Text, nullable=False),
            sa.Column("created_by", _KEY),
            sa.Column("created_at", _TIME, nullable=False),
            sa.Column("archived_at", _TIME),
        ),
        # Server-wide roles granted in the app; FLOWDASH_ADMINS are never rows.
        "server_roles": sa.Table(
            f"{prefix}server_roles",
            metadata,
            sa.Column("user_id", sa.String(36), primary_key=True),
            sa.Column("role", sa.String(16), primary_key=True),
            sa.Column("granted_by", _KEY),
            sa.Column("granted_at", _TIME, nullable=False),
        ),
    }
    invites = tables["invites"]
    # At most one pending invite per address and workspace, also across hosts.
    sa.Index(
        f"{prefix}invites_pending",
        invites.c.email,
        invites.c.workspace,
        unique=True,
        postgresql_where=invites.c.consumed_at.is_(None),
        sqlite_where=invites.c.consumed_at.is_(None),
    ).ddl_if(dialect=("sqlite", "postgresql"))
    return metadata, tables


def _unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    if getattr(orig, "sqlstate", None) == "23505" or getattr(orig, "pgcode", None) == "23505":
        return True
    args = getattr(orig, "args", ())
    if args and args[0] == 1062:
        return True
    return "UNIQUE constraint failed" in str(orig)


def _retryable(exc: BaseException, unique: bool = False) -> bool:
    """Whether *exc* means the transaction lost a race and running it again may succeed.

    A unique violation only counts with *unique*: it is a concurrent insert
    of the same key only where the work reads before it inserts.
    """
    if isinstance(exc, IntegrityError):
        # Other violations would fail again.
        return unique and _unique_violation(exc)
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
                    if conn.dialect.name in ("mysql", "mariadb"):
                        invites = self.tables["invites"]
                        indexes = {
                            idx["name"] for idx in sa.inspect(conn).get_indexes(invites.name)
                        }
                        for index in invites.indexes:
                            if (
                                index.name == f"{self.prefix}invites_pending"
                                and index.name in indexes
                            ):
                                # Index.drop() would also honor the create-time dialect filter.
                                conn.execute(sa.schema.DropIndex(index))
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

        self.run(check, retry_unique=True)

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

    def run(
        self,
        work: Callable[[Connection], t.Any],
        write: bool = True,
        *,
        retry_unique: bool = False,
    ) -> t.Any:
        """Return what *work* returns, run in one transaction, again if it lost a race.

        Pass *retry_unique* when *work* inserts a row only after reading that
        it is missing: a concurrent transaction may insert the same key in
        between, and running *work* again then finds it. Without it a unique
        violation is a conflict that would happen again, and raises at once.
        """
        for attempt in range(_ATTEMPTS):
            try:
                with self.begin(write=write) as conn:
                    return work(conn)
            except DBAPIError as exc:
                if attempt == _ATTEMPTS - 1 or not _retryable(exc, retry_unique):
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


def _stored_version(model_json: str) -> t.Any:
    try:
        fields = json.loads(model_json)
    except ValueError:
        return None
    return fields.get("version") if isinstance(fields, dict) else None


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
        self._comments = self.db.tables["comments"]
        self._warned: set[tuple[t.Any, ...]] = set()
        self._models = _ModelCache()

    def __repr__(self) -> str:  # noqa: D105
        return f"{type(self).__name__}({str(self.db)!r})"

    def close(self) -> None:
        """Close the database's pooled connections."""
        self.db.dispose()
        self._models.clear()

    def _select(self, *where: t.Any) -> list[AssetModel]:
        c = self._assets.c
        query = sa.select(*(c[name] for name in STAMP_COLUMNS)).where(*where)
        with self.db.begin() as conn:
            stamps = conn.execute(query.order_by(c.updated_at.desc())).all()

            def fetch(asset_ids: list[str]) -> list[t.Any]:
                return conn.execute(sa.select(self._assets).where(c.asset_id.in_(asset_ids))).all()

            return self._models.listing(stamps, fetch, self._decode)

    def _decode(self, row: t.Any) -> AssetModel | None:
        """Decode one row, or log (once per revision) and return None if it is malformed."""
        if (model := self._models.get(row, full=True)) is not None:
            return model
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
            model = decode_model(data, lambda name, exc: self._warn(row, name, exc))
        except MALFORMED_ERRORS as exc:
            key = (row.asset_id, row.revision)
            if key not in self._warned:
                self._warned.add(key)
                logger.warning("Skipping malformed asset row %r (%r)", row.asset_id, exc)
            return None
        model.created_at = _utc(row.created_at)
        model.updated_at = _utc(row.updated_at)
        return self._models.put(row, model)

    def _warn(self, row: t.Any, name: str, exc: BaseException) -> None:
        key = (row.asset_id, row.revision, name)
        if key not in self._warned:
            self._warned.add(key)
            logger.warning(
                "Ignoring malformed %s of asset %r (%s)", name, row.asset_id, type(exc).__name__
            )

    def _load(self, *where: t.Any) -> AssetModel | None:
        """Return the model of the one row matching *where*, checked against all its values."""
        with self.db.begin() as conn:
            row = conn.execute(sa.select(self._assets).where(*where)).first()
        return self._decode(row) if row is not None else None

    def _load_any(self, asset_id: str) -> AssetModel | None:
        return self._load(self._assets.c.asset_id == asset_id)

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
        return self._load(self._assets.c.asset_id == asset_id, self._assets.c.user_id == user_id)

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
            return self._viewable(model, identity, default_allow)
        return self._pick_titled(self._titled(ref), identity, default_allow)

    def _titled(self, title: str) -> list[AssetModel]:
        return self._select(self._assets.c.title == title, self._assets.c.kind == DASHBOARD_KIND)

    def has_assets(self) -> bool:
        """Check for existing assets without loading their models."""
        with self.db.begin() as conn:
            return conn.execute(sa.select(self._assets.c.asset_id).limit(1)).first() is not None

    def save_asset(self, dashboard: AssetModel) -> None:
        check_model_version(dashboard)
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
            if dashboard._expected_metadata is not None:
                dashboard._check_metadata(
                    None
                    if row is None
                    else (
                        row.user_id,
                        row.title,
                        Permission.from_dict(json.loads(row.permission_json)),
                        None,
                    )
                )
            check_model_version(
                dashboard, None if row is None else _stored_version(row.model_json)
            )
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
                # Rows left by an asset removed outside the store are not the new asset's.
                self._write_history(conn, dashboard.asset_id, [])
                self._write_comments(conn, dashboard.asset_id, {})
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

        dashboard.revision = self.db.run(save, retry_unique=True)
        self._models.discard(dashboard.asset_id)

    def _restore_metadata(self, model: AssetModel) -> None:
        values = {
            "created_at": model.created_at or model.updated_at,
            "updated_at": model.updated_at,
            "revision": model.revision,
        }
        if fields := {key: value for key, value in values.items() if value is not None}:
            self._update(model.asset_id, fields)

    def _update(self, asset_id: str, values: dict[str, t.Any], *where: t.Any) -> bool:
        def update(conn: Connection) -> bool:
            query = sa.update(self._assets).where(self._assets.c.asset_id == asset_id, *where)
            return conn.execute(query.values(**values)).rowcount > 0

        updated = self.db.run(update)
        self._models.discard(asset_id)
        return updated

    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        c = self._assets.c
        return self._update(
            asset_id, {"title": new_title, "updated_at": _now()}, c.user_id == user_id
        )

    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        return self._update(
            asset_id, {"permission_json": json.dumps(permission.to_dict()), "updated_at": _now()}
        )

    def set_owner(self, asset_id: str, owner: str) -> bool:
        return self._update(asset_id, {"user_id": owner})

    def _read_comments(self, conn, asset_id):
        table = self._comments
        raw = conn.scalar(sa.select(table.c.document_json).where(table.c.asset_id == asset_id))
        return _decode_comments(raw)

    def load_comments(self, asset_id):
        with self.db.begin() as conn:
            return self._read_comments(conn, asset_id)

    def _write_comments(self, conn, asset_id, document):
        table = self._comments
        conn.execute(sa.delete(table).where(table.c.asset_id == asset_id))
        if document:
            conn.execute(
                sa.insert(table).values(asset_id=asset_id, document_json=json.dumps(document))
            )

    def update_comments(self, asset_id, change):
        def update(conn):
            if not self._lock_asset(conn, asset_id):
                return None
            document = change(self._read_comments(conn, asset_id))
            self._write_comments(conn, asset_id, document)
            return document

        return self.db.run(update)

    def delete_comments(self, asset_id):
        self.update_comments(asset_id, lambda _: {})

    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        return self._delete(user_id, asset_id, False, None)

    def delete_asset_unless_discussed(self, user_id, asset_id, expected_revision=None):
        return self._delete(user_id, asset_id, True, expected_revision)

    def _delete(self, user_id, asset_id, check_comments, expected):
        c = self._assets.c

        def delete(conn: Connection) -> bool:
            if not self._lock_asset(conn, asset_id):
                return False
            if check_comments:
                document = self._read_comments(conn, asset_id)
                if any(not c.get("thread") for c in document.get("comments") or []):
                    return False
            query = sa.delete(self._assets).where(c.asset_id == asset_id, c.user_id == user_id)
            if expected is not None:
                query = query.where(c.revision == expected)
            deleted = conn.execute(query).rowcount
            if deleted:
                conn.execute(sa.delete(self._history).where(self._history.c.asset_id == asset_id))
                self._write_comments(conn, asset_id, {})
            return deleted > 0

        deleted = self.db.run(delete)
        if deleted:
            self._models.discard(asset_id)
        return deleted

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
            if self._lock_asset(conn, asset_id):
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
            if not self._lock_asset(conn, asset_id):
                return []
            records = self._read_history(conn, asset_id)
            kept = rewrite(records)
            if kept is not records:
                self._write_history(conn, asset_id, kept)
            return kept

        return self.db.run(change)

    def import_asset(
        self,
        model: AssetModel,
        history: t.Sequence[dict[str, t.Any]] = (),
        comments: dict[str, t.Any] | None = None,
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
            check_model_version(model)
            conn.execute(
                sa.insert(self._assets).values(
                    asset_id=model.asset_id,
                    user_id=model.user_id,
                    title=model.title,
                    kind=model.kind,
                    revision=model.revision or 0,
                    model_json=json.dumps(data),
                    permission_json=json.dumps(permission),
                    created_at=model.created_at or when,
                    updated_at=when,
                )
            )
            self._write_history(conn, model.asset_id, list(history))
            self._write_comments(conn, model.asset_id, comments or {})
            return True

        added = self.db.run(add, retry_unique=True)
        self._models.discard(model.asset_id)
        return added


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
        retry_unique: bool = False,
    ):
        try:
            return self.db.run(work, retry_unique=retry_unique)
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
        requests: int = 1,
    ) -> None:
        spend = self._t["spend"]
        c = spend.c
        month = month_key(when)
        check_cost(cost)
        check_requests(requests)
        amount = round(cost or 0.0, 6)

        def add(conn: Connection) -> None:
            for person in ("", user) if user else ("",):
                key = (c.month == month, c.model_id == model_id, c.person == person)
                updated = conn.execute(
                    sa.update(spend)
                    .where(*key)
                    .values(usd=c.usd + amount, requests=c.requests + requests)
                ).rowcount
                if not updated:
                    # A concurrent first request of the month inserts too; the
                    # loser's transaction is run again and then updates.
                    conn.execute(
                        sa.insert(spend).values(
                            month=month,
                            model_id=model_id,
                            person=person,
                            usd=amount,
                            requests=requests,
                        )
                    )

        self._safely(
            f"record the spend of {model_id} (${amount}{f' by {user}' if user else ''})",
            add,
            level=logging.ERROR,
            retry_unique=True,
        )

    def reserve_request(self, model_id: str, limit: int) -> bool:
        spend = self._t["spend"]
        c = spend.c
        month = month_key()

        def reserve(conn):
            key = (c.month == month, c.model_id == model_id, c.person == "")
            row = conn.execute(self.db.lock(spend, *key)).first()
            if (row.requests if row else 0) >= limit:
                return False
            if row:
                conn.execute(sa.update(spend).where(*key).values(requests=c.requests + 1))
            else:
                conn.execute(
                    sa.insert(spend).values(
                        month=month, model_id=model_id, person="", usd=0, requests=1
                    )
                )
            return True

        return self._safely("count a search", reserve, False, retry_unique=True)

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

    # The limits read the spend through a snapshot. While the database can't
    # be read the spend is unknown, so a model with a limit counts as over it
    # (and gives way to its fallback) rather than spending without one.

    def _month_spend(self, user: str | None) -> tuple[dict[str, float], dict[str, float]]:
        c = self._t["spend"].c
        query = sa.select(c.model_id, c.person, c.usd).where(
            c.month == month_key(), c.person.in_(("", user) if user else ("",))
        )
        rows = self._read(lambda conn: conn.execute(query).all(), None)
        if rows is None:
            raise OSError("The usage ledger cannot be read.")
        totals, people = {}, {}
        for row in rows:
            (people if row.person else totals)[row.model_id] = round(float(row.usd), 6)
        return totals, people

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
        self,
        user: str,
        groups: t.Iterable[str] = (),
        when: dt.datetime | None = None,
        *,
        provider_groups: t.Iterable[str] = (),
    ) -> None:
        stamp = (when or _now()).isoformat(timespec="seconds")
        groups = sorted(groups)
        provider = sorted(provider_groups)

        def change(person: dict[str, t.Any]) -> None:
            person.update(last_seen=stamp, groups=groups, provider_groups=provider)

        self._safely("record a visit", self._change_person(user, change), retry_unique=True)

    def set_preference(self, user: str, key: str, value: t.Any) -> None:
        def change(person: dict[str, t.Any]) -> None:
            preferences = person.get("preferences")
            if not isinstance(preferences, dict):
                preferences = person["preferences"] = {}
            preferences[key] = value

        self._safely(
            f"remember a choice of {user}", self._change_person(user, change), retry_unique=True
        )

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

        self._safely("record which dashboards were opened", flush, retry_unique=True)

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
    """Keep the newest *max_entries* audit rows, or all rows by default."""

    def __init__(
        self,
        db: Database | str | URL,
        *,
        prefix: str = DEFAULT_PREFIX,
        max_entries: int | None = None,
    ):
        self.max_entries = max_entries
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

    def _write(self, entry: dict[str, t.Any]) -> bool:
        try:

            def append(conn):
                conn.execute(sa.insert(self._table).values(self._row(entry)))
                if self.max_entries:
                    seq = self._table.c.seq
                    cutoff = conn.scalar(
                        sa.select(seq).order_by(seq.desc()).offset(self.max_entries).limit(1)
                    )
                    if cutoff is not None:
                        conn.execute(sa.delete(self._table).where(seq <= cutoff))

            self.db.run(append)
        except Exception:
            # Logging must never end an agent run or a query.
            logger.exception("Could not write an audit entry")
            return False
        return True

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
    """OAuth records for MCP servers, one JSON document per kind, server and user.

    ``panel_flowdash.oauth`` keeps three kinds: ``conn`` (a connection with its
    encrypted tokens), ``state`` (a pending authorization, keyed by its state's
    hash) and ``lease`` (who refreshes a connection's tokens until when).
    """

    def __init__(self, db: Database | str | URL, *, prefix: str = DEFAULT_PREFIX):
        self.db = _as_database(db, prefix)
        self._table = self.db.tables["oauth"]

    def __repr__(self) -> str:  # noqa: D105
        return f"SQLOAuthStore({self.db})"

    def _key(self, kind: str, server: str, user: str) -> tuple[t.Any, ...]:
        table = self._table
        return (table.c.kind == kind, table.c.server == server, table.c.user == user)

    def get(self, kind: str, server: str, user: str = "") -> dict[str, t.Any] | None:
        """Return the document stored for *kind*, *server* and *user*, or None."""
        row = self.db.run(
            lambda conn: conn.execute(
                sa.select(self._table.c.data_json).where(*self._key(kind, server, user))
            ).first(),
            write=False,
        )
        return json.loads(row.data_json) if row is not None else None

    def update(
        self,
        kind: str,
        server: str,
        user: str,
        change: Callable[[dict[str, t.Any] | None], dict[str, t.Any] | None],
        expires_at: dt.datetime | None = None,
    ) -> dict[str, t.Any] | None:
        """Replace the document with what *change* makes of it (None deletes it), atomically."""
        table, key = self._table, self._key(kind, server, user)

        def work(conn: Connection) -> dict[str, t.Any] | None:
            row = conn.execute(self.db.lock(table, *key)).first()
            data = change(json.loads(row.data_json) if row is not None else None)
            if data is None:
                if row is not None:
                    conn.execute(sa.delete(table).where(*key))
                return None
            values = {"data_json": json.dumps(data), "expires_at": expires_at}
            if row is None:
                conn.execute(
                    sa.insert(table).values(kind=kind, server=server, user=user, **values)
                )
            else:
                conn.execute(sa.update(table).where(*key).values(**values))
            return data

        return self.db.run(work, retry_unique=True)

    def put(
        self,
        kind: str,
        server: str,
        user: str,
        data: dict[str, t.Any],
        expires_at: dt.datetime | None = None,
    ) -> None:
        """Store *data* for *kind*, *server* and *user*, dropping documents of *kind* that expired."""
        self.db.run(
            lambda conn: conn.execute(
                sa.delete(self._table).where(
                    self._table.c.kind == kind, self._table.c.expires_at < _now()
                )
            )
        )
        self.update(kind, server, user, lambda _old: data, expires_at)

    def take(self, kind: str, server: str, user: str = "") -> dict[str, t.Any] | None:
        """Delete and return the document stored for *kind*, *server* and *user*."""
        taken: list[dict[str, t.Any] | None] = [None]

        def change(old: dict[str, t.Any] | None) -> None:
            taken[0] = old

        self.update(kind, server, user, change)
        return taken[0]

    def try_lease(self, server: str, user: str, owner: str, seconds: float) -> bool:
        """Take the lease on *server* and *user* for *owner*, unless someone else holds it."""
        now, table, key = _now(), self._table, self._key("lease", server, user)

        def work(conn: Connection) -> bool:
            row = conn.execute(self.db.lock(table, *key)).first()
            until = now + dt.timedelta(seconds=seconds)
            values = {"data_json": json.dumps(owner), "expires_at": until}
            if row is None:
                conn.execute(
                    sa.insert(table).values(kind="lease", server=server, user=user, **values)
                )
                return True
            if json.loads(row.data_json) != owner and (_utc(row.expires_at) or now) > now:
                return False
            conn.execute(sa.update(table).where(*key).values(**values))
            return True

        return self.db.run(work, retry_unique=True)

    def release_lease(self, server: str, user: str, owner: str) -> None:
        """Give up *owner*'s lease on *server* and *user*."""
        table = self._table
        self.db.run(
            lambda conn: conn.execute(
                sa.delete(table).where(
                    *self._key("lease", server, user), table.c.data_json == json.dumps(owner)
                )
            )
        )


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
    copied only into empty tables, so they are never counted twice. Assets a
    newer FlowDash saved are left out, since this release would drop what it
    added; they are counted as ``refused``. Returns how many assets, history
    records and audit entries were copied.
    """
    counts = {"assets": 0, "skipped": 0, "refused": 0, "history": 0, "audit": 0}
    if source is not None:
        target = SQLAssetStore(db)
        for model in source.all_assets(None):
            history = source.load_history(model.asset_id)
            try:
                imported = target.import_asset(
                    model, history, source.load_comments(model.asset_id)
                )
            except NewerModelError as exc:
                counts["refused"] += 1
                echo(f"Left out {model.asset_id}: {exc}")
                continue
            if imported:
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
