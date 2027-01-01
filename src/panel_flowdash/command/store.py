"""Move assets between named stores or migrate a project's files to a database."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import typing as t
from contextlib import chdir
from pathlib import Path

from panel_flowdash.ai import USAGE_FILE
from panel_flowdash.asset_store import (
    DEFAULT_DB_NAME,
    LEGACY_DB_NAME,
    AssetStore,
    AssetStoreError,
)
from panel_flowdash.audit import AUDIT_FILE
from panel_flowdash.database import DATABASE_ENV, database_config, project_sqlite_url
from panel_flowdash.project import ProjectError, find_project, load_project
from panel_flowdash.routing_store import RoutingAssetStore, project_store

MIGRATE_HELP = """\
Copy a project's assets (assets.db, or a JSON folder with --json-folder),
its usage ledger (.flowdash/usage.json) and its audit log
(.flowdash/audit.jsonl) into a database.

The database is --to, else $FLOWDASH_DATABASE_URL, else the project file's
`database` section. Assets the database holds already are left as they are,
so running it again copies only new ones; the ledger and the audit log are
copied only into empty tables. The files are not changed.
"""


def configure_parser(parser: argparse.ArgumentParser) -> None:
    """Add the store move and migrate commands."""
    commands = parser.add_subparsers(help="Sub-commands")
    move = commands.add_parser(
        "move", help="Move an asset by id to a named store. Stop writers first."
    )
    move.add_argument("asset", help="The asset id.")
    move.add_argument("store", help="The destination store name.")
    move.add_argument("directory", nargs="?", default=".", help="The project directory.")
    move.set_defaults(invoke=_move)
    migrate = commands.add_parser(
        "migrate",
        help="Copy a project's assets, usage ledger and audit log into a database.",
        description=MIGRATE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    migrate.add_argument(
        "directory",
        nargs="?",
        default=".",
        help="The project directory (default: the working directory).",
    )
    migrate.add_argument(
        "--to",
        metavar="URL",
        default=None,
        help=f"The SQLAlchemy URL of the database (default: ${DATABASE_ENV}).",
    )
    migrate.add_argument(
        "--prefix",
        default=None,
        help="Start every table's name with this (default: flowdash_).",
    )
    migrate.add_argument(
        "--db-path",
        metavar="FILE",
        default=None,
        help=f"The SQLite asset store to copy (default: {DEFAULT_DB_NAME} in DIRECTORY).",
    )
    migrate.add_argument(
        "--json-folder",
        metavar="FOLDER",
        default=None,
        help="Copy the assets of a JSON folder store instead of a SQLite one.",
    )
    migrate.set_defaults(invoke=_migrate)
    parser.set_defaults(invoke=lambda _args: parser.print_help())


def _fail(message: str) -> t.NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)  # noqa: T201
    raise SystemExit(1)


def _move(args: argparse.Namespace) -> None:
    from panel_flowdash.command.serve import _load_project_init

    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        _fail(f"'{args.directory}' is not a directory.")
    try:
        # Resolve paths in a Python store definition just as flowdash serve does.
        with chdir(directory):
            init_mod = _load_project_init(directory, None)
            store = getattr(init_mod, "store", None)
            if store is None and (path := find_project(cwd=directory)):
                store = project_store(load_project(path, lazy=True))
            if not isinstance(store, RoutingAssetStore):
                _fail("Configure named stores and store_routing before moving an asset.")
            store.move(args.asset, args.store)
    except (ValueError, AssetStoreError, OSError, sqlite3.Error) as exc:
        _fail(str(exc))
    print(f"Asset {args.asset} is in {args.store}.")  # noqa: T201


def _migrate(args: argparse.Namespace) -> None:
    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        _fail(f"'{args.directory}' is not a directory.")
    try:
        project_file = find_project(cwd=directory)
        project = load_project(project_file, lazy=True) if project_file is not None else None
        target = project_sqlite_url(args.to, Path.cwd()) if args.to else None
        config = database_config(target, project)
    except (ProjectError, ValueError) as exc:
        _fail(str(exc))
    if config is None:
        _fail(f"Name the database with --to, ${DATABASE_ENV} or the project file's `database`.")
    if args.db_path and args.json_folder:
        _fail("Pass either --db-path or --json-folder.")
    try:
        from panel_flowdash.sql_store import database, migrate
    except ImportError:
        _fail("It needs SQLAlchemy: pip install 'panel-flowdash[sql]' and the database's driver.")

    if args.json_folder:
        from panel_flowdash.json_store import JSONFolderAssetStore

        folder = Path(args.json_folder)
        if not folder.is_dir():
            _fail(f"'{args.json_folder}' is not a directory.")
        source = JSONFolderAssetStore(folder, read_only=True)
    else:
        path = Path(args.db_path) if args.db_path else directory / DEFAULT_DB_NAME
        if not args.db_path and not path.exists() and (directory / LEGACY_DB_NAME).exists():
            path = directory / LEGACY_DB_NAME
        if args.db_path and not path.is_file():
            _fail(f"'{args.db_path}' is not a file.")
        source = AssetStore(path) if path.is_file() else None
        if source is None:
            print(f"No asset store at {path}; copying the ledger and audit log only.")  # noqa: T201

    try:
        db = database(config.url, args.prefix or config.prefix)
    except AssetStoreError as exc:
        _fail(str(exc))
    except Exception as exc:
        _fail(f"Could not open the database: {exc}")
    print(f"Copying into {db}")  # noqa: T201
    counts = migrate(
        source,
        db,
        usage=directory / USAGE_FILE,
        audit=directory / AUDIT_FILE,
        echo=print,
    )
    if isinstance(source, AssetStore):
        source.close()
    if counts["refused"]:
        _fail(
            f"{counts['refused']} assets were saved by a newer FlowDash and were not copied; "
            "migrate them with that release."
        )
