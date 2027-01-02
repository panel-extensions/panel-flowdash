"""The `flowdash serve` subcommand."""

from __future__ import annotations

import argparse
import gc
import importlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

import panel as pn
from bokeh.command.subcommand import Argument
from panel.command.serve import Serve as _PanelServe
from panel.io.application import build_applications

from panel_flowdash._deprecated import warn_deprecated
from panel_flowdash.asset_store import (
    DEFAULT_DB_NAME,
    LEGACY_DB_NAME,
    AssetStore,
    AssetStoreError,
    BaseAssetStore,
)
from panel_flowdash.auth import AuthConfig, wrap_auth_provider
from panel_flowdash.command import _SERVE_HELP
from panel_flowdash.component_library import ComponentLibraryError
from panel_flowdash.database import (
    DATABASE_ENV,
    DatabaseConfig,
    database_config,
    project_sqlite_url,
    stores,
)
from panel_flowdash.namespaces import NamespaceError, import_directory
from panel_flowdash.project import PROJECT_FILE, Project, ProjectError, find_project, load_project
from panel_flowdash.registry import PackageResolutionError, build_registry
from panel_flowdash.routing import claim_components_endpoints, trailing_slash_redirect
from panel_flowdash.routing_store import project_store
from panel_flowdash.users import env_admins

log = logging.getLogger(__name__)

# fd's routes are tornado handlers, so Panel's ASGI servers (--server) can't serve it.
# FlowDash is always served on every path below its root, see customize_applications.
_EXCLUDED_ARGS = ("files", "--args", "--server", "--subpaths")

# FlowDashApp parameters a project ``__init__.py`` may set by defining a module
# attribute of the same name. Each value is validated against the parameter.
# ``sidebar`` and ``contextbar`` are left out because module-level Panel objects
# would be shared by every session; ``configure_layout`` sets them per session.
PROJECT_OPTIONS = (
    "add_data",
    "admin_hidden_sections",
    "admin_link",
    "admin_section_redirects",
    "agent",
    "agent_approval_rules",
    "agent_authorize",
    "agent_model",
    "agent_model_settings",
    "agent_models",
    "agent_sensitive_components",
    "agent_starters",
    "breakpoints",
    "chats",
    "component_libraries",
    "configure_layout",
    "controls_position",
    "data_chips",
    "database_url",
    "deliveries",
    "editor_class",
    "editor_options",
    "header_layout",
    "home",
    "home_dashboard",
    "include_builtin_components",
    "load_hold_deadline",
    "mcp_secret_env_vars",
    "mcp_servers",
    "mcp_stdio_commands",
    "mcp_stdio_env",
    "nav_variant",
    "notifications",
    "page_options",
    "propagate_failures",
    "schedule_reports",
    "sections",
    "settings_class",
    "suggest_questions",
    "title",
    "tool_authorize",
    "trusted_proxies",
    "user_groups_of",
)

# Options that also have a CLI flag; an explicit flag takes precedence.
_CLI_OPTIONS = ("home_dashboard", "nav_variant", "title")


def _project_admins(project_file: Path | None, project_dir: Path) -> list[str]:
    """Return the admins the project file names, read without loading its other sections."""
    from panel_flowdash.admin.sections import project_admins
    from panel_flowdash.app import _unloaded_project
    from panel_flowdash.project import file_present

    path = project_file or project_dir / PROJECT_FILE
    if not file_present(path):
        return []
    project = _unloaded_project(path, {})
    if project is None:
        raise ValueError(f"The project file {path} can't be read")
    return project_admins(project, fresh=True, strict=True)


def _other_admins_exist() -> bool:
    """Whether ``FLOWDASH_ADMINS`` or the user directory name admins; raises when it can't be told."""
    from panel_flowdash.users import directory_admins, installed_gate

    gate = installed_gate()
    in_directory = bool(directory_admins(gate.directory())) if gate is not None else False
    return bool(env_admins()) or in_directory


def _admins_exist(
    current_auth_config, project_file: Path | None, project_dir: Path
) -> bool | None:
    """Whether any admin source names an admin; None when one can't be read.

    Every source is read, so one that can't be is never skipped.
    """
    try:
        found = [
            bool(current_auth_config(strict=True).admin_groups),
            bool(_project_admins(project_file, project_dir)),
            _other_admins_exist(),
        ]
    except Exception as exc:
        log.warning("Not printing the admin link: the admins can't all be read: %s", exc)
        return None
    return any(found)


def _admins_may_exist(current_auth_config, project_file: Path | None, project_dir: Path) -> bool:
    """Whether any admin source names an admin, or can't be read, so no default link is offered."""
    return _admins_exist(current_auth_config, project_file, project_dir) is not False


def _project_auth_config(
    auth_config: AuthConfig, in_code: dict[str, str], project_file: Path | None, project_dir: Path
):
    """Return a callable giving *auth_config* with the project file's permissions layered under it.

    The file is read again when it changes, so the admin view's changes apply
    to the next request. A file that cannot be read keeps the permissions last
    read from it, and with none, page requests are denied.
    """
    from panel_flowdash.permissions import effective_auth_config, project_permissions

    path = project_file or project_dir / PROJECT_FILE

    def current(strict: bool = False) -> AuthConfig:
        # Raises PermissionsUnavailable for a broken file with nothing read before, or
        # with *strict* for any broken file; the authorize callback then denies.
        return effective_auth_config(auth_config, project_permissions(path, strict), in_code)

    return current


def _resolve_store(
    init_mod,
    project_dir: Path,
    db_path: str | None,
    database: DatabaseConfig | None = None,
    project: Project | None = None,
) -> tuple[BaseAssetStore, str]:
    """Return the project's dashboard store and a description for the log.

    A project ``__init__.py`` selects the backend by defining ``store``;
    otherwise the named stores or *database* are used if configured, else a SQLite
    database, at *db_path* if given. A project folder holding a database
    from before dashboards became assets keeps it until 0.2.0.
    """
    store = getattr(init_mod, "store", None)
    if (
        store is None
        and project is not None
        and ("stores" in project or "store_routing" in project)
    ):
        if db_path:
            raise ValueError("--db-path conflicts with the project's named stores.")
        routed = project_store(project, database, project_dir=project_dir)
        return routed, f"named stores: {', '.join(routed.stores)}"
    if store is None and database is not None:
        if db_path:
            print(  # noqa: T201
                "ERROR: --db-path conflicts with the database the project is configured "
                f"to use ({DATABASE_ENV}, `database_url` or the project file's `database`).",
                file=sys.stderr,
            )
            raise SystemExit(1)
        store = stores(database)[0]
        return store, f"database {store.db}"
    if store is None:
        legacy = project_dir / LEGACY_DB_NAME
        default = project_dir / DEFAULT_DB_NAME
        if not db_path and not default.exists() and legacy.exists():
            warn_deprecated(
                f"Falling back to {LEGACY_DB_NAME} when a project has no {DEFAULT_DB_NAME}",
                f"{DEFAULT_DB_NAME} (rename the file, or pass --db-path {LEGACY_DB_NAME})",
                category=FutureWarning,
            )
            default = legacy
        db_path = db_path or str(default)
        return AssetStore(db_path), f"SQLite database {db_path}"
    if not isinstance(store, BaseAssetStore):
        print(  # noqa: T201
            f"ERROR: `store` in {project_dir / '__init__.py'} must be a BaseAssetStore, "
            f"not {type(store).__name__}.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    if db_path:
        print(  # noqa: T201
            f"ERROR: --db-path conflicts with the `store` defined in "
            f"{project_dir / '__init__.py'}.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return store, type(store).__name__


def _load_project_init(project_dir: Path, package: str | None):
    """Import the project's ``__init__.py`` and return it as a module, if any.

    The file is the init of the package the project's modules are imported
    under: *package*, else the directory's namespace package
    (``flowdash_ns.<namespace>``), so it runs once however the project's
    modules are imported.
    """
    if package is not None:
        return importlib.import_module(package)
    return import_directory(project_dir)


def _project_options(init_mod, project_dir: Path) -> dict:
    """Return the FlowDashApp options defined in the project's ``__init__.py``, see `project_options`.

    A value the parameter rejects exits with an error.
    """
    try:
        return project_options(init_mod, project_dir)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)  # noqa: T201
        raise SystemExit(1) from None


def project_options(init_mod, project_dir: Path) -> dict:
    """Return the FlowDashApp options defined in the project's ``__init__.py``.

    Names in ``PROJECT_OPTIONS`` that the module leaves undefined are omitted,
    and so are those set to ``None``, unless ``None`` is a value the parameter
    accepts in place of a non-``None`` default (``load_hold_deadline``).
    Raises ``ValueError`` for a value the parameter rejects.
    """
    from panel_flowdash.app import FlowDashApp

    options = {}
    for name in PROJECT_OPTIONS:
        if not hasattr(init_mod, name):
            continue
        value = getattr(init_mod, name)
        if value is None:
            p = FlowDashApp.param[name]
            if not (p.allow_None and p.default is not None):
                continue
        try:
            FlowDashApp.param[name]._validate(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid `{name}` in {project_dir / '__init__.py'}: {exc}") from None
        if name == "editor_options" and value.get("mode") == "split":
            value = {"split": True, **value, "mode": "dashboard"}
        if name == "database_url":
            value = project_sqlite_url(value, project_dir)
        options[name] = value
    return options


_WILDCARD_ADDRESSES = (None, "", "0.0.0.0", "::")


def server_base_url(
    address: str | None, port: int | None, *, ssl: bool = False, prefix: str = ""
) -> str:
    """Return the URL a browser on this machine opens to reach the server.

    *port* is the bound port, so ``--port 0`` shows the one the OS picked.
    A wildcard address becomes ``localhost`` and an IPv6 address is
    bracketed. Without a port (a unix socket) only *prefix* is returned.
    """
    if not port:
        return prefix
    host = "localhost" if address in _WILDCARD_ADDRESSES else address
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    scheme = "https" if ssl else "http"
    return f"{scheme}://{host}:{port}{prefix}"


class Serve(_PanelServe):
    """Serve a flowdash dashboard application from a project directory."""

    _admin_link_prefix: str | None = None
    _ssl = False
    _schedule_params: dict | None = None
    _oauth_patterns: list | None = None
    _current_auth_config: Callable[..., AuthConfig] | None = None

    name = "serve"
    help = _SERVE_HELP

    args = (
        (
            "directory",
            Argument(
                metavar="DIRECTORY",
                help="Path to the project directory containing page/component modules.",
            ),
        ),
        (
            "--db-path",
            Argument(
                action="store",
                type=str,
                default=None,
                help=(
                    "Path to the SQLite database file. Defaults to <directory>/assets.db, or an existing <directory>/dashboards.db. "
                    "Ignored by projects whose __init__.py defines `store`."
                ),
            ),
        ),
        (
            "--package",
            Argument(
                action="store",
                type=str,
                default=None,
                help=(
                    "Import the project as this installed or importable package, naming "
                    "modules <package>.<Section>.<name>, instead of under its namespace "
                    "(flowdash_ns.<namespace>). The package must resolve to DIRECTORY."
                ),
            ),
        ),
        (
            "--project",
            Argument(
                action="store",
                metavar="FILE",
                type=str,
                default=None,
                help=(
                    "The project file whose sections configure the app, relative to the "
                    "working directory. Defaults to flowdash.yaml in DIRECTORY."
                ),
            ),
        ),
        (
            "--component-library",
            Argument(
                action="append",
                metavar="MODULE",
                default=None,
                help=(
                    "Offer the components of an installed library, e.g. my_library, "
                    "or module:attribute for a mapping of component id to component, "
                    "optionally with the namespace its components are in, e.g. "
                    "mine=my_library. Repeat it for several libraries; they are added to "
                    "`component_libraries` in __init__.py."
                ),
            ),
        ),
        (
            "--agent-model",
            Argument(
                action="append",
                metavar="ID[=LABEL]",
                default=None,
                help=(
                    "A model the assistant may use, as pydantic-ai names it, e.g. "
                    "openai:<model>, optionally with a label: openai:<model>=Fast. "
                    "Repeat it, or separate models with commas, to let people pick "
                    "between several; the first is the default. Overrides `agent_model`, "
                    "`agent_models` and an `agent` model string in __init__.py."
                ),
            ),
        ),
        (
            "--title",
            Argument(
                action="store",
                type=str,
                default=None,
                help=(
                    "Application title shown in the browser tab. Overrides `title` in "
                    "__init__.py; defaults to 'FlowDash'."
                ),
            ),
        ),
        (
            "--home-dashboard",
            Argument(
                action="store",
                type=str,
                default=None,
                help=(
                    "Dashboard (id or title) to show on the homepage. Overrides "
                    "`home_dashboard` in __init__.py. When unset, the homepage shows "
                    "the dashboard grid."
                ),
            ),
        ),
        (
            "--nav-variant",
            Argument(
                action="store",
                type=str,
                default=None,
                choices=("rail", "left", "right", "menubar"),
                help=(
                    "How to render navigation: 'rail' (navigation rail and "
                    "breadcrumb), 'left' or 'right' (docked drawer on that side) "
                    "or 'menubar' (in the page header). Overrides `nav_variant` "
                    "in __init__.py; defaults to 'rail'."
                ),
            ),
        ),
        (
            "--admin-link",
            Argument(
                action="store_true",
                default=False,
                help=(
                    "Print a link that adds one admin even when the project already has "
                    "admins. By default the link is printed, and works, only while it has none."
                ),
            ),
        ),
        *((name, arg) for name, arg in _PanelServe.args if name not in _EXCLUDED_ARGS),
    )

    def invoke(self, args: argparse.Namespace):
        # Startup creates a few hundred thousand long-lived objects (modules, classes,
        # parameters), and the full collections that triggers find next to nothing:
        # about a fifth of the start time. Collect nothing until the app is built, then
        # freeze what startup made so later collections don't scan it again.
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            self._prepare(args)
            gc.freeze()
        finally:
            if was_enabled:
                gc.enable()
        super().invoke(args)

    def _prepare(self, args: argparse.Namespace):
        # The app, its admin view and the editor are imported only to serve, so
        # `flowdash --help` and the other sub-commands start quickly.
        from panel_flowdash.admin.access import allow_adding_admins
        from panel_flowdash.app import FlowDashApp

        project_dir = Path(args.directory).resolve()
        if not project_dir.is_dir():
            print(f"ERROR: '{args.directory}' is not a directory.", file=sys.stderr)  # noqa: T201
            raise SystemExit(1)

        if args.project is not None:
            project_file = Path(args.project).resolve()
        else:
            project_file = find_project(cwd=project_dir)

        package = args.package
        # Project code may rely on this working directory, but FlowDash must not.
        os.chdir(str(project_dir))

        try:
            registry = build_registry(project_dir, package=package)
        except (PackageResolutionError, NamespaceError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)  # noqa: T201
            raise SystemExit(1) from None

        init_mod = _load_project_init(project_dir, package)
        options = _project_options(init_mod, project_dir)
        sources = dict.fromkeys(options, "__init__.py")
        for name in _CLI_OPTIONS:
            value = getattr(args, name)
            if value is not None:
                options[name] = value
                sources[name] = "--" + name.replace("_", "-")
        from panel_flowdash.agent.models import configured_models, parse_models

        try:
            if args.agent_model:
                models = parse_models(args.agent_model, "--agent-model")
                if models:
                    options["agent_model"] = models[0]["id"]
                    options["agent_models"] = models
                    sources["agent_model"] = sources["agent_models"] = "--agent-model"
                    # The flag names the default agent's model, also over a project's `agent = "<model>"`.
                    if isinstance(options.get("agent"), str):
                        del options["agent"]
            configured_models(options.get("agent_models"), options.get("agent_model"))
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)  # noqa: T201
            raise SystemExit(1) from None
        if args.component_library:
            libraries = list(options.get("component_libraries", ()))
            libraries += [name for name in args.component_library if name not in libraries]
            options["component_libraries"] = libraries
        if project_file is not None:
            log.info(f"Project file: {project_file}")
            options["project"] = project_file
        title = options.get("title", FlowDashApp.param.title.default)

        auth_config = AuthConfig.from_module(init_mod)
        # The admin view shows the fields the project's __init__.py sets as locked.
        sources["auth_config"] = "__init__.py"
        for name in (
            "default_allow",
            "admin_groups",
            "user_groups",
            "group_claims",
            "group_map",
            "unmapped_groups",
            "entra_graph",
            "group_header",
        ):
            if hasattr(init_mod, name):
                sources[f"auth_config.{name}"] = "__init__.py"
        current_auth_config = _project_auth_config(
            auth_config,
            {k.split(".", 1)[1]: v for k, v in sources.items() if k.startswith("auth_config.")},
            project_file,
            project_dir,
        )
        self._current_auth_config = current_auth_config

        try:
            project = (
                load_project(project_file, lazy=True)
                if project_file is not None and project_file.is_file()
                else None
            )
            database = database_config(
                options.get("database_url"), project, project_dir=project_dir
            )
            store, store_description = _resolve_store(
                init_mod, project_dir, args.db_path, database, project
            )
        except (ImportError, ProjectError, ValueError, AssetStoreError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)  # noqa: T201
            raise SystemExit(1) from None

        # build_routes installs the sign-in gate and the page rules, which refuse a
        # page by redirecting to the app's own access-denied view; SPA and
        # dashboard routes are gated in-app. Nothing else decides who gets in.
        url_prefix = "/" + args.prefix.strip("/") if args.prefix else ""
        pn.config.authorize_callback = None

        # Pages whose permissions are not literals in the source are imported now
        # so their rules are known before the first request; one that fails to
        # import stays denied and is not imported again until restart.
        for entry in registry.values():
            if entry.metadata.auth_pending:
                try:
                    entry.load()
                except Exception as exc:
                    log.warning(
                        "Failed to import '%s'; access to it is denied: %s",
                        entry.app_id,
                        exc,
                    )

        if args.warm:
            for entry in registry.values():
                try:
                    entry.load()
                except Exception as exc:
                    log.warning("Failed to import '%s': %s", entry.app_id, exc)

        try:
            routes = FlowDashApp.build_routes(
                project_dir=project_dir,
                package=package,
                store=store,
                registry=registry,
                auth_config=auth_config,
                settings_sources=sources,
                url_prefix=url_prefix,
                **options,
            )
        except (ComponentLibraryError, ProjectError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)  # noqa: T201
            raise SystemExit(1) from None

        log.info(f"Serving FlowDash from '{project_dir}' on port {args.port}")
        log.info(f"Dashboard store: {store_description}")

        # Started from customize_server, so schedules run before anyone opens the app.
        self._schedule_params = dict(
            registry=registry,
            store=store,
            package=package,
            auth_config=auth_config,
            settings_sources=sources,
            project_dir=project_dir,
            **options,
        )
        self._apps = build_applications(routes, title=title, location=True)
        from panel_flowdash.oauth_routes import build_project_oauth_context, oauth_extra_patterns

        self._oauth_patterns = oauth_extra_patterns(
            build_project_oauth_context(
                project_dir=project_dir,
                project_file=project_file,
                database_url=options.get("database_url"),
                mcp_servers=options.get("mcp_servers"),
                get_auth_config=current_auth_config,
                get_project_admins=lambda: [
                    *_project_admins(project_file, project_dir),
                    *env_admins(),
                ],
                trusted_proxies=options.get("trusted_proxies") or (),
                url_prefix=url_prefix,
                client_name=title or "FlowDash",
            )
        )
        if options.get("admin_link", True) and args.admin_link:
            allow_adding_admins()
        admins = (
            _admins_exist(current_auth_config, project_file, project_dir)
            if options.get("admin_link", True)
            else None
        )
        # --admin-link adds an admin to those there are, never past a source that can't be read.
        if admins is not None and (args.admin_link or not admins):
            # Printed from customize_server, once the server is bound to its port.
            self._admin_link_prefix = url_prefix

        args.files = []
        args.args = None
        # Panel reads the excluded --server, e.g. to check --num-loops.
        args.server = "tornado"

    def customize_applications(self, args, applications):
        # Served on every path below the root, the app reads its page from the
        # URL, so a page can be reloaded and shared (holoviz/panel#9209).
        args.subpaths = []
        return super().customize_applications(args, self._apps)

    def customize_server(self, server):
        from panel_flowdash.admin.access import show_admin_link
        from panel_flowdash.app import FlowDashApp

        server = super().customize_server(server)
        if (tornado_app := getattr(server, "_tornado", None)) is not None:
            claim_components_endpoints(tornado_app)
        if self._schedule_params is not None:
            FlowDashApp.start_schedules(**self._schedule_params)
        if self._admin_link_prefix is not None:
            show_admin_link(
                server_base_url(
                    server.address, server.port, ssl=self._ssl, prefix=self._admin_link_prefix
                )
            )
        return server

    def customize_kwargs(self, args, server_kwargs):
        kwargs = super().customize_kwargs(args, server_kwargs)
        if self._current_auth_config is not None and kwargs.get("auth_provider") is not None:
            kwargs["auth_provider"] = wrap_auth_provider(
                kwargs["auth_provider"], self._current_auth_config
            )
        # Resolved by Bokeh from --ssl-certfile or BOKEH_SSL_CERTFILE.
        self._ssl = bool(kwargs.get("ssl_certfile"))
        kwargs["extra_patterns"] = [
            *kwargs["extra_patterns"],
            *(self._oauth_patterns or ()),
            trailing_slash_redirect(),
        ]
        return kwargs
