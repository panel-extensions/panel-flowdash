"""Where a deployment keeps its assets, usage ledger and audit log: files, or one database.

Without a database URL, FlowDash keeps assets in ``assets.db`` and the
ledger and audit log in ``.flowdash/usage.json`` and ``.flowdash/audit.jsonl``.
With one, all three live in that database (see :mod:`panel_flowdash.sql_store`),
which every process on every host can share. The URL comes from the first of:

1. ``FlowDashApp(database_url=...)``;
2. the ``FLOWDASH_DATABASE_URL`` environment variable;
3. the project file's ``database`` section::

       database:
         url: postgresql+psycopg://flowdash:${FLOWDASH_DB_PASSWORD}@db.internal/flowdash
         prefix: flowdash_   # optional, starts every table's name

``${NAME}`` references are read from the environment when the database is
opened, so the file never holds the password.

This module does not import SQLAlchemy; it is imported only once a URL is
set.
"""

from __future__ import annotations

import os
import re
import threading
import typing as t
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote

from panel_flowdash.project import (
    Project,
    SectionError,
    current_section,
    environ_for,
    expand_env,
    host_storage,
    register_section,
    resolve_project,
)

if t.TYPE_CHECKING:
    from panel_flowdash.sql_store import (
        SQLAssetStore,
        SQLAuditTrail,
        SQLOAuthStore,
        SQLUsageLedger,
    )

#: The environment variable naming the database, when the app is given none in code.
DATABASE_ENV = "FLOWDASH_DATABASE_URL"

#: The project file section naming the database.
DATABASE_SECTION = "database"

_KEYS = ("url", "prefix")

SCHEMA: dict[str, t.Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "url": {
            "type": "string",
            "description": (
                "The SQLAlchemy URL of the database, e.g. "
                "`postgresql+psycopg://flowdash:${FLOWDASH_DB_PASSWORD}@db.internal/flowdash`; "
                "`${NAME}` reads an environment variable. The section can also be the URL alone."
            ),
        },
        "prefix": {
            "type": "string",
            "default": "flowdash_",
            "description": "Starts the name of every table FlowDash creates in the database.",
        },
    },
}


@dataclass(frozen=True)
class DatabaseConfig:
    """A database URL, its ``${NAME}`` references expanded, and the prefix of its tables.

    ``storage`` is the `~panel_flowdash.project.HostStorage` already open on
    it, when a host keeps the project's data there.
    """

    url: str
    prefix: str = "flowdash_"
    storage: t.Any = field(default=None, compare=False, repr=False)


# Table names are built from the prefix, so it is a plain SQL identifier.
_PREFIX = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_PREFIX_PROBLEM = "`prefix` is letters, digits and underscores, starting with a letter or `_`."


def _load(section) -> dict[str, t.Any]:
    value = section.value
    if value is None:
        return {}
    if isinstance(value, str):
        value = {"url": value}
    if not isinstance(value, Mapping):
        raise SectionError("`database` is a mapping, e.g. `url: postgresql+psycopg://...`.")
    for key, item in value.items():
        if key not in _KEYS:
            raise SectionError(f"Unknown setting {key!r}; known: `url`, `prefix`.", (key,), True)
        if not isinstance(item, str) or not item:
            raise SectionError(f"`{key}` is text.", (key,))
    if "prefix" in value and not _PREFIX.fullmatch(value["prefix"]):
        raise SectionError(_PREFIX_PROBLEM, ("prefix",))
    return dict(value)


register_section(
    DATABASE_SECTION,
    _load,
    title="Database",
    description="The database the assets, usage ledger and audit log are kept in.",
    group="App",
    schema=SCHEMA,
)


def project_sqlite_url(url: str, directory: str | os.PathLike | None) -> str:
    """Resolve a SQLite filename, keeping its query options.

    SQLAlchemy's URL parser is imported only for a relative-looking plain path; without
    SQLAlchemy nothing can open the URL, so the filename is resolved as written.
    """
    if directory is None or not isinstance(url, str):
        return url
    driver, _, target = url.partition(":///")
    if driver.partition("+")[0] != "sqlite" or not target:
        return url
    filename, separator, query = target.partition("?")
    # SQLite's URI form puts the path after 'file:' and can name a shared memory database.
    options = parse_qs(query)
    uri = options.get("uri", [""])[-1].strip().lower()
    file_uri = filename.startswith("file:") and uri in {"true", "1", "yes", "on", "t", "y"}
    if file_uri:
        if options.get("mode") == ["memory"]:
            return url
        filename = filename.removeprefix("file:")
    if not filename or filename == ":memory:" or filename.startswith("/"):
        return url
    if file_uri:
        # SQLite itself decodes the path of a file: URI.
        opened = unquote(filename)
    else:
        # SQLAlchemy 2.1 decodes the database part, 2.0 doesn't: ask the parser that opens it.
        try:
            from sqlalchemy.engine import make_url

            opened = make_url(url).database or filename
        except Exception:
            opened = filename
    if opened.startswith("/") or Path(opened).is_absolute():
        return url
    path = Path(directory).resolve() / filename
    target = f"file:{path.as_posix()}" if file_uri else str(path)
    return f"{driver}:///{target}{separator}{query}"


def database_config(
    url: str | None = None,
    project: Project | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    fresh: bool = False,
    project_dir: str | os.PathLike | None = None,
) -> DatabaseConfig | None:
    """Return the database to use: *url* if given, else the environment's, else *project*'s.

    None keeps the assets, ledger and audit log in files. Raises
    ``ValueError`` when the project file's URL names an environment
    variable that is not set. With *fresh*, *project*'s section is read
    from its file as it is now, raising when it can't be read. Relative SQLite
    paths are relative to the project file or *project_dir*, except for the
    operator's ``FLOWDASH_DATABASE_URL``. A project in workspace mode
    (`~panel_flowdash.project.restrict_env`) never reads
    ``FLOWDASH_DATABASE_URL`` unless its allowlist names it.

    A project whose directory a host keeps the data of
    (`~panel_flowdash.project.host_directory`, a workspace's state
    directory) always gets the host's database, whatever *url*, the
    environment or its file say; with *fresh* its file is read again and
    refused if it now names a database or stores.
    """
    project, directory = resolve_project(project, project_dir)
    host = host_storage(directory)
    if host is not None:
        if fresh and project is not None:
            current_section(project, DATABASE_SECTION, strict=True)
        return host.config
    env = environ_for(directory) if environ is None else environ
    section: dict[str, t.Any] = {}
    if project is not None:
        value = (
            current_section(project, DATABASE_SECTION, strict=True)
            if fresh
            else project.get(DATABASE_SECTION)
        )
        section = dict(value or {})
    prefix = section.get("prefix") or "flowdash_"
    if not isinstance(prefix, str) or not _PREFIX.fullmatch(prefix):
        raise ValueError(_PREFIX_PROBLEM)
    if url:
        return DatabaseConfig(project_sqlite_url(url, directory), prefix)
    if env.get(DATABASE_ENV):
        return DatabaseConfig(env[DATABASE_ENV], prefix)
    if section.get("url"):
        return DatabaseConfig(
            project_sqlite_url(expand_env(section["url"], env), directory), prefix
        )
    return None


def stores(config: DatabaseConfig) -> tuple[SQLAssetStore, SQLUsageLedger, SQLAuditTrail]:
    """Return the asset store, usage ledger and audit log kept in *config*'s database.

    Each is made once per process and URL, so every session shares them;
    a host's are those it opened.
    """
    if config.storage is not None:
        return config.storage.stores
    try:
        from panel_flowdash import sql_store
    except ImportError as exc:
        raise ImportError(
            "Keeping FlowDash's assets in a database needs SQLAlchemy: "
            "pip install 'panel-flowdash[sql]' and the database's driver."
        ) from exc
    key = (config.url, config.prefix)
    with _STORES_LOCK:
        if key in _STORES:
            return _STORES[key]
        db = sql_store.database(config.url, config.prefix)
        _STORES[key] = (
            sql_store.SQLAssetStore(db),
            sql_store.SQLUsageLedger(db),
            sql_store.SQLAuditTrail(db),
        )
        return _STORES[key]


_STORES: dict[tuple[str, str], t.Any] = {}
_STORES_LOCK = threading.Lock()


def oauth_store(config: DatabaseConfig) -> SQLOAuthStore:
    """Return the OAuth token store kept in *config*'s database."""
    try:
        from panel_flowdash import sql_store
    except ImportError as exc:
        raise ImportError(
            "Keeping FlowDash's OAuth tokens in a database needs SQLAlchemy: "
            "pip install 'panel-flowdash[sql]' and the database's driver."
        ) from exc
    if config.storage is not None:
        return sql_store.SQLOAuthStore(config.storage.db)
    return sql_store.SQLOAuthStore(sql_store.database(config.url, config.prefix))


__all__ = [
    "DATABASE_ENV",
    "DATABASE_SECTION",
    "DatabaseConfig",
    "database_config",
    "oauth_store",
    "project_sqlite_url",
    "stores",
]
