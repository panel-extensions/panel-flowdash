"""Command-line interface for panel-flowdash."""

import argparse
import sys
from typing import TYPE_CHECKING

from panel_flowdash import __version__

if TYPE_CHECKING:
    from panel_flowdash.command.serve import Serve, server_base_url

__all__ = ["Serve", "build_parser", "main", "server_base_url"]


_SERVE_HELP = "Launch the FlowDash dashboard server from a project directory."
_PROJECT_HELP = "Export a project to an archive, or import one, e.g. to promote dev to prod."
_STORE_HELP = "Manage where a project keeps its assets, usage ledger and audit log."
_WORKSPACES_HELP = "Check a workspaces.yaml, which serves several workspaces from one process."


def __getattr__(name: str):
    if name in ("Serve", "server_base_url"):
        from panel_flowdash.command import serve

        value = getattr(serve, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def build_parser(*, command: str | None = None) -> argparse.ArgumentParser:
    """Return the ``flowdash`` argument parser with its sub-commands."""
    parser = argparse.ArgumentParser(
        prog="flowdash",
        description="Panel FlowDash: visual dataflow dashboard builder.",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version", version=__version__)
    subs = parser.add_subparsers(help="Sub-commands")

    # Top-level help needs every description, but none of the command implementations.
    serve_parser = subs.add_parser("serve", help=_SERVE_HELP, description=_SERVE_HELP)
    project_parser = subs.add_parser("project", help=_PROJECT_HELP)
    store_parser = subs.add_parser("store", help=_STORE_HELP, description=_STORE_HELP)
    workspaces_parser = subs.add_parser(
        "workspaces", help=_WORKSPACES_HELP, description=_WORKSPACES_HELP
    )
    if command in (None, "serve"):
        from panel_flowdash.command.serve import Serve

        serve_parser.set_defaults(invoke=Serve(parser=serve_parser).invoke)
    if command in (None, "project"):
        from panel_flowdash.command import project

        project.configure_parser(project_parser)
    if command in (None, "store"):
        from panel_flowdash.command import store

        store.configure_parser(store_parser)
    if command in (None, "workspaces"):
        from panel_flowdash.command import workspaces

        workspaces.configure_parser(workspaces_parser)
    return parser


def main(args: list[str] | None = None):
    """Entry point for the panel-flowdash CLI."""
    if args is None:
        args = sys.argv[1:]
    parser = build_parser(command=args[0] if args else "")

    if not args:
        parser.print_help()
        sys.exit(1)

    parsed = parser.parse_args(args)
    if not hasattr(parsed, "invoke"):
        parser.print_help()
        sys.exit(1)

    parsed.invoke(parsed)


if __name__ == "__main__":
    main()
