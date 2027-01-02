"""Several workspaces in one process: their shared components, their runtimes and the server database.

A `WorkspacesConfig` (``workspaces.yaml``, see `panel_flowdash.workspace_config`)
becomes:

- one `ServerComponents`: every component directory and library imported
  once, each in its namespace; a workspace sees the namespaces it lists;
- one `WorkspaceRuntime` per workspace, holding everything it needs (its
  project file, asset store, ledger, audit log, sources and schedules, all in
  its state directory) without serving anything;
- the server database's ``workspaces`` and ``server_roles`` tables
  (`ServerDatabase`).

A workspace of a kind FlowDash can't build itself (``lumen``) is built by
the runtime factory registered for the kind, with `register_kind` or the
``panel_flowdash.workspace_kinds`` entry point group.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import importlib.metadata
import json
import logging
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from panel_flowdash.component_library import ComponentLibraryError, library_components
from panel_flowdash.namespaces import (
    ComponentSet,
    ComponentView,
    NamespaceError,
    import_directory,
)
from panel_flowdash.project import (
    PROJECT_FILE,
    HostStorage,
    ProjectError,
    host_directory,
    load_project,
)
from panel_flowdash.workspace_config import (
    FLOWDASH_KIND,
    WorkspaceEntry,
    WorkspacesConfig,
)

if TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.sql_store import Database

logger = logging.getLogger(__name__)

#: The entry point group naming the runtime factory of each workspace kind.
ENTRY_POINT_GROUP = "panel_flowdash.workspace_kinds"
#: The database file of a workspace's assets, usage ledger and audit log, in its state directory.
STATE_DB = "flowdash.db"
#: Written in a state directory once it is seeded; a seeded directory is never seeded again.
SEEDED_MARKER = Path(".flowdash") / "seeded"
#: The theme settings naming a file next to the project file, copied along with it.
_THEME_FILES = ("logo", "favicon")


class WorkspaceError(RuntimeError):
    """A workspace can't be built."""


# ---------------------------------------------------------------------------
# Workspace kinds
# ---------------------------------------------------------------------------

RuntimeFactory = Callable[["WorkspaceEntry", "WorkspaceServer"], Any]

_KINDS: dict[str, RuntimeFactory] = {}
_KINDS_LOCK = threading.Lock()


def register_kind(kind: str, factory: RuntimeFactory) -> None:
    """Build the workspaces of *kind* with ``factory(entry, server)``.

    The factory returns the workspace's runtime: an object with a ``close()``
    method releasing what it opened, like `WorkspaceRuntime`.
    """
    with _KINDS_LOCK:
        _KINDS[kind] = factory


def unregister_kind(kind: str) -> None:
    """Forget the factory registered for *kind*."""
    with _KINDS_LOCK:
        _KINDS.pop(kind, None)


def _entry_points() -> list[importlib.metadata.EntryPoint]:
    return list(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))


def registered_kinds(load: bool = True) -> list[str]:
    """Return the kinds a runtime factory is registered for, ``flowdash`` first.

    With *load*, the entry points are loaded and registered; without, only
    their names are read.
    """
    for entry_point in _entry_points():
        if entry_point.name in _KINDS or entry_point.name == FLOWDASH_KIND:
            continue
        if not load:
            continue
        try:
            register_kind(entry_point.name, entry_point.load())
        except Exception:
            logger.exception("Could not load the workspace kind %r", entry_point.name)
    names = {FLOWDASH_KIND, *_KINDS}
    if not load:
        names |= {e.name for e in _entry_points()}
    return [FLOWDASH_KIND, *sorted(names - {FLOWDASH_KIND})]


def _factory(kind: str) -> RuntimeFactory:
    if kind == FLOWDASH_KIND:
        return WorkspaceRuntime
    if kind not in _KINDS:
        registered_kinds()
    factory = _KINDS.get(kind)
    if factory is None:
        raise WorkspaceError(
            f"FlowDash can't build a workspace of kind {kind!r} itself, and no package "
            f"registers it: install the package providing it (for `lumen`, Lumen with its "
            f"workspace support), or register a factory with "
            f"panel_flowdash.workspaces.register_kind."
        )
    return factory


# ---------------------------------------------------------------------------
# Components shared by the server
# ---------------------------------------------------------------------------


class ServerComponents:
    """Every namespace the server offers, each imported once.

    A component directory's ``__init__.py`` runs once, as the package
    ``flowdash_ns.<namespace>``, and its components are scanned; a
    library's components are imported. A workspace gets a `view` of the
    namespaces it lists, in its order.
    """

    def __init__(self, config: WorkspacesConfig):
        from panel_flowdash.registry import build_registry

        self.components = ComponentSet()
        self.modules: dict[str, Any] = {}
        self.directories: dict[str, Path] = {}
        try:
            for directory in config.directories:
                namespace = directory.namespace
                self.components.claim(
                    namespace, f"the project directory '{directory.path}'", exclusive=True
                )
                registry = build_registry(directory.path, namespace=namespace)
                self.modules[namespace] = import_directory(directory.path, namespace)
                self.directories[namespace] = directory.path
                self.components.add(namespace, registry.values())
            for name in config.libraries:
                offered = library_components(name)
                namespace = next(iter(offered.values())).namespace
                self.components.claim(namespace, f"component library {name!r}", exclusive=False)
                self.components.add(namespace, offered.values())
        except (NamespaceError, ComponentLibraryError) as exc:
            raise WorkspaceError(f"{config.path}: {exc}") from None

    @property
    def namespaces(self) -> list[str]:
        """The namespaces offered, as added."""
        return self.components.namespaces

    def view(self, entry: WorkspaceEntry) -> ComponentView:
        """Return the components *entry* offers: those of its namespaces, in its order.

        Only the workspace's own directory adds pages; from the other
        namespaces it takes their components.
        """
        missing = [ns for ns in entry.namespaces if ns not in self.components.sources]
        if missing:
            raise WorkspaceError(
                f"The workspace {entry.key!r} lists the namespace {missing[0]!r}, which no "
                "component directory or library offers."
            )
        # Filtered before the ids are chosen, so a page the workspace doesn't take
        # can't claim the plain id of a component it does.
        entries = []
        for ns in entry.namespaces:
            for e in self.components.entries.values():
                if e.namespace != ns:
                    continue
                if ns == entry.namespace:
                    entries.append(e)
                elif e.metadata.component:
                    # Copied, so the owner's entry keeps its page.
                    if e.metadata.page:
                        e = dataclasses.replace(
                            e, metadata=dataclasses.replace(e.metadata, page=False)
                        )
                    entries.append(e)
        present = {e.namespace for e in entries}
        sources = {ns: self.components.sources[ns] for ns in entry.namespaces if ns in present}
        return ComponentView(entries, sources=sources)


# ---------------------------------------------------------------------------
# One workspace
# ---------------------------------------------------------------------------


def seed_state(directory: Path, state_dir: Path) -> bool:
    """Seed *state_dir* from the project *directory* the first time; return whether it did.

    The project file is copied, or an empty one is written so the admin
    view saves into the state directory, with the theme's logo and favicon
    when they are files next to it. A file already in *state_dir* is kept,
    and a state directory seeded once is never seeded again. Directories
    and files created here are private to the server's account.
    """
    marker = state_dir / SEEDED_MARKER
    if marker.exists():
        return False
    _private_dirs(state_dir)
    source, target = directory / PROJECT_FILE, state_dir / PROJECT_FILE
    if source.is_file():
        _private_copy(source, target)
    else:
        _private_write(target, b"")
    if source.is_file():
        try:
            theme = load_project(source, lazy=True).raw("theme") or {}
        except ProjectError:
            theme = {}
        for name in _THEME_FILES:
            _copy_within(
                directory, state_dir, theme.get(name) if isinstance(theme, dict) else None
            )
    return True


def _private_dirs(path: Path) -> None:
    """Make *path* and its missing parents, each new one readable by this account only."""
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            # mkdir's mode is narrowed by the umask only, which can't widen it.
            os.chmod(directory, 0o700)
    if missing and not missing[0].is_dir():
        raise WorkspaceError(f"{missing[0]} is not a directory.")


def _private_write(target: Path, data: bytes, mode: int = 0o600) -> None:
    """Write *data* to the new file *target*, readable by this account only; keep an existing file."""
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        return
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _private_copy(source: Path, target: Path) -> None:
    """Copy *source* to the new file *target*, no more readable than either 0600 or *source*."""
    _private_write(target, source.read_bytes(), source.stat().st_mode & 0o600)


def _copy_within(directory: Path, state_dir: Path, value: Any) -> None:
    """Copy the file *value* names relative to *directory* to the same place in *state_dir*."""
    if not isinstance(value, str) or not value or "://" in value or value.startswith("data:"):
        return
    relative = Path(value)
    if relative.is_absolute():
        return
    root = directory.resolve()
    source = (root / relative).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        return
    target = state_dir / source.relative_to(root)
    _private_dirs(target.parent)
    _private_copy(source, target)


def _mark_seeded(state_dir: Path) -> None:
    marker = state_dir / SEEDED_MARKER
    _private_dirs(marker.parent)
    _private_write(marker, dt.datetime.now(dt.UTC).isoformat().encode())


def _close_all(steps: Iterable[Callable[[], Any]]) -> None:
    """Run every step, then raise what failed: the error itself, or a group of several."""
    errors = []
    for step in steps:
        try:
            step()
        except Exception as exc:
            errors.append(exc)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("Closing the workspaces failed", errors)


class WorkspaceRuntime:
    """Everything one FlowDash workspace needs, built from its entry without serving anything.

    Its project directory is read-only: components, data and the seed of
    its state. The state directory holds the project file the admin view
    writes, the assets, ledger, audit log and OAuth tokens (always
    ``flowdash.db``, opened by the runtime and handed to every app it
    builds as `FlowDashApp.host_storage`: a project file with a
    ``database``, ``stores`` or ``store_routing`` section is refused, since
    the server decides where a workspace's data lives) and schedules. Its data
    sources' refresh times are its own. The project file reads only the
    environment variables the entry's ``env`` allows, and the shared AI keys.

    The project directory's ``__init__.py`` gives the app's options as for
    ``flowdash serve``, except ``store``, ``database_url`` and
    ``component_libraries``: the state directory and the workspace's
    namespaces decide those. Its ``seed(store, owner)`` function, if any,
    is called once, on the state directory's first start.
    """

    #: The options of a project ``__init__.py`` a workspace doesn't take.
    IGNORED_OPTIONS = ("database_url", "component_libraries")

    def __init__(self, entry: WorkspaceEntry, server: WorkspaceServer):
        from panel_flowdash.app import FlowDashApp
        from panel_flowdash.auth import AuthConfig, resolve_identity
        from panel_flowdash.command.serve import project_options
        from panel_flowdash.freshness import FreshnessLog

        self.entry = entry
        self._server = server
        self.key = entry.key
        self.directory = entry.directory
        try:
            self.state_dir = server.config.state_dir(entry.key)
        except ValueError as exc:
            raise WorkspaceError(f"Workspace {self.key!r}: {exc}") from None
        self.components = server.components.view(entry)
        self._scheduler = None
        self._closed = False
        self._db: Database | None = None
        self._host: HostStorage | None = None
        # Sessions, routes and schedules enter under it, so none outlives `close`.
        self._lock = threading.RLock()
        init_mod = server.components.modules.get(entry.namespace) if entry.namespace else None
        first_start = seed_state(self.directory, self.state_dir)
        self.project_file = self.state_dir / PROJECT_FILE
        try:
            options = project_options(init_mod, self.directory) if init_mod is not None else {}
        except ValueError as exc:
            raise WorkspaceError(f"Workspace {self.key!r}: {exc}") from None
        for name in self.IGNORED_OPTIONS:
            options.pop(name, None)
        self.params: dict[str, Any] = dict(
            project=self.project_file,
            project_dir=self.directory,
            env_allowlist=list(entry.env),
            auth_config=AuthConfig.from_module(init_mod) if init_mod is not None else None,
            settings_sources=dict.fromkeys(options, "__init__.py"),
            **options,
            freshness_log=FreshnessLog(),
        )
        if self.params["auth_config"] is None:
            del self.params["auth_config"]
        previous = self._restrictions()
        try:
            self.params.update(self._open_storage())
            self.app: FlowDashApp = FlowDashApp._without_session(self.components, **self.params)
            seed = getattr(init_mod, "seed", None)
            if first_start:
                if callable(seed) and self.app.store is not None:
                    with self.app._app_scope():
                        seeded = seed(self.app.store, resolve_identity().user)
                    logger.info("Seeded the workspace %r: %s", self.key, seeded)
                _mark_seeded(self.state_dir)
        except BaseException as exc:
            try:
                self._release_database()
            finally:
                # Put back the restrictions another workspace on the same directory had.
                self._restore(previous)
            if isinstance(exc, (ProjectError, ValueError, ComponentLibraryError)):
                raise WorkspaceError(f"Workspace {self.key!r}: {exc}") from None
            raise

    def _open_storage(self) -> dict[str, Any]:
        """Open the state database, owned by this runtime alone; return the app options using it.

        The state directory is registered as host-owned first, so no reader
        of its project file resolves a database or stores of its own.
        """
        from panel_flowdash import sql_store
        from panel_flowdash.oauth import oauth_manager_for

        self._db = db = sql_store.Database(sqlite_url(self.state_dir / STATE_DB))
        self._host = host = HostStorage(
            db,
            sql_store.SQLAssetStore(db),
            sql_store.SQLUsageLedger(db),
            sql_store.SQLAuditTrail(db),
        )
        host_directory(self.state_dir, host)
        return {
            "host_storage": host.stores,
            "oauth_manager": oauth_manager_for(None, store=sql_store.SQLOAuthStore(db)),
        }

    @property
    def closed(self) -> bool:
        """Whether `close` was called."""
        return self._closed

    @property
    def store(self):
        """The workspace's asset store."""
        return self.app.store

    @property
    def source_registry(self):
        """The workspace's data sources."""
        return self.app.source_registry

    @property
    def freshness_log(self):
        """When the workspace's data sources were last refreshed."""
        return self.params["freshness_log"]

    @property
    def ledger(self):
        """The workspace's usage ledger."""
        return self.app._usage_ledger()

    @property
    def audit(self):
        """The workspace's audit log."""
        return self.app._audit_trail()

    def start_schedules(self):
        """Run the workspace's scheduled reports in this process; see `FlowDashApp.start_schedules`.

        Returns the running scheduler. When they can't start (the project
        file changed and is refused, say), the scheduler already running,
        if any, keeps running and None is returned.
        """
        from panel_flowdash.app import FlowDashApp

        with self._lock:
            self._check_open()
            scheduler = FlowDashApp.start_schedules(registry=self.components, **self.params)
            if scheduler is None:
                return None
            if self._scheduler is not None and self._scheduler is not scheduler:
                self._stop_schedules()
            self._scheduler = scheduler
            return scheduler

    def build_routes(self, **params) -> dict[str, Any]:
        """Return the workspace's routes, see `FlowDashApp.build_routes`, e.g. with its ``mount``.

        Each session enters through the runtime: it starts the schedules if
        they are not running, and is refused once the runtime is closed.
        """
        from panel_flowdash.app import FlowDashApp

        with self._lock:
            self._check_open()
            try:
                routes = FlowDashApp.build_routes(
                    registry=self.components, **{**self.params, **params}
                )
            except ProjectError as exc:
                raise WorkspaceError(f"Workspace {self.key!r}: {exc}") from None
        return {route: self._session(factory) for route, factory in routes.items()}

    def _session(self, factory: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(factory)
        def session(*args, **kwargs):
            with self._lock:
                self._check_open()
                if self._scheduler is None:
                    self.start_schedules()
                return factory(*args, **kwargs)

        return session

    def _check_open(self) -> None:
        if self._closed:
            raise WorkspaceError(
                f"The runtime of the workspace {self.key!r} is closed: ask the server for it again."
            )

    def close(self) -> None:
        """Stop the schedules and release the databases and the environment it opened.

        Every step is tried; the first failure is raised after the rest.
        The server forgets the runtime, so asking for it again builds it anew.
        """
        with self._server._lock, self._lock:
            if self._closed:
                return
            self._closed = True
            self._server._forget(self)
            _close_all((self._stop_schedules, self._release_database, self._lift_env))

    def _stop_schedules(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            import panel as pn

            scheduler.context = None
            try:
                pn.state.cancel_task(scheduler.name)
            except KeyError:
                pass

    def _paths(self) -> tuple[Path, Path]:
        return (self.directory.resolve(), self.state_dir.resolve())

    def _others(self) -> list[WorkspaceRuntime]:
        return [
            other
            for other in self._server.runtimes().values()
            if other is not self and isinstance(other, WorkspaceRuntime) and not other._closed
        ]

    def _restrictions(self) -> dict[Path, Any]:
        from panel_flowdash.project import _ENV_LOCK, _RESTRICTED

        with _ENV_LOCK:
            return {path: _RESTRICTED.get(path) for path in self._paths()}

    def _restore(self, restrictions: Mapping[Path, Any]) -> None:
        from panel_flowdash.project import _ENV_LOCK, _RESTRICTED

        with _ENV_LOCK:
            for path, environ in restrictions.items():
                if environ is None:
                    _RESTRICTED.pop(path, None)
                else:
                    _RESTRICTED[path] = environ

    def _lift_env(self) -> None:
        """Lift the restrictions on this workspace's directories, handing a shared one to a workspace still open.

        Every app built for the workspace (its sessions', its routes' and
        its schedules') restricts the same directories anew, so the
        restriction found is lifted whichever app set it.
        """
        self._restore(
            {
                path: next(
                    (
                        other.app._environ
                        for other in self._others()
                        if path in other._paths() and other.app._environ is not None
                    ),
                    None,
                )
                for path in self._paths()
            }
        )

    def _release_database(self) -> None:
        """Close the state database's connections, if the runtime opened it.

        The state directory stays host-owned, closed: nothing reads its
        project file's storage sections once the runtime let go.
        """
        if self._host is not None:
            self._host.closed = True
        db, self._db = self._db, None
        if db is not None:
            db.dispose()

    def __repr__(self) -> str:  # noqa: D105
        return f"WorkspaceRuntime({self.key!r}, state_dir={str(self.state_dir)!r})"


def sqlite_url(path: Path) -> str:
    """Return the URL of the SQLite database at *path*, whatever characters the path has."""
    from sqlalchemy.engine import URL

    return URL.create("sqlite", database=str(path)).render_as_string(hide_password=False)


# ---------------------------------------------------------------------------
# The server database
# ---------------------------------------------------------------------------

#: The server-wide roles the database may grant.
SERVER_ROLES = ("admin",)


class ServerDatabase:
    """The server database's ``workspaces`` and ``server_roles`` tables.

    The workspaces of ``workspaces.yaml`` are rows with the source
    ``config``, written from the file at every start: the file wins for the
    keys it defines. Workspaces made in the app (source ``app``) keep
    their rows.
    """

    def __init__(self, db: Database):
        self.db = db

    @classmethod
    def open(cls, url: str, prefix: str = "flowdash_") -> ServerDatabase:
        """Return the server database at *url*, its tables created when missing, owned by the caller."""
        from panel_flowdash import sql_store

        return cls(sql_store.Database(url, prefix=prefix))

    def sync_config(self, config: WorkspacesConfig, by: str = "workspaces.yaml") -> None:
        """Write the workspaces of *config* as ``config`` rows, over any row of the same key."""
        import sqlalchemy as sa

        table = self.db.tables["workspaces"]
        now = dt.datetime.now(dt.UTC)

        def write(conn):
            existing = {
                row.key: row
                for row in conn.execute(
                    self.db.lock(table, table.c.key.in_(list(config.workspaces)))
                )
            }
            for key, entry in config.workspaces.items():
                values = dict(
                    title=entry.title,
                    description=entry.description or None,
                    source="config",
                    settings_json=json.dumps(entry.settings(), sort_keys=True, allow_nan=False),
                    archived_at=None,
                )
                if key in existing:
                    conn.execute(sa.update(table).where(table.c.key == key).values(**values))
                else:
                    conn.execute(
                        sa.insert(table).values(key=key, created_by=by, created_at=now, **values)
                    )

        self.db.run(write, retry_unique=True)

    def workspaces(self, config: WorkspacesConfig | None = None) -> list[dict[str, Any]]:
        """Return the workspaces not archived: those of *config* in its order, then the app's.

        A ``config`` row whose key the file no longer has is left out, as is
        an ``app`` row the file now defines.
        """
        import sqlalchemy as sa

        table = self.db.tables["workspaces"]
        rows = self.db.run(
            lambda conn: list(conn.execute(sa.select(table).where(table.c.archived_at.is_(None)))),
            write=False,
        )
        defined = list(config.workspaces) if config is not None else []
        by_key = {row.key: row for row in rows}
        result = [self._row(by_key[key]) for key in defined if key in by_key]
        result += [
            self._row(row)
            for row in sorted(rows, key=lambda r: r.key)
            if row.key not in defined and (row.source == "app" or config is None)
        ]
        return result

    @staticmethod
    def _row(row) -> dict[str, Any]:
        return {
            "key": row.key,
            "title": row.title,
            "description": row.description or "",
            "source": row.source,
            "settings": json.loads(row.settings_json or "{}"),
            "created_by": row.created_by,
            "created_at": row.created_at,
        }

    def close(self) -> None:
        """Close the database's connections."""
        self.db.dispose()

    def roles(self, role: str = "admin") -> list[str]:
        """Return the ids of the users granted the server-wide *role*."""
        import sqlalchemy as sa

        table = self.db.tables["server_roles"]
        rows = self.db.run(
            lambda conn: list(
                conn.execute(sa.select(table.c.user_id).where(table.c.role == role))
            ),
            write=False,
        )
        return sorted(row.user_id for row in rows)

    def grant(self, user_id: str, role: str = "admin", by: str | None = None) -> None:
        """Grant *user_id* the server-wide *role*; granting it again changes nothing."""
        import sqlalchemy as sa

        if role not in SERVER_ROLES:
            raise ValueError(f"Unknown server role {role!r}; known: {', '.join(SERVER_ROLES)}.")
        table = self.db.tables["server_roles"]

        def write(conn):
            found = conn.execute(
                sa.select(table.c.user_id).where(table.c.user_id == user_id, table.c.role == role)
            ).first()
            if found is None:
                conn.execute(
                    sa.insert(table).values(
                        user_id=user_id,
                        role=role,
                        granted_by=by,
                        granted_at=dt.datetime.now(dt.UTC),
                    )
                )

        self.db.run(write, retry_unique=True)

    def revoke(self, user_id: str, role: str = "admin") -> None:
        """Take the server-wide *role* from *user_id*."""
        import sqlalchemy as sa

        table = self.db.tables["server_roles"]
        self.db.run(
            lambda conn: conn.execute(
                sa.delete(table).where(table.c.user_id == user_id, table.c.role == role)
            )
        )


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------


class WorkspaceServer:
    """The workspaces of one ``workspaces.yaml``: shared components, server database and runtimes.

    Nothing is served: `runtime` builds a workspace when first asked for.
    The server database is ``FLOWDASH_USERS_DATABASE_URL`` if set, else
    ``server.db`` in the state directory.
    """

    def __init__(self, config: WorkspacesConfig):
        self.config = config
        self.components = ServerComponents(config)
        self._runtimes: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._database: ServerDatabase | None = None

    @property
    def database_url(self) -> str:
        """The URL of the server database."""
        from panel_flowdash.users import USERS_DATABASE_ENV

        return os.environ.get(USERS_DATABASE_ENV) or sqlite_url(self.config.server.database)

    @property
    def database(self) -> ServerDatabase:
        """The server database, with the workspaces of the file written to it."""
        with self._lock:
            if self._database is None:
                _private_dirs(self.config.server.state)
                database = ServerDatabase.open(self.database_url)
                try:
                    database.sync_config(self.config)
                except BaseException:
                    database.close()
                    raise
                self._database = database
            return self._database

    def runtime(self, key: str) -> Any:
        """Return the runtime of the workspace *key*, built the first time or once it was closed."""
        with self._lock:
            runtime = self._runtimes.get(key)
            if runtime is not None and getattr(runtime, "closed", False):
                del self._runtimes[key]
                runtime = None
            if runtime is None:
                entry = self.config.workspaces.get(key)
                if entry is None:
                    raise KeyError(f"No workspace {key!r} in {self.config.path}.")
                runtime = self._runtimes[key] = _factory(entry.kind)(entry, self)
            return runtime

    def runtimes(self) -> dict[str, Any]:
        """Return the runtimes built so far."""
        with self._lock:
            return dict(self._runtimes)

    def _forget(self, runtime: Any) -> None:
        """Drop *runtime*, closed by itself, so the next `runtime` call builds its workspace anew."""
        with self._lock:
            for key, value in list(self._runtimes.items()):
                if value is runtime:
                    del self._runtimes[key]

    def close(self, keys: Iterable[str] | None = None) -> None:
        """Close the runtimes of *keys*; by default all of them and the server database.

        Every runtime is closed, and the server database too, even when one
        fails; then the failure is raised.
        """
        with self._lock:
            runtimes = [
                runtime
                for key in list(self._runtimes if keys is None else keys)
                if (runtime := self._runtimes.pop(key, None)) is not None
            ]
            steps = [runtime.close for runtime in runtimes]
            if keys is None and self._database is not None:
                database, self._database = self._database, None
                steps.append(database.close)
            _close_all(steps)


__all__ = [
    "ENTRY_POINT_GROUP",
    "SERVER_ROLES",
    "STATE_DB",
    "ServerComponents",
    "ServerDatabase",
    "WorkspaceError",
    "WorkspaceRuntime",
    "WorkspaceServer",
    "register_kind",
    "registered_kinds",
    "seed_state",
    "unregister_kind",
]
