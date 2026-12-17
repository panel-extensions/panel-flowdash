"""``flowdash project export`` and ``flowdash project import``: move a project between environments."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from panel_flowdash.project import PROJECT_FILE, Project, ProjectError, find_project, load_project
from panel_flowdash.project_archive import (
    DEFAULT_KINDS,
    POLICIES,
    ArchiveError,
    apply_import,
    ensure_sections,
    export_project,
    plan_import,
    read_archive,
)


def _fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)  # noqa: T201
    raise SystemExit(1)


def _pairs(values: list[str] | None, what: str) -> dict[str, str]:
    pairs = {}
    for value in values or ():
        old, sep, new = value.partition("=")
        if not sep or not old or not new:
            _fail(f"{what} takes OLD=NEW, not {value!r}.")
        pairs[old.strip()] = new.strip()
    return pairs


def _open(directory: str, project_file: str | None, db_path: str | None, create: bool = True):
    """Return the project's directory, project, asset store, source registry and audit log.

    A database configured by ``$FLOWDASH_DATABASE_URL`` or the project file's
    ``database`` section holds the assets and the audit log, as under
    ``flowdash serve``; otherwise they are the project folder's files.
    """
    from panel_flowdash.asset_store import DEFAULT_DB_NAME, AssetStoreError, MemoryAssetStore
    from panel_flowdash.audit import trail_for
    from panel_flowdash.command.serve import _load_project_init, _resolve_store
    from panel_flowdash.database import database_config, stores

    project_dir = Path(directory).resolve()
    if not project_dir.is_dir():
        _fail(f"'{directory}' is not a directory.")
    ensure_sections()
    path = Path(project_file).resolve() if project_file else find_project(cwd=project_dir)
    try:
        if path is not None and path.is_file():
            project = load_project(path, {"project_dir": project_dir}, lazy=True)
        else:
            project = Project(
                str(path or project_dir / PROJECT_FILE), context={"project_dir": project_dir}
            )
        database = database_config(None, project)
    except (ProjectError, ValueError) as exc:
        _fail(str(exc))
    sys.path.insert(0, str(project_dir))
    init_mod = _load_project_init(project_dir, None)
    registry = getattr(init_mod, "source_registry", None)
    try:
        audit = (
            stores(database)[2]
            if database is not None
            else trail_for(project.directory if project.path else project_dir)
        )
        if (
            not create
            and database is None
            and "stores" not in project
            and "store_routing" not in project
            and getattr(init_mod, "store", None) is None
            and not Path(db_path or project_dir / DEFAULT_DB_NAME).exists()
        ):
            return project_dir, project, MemoryAssetStore(), registry, audit
        store, _ = _resolve_store(init_mod, project_dir, db_path, database, project)
    except (ImportError, AssetStoreError, ValueError) as exc:
        _fail(str(exc))
    return project_dir, project, store, registry, audit


def _person() -> str:
    try:
        return f"local:{getpass.getuser()}"
    except Exception:
        return "local"


def export_command(args: argparse.Namespace) -> None:
    """Run ``flowdash project export``."""
    project_dir, project, store, registry, audit = _open(
        args.directory, args.project, args.db_path
    )
    kinds = list(DEFAULT_KINDS) + (["chat"] if args.chats else [])
    data = export_project(
        project,
        store,
        kinds=kinds,
        history=args.history,
        source_registry=registry,
        exported_by=_person(),
        audit=audit,
    )
    output = Path(args.output or f"{project_dir.name}-project.zip")
    output.write_bytes(data)
    manifest = read_archive(data).manifest
    removed = len(manifest["secrets_removed"])
    print(  # noqa: T201
        f"Wrote {output}: {len(manifest['sections'])} sections, {len(manifest['assets'])} assets, "
        f"{len(manifest['files'])} file{'' if len(manifest['files']) == 1 else 's'}; {removed} secret{'' if removed == 1 else 's'} left out."
    )


def import_command(args: argparse.Namespace) -> None:
    """Run ``flowdash project import``."""
    _, project, store, registry, audit = _open(
        args.directory, args.project, args.db_path, create=not args.dry_run
    )
    try:
        archive = read_archive(Path(args.archive))
        plan = plan_import(
            archive,
            project,
            store,
            policy=args.on_conflict.replace("-", "_"),
            source_map=_pairs(args.source, "--source"),
            env_map=_pairs(args.env, "--env"),
            secrets=_pairs(args.secret, "--secret"),
            owner=args.owner,
            source_registry=registry,
            include_sections=not args.no_settings,
            include_assets=not args.no_assets,
            include_access=args.include_access,
        )
    except (ArchiveError, OSError) as exc:
        _fail(str(exc))
    print(plan.table())  # noqa: T201
    counts = ", ".join(f"{n} {status}" for status, n in plan.counts().items())
    print(f"\n{counts or 'Nothing to import'}.")  # noqa: T201
    if args.dry_run:
        print("Dry run: nothing was changed.")  # noqa: T201
        return
    result = apply_import(
        plan,
        project,
        store,
        imported_by=_person(),
        audit=audit,
    )
    print(f"Imported {len(result.written)} items.")  # noqa: T201
    for row, reason in result.failed:
        print(f"FAILED {row.kind} {row.name}: {reason}", file=sys.stderr)  # noqa: T201
    if result.failed:
        raise SystemExit(1)


def add_parser(subs) -> None:
    """Add ``flowdash project`` and its ``export`` and ``import`` commands to *subs*."""
    project = subs.add_parser(
        "project",
        help="Export a project to an archive, or import one, e.g. to promote dev to prod.",
    )
    commands = project.add_subparsers(dest="project_command")

    def common(parser):
        parser.add_argument(
            "directory", nargs="?", default=".", help="The project directory (default: .)."
        )
        parser.add_argument("--project", help="The project file, if not flowdash.yaml in it.")
        parser.add_argument("--db-path", help="The SQLite asset store, if not assets.db in it.")

    export = commands.add_parser("export", help="Write the project to a zip archive.")
    common(export)
    export.add_argument(
        "-o", "--output", help="The archive to write (default: <dir>-project.zip)."
    )
    export.add_argument("--chats", action="store_true", help="Include chats.")
    export.add_argument(
        "--history", action="store_true", help="Include each asset's edit history."
    )
    export.set_defaults(invoke=export_command)

    imp = commands.add_parser(
        "import", help="Import an archive into the project; --dry-run shows what would change."
    )
    imp.add_argument("archive", help="The archive written by `flowdash project export`.")
    common(imp)
    imp.add_argument(
        "--dry-run", action="store_true", help="Show what would change, change nothing."
    )
    imp.add_argument(
        "--on-conflict",
        choices=[p.replace("_", "-") for p in POLICIES],
        default="skip",
        help="What to do with an asset or section the project has in another form (default: skip).",
    )
    imp.add_argument(
        "--source",
        action="append",
        metavar="OLD=NEW",
        help="Use data source NEW where assets name OLD.",
    )
    imp.add_argument(
        "--env", action="append", metavar="OLD=NEW", help="Rename ${OLD} references to ${NEW}."
    )
    imp.add_argument(
        "--secret",
        action="append",
        metavar="PATH=${VAR}",
        help="Fill a secret the archive left out, e.g. ai.providers.openrouter.api_key=${KEY}.",
    )
    imp.add_argument(
        "--owner",
        help="Give every asset the import adds to this person; overwritten ones keep their owner.",
    )
    imp.add_argument(
        "--include-access",
        action="store_true",
        help="Also import the admins and permissions; by default the project keeps its own.",
    )
    imp.add_argument("--no-settings", action="store_true", help="Import only the assets.")
    imp.add_argument("--no-assets", action="store_true", help="Import only the settings.")
    imp.set_defaults(invoke=import_command)
    project.set_defaults(invoke=lambda _args: (project.print_help(), sys.exit(1)))
