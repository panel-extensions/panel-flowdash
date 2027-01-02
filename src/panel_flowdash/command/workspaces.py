"""``flowdash workspaces check``: validate a ``workspaces.yaml`` without starting anything."""

from __future__ import annotations

import argparse
import sys


def configure_parser(parser: argparse.ArgumentParser) -> None:
    """Add the ``workspaces`` sub-commands to *parser*."""
    subs = parser.add_subparsers(help="Sub-commands")
    check = subs.add_parser(
        "check",
        help="Validate a workspaces.yaml and list its workspaces.",
        description=(
            "Validate a workspaces.yaml and list its workspaces with the component namespaces "
            "each offers. Exits with 1 when the file has problems. Nothing is imported, no "
            "state directory is made and no database is opened."
        ),
    )
    check.add_argument("file", metavar="FILE", help="The workspaces.yaml to check.")
    check.set_defaults(invoke=_check)
    parser.set_defaults(invoke=lambda _args: parser.print_help())


def _check(args: argparse.Namespace) -> None:
    from panel_flowdash.namespaces import CORE
    from panel_flowdash.project import ProjectError
    from panel_flowdash.workspace_config import load_workspaces

    try:
        config = load_workspaces(args.file)
    except ProjectError as exc:
        for problem in exc.problems:
            print(f"ERROR: {problem}", file=sys.stderr)  # noqa: T201
        raise SystemExit(1) from None
    for problem in config.warnings:
        print(f"WARNING: {problem}", file=sys.stderr)  # noqa: T201
    count = len(config.workspaces)
    print(  # noqa: T201
        f"{config.path}: {count} workspace{'s' if count != 1 else ''}, "
        f"state in {config.server.state}"
    )
    for key, entry in config.workspaces.items():
        namespaces = ", ".join([*entry.namespaces, CORE])
        print(f"  {key} ({entry.kind}): {entry.title}")  # noqa: T201
        print(f"    directory:  {entry.directory}")  # noqa: T201
        print(f"    namespaces: {namespaces}")  # noqa: T201
