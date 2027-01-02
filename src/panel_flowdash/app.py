"""Application builder: scans a project directory and constructs the Panel app."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import functools
import inspect
import logging
import os
import pathlib
import time
import traceback
import typing as t
import weakref
from contextlib import asynccontextmanager, nullcontext
from functools import cache, cached_property, partial, wraps
from urllib.parse import parse_qs, parse_qsl, urlencode

import panel as pn
import param
from panel.viewable import Children, Viewer
from panel_agents.components import Snackbar

from panel_flowdash import freshness, users as user_directory, web_tables
from panel_flowdash._deprecated import warn_deprecated
from panel_flowdash.admin.access import (
    AdminTokenExchange,
    admin_entry,
    admin_name,
    is_admin,
    session_is_local,
    shared_password_sign_in,
    show_admin_link,
)
from panel_flowdash.admin.assets import OLD_SECTION_NAMES
from panel_flowdash.admin.page import ADMIN_ROUTE, AdminPage
from panel_flowdash.admin.sections import (
    AI_SECTION,
    FontLoader,
    asset_kinds,
    claim_admin,
    font_href,
    project_admins,
    project_overrides,
    resolve_image,
)
from panel_flowdash.admin.wizard import SETUP_SECTION, SetupWizard, project_is_new
from panel_flowdash.ai import UsageLedger, ledger_for
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    KINDS,
    REPORT_KIND,
    AssetConflictError,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
    may_view,
    reading_once,
    shared_store,
)
from panel_flowdash.audit import AuditTrail, bind_session, trail_for
from panel_flowdash.auth import (
    AuthConfig,
    Identity,
    Permission,
    entry_authorized,
    make_authorize_callback,
    regroup,
    resolve_identity,
)
from panel_flowdash.comments import Comments, Rights as CommentRights, open_counts
from panel_flowdash.component_aliases import ComponentAliases
from panel_flowdash.component_library import merge_libraries
from panel_flowdash.component_settings import (
    ComponentSettingsUnavailable,
    approval_ids,
    placement_refusal,
    project_components,
)
from panel_flowdash.database import database_config, stores
from panel_flowdash.delivery import DeliveryHook, channels as delivery_channels, delivery_settings
from panel_flowdash.document_title import (
    APP_TITLE,
    PANEL_DEFAULT_TITLE,
    tab_title,
)
from panel_flowdash.editor import FlowDash, component_registry
from panel_flowdash.favicon import page_icons
from panel_flowdash.feedback import CONTEXT_KEY as FEEDBACK_CONTEXT_KEY, FeedbackService
from panel_flowdash.home import (
    SCOPE_SETTING,
    DataAction,
    DataChip,
    chat_title,
    note_on_chat,
    read_chips,
    set_chat_scope,
)
from panel_flowdash.lineage import LineageIndex, lineage_index
from panel_flowdash.model_node import CONTEXT_KEY as MODELS_CONTEXT_KEY, app_service
from panel_flowdash.namespaces import ComponentView, as_view
from panel_flowdash.permissions import (
    PermissionsUnavailable,
    assistant_allowed,
    auth_code_fields,
    effective_auth_config,
    project_permissions,
)
from panel_flowdash.project import (
    PROJECT_FILE,
    Project,
    ProjectEnviron,
    ProjectError,
    bind_environ,
    current_section,
    environ_for,
    file_present,
    file_seen,
    load_project,
    resolve_project,
    restrict_env,
    use_environ,
)
from panel_flowdash.registry import RegistryEntry, build_registry
from panel_flowdash.routing import (
    ACCESS_DENIED_ROUTE,
    ASSET_ROUTE_PREFIX,
    COMPONENTS_ROUTE,
    LAUNCHER_ROUTES,
    Route,
    claim_served_components_endpoints,
    navigate,
    relative_route,
    route_path,
    route_url,
    sync_route,
    url_prefix,
)
from panel_flowdash.routing_store import RoutingAssetStore, project_store
from panel_flowdash.schedules import (
    ReportScheduler,
    ScheduleContext,
    ScheduleStore,
    scheduler_for,
    schedules_for,
)
from panel_flowdash.session_state import build_session_state_class, check_requirements
from panel_flowdash.settings import DashboardSettings
from panel_flowdash.sidebar import SidebarContext, SidebarSection
from panel_flowdash.tool_node import CONTEXT_KEY as TOOLS_CONTEXT_KEY, app_tool_service
from panel_flowdash.ui.access_page import Branding, invite_page, no_access_page
from panel_flowdash.ui.chats import (
    CHATS_ROUTE,
    CHATS_SECTION_ID,
    chats_section,
    own_chats,
)
from panel_flowdash.ui.color_scheme import ColorSchemeFollower
from panel_flowdash.ui.command_palette import CommandPaletteController
from panel_flowdash.ui.comments import CommentsPanel
from panel_flowdash.ui.compiled import AssetSheet, AssetStylesheets, stylesheet
from panel_flowdash.ui.create_copy_dialog import open_create_copy_dialog
from panel_flowdash.ui.dashboards import (
    DASHBOARDS_ROUTE,
    DASHBOARDS_SECTION_ID,
    dashboards_section,
)
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.gallery import ComponentGallery
from panel_flowdash.ui.home import (
    HOME_BROWSE,
    HOME_BROWSE_URL,
    HomePage,
    home_view,
    home_view_search,
)
from panel_flowdash.ui.launcher import (
    Launcher,
    build_downloader,
    component_icon,
    copy_dashboard,
    parse_dashboard_file,
    send_download,
    unique_title,
)
from panel_flowdash.ui.lineage import (
    asset_lineage_markup,
    show as show_breaks,
    what_breaks_markup,
    what_breaks_pane,
)
from panel_flowdash.ui.navigation_progress import NavigationProgress
from panel_flowdash.ui.reports import REPORTS_ROUTE, REPORTS_SECTION_ID, reports_section
from panel_flowdash.ui.settings_dialog import SharingAccess, share_link
from panel_flowdash.ui.shell import (
    DASHBOARD_EDIT_HEADER_SX,
    DASHBOARD_HEADER_SX,
    HEADER_SX,
    RAIL_PREFERENCE,
    RAIL_TOGGLE,
    TRAIL_HEADER_SX,
    AppShell,
)
from panel_flowdash.ui.shell_routes import Crumb
from panel_flowdash.ui.split_view import EDIT_VIEWS
from panel_flowdash.ui.states import (
    LoadingSkeleton,
    UnsavedChangesDialog,
    access_denied,
    admin_needs_this_machine,
    asset_skeleton,
    dashboard_not_found,
    describe_changes,
    page_not_found,
    similar_dashboards,
)
from panel_flowdash.ui.template_picker import TemplatePicker
from panel_flowdash.ui.text import (
    alert_pane,
    code_span,
    escape_html,
    escape_markdown,
    markdown_pane,
)
from panel_flowdash.ui.tile import tile_code_loader
from panel_flowdash.ui.tokens import TOKEN_CSS, m
from panel_flowdash.util import notify, page_dialog, panel_call, panel_viewer, watch_models
from panel_flowdash.value_text import (
    RESTRICTED_ERROR_TEXT,
    error_text,
    is_restricted,
    redact_secrets,
)

logger = logging.getLogger("panel_flowdash")

if t.TYPE_CHECKING:
    from panel_flowdash.agent.session import AgentSession


#: The route assets had before; its links redirect to ``/asset/<id>`` until 0.2.0.
DASH_ROUTE_PREFIX = "/dash/"
#: The tab title's page label for built-in routes when there is no rail
#: breadcrumb to take it from.
_ROUTE_LABELS = {
    **dict.fromkeys(LAUNCHER_ROUTES, "Browse"),
    f"/{DASHBOARDS_ROUTE}": "Dashboards",
    f"/{CHATS_ROUTE}": "Chats",
    f"/{REPORTS_ROUTE}": "Reports",
    COMPONENTS_ROUTE: "Components",
}
#: What the notice on opening a kind of asset Admin turned off calls the kind.
_KIND_PLURALS = {CHAT_KIND: "Chats", DASHBOARD_KIND: "Dashboards", REPORT_KIND: "Reports"}


def _merged(base: dict | None, update: dict | None) -> dict:
    """Return *base* with *update* merged into it, nested dicts merged key by key."""
    merged = dict(base or {})
    for key, value in (update or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merged(merged[key], value)
        else:
            merged[key] = value
    return merged


# The project file each served directory writes when it has none yet, shared by its sessions,
# by its path and the ``mcp_secret_env_vars`` allowlist its section loaders get in the context.
_SETTINGS_PROJECTS: dict[tuple[str, tuple[str, ...] | None], Project] = {}


# What `FlowDashApp._person_record` is until the usage ledger is read.
_UNREAD = object()


def _known_settings_project(path: str) -> Project | None:
    """Return a settings `Project` some app of this process holds for the file at *path*."""
    return next((p for (key, _), p in list(_SETTINGS_PROJECTS.items()) if key == path), None)


def _restrict_env(
    allowlist: t.Sequence[str] | None, directories: t.Iterable[t.Any]
) -> ProjectEnviron | None:
    """Restrict the project files in *directories* to the variables of *allowlist* and the AI keys.

    None, the default outside workspace mode, leaves them unrestricted.
    """
    if allowlist is None:
        return None
    from panel_flowdash.ai import PROVIDERS

    environ = ProjectEnviron({*allowlist, *(p.env for p in PROVIDERS.values() if p.env)})
    for directory in {pathlib.Path(d).resolve() for d in directories if d is not None}:
        restrict_env(directory, environ)
    return environ


#: The project file sections choosing where the assets, ledger and audit log live.
HOST_STORAGE_SECTIONS = ("database", "stores", "store_routing")


def _refuse_host_storage(project: Project | None) -> None:
    """Raise a `ProjectError` at each section of *project* choosing storage the host owns."""
    if project is None:
        return
    problems = [
        project.problem(
            (section,),
            f"{section}: the server decides where this workspace keeps its assets, "
            "ledger and audit log (its state directory): remove this section.",
            key=True,
        )
        for section in HOST_STORAGE_SECTIONS
        if section in project.data
    ]
    if problems:
        raise ProjectError(problems)


def _project_dirs(project: t.Any, project_dir: t.Any) -> tuple[t.Any, ...]:
    """Return the directories the project file of *project* in *project_dir* is read from, before loading it."""
    if isinstance(project, Project):
        return (project_dir, resolve_project(project, project_dir)[1])
    if project is not None:
        return (project_dir, (pathlib.Path(project_dir or ".") / project).parent)
    return (project_dir,)


def _working_settings_dir() -> pathlib.Path:
    """Return where an app without a project directory keeps ``flowdash.yaml``."""
    return pathlib.Path.cwd()


def _current(project: Project | None, name: str) -> t.Any:
    """Return section *name* of *project* as its file has it now, or None."""
    if project is None:
        return None
    try:
        return current_section(project, name)
    except (ProjectError, OSError):
        return None


def _unloaded_project(path: pathlib.Path, context: dict) -> Project | None:
    """Read the project file at *path* without loading its sections.

    Each section is loaded when it is first asked for, so one the file gets
    wrong is reported where it is used rather than stopping the app.
    """
    try:
        return load_project(path, context, lazy=True)
    except ProjectError as exc:
        logger.warning("Not reading the project file %s: %s", path, exc)
        return None


def _served() -> bool:
    """Whether this runs in a session served to a browser."""
    doc = pn.state.curdoc
    return doc is not None and doc.session_context is not None


#: How long `_written` waits for a write to reach the socket, in seconds.
_WRITE_TIMEOUT = 2.0


async def _send_pending_writes():
    """Send the changes the callback holding the Document lock made so far, in order.

    Bokeh writes them only once that callback returns. Sending them early, in
    the same order, lets a load show tiles while it still holds the lock.
    Private Bokeh API, checked against Bokeh 3.10; without it the changes wait
    for the callback as before.
    """
    context = getattr(pn.state.curdoc, "session_context", None)
    session = getattr(context, "session", None)
    pending = getattr(session, "_pending_writes", None)
    send = getattr(session, "_send_pending_patches", None)
    if not pending or send is None:
        return
    session._pending_writes = []
    # The Document already holds these changes, so once taken they are sent even
    # if the load is cancelled meanwhile, as Bokeh does when it sends them itself.
    sending = asyncio.ensure_future(send(pending))
    cancelled = None
    while True:
        try:
            await asyncio.shield(sending)
        except asyncio.CancelledError as exc:
            if sending.done():
                raise
            cancelled = exc
        else:
            break
    if cancelled is not None:
        raise cancelled


async def _written():
    """Wait until the messages this session started writing are on its socket.

    Loading a dashboard then takes the event loop for a while, and a large
    message, such as a whole page, only reaches the browser once the event
    loop has flushed all of it.
    """
    from panel.io import document

    # Panel keeps the tasks writing each document's messages, and drops them once done.
    # Private since panel#6518, checked against Panel 1.12; without it this only yields once.
    tasks = getattr(document, "_write_tasks", {}).get(pn.state.curdoc, ())
    pending = [task for task in tasks if not task.done()]
    if pending:
        await asyncio.wait(pending, timeout=_WRITE_TIMEOUT)
    else:
        await asyncio.sleep(0)


def _is_kiosk(search: str | None) -> bool:
    return parse_qs((search or "").lstrip("?")).get("kiosk") == ["1"]


def _edit_view(search: str | None) -> str | None:
    """Return the edit view named by an edit link, if any."""
    view = parse_qs((search or "").lstrip("?")).get("view", [None])[0]
    return view if view in EDIT_VIEWS else None


def _without_query(search: str | None, *names: str) -> str:
    """*search* without the parameters *names*, keeping every other one in order."""
    kept = [
        (k, v)
        for k, v in parse_qsl((search or "").lstrip("?"), keep_blank_values=True)
        if k not in names
    ]
    return f"?{urlencode(kept)}" if kept else ""


# Logged when an agent is configured but its dependencies are missing.
AGENT_EXTRA_MISSING = (
    "The FlowDash agent needs the agent extra: "
    "pip install 'panel-flowdash[agent]', plus the client of your model provider, "
    "e.g. 'pydantic-ai-slim[openai]'"
)


class FlowDashPage(AssetStylesheets, pn.ui.Page):
    """Keep document tokens in the head and navigation progress in the page shadow root."""

    def resolve_resources(self, *args, **kwargs):
        resources = super().resolve_resources(*args, **kwargs)
        # Panel adds its own version to css_files. Keep the manifest hash intact
        # and put the tokens before both caller links and raw overrides.
        url = AssetSheet("tokens").url(pn.state.curdoc)
        if url is None:
            resources["raw_css"].insert(0, TOKEN_CSS)
        else:
            resources["css"] = {"fd-tokens": url, **resources["css"]}
        return resources


def _group_policy(config: AuthConfig, in_code: t.Mapping[str, str], proxies: tuple) -> tuple:
    """Return what in *config* decides someone's groups and admin rights, to compare two apps.

    Values are compared as they are and callables by identity, so two
    policies that only print alike don't count as one.
    """

    def groups(mapping: t.Mapping[str, t.Iterable[str]]) -> tuple:
        return tuple(sorted((str(k), tuple(sorted(v))) for k, v in mapping.items()))

    return (
        tuple(sorted(config.admin_groups)),
        tuple(config.group_claims),
        groups(config.group_map),
        config.unmapped_groups,
        groups(config.user_groups),
        config.group_header,
        None if config.resolve_groups is None else id(config.resolve_groups),
        None if config.entra_graph is None else id(config.entra_graph),
        tuple(sorted(in_code.items())),
        proxies,
    )


class FlowDashApp(Viewer):
    """FlowDash application: scans a project directory and serves its pages and components."""

    admin_hidden_sections = param.List(
        default=[],
        item_type=str,
        doc="""
        Project file section names hidden from the ``/admin`` navigation,
        e.g. when a host app places a section's settings view in its own page.""",
    )

    admin_section_redirects = param.Dict(
        default={},
        doc="""
        Map of ``/admin/<section>`` names to routes they moved to, e.g.
        ``{"mcp": "/data/integrations"}``. Listed sections are also hidden
        from the ``/admin`` sidebar, and opening ``/admin/<section>``
        redirects to the target route.""",
    )

    admin_link = param.Boolean(
        default=True,
        doc="""
        Whether the admin link can claim the admin view: ``/admin#token=...``
        with the server's admin token, which `flowdash serve` prints at
        startup while the project has no admin (see
        `panel_flowdash.admin.admin_path`). Whoever opens it is added to the
        project file's ``general.admins`` and is admin from then on: the
        signed-in user, or without sign-in the account that runs the server.
        Members of the `auth_config`'s ``admin_groups`` are admins either way.
        Without sign-in, admin rights (and the link) apply only to a browser
        on the machine that runs the server, see `trusted_proxies`.""",
    )

    trusted_proxies = param.List(
        default=[],
        item_type=str,
        doc="""
        IP addresses of reverse proxies whose ``X-Forwarded-For`` header
        names the client. Without sign-in only a client on the server's own
        machine (a loopback address) gets admin rights, and by default that
        is decided by the socket's peer alone: a request that came through
        a proxy, i.e. has forwarding headers, is never local. List the proxy
        here to have the address it forwards checked instead; it must set
        or append ``X-Forwarded-For``, e.g. nginx's
        ``$proxy_add_x_forwarded_for``. When ``AuthConfig.group_header`` is
        configured, only requests from these proxy addresses have that header
        read for group membership.""",
    )

    agent = param.Parameter(
        default=None,
        doc="""
        The AI agent that helps the signed-in user build and change
        dashboards, with that user's rights (needs ``panel-flowdash[agent]``).
        None gives the default agent when `agent_model` (or the
        ``FLOWDASH_AGENT_MODEL`` environment variable) names a model and no
        agent otherwise; True requires a model; a string is the default
        agent's model, e.g. ``"openai:gpt-5"``; False turns the agent off; a
        ``pydantic_ai.Agent`` built with `panel_flowdash.agent.create_agent`
        (or taking ``FlowDashDeps``) is used as is.""",
    )

    explore_agent = param.Parameter(
        default=None,
        doc="""
        The AI agent the Explore view asks, which answers questions about
        the data behind the open dashboard, separately from the assistant
        in the drawer, which edits it. Each has its own runs, and the
        picked model is shared. None gives the default Explore agent on the
        assistant's model (see `panel_flowdash.agent.create_explore_agent`)
        whenever there is an assistant; False turns asking in the Explore
        view off, leaving it a read-only record of the dashboard's turns; a
        ``pydantic_ai.Agent`` taking ``FlowDashDeps`` is used as is.""",
    )

    agent_factory = param.Callable(
        default=None,
        doc="""
        Builds the assistant on a model FlowDash resolved, for an app that
        brings its own agent (with its own tools or instructions) but keeps
        FlowDash's models: those of `agent_model`, `agent_models` and the
        project file's ``ai`` section (Admin, AI), offered to each person
        as their ``offered_to`` and ``groups`` say. Called as
        ``agent_factory(model, choice)`` with the pydantic-ai model (or
        model string) and the ``panel_agents.ModelChoice`` naming it, it
        returns a ``pydantic_ai.Agent`` taking ``FlowDashDeps``. It is called
        for the default model when a session starts and again for each
        other model the person picks, or a limit falls back to, the first
        time a request runs on it. FlowDash keeps the picker, the labels,
        the limits and fallbacks. Without a model there is no assistant and
        it is not called. A model string as `agent` names the default model;
        a ready-made `agent` (or False) cannot be combined with it.""",
    )

    explore_agent_factory = param.Callable(
        default=None,
        doc="""
        Builds the Explore view's agent on a model FlowDash resolved, called
        as ``explore_agent_factory(model, choice)`` like `agent_factory`,
        for the models offered to the person in the Explore view, starting
        with the first of them. Without it the Explore agent is FlowDash's
        default one on the same model. If it fails when a session starts,
        asking in Explore is off and the assistant stays on.
        Cannot be combined with an explicit `explore_agent`.""",
    )

    chats = param.Boolean(
        default=False,
        doc="""
        Whether people's chats are listed: a Chats destination in the rail
        opens ``/chats``, Browse with only the signed-in person's chats. A
        chat is a dashboard of kind ``"chat"``, private to its owner and left
        out of every dashboard listing; it opens on the Explore view.""",
    )

    home = param.Selector(
        default="launcher",
        objects=["launcher", "explore"],
        doc="""
        What ``/`` shows. ``"launcher"`` shows Browse. ``"explore"`` shows the
        Ask landing with an Ask | Browse switch (``/?view=browse`` opens Browse
        directly); without a model it shows Browse with no switch.
        ``"explore"`` turns `chats` on. A `home_dashboard` is shown on ``/``
        instead of either, while ``/?view=browse`` still opens Browse.""",
    )

    data_chips = param.Callable(
        default=None,
        doc="""
        Lists the data the Ask home offers to ask about, as chips: called with
        the session's :class:`~panel_flowdash.auth.Identity`, it returns
        :class:`~panel_flowdash.home.DataChip` objects or mappings with
        ``id``, ``label`` and an optional ``group``, ``detail`` and
        ``description``. The chips of a group share one chip opening a list
        of them. Everything is picked at first; the chips picked when the
        person narrows it down are stored on the chat as its scope, which
        the Explore agent is told (``FlowDashDeps.scope``); keeping to it is
        up to the host's tools. None offers no chips.""",
    )

    add_data = param.ClassSelector(
        class_=DataAction,
        default=None,
        doc="""
        An "add data" action shown after the Ask home's data chips, e.g.
        uploading a file or connecting a source.""",
    )

    suggest_questions = param.Callable(
        default=None,
        doc="""
        Suggests questions on the Ask home: called with the list of
        :class:`~panel_flowdash.home.DataChip` picked (empty when none is),
        it returns a few questions, or an awaitable of them. A question is a
        string, or a mapping with its ``text``, the ``columns`` it uses
        (shown below it) and an optional Material ``icon``. Called again
        whenever the chips picked change. A coroutine function is awaited
        on the session's event loop and a plain function runs on a worker
        thread, so neither blocks the page; only the newest call's
        questions are shown, and a call that fails keeps the last ones.
        A plain function may run while an older call is still running and
        alongside the session's own work, so it must be thread-safe (make
        it ``async`` to run on the event loop instead), and the awaitable
        it returns must be a coroutine, not a future bound to a loop.
        None suggests nothing.""",
    )

    data_overview = param.Callable(
        default=None,
        doc="""
        Describes the project's data in the Ask home's "Your data" card:
        called with the session's :class:`~panel_flowdash.auth.Identity`, it
        returns anything Panel can show, e.g. the sources, their tables and
        columns, or an awaitable of it. It is called like
        ``suggest_questions``: a coroutine function is awaited on the
        session's event loop and a plain function runs on a worker thread,
        so a slow hook never holds up the page, and the card appears once it
        answers. None, a hook returning None or a hook that fails leaves the
        card out. The card is left out at phone width.""",
    )

    feedback_context = param.Callable(
        default=None,
        doc="""
        Adds the host's own context to a rating of a chat's answer, as it
        is given: called with the rating (its ``rating``, ``note``,
        ``question``, ``title``, ``summary``, ``sql``, ``asset_id``,
        ``run`` and ``node``), it returns a JSON-serializable mapping
        stored with it, or None. Its ``inputs`` and ``expected`` mappings
        are merged into the eval case the rating is exported as from
        Admin > Feedback, e.g. ``{"inputs": {"fixture": "orders"}}``.
        It runs on the session's thread as the rating is stored, so keep it
        quick; one that fails is logged and the rating is kept without it.
        None adds nothing.""",
    )

    deliveries = param.Dict(
        default={},
        doc="""
        More channels scheduled reports and alerts can be sent through, by
        name, beside email and the webhooks of the project file's
        ``delivery`` section: each is a callable taking a
        ``panel_flowdash.delivery.DeliveryMessage``, sync or async, that
        raises to report a failure, e.g. a Slack or Teams poster. It runs
        outside any session, once per delivery, with the report rendered as
        the schedule's owner.""",
    )

    schedule_reports = param.Boolean(
        default=True,
        doc="""
        Whether this process runs the scheduled reports and alerts of Admin,
        Schedules. Every process of one host may run them, as each run is
        claimed once; with several hosts, turn it on for one host only.""",
    )

    user_groups_of = param.Callable(
        default=None,
        doc="""
        Returns the groups a user is in now, e.g. from the sign-in provider,
        or None for someone it does not know: called with the user name when
        a scheduled report or alert is sent, for each recipient and the
        schedule's owner, so access revoked there applies at once. It may be
        async; a sync one runs on the server's event loop, so make a slow
        lookup async. Without it, a person's groups are those they had when
        last seen, and the groups of someone not seen for 30 days don't
        count: they get only what is open to them by name or to everyone.""",
    )

    agent_authorize = param.Callable(
        default=None,
        doc="""
        Called with the signed-in `Identity` to decide whether this session
        gets the agent, e.g. to roll it out to some groups first. None offers
        it to everyone when an agent is configured.""",
    )

    tool_authorize = param.Callable(
        default=None,
        doc="""
        Called with ``(identity, tool_name)`` to decide whether the agent may
        offer and call *tool_name* in this session. MCP tools are named
        ``mcp_<server>__<tool>`` (see `panel_flowdash.mcp.parse_mcp_tool_name`).
        Returning False hides the tool from the model and refuses execution;
        exceptions fail closed (False). Read dynamically before each run so
        host apps may attach or wrap it after construction.""",
    )

    audit_sink = param.Parameter(
        default=None,
        doc="""
        Where the audit log of approvals, tool and model calls and data access
        goes (see `panel_flowdash.audit`): a JSON Lines file, or a callable
        receiving each entry as a dict, as a panel-agents ``Recorder`` sink.
        None keeps it in the project's ``.flowdash/audit.jsonl``, or in memory
        without a project directory or project file. A callable should be
        defined once, e.g. at module level, so every session shares one log. Admin lists it in its Audit section.""",
    )

    comments = param.Boolean(
        default=True,
        doc="""
        Whether people may comment on dashboards, reports and answers: a
        Comments button in the dashboard bar opens the asset's threads, and
        tiles, report blocks and answers offer Comment. Comments are kept
        beside the assets in the store, see `panel_flowdash.comments`.""",
    )

    comment_viewers = param.Boolean(
        default=False,
        doc="""
        Whether people who may only view an asset may comment on it, until
        its administrators choose otherwise in its Comments panel. Off by
        default: only people who may edit an asset comment on it.""",
    )

    comment_hook = param.Callable(
        default=None,
        doc="""
        Called with a dict for every comment posted, replied, edited,
        resolved or reopened. Its keys are `action` ("add", "reply",
        "edit", "resolve" or "reopen"), `asset` (its `id`, `title` and
        `kind`), `comment` (the comment as a dict), `person` (who acted),
        `mentions` (the names mentioned) and `recipients`: the people to
        tell, that is those mentioned and the members of mentioned groups,
        the thread's participants for a reply, the owner for a new thread
        and the thread's author when it is resolved or reopened, without
        the person who acted and anyone who may not open the asset. Use it
        to send notifications; FlowDash sends none itself. It runs in the
        session, so hand slow work such as sending mail to a thread.""",
    )

    source_registry = param.Parameter(
        default=None,
        doc="""
        The data sources an admin may connect from the admin view, a
        `panel_flowdash.sources.SourceRegistry` the host app provides: its
        kinds of source, each with a form, a test and a connect, and the
        sources it connected. With one, Admin lists a Sources section;
        None hides it, as panel-flowdash ships no database drivers. Its
        ``refresh`` serves "Refresh now" and the ``refresh_every`` schedules
        of the project file's ``freshness:`` section, see
        `panel_flowdash.freshness`.""",
    )

    freshness_log = param.ClassSelector(
        default=None,
        class_=freshness.FreshnessLog,
        allow_None=True,
        doc="""
        Where this app's data sources' refresh times are kept, a
        `panel_flowdash.freshness.FreshnessLog`, when `source_registry`
        sets no ``freshness_log`` of its own. None, the default, uses the
        process's default log. Each workspace of a process serving several
        has its own, so a source of one does not look refreshed in another.""",
    )

    refresh_schedules = param.Boolean(
        default=True,
        doc="""
        Whether this process refreshes sources on the ``refresh_every``
        schedules of the project file's ``freshness:`` section, see
        `panel_flowdash.freshness`. The schedules start with the first
        session. With several processes or hosts serving one project, turn
        it off on all but one, so each source is refreshed once per period.""",
    )

    env_allowlist = param.List(
        default=None,
        item_type=str,
        allow_None=True,
        doc="""
        Workspace mode, for one process serving several apps: the
        environment variables the project file may read as ``${NAME}``,
        besides the AI providers' keys the deployment shares (e.g.
        ``OPENAI_API_KEY``). A reference to any other variable is an error
        naming it, and ``FLOWDASH_DATABASE_URL`` is not read, so each app
        keeps the database it is given. None, the default, lets the project
        file read every variable, as when one project has the process.""",
    )

    lineage_reads = param.Callable(
        default=None,
        doc="""
        Says what each stored dashboard, report and chat reads, for the
        lineage shown as "Used by" in Admin > Sources, in an asset's info
        and before deleting or renaming something others use (see
        `panel_flowdash.lineage`): called with an `AssetModel`, it returns
        `panel_flowdash.lineage.DataRead` objects, ``(source, table, node)``
        tuples or source names. None reads the ``source`` and ``table``
        strings of each node's config. Read it through :attr:`lineage`.
        Sessions given the same function share one index; one made per
        session is held weakly and its index goes with the session.""",
    )

    decision_provider = param.Callable(
        default=None,
        allow_None=True,
        doc="""
        Answers the questions of Model nodes in Decide mode: called with a
        `panel_flowdash.decisions.DecisionRequest` (the question, one text per
        item and, per row, the rows), returning one answer per item with each
        option's probability and a confidence; it may be async. One that takes
        a second argument also gets a `panel_flowdash.decisions.DecisionContext`
        (the person, asset, node and the node's cost cap) whose
        `record_model_call` counts and audits its model calls and stops the run
        at the cap. None asks the node's configured model with structured
        output, whose probabilities are its own estimate and shown as
        uncalibrated.""",
    )

    mcp_servers = param.Dict(
        default={},
        doc="""
        Programmatic MCP servers keyed by server id: each value is a
        `panel_flowdash.mcp.MCPServerConfig`, a config mapping or a ready-made
        pydantic-ai toolset / FastMCP server. Code-defined servers take
        precedence over identically named entries in ``flowdash.yaml`` and
        appear locked in the admin UI.""",
    )

    mcp_stdio_commands = param.List(
        default=None,
        allow_None=True,
        doc="""
        Allowlist of full argv prefixes that ``stdio`` MCP servers configured in
        ``flowdash.yaml`` or the admin UI may launch. Each entry is a command
        string (e.g. ``"/opt/mcp/docs-server --readonly"``) or an argv sequence
        (e.g. ``["/usr/local/bin/my-mcp", "--mode", "read"]``); path entries must
        be absolute. A configured server must match the whole prefix and only
        trailing arguments beyond it are free. Allowlisting a package launcher
        or interpreter without a pinned subcommand/script prefix grants arbitrary
        code execution to anyone who can edit ``flowdash.yaml`` or is an app
        admin. When None, reads the comma-separated ``FLOWDASH_MCP_STDIO_COMMANDS``
        environment variable; when empty, file/UI ``stdio`` servers are denied.""",
    )

    mcp_stdio_env = param.List(
        default=None,
        allow_None=True,
        item_type=str,
        doc="""
        Allowlist of subprocess environment variable names that file/UI ``stdio``
        MCP servers may set in ``env:``. When None, reads the comma-separated
        ``FLOWDASH_MCP_STDIO_ENV`` environment variable; when empty, file/UI
        ``stdio`` servers cannot inject environment variables.""",
    )

    mcp_secret_env_vars = param.List(
        default=None,
        allow_None=True,
        item_type=str,
        doc="""
        Allowlist of glob patterns or variable names permitted in ``${VAR}``
        secret references inside ``flowdash.yaml``'s ``mcp:`` section. When
        None, reads ``FLOWDASH_MCP_SECRET_ENV_VARS`` (comma-separated) or
        defaults to ``["FLOWDASH_MCP_*"]``.""",
    )

    oauth_manager = param.Parameter(
        default=None,
        doc="""
        Optional :class:`panel_flowdash.oauth.OAuthTokenManager` used for OAuth 2.1
        HTTP MCP servers. When None, FlowDash builds one backed by the configured
        database or ``<project_dir>/.flowdash/oauth.db``.""",
    )

    web_table_search = param.Callable(
        default=None,
        doc="""
        Custom web table provider. Given search terms and a result count, return
        an iterable of URLs. Used only when ai.web_tables.provider is custom.""",
    )

    agent_sensitive_components = param.List(
        default=[],
        item_type=str,
        doc="""
        Ids or glob patterns (``"Sources/*"``) of components whose config can
        reach outside the dashboard, such as a SQL source or one fetching a
        URL; former ids of a renamed component count too. The agent needs the
        user's approval to place one, preview or load YAML that places one,
        change its config or connect an edge into it.""",
    )

    agent_placeholder_hint = param.Callable(
        default=None,
        doc="""
        Called with a node's component id and its instance (None before it
        is built) for a `panel_flowdash.report.PlaceholderHint`: the input
        a node's data arrives on, followed first when the agent is pointed
        at the data a view shows, and a note for the agent. Consulted for
        components that do not declare one with
        ``__flowdash_placeholder_hint__``.""",
    )

    agent_report_context = param.Callable(
        default=None,
        doc="""
        Called with the session's `DashboardOps` for text the agent's
        get_report tool adds after FlowDash's own catalogue of the data
        placeholders can read, fenced as data, e.g. what the columns mean.
        Return None to add nothing.""",
    )

    agent_approval_rules = param.List(
        default=[],
        doc="""
        More calls the agent needs the user's approval for, on top of saving,
        deleting, sharing and the sensitive components: tool names, or
        ``panel_agents.ApprovalRule`` objects for calls with particular
        arguments, e.g. ``ApprovalRule("run_command", when=lambda args:
        args["command"] == "action:refresh")``.""",
    )

    agent_toolsets = param.List(
        default=[],
        doc="""
        More tools for the agents: pydantic-ai toolsets taking
        ``FlowDashDeps``, offered to the assistant and the Explore agent, or
        `panel_flowdash.agent.AgentTools` to give a toolset instructions,
        offer it to one of them only or name the components its tools place,
        so placing a sensitive one needs approval. They are added to every
        run of either agent however it is built: FlowDash's defaults, those
        `agent_factory` and `explore_agent_factory` build, or one passed as
        `agent`. A component library in `component_libraries` can offer its
        own in ``__flowdash_agent_tools__``, which are added the same way.""",
    )

    agent_instructions = param.String(
        default="",
        doc="""
        Instructions added to every run of the assistant and the Explore
        agent, however they are built, e.g. about the project's data.""",
    )

    agent_model = param.String(
        default=None,
        allow_None=True,
        doc="""
        The model of the default agent, e.g. ``"anthropic:<model>"`` or
        ``"openai:<model>"``. Defaults to the ``FLOWDASH_AGENT_MODEL``
        environment variable.""",
    )

    agent_models = param.List(
        default=[],
        doc="""
        Models the person using the assistant may pick from, in a small
        select below the chat's input that shows when there are two or
        more: pydantic-ai model strings such as ``"openai:<model>"``, dicts
        with an ``id`` and optional ``label`` and ``description`` (e.g. a
        cost hint), or ``panel_agents.ModelChoice`` objects. `agent_model`
        is the default and is offered first if it is not listed; without
        it the first model is the default. Defaults to the
        ``FLOWDASH_AGENT_MODELS`` environment variable, a comma-separated
        list of ``id`` or ``id=label``. Each id is offered once. A model
        whose provider package or API key is missing is listed disabled
        with the reason under its label. The pick applies from the next
        request and the browser remembers it.""",
    )

    agent_palette = param.Boolean(
        default=True,
        doc="""
        Whether the agent gets the command palette as tools (list_commands
        and run_command), e.g. to open a dashboard or refresh it. Turn it off
        for an agent with a narrow job, whose requests then do not carry
        their schemas.""",
    )

    agent_starters = param.Callable(
        default=None,
        doc="""
        The questions the assistant offers when a new dashboard opens, with
        Ask on, until its first request. Called with a read-only
        `panel_flowdash.agent.StarterContext` (the person's identity, the
        dashboard, whether it is blank or from a template, and the tables
        they may place), it returns a list of question strings, or an
        awaitable of one, e.g. from a data catalogue's tables; at most three
        are shown. Returning None offers the default questions, and an empty
        list none. Without a hook the defaults ask about the data sources the
        person may place, by title (`panel_flowdash.agent.default_starter_questions`).""",
    )

    agent_model_settings = param.Dict(
        default=None,
        allow_None=True,
        doc="""
        pydantic-ai model settings for every request to the agent, e.g.
        ``{"temperature": 0}``, merged over the agent's own.""",
    )

    auth_config = param.ClassSelector(
        class_=AuthConfig,
        doc="""
        Project-level authorization configuration controlling group discovery,
        the admin groups and the default access policy.""",
    )

    breakpoints = param.List(default=[768, 1200], doc="Responsive breakpoints for the tile grid.")

    component_libraries = param.List(
        default=[],
        item_type=str,
        doc="""
        Installed libraries whose components the editor offers next to the
        project's own: module names, e.g. ``"my_library"``, or
        ``"module:attribute"`` naming a mapping of component id to
        component, a list of components or a single one, optionally
        prefixed with the namespace the components are in, e.g.
        ``"mine=my_library"``. A module offers its
        ``__flowdash_components__``, or else every object it exports that
        ``@register`` marks as a component. Their permissions and
        `authorize_component` apply as for the project's components. A
        library's components are in its namespace (its
        ``__flowdash_namespace__``, else its top-level package), so it may
        offer an id the project or another library offers too: the plain id
        resolves to the project's, then to the first library's in this
        order, then to a built-in one, and the others are named
        ``<namespace>:<Section>/<name>``. An id taken twice in one namespace
        raises a ``ComponentLibraryError``.""",
    )

    configure_layout = param.Callable(
        default=None,
        doc="""
        Optional callback invoked on every navigation with
        (app, content, route). Use it to set `app.sidebar` and
        `app.contextbar` for the page currently being served.""",
    )

    contextbar = Children(default=[], doc="Items prepended to the contextbar.")

    contextbar_open = param.Boolean(default=False, doc="Whether the contextbar is open.")

    controls_position = param.Selector(
        default="top",
        objects=["top", "left"],
        doc="""
        Where a dashboard's controls (components registered with
        ``sidebar=True``) go unless the dashboard's settings say otherwise:
        "top" in a slim row above the tiles, "left" in a collapsible panel
        beside them. Passed to the editor, see `FlowDash.controls_position`.""",
    )

    editor_class = param.ClassSelector(
        class_=FlowDash,
        default=FlowDash,
        is_instance=False,
        doc="""
        The `FlowDash` subclass instantiated as the app's editor. Read once at
        construction; the same editor is reused for every dashboard.""",
    )

    editor_options = param.Dict(
        default={},
        doc="""
        Extra keyword arguments passed through to the `editor_class`
        constructor, e.g. `value_repr` or `popup_trigger`. Entries override
        the defaults the app derives from its own parameters (such as
        `breakpoints` and `notifications`), and `toolbar_extra` items are
        placed after the app's Share button. `authorize_component`,
        `authorize_dashboard`, `authorize_rename`, `components`, `store`, `user` and
        `include_page_dialog` are supplied
        by the app and raise a ValueError if given here.
        `dashboard`, `editable` and `read_only` are accepted but then managed
        by the app's routing and authorization. Read once at construction;
        the same editor is reused for every dashboard, so later changes have
        no effect.""",
    )

    header_layout = param.Selector(
        default="compact",
        objects=["compact", "full"],
        doc="""
        How a dashboard's title, health and actions are laid out unless the
        dashboard's settings say otherwise. "compact" puts them in the top bar
        next to the breadcrumb (with the default "rail" navigation) and
        shrinks the search field to an icon; "full" shows them in a row of
        their own under the top bar, with a large title, the description and
        when the dashboard was last refreshed. Passed to the editor, see
        `FlowDash.header_layout`.""",
    )

    home_dashboard = param.String(
        default=None,
        doc="""
        Dashboard shown on the homepage ('/'). Accepts a dashboard id or
        title. When unset, the homepage shows the dashboard grid launcher.""",
    )

    include_builtin_components = param.Boolean(
        default=True, doc="Include built-in widget components in the dashboard editor."
    )

    templates = param.Boolean(
        default=True,
        doc="""
        Offer dashboard templates when someone creates a dashboard: the ones
        panel-flowdash ships with and those in the project's ``templates/``
        folder, see :mod:`panel_flowdash.templates`.""",
    )

    nav_variant = param.Selector(
        default="rail",
        objects=["left", "menubar", "rail", "right"],
        doc="""
        How navigation is rendered. 'rail' shows a navigation rail on the left
        (Home, Dashboards, Components, Pages, Help) and a breadcrumb with a
        dashboard switcher in the top bar; on narrow screens the rail moves
        behind a menu button. 'left' and 'right' dock a MenuList in a drawer
        on that side of the page; 'menubar' places a MenuBar in the page
        header with quick-action icons alongside it.""",
    )

    notifications = param.Boolean(
        default=True,
        doc="""
        Whether to surface user-facing messages as Panel notifications. When
        disabled (or when no notification area exists) messages are logged.""",
    )

    package = param.String(
        default=None,
        doc="""
        Importable package that `project_dir` is, if any. Modules are then named
        `<package>.<Section>.<name>` instead of relative to `project_dir`.""",
    )

    page_options = param.Dict(
        default={},
        doc="""
        Extra keyword arguments passed through to the underlying
        `panel.ui.Page`, overriding the app's own defaults.
        ``favicon`` and ``apple_touch_icon`` set the page's icons; without
        them both are generated from ``logo``, if there is one.""",
    )

    database_url = param.String(
        default=None,
        doc="""
        A SQLAlchemy database URL, e.g. ``postgresql+psycopg://user:pw@host/db``,
        to keep the assets, usage ledger and audit log in, so processes on
        several hosts share them (see `panel_flowdash.database`). None uses
        the ``FLOWDASH_DATABASE_URL`` environment variable, else the project
        file's ``database`` section, else files in the project directory.
        A `store` given too still keeps the assets. Needs the ``sql`` extra.""",
    )

    host_storage = param.Tuple(
        default=None,
        length=3,
        allow_None=True,
        doc="""
        The asset store, usage ledger and audit log the host opened for this
        app, as ``(store, ledger, audit)``: a workspace's, in its state
        directory (see `panel_flowdash.workspaces`). The app keeps its data
        there and nowhere else: it never opens `database_url` or the stores
        a project file names, and refuses a project file with a ``database``,
        ``stores`` or ``store_routing`` section whenever it reads one. None,
        the default, resolves the stores as described under `database_url`.""",
    )

    project_dir = param.Path(doc="Path to the project directory.")

    project = param.ClassSelector(
        class_=(Project, str, os.PathLike),
        default=None,
        doc="""
        The project file (``flowdash.yaml``) whose sections configure the
        app, as a path or a loaded `panel_flowdash.project.Project`. A path
        is loaded when the app is created, with the project directory and
        the component registry as the loaders' context, raising
        `ProjectError` with the file, line and column of each problem. See
        the project file reference.""",
    )

    propagate_failures = param.Boolean(
        default=False,
        doc="""
        Carry a failing output or edge transform downstream instead of leaving
        the connected inputs on their last value. Passed to the embedded
        editor, see `FlowDash.propagate_failures`.""",
    )

    load_hold_deadline = param.Number(
        default=2.0,
        allow_None=True,
        doc="""
        Seconds, from the start of loading a dashboard opened in view mode,
        that its tiles keep their placeholders while its components run, so
        they all show their views at once. Past it, the tiles whose views are
        ready show them, then each other tile as its component finishes. 0
        shows each tile as soon as it is ready; a negative value or None holds
        every placeholder until all components have run.""",
    )

    sections = param.List(
        default=[],
        item_type=SidebarSection,
        doc="""
        Navigation sections shown in the rail and narrow-screen drawer (when
        ``nav_variant="rail"``), each a :class:`~panel_flowdash.SidebarSection`.
        The built-in Dashboards and Reports sections (and Chats when
        ``chats=True``) are registered automatically unless replaced here. Assigning
        ``app.sections = [...]`` keeps the built-in sections, deduplicates by
        ``id`` and sorts in ascending ``order`` (custom sections default to
        ``100``). Use :meth:`add_section`, :meth:`remove_section` and
        :meth:`refresh_sections` to manage sections at runtime.""",
    )

    settings_sources = param.Dict(
        default={},
        doc="""
        Where parameters given in code come from, by name, e.g.
        ``{"home_dashboard": "__init__.py", "title": "--title"}``. The admin
        view names it on each setting the parameter locks. `flowdash serve`
        fills it in.""",
    )

    settings_class = param.ClassSelector(
        class_=DashboardSettings,
        default=DashboardSettings,
        is_instance=False,
        doc="""
        The dashboard-wide settings class handed to the editor. Subclass
        `DashboardSettings` to persist application-specific values with each
        dashboard.""",
    )

    sidebar = Children(default=[], doc="Items prepended to the sidebar.")

    store = param.ClassSelector(
        class_=BaseAssetStore, doc="Dashboard store instance for persistence."
    )

    default_title = param.String(
        default=None,
        allow_None=True,
        doc="""
        The app's name when nothing else names it: neither ``title`` in code,
        the project file's ``theme.title`` nor the title the app is served
        with. An app built on FlowDash sets its own name here, which still
        lets the project file and Admin > Theme rename it. Without one, the
        default of ``title``, "FlowDash", is used.""",
    )

    title = param.String(
        default=APP_TITLE,
        doc="""
        Application title, shown in the top bar and in the browser tab after
        the page shown (e.g. "Cell atlas · LUAD Targets"). Without one in code
        or the project file, the title the app is served with (e.g.
        ``pn.serve(routes, title=...)``) is used, and then ``default_title``.""",
    )

    _launcher: Launcher | None = None

    # The app's names from the project file and from the server, see `_resolved_title`.
    _project_title: str | None = None
    _served_title: str | None = None
    # The title `_apply_title` last set; a different one was set by code and is kept.
    _auto_title: str | None = None

    # The asset store, ledger and audit log of the configured database, see `database_url`.
    _database: tuple[t.Any, UsageLedger, AuditTrail] | None = None

    _main_task: asyncio.Task | None = None

    # The title of the dashboard last saved, to refresh the sidebar when a save renames it.
    _saved_title: str | None = None

    # Bumped by every navigation. A load that awaited something checks it before
    # touching the page, so a slow load cannot overwrite a newer navigation.
    _nav_generation: int = 0

    # Counts in-app navigations; `_loading_navigation` is the latest one's number
    # until its page has loaded, else 0. The URL, breadcrumb and rail move at
    # once, the page a tick later; until then the outgoing page is hidden behind
    # the navigation progress, as a click on it would be lost when it is replaced.
    _navigation_requests: int = 0
    _loading_navigation: int = 0
    # Where the loading navigation goes, as ``(pathname, search)``.
    _loading_destination: tuple[str, str] | None = None

    # A dashboard just created from a template, and the template's id, which opens with
    # Ask on once loaded.
    _fresh_dashboard: tuple[str, str | None] | None = None

    _RESERVED_EDITOR_OPTIONS = (
        "authorize_admin",
        "authorize_component",
        "authorize_dashboard",
        "authorize_rename",
        "components",
        "include_page_dialog",
        "refuse_placement",
        "store",
        "user",
    )

    @reading_once()
    def __init__(self, registry: dict[str, RegistryEntry] | None = None, **params):
        self._settings_path: pathlib.Path | None = None
        # The mount `build_routes` served this session's app on, whose gate decides for it.
        self._mount = user_directory.session_mount()
        super().__init__(**params)
        self._configure(registry, params)
        if self.home == "explore":
            # The Ask home starts chats, so they are listed.
            self.chats = True

        if self.notifications:
            pn.config.notifications = True
        registry = self._registry
        # Code running in this session reads this app's refresh times and environment.
        doc = pn.state.curdoc
        freshness.bind_document(doc, self._freshness_log())
        bind_environ(doc, self._environ)
        self._schedule_refreshes()
        page_entries = {k: v for k, v in registry.items() if v.metadata.page}
        # Session state is built from AST metadata — no imports needed.
        session_state_class = build_session_state_class(registry)
        self._page_entries = page_entries
        # Pages hidden from this session's menus until their rules are resolved.
        self._pending_pages = [e for e in page_entries.values() if e.metadata.auth_pending]
        self._session_state_class = session_state_class

        self._session_state = self._session_state_class()
        self._apply_project_permissions()
        # Pass trusted_proxies only when group_header is set so callers/tests
        # stubbing resolve_identity(config) with a single argument stay compatible.
        if self.auth_config is not None and self.auth_config.group_header:
            self._identity = resolve_identity(
                self.auth_config, trusted_proxies=self.trusted_proxies
            )
        else:
            self._identity = resolve_identity(self.auth_config)
        # Without sign-in every visitor is the server's account, and with one shared
        # password any name is accepted, so admin rights then need a browser on the
        # server's machine.
        signed_in = self._identity.oauth_user is not None and not shared_password_sign_in()
        self._admin_possible = signed_in or session_is_local(pn.state.curdoc, self.trusted_proxies)
        first_visit = self._first_visit()
        self._note_visit()
        self._user_id = self._identity.user
        self._access_ended = self._access_watched = False
        self._watch_access()
        # Components log the queries they run on sources with `audit.record_data_access`.
        bind_session(pn.state.curdoc, lambda **fields: self._audit("data_access", **fields))
        self._is_admin = (
            self._admin_possible and self._permissions_error is None and self._admin_now()
        )
        self._admin_page: AdminPage | None = None
        self._content_wrapper: pn.ui.Column | None = None
        # The section (None for a registry page) whose column is on screen, and
        # the `main` it was shown in, to tell whether it is still shown.
        self._shown_page: tuple[str | None, list] | None = None
        self._wizard: SetupWizard | None = None
        # An admin (by group or by name) opening a project with no settings yet
        # for the first time is walked through setup, like one claiming the link.
        self._wizard_due = self._is_admin and first_visit and self._project_is_new()
        # Whether this session is admin through the admin link alone, having no user
        # name to record in `general.admins`.
        self._admin_by_token = False
        if isinstance(self.store, RoutingAssetStore):
            self.store = self.store.for_session(self._routing_groups if signed_in else None)
        # Views of the open dashboard's sidebar components, shown after `sidebar`.
        self._sidebar_views: list = []
        self._sidebar_open_before_fullscreen: bool | None = None
        self._share_button = pn.ui.Button(
            label="Share",
            icon="share",
            variant="text",
            size="small",
            margin=m(2, 1),
            description="Share",
            visible=False,
            # On a phone the overflow menu offers it, so the title keeps its room.
            css_classes=["fd-share", "fd-passive", "fd-view-action", "fd-hide-phone"],
            stylesheets=[stylesheet("bar-actions")],
        )
        self._share_button.on_click(lambda _event: self._share_current_dashboard())
        self._build_comments()
        # The editor owns the canvas, tile grid and persistence; this class adds
        # routing, navigation, pages and authorization on top of it.
        self._editor = self._build_editor()
        self._editor.open_asset = lambda did: self._request_navigation(
            f"{ASSET_ROUTE_PREFIX}{did}"
        )

        def web_config():
            ai = current_section(self._settings_project(), "ai", strict=True) or {}
            return ai.get("web_tables", {})

        self._editor.context[web_tables.CONTEXT_KEY] = web_tables.WebTables(
            web_config, self._usage_ledger(), self.web_table_search
        )
        self._editor.context[MODELS_CONTEXT_KEY] = models = app_service(self)
        self._editor.context[TOOLS_CONTEXT_KEY] = app_tool_service(self, models)
        self._editor.context[FEEDBACK_CONTEXT_KEY] = FeedbackService(
            user=self._user_id, audit=self._audit, context=self.feedback_context
        )
        self._start_scheduler()
        self._editor._dashboard_bar.on_mode = self._on_dashboard_bar_mode
        bar = self._editor._dashboard_bar
        if self._kind_on(REPORT_KIND):
            bar.on_create_report = self._open_create_report_dialog
        if self._kind_on(DASHBOARD_KIND):
            bar.on_create_dashboard = self._open_create_dashboard_dialog
        bar.on_duplicate = self._duplicate_current_asset
        bar.on_embedded_report = self._open_embedded_report
        bar.may_copy = self._can_copy_dashboard
        bar.related_assets = self._related_assets
        bar.on_open_asset = self._open_related_asset
        bar.lineage = self._asset_lineage
        self._editor._report_origin = self._report_origin_info
        self._editor._on_open_asset = self._open_related_asset
        self._share_button.param.watch(self._sync_share_entry, "visible")
        self._editor.show_in_editor = self._show_in_editor
        page_actions = {
            "rename": self._rename_open_chat,
            "delete": self._delete_open_chat,
            "back": lambda: self._request_navigation(f"/{CHATS_ROUTE}"),
            "new_chat": self._ask_in_new_chat,
            "data_chips": self._offered_chips,
            "set_scope": self._set_open_chat_scope,
        }
        self._editor.with_explore_feed(lambda feed: setattr(feed, "page_actions", page_actions))
        self._editor.param.watch(self._on_fullscreen, "fullscreen")
        self._preset_tasks: set[asyncio.Task] = set()
        self._preset_loading: set[str] = set()
        self._editor.param.watch(self._on_editable, "editable")
        self._editor.param.watch(self._sync_comments, "dashboard")
        self._editor.param.watch(self._sync_comments_button, "editable")
        self._menu_bar = None
        self._menu_list_obj = None
        self._nav_drawer_obj = None
        self._nav_row_obj = None
        self._last_menu_path: str | None = None
        if self.nav_variant in ("left", "right"):
            self._ensure_nav_drawer()
        if self.nav_variant == "menubar":
            self._build_nav_bar()
        self._menubar_mode = self.nav_variant == "menubar"
        self._dashboard_header: str | None = None
        if self.nav_variant == "rail":
            # The top bar shows the dashboard's title (the breadcrumb) and actions.
            self._editor._dashboard_bar.placement = "header"
        # Browse with only dashboards, the Dashboards section's page, one per session.
        self._dashboards_launcher: Launcher | None = None
        # Browse with only reports, the Reports section's page, one per session.
        self._reports_launcher: Launcher | None = None
        # Browse with only chats, the Chats section's page, one per session.
        self._chats_launcher: Launcher | None = None
        # Whether the open dashboard is a chat, which opens on the Explore view.
        self._chat_opened = False
        # Optional (asset_id, mode) to apply when opening a newly created asset in edit mode.
        self._pending_edit_mode: tuple[str, str] | None = None
        # The asset id last refused, missing or not shared, which the breadcrumb names.
        self._refused_asset: str | None = None
        self._header_trail = False
        # Home with `home="explore"`, one per session, and the question a chat
        # started from it asks once open: (chat id, question, model id).
        self._home_page: HomePage | None = None
        self._home_question: tuple[str, str, str | None] | None = None
        self._init_sections()
        self._shell = AppShell(self) if self.nav_variant == "rail" else None
        self.param.watch(self._on_sections_changed, "sections")
        self.param.watch(self._on_home_dashboard_changed, "home_dashboard")
        self._command_palette = CommandPaletteController.install(self)
        self._agent_session = self._build_agent_session()
        if self._agent_session is not None and self._shell is not None and self.chats:
            self._shell.refresh(CHATS_SECTION_ID)
        if _served():
            project = self.project if isinstance(self.project, Project) else None
            watch_models(
                pn.state.curdoc, project or self._settings_file_path(), self._refresh_models
            )
        # A stable host lets the first dialog open without replacing Page.main.
        self._action_dialogs = pn.ui.Column(margin=0, width=0, height=0, sizing_mode="fixed")
        self._pending_navigation: tuple[str, str] | None = None
        self._pending_action: t.Callable[[], object] | None = None
        self._pending_discard = False
        self._build_share_dialog()
        self._overlay = pn.Column(margin=0, sizing_mode="stretch_width")
        # Not in the page header: outside the rail variant the header is
        # primary-coloured and gives its children an inverted palette.
        shared_dialog = page_dialog()
        self._page_dialogs = [] if shared_dialog is None else [shared_dialog]
        self._page_dialogs.append(self._build_downloader())
        self._page_dialogs.append(self._comments_drawer)
        self._font_loader = FontLoader(
            href=font_href(self._project_font), width=0, height=0, margin=0, visible=False
        )
        self._page_dialogs.append(self._font_loader)
        self._navigation_progress = NavigationProgress(
            on_retry=self._retry_navigation, on_request=self._on_navigation_started
        )
        self._page_dialogs.append(self._navigation_progress)
        # In the first page, so a dashboard loading can show its tiles before it has loaded.
        self._tile_code = tile_code_loader()
        self._page_dialogs.append(self._tile_code)
        if self.admin_link:
            doc = pn.state.curdoc
            if (
                doc is not None
                and doc.session_context is not None
                and not self._admins_may_exist()
            ):
                # Served some other way than `flowdash serve`, which prints it at startup.
                show_admin_link(url_prefix())
            self._token_exchange = AdminTokenExchange(
                width=0, height=0, margin=0, styles={"display": "none"}
            )
            self._token_exchange.param.watch(self._on_admin_token, "token")
            self._page_dialogs.append(self._token_exchange)

        self._snackbar = Snackbar(bottom=24)
        self._editor.with_explore_feed(lambda feed: feed.use_snackbar(self._snackbar))
        self._page_dialogs.append(self._snackbar)
        self._editor.param.watch(
            self._sync_leave_page_guard, ["dashboard", "dirty", "code_drafts", "_pending_edits"]
        )
        if self._agent_session is not None:
            self._page_dialogs.append(self._agent_session.camera)
        if self._command_palette is not None:
            self._page_dialogs.append(self._command_palette.shortcuts_bridge)
        page_kwargs = {
            "title": self.title,
            "site": self.title,
            "site_url": route_url("/"),
            "leave_confirmation": self._has_unsaved_changes(),
            "theme_config": _merged(
                {"palette": {"primary": {"main": "#0072B5"}}}, self._project_theme_config
            ),
            **self._project_page_options,
            "sidebar_open": False,
            "main": [self._tile_code],
            "sidebar": list(self.sidebar),
            "contextbar": self.param.contextbar.rx(),
            "contextbar_variant": "persistent",
            "contextbar_open": self.param.contextbar_open,
        }
        if self._menu_bar is not None:
            page_kwargs["header"] = [self._menu_bar]
        if self._shell is not None:
            page_kwargs.update(
                header=self._shell.header,
                header_color="paper",
                rail=self._shell.rail_content,
                sx=HEADER_SX,
            )
            # Page.rail_open (panel-material-ui#866) hides the rail, from its button or Ctrl/Cmd+\.
            if RAIL_TOGGLE:
                page_kwargs["rail_open"] = self._rail_choice()
        theme_config = _merged(page_kwargs["theme_config"], self.page_options.get("theme_config"))
        page_kwargs.update(self.page_options)
        page_kwargs["theme_config"] = theme_config
        raw_css = self.page_options.get("raw_css") or []
        page_kwargs["raw_css"] = [raw_css] if isinstance(raw_css, str) else raw_css
        page_kwargs["stylesheets"] = [
            AssetSheet("navigation-progress"),
            AssetSheet("bar-actions"),
            *page_kwargs.get("stylesheets", []),
        ]
        icons = page_icons(
            page_kwargs.pop("favicon", None),
            page_kwargs.pop("apple_touch_icon", None),
            page_kwargs.get("logo"),
        )
        if icons.favicon:
            page_kwargs["favicon"] = icons.favicon
        if icons.apple_touch_icon:
            page_kwargs["apple_touch_icon"] = icons.apple_touch_icon
        # Page.title updates document.title live with the active route ("Page · App"), while
        # Page.site renders the app's brand name in the header; hide the header's title copy.
        tab_title_sx = {
            "& .header .separator": {"display": "none !important"},
            "& .header .MuiToolbar-root > .MuiBox-root > :has(> .title)": {
                "display": "none !important"
            },
        }
        self._page_sx = {
            **tab_title_sx,
            **page_kwargs.get("sx", {}),
            **self.page_options.get("sx", {}),
        }
        self._page = FlowDashPage(**{**page_kwargs, "sx": self._header_sx()})
        self._color_scheme = ColorSchemeFollower(
            page=self._page, following=not self._explicit_color_scheme()
        )
        self._page_dialogs.append(self._color_scheme)
        self._editor._dashboard_bar._page_managed = True
        self._page.param.watch(self._on_page_breakpoint, "breakpoint")
        self._on_page_breakpoint()
        if self._shell is not None:
            self._page.param.watch(self._shell._on_drawer_open, "sidebar_open")
            if RAIL_TOGGLE:
                self._page.param.watch(self._remember_rail_choice, "rail_open")
        self.param.watch(self._sync_page_sidebar, "sidebar")
        self.param.watch(self._on_title, "title")
        self.param.watch(self._apply_title, "default_title")
        self._page.server_doc = self._page_server_doc(self._page.server_doc)
        self._sync_document_title()
        self._follow_url()
        pn.state.onload(self._load_page_layout)

    def _follow_url(self):
        """Follow Back and Forward, and answer unknown paths with 404.

        ``Location.sync_path`` makes Panel check that the app is served with
        subpaths and reject ``.`` and ``..`` segments; pages are read through
        ``route_path`` and written through ``navigate``. The app is served on
        every path below its root, so it sets the status of a path no page
        serves itself; the page still renders "not found".
        """
        self._route = Route()
        if not sync_route(self._route):
            return
        # Before the page loads and opens its websocket.
        claim_served_components_endpoints()
        location = pn.state.location
        # An app built again in the same session takes over from the previous one.
        if (previous := getattr(location, "_flowdash_history", None)) is not None:
            location.param.unwatch(previous)
        location._flowdash_history = location.param.watch(self._on_history, ["pathname", "search"])
        if not self._is_route(route_path()):
            pn.state.set_response_status(404)

    def _is_route(self, path: str) -> bool:
        """Whether a page of the app serves the route *path*.

        Mirrors the routing of ``_show_route``, which decides what is shown.
        """
        if path in ("/", ACCESS_DENIED_ROUTE, COMPONENTS_ROUTE, ADMIN_ROUTE, *LAUNCHER_ROUTES):
            return True
        for prefix in (ASSET_ROUTE_PREFIX, DASH_ROUTE_PREFIX, f"{ADMIN_ROUTE}/"):
            if path.startswith(prefix):
                return "/" not in path[len(prefix) :]
        if self._section_for_path(path) is not None or self._turned_off_at(path) is not None:
            return True
        return any(entry.page_path == path for entry in self._page_entries.values())

    def _on_history(self, *events):
        """Show the page the browser's Back or Forward button moved to."""
        location = pn.state.location
        if location is None or not location.navigating:
            return
        old = {event.name: event.old for event in events}
        previous = (
            relative_route(location, old.get("pathname", location.pathname)),
            old.get("search", location.search) or "",
        )
        path, search = route_path(), location.search or ""
        if (path, search) == previous:
            return
        if self._has_unsaved_changes(previous[0]):
            # A browser cannot cancel the move, so return to the edits and ask.
            navigate(*previous)
            self._request_navigation(path, search)
            return
        current = self._current_dashboard
        if (
            path == previous[0]
            and current is not None
            and path == f"{ASSET_ROUTE_PREFIX}{current.asset_id}"
        ):
            # Only the mode changed, e.g. Back from edit mode.
            if "edit=true" in search:
                self._show_edit_mode(_edit_view(search))
            else:
                self._show_view_mode()
            return
        # The browser already moved; this only normalises the URL, e.g. drops a trailing slash.
        self._navigate_to(path, search, replace=True)

    def _configure(self, registry: dict[str, RegistryEntry] | None, params: t.Mapping) -> None:
        """Resolve the registry, project, settings and stores, which need no session."""
        # The parameters given in code, which win over the project file's settings.
        self._explicit = frozenset(params)
        if self.auth_config is None:
            self.auth_config = AuthConfig()
        if registry is None:
            registry = build_registry(pathlib.Path(self.project_dir), package=self.package)
        registry = self._with_libraries(registry, self.component_libraries)
        # Restricted before the project file is read, so its sections' loaders see it too.
        self._environ = _restrict_env(
            self.env_allowlist, _project_dirs(self.project, self.project_dir)
        )
        with self._env_scope():
            if self.project is not None:
                self.project = self._load_project(self.project, registry, self.project_dir)
            self._registry = registry
            self._apply_project_settings()
            self._configure_stores()

    def _env_scope(self) -> t.ContextManager[t.Any]:
        """Return a block in which ``${NAME}`` references read this app's environment."""
        return contextlib.nullcontext() if self._environ is None else use_environ(self._environ)

    def _freshness_log(self) -> freshness.FreshnessLog:
        """Return the log of this app's refresh times, see `freshness_log`."""
        own = getattr(self.source_registry, "freshness_log", None)
        if own is None and self.freshness_log is not None:
            return self.freshness_log
        return freshness.log_for(self.source_registry)

    @contextlib.contextmanager
    def _app_scope(self) -> t.Iterator[None]:
        """Run the block as this app outside a session: its environment and its refresh times."""
        with self._env_scope(), freshness.use_log(self._freshness_log()):
            yield

    @classmethod
    def _without_session(
        cls, registry: dict[str, RegistryEntry] | None = None, **params
    ) -> FlowDashApp:
        """Return an app holding only the configuration, built outside any session.

        ``__init__`` is skipped: only the state ``_configure`` sets exists, so
        a subclass that sets attributes in ``__init__`` must not read them
        from ``_configure``, ``_audit_trail`` or ``_settings_project``.
        """
        app = cls.__new__(cls)
        app._settings_path = None
        Viewer.__init__(app, **params)
        app._configure(registry, params)
        with app._env_scope():
            app._apply_project_permissions()
        if app.store is not None:
            cls._migrate_aliases(app.store, app._registry, app.include_builtin_components)
        return app

    @classmethod
    def start_schedules(
        cls,
        project_dir: str | pathlib.Path | None = None,
        registry: dict[str, RegistryEntry] | None = None,
        **params,
    ) -> ReportScheduler | None:
        """Run the scheduled reports and alerts in this process, from when the server starts.

        Takes the parameters given to :meth:`build_routes`. ``flowdash
        serve`` calls it at startup; a host serving the app itself calls it
        once, before or after starting the server, so schedules run without
        waiting for anyone to open the app. Returns None when
        ``schedule_reports`` is off or there is no asset store.
        """
        if not params.get("schedule_reports", cls.param.schedule_reports.default):
            return None
        if project_dir is not None:
            params["project_dir"] = pathlib.Path(project_dir).resolve()
        try:
            app = cls._without_session(registry, **params)
            if app.store is None:
                return None
            return scheduler_for(app._schedule_context(follow_settings=True), replace=True)
        except Exception:
            logger.exception("Could not start the scheduled reports")
            return None

    # ------------------------------------------------------------------
    # Project file settings and the admin view
    # ------------------------------------------------------------------

    def _settings_project(self) -> Project:
        """Return the project the admin view writes: `project`, or the project directory's file.

        Without a project file, the admin view writes ``flowdash.yaml`` in
        the project directory, created on the first save. Without a project
        directory either, it is the working directory, as for ``lumen serve
        --flowdash``; the admin view shows the full path. Every app without a
        project directory in one process shares that file, and its context is
        built from the first such app to read it with the same
        ``mcp_secret_env_vars``. Pass an in-memory `Project`
        as `project` to keep settings out of any file.
        """
        if isinstance(self.project, Project):
            if self.mcp_secret_env_vars is not None:
                self.project.context["mcp_secret_env_vars"] = self._allowed_secret_env_vars()
            return self.project
        path = self._settings_file_path()
        allowed = None if self.mcp_secret_env_vars is None else self._allowed_secret_env_vars()
        key = (str(path), allowed)
        project = _SETTINGS_PROJECTS.get(key)
        if project is None:
            context = self._project_context(self._registry, path.parent)
            if allowed is not None:
                context["mcp_secret_env_vars"] = allowed
            project = _unloaded_project(path, context) if path.is_file() else None
            project = project or Project(key[0], context=context)
            project = _SETTINGS_PROJECTS.setdefault(key, project)
            if self.project_dir is None:
                logger.info(
                    "No project directory given: admin settings are read from and saved to %s.",
                    path,
                )
        return project

    def _settings_file_path(self) -> pathlib.Path:
        if self._settings_path is None:
            directory = (
                self.project_dir if self.project_dir is not None else _working_settings_dir()
            )
            self._settings_path = pathlib.Path(directory).resolve() / PROJECT_FILE
        return self._settings_path

    def _code_setting_source(self, target: str) -> str | None:
        """Return where the parameter *target* names was given in code, or None.

        *target* is a parameter name or a path into a dict parameter, e.g.
        ``"editor_options.mode"``.
        """
        top, *path = target.split(".")
        if top == "auth_config" and path:
            return self._auth_code_fields().get(path[0])
        if top not in self._explicit or top not in self.param:
            return None
        value = getattr(self, top)
        for part in path:
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        source = self.settings_sources.get(top)
        if source is None:
            return f"{top} set in code"
        if source.startswith("-"):
            return f"set with {source}"
        return f"{top} in {source}"

    def _code_setting_value(self, target: str) -> t.Any:
        """Return the value of the parameter, or the entry of a dict parameter, *target* names."""
        top, *path = target.split(".")
        if top == "auth_config" and path:
            return getattr(self._code_auth_config or AuthConfig(), path[0])
        value = getattr(self, top)
        for part in path:
            value = value[part]
        return value

    def _apply_project_settings(self):
        """Use the project file's settings for the parameters not given in code."""
        self._project_editor_options: dict[str, t.Any] = {}
        self._project_page_options: dict[str, t.Any] = {}
        self._project_theme_config: dict[str, t.Any] = {}
        self._project_font: str | None = None
        try:
            project = self._settings_project()
            overrides = project_overrides(
                project, lambda target: self._code_setting_source(target) is not None
            )
            kinds = asset_kinds(project)
        except (ProjectError, OSError) as exc:
            logger.warning("Not using the project file's settings: %s", exc)
            self._use_asset_kinds(frozenset(KINDS))
            self._apply_title()
            return
        self._use_asset_kinds(kinds)
        title = overrides.pop("title", None)
        self._project_title = title if isinstance(title, str) and title.strip() else None
        updates = {}
        for target, value in overrides.items():
            top, *path = target.split(".")
            if top == "editor_options":
                self._project_editor_options[path[0]] = value
            elif top == "page_options" and path[0] == "theme_config":
                nested = value
                for part in reversed(path[1:]):
                    nested = {part: nested}
                self._project_theme_config = _merged(self._project_theme_config, nested)
            elif top == "page_options":
                self._project_page_options[path[0]] = value
            elif top in self.param:
                updates[top] = value
        self._project_font = (
            ((project.get("theme") or {}).get("font_family"))
            if "fontFamily" in self._project_theme_config.get("typography", {})
            else None
        )
        if updates:
            self.param.update(updates)
        self._apply_title()

    def _use_asset_kinds(self, kinds: frozenset[str]):
        """Leave only *kinds* of asset on, in the rail, the editor and its dashboard bar once they exist."""
        changed = kinds != getattr(self, "_asset_kinds", None)
        self._asset_kinds = kinds
        editor = getattr(self, "_editor", None)
        if not changed or editor is None:
            return
        editor.asset_kinds = [kind for kind in KINDS if kind in kinds]
        bar = editor._dashboard_bar
        bar.on_create_report = self._open_create_report_dialog if REPORT_KIND in kinds else None
        bar.on_create_dashboard = (
            self._open_create_dashboard_dialog if DASHBOARD_KIND in kinds else None
        )
        bar.refresh_related()
        self._set_sections(self.sections)
        if hasattr(self, "_shell"):
            self._refresh_sidebar_dashboards()

    def _resolved_title(self) -> str:
        """Return the app's name when code gives none.

        The project file's title comes first, then the title the app is
        served with, then ``default_title``. An empty title counts as none,
        so clearing it in Admin > Theme falls back rather than blanking the
        header and tab.
        """
        return self._project_title or self._fallback_title()

    def _fallback_title(self) -> str:
        """Return the app's name when neither code nor the project file names it."""
        return self._served_title or self.default_title or self.param.title.default

    def _apply_title(self, *_events):
        """Name the app with `_resolved_title` unless code named it."""
        if "title" in self._explicit:
            return
        if self._auto_title is not None and self.title != self._auto_title:
            return
        self.title = self._auto_title = self._resolved_title()

    def _apply_theme(self):
        """Show the theme the project file now sets on this page."""
        self._apply_project_settings()
        page = self._page
        theme_config = _merged(
            _merged({"palette": {"primary": {"main": "#0072B5"}}}, self._project_theme_config),
            self.page_options.get("theme_config"),
        )
        updates = {"theme_config": theme_config}
        for name in ("logo", "dark_theme"):
            if name in self._project_page_options and name not in self.page_options:
                updates[name] = self._project_page_options[name]
        options = {**self._project_page_options, **self.page_options}
        icons = page_icons(
            options.get("favicon"), options.get("apple_touch_icon"), options.get("logo")
        )
        updates["favicon"] = icons.favicon
        updates["apple_touch_icon"] = icons.apple_touch_icon
        following = not self._explicit_color_scheme()
        if not following:
            self._color_scheme.following = False
        page.param.update(updates)
        # Picking "Follow the system" again in the admin resumes following live.
        self._color_scheme.following = following
        self._font_loader.href = font_href(self._project_font)

    def _explicit_color_scheme(self) -> bool:
        """Whether code, the project file or ``?theme=`` fixes the light or dark scheme.

        Without one the page follows the browser's ``prefers-color-scheme``.
        """
        return (
            "dark_theme" in self.page_options
            or "dark_theme" in self._project_page_options
            or pn.config.theme != "default"
        )

    def _project_section(self, name: str) -> dict[str, t.Any]:
        """Return the project file's section *name*, or nothing when it cannot be read."""
        try:
            return dict(self._settings_project().get(name) or {})
        except (ProjectError, OSError) as exc:
            logger.warning("Not using the project file's %s settings: %s", name, exc)
            return {}

    def _auth_code_fields(self) -> dict[str, str]:
        """Return the `AuthConfig` fields given in code, each with where."""
        return auth_code_fields(
            self._code_auth_config, self.settings_sources, "auth_config" in self._explicit
        )

    def _read_permissions(self, strict: bool = False) -> dict[str, t.Any]:
        """Return the project file's permissions as they are now.

        Raises `PermissionsUnavailable` when the file cannot be read and no
        permissions were read from it before, so access is denied rather
        than left to the defaults; with *strict*, whenever it can't be read,
        including a project file this process read that is gone since.
        """
        project = self._settings_project()
        if strict and project.path:
            path = pathlib.Path(project.path)
            try:
                present = file_present(path)
            except OSError as exc:
                raise PermissionsUnavailable(str(exc)) from None
            if present:
                return project_permissions(path, strict=True)
            if file_seen(path):
                # What a deleted file granted no longer counts.
                raise PermissionsUnavailable(f"The project file {path} is gone")
        elif project.path:
            return project_permissions(project.path)
        try:
            return dict(project.get("permissions") or {})
        except ProjectError as exc:
            raise PermissionsUnavailable(str(exc)) from None

    def _apply_project_permissions(self):
        """Layer the project file's permissions under the `auth_config` given in code.

        When they cannot be read, the session is denied: `_permissions_error` says why.
        """
        self._code_auth_config = self.auth_config
        self._permissions_error: str | None = None
        try:
            self._permissions = self._read_permissions()
        except PermissionsUnavailable as exc:
            self._permissions = {}
            self._permissions_error = str(exc)
        if self._permissions:
            self.auth_config = effective_auth_config(
                self.auth_config, self._permissions, self._auth_code_fields()
            )

    def _assistant_still_allowed(self) -> bool:
        """Whether the person still gets the assistant, with the permissions read again.

        Checked before each request, so taking the assistant away applies to
        sessions already open.
        """
        try:
            self._permissions = self._read_permissions()
        except PermissionsUnavailable as exc:
            self._permissions_error = str(exc)
            return False
        return self._permissions_error is None and self._assistant_allowed()

    def _configure_stores(self) -> None:
        """Keep the project database for the ledger and audit log even with named stores."""
        project = self.project if isinstance(self.project, Project) else None
        if project is None and self._settings_file_path().is_file():
            try:
                project = self._settings_project()
            except (ProjectError, OSError) as exc:
                logger.warning("Not reading the project file's database: %s", exc)
        if self.host_storage is not None:
            _refuse_host_storage(project)
            self._database = tuple(self.host_storage)
            self.store = self.host_storage[0]
            return
        config = database_config(self.database_url, project, project_dir=self.project_dir)
        self._database = stores(config) if config is not None else None
        if self.store is None:
            self.store = project_store(project, config, project_dir=self.project_dir)
            if self.store is None and self._database is not None:
                self.store = self._database[0]
        elif isinstance(self.store, RoutingAssetStore):
            directory = project.directory if project and project.path else self.project_dir
            if directory is not None:
                self.store.schedules.migrate(pathlib.Path(directory))

    def _usage_ledger(self) -> UsageLedger:
        """Return the ledger of the models' spend and of who opened the app."""
        if self._database is not None:
            return self._database[1]
        if (
            self.project_dir is None
            and not isinstance(self.project, Project)
            and not self._settings_file_path().is_file()
        ):
            # Opening the app should not write into a directory nobody named. Once an admin has
            # saved settings there, the ledger lives beside them so limits survive a restart.
            return ledger_for(None)
        project = self._settings_project()
        directory = project.directory if project.path else self.project_dir
        return ledger_for(directory)

    def _audit_trail(self) -> AuditTrail:
        """Return the audit log of approvals, tool and model calls and data access."""
        if self.audit_sink is not None:
            return trail_for(None, self.audit_sink)
        if self._database is not None:
            return self._database[2]
        if (
            self.project_dir is None
            and not isinstance(self.project, Project)
            and not self._settings_file_path().is_file()
        ):
            return trail_for(None)
        project = self._settings_project()
        return trail_for(project.directory if project.path else self.project_dir)

    def _audit_asset(self) -> dict[str, t.Any] | None:
        """Return the asset open in this session, as the audit log names it."""
        model = self._current_dashboard
        if model is None:
            return None
        return {"id": model.asset_id, "title": model.title, "kind": model.kind}

    def _audit(self, kind: str, **fields: t.Any) -> dict[str, t.Any]:
        """Log an entry of *kind* by this session's person on the asset open now."""
        return self._audit_trail().record(
            kind, person=self._identity.user, asset=self._audit_asset(), **fields
        )

    def _schedule_store(self) -> ScheduleStore:
        """Return the scheduled reports for the configured asset stores."""
        if isinstance(self.store, RoutingAssetStore):
            return self.store.schedules
        if (
            self.project_dir is None
            and not isinstance(self.project, Project)
            and not self._settings_file_path().is_file()
        ):
            return schedules_for(None)
        project = self._settings_project()
        return schedules_for(project.directory if project.path else self.project_dir)

    def _delivery_channels(self) -> dict[str, DeliveryHook]:
        """Return the channels a schedule can send through, as the project file configures them now."""
        return delivery_channels(delivery_settings(self._settings_project()), self.deliveries)

    #: Editor options that only shape the editor's own UI, left out of a scheduled render.
    _SCHEDULE_UI_OPTIONS = ("toolbar_extra",)

    def _schedule_context(self, follow_settings: bool = False) -> ScheduleContext:
        """Return what a scheduled run needs from this app.

        The scheduler's context comes from an app built outside any session
        (see :meth:`start_schedules`), with *follow_settings*: the project
        file's settings are then read again before each run, so a change to
        ``auth.default_allow`` or the editor options applies to the next run.
        """
        app = self
        trail = self._audit_trail()
        ledger = self._usage_ledger()

        def refresh():
            app._apply_project_settings()
            app.auth_config = app._fresh_auth_config()

        def workspace_groups(user):
            directory = app._user_directory()
            settings = user_directory.access_settings(
                user_directory.users_section(app._settings_project(), strict=True),
                directory.access() if directory else {},
            )
            config = app.auth_config or AuthConfig()
            groups = set(config.user_groups.get(user, ()))
            provider = str(pn.config.oauth_provider or "").strip().lower() or None
            if (
                directory is None
                and settings.mode == user_directory.SIGNED_IN
                and not provider
                and not pn.config.basic_auth
            ):
                return groups
            person = directory.person(user) if directory and "@" in user else None
            if directory and not person:
                if directory.account_refused(provider, login=user):
                    return None
                person = next((p for p in directory.everyone() if p.login == user), None)
            if person and person.active:
                groups.update(person.groups)
            email = person.email if person else (user if "@" in user else None)
            identity = Identity(user=user, oauth_user=user, groups=frozenset(groups))
            admin = user.strip().lower() not in ("", "anonymous", "guest") and is_admin(
                identity, config.admin_groups, app._configured_admins(fresh=True, strict=True)
            )
            decision = user_directory.decide(
                email, settings, person=person, user=user, admin=admin
            )
            return groups if decision.allowed else None

        def email_of(user):
            directory = app._user_directory()
            if directory is None:
                return None
            person = directory.person(user) if "@" in user else None
            person = person or next((p for p in directory.everyone() if p.login == user), None)
            return person.email if person and person.email else None

        def make_editor(identity):
            options = {
                k: v
                for k, v in app.editor_options.items()
                if k not in app._RESERVED_EDITOR_OPTIONS and k not in app._SCHEDULE_UI_OPTIONS
            }
            options.setdefault("project", app._settings_project())
            allow = app._default_allow()
            return app.editor_class(
                components=app._registry,
                store=app.store,
                user=identity.user,
                authorize_component=lambda entry: entry_authorized(
                    entry, identity, default_allow=True, load=False
                ),
                authorize_dashboard=lambda model, access: (
                    access == "view" and may_view(model, identity, default_allow=allow)
                ),
                include_page_dialog=False,
                **{
                    "include_builtin_components": app.include_builtin_components,
                    "settings_class": app.settings_class,
                    **app._project_editor_options,
                    **options,
                    "freshness_log": app._freshness_log(),
                    "notifications": False,
                    "read_only": True,
                },
            )

        return ScheduleContext(
            assets=self.store,
            schedules=self._schedule_store(),
            make_editor=make_editor,
            channels=app._delivery_channels,
            people=ledger.people,
            groups_of=self.user_groups_of,
            workspace_groups=workspace_groups,
            email_of=email_of,
            audit=trail.record,
            default_allow=app._default_allow,
            base_url=lambda: delivery_settings(app._settings_project()).base_url,
            refresh=refresh if follow_settings else None,
            scope=self._app_scope,
        )

    def _start_scheduler(self) -> ReportScheduler | None:
        """Run the scheduled reports in this process if nothing started them at server start.

        The context is built from a copy of this app's configuration, so the
        scheduler holds no reference to this session.
        """
        if not self.schedule_reports or self.store is None:
            return None
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            return None
        store = self._schedule_store()
        scheduler = getattr(store, "_scheduler", None)
        if scheduler is not None and scheduler.context is not None:
            # Scheduled again in case this is a process forked after the server started.
            return scheduler_for(scheduler.context)
        params = {name: getattr(self, name) for name in self._explicit if name in self.param}
        params["store"] = shared_store(self.store)
        try:
            app = type(self)._without_session(self._registry, **params)
            return scheduler_for(app._schedule_context(follow_settings=True))
        except Exception:
            logger.exception("Could not start the scheduled reports")
            return None

    def _first_visit(self) -> bool:
        """Whether this session's user has not opened the app before.

        Their record is kept for `_rail_choice`, so opening a session reads the ledger once.
        """
        try:
            self._person_record = self._usage_ledger().people().get(self._identity.user)
        except OSError:
            return False
        return self._person_record is None

    def _project_is_new(self) -> bool:
        try:
            return project_is_new(self._settings_project())
        except (ProjectError, OSError):
            return False

    def _note_visit(self):
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            return
        try:
            self._usage_ledger().see(
                self._identity.user,
                self._identity.groups,
                provider_groups=self._identity.provider_groups,
            )
        except OSError as exc:
            logger.warning("Could not note the visit of %s: %s", self._identity.user, exc)

    def _configured_admins(self, fresh: bool = False, strict: bool = False) -> list[str]:
        """Return the admins the project file (``general.admins``) and the server (``FLOWDASH_ADMINS``) name.

        With *strict*, a project file that can't be read raises rather than naming no one.
        """
        try:
            admins = project_admins(self._settings_project(), fresh=fresh, strict=strict)
        except (ProjectError, OSError):
            if strict:
                raise
            admins = []
        return [*admins, *user_directory.env_admins()]

    def _admin_now(self) -> bool:
        """Whether this session's person is an admin, by every admin source as it is now.

        The admins named in the project file and the permissions are read
        again, strictly, and the person's groups built again from their
        sign-in under the permissions as they are now, with the directory's
        groups read again: an admin or a group taken away since, a grant
        the configuration no longer trusts, or a source that can't be read
        gives no admin rights.
        """
        try:
            admins = self._configured_admins(fresh=True, strict=True)
            if is_admin(self._identity, (), admins) or self._directory_admin():
                return True
            config = self._fresh_auth_config()
            if not config.admin_groups:
                return False
            identity = self._fresh_identity(config)
        except Exception:
            logger.exception("Could not read the admins; %s is not admin", self._identity.user)
            return False
        return is_admin(identity, config.admin_groups, ())

    def _fresh_auth_config(self) -> AuthConfig:
        """Return the `AuthConfig` as the code and the permissions, read strictly, give it now.

        Raises `PermissionsUnavailable` when the permissions can't be read:
        what was read before is never used in their place.
        """
        return effective_auth_config(
            self._code_auth_config, self._read_permissions(strict=True), self._auth_code_fields()
        )

    def _fresh_admin_groups(self) -> frozenset[str]:
        """Return the admin groups as the code and the permissions have them now; raises like `_fresh_auth_config`."""
        return self._fresh_auth_config().admin_groups

    def _session_gate(self) -> user_directory.AccessGate | None:
        """Return the sign-in gate of the mount this session's app is served on."""
        if self._mount is not None:
            return user_directory.mount_gate(self._mount)
        return user_directory.installed_gate()

    def _fresh_identity(self, config: AuthConfig) -> Identity:
        """Return this session's identity with its groups built again under *config*.

        The directory's groups are read again; raises
        `~panel_flowdash.users.DirectoryUnavailable` when they can't be.
        """
        identity = self._identity
        gate = self._session_gate()
        directory = None
        if gate is not None and identity.oauth_user is not None and pn.config.oauth_provider:
            directory = gate.groups_for(identity.user_info, identity.oauth_user, strict=True)
        return regroup(identity, config, directory)

    def _directory_admin(self, identity: Identity | None = None) -> bool:
        """Whether the user directory makes this session's verified email an active admin."""
        identity = identity or self._identity
        if identity.oauth_user is None or not pn.config.oauth_provider:
            return False
        info = identity.user_info or {}
        if user_directory.email_unverified(info):
            return False
        email = user_directory.signed_in_email(info, identity.oauth_user, pn.config.oauth_provider)
        if not email:
            return False
        try:
            directory = self._user_directory()
            person = directory.person(email) if directory is not None else None
        except Exception:
            logger.exception("Could not read whether %s is an admin in the user directory", email)
            return False
        return person is not None and person.active and person.role == user_directory.ADMIN

    def _admins_may_exist(self) -> bool:
        """Whether any admin source names an admin, or one can't be read, so no admin link is shown."""
        try:
            in_file = project_admins(self._settings_project(), fresh=True, strict=True)
            return bool(in_file) | self._other_admins_exist(strict=True)
        except Exception:
            logger.exception("Not showing the admin link: the admins can't all be read")
            return True

    def _other_admins_exist(self, strict: bool = False) -> bool:
        """Whether admins exist outside the project file.

        When it can't be told, True (failing closed), or with *strict* the error.
        """
        try:
            # Every source is read, so one that can't be is never skipped.
            found = [
                bool(user_directory.env_admins()),
                bool(self._fresh_admin_groups()),
                bool(user_directory.directory_admins(self._user_directory())),
            ]
            return any(found)
        except Exception:
            if strict:
                raise
            logger.exception("Could not tell whether admins exist")
            return True

    def _user_directory(self, create: bool = False) -> user_directory.UserDirectory | None:
        """Return the people, invites and access settings of the project (see `panel_flowdash.users`).

        Without *create*, a project keeping them in its own file has none until
        something is written. Raises `~panel_flowdash.users.DirectoryUnavailable`
        when one is configured but can't be opened.
        """
        try:
            project = self._settings_project()
        except (ProjectError, OSError) as exc:
            raise user_directory.DirectoryUnavailable(
                f"The project file can't be read: {exc}"
            ) from exc
        return user_directory.directory_for(
            project,
            database_url=self.database_url or None,
            project_dir=self.project_dir,
            create=create,
        )

    def _on_admin_token(self, event):
        """Make whoever opened the admin link an admin, now and on every later start."""
        if not event.new:
            return
        token, self._token_exchange.token = event.new, ""
        try:
            self._claim_admin(token)
        except Exception as exc:
            # Raised from here, Panel would log the event, token included.
            logger.error("Could not use the admin link: %s", type(exc).__name__)
            self._notify("error", "The admin link could not be used. See the server log.")

    def _claim_admin(self, token: str):
        location = pn.state.location
        if location is not None and "token=" in (location.hash or ""):
            # Otherwise the next navigation would write the fragment back into the address bar.
            location.hash = ""
        if not self._admin_possible:
            logger.warning("Refused an admin link opened without sign-in from another machine.")
            self._notify(
                "error",
                "Without sign-in the admin link works only in a browser on the machine that "
                "runs the server.",
            )
            return
        entry = admin_entry(self._identity)
        user = self._identity.user if entry else None
        project = self._settings_project()
        new_project = project_is_new(project)
        try:
            outcome = claim_admin(
                project,
                entry,
                token,
                self._fresh_admin_groups,
                other_admins=lambda: self._other_admins_exist(strict=True),
            )
        except (ProjectError, OSError) as exc:
            logger.warning("Could not record %s as an admin: %s", user, exc)
            user = None
            self._notify("warning", f"You're admin until the server restarts: {error_text(exc)}")
        else:
            if outcome == "invalid":
                logger.warning("Refused an admin link with a wrong or used token.")
                self._notify("error", "This admin link is not valid or was already used.")
                return
            if outcome == "unreadable":
                self._notify(
                    "error",
                    "The admins can't all be read, so the admin link can't be used yet. "
                    "See the server log.",
                )
                return
            if outcome == "taken":
                logger.warning("Refused an admin link: the project already has admins.")
                self._notify(
                    "error",
                    "This project already has admins. Ask one of them to add you under "
                    "Admin, General.",
                )
                return
            if user:
                self._notify("success", f"{user} is now an admin of this project.")
        # Someone with a name is recorded in `general.admins` and checked there like any
        # admin; only a session without one stays admin through the token alone.
        self._admin_by_token = user is None
        was_admin = self._is_admin
        self._is_admin = True
        if not was_admin and self._shell is not None:
            self._shell.refresh()
        if not was_admin:
            self._editor._sync_tile_actions()
        if new_project:
            # The first admin of a project with no settings yet is walked through setup.
            self._navigate_to(f"{ADMIN_ROUTE}/{SETUP_SECTION}")
        elif not was_admin and location is not None and route_path().startswith(ADMIN_ROUTE):
            pn.state.execute(self._load_page_layout)

    @property
    def is_admin(self) -> bool:
        """Whether this session administers the project (cached per session).

        Use this for showing or hiding UI. Before performing a privileged write
        or admin action, re-check with :meth:`still_admin`, which re-reads the
        project file and permissions.
        """
        return bool(self._is_admin)

    def still_admin(self) -> bool:
        """Whether this session is still an admin, with the project file read again.

        A settings view a project section adds (``settings_view``) that
        saves on its own asks this before every save.
        """
        return self._still_admin()

    @property
    def editor(self) -> FlowDash | None:
        """The session's dashboard editor, None until the app has built it."""
        return getattr(self, "_editor", None)

    @property
    def overlay(self) -> pn.Column:
        """A layout for overlays an embedder adds, such as their own dialogs.

        Laid out beside the main content of every page, in the page's palette
        rather than the header's, so a `pn.ui.Dialog` appended here opens over
        the page and follows the light and dark theme. Unlike `page_dialog()`,
        whose content components replace, what is appended here stays across
        navigation and keeps its own state. Content that is not modal, such as
        a banner, appears at the bottom of the page's main area.
        """
        return self._overlay

    @property
    def identity(self) -> Identity | None:
        """Who the session is signed in as (see `auth_config`), None until the app has resolved it."""
        return getattr(self, "_identity", None)

    @property
    def agent_session(self) -> AgentSession | None:
        """The session's assistant: its runners, drawer and approval policy; None without an agent."""
        return getattr(self, "_agent_session", None)

    @property
    def lineage(self) -> LineageIndex | None:
        """What every stored asset reads and what uses each source, table, component and asset.

        Shared by every session with the same `lineage_reads` hook and
        rebuilt after the store changes; None without a store. A host's
        catalog reads its "Used by" from it, e.g.
        ``app.lineage.used_by_table("sales", "orders")``.
        """
        if self.store is None:
            return None
        entries = self._component_entries if self.editor is not None else {}
        aliases = {
            alias: cid for cid, entry in entries.items() for alias in entry.metadata.aliases
        }
        return lineage_index(self.store, self.lineage_reads, aliases)

    @property
    def default_allow(self) -> bool:
        """Whether pages, components and data without access rules are open to everyone."""
        return self._default_allow()

    def notify(self, severity: str, message: str, duration: int = 3000) -> None:
        """Show *message* to the person, e.g. ``notify("success", "Saved.")``, or log it.

        *severity* is ``"success"``, ``"info"``, ``"warning"`` or ``"error"``.
        Without a notification area, e.g. in a session that has none, the
        message is logged; with `notifications` off it is dropped.
        """
        self._notify(severity, message, duration=duration)

    def navigate(self, url: str) -> None:
        """Go to *url*: a route of the app in place, an ``http(s)://`` link in the browser."""
        self._navigate_url(url)

    def settings_project(self) -> Project:
        """Return the project the admin view writes: `project`, or the project directory's file.

        Without a project file it is ``flowdash.yaml`` in the project
        directory, or the working directory without one, created on the
        first save.
        """
        return self._settings_project()

    def assistant_allowed(self) -> bool:
        """Whether the person still gets the assistant, with the permissions read again."""
        return self._assistant_still_allowed()

    def _authorize_admin(self, *, fresh: bool = False) -> bool:
        """Whether this session is an admin: as found when it started, or with *fresh* as now.

        The editor's node menus ask on every edit, so only an action about to
        run re-reads the permissions and the project file.
        """
        if fresh:
            return self._still_admin()
        return self._is_admin and self._admin_possible

    def _still_admin(self) -> bool:
        """Whether this session is still an admin, with the project file read again.

        Asked before every admin save and action, so an admin removed
        meanwhile cannot finish one from a page they still have open.
        """
        if not (self._is_admin and self._admin_possible):
            return False
        if self._admin_by_token:
            return True
        return self._admin_now()

    def _admin_authority(self) -> bool:
        """Whether the Admin page may build or show a section, retiring the session of a demoted admin."""
        if self._access_ended:
            return False
        if self._still_admin():
            return True
        self._retire_session()
        return False

    #: Seconds between the access checks of a signed-in session the browser sends nothing from.
    _ACCESS_RECHECK = 15

    def _watch_access(self):
        """Check a signed-in session's access before anything its browser sends, and periodically.

        The session's groups are built again first, as the checks build
        them, so only a change made since counts as one.
        """
        doc = pn.state.curdoc
        if (
            doc is None
            or doc.session_context is None
            or self._identity.oauth_user is None
            or shared_password_sign_in()
        ):
            return
        try:
            self._identity = self._fresh_identity(self._fresh_auth_config())
        except Exception:
            logger.exception("Could not read %s's groups", self._identity.user)
        self._access_watched = True
        self._guard_document(doc)
        pn.state.add_periodic_callback(self._check_access, period=self._ACCESS_RECHECK * 1000)

    def _guard_document(self, doc):
        """Check access before anything the browser sends reaches a model of *doc*.

        Bokeh applies every change and event from the browser through the
        document's ``apply_json_patch``. Panel replaces that handler when it
        renders the app, wrapping the class's method, so the guard wraps
        whatever handler is in place and is installed again once the page is
        rendered and on every periodic check.
        """
        if self._document_guarded(doc):
            return
        inner = doc.__dict__.get("apply_json_patch")
        if inner is None:
            # A bound method would keep the Document alive in a cycle.
            method, ref = type(doc).apply_json_patch, weakref.ref(doc)

            def inner(*args, **kwargs):
                document = ref()
                return None if document is None else method(document, *args, **kwargs)

        @wraps(inner)
        def guarded(*args, **kwargs):
            if not self._may_act():
                return None
            return inner(*args, **kwargs)

        guarded._flowdash_guard = weakref.ref(self)  # type: ignore[attr-defined]
        doc.apply_json_patch = guarded

    def _document_guarded(self, doc) -> bool:
        """Whether this session's guard is *doc*'s handler of what the browser sends."""
        guard = getattr(doc.__dict__.get("apply_json_patch"), "_flowdash_guard", None)
        return guard is not None and guard() is self

    def _may_act(self) -> bool:
        """Whether this session may still act on what its browser sends, ending it if not.

        Access that can't be checked, e.g. permissions or a directory that
        can't be read, ends it too, in place, with a reload to try again.
        """
        if self._access_ended:
            return False
        if not self._access_watched:
            return True
        try:
            return self._still_let_in()
        except Exception as exc:
            # The notice says no more: the error can name the server's files and internals.
            logger.error(
                "Could not check %s's access; ending the session: %s\n%s",
                self._identity.user,
                error_text(exc),
                redact_secrets("".join(traceback.format_exception(exc))),
            )
            self._retire_session(
                notice="**Your access can't be checked right now.** Reload the page to try again, "
                "or ask an administrator to check the server log."
            )
            return False

    def _still_let_in(self) -> bool:
        """Whether this session's person is still let in, with the groups and admin rights it was built for.

        A refusal by the sign-in gate ends the session and sends the
        browser to the refusal page. A group or the admin rights taken away
        retire it, and the reload builds a session for who the person is
        now; so does a group added. Raises when the groups can't be read.
        """
        if self._access_ended:
            return False
        gate = self._session_gate()
        with gate.one_check() if gate is not None else nullcontext():
            return self._check_still_let_in(gate)

    def _check_still_let_in(self, gate: user_directory.AccessGate | None) -> bool:
        identity = self._identity
        if gate is not None and identity.oauth_user is not None and pn.config.oauth_provider:
            decision = gate.check(identity.user_info, identity.oauth_user)
            if not decision.allowed:
                gate.refuse(decision, identity.oauth_user)
                self._end_session(gate)
                return False
        if not self._refresh_groups():
            return False
        if self._is_admin and not self._still_admin():
            # Admin views were built for an admin: none of them is shown again.
            self._retire_session()
            return False
        return True

    def _refresh_groups(self) -> bool:
        """Give this session's identity the groups its person has now; False when they changed.

        Any change retires the session and reloads the page: its pages,
        callbacks and choices were authorized for the old groups, and a group
        added can deny a page (``deny_groups``) as well as grant one. Raises
        when they can't be read.
        """
        config = self._fresh_auth_config()
        fresh = self._fresh_identity(config)
        changed = (
            fresh.groups != self._identity.groups
            or config.default_allow != self._default_allow()
            or config.admin_groups
            != (self.auth_config.admin_groups if self.auth_config else frozenset())
        )
        self._identity = fresh
        if changed:
            self._retire_session()
            return False
        return True

    def _check_access(self):
        """End the session of someone whose access was taken away while their browser sent nothing."""
        doc = pn.state.curdoc
        if doc is not None and not self._access_ended and not self._document_guarded(doc):
            logger.warning("The access guard of a session was replaced; installing it again")
            self._guard_document(doc)
        self._may_act()

    def _end_session(self, gate: user_directory.AccessGate):
        """End the session of someone the sign-in gate refuses and send them to the refusal page."""
        self._retire_session(f"{gate.url_prefix}{user_directory.NO_ACCESS_ROUTE}")

    def _retire_session(self, pathname: str | None = None, *, notice: str | None = None):
        """Stop this session for good: apply nothing more the browser sends and run no more work.

        The page is cleared and the browser sent to *pathname*, or, without
        a *notice* to show in its place, reloads the page for a new session
        built for who the person is now.
        """
        if self._access_ended:
            return
        self._access_ended = True
        self._admin_page = None
        # A page still loading must not put its content back on the cleared page.
        self._nav_generation += 1
        if self._main_task is not None and not self._main_task.done():
            self._main_task.cancel()
        self._main_task = None
        self._end_navigation(self._loading_navigation)
        doc = pn.state.curdoc
        if doc is not None:
            for periodic in list(pn.state._periodic.get(doc, ())):
                try:
                    periodic.stop()
                except Exception:
                    logger.warning(
                        "Could not stop a retired session's periodic callback", exc_info=True
                    )
            for callback in list(doc.session_callbacks):
                try:
                    doc.callbacks.remove_session_callback(callback)
                except ValueError:
                    # Removed already, by stopping its periodic callback above.
                    pass
        try:
            self._content_wrapper = self._shown_page = None
            self._page.sidebar = []
            self._page.main = [alert_pane(notice, alert_type="danger")] if notice else []
        except Exception:
            logger.exception("Could not clear the page of a retired session")
        location = pn.state.location
        if location is None or notice:
            return
        if pathname is not None:
            location.param.update(pathname=pathname, search="", hash="")
        location.reload = True

    def _on_admin_saved(self, section: str):
        if section == "theme":
            self._apply_theme()
        elif section == "general":
            try:
                self._use_asset_kinds(asset_kinds(self._settings_project()))
            except (ProjectError, OSError):
                logger.debug("Could not read the kinds of asset turned on", exc_info=True)

    def _show_admin_section(self, section: str):
        self._navigate_to(f"{ADMIN_ROUTE}/{section}")

    def _setup_wizard(self) -> SetupWizard:
        """Return the setup wizard, a new one unless it is open already."""
        if self._wizard is None:
            self._wizard = SetupWizard(
                self, self._settings_project(), on_close=self._close_setup_wizard
            )
        return self._wizard

    def _close_setup_wizard(self, finished: bool):
        wizard, self._wizard = self._wizard, None
        if finished and wizard is not None:
            for section in wizard.written:
                self._on_admin_saved(section)
            # Its forms show what the file had before setup.
            self._admin_page = None
            self._navigate_to("/")
        else:
            self._navigate_to(f"{ADMIN_ROUTE}/general")

    def _hidden_admin_sections(self) -> set[str]:
        """Return admin section names omitted from ``/admin`` navigation."""
        names = set(self.admin_hidden_sections) | set(self.admin_section_redirects)
        return {OLD_SECTION_NAMES.get(name, name) for name in names}

    def _allowed_stdio_commands(self) -> tuple[tuple[str, ...], ...]:
        """Return the allowlisted argv prefixes for file/UI stdio MCP servers."""
        from panel_flowdash.mcp import allowed_stdio_commands

        return allowed_stdio_commands(self.mcp_stdio_commands)

    def _allowed_stdio_env(self) -> frozenset[str]:
        """Return the allowlisted environment variable names for file/UI stdio MCP servers."""
        from panel_flowdash.mcp import allowed_stdio_env

        return allowed_stdio_env(self.mcp_stdio_env)

    def _allowed_secret_env_vars(self) -> tuple[str, ...]:
        """Return the allowlisted ``${VAR}`` patterns/names for ``mcp:`` secrets."""
        from panel_flowdash.mcp import allowed_secret_env_vars

        return allowed_secret_env_vars(self.mcp_secret_env_vars)

    def _mcp_configs(self) -> list:
        """Return all configured MCP servers from code and ``flowdash.yaml``."""
        from panel_flowdash.mcp import configured_servers

        return list(configured_servers(self._settings_project(), self).values())

    def _oauth_manager(self):
        """Return the process-shared :class:`OAuthTokenManager` for this app, or None."""
        if self.oauth_manager is not None:
            return self.oauth_manager
        from panel_flowdash.database import oauth_store
        from panel_flowdash.oauth import OAuthError, oauth_manager_for

        project = self._settings_project()
        db_cfg = database_config(self.database_url, project, project_dir=self.project_dir)
        directory = project.directory if project.path else self.project_dir
        try:
            if db_cfg is not None:
                return oauth_manager_for(None, store=oauth_store(db_cfg))
            return oauth_manager_for(directory) if directory is not None else None
        except (ImportError, OAuthError) as exc:
            logger.warning("OAuth MCP servers are unavailable: %s", exc)
            return None

    def _agent_tools(self) -> list:
        """Return the `AgentTools` of `agent_toolsets`, `agent_instructions` and the component libraries."""
        from panel_flowdash.agent.extensions import AgentTools, library_agent_tools

        tools = list(self._agent_toolsets)
        for name in self.component_libraries:
            try:
                tools += library_agent_tools(name)
            except Exception:
                logger.exception("The agent tools of component library %r cannot be used", name)
        if self.agent_instructions:
            tools.append(AgentTools(instructions=self.agent_instructions))
        return tools

    def _tool_authorized(self, tool_name: str) -> bool:
        """Evaluate `tool_authorize` dynamically for the session's identity (fail closed)."""
        hook = self.tool_authorize
        if hook is None:
            return True
        try:
            return bool(hook(self._identity, tool_name))
        except Exception:
            logger.exception("tool_authorize failed for %r; denying tool", tool_name)
            return False

    def _admin_view(self, pathname: str):
        """Return the admin page showing the section *pathname* names, or a refusal."""
        if not self._admin_possible:
            return admin_needs_this_machine(on_home=partial(self._request_navigation, "/"))
        if not self._is_admin or self._access_ended:
            return self._access_denied_view("Admin")
        if not self._still_admin():
            # Nothing built for an admin is shown again, and the reload builds a session without it.
            self._retire_session()
            return self._access_denied_view("Admin")
        if pathname.strip("/") == f"{ADMIN_ROUTE}/{SETUP_SECTION}".strip("/"):
            return self._setup_wizard()
        if self._admin_page is None:
            self._admin_page = AdminPage(
                self,
                self._settings_project(),
                on_select=self._show_admin_section,
                on_saved=self._on_admin_saved,
                authorize=self._admin_authority,
            )
            self._admin_page.param.watch(self._sync_leave_page_guard, "dirty")
        section = pathname[len(ADMIN_ROUTE) :].strip("/") or None
        self._admin_page.show(section)
        return self._admin_page

    def _set_sidebar_views(self, views: list):
        self._sidebar_views = list(views)
        self._sync_page_sidebar()

    def _sync_page_sidebar(self, *_events):
        self._page.sidebar = [*self.sidebar, *self._sidebar_views]

    # ------------------------------------------------------------------
    # Sidebar navigation sections
    # ------------------------------------------------------------------

    def _sidebar_context(self, section: SidebarSection) -> SidebarContext:
        """Build the :class:`SidebarContext` passed to *section*'s callbacks."""
        return SidebarContext(app=self, user=self._identity, section=section)

    @staticmethod
    def _validate_section_routes(
        sections: t.Iterable[SidebarSection],
        page_entries: t.Mapping[str, RegistryEntry],
    ) -> None:
        """Reject section routes that clash with registry page sections or with each other."""
        page_prefixes = {
            entry.page_path.strip("/").split("/", 1)[0]
            for entry in page_entries.values()
            if entry.page_path.strip("/")
        }
        reserved = {user_directory.NO_ACCESS_ROUTE, user_directory.INVITE_ROUTE}
        for prefix in page_prefixes:
            if f"/{prefix}" in reserved:
                raise ValueError(f"The route '/{prefix}' is reserved for the sign-in pages.")
        seen_routes: dict[str, str] = {}
        for section in sections:
            if not section.route:
                continue
            top = section.route.split("/", 1)[0]
            if f"/{top}" in reserved:
                raise ValueError(
                    f"The route '/{section.route}' is reserved for the sign-in pages."
                )
            if f"/{top}" in LAUNCHER_ROUTES:
                raise ValueError(
                    f"SidebarSection {section.id!r} route {section.route!r} clashes with "
                    f"the launcher at {'/' + top!r}."
                )
            if top in page_prefixes:
                raise ValueError(
                    f"SidebarSection {section.id!r} route {section.route!r} clashes with "
                    f"registry page section {top!r}."
                )
            for existing_route, existing_id in seen_routes.items():
                if (
                    section.route == existing_route
                    or section.route.startswith(f"{existing_route}/")
                    or existing_route.startswith(f"{section.route}/")
                ):
                    raise ValueError(
                        f"SidebarSection {section.id!r} route {section.route!r} overlaps with "
                        f"section {existing_id!r} route {existing_route!r}."
                    )
            seen_routes[section.route] = section.id

    def _normalize_sections(self, sections: t.Iterable[SidebarSection]) -> list[SidebarSection]:
        """Keep the built-in sections, dedupe by id (last wins) and sort by ``order``."""
        by_id: dict[str, SidebarSection] = {}
        if self._include_dashboards_section:
            by_id[DASHBOARDS_SECTION_ID] = dashboards_section()
        if self._include_reports_section:
            by_id[REPORTS_SECTION_ID] = reports_section()
        by_id[CHATS_SECTION_ID] = chats_section()
        for section in sections:
            by_id[section.id] = section
        # The built-in sections of kinds turned off, also when `sections` still holds them.
        if not self._kind_on(DASHBOARD_KIND):
            by_id.pop(DASHBOARDS_SECTION_ID, None)
        if not self._kind_on(REPORT_KIND):
            by_id.pop(REPORTS_SECTION_ID, None)
        if not self._lists_chats():
            by_id.pop(CHATS_SECTION_ID, None)
        ordered = sorted(by_id.values(), key=lambda s: s.order)
        self._validate_section_routes(ordered, self._page_entries)
        return ordered

    def _set_sections(self, sections: t.Iterable[SidebarSection]):
        normalized = self._normalize_sections(sections)
        self._normalizing_sections = True
        try:
            self.sections = normalized
        finally:
            self._normalizing_sections = False
        if getattr(self, "_shell", None) is not None:
            self._shell.refresh()

    def _init_sections(self):
        """Register the built-in navigation sections alongside any user-supplied sections."""
        self._normalizing_sections = False
        self._include_dashboards_section = True
        self._include_reports_section = True
        self._set_sections(self.sections)

    def _on_sections_changed(self, event):
        if self._normalizing_sections:
            return
        try:
            self._set_sections(event.new)
        except Exception:
            self._normalizing_sections = True
            try:
                self.sections = event.old
            finally:
                self._normalizing_sections = False
            raise

    def _on_home_dashboard_changed(self, _event):
        self.refresh_sections("dashboards")

    def add_section(self, section: SidebarSection) -> SidebarSection:
        """Register a :class:`~panel_flowdash.SidebarSection` on this app.

        If a section with the same ``id`` is already registered, it is
        replaced. Sections are ordered by their ``order`` key and the
        navigation rail and narrow-screen drawer (when ``nav_variant="rail"``)
        refresh immediately. Note that a routed section added after startup
        works for in-session navigation only; pass routed sections to
        :meth:`build_routes` so direct loads and browser reloads resolve.
        """
        if not isinstance(section, SidebarSection):
            raise TypeError(f"section must be a SidebarSection, got {type(section).__name__}.")
        if section.id == DASHBOARDS_SECTION_ID:
            self._include_dashboards_section = True
        if section.id == REPORTS_SECTION_ID:
            self._include_reports_section = True
        self._set_sections([*self.sections, section])
        return section

    def remove_section(self, section_id: str) -> SidebarSection | None:
        """Remove the section with id *section_id*, returning it or ``None`` if absent."""
        removed = next((s for s in self.sections if s.id == section_id), None)
        if removed is not None:
            if section_id == DASHBOARDS_SECTION_ID:
                self._include_dashboards_section = False
            if section_id == REPORTS_SECTION_ID:
                self._include_reports_section = False
            self._set_sections([s for s in self.sections if s.id != section_id])
        return removed

    def refresh_sections(self, section_id: str | None = None) -> None:
        """Re-fetch cached sidebar items and update the navigation rail and drawer.

        Pass *section_id* to refresh a single section, or ``None`` to refresh
        every registered section. No-op when ``nav_variant != "rail"`` or when
        *section_id* is not registered.
        """
        if self._shell is None:
            return
        if section_id is not None and not any(s.id == section_id for s in self.sections):
            return
        self._shell.refresh(section_id)

    def _section_for_path(self, pathname: str) -> tuple[SidebarSection, str] | None:
        """Return ``(section, subpath)`` for a section serving *pathname*, or ``None``."""
        normalized = pathname.strip("/")
        if not normalized:
            return None
        for section in self.sections:
            if not section.route:
                continue
            if normalized == section.route:
                return section, ""
            prefix = f"{section.route}/"
            if normalized.startswith(prefix):
                return section, normalized[len(prefix) :]
        return None

    async def _call_section_view(self, section: SidebarSection, ctx: SidebarContext, subpath: str):
        view = section.view
        assert view is not None
        result = (
            await view(ctx, subpath) if inspect.iscoroutinefunction(view) else view(ctx, subpath)
        )
        if isinstance(result, pn.viewable.Viewer):
            return panel_viewer(result)
        return pn.panel(result)

    @staticmethod
    def _render_error_pane(exc: Exception):
        """Format an unhandled page or sidebar section error as an alert pane."""
        err_name = type(exc).__name__
        return alert_pane(
            f"**{err_name}**: {escape_markdown(error_text(exc))}\n<hr>\n"
            f"<pre> {escape_html(redact_secrets(traceback.format_exc()))}</pre>\n",
            alert_type="danger",
            styles={"color": "black"},
        )

    async def _render_section_view(self, section: SidebarSection, subpath: str):
        ctx = self._sidebar_context(section)
        if section.visible is not None:
            try:
                allowed = bool(section.visible(ctx))
            except Exception:
                logger.exception(
                    "SidebarSection %r visible predicate failed; denying route access", section.id
                )
                allowed = False
            if not allowed:
                return self._access_denied_view(section.label)
        # A section moving between its own paths keeps its page on screen, as a
        # loading placeholder in its place would remount it.
        shown = self._shown_page
        loading = (
            nullcontext()
            if shown is not None and shown[0] == section.id and self._page.main is shown[1]
            else self._loading_screen()
        )
        try:
            async with loading:
                return await self._run_navigation_task(
                    self._call_section_view(section, ctx, subpath)
                )
        except Exception as exc:
            logger.exception("Error rendering sidebar section %r at %r", section.id, subpath)
            return self._render_error_pane(exc)

    def _header_sx(self) -> dict:
        """Return the page's ``sx``, making room for a dashboard's actions in the top bar."""
        header_sx = {
            None: {},
            "chat": {},
            "view": DASHBOARD_HEADER_SX,
            "edit": DASHBOARD_EDIT_HEADER_SX,
        }
        base = self._page_sx
        if self._header_trail:
            base = _merged(base, TRAIL_HEADER_SX)
        return {**base, **header_sx[self._dashboard_header]}

    def _set_header_trail(self, trail: bool):
        """Let the breadcrumb take the logo's place on a phone while it shows a trail."""
        if self._header_trail != trail:
            self._header_trail = trail
            self._sync_page_sx()

    def _sync_page_sx(self):
        if getattr(self, "_page", None) is not None and self._page.sx != (sx := self._header_sx()):
            self._page.sx = sx

    def _set_dashboard_header(self, mode: str | None):
        """Make room in the top bar for the dashboard's "view" or "edit" actions, or None.

        A ``"chat"`` has no actions there: its own bar holds them, and its
        composer is where to ask, so the assistant's toggle is left out.
        """
        self._dashboard_header = mode
        self._sync_page_sx()
        palette = getattr(self, "_command_palette", None)
        if palette is not None:
            palette._sync_shortcuts()

    def _begin_navigation(self) -> int:
        """Start a navigation, superseding the one in flight, and return its generation."""
        self._nav_generation += 1
        if self._main_task is not None and not self._main_task.done():
            self._main_task.cancel()
        self._main_task = None
        # Full screen belongs to the dashboard on screen, not to the next page.
        self._editor.fullscreen = False
        # A dialog opened by the previous page's components must not outlive it,
        # nor an unanswered confirmation act on components that are being replaced.
        for dialog in self._page_dialogs:
            dialog.open = False
        return self._nav_generation

    def _is_current_navigation(self, generation: int) -> bool:
        return generation == self._nav_generation

    async def _run_navigation_task(self, coroutine):
        """Await *coroutine* as a task that the next navigation cancels.

        Returns ``None`` if it was cancelled by a newer navigation. If the task
        awaiting it is cancelled itself, e.g. when the session is torn down,
        the cancellation propagates. Once the session is retired, an error
        the page raises is logged with credentials masked and ``None`` returned.
        """
        task = asyncio.create_task(coroutine)
        self._main_task = task
        try:
            return await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return None
        except Exception as exc:
            if not self._access_ended:
                raise
            self._log_retired_failure(exc)
            return None

    @staticmethod
    def _log_retired_failure(exc: BaseException) -> None:
        # Not logger.exception: the traceback can carry credentials, so only the masked text is logged.
        logger.debug(
            "A retired session's page failed to load: %s",
            redact_secrets("".join(traceback.format_exception(exc))),
        )

    @asynccontextmanager
    async def _loading_screen(self, delay: float = 0.5):
        """Show a loading placeholder if the block takes longer than *delay* seconds."""
        generation = self._nav_generation

        async def _show_after_delay():
            await asyncio.sleep(delay)
            if not self._is_current_navigation(generation):
                return
            self._page.main = [
                self._nav_content(LoadingSkeleton()),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
                self._share_dialog_host,
            ]

        task = asyncio.create_task(_show_after_delay())
        try:
            yield
        finally:
            task.cancel()

    def _page_wrapper(self, content):
        """Return the column a section's or page's *content* is shown in.

        Content shown again keeps its column: a new column around the same
        content would remount it in the browser, e.g. when a section's view
        updates one page in place for each of its paths, as Admin does.
        """
        wrapper = self._content_wrapper
        if wrapper is None or len(wrapper.objects) != 1 or wrapper.objects[0] is not content:
            wrapper = self._content_wrapper = pn.ui.Column(content, sizing_mode="stretch_width")
        return wrapper

    def _nav_content(self, content):
        """Wrap page content with the navigation rail or docked nav drawer.

        In the 'menubar' and 'rail' variants navigation lives in the page
        header and rail, so the content is returned as-is; in the 'left'/'right'
        variants it is paired with the docked drawer on that side. With an
        agent, its drawer is docked on the right.
        """
        if self.nav_variant in ("left", "right"):
            objects = [self._nav_drawer, content]
            if self.nav_variant == "right":
                objects.reverse()
            # One Row for every page: a new Row around the same content, as on
            # a switch between admin sections, would remount it in the browser.
            if list(map(id, self._nav_row.objects)) != list(map(id, objects)):
                self._nav_row.objects = objects
            content = self._nav_row
        if self._agent_session is not None:
            content = self._agent_session.dock(content)
        return content

    def _routing_groups(self, user_id: str) -> frozenset[str]:
        """Use the signed-in creator even when creating on another user's behalf."""
        groups = self._fresh_identity(self._fresh_auth_config()).groups
        return groups | {"admins"} if self._still_admin() else groups

    @staticmethod
    @cache
    def _accepted_injected_params(app):
        if inspect.isclass(app) and issubclass(app, pn.viewable.Viewer):
            # An editor's `context` holds the host's resources, not where it is shown.
            names = ("config", "executor", "instance_config") + (
                () if issubclass(app, FlowDash) else ("context",)
            )
            return {p for p in names if hasattr(app, p)}
        return inspect.signature(app).parameters.keys() & {
            "config",
            "executor",
            "instance_config",
            "context",
        }

    def _add_kwargs_dict(self, app, *, context: str, instance_config: dict | None = None):
        params = self._accepted_injected_params(app)
        kwargs = {}
        if "context" in params:
            kwargs["context"] = context
        if "instance_config" in params and instance_config is not None:
            kwargs["instance_config"] = instance_config
        if "config" in params:
            kwargs["config"] = self._session_state
        return kwargs

    @staticmethod
    def _migrate_aliases(store, registry, builtins):
        entries = component_registry(registry, builtins)
        ComponentAliases(entries).migrate(store)

    @staticmethod
    def _with_libraries(
        registry: t.Mapping[str, RegistryEntry], libraries: t.Sequence[str]
    ) -> ComponentView:
        """Return *registry* and the components of *libraries* as the app's view, in that order.

        Each library's components are in its own namespace, so an id is only
        refused when it is taken in that namespace. The built-in components,
        in ``core``, are added by the editor, after them.
        """
        return as_view(merge_libraries(registry, libraries))

    def _entry_from_key(self, key):
        app_id = "/".join(key)
        return self._page_entries.get(app_id)

    def _default_allow(self) -> bool:
        return self.auth_config.default_allow if self.auth_config else True

    def _can_access_entry(self, entry: RegistryEntry) -> bool:
        """Whether the current identity may access a page/component entry.

        Never imports: an entry whose rules are still pending is denied here
        until :meth:`_resolve_pending_entries` or :meth:`_render_page` has
        imported it off the event loop.
        """
        return entry_authorized(
            entry, self._identity, default_allow=self._default_allow(), load=False
        )

    def _can_use_component(self, entry: RegistryEntry) -> bool:
        """Whether the current identity may place and see a component.

        A component without rules is open to everyone who may edit a
        dashboard, whatever ``default_allow`` says, so a private-by-default
        project keeps its unrestricted building blocks (and the built-in
        widgets) usable. Never imports, like :meth:`_can_access_entry`.
        """
        return entry_authorized(entry, self._identity, default_allow=True, load=False)

    def _component_settings(self) -> dict[str, dict[str, t.Any]] | None:
        """Return the project file's ``components`` section as it is now.

        None when it cannot be read and was never read, which callers treat
        as refusing every component rather than offering every one.
        """
        try:
            settings = project_components(self._settings_project())
        except ComponentSettingsUnavailable:
            return None
        # A component may be named by its plain or its qualified id.
        entries = getattr(getattr(self, "_editor", None), "_component_entries", None)
        if isinstance(entries, ComponentView):
            settings = {entries.canonical(cid) or cid: value for cid, value in settings.items()}
        return settings

    def _placement_refusal(self, component_id: str) -> str | None:
        """Return why the current identity may not add *component_id* to a dashboard, or None."""
        settings = self._component_settings()
        if settings is None:
            return "the component settings in the project file cannot be read"
        return placement_refusal(settings, component_id, self._identity)

    def _approval_components(self) -> list[str]:
        """Return the components the project file says the agent needs approval to place.

        Every component, when the settings cannot be read.
        """
        settings = self._component_settings()
        return ["*"] if settings is None else approval_ids(settings)

    @staticmethod
    def _unresolved(entry: RegistryEntry) -> bool:
        return entry.metadata.auth_pending and entry.load_error is None

    @staticmethod
    async def _import_pending(entry: RegistryEntry):
        """Import *entry* off the event loop so its decorator supplies the real rules."""
        try:
            await asyncio.to_thread(entry.load)
        except Exception:
            logger.exception(
                "Could not import '%s' to resolve its permissions; denying access", entry.app_id
            )

    async def _resolve_pending_entries(self):
        """Import pages whose rules are pending, off the event loop, then refresh the menus.

        Registry entries are shared across sessions, so each module is imported
        once per process; one whose import fails stays denied and is not retried.
        """
        if not self._pending_pages:
            return
        for entry in self._pending_pages:
            if self._unresolved(entry):
                await self._import_pending(entry)
        if all(entry.metadata.auth_pending for entry in self._pending_pages):
            return
        self._pending_pages = [e for e in self._pending_pages if e.metadata.auth_pending]
        if self._menu_list_obj is not None:
            menu_items = self._build_nav_menu_items()
            self._menu_list.param.update(
                items=menu_items,
                expanded=list(range(len(menu_items))),
                active=self._initial_menu_active(menu_items),
            )
        self._refresh_menu_bar()

    def _admin_groups(self) -> frozenset[str]:
        return self.auth_config.admin_groups if self.auth_config else frozenset()

    def _session_admin_groups(self) -> frozenset[str]:
        """Return the admin groups that give this session rights over every dashboard."""
        return self._admin_groups() if self._admin_possible else frozenset()

    def _accessible_page_entries(self) -> dict[str, RegistryEntry]:
        """Page entries the current identity is authorized to see."""
        return {
            app_id: entry
            for app_id, entry in self._page_entries.items()
            if self._can_access_entry(entry)
        }

    def _can_administer_dashboard(self, dashboard: str | AssetModel) -> bool:
        """Whether the current identity may rename/delete/share a dashboard.

        Pass the model when it is already loaded, as listings do, to skip a
        second store lookup per dashboard.
        """
        if isinstance(dashboard, AssetModel):
            return self.store.can_administer_model(
                self._identity, dashboard, self._session_admin_groups()
            )
        return self.store.can_administer(self._identity, dashboard, self._session_admin_groups())

    def _can_edit_dashboard(self, dashboard: str | AssetModel) -> bool:
        """Whether the current identity may edit and save a dashboard's contents."""
        if isinstance(dashboard, AssetModel):
            return self.store.can_edit_model(
                self._identity, dashboard, self._session_admin_groups()
            )
        return self.store.can_edit(self._identity, dashboard, self._session_admin_groups())

    def _authorize_dashboard(self, dashboard: AssetModel, access: str) -> bool:
        """Whether the current identity may still view or edit the stored *dashboard*.

        The editor asks before every save, reload and discard, so sharing
        changes made from another session apply to an open dashboard.
        """
        if access == "edit":
            return self._can_edit_dashboard(dashboard)
        return may_view(dashboard, self._identity, default_allow=self._default_allow())

    def _kind_of(self, asset_id: str) -> str:
        """Return the stored kind of *asset_id*, ``"dashboard"`` when it is missing."""
        model = self.store._load_any(asset_id)
        return DASHBOARD_KIND if model is None else model.kind

    def _is_chat(self, asset_id: str) -> bool:
        return self._kind_of(asset_id) == CHAT_KIND

    def _kind_on(self, kind: str) -> bool:
        """Whether Admin > General leaves *kind* of asset on, so people may open and make one."""
        return kind in self._asset_kinds

    def _lists_chats(self) -> bool:
        """Whether the app lists people's chats: `chats` or the Ask home is on, and Admin leaves chats on."""
        return (self.chats or self.home == "explore") and self._kind_on(CHAT_KIND)

    def _turned_off_at(self, pathname: str) -> str | None:
        """Return the kind of asset that is off and *pathname* shows: its page or one of its assets."""
        if self._permissions_error is not None or len(self._asset_kinds) == len(KINDS):
            return None
        pages = {
            f"/{DASHBOARDS_ROUTE}": DASHBOARD_KIND,
            f"/{CHATS_ROUTE}": CHAT_KIND,
            f"/{REPORTS_ROUTE}": REPORT_KIND,
        }
        kind = pages.get("/" + pathname.strip("/").split("/", 1)[0])
        asset_id = (
            pathname[len(ASSET_ROUTE_PREFIX) :].strip("/")
            if pathname.startswith(ASSET_ROUTE_PREFIX)
            else ""
        )
        if asset_id:
            model = self.store._load_any(asset_id)
            # An asset the person may not open gets the usual page, which says nothing of its kind.
            if model is None or not self._authorize_dashboard(model, "view"):
                return None
            kind = model.kind
        return None if kind is None or self._kind_on(kind) else kind

    def _dashboards_page(self, subpath: str = ""):
        """Build the ``/dashboards`` page: Browse with only dashboards listed. Paths below it do not exist."""
        if subpath.strip("/"):
            return page_not_found(
                f"/{DASHBOARDS_ROUTE}/{subpath.strip('/')}",
                on_home=partial(self._request_navigation, "/"),
            )
        if self._dashboards_launcher is None:
            self._dashboards_launcher = Launcher(app=self, kind=DASHBOARD_KIND, fixed_kind=True)
        else:
            self._dashboards_launcher.refresh()
        return self._dashboards_launcher

    def _reports_page(self, subpath: str = ""):
        """Build the ``/reports`` page: Browse with only reports listed. Paths below it do not exist."""
        if subpath.strip("/"):
            return page_not_found(
                f"/{REPORTS_ROUTE}/{subpath.strip('/')}",
                on_home=partial(self._request_navigation, "/"),
            )
        if self._reports_launcher is None:
            self._reports_launcher = Launcher(app=self, kind=REPORT_KIND, fixed_kind=True)
        else:
            self._reports_launcher.refresh()
        return self._reports_launcher

    def _chats_page(self, subpath: str = ""):
        """Build the ``/chats`` page: Browse with only chats listed. Paths below it do not exist."""
        if subpath.strip("/"):
            return page_not_found(
                f"/{CHATS_ROUTE}/{subpath.strip('/')}",
                on_home=partial(self._request_navigation, "/"),
            )
        if self._chats_launcher is None:
            self._chats_launcher = Launcher(app=self, kind=CHAT_KIND, fixed_kind=True)
        else:
            self._chats_launcher.refresh()
        return self._chats_launcher

    def _access_denied_view(self, title: str | None = None, owner: str | None = None):
        """Generate the view shown when the user is not authorized for the target.

        Pass *owner* to name who can grant access; dashboards pass no *title*,
        so a dashboard's name is never shown to someone who may not open it.
        """
        return access_denied(
            user=self._identity.user,
            subject=title,
            owner=owner,
            on_home=partial(self._request_navigation, "/"),
        )

    def _missing_dashboard_view(self, asset_id: str):
        """Explain why *asset_id* cannot be shown: it does not exist, or it is not shared.

        When the id is random, only someone given a link learns that the
        dashboard exists, so they are told who owns it, to ask for access, but
        not its title or contents. When it can be guessed (see
        `BaseAssetStore.guessable_id`), a dashboard the user may not open
        gets the same not-found page as a missing id, so guessing a title
        reveals nothing.
        """
        guessable = self.store.guessable_id(asset_id)
        owner = None if guessable else self.store.get_owner(asset_id)
        if owner is not None:
            return self._access_denied_view(owner=owner)
        accessible = (
            self.store.list_accessible(self._identity, default_allow=self._default_allow())
            if self._kind_on(DASHBOARD_KIND)
            else []
        )
        return dashboard_not_found(
            asset_id,
            similar_dashboards(asset_id, accessible),
            on_open=lambda did: self._request_navigation(f"{ASSET_ROUTE_PREFIX}{did}"),
            on_all=partial(
                self._navigate_url,
                f"/{DASHBOARDS_ROUTE}" if self._kind_on(DASHBOARD_KIND) else HOME_BROWSE_URL,
            ),
        )

    def _route_state_view(self, pathname: str):
        """Return the view for a route no dashboard or page handles: a refused page, or nothing.

        Requests for a page the user may not open are redirected to
        :data:`ACCESS_DENIED_ROUTE` by the serve command, with the page's path
        in the ``page`` query parameter.
        """
        go_home = partial(self._request_navigation, "/")
        if pathname.rstrip("/") == ACCESS_DENIED_ROUTE and pn.state.location is not None:
            query = parse_qs((pn.state.location.search or "").lstrip("?"))
            requested = "/" + (query.get("page") or [""])[0].strip("/")
            entry = next(
                (e for e in self._page_entries.values() if e.page_path == requested), None
            )
            if entry is not None:
                if self._can_access_entry(entry):
                    pn.state.execute(
                        partial(self._navigate_to, requested, replace=True), schedule=True
                    )
                    return LoadingSkeleton()
                return self._access_denied_view(entry.title)
        return page_not_found(pathname, on_home=go_home)

    async def _instantiate_entry(
        self,
        entry: RegistryEntry,
        *,
        context: str,
        instance_config: dict | None = None,
    ):
        unsatisfied = check_requirements(self._session_state, entry.metadata.requires)
        blocking = [u for u in unsatisfied if u["blocking"]]
        if blocking:
            keys = ", ".join(code_span(u["key"]) for u in blocking)
            return alert_pane(
                f"**{escape_markdown(entry.title)}** is waiting for: {keys}",
                alert_type="warning",
            )

        app = await asyncio.to_thread(entry.load)
        if not callable(app):
            return pn.panel(app)
        kwargs = self._add_kwargs_dict(app, context=context, instance_config=instance_config)
        if inspect.isasyncgenfunction(app):
            # Cannot be awaited to a single value, so defer it to a ParamFunction
            # that iterates it on the event loop as the page renders.
            return panel_call(app, **kwargs)
        if inspect.iscoroutinefunction(app):
            return await app(**kwargs)
        result = await asyncio.to_thread(app, **kwargs)
        if isinstance(result, pn.viewable.Viewer):
            return panel_viewer(result)
        return pn.panel(result)

    async def _render_page(self, key):
        entry = self._entry_from_key(key)
        if entry is None:
            return markdown_pane(escape_markdown(f"Unknown page: {'/'.join(key)}"))

        if self._unresolved(entry):
            # A failed import leaves the rules pending and access is refused below.
            await self._import_pending(entry)
        if not self._can_access_entry(entry):
            return self._access_denied_view(entry.title)

        try:
            async with self._loading_screen():
                return await self._run_navigation_task(
                    self._instantiate_entry(entry, context="page")
                )
        except Exception as e:
            logger.exception("Error rendering page '%s'", "/".join(key))
            return self._render_error_pane(e)

    def _schedule_refreshes(self) -> None:
        """Start, change or stop the source registry's refresh schedules to match the project file.

        Each session does this, on the server's event loop, so a schedule
        changed in the project file takes effect with the next session.
        """
        if self.source_registry is None or not self.refresh_schedules:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        project = self._settings_project()
        policies = freshness.read_policies(project)
        if policies is not None:
            freshness.scheduler(self.source_registry, project.path).update(policies)

    def _build_editor(self) -> FlowDash:
        """Construct the embedded editor and wire it into the app shell."""
        options = dict(self.editor_options)
        reserved = sorted(set(options) & set(self._RESERVED_EDITOR_OPTIONS))
        if reserved:
            raise ValueError(
                f"editor_options may not set {', '.join(map(repr, reserved))}; "
                "the app supplies these to the editor. Configure the registry, "
                "store and identity on FlowDashApp itself; the app lays out the "
                "page dialog."
            )
        toolbar_extra = [
            self._comments_badge,
            self._share_button,
            *(options.pop("toolbar_extra", None) or []),
        ]
        options.setdefault("project", self._settings_project())
        editor = self.editor_class(
            authorize_admin=self._authorize_admin,
            authorize_component=self._can_use_component,
            authorize_dashboard=self._authorize_dashboard,
            authorize_rename=self._can_administer_dashboard,
            refuse_placement=self._placement_refusal,
            components=self._registry,
            include_page_dialog=False,
            store=self.store,
            user=self._user_id,
            **{
                "include_builtin_components": self.include_builtin_components,
                "breakpoints": self.breakpoints,
                "editable": False,
                "notifications": self.notifications,
                "controls_position": self.controls_position,
                "header_layout": self.header_layout,
                "propagate_failures": self.propagate_failures,
                "settings_class": self.settings_class,
                "asset_kinds": [kind for kind in KINDS if self._kind_on(kind)],
                **self._project_editor_options,
                **options,
                "freshness_log": self._freshness_log(),
                "toolbar_extra": toolbar_extra,
            },
        )
        editor.param.watch(self._on_editor_sidebar, ["controls_bar", "fullscreen", "sidebar"])
        editor.param.watch(self._on_editor_saved, "saved")
        editor.param.watch(self._on_editor_retitled, "retitled")
        return editor

    @param.depends("admin_hidden_sections", "admin_section_redirects", watch=True, on_init=True)
    def _check_admin_section_names(self):
        for name in OLD_SECTION_NAMES.keys() & {
            *self.admin_hidden_sections,
            *self.admin_section_redirects,
        }:
            warn_deprecated(
                f"The admin section name {name!r} in admin_hidden_sections or "
                "admin_section_redirects",
                repr(OLD_SECTION_NAMES[name]),
                category=FutureWarning,
            )

    @param.depends("agent_toolsets", watch=True, on_init=True)
    def _check_agent_toolsets(self):
        from panel_flowdash.agent.extensions import as_agent_tools

        self._agent_toolsets = as_agent_tools(self.agent_toolsets)

    @param.depends("agent_models", watch=True, on_init=True)
    def _check_agent_models(self):
        if self.agent_models:
            from panel_flowdash.agent.models import validate_models

            validate_models(self.agent_models)

    def _code_models(self) -> tuple[list, str | None]:
        """Return the models and default model given in code or the environment."""
        from panel_flowdash.agent.models import configured_models

        model = self.agent if isinstance(self.agent, str) else self.agent_model
        given = bool(self.agent_models) or "agent_models" in self._explicit
        models = self.agent_models if given else None
        return configured_models(models, model, self._model_environ())

    def _model_environ(self) -> t.Mapping[str, str]:
        """Return where ``FLOWDASH_AGENT_MODEL(S)`` are read: this app's environment in workspace mode."""
        return os.environ if self._environ is None else self._environ

    def _model_entries(self, ai: dict[str, t.Any]) -> tuple[list, str | None]:
        """Return the models of the code and the project file's ``ai`` section, and the default."""
        from panel_flowdash.agent.models import default_model
        from panel_flowdash.ai import default_model_id, model_entries

        code_models, _ = self._code_models()
        source = self._code_setting_source("agent_models") or self._code_setting_source(
            "agent_model"
        )
        entries = model_entries(ai, code_models, source)
        # Only a default named in code wins over the file's; the first model is a default of neither.
        code_default = self.agent if isinstance(self.agent, str) else self.agent_model
        if not code_default and not (self.agent_models or "agent_models" in self._explicit):
            code_default = default_model(self._model_environ())
        return entries, default_model_id(ai, entries, code_default)

    def _assistant_allowed(self) -> bool:
        """Whether this session's person gets the assistant: `agent_authorize`, else the project's."""
        if self.agent_authorize is not None:
            try:
                return bool(self.agent_authorize(self._identity))
            except Exception:
                logger.exception("agent_authorize failed; leaving the agent out")
                return False
        return assistant_allowed(self._permissions, self._identity)

    def _build_agent_session(self):
        """Connect this session to the configured agent, or return None when there is none."""
        self._check_agent_factories()
        ai = self._project_section("ai")
        if self.agent is False or (
            self.agent is None
            and not (
                self.agent_model
                or self.agent_models
                # Models given in code, even none, replace the environment's.
                or (
                    "agent_models" not in self._explicit
                    and (
                        self._model_environ().get("FLOWDASH_AGENT_MODEL")
                        or self._model_environ().get("FLOWDASH_AGENT_MODELS")
                    )
                )
                or ai.get("models")
            )
        ):
            return None
        if self._permissions_error is not None or not self._assistant_allowed():
            return None
        try:
            from panel_flowdash.agent.assistant import EDITING, NO_MODEL
            from panel_flowdash.agent.session import (
                AgentSession,
                resolve_agent,
                resolve_explore_agent,
            )
        except ImportError as exc:
            logger.error("%s (%s)", AGENT_EXTRA_MISSING, exc)
            return None
        entries, default = self._model_entries(ai)
        if entries and not any(e.offered(self._identity, "assistant") for e in entries):
            return None
        models, model, explore_models = self._offered_models(ai, entries, default)
        if entries and not models:
            return None
        target = next((m.target for m in models if m.id == model), model)
        # With a choice the picker names every request's model, so an unusable default must not fail here.
        checks = {"defer_model_check": True} if len(models) > 1 else {}
        exploring = self.explore_agent is not False and explore_models != []
        choice = next((m for m in models if m.id == model), None)
        # A model string given as `agent` is the default model, made with the project's provider key.
        try:
            if self.agent_factory is not None:
                if target is None and self.agent is True:
                    raise ValueError(NO_MODEL)
                agent = self._factory_agent(self.agent_factory, target, choice)
            else:
                agent = resolve_agent(
                    None if isinstance(self.agent, str) else self.agent,
                    target,
                    **checks,
                    **({"instructions": EDITING} if exploring else {}),
                )
        except Exception as exc:
            if not ai.get("models"):
                raise
            # A model the admin view added must not keep the app from starting.
            logger.error("The assistant is off: its model %s cannot be used: %s", model, exc)
            return None
        if agent is None:
            return None
        made = self.agent is None or self.agent is True or isinstance(self.agent, str)
        # Explore starts on the first model offered to it, which may not be the assistant's.
        explore_choice = explore_models[0] if explore_models else choice
        explore_target = explore_choice.target if explore_models else target
        # An assistant passed in runs on its own model, and the Explore agent made for it too.
        if not exploring:
            explore_agent = None
        elif self.explore_agent_factory is not None:
            if explore_target is None and not made:
                from panel_flowdash.agent.models import agent_model_choice

                explore_choice = agent_model_choice(agent)
                explore_target = explore_choice.target if explore_choice else None
            try:
                explore_agent = self._factory_agent(
                    self.explore_agent_factory, explore_target, explore_choice
                )
            except Exception:
                # The assistant does not depend on the Explore agent, so it stays on.
                logger.exception("Asking in Explore is off: its agent could not be built")
                explore_agent = None
        else:
            explore_agent = resolve_explore_agent(
                self.explore_agent, agent, explore_target if made else None, **checks
            )
        # With a single model there is nothing to pick, and an agent passed in keeps its own model.
        # The chat names that model as configured when agent_models lists it or the configured id
        # is the agent's own model, else by the agent's model.
        explore_model = None
        if len(models) < 2:
            from panel_flowdash.agent.models import agent_model_choice, same_model

            configured = models[0] if models else None
            if configured is not None and not (made or self.agent_models or ai.get("models")):
                own = agent_model_choice(agent)
                if own is None or not same_model(configured.id, own.id):
                    configured = None
            if explore_agent is not None:
                named = configured
                if self.explore_agent not in (None, True) and configured is not None:
                    # A ready-made Explore agent shows the configured label only for its own model.
                    own = agent_model_choice(explore_agent)
                    if own is None or not same_model(configured.id, own.id):
                        named = None
                explore_model = agent_model_choice(explore_agent, named)
            only = agent_model_choice(agent, configured)
            models, model = ([only], only.id) if only else ([], None)
        return AgentSession(
            self,
            agent,
            models=models,
            model=model,
            explore_agent=explore_agent,
            explore_model=explore_model,
            explore_models=explore_models,
            entries=entries,
            ledger=self._usage_ledger(),
            model_actions=self._model_actions(),
            agent_factory=self.agent_factory,
            explore_agent_factory=self.explore_agent_factory,
        )

    def _offered_models(
        self, ai: dict[str, t.Any], entries: t.Sequence, default: str | None
    ) -> tuple[list, str | None, list | None]:
        """Return the models offered to this session's person in the assistant, its model and Explore's.

        Explore's models are None when they are the assistant's.
        """
        from panel_flowdash.ai import model_choice
        from panel_flowdash.secret_store import SecretError

        offered = {"assistant": [], "explore": []}
        for entry in entries:
            surfaces = [s for s in offered if entry.offered(self._identity, s)]
            if not surfaces:
                continue
            try:
                choice = model_choice(entry, ai, default)
            except SecretError as exc:
                logger.warning("Not offering %s: %s", entry.id, exc)
                continue
            for surface in surfaces:
                offered[surface].append(choice)
        models = offered["assistant"]
        ids = [m.id for m in models]
        model = default if default in ids else next(iter(ids), None)
        explore_models = offered["explore"] if offered["explore"] != models else None
        return models, model, explore_models

    def _refresh_models(self):
        """Offer the models the project file lists now, e.g. after the admin view changed them.

        A code-only agent keeps its own model. If the last configured model
        is withdrawn, the picker empties and the session refuses requests.
        """
        session = self._agent_session
        ai = current_section(self._settings_project(), "ai", strict=True) or {}
        entries, default = self._model_entries(ai)
        service = self._editor.context[MODELS_CONTEXT_KEY]
        service.entries = {e.id: e for e in entries}
        service.ai = ai
        service.default = default
        if session is None or (not entries and not session.entries):
            return
        models, model, explore_models = self._offered_models(ai, entries, default)
        if not models:
            # A new session would get no assistant at all, so this one runs nothing either.
            model, explore_models = None, []
        session.set_models(models, model, explore_models, entries, ai)
        landing = getattr(self._home_page, "ask", None)
        picker = getattr(landing, "picker", None)
        if picker is not None:
            from panel_agents import ModelChoice

            offered, picked, remember = self._editor.explore_feed.model_options()
            ids = [ModelChoice.coerce(m).id for m in offered]
            picker.param.update(
                models=offered,
                value=picker.value if picker.value in ids else picked,
                remember=remember,
            )

    def _check_agent_factories(self):
        """Raise a ValueError for an agent factory given together with a ready-made agent.

        A model string given as `agent` names the default model, so it goes with a factory.
        """
        for factory, name in (
            ("agent_factory", "agent"),
            ("explore_agent_factory", "explore_agent"),
        ):
            value = getattr(self, name)
            if getattr(self, factory) is None or value in (None, True):
                continue
            if name == "agent" and isinstance(value, str):
                continue
            if value is False:
                fix = f"drop {factory} to turn the {name.replace('_', ' ')} off"
            else:
                fix = f"pass {name} only to use an agent of your own instead"
                if name == "explore_agent" and isinstance(value, str):
                    fix = "name its models in agent_models or the project file instead"
            raise ValueError(
                f"FlowDashApp got both {factory} and {name}={value!r}. {factory} builds the "
                f"{name.replace('_', ' ')} on FlowDash's configured models; {fix}."
            )

    @staticmethod
    def _factory_agent(factory: t.Callable, target: t.Any, choice: t.Any) -> t.Any:
        """Return the agent *factory* builds on the resolved model *target*, named by *choice*."""
        if target is None or choice is None:
            return None
        return factory(target, choice)

    def _model_actions(self) -> list[dict[str, t.Any]]:
        """Return the entries below the models in the model menus: for admins, a way to the AI settings."""
        if not self._is_admin:
            return []
        return [
            {
                "label": "Manage models in Admin",
                "icon": "tune",
                "on_click": partial(self._show_admin_section, AI_SECTION),
            }
        ]

    def _on_editor_sidebar(self, *events):
        """Mirror the editor's sidebar views into the page sidebar, unless its controls bar shows them.

        The sidebar opens when it gets views and closes when it has none.
        Full screen shows the views in the controls bar, so the page sidebar
        is emptied meanwhile and reopened, or left collapsed, as the user had it.
        """
        editor = self._editor
        views = [] if editor.controls_bar or editor.fullscreen else list(editor.sidebar)
        had_views = bool(self._sidebar_views)
        restore = None
        if any(event.name == "fullscreen" for event in events):
            if editor.fullscreen:
                if had_views:
                    self._sidebar_open_before_fullscreen = self._page.sidebar_open
            else:
                restore = self._sidebar_open_before_fullscreen
                self._sidebar_open_before_fullscreen = None
        self._set_sidebar_views(views)
        if not views:
            self._page.sidebar_open = False
        elif not had_views:
            self._page.sidebar_open = True if restore is None else restore

    def _on_editor_retitled(self, _event):
        if self._shell is not None:
            self._shell.refresh()
        else:
            self._sync_document_title()

    def _on_editor_saved(self, _event):
        """Follow the editor to a dashboard it saved under a new id ("Save as copy").

        The sidebar is refreshed too, since a save may store a new title.
        """
        current = self._current_dashboard
        location = pn.state.location
        if current is None:
            return
        if current.title != self._saved_title:
            self._saved_title = current.title
            self._refresh_sidebar_dashboards()
        if location is None:
            return
        shown = route_path()
        if not shown.startswith(ASSET_ROUTE_PREFIX):
            return
        path = f"{ASSET_ROUTE_PREFIX}{current.asset_id}"
        if shown == path:
            return
        self._refresh_sidebar_dashboards()
        navigate(path, "?edit=true")
        self._sync_menu_active(path)
        self._apply_layout_config(self._editor, path)

    def _notify(self, severity: str, message: str, duration: int = 3000):
        """Surface a message to the user, or log it when notifications are unavailable."""
        notify(severity, message, duration=duration, enabled=self.notifications)

    def _notify_store_failure(self, action: str, exc: Exception) -> str:
        """Report a failed store operation and return the message shown to the user.

        Call it from the ``except`` block that caught *exc*.
        """
        if isinstance(exc, AssetStoreError):
            logger.info("Store refused to %s dashboard: %s", action, exc)
            message = error_text(exc)
        else:
            logger.exception("Failed to %s dashboard", action)
            message = f"Could not {action} the dashboard. The error has been logged."
        self._notify("error", message, duration=5000)
        return message

    def _show_dialog_name_error(self, message: str):
        dialog = self.__dict__.get("_dialog")
        if dialog is not None and dialog.open:
            self._dialog_name_input.param.update(error_state=True, helper_text=message)

    @property
    def _component_entries(self) -> dict[str, RegistryEntry]:
        """Component entries offered by the editor."""
        return self._editor._component_entries

    @property
    def _current_dashboard(self) -> AssetModel | None:
        return self._editor.dashboard

    @_current_dashboard.setter
    def _current_dashboard(self, value):
        self._editor.dashboard = value

    @property
    def _dirty(self) -> bool:
        return self._editor.dirty

    @_dirty.setter
    def _dirty(self, value):
        self._editor.dirty = value

    def _has_unsaved_changes(self, path: str | None = None) -> bool:
        """Whether leaving the page at the route *path*, the one shown by default, discards edits."""
        if self._admin_dirty(path):
            return True
        unsaved = self._dirty or self._editor.code_drafts or bool(self._editor._pending_edits)
        return unsaved and self._current_dashboard is not None

    def _admin_dirty(self, path: str | None = None) -> bool:
        """Whether the admin page is shown, at *path* or the current route, with unsaved settings."""
        if self._admin_page is None or not self._admin_page.dirty or pn.state.location is None:
            return False
        path = route_path() if path is None else path
        return path == ADMIN_ROUTE or path.startswith(f"{ADMIN_ROUTE}/")

    def _on_page_breakpoint(self, *_events):
        self._editor._dashboard_bar.breakpoint = self._page.breakpoint
        if self._command_palette is not None and RAIL_TOGGLE:
            self._command_palette._sync_shortcuts()

    def _sync_leave_page_guard(self, *_events):
        page = getattr(self, "_page", None)
        if page is not None:
            page.leave_confirmation = self._has_unsaved_changes()

    def _leave_dashboard(self):
        """Forget the current dashboard, leaving edit mode, for a route that shows none."""
        self._current_dashboard = None
        # Nor one still loading, which would keep its bar in the top bar.
        self._drop_loading_view()
        # A template's new dashboard left before it loaded opens later as any other.
        self._fresh_dashboard = None
        # Editor actions such as the command palette's "Add to this dashboard"
        # would otherwise act on the hidden canvas.
        self._editor.param.update(editable=False, read_only=False)

    def _reset_canvas(self):
        """Clear the editor canvas and the mirrored page sidebar."""
        self._editor._reset_canvas()
        self._set_sidebar_views([])

    async def _ensure_components_loaded(self, component_ids: t.Iterable[str] | None = None):
        """Load component modules and build their specs, if not done yet.

        Defaults to the whole catalog, which is what the editor palette needs.
        Dashboard routes pass the components the dashboard places instead.
        """
        await self._editor.ensure_components_loaded_async(component_ids)

    def _save_current_dashboard(self) -> bool:
        """Save the loaded dashboard, returning whether it was saved.

        The editor checks edit access against the stored dashboard's current
        sharing rules (see `_authorize_dashboard`), the same check as the
        dashboard bar's Save and the settings dialog's auto-save.
        """
        if self._current_dashboard is None:
            self._notify(
                "warning", "No dashboard loaded. Create one from the sidebar.", duration=4000
            )
            return False
        return self._editor._on_save_clicked()

    def _share_current_dashboard(self):
        if self._current_dashboard is None:
            self._notify("warning", "No dashboard loaded.", duration=3000)
            return
        self._open_share_dialog(self._current_dashboard.asset_id, self._current_dashboard.title)

    async def _load_dashboard(
        self, asset_id: str, edit: bool = False, generation: int | None = None
    ):
        """Load a dashboard into the page, unless navigation *generation* was superseded."""
        if generation is None:
            generation = self._nav_generation
        started = time.monotonic()
        dashboard = self.store.load_for_access(
            self._identity, asset_id, default_allow=self._default_allow()
        )
        if dashboard is not None and not self._kind_on(dashboard.kind):
            self._notify(
                "info",
                f"{_KIND_PLURALS[dashboard.kind]} are turned off in this app.",
                duration=4000,
            )
            self._navigate_to("/")
            return
        if dashboard is not None:
            try:
                await self._show_asset_loading(dashboard, edit=edit)
                # Only the components this dashboard places, imported off the event
                # loop. The editor palette needs no imports (it is built from the
                # scanned metadata) and `add_component` imports on demand, so even
                # edit mode does not pay for the whole catalog.
                placed = {item.component_id for item in dashboard.nodes()}
                await self._ensure_components_loaded(
                    placed | (self._preset_component_ids() if edit else set())
                )
            except asyncio.CancelledError:
                # A navigation that moved on cancels this one.
                self._drop_loading_view(asset_id)
                raise
        if not self._is_current_navigation(generation):
            self._drop_loading_view(asset_id)
            return
        if not _served():
            with pn.io.hold():
                self._load_dashboard_sync(asset_id, edit=edit, dashboard=dashboard)
            return
        # Wired first and run off the event loop after, so the placeholder stays
        # live, then shown with its views built from the components' outputs.
        with pn.io.hold(), self._editor.holding_inputs():
            opened = self._open_dashboard(asset_id, edit, dashboard)
        if opened is None:
            self._drop_loading_view(asset_id)
            return
        try:
            await self._editor.settle_held_inputs(
                self._load_hold_deadline(started), flush=_send_pending_writes
            )
        finally:
            # A newer navigation owns whatever is held by now.
            if self._is_current_navigation(generation):
                self._editor.drop_held_inputs()
        if not self._is_current_navigation(generation):
            return
        with pn.io.hold():
            self._show_dashboard(*opened)

    def _load_hold_deadline(self, started: float) -> t.Awaitable | None:
        """Return what ends the hold of a load *started* at that `time.monotonic`, see `load_hold_deadline`."""
        hold = self.load_hold_deadline
        if hold is None or hold < 0:
            return None
        return asyncio.sleep(max(0.0, started + hold - time.monotonic()))

    async def _show_asset_loading(self, model: AssetModel, edit: bool = False):
        """Show a placeholder shaped like *model* in the browser before its components run.

        A dashboard or report opened in view mode shows its saved layout with
        a placeholder per output, which loading then fills; anything else
        shows a placeholder of the whole page.

        Navigation holds the Document lock until the page has loaded, and Bokeh
        sends the changes made under the lock only once it is released, so the
        placeholder is sent right away, outside of it. It is only ever replaced
        by changes made under the lock, which reach the browser after it.
        """
        if not _served():
            return
        with pn.io.unlocked():
            if edit or not self._show_loading_view(model):
                self._show_asset_skeleton(model)
        # The write goes out before loading the dashboard takes the event loop.
        await _written()

    def _drop_loading_view(self, asset_id: str | None = None):
        """Drop the view `_show_loading_view` shows for *asset_id*, or any asset, with its comments and its place in the top bar."""
        if not self._editor.drop_loading_view(asset_id):
            return
        # The rights `_show_loading_view` set are those of the dashboard the editor holds again.
        current = self._current_dashboard
        can_edit = current is not None and self._dashboard_rights(current.asset_id)[1]
        self._editor.read_only = current is not None and not can_edit
        self._sync_comments()
        if self._shell is not None:
            self._shell.refresh()

    def _set_page_main(self, items: list):
        """Set ``self._page.main`` unless it already holds the same resolved views."""
        current = self._page.main
        if len(current) == len(items) and all(
            a is (b.__panel__() if isinstance(b, Viewer) else b)
            for a, b in zip(current, items, strict=True)
        ):
            return
        self._page.main = items

    def _show_asset_skeleton(self, model: AssetModel):
        """Show the placeholder of the whole of *model*'s page, see `asset_skeleton`."""
        # A view an earlier navigation showed loading is not loaded now.
        self._drop_loading_view()
        skeleton = asset_skeleton(model)
        if self._editor_on_page():
            # In place of the open dashboard, so the editor around it is not rendered again.
            self._editor.show_loading(skeleton)
        else:
            self._set_page_main(
                [
                    self._nav_content(skeleton),
                    self._action_dialogs,
                    *self._page_dialogs,
                    self._overlay,
                ]
            )

    def _show_loading_view(self, model: AssetModel) -> bool:
        """Show the page *model* opens in, its outputs placeholders while it loads, see `FlowDash.show_loading_view`."""
        location = pn.state.location
        if _is_kiosk(location.search if location is not None else ""):
            return False
        if not self._editor.can_show_loading_view(model):
            return False
        with pn.io.hold():
            self._refused_asset = None
            # View mode with the viewer's rights on *model*, as `_show_dashboard` then shows
            # it, so the dashboard bar shows the actions it keeps once loaded.
            _can_admin, can_edit = self._dashboard_rights(model)
            self._share_button.visible = False
            self._editor.param.update(editable=False, read_only=not can_edit)
            if not self._editor.show_loading_view(model):
                return False
            self._sync_comments()
            route = f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
            # The top bar seats the dashboard bar, with the breadcrumb titled for *model*.
            self._sync_menu_active(route)
            self._apply_layout_config(self._editor, route)
            self._set_page_main(
                [
                    self._nav_content(self._editor),
                    self._action_dialogs,
                    *self._page_dialogs,
                    self._overlay,
                ]
            )
        return True

    def _load_dashboard_sync(
        self,
        asset_id: str,
        edit: bool = False,
        dashboard: AssetModel | None = None,
    ):
        opened = self._open_dashboard(asset_id, edit, dashboard)
        if opened is not None:
            self._show_dashboard(*opened)

    def _open_dashboard(
        self, asset_id: str, edit: bool, dashboard: AssetModel | None
    ) -> tuple[str, AssetModel, bool] | None:
        """Load the dashboard into the editor, returning what `_show_dashboard` shows it with.

        Returns None, having shown why, when it does not exist or may not be opened.
        """
        if dashboard is None:
            dashboard = self.store.load_for_access(
                self._identity, asset_id, default_allow=self._default_allow()
            )
        if dashboard is not None and not self._kind_on(dashboard.kind):
            self._notify(
                "info",
                f"{_KIND_PLURALS[dashboard.kind]} are turned off in this app.",
                duration=4000,
            )
            self._navigate_to("/")
            return None
        if edit and dashboard is not None and not self._can_edit_dashboard(asset_id):
            # A viewer with read access followed an edit link; downgrade to view.
            edit = False
        if dashboard is None:
            self._leave_dashboard()
            self._refused_asset = asset_id
            if self._shell is not None:
                self._shell.sync(f"{ASSET_ROUTE_PREFIX}{asset_id}")
            self._page.main = [
                self._nav_content(self._missing_dashboard_view(asset_id)),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
                self._share_dialog_host,
            ]
            return None
        self._refused_asset = None
        # Before loading, so only someone who may save it is told about items it
        # could not restore.
        self._editor.read_only = not self._can_edit_dashboard(asset_id)
        # Tiles built in view mode would be built again for edit mode, losing the
        # progressive swap-in of their views, see `FlowDash.take_views_later`.
        # `_show_edit_mode` picks the edit view once the dashboard is shown.
        self._editor._edit_on_load = edit and not self._editor.read_only
        try:
            self._editor.load_model(dashboard)
        finally:
            self._editor._edit_on_load = False
        return asset_id, dashboard, edit

    def _editor_on_page(self) -> bool:
        """Whether the editor is rendered in the page, e.g. showing the dashboard opened before."""
        return bool(self._editor.__panel__()._models)

    def _show_dashboard(self, asset_id: str, dashboard: AssetModel, edit: bool):
        """Show the dashboard `_open_dashboard` loaded, in edit mode with *edit*."""
        self._editor.hide_loading()
        location = pn.state.location
        search = location.search if location is not None else ""
        kiosk = not edit and _is_kiosk(search)
        pending_mode, self._pending_edit_mode = self._pending_edit_mode, None
        if not edit:
            self._show_view_mode()
        if dashboard.kind == CHAT_KIND:
            self._editor.explore = True
        elif dashboard.kind == REPORT_KIND:
            if self._chat_opened:
                self._editor.explore = False
            self._editor.surface = "report"
        else:
            if self._chat_opened:
                self._editor.explore = False
            if self._editor.surface != "canvas":
                self._editor.surface = "canvas"
        self._chat_opened = dashboard.kind == CHAT_KIND
        if edit:
            view = _edit_view(search)
            if pending_mode is not None and pending_mode[0] == asset_id:
                view = "layout" if pending_mode[1] == "dashboard" else "dataflow"
            self._show_edit_mode(view)
        if kiosk:
            # View mode clears the query; the link's other parameters are kept.
            location.search = _without_query(search, "edit")
            self._editor.fullscreen = True
        self._sync_menu_active(f"{ASSET_ROUTE_PREFIX}{asset_id}")
        self._apply_layout_config(self._editor, f"{ASSET_ROUTE_PREFIX}{asset_id}")
        self._set_page_main(
            [
                self._nav_content(self._editor),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
            ]
        )
        self._note_opened(asset_id)
        self._ask_pending_question(asset_id)
        fresh, self._fresh_dashboard = self._fresh_dashboard, None
        if fresh is not None and fresh[0] == asset_id and edit:
            self._start_asking("template", fresh[1])
        opening = (parse_qs((search or "").lstrip("?")).get("open") or [None])[0]
        if opening is not None:
            pn.state.execute(partial(self._open_on_load, opening, edit), schedule=True)

    def _open_on_load(self, what: str, edit: bool):
        """Open what a dashboard link's ``open`` asks for: ``settings`` or ``history``."""
        if what == "settings" and edit:
            self._editor._settings_view.show("general")
        elif what == "history" and self._agent_session is not None:
            self._agent_session.drawer.open = True

    def _note_opened(self, asset_id: str):
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            return
        self._usage_ledger().opened(asset_id)

    def _create_new_dashboard(self, title_str: str, ask: bool = True) -> bool:
        """Create a dashboard and open it for editing, returning whether it was created.

        With *ask* the assistant opens beside it with questions to start from.
        """
        if not self._kind_on(DASHBOARD_KIND):
            self._notify(
                "info",
                f"{_KIND_PLURALS[DASHBOARD_KIND]} are turned off in this app.",
                duration=4000,
            )
            return False
        title_str = title_str.strip()
        if not title_str:
            self._notify("warning", "Dashboard title cannot be empty.", duration=3000)
            return False
        try:
            dashboard = self.store.create_asset(self._editor.user, title_str)
        except Exception as exc:
            self._show_dialog_name_error(self._notify_store_failure("create", exc))
            return False
        self._begin_navigation()
        self._editor._start_dashboard(dashboard)
        self._import_preset_components()
        self._set_sidebar_views([])

        self._notify("success", f'Created new dashboard "{dashboard.title}".', duration=3000)
        # Leave the launcher's route first, so the menus refresh without
        # rebuilding the launcher's cards only for the editor to replace them.
        navigate(f"{ASSET_ROUTE_PREFIX}{dashboard.asset_id}", "?edit=true")
        self._refresh_sidebar_dashboards()
        self._show_edit_mode()
        self._sync_menu_active(f"{ASSET_ROUTE_PREFIX}{dashboard.asset_id}")
        self._apply_layout_config(self._editor, f"{ASSET_ROUTE_PREFIX}{dashboard.asset_id}")
        self._page.main = [
            self._nav_content(self._editor),
            self._action_dialogs,
            *self._page_dialogs,
            self._overlay,
        ]
        if ask:
            self._start_asking("blank")
        return True

    def _create_new_report(self, title: str) -> bool:
        """Create a blank report and open it for editing, returning whether it was created."""
        if not self._kind_on(REPORT_KIND):
            self._notify(
                "info",
                f"{_KIND_PLURALS[REPORT_KIND]} are turned off in this app.",
                duration=4000,
            )
            return False
        title = title.strip()
        if not title:
            self._notify("warning", "Report title cannot be empty.", duration=3000)
            return False
        try:
            report = self.store.create_asset(self._user_id, title, kind=REPORT_KIND)
        except Exception as exc:
            self._show_dialog_name_error(self._notify_store_failure("create", exc))
            return False
        self._refresh_sidebar_dashboards()
        self._notify("success", f'Created new report "{report.title}".', duration=3000)
        self._edit_dashboard(report.asset_id)
        return True

    def _validate_copy_title(self, title: str, kind: str) -> str | None:
        title = title.strip()
        if not title:
            return "Title cannot be empty."
        if self.store.title_exists(self._user_id, title, kind=kind):
            return f"A {kind} with this name already exists."
        return None

    def _open_create_report_dialog(self):
        """Open the 'Create a report' dialog for the open dashboard."""
        current = self._current_dashboard
        if current is None or current.kind != DASHBOARD_KIND or not self._kind_on(REPORT_KIND):
            return None
        if self._copyable_dashboard(current.asset_id) is None:
            return None

        def _open():
            cur = self._current_dashboard
            if cur is None or cur.kind != DASHBOARD_KIND or not self._kind_on(REPORT_KIND):
                return None
            source = self._copyable_dashboard(cur.asset_id)
            if source is None:
                return None
            default_title = unique_title(
                self.store, self._user_id, f"{source.title} report", REPORT_KIND
            )
            return open_create_copy_dialog(
                source,
                REPORT_KIND,
                default_title=default_title,
                validate_title=lambda title: self._validate_copy_title(title, REPORT_KIND),
                on_create=lambda title, empty: self._make_standalone_report(
                    title=title, empty=empty
                ),
            )

        return self._confirm_unsaved(_open, discard_on_leave=True)

    def _open_create_dashboard_dialog(self):
        """Open the 'Create a dashboard' dialog for the open report."""
        current = self._current_dashboard
        if current is None or current.kind != REPORT_KIND or not self._kind_on(DASHBOARD_KIND):
            return None
        if self._copyable_dashboard(current.asset_id) is None:
            return None

        def _open():
            cur = self._current_dashboard
            if cur is None or cur.kind != REPORT_KIND or not self._kind_on(DASHBOARD_KIND):
                return None
            source = self._copyable_dashboard(cur.asset_id)
            if source is None:
                return None
            default_title = unique_title(
                self.store, self._user_id, f"{source.title} dashboard", DASHBOARD_KIND
            )
            return open_create_copy_dialog(
                source,
                DASHBOARD_KIND,
                default_title=default_title,
                validate_title=lambda title: self._validate_copy_title(title, DASHBOARD_KIND),
                on_create=lambda title, empty: self._create_dashboard_from_report(
                    title=title, empty=empty
                ),
            )

        return self._confirm_unsaved(_open, discard_on_leave=True)

    def _undo_created_copy(
        self,
        created_id: str,
        created_owner: str,
        created_title: str,
        source_id: str,
        *,
        created_revision: int,
        source_revision: int,
        created_metadata: tuple,
        source_metadata: tuple,
        restored_report: dict | None = None,
    ) -> None:
        """Delete a newly copied asset and return to its source asset."""
        if self._has_unsaved_changes():
            self._notify("warning", "Save or discard your edits before undoing creation.")
            return
        source = None
        try:
            created = self.store._load_any(created_id)
            if (
                created is None
                or created_revision is None
                or created.revision != created_revision
                or created._metadata() != created_metadata
                or not self._can_edit_dashboard(created)
            ):
                self._notify(
                    "warning", "The copy changed or is no longer editable. Undo cancelled."
                )
                return
            if restored_report is not None:
                source = self.store.load_for_access(
                    self._identity, source_id, default_allow=self._default_allow()
                )
                if source is None:
                    self._notify(
                        "error",
                        "Could not restore the report because the source dashboard is gone "
                        "or you can no longer open it.",
                    )
                    return
                if not self._can_edit_dashboard(source):
                    self._notify(
                        "error",
                        "You no longer have edit access to the source dashboard, so undo was cancelled.",
                    )
                    return
                if source.revision != source_revision or source._metadata() != source_metadata:
                    self._notify("warning", "The source dashboard changed. Undo cancelled.")
                    return
                source._expected_metadata = source_metadata
                previous = source.report
                source.report = copy.deepcopy(restored_report)
                self.store.save_asset(source)
            try:
                if not self.store.delete_asset_unless_discussed(
                    created_owner, created_id, created_revision
                ):
                    raise AssetStoreError("The copy changed or has comments. Undo cancelled.")
            except Exception:
                if source is not None:
                    source.report = previous
                    self.store.save_asset(source)
                raise
        except Exception as exc:
            self._notify_store_failure("undo", exc)
            return
        if self._current_dashboard is not None and self._current_dashboard.asset_id == created_id:
            self._editor.dirty = False
        self._refresh_sidebar_dashboards()
        self._editor._dashboard_bar.refresh_related()
        self._navigate_to(f"{ASSET_ROUTE_PREFIX}{source_id}")
        self._snackbar.show(f'Undid creating "{created_title}".')

    def _finish_created_copy(
        self,
        source: AssetModel,
        title: str,
        kind: str,
        build_model: t.Callable[[AssetModel], AssetModel],
        *,
        pending_edit_mode: str | None = None,
        save_source: t.Callable[[AssetModel], AssetModel] | None = None,
        restored_report: dict | None = None,
        owner: str | None = None,
        edit: bool = True,
    ) -> AssetModel | None:
        """Create, persist, navigate to and offer Undo for a newly copied asset.

        The new asset belongs to *owner*, or to the current user when None,
        and opens in edit mode unless *edit* is False.
        """
        try:
            created = self.store.create_asset(owner or self._user_id, title, kind=kind)
            model = build_model(created)
            model.revision = created.revision
            model._creation_id = created._creation_id
            try:
                self.store.save_asset(model)
            except AssetConflictError:
                # The reservation may now belong to a different copy.
                raise
            except Exception:
                self.store.delete_asset(created.user_id, created.asset_id)
                raise
            if save_source is not None:
                try:
                    source = save_source(model)
                except Exception:
                    self.store.delete_asset(created.user_id, created.asset_id)
                    raise
        except Exception as exc:
            self._notify_store_failure("create", exc)
            return None
        self._refresh_sidebar_dashboards()
        self._editor._dashboard_bar.refresh_related()
        if pending_edit_mode is not None:
            self._pending_edit_mode = (model.asset_id, pending_edit_mode)
        self._request_navigation(
            f"{ASSET_ROUTE_PREFIX}{model.asset_id}", search="?edit=true" if edit else ""
        )
        self._snackbar.show(
            f'Created "{model.title}" from {source.title}',
            actions=[
                (
                    "Undo",
                    partial(
                        self._undo_created_copy,
                        model.asset_id,
                        model.user_id,
                        model.title,
                        source.asset_id,
                        created_revision=model.revision,
                        source_revision=source.revision,
                        created_metadata=model._metadata(),
                        source_metadata=source._metadata(),
                        restored_report=restored_report,
                    ),
                )
            ],
        )
        return model

    def _make_standalone_report(
        self, *, title: str | None = None, empty: bool = False
    ) -> AssetModel | None:
        """Create a report asset from the open dashboard by copying its whole graph.

        Copies every node, edge, group, parameter, filter and provenance turn
        through :func:`~panel_flowdash.graph_ops.copy_nodes` (via
        :func:`~panel_flowdash.standalone_report.standalone_report`), seeds the
        blocks from :func:`~panel_flowdash.report.report_blocks` (or starts
        empty when *empty* is True), opens the new report in edit mode and
        offers Undo in a snackbar.
        """
        from panel_flowdash.report import report_blocks
        from panel_flowdash.standalone_report import standalone_report

        current = self._current_dashboard
        if current is None or current.kind != DASHBOARD_KIND or not self._kind_on(REPORT_KIND):
            return None
        source = self._copyable_dashboard(current.asset_id)
        if source is None:
            return None
        resolved = report_blocks(self._editor)
        blocks = [] if empty else resolved.blocks
        chosen = (title or "").strip() or unique_title(
            self.store, self._user_id, f"{source.title} report", REPORT_KIND
        )
        return self._finish_created_copy(
            source,
            chosen,
            REPORT_KIND,
            lambda created: standalone_report(
                source,
                blocks,
                asset_id=created.asset_id,
                user_id=created.user_id,
                title=created.title,
            ),
        )

    def _create_dashboard_from_report(
        self, *, title: str | None = None, empty: bool = False
    ) -> AssetModel | None:
        """Create a dashboard asset from the open report by copying its whole graph."""
        from panel_flowdash.standalone_report import dashboard_from_report

        current = self._current_dashboard
        if current is None or current.kind != REPORT_KIND or not self._kind_on(DASHBOARD_KIND):
            return None
        source = self._copyable_dashboard(current.asset_id)
        if source is None:
            return None
        chosen = (title or "").strip() or unique_title(
            self.store, self._user_id, f"{source.title} dashboard", DASHBOARD_KIND
        )
        tile_boxes = {
            item["instance_id"]: self._editor._tile_box(item) for item in self._editor._tile_items
        }
        ref_width = int(self._editor._tile_bands()[0])
        return self._finish_created_copy(
            source,
            chosen,
            DASHBOARD_KIND,
            lambda created: dashboard_from_report(
                source,
                asset_id=created.asset_id,
                user_id=created.user_id,
                title=created.title,
                tile_boxes=tile_boxes,
                empty=empty,
                reference_width=ref_width,
            ),
            pending_edit_mode="dashboard",
        )

    def _open_embedded_report(self) -> AssetModel | None:
        """Open a legacy embedded report carried by the open dashboard.

        Editors promote it into a separate report asset and clear ``report``
        from the dashboard in one undoable edit; viewers see the embedded
        report read-only until an editor promotes it.
        """
        current = self._current_dashboard
        if current is None or current.kind != DASHBOARD_KIND or current.report is None:
            return None
        if self._can_edit_dashboard(current) and self._kind_on(REPORT_KIND):
            return self._confirm_unsaved(self._promote_embedded_report, discard_on_leave=True)
        self._editor.surface = "report"
        return None

    def _promote_embedded_report(self) -> AssetModel | None:
        """Promote the open dashboard's authored embedded report into a report asset."""
        from panel_flowdash.standalone_report import standalone_report

        current = self._current_dashboard
        if (
            current is None
            or current.kind != DASHBOARD_KIND
            or current.report is None
            or not self._kind_on(REPORT_KIND)
            or not self._can_edit_dashboard(current)
        ):
            return None
        source = self._copyable_dashboard(current.asset_id)
        if source is None or source.report is None:
            return None
        original_report = copy.deepcopy(source.report)
        raw_title = (original_report.get("title") or "").strip()
        base_title = raw_title or f"{source.title} report"
        # Promotion moves shared content out of the dashboard, so the report stays
        # with the dashboard's owner and audience rather than becoming private to
        # whichever editor happened to open it first.
        owner = source.user_id or self._user_id
        chosen = unique_title(self.store, owner, base_title, REPORT_KIND)

        def _clear_embedded(model: AssetModel) -> AssetModel:
            prev_report = copy.deepcopy(self._editor.report)
            prev_dirty = self._editor.dirty
            report_cleared = False
            try:
                self._editor.set_report(
                    None,
                    label=f'Moved report to "{model.title}"',
                    coalesce=False,
                )
                report_cleared = True
                return self._editor.save()
            except Exception:
                if report_cleared:
                    try:
                        undone = self._editor.undo(whole_runs=False)
                    except Exception:
                        undone = False
                    if not undone or self._editor.report != prev_report:
                        self._editor._report = prev_report
                    self._editor.dirty = prev_dirty
                    self._editor._dashboard_bar.sync()
                raise

        return self._finish_created_copy(
            source,
            chosen,
            REPORT_KIND,
            lambda created: standalone_report(
                source,
                original_report.get("blocks") or [],
                asset_id=created.asset_id,
                user_id=created.user_id,
                title=created.title,
                permission=source.permission,
            ),
            save_source=_clear_embedded,
            restored_report=original_report,
            owner=owner,
            # The editor asked to read the dashboard's report, so it opens as viewers see it.
            edit=False,
        )

    def _duplicate_current_asset(self) -> AssetModel | None:
        """Duplicate the open dashboard or report from its overflow menu."""
        current = self._current_dashboard
        if current is None or not self._kind_on(current.kind):
            return None
        return self._duplicate_dashboard(current.asset_id)

    def _related_assets(
        self,
        model: AssetModel,
        *,
        prefetched: t.Mapping[str, list[AssetModel]] | None = None,
    ) -> list:
        """Return accessible dashboards and reports linked to *model* by source/copied_from."""
        from panel_flowdash.standalone_report import related_assets

        if model.kind not in (DASHBOARD_KIND, REPORT_KIND):
            return []
        candidates: list[AssetModel] = []
        default_allow = self._default_allow()
        for kind in (DASHBOARD_KIND, REPORT_KIND):
            if not self._kind_on(kind):
                continue
            if prefetched is not None and kind in prefetched:
                candidates.extend(prefetched[kind])
            else:
                candidates.extend(
                    self.store.list_accessible(
                        self._identity, default_allow=default_allow, kind=kind
                    )
                )
        return related_assets(model, candidates, allowed_kinds=self._asset_kinds)

    def _report_origin_info(self, report: AssetModel) -> tuple[str, str, str] | None:
        """Return ``(source_id, source_title, short_date)`` for *report*'s origin line, or None."""
        from panel_flowdash.standalone_report import format_short_date

        if (
            report.kind != REPORT_KIND
            or report.source is None
            or not self._kind_on(DASHBOARD_KIND)
        ):
            return None
        source = self.store.load_for_access(
            self._identity, report.source, default_allow=self._default_allow()
        )
        if source is None or source.kind != DASHBOARD_KIND:
            return None
        return (source.asset_id, source.title, format_short_date(report.created_at))

    def _open_related_asset(self, asset_id: str):
        if asset_id:
            self._request_navigation(f"{ASSET_ROUTE_PREFIX}{asset_id}")

    def _asset_lineage(self, model: AssetModel) -> str:
        """Return the markup of what *model* reads and what uses it, for its info popup."""
        lineage = self.lineage
        if lineage is None:
            return ""
        titles = {cid: entry.title for cid, entry in self._component_entries.items()}
        return asset_lineage_markup(
            lineage,
            model.asset_id,
            self._identity,
            default_allow=self._default_allow(),
            component_titles=titles,
        )

    def _start_asking(self, origin: str, template: str | None = None):
        """Turn Ask on for a new dashboard, opening the assistant with questions to start from.

        *origin* is "blank" or "template", and *template* the template's id.
        """
        session = self._agent_session
        editor = self._editor
        if session is None or not editor.assistant or not editor.editable or editor.read_only:
            return
        # Taken away since the session opened: the assistant is not offered.
        if not self._assistant_still_allowed():
            return
        from panel_flowdash.agent.starters import StarterContext, data_tables

        # A new dashboard shows its canvas, and the drawer its chat, whatever was open before.
        editor.surface = "canvas"
        session.drawer.tab = "chat"
        # A drawer that covers the canvas, as on a phone, holds the questions until it is
        # opened. The editor learns it is on a phone once shown, the drawer the window's width
        # on every page.
        covers = editor._phone or getattr(session.drawer, "_variant", None) == "temporary"
        editor.ask = not covers
        dashboard = editor.dashboard
        session.starters.offer(
            lambda: StarterContext(
                identity=self._identity,
                asset_id=dashboard.asset_id,
                title=dashboard.title,
                origin=origin,
                template=template,
                tables=tuple(data_tables(editor)),
            ),
            self.agent_starters,
        )

    def _request_new_dashboard(self, title_str: str) -> bool:
        """Create a dashboard, first asking about unsaved changes on the current one.

        Returns False only if creating failed right away, so the create dialog
        stays open with the error.
        """
        if not self._has_unsaved_changes():
            return self._create_new_dashboard(title_str)
        self._confirm_unsaved(partial(self._create_new_dashboard, title_str))
        return True

    def _delete_dashboard(self, asset_id: str, kind: str | None = None) -> bool:
        """Delete a dashboard, returning whether it was deleted.

        *kind* names it in the toast, looked up when not given.
        """
        if not self._can_administer_dashboard(asset_id):
            self._notify("error", "You are not allowed to delete this dashboard.")
            return False
        was_current = bool(
            self._current_dashboard and self._current_dashboard.asset_id == asset_id
        )
        kind = kind or self._kind_of(asset_id)
        try:
            owner = self.store.get_owner(asset_id) or self._user_id
            deleted = self.store.delete_asset(owner, asset_id)
        except Exception as exc:
            self._notify_store_failure("delete", exc)
            return False
        if not deleted:
            self._notify("error", "The dashboard could not be deleted.", duration=5000)
            self._refresh_sidebar_dashboards()
            return False
        if was_current:
            self._current_dashboard = None
            self._reset_canvas()
            self._dirty = False

        self._refresh_sidebar_dashboards()
        self._notify("info", f"{kind.capitalize()} deleted.", duration=3000)

        if was_current:
            self._navigate_to("/")
        elif self._on_launcher():
            self._page.main = [
                self._nav_content(self._home_content(route_path())),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
                self._share_dialog_host,
            ]
        return True

    def _rename_dashboard(self, asset_id: str, new_title: str) -> bool:
        """Rename a dashboard, returning whether it was renamed."""
        new_title = new_title.strip()
        if not new_title:
            return False
        if not self._can_administer_dashboard(asset_id):
            self._notify("error", "You are not allowed to rename this dashboard.")
            return False
        try:
            owner = self.store.get_owner(asset_id) or self._user_id
            renamed = self.store.rename_asset(owner, asset_id, new_title)
        except Exception as exc:
            self._show_dialog_name_error(self._notify_store_failure("rename", exc))
            return False
        if not renamed:
            message = "The dashboard could not be renamed."
            self._notify("error", message, duration=5000)
            self._show_dialog_name_error(message)
            self._refresh_sidebar_dashboards()
            return False
        if self._current_dashboard and self._current_dashboard.asset_id == asset_id:
            self._editor.title_renamed(new_title)
        self._refresh_sidebar_dashboards()
        return True

    def _refresh_sidebar_dashboards(self):
        if self._menu_list_obj is not None:
            dash_items = self._get_dashboard_menu_items()
            items = list(self._menu_list.items)
            items[-1] = {**items[-1], "items": dash_items}
            self._menu_list.items = items
        self._refresh_menu_bar()
        if self._shell is not None:
            if self._kind_on(DASHBOARD_KIND):
                self._shell.refresh(DASHBOARDS_SECTION_ID)
            if self._lists_chats():
                self._shell.refresh(CHATS_SECTION_ID)
            if self._kind_on(REPORT_KIND):
                self._shell.refresh(REPORTS_SECTION_ID)
        if self._dashboards_launcher is not None:
            self._dashboards_launcher.refresh()
        if self._chats_launcher is not None:
            self._chats_launcher.refresh()
        if self._reports_launcher is not None:
            self._reports_launcher.refresh()
        self._editor._dashboard_bar.sync()
        if self._launcher is not None and self._on_launcher():
            self._launcher.refresh()
        if self._home_page is not None and self._home_page.ask is not None:
            self._home_page.ask.refresh_chats()

    def _on_launcher(self) -> bool:
        """Whether the launcher is the page shown now."""
        return (
            pn.state.location is not None
            and route_path() in ("/", *LAUNCHER_ROUTES)
            and self._current_dashboard is None
        )

    def _build_launcher(self):
        """Return the launcher page, refreshed from the store; one instance per session."""
        if self._launcher is None:
            self._launcher = Launcher(app=self)
        else:
            self._launcher.refresh()
        return self._launcher

    def _home_content(self, pathname: str):
        """Return the page *pathname*, ``/`` or a launcher route, shows: the Ask home or the launcher."""
        if pathname != "/" or self.home != "explore":
            return self._build_launcher()
        if self._home_page is None:
            self._home_page = HomePage(self)
        else:
            self._home_page.refresh()
        return self._home_page

    def _can_ask(self) -> bool:
        """Whether the session has a model to ask questions with on Home and in chats."""
        # Only `ExploreFeed.attach` gives the feed a runner, so no feed means none.
        feed = self._editor._explore_feed
        return feed is not None and feed.runner is not None

    def _chats_offered(self) -> bool:
        """Whether chats are listed: with a model, to an admin, or to someone with chats to reread.

        Without a model there are no chat features, so someone with no chats
        and no way to set a model up is not shown Chats at all.
        """
        return self._can_ask() or self.is_admin or bool(own_chats(self))

    def _rail_choice(self) -> bool:
        """Return whether the session's person last left the navigation rail shown, by default yes."""
        person = getattr(self, "_person_record", _UNREAD)
        if person is _UNREAD:
            try:
                shown = self._usage_ledger().preference(self._identity.user, RAIL_PREFERENCE)
            except OSError:
                shown = None
        else:
            preferences = person.get("preferences") if isinstance(person, dict) else None
            shown = preferences.get(RAIL_PREFERENCE) if isinstance(preferences, dict) else None
        return shown if isinstance(shown, bool) else True

    def _remember_rail_choice(self, event):
        """Remember whether the person showed or hid the rail, for their next visit."""
        try:
            self._usage_ledger().set_preference(self._identity.user, RAIL_PREFERENCE, event.new)
        except OSError:
            logger.debug("Could not remember the rail choice", exc_info=True)

    def _show_ask_home(self):
        """Go to Home, where the Ask landing is."""
        self._request_navigation("/")

    def _ask_from_home(
        self, question: str, chips: t.Sequence[DataChip] = (), model_id: str | None = None
    ) -> bool:
        """Start a chat asking *question* about *chips*, returning whether it started.

        The chat is named from the question and scoped to the chips, and
        opens on its Explore view, which asks the question with *model_id*.
        """
        question = question.strip()
        if not question or not self._kind_on(CHAT_KIND):
            return False
        try:
            chat = self.store.create_asset(self._user_id, chat_title(question), kind=CHAT_KIND)
            if chips:
                set_chat_scope(chat, chips)
                self.store.save_asset(chat)
        except Exception as exc:
            self._notify_store_failure("create", exc)
            return False
        self._home_question = (chat.asset_id, question, model_id)
        self._refresh_sidebar_dashboards()
        self._navigate_to(f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        return True

    def _open_chat_id(self) -> str | None:
        current = self._current_dashboard
        return current.asset_id if current is not None and current.kind == CHAT_KIND else None

    def _rename_open_chat(self, title: str) -> bool:
        asset_id = self._open_chat_id()
        return asset_id is not None and self._rename_dashboard(asset_id, title)

    def _delete_open_chat(self):
        asset_id = self._open_chat_id()
        if asset_id is not None:
            self._open_delete_dialog(asset_id, self._current_dashboard.title)

    def _ask_in_new_chat(self, question: str, chips: t.Sequence[DataChip] = ()) -> bool:
        """Ask *question* in a new chat, with the open chat's model."""
        feed = self._editor.explore_feed
        model_id = feed.model_id
        return self._ask_from_home(question, [DataChip.coerce(c) for c in chips], model_id)

    def _offered_chips(self) -> list[DataChip]:
        """Return the data chips a chat may be scoped to, from the `data_chips` hook."""
        if self.data_chips is None:
            return []
        try:
            return read_chips(self.data_chips(self._identity))
        except Exception:
            logger.exception("The data chips hook failed")
            return []

    def _set_open_chat_scope(self, chips: t.Sequence[DataChip]):
        if self._open_chat_id() is not None and not self._editor.read_only:
            note_on_chat(
                self._editor, SCOPE_SETTING, [DataChip.coerce(c).to_dict() for c in chips]
            )

    def _ask_pending_question(self, asset_id: str):
        """Ask the question a chat was started with on the Ask home, once the chat is open."""
        pending = self._home_question
        if pending is None or pending[0] != asset_id:
            return
        self._home_question = None
        _, question, model_id = pending
        feed = self._editor.explore_feed
        if feed.runner is None or self._editor.read_only:
            logger.warning(
                "Could not ask %r on chat %s: %s",
                question,
                asset_id,
                "it is read-only" if feed.runner is not None else "Explore has no agent",
            )
            return
        chat = feed.chat
        if model_id and "model_id" in chat.param:
            chat.model_id = model_id
        pn.state.execute(partial(chat.submit, question), schedule=True)

    def _apply_layout_config(self, content, route):
        """Run the ``configure_layout`` hook for the current navigation, if any."""
        if self.configure_layout is None:
            return
        try:
            self.configure_layout(self, content, route)
        except Exception:
            logger.exception("configure_layout hook failed for route '%s'", route)

    async def _show_home_dashboard(self, generation: int) -> bool:
        """Render the configured home dashboard on '/'. Returns whether it was shown.

        Falls back to the launcher grid (by returning ``False``) if the
        configured dashboard cannot be resolved or the current identity is not
        authorized to view it.
        """
        model = self.store.find_by_id_or_title(
            self.home_dashboard, self._identity, default_allow=self._default_allow()
        )
        if model is None:
            logger.warning("Configured home dashboard not found: '%s'", self.home_dashboard)
            return False
        if not self._kind_on(model.kind):
            return False
        if (
            self.store.load_for_access(
                self._identity, model.asset_id, default_allow=self._default_allow()
            )
            is None
        ):
            return False
        # Loading shows a placeholder of its own, see `_show_asset_loading`.
        await self._run_navigation_task(
            self._load_dashboard(model.asset_id, edit=False, generation=generation)
        )
        return True

    # Navigation swaps the page while it awaits, so it holds the Document lock
    # throughout. Unlocked, a locked callback running meanwhile on a worker
    # thread can change models of the incoming page and send that change
    # before the held page swap, which the browser rejects as referencing
    # models it does not know, so the page swap never shows. Browser events
    # wait for the navigation to finish meanwhile.
    @pn.io.with_lock
    async def _load_page_layout(self):
        if not self._may_act():
            return
        with reading_once():
            try:
                await self._show_route()
                shown = self._shown_page
                if shown is not None and self._page.main is not shown[1]:
                    # Another page replaced the section's or page's column.
                    self._content_wrapper = self._shown_page = None
            finally:
                self._sync_document_title()

    async def _show_route(self):
        if pn.state.location is None:
            return
        pathname = route_path()
        # Deprecated routes redirect, replacing their history entry.
        if pathname.startswith(DASH_ROUTE_PREFIX):
            warn_deprecated(
                f"The {DASH_ROUTE_PREFIX}<id> route",
                f"{ASSET_ROUTE_PREFIX}<id>",
                category=FutureWarning,
            )
            pathname = ASSET_ROUTE_PREFIX + pathname[len(DASH_ROUTE_PREFIX) :]
            navigate(pathname, pn.state.location.search or "", replace=True)
        elif pathname in LAUNCHER_ROUTES:
            pathname = "/"
            search = home_view_search(pn.state.location.search, HOME_BROWSE)
            navigate(pathname, search, replace=True)
            self._sync_menu_active(pathname, search)
        if self._wizard_due:
            self._wizard_due = False
            # Only the home page gives way to the wizard, so a shared link
            # still opens what it points at.
            if pathname in ("/", *LAUNCHER_ROUTES):
                self._navigate_to(f"{ADMIN_ROUTE}/{SETUP_SECTION}", replace=True)
                return
        generation = self._begin_navigation()
        search = pn.state.location.search or ""
        # Importing pending pages awaits, so a newer navigation may have started.
        await self._resolve_pending_entries()
        if not self._is_current_navigation(generation):
            return

        if self._permissions_error is not None:
            self._leave_dashboard()
            self._set_sidebar_views([])
            self._page.main = [
                alert_pane(
                    f"**Access is denied.** {escape_markdown(self._permissions_error)}",
                    alert_type="danger",
                ),
                self._overlay,
            ]
            return

        if (off := self._turned_off_at(pathname)) is not None:
            self._notify(
                "info", f"{_KIND_PLURALS[off]} are turned off in this app.", duration=4000
            )
            self._navigate_to("/", replace=True)
            return

        if pathname in ("/", *LAUNCHER_ROUTES):
            if (
                pathname == "/"
                and self.home_dashboard
                and home_view(search) != HOME_BROWSE
                and await self._show_home_dashboard(generation)
            ):
                return
            if not self._is_current_navigation(generation):
                return
            self._leave_dashboard()
            self._set_sidebar_views([])
            self._page.sidebar_open = False
            launcher = self._home_content(pathname)
            self._apply_layout_config(launcher, pathname)
            # The launcher's Share action opens the editor's settings dialog,
            # which is otherwise only mounted with the editor.
            self._page.main = [
                self._nav_content(launcher),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
                self._share_dialog_host,
            ]
            return

        if pathname == COMPONENTS_ROUTE:
            self._leave_dashboard()
            # Arriving from a dashboard must not keep its components running.
            self._reset_canvas()
            gallery = ComponentGallery(self)
            async with self._loading_screen():
                await self._run_navigation_task(gallery.load())
            if not self._is_current_navigation(generation):
                return
            self._apply_layout_config(gallery, pathname)
            self._page.main = [
                self._nav_content(gallery),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
            ]
            return

        if pathname == ADMIN_ROUTE or pathname.startswith(f"{ADMIN_ROUTE}/"):
            # Redirects match exact /admin/<section> paths (with trailing slash stripped).
            section = pathname[len(ADMIN_ROUTE) :].strip("/")
            redirect = self.admin_section_redirects.get(section)
            if section in OLD_SECTION_NAMES:
                warn_deprecated(
                    f"The {ADMIN_ROUTE}/{section} route",
                    f"{ADMIN_ROUTE}/{OLD_SECTION_NAMES[section]}",
                    category=FutureWarning,
                )
            if redirect is None and section in OLD_SECTION_NAMES:
                redirect = self.admin_section_redirects.get(OLD_SECTION_NAMES[section])
                redirect = redirect or f"{ADMIN_ROUTE}/{OLD_SECTION_NAMES[section]}"
            elif redirect is None:
                old = next((o for o, n in OLD_SECTION_NAMES.items() if n == section), None)
                redirect = self.admin_section_redirects.get(old) if old else None
            if redirect:
                self._navigate_url(redirect, replace=True)
                return
            self._leave_dashboard()
            self._reset_canvas()
            self._set_sidebar_views([])
            view = self._admin_view(pathname)
            if not self._is_current_navigation(generation):
                # Checking admin rights retired the session, which keeps its page empty.
                return
            self._apply_layout_config(view, pathname)
            self._page.main = [
                self._nav_content(view),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
            ]
            if self._shell is not None:
                self._shell.sync(pathname)
            return

        if pathname.startswith(ASSET_ROUTE_PREFIX):
            asset_id = pathname[len(ASSET_ROUTE_PREFIX) :].strip("/")
            if asset_id:
                edit_requested = "edit=true" in search
                await self._run_navigation_task(
                    self._load_dashboard(asset_id, edit=edit_requested, generation=generation)
                )
                return

        self._leave_dashboard()
        matched_section = self._section_for_path(pathname)
        key = tuple(pathname.strip("/").split("/"))
        if matched_section is not None or (len(key) == 2 and self._entry_from_key(key)):
            if matched_section is not None:
                section, subpath = matched_section
                # Arriving from a dashboard must not keep its components running.
                self._reset_canvas()
                content = await self._render_section_view(section, subpath)
            else:
                self._set_sidebar_views([])
                content = await self._render_page(key)
            if not self._is_current_navigation(generation):
                return
            self._apply_layout_config(content, pathname)
            self._page.main = [
                self._nav_content(self._page_wrapper(content)),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
                *([self._share_dialog_host] if isinstance(content, Launcher) else []),
            ]
            self._shown_page = (
                section.id if matched_section is not None else None,
                self._page.main,
            )
            if self._shell is not None:
                self._shell.sync(pathname, search)
        else:
            self._set_sidebar_views([])
            self._apply_layout_config(None, pathname)
            main = [
                self._route_state_view(pathname),
                self._action_dialogs,
                *self._page_dialogs,
                self._overlay,
            ]
            if self._shell is not None:
                main[0] = self._nav_content(main[0])
            elif not self._menubar_mode:
                main.append(self._nav_drawer)
            self._page.main = main

    def _preset_component_ids(self) -> set[str]:
        """Return the scanned components whose palette presets only an import supplies."""
        return {
            component_id
            for component_id, entry in self._editor._component_entries.items()
            if entry.metadata.presets_pending and entry.app is None
        }

    def _on_editable(self, event):
        if event.new:
            self._import_preset_components()

    def _import_preset_components(self):
        """Import the scanned components with palette presets, off the event loop, then refresh the palette."""
        pending = self._preset_component_ids() - self._preset_loading
        if not pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._editor.ensure_components_loaded(pending)
            self._refresh_palette()
            return
        self._preset_loading |= pending
        task = loop.create_task(self._load_preset_components(pending))
        self._preset_tasks.add(task)
        task.add_done_callback(self._preset_tasks.discard)

    async def _load_preset_components(self, component_ids: set[str]):
        try:
            await self._ensure_components_loaded(component_ids)
        finally:
            self._preset_loading -= component_ids
        self._refresh_palette()

    def _refresh_palette(self):
        """Refresh the palette if it is built; a later build reads the loaded presets itself."""
        if self._editor._palette_panel_obj is not None:
            self._editor._palette_panel_obj.refresh()

    def _sync_share_entry(self, event):
        """Let a phone's overflow menu share the dashboard while the Share button shows."""
        bar = self._editor._dashboard_bar
        bar.on_share = self._share_current_dashboard if event.new else None

    @pn.io.hold()
    def _show_edit_mode(self, view: str | None = None):
        current = self._current_dashboard
        if current is None:
            return
        can_admin, can_edit = self._dashboard_rights(current.asset_id)
        if not can_edit:
            # Every way in (a link, Back, the bar's menu, a message from the page)
            # ends here, so a viewer stays in view mode whatever asked.
            self._show_view_mode()
            return
        # Sharing changes who may open the dashboard, so it is an edit action.
        self._share_button.visible = can_admin and current.kind != CHAT_KIND
        self._editor.read_only = not can_edit
        self._editor._start_edit(view)
        self._import_preset_components()
        if pn.state.location is not None:
            search = "?edit=true"
            if view and _edit_view(pn.state.location.search) == view:
                search += f"&view={view}"
            pn.state.location.param.update(search=search)

    @pn.io.hold()
    def _show_view_mode(self):
        current = self._current_dashboard
        _can_admin, can_edit = (
            self._dashboard_rights(current.asset_id) if current else (False, False)
        )
        self._share_button.visible = False
        # The editor treats a read-only session as a viewer, e.g. for inspecting
        # outputs. Without a dashboard (the components route) there is nothing to refuse.
        self._editor.param.update(editable=False, read_only=current is not None and not can_edit)
        if pn.state.location is not None:
            pn.state.location.param.update(search="")

    def _on_fullscreen(self, event):
        """Drop ``?kiosk=1`` once the full screen layout it opened is left."""
        location = pn.state.location
        if not event.new and location is not None and _is_kiosk(location.search):
            navigate(route_path(), _without_query(location.search, "kiosk"), replace=True)

    def _on_dashboard_bar_mode(self, mode: str):
        """Switch modes from the dashboard bar, keeping ``?edit=true`` in step.

        Leaving edit mode with unsaved changes goes through the unsaved-changes
        dialog, whose answers reload the dashboard in view mode.
        """
        location = pn.state.location
        if mode == "edit":
            self._show_edit_mode()
        elif self._has_unsaved_changes() and location is not None:
            self._request_navigation(route_path())
        else:
            self._show_view_mode()

    def _show_in_editor(self, _instance_id: str):
        """Open the current dashboard on its wiring canvas, from a tile's "Show in editor"."""
        if self._current_dashboard is None:
            return
        split = self._editor.split and not self._editor._phone
        self._show_edit_mode("split" if split else "dataflow")

    def _dashboard_rights(self, dashboard: str | AssetModel) -> tuple[bool, bool]:
        """Whether the current identity may administer and may edit a dashboard."""
        if isinstance(dashboard, str):
            dashboard = self.store._load_any(dashboard)
            if dashboard is None:
                return False, False
        if self._can_administer_dashboard(dashboard):
            return True, True
        return False, self._can_edit_dashboard(dashboard)

    _ADMIN_DASHBOARD_ACTIONS = (
        {"label": "Edit", "icon": "edit"},
        {"label": "Rename", "icon": "drive_file_rename_outline"},
        {"label": "Duplicate", "icon": "content_copy"},
        {"label": "Share", "icon": "person_add"},
        {"label": "Download as file", "icon": "download"},
        {"label": "Download as YAML", "icon": "data_object"},
        {"label": "Delete", "icon": "delete", "color": "error"},
    )

    _EDITOR_DASHBOARD_ACTIONS = ({"label": "Edit", "icon": "edit"},)

    _VIEWER_DASHBOARD_ACTIONS = (
        {"label": "Duplicate", "icon": "content_copy"},
        {"label": "Download as file", "icon": "download"},
        {"label": "Download as YAML", "icon": "data_object"},
    )

    def _dashboard_actions(
        self, can_admin: bool, can_edit: bool = False, can_copy: bool = True
    ) -> tuple:
        """Menu actions for a dashboard, gated by administration and edit rights.

        An editor gets ``_EDITOR_DASHBOARD_ACTIONS`` followed by the viewer
        actions it does not already have. A viewer gets no actions when
        *can_copy* is false, see :meth:`_can_copy_dashboard`.
        """
        if can_admin:
            return self._ADMIN_DASHBOARD_ACTIONS
        if not can_edit:
            return self._VIEWER_DASHBOARD_ACTIONS if can_copy else ()
        keys = {self._action_key(action) for action in self._EDITOR_DASHBOARD_ACTIONS}
        return (
            *self._EDITOR_DASHBOARD_ACTIONS,
            *(a for a in self._VIEWER_DASHBOARD_ACTIONS if self._action_key(a) not in keys),
        )

    def _dashboard_menu_actions(self, dashboard: AssetModel) -> tuple:
        """Return the :meth:`_dashboard_actions` the current identity gets for *dashboard*."""
        return self._dashboard_actions(
            *self._dashboard_rights(dashboard), can_copy=self._can_copy_dashboard(dashboard)
        )

    def _can_copy_dashboard(self, dashboard: AssetModel) -> bool:
        """Whether the current identity may duplicate or download *dashboard*.

        A copy is the copier's own dashboard, with full edit and inspect
        rights, so a viewer may only take one when the dashboard does not hide
        its outputs from viewers: either output inspection is off in this app
        or the dashboard's ``viewers_can_inspect`` setting allows it. Editors
        and administrators may always copy.
        """
        if self._can_edit_dashboard(dashboard):
            return True
        return not self._editor.inspect_outputs or bool(
            dashboard.settings.get("viewers_can_inspect", False)
        )

    @staticmethod
    def _action_key(action: dict) -> str:
        """Return the key an action dispatches under, matching pmui's ``on_action`` lookup."""
        return action.get("action", action["label"])

    def _get_dashboard_menu_items(self) -> list[dict]:
        items = []
        if not self._kind_on(DASHBOARD_KIND):
            return items
        dashboards = self.store.list_accessible(
            self._identity, default_allow=self._default_allow()
        )
        for d in dashboards:
            item = {
                "icon": "dashboard",
                "label": d.title,
                "path": f"{ASSET_ROUTE_PREFIX}{d.asset_id}",
                "disable_link": True,
            }
            actions = self._dashboard_menu_actions(d)
            if actions:
                item["actions"] = list(actions)
            items.append(item)
        items.append(
            {
                "icon": "add",
                "label": "New Dashboard",
                "path": "__new_dashboard__",
                "disable_link": True,
                "actions": [{"label": "Create", "icon": "add", "inline": True}],
            }
        )
        return items

    def _dashboard_id_from_path(self, path: str) -> str | None:
        if path and path.startswith(ASSET_ROUTE_PREFIX):
            return path[len(ASSET_ROUTE_PREFIX) :].strip("/")
        return None

    def _on_dashboard_action(self, action: str, asset_id: str, title: str):
        """Run the dashboard *action* on a dashboard.

        Every entry point (launcher card, nav drawer, header MenuBar) decodes its
        event and calls this. A subclass adds an action by extending
        ``_ADMIN_DASHBOARD_ACTIONS``, ``_EDITOR_DASHBOARD_ACTIONS`` or
        ``_VIEWER_DASHBOARD_ACTIONS``, then overrides this method to handle it
        and calls ``super()`` for the rest. The nav drawer registers a handler
        for every action of the three roles.

        *action* is the key from :meth:`_action_key`: the action dict's
        ``"action"`` entry if it has one, otherwise its ``"label"``. That is the
        same lookup pmui's ``MenuList.on_action`` uses.
        """
        if action == "Open":
            self._request_navigation(f"{ASSET_ROUTE_PREFIX}{asset_id}")
        elif action == "Edit":
            self._edit_dashboard(asset_id)
        elif action == "Rename":
            self._open_rename_dialog(asset_id, title)
        elif action == "Duplicate":
            self._duplicate_dashboard(asset_id)
        elif action == "Share":
            self._open_share_dialog(asset_id, title)
        elif action == "Download as file":
            self._download_dashboard(asset_id)
        elif action == "Download as YAML":
            self._download_dashboard(asset_id, "yaml")
        elif action == "Delete":
            self._open_delete_dialog(asset_id, title)

    def _readable_dashboard(self, asset_id: str) -> AssetModel | None:
        """Load a dashboard the current identity may open, or notify that it is gone."""
        model = self.store.load_for_access(
            self._identity, asset_id, default_allow=self._default_allow()
        )
        if model is None:
            self._notify("error", "The dashboard no longer exists or is not shared with you.")
        return model

    def _copyable_dashboard(self, asset_id: str) -> AssetModel | None:
        """Load a dashboard the current identity may copy, or notify why it may not."""
        model = self._readable_dashboard(asset_id)
        if model is not None and not self._can_copy_dashboard(model):
            self._notify(
                "error",
                "Only people who can edit this dashboard may duplicate or download it.",
                duration=4000,
            )
            return None
        return model

    def _duplicate_dashboard(self, asset_id: str) -> AssetModel | None:
        """Copy a dashboard as ``"<title> copy"``, owned by the current user and not shared."""
        source = self._copyable_dashboard(asset_id)
        if source is None:
            return None
        if not self._kind_on(source.kind):
            self._notify(
                "info",
                f"{_KIND_PLURALS[source.kind]} are turned off in this app.",
                duration=4000,
            )
            return None
        title = unique_title(self.store, self._user_id, f"{source.title} copy", source.kind)
        try:
            model = copy_dashboard(self.store, source, self._user_id, title)
        except Exception as exc:
            self._notify_store_failure("duplicate", exc)
            return None
        self._refresh_sidebar_dashboards()
        self._notify("success", f'Created "{model.title}".', duration=3000)
        return model

    def _download_dashboard(self, asset_id: str, extension: str = "json") -> bool:
        """Download the saved dashboard as the file the editor's Download button writes."""
        model = self._copyable_dashboard(asset_id)
        if model is None:
            return False
        restricted = self._editor._restricted_ids(model)
        send_download(
            self._downloader,
            model,
            restricted=restricted,
            extension=extension,
            # What others asked the agent is shown only to editors, and only
            # while no node is hidden from them, as the editor's Download does.
            questions=not restricted and self._can_edit_dashboard(model),
        )
        return True

    def _import_dashboard_file(self, filename: str, content: str | bytes) -> AssetModel | None:
        """Save a downloaded dashboard file as a new dashboard of the user and open it."""
        try:
            parsed = parse_dashboard_file(content, self._user_id)
        except ValueError as exc:
            self._notify("error", f"Could not import {filename}: {error_text(exc)}", duration=5000)
            return None
        try:
            parsed = self._editor._prepare_import(parsed, None)
        except PermissionError as exc:
            self._notify("error", f"Could not import {filename}: {error_text(exc)}", duration=8000)
            return None
        if not self._kind_on(parsed.kind):
            plural = _KIND_PLURALS[parsed.kind].lower()
            self._notify(
                "error", f"Could not import {filename}: {plural} are turned off.", duration=5000
            )
            return None
        title = unique_title(self.store, self._user_id, parsed.title, parsed.kind)
        try:
            model = copy_dashboard(
                self.store, parsed, self._user_id, title, record_provenance=False
            )
        except Exception as exc:
            self._notify_store_failure("import", exc)
            return None
        self._refresh_sidebar_dashboards()
        self._notify("success", f'Imported "{model.title}".', duration=3000)
        self._request_navigation(f"{ASSET_ROUTE_PREFIX}{model.asset_id}")
        return model

    def _build_downloader(self):
        """Build the hidden download behind "Download as file", mounted on every page."""
        self._downloader = build_downloader()
        return self._downloader

    def _close_nav_drawer(self):
        if self._nav_drawer_obj is not None:
            self._nav_drawer_obj.open = False

    def _edit_dashboard(self, asset_id: str):
        self._close_nav_drawer()
        target_path = f"{ASSET_ROUTE_PREFIX}{asset_id}"
        current = self._current_dashboard
        if current is not None and current.asset_id == asset_id and self._editor.editable:
            return
        if self._has_unsaved_changes():
            self._request_navigation(target_path, search="?edit=true")
            return
        navigate(target_path, "?edit=true")
        pn.state.execute(partial(self._load_dashboard_edit, asset_id))

    @pn.io.with_lock
    async def _load_dashboard_edit(self, asset_id: str):
        if not self._may_act():
            return
        generation = self._begin_navigation()
        await self._run_navigation_task(
            self._load_dashboard(asset_id, edit=True, generation=generation)
        )

    @staticmethod
    def _dialog_target(action: str, asset_id: str, kind: str) -> dict:
        """Return the dialog context for *action* on *asset_id*; a chat's or a report's says so."""
        context = {"action": action, "asset_id": asset_id}
        if kind != DASHBOARD_KIND:
            context["kind"] = kind
        return context

    @pn.io.hold()
    def _open_rename_dialog(self, asset_id: str, title: str):
        kind = self._kind_of(asset_id)
        dialog = self._reset_dialog(self._dialog_target("rename", asset_id, kind), title)
        dialog.title = f"Rename {kind}"
        self._show_what_breaks(asset_id, "They link to it by id, so they follow the new name.")
        self._close_nav_drawer()
        dialog.open = True

    @pn.io.hold()
    def _open_delete_dialog(self, asset_id: str, title: str):
        kind = self._kind_of(asset_id)
        dialog = self._reset_dialog(self._dialog_target("delete", asset_id, kind), title)
        self._dialog_message.object = escape_markdown(self._delete_consequence(asset_id))
        self._show_what_breaks(
            asset_id, "They keep what they copied from it, but lose their link back to it."
        )
        dialog.title = f"Delete {title}?"
        self._close_nav_drawer()
        dialog.open = True

    def _show_what_breaks(self, asset_id: str, effect: str) -> None:
        """Fill the dialog's what-breaks list for *asset_id* once it is worked out off the event loop."""
        context = self._dialog_context

        async def fill():
            markup = await asyncio.to_thread(self._what_breaks, asset_id, effect)
            if self._dialog_context is context:
                show_breaks(self._dialog_breaks, markup)

        pn.state.execute(fill)

    def _what_breaks(self, asset_id: str, effect: str) -> str:
        """Return the markup listing the assets made from or adding to *asset_id*, as this person may see them."""
        try:
            lineage = self.lineage
            if lineage is None:
                return ""
            uses, hidden = lineage.used_by_asset(asset_id).visible_to(
                self._identity, default_allow=self._default_allow(), store=self.store
            )
        except Exception:
            logger.exception("Could not work out what uses the asset %s", asset_id)
            return ""
        return what_breaks_markup(uses, hidden, effect)

    def _delete_consequence(self, asset_id: str) -> str:
        """Describe what deleting the dashboard removes, with counts when it loads."""
        try:
            model = self.store.load_for_access(
                self._identity, asset_id, default_allow=self._default_allow()
            )
        except Exception:
            logger.exception("Failed to load dashboard %s for the delete dialog", asset_id)
            model = None
        nodes = model.nodes() if model is not None else []
        edges = model.all_edges() if model is not None else []
        if not (nodes or edges):
            subject = "It is"
        else:
            n_items, n_edges = len(nodes), len(edges)
            subject = (
                f"Its {n_items} component{'s' * (n_items != 1)} and "
                f"{n_edges} connection{'s' * (n_edges != 1)} are"
            )
        return f"{subject} removed for everyone it is shared with. This can't be undone."

    def _on_nav_menu_action(self, action: str, item: dict):
        """Decode a nav drawer action into a dashboard id and dispatch it."""
        path = item.get("path", "")
        if path == "__new_dashboard__":
            if action == "Create":
                self._open_create_dialog()
            return
        asset_id = self._dashboard_id_from_path(path)
        if asset_id:
            self._on_dashboard_action(action, asset_id, item.get("label", ""))

    @pn.io.hold()
    def _open_create_dialog(
        self, kind: str = DASHBOARD_KIND, templates: bool = True, template: str | None = None
    ):
        """Ask for the name of a new dashboard, or a new report with *kind* ``"report"``.

        A dashboard may start from one of the offered templates, *template*
        picked first if given; pass *templates* False to start it blank. A
        report always starts blank.
        """
        if not self._kind_on(kind):
            return
        report = kind == REPORT_KIND
        offered = [] if report else self._offered_templates()
        dialog = self._reset_dialog({"action": "create", **({"kind": kind} if report else {})}, "")
        self._template_picker.reset(offered)
        self._template_picker.visible = bool(offered) and (templates or template is not None)
        if template is not None:
            self._template_picker.pick(template)
        dialog.title = "Create report" if report else "Create dashboard"
        dialog.open = True
        self._close_nav_drawer()

    def _offered_templates(self) -> list:
        """Return the templates this session may start a dashboard from, none when `templates` or dashboards are off."""
        if not self.templates or not self._kind_on(DASHBOARD_KIND):
            return []
        from panel_flowdash.templates import find_templates, offered_templates

        return offered_templates(self._editor, find_templates(self.project_dir))

    def _on_template_picked(self, event):
        """Name the new dashboard after the chosen template, unless the user named it."""
        picker = self._template_picker
        name = self._dialog_name_input.value_input or ""
        previous = picker._templates.get(event.old)
        if name.strip() and (previous is None or name != previous.name):
            return
        template = picker.template
        title = "" if template is None else unique_title(self.store, self._user_id, template.name)
        self._dialog_name_input.value = title

    def _sync_dialog_step(self, *_):
        """Label the dialog's buttons for the template step it is on."""
        picker = self._template_picker
        if self._dialog_context.get("action") != "create":
            self._dialog_back_button.visible = False
            return
        binding = picker.step == "bind" and picker.template is not None
        self._dialog_back_button.visible = binding
        self._dialog_name_input.visible = not binding
        label = "Next" if picker.template is not None and not binding else "Create dashboard"
        self._dialog_confirm_button.param.update(label=label, disabled=not self._dialog_valid())
        self._dialog.title = (
            f"Create dashboard: {picker.template.name}" if binding else "Create dashboard"
        )

    async def _views_fit(self) -> bool:
        """Whether the views bound to the chosen template can show their data; says why not."""
        from panel_flowdash.agent.ops import DashboardOps, OperationError
        from panel_flowdash.templates import TemplateError, fill_template

        picker = self._template_picker
        try:
            doc = fill_template(picker.template, picker.bindings())
            await DashboardOps(self._editor)._check_views(picker.template, doc)
        except (TemplateError, OperationError) as exc:
            self._notify(
                "error", f"Could not create the dashboard: {error_text(exc)}", duration=8000
            )
            return False
        return True

    async def _confirm_template(self, name: str):
        """Create the dashboard from the template once its views are known to show their data."""
        button = self._dialog_confirm_button
        button.loading = True
        try:
            if not await self._views_fit():
                return
        finally:
            button.loading = False
        if self._has_unsaved_changes():
            self._confirm_unsaved(partial(self._create_from_template, name))
            done = True
        else:
            done = self._create_from_template(name)
        if done:
            self._dialog.open = False
            self._dialog_context = {}

    def _create_from_template(self, title: str) -> bool:
        """Create a dashboard from the chosen template with the slots bound and open it to edit."""
        from panel_flowdash.templates import TemplateError

        picker = self._template_picker
        offered = {template.id for template in self._offered_templates()}
        if picker.template is None or picker.template.id not in offered:
            self._notify("error", "This template is no longer offered.", duration=6000)
            return False
        try:
            created = self._new_template_dashboard(picker.template, picker.bindings(), title)
        except (TemplateError, ValueError, PermissionError) as exc:
            self._notify(
                "error", f"Could not create the dashboard: {error_text(exc)}", duration=6000
            )
            return False
        except Exception as exc:
            self._show_dialog_name_error(self._notify_store_failure("create", exc))
            return False
        self._notify(
            "success", f'Created "{created.title}" from {picker.template.name}.', duration=3000
        )
        self._edit_dashboard(created.asset_id)
        return True

    def _new_template_dashboard(self, template, bindings: dict, title: str) -> AssetModel:
        """Save *template* filled in with *bindings* as a new dashboard of the user, titled *title*.

        The filled-in template is imported like a dashboard file: components
        this session may not use are left out (``_guard_restricted``).
        """
        from panel_flowdash.templates import fill_template

        return self._new_dashboard_from_document(
            fill_template(template, bindings), title.strip() or template.name, template.id
        )

    def _new_dashboard_from_document(
        self, doc: dict, title: str, template: str | None = None
    ) -> AssetModel:
        """Save a filled-in template document as a new dashboard of the user, titled *title*.

        *template* is the id of the template it was filled in from.
        """
        from panel_flowdash.templates import document_model

        if not self._kind_on(DASHBOARD_KIND):
            raise PermissionError(f"{_KIND_PLURALS[DASHBOARD_KIND]} are turned off in this app.")
        title = unique_title(self.store, self._user_id, title)
        model = document_model(doc, self._user_id, title)
        model = self._editor._prepare_import(model, None)
        created = copy_dashboard(self.store, model, self._user_id, title, record_provenance=False)
        self._refresh_sidebar_dashboards()
        # It opens once navigation loads it, see _load_dashboard_sync.
        self._fresh_dashboard = (created.asset_id, template)
        return created

    def _reset_dialog(self, context: dict, subject: str):
        """Prepare the dashboard dialog for *context*, acting on the dashboard titled *subject*."""
        dialog = self._dialog
        action = context["action"]
        deleting = action == "delete"
        # The context must be in place before the input value changes, since
        # the value watcher validates against it (rename excludes its own id).
        self._dialog_context = context
        self._dialog_subject = subject
        self._dialog_name_input.param.update(value=subject, visible=not deleting)
        self._dialog_delete_input.param.update(value="", placeholder=subject, visible=deleting)
        self._dialog_name_input.param.update(error_state=False, helper_text="")
        self._dialog_message.param.update(object="", visible=deleting)
        show_breaks(self._dialog_breaks, "")
        if action != "create":
            self._template_picker.visible = False
        self._dialog_back_button.visible = False
        kind = context.get("kind", DASHBOARD_KIND)
        label, color = {
            "create": (f"Create {kind}", "primary"),
            "rename": (f"Rename {kind}", "primary"),
            "delete": (f"Delete {kind}", "error"),
        }[action]
        self._dialog_confirm_button.param.update(
            label=label, color=color, disabled=not self._dialog_valid()
        )
        return dialog

    def _validate_dashboard_name(self, title: str) -> str | None:
        """Return an error message if the title is invalid, else None.

        Chats are named from their first question, so their names need not be unique.
        """
        title = title.strip()
        if not title:
            return "Name cannot be empty."
        kind = self._dialog_context.get("kind", DASHBOARD_KIND)
        if kind == CHAT_KIND:
            return None
        exclude_id = self._dialog_context.get("asset_id")
        if self.store.title_exists(self._user_id, title, exclude_id=exclude_id, kind=kind):
            return f"A {kind} with this name already exists."
        return None

    def _dialog_valid(self) -> bool:
        """Whether the dialog's primary action may run with the current input."""
        action = self._dialog_context.get("action")
        if action == "delete":
            return self._dialog_delete_input.value_input == self._dialog_subject
        if action == "create" and self._template_picker.step == "bind":
            return self._template_picker.valid
        if action in ("create", "rename"):
            return self._validate_dashboard_name(self._dialog_name_input.value_input or "") is None
        return False

    def _on_dialog_name_changed(self, event):
        if event.obj is self._dialog_name_input:
            error = self._validate_dashboard_name(event.new or "")
            self._dialog_name_input.param.update(
                error_state=error is not None, helper_text=error or ""
            )
        self._dialog_confirm_button.disabled = not self._dialog_valid()

    @pn.io.hold()
    def _on_dialog_confirm(self, _event):
        ctx = self._dialog_context
        if not ctx:
            return
        action = ctx.get("action")
        name = self._dialog_name_input.value_input or ""
        picker = self._template_picker
        if action == "create" and picker.template is not None and picker.visible:
            if picker.step == "choose":
                error = self._validate_dashboard_name(name)
                if error:
                    self._show_dialog_name_error(error)
                    return
                pn.state.execute(picker.start_binding)
                return
            if not picker.valid:
                return
            pn.state.execute(partial(self._confirm_template, name))
            return
        if action in ("create", "rename"):
            error = self._validate_dashboard_name(name)
            if error:
                self._show_dialog_name_error(error)
                return
        elif not self._dialog_valid():
            return
        done = False
        did = ctx.get("asset_id", "")
        if action == "create" and ctx.get("kind") == REPORT_KIND:
            done = self._create_new_report(name)
        elif action == "create":
            done = self._request_new_dashboard(name)
        elif action == "rename":
            done = name.strip() == self._dialog_subject or (
                bool(did) and self._rename_dashboard(did, name)
            )
        elif action == "delete":
            done = bool(did) and self._delete_dashboard(did, ctx.get("kind", DASHBOARD_KIND))
        if not done:
            return
        self._dialog.open = False
        self._dialog_name_input.param.update(error_state=False, helper_text="")
        self._dialog_context = {}

    @cached_property
    def _dialog(self):
        self._dialog_context: dict = {}
        self._dialog_subject = ""
        self._dialog_name_input = pn.ui.TextInput(label="Name", sizing_mode="stretch_width")
        self._dialog_message = pn.ui.Typography(
            variant="body2", sx={"color": "text.secondary"}, visible=False
        )
        self._dialog_breaks = what_breaks_pane(css_classes=["fd-asset-what-breaks"])
        self._dialog_delete_input = pn.ui.TextInput(
            label="Type the name to confirm", sizing_mode="stretch_width", visible=False
        )
        self._dialog_confirm_button = primary_button("Create dashboard", disabled=True)
        self._dialog_back_button = pn.ui.Button(label="Back", variant="text", visible=False)
        self._template_picker = TemplatePicker(
            self._editor,
            icons={cid: component_icon(entry) for cid, entry in self._component_entries.items()},
            visible=False,
        )
        self._template_picker.param.watch(self._on_template_picked, "selected")
        self._template_picker.param.watch(self._sync_dialog_step, ["selected", "step", "valid"])
        self._dialog_back_button.on_click(lambda _: self._template_picker.back())
        cancel_btn = cancel_button()
        for widget in (self._dialog_name_input, self._dialog_delete_input):
            widget.param.watch(self._on_dialog_name_changed, "value_input")
            # Enter also explains why an invalid name cannot be used, so it is not left to the button.
            widget.param.watch(self._on_dialog_confirm, "enter_pressed")
        self._dialog_confirm_button.on_click(self._on_dialog_confirm)
        dialog = make_dialog(
            self._dialog_message,
            self._dialog_breaks,
            self._dialog_name_input,
            self._template_picker,
            self._dialog_delete_input,
            title="Dashboard",
            primary=self._dialog_confirm_button,
            cancel=cancel_btn,
            extra=[self._dialog_back_button],
            submit=False,
        )
        cancel_btn.on_click(lambda _: setattr(dialog, "open", False))
        self._action_dialogs.append(dialog)
        return dialog

    def _build_share_dialog(self):
        """Give the editor's settings dialog the sharing, rename and delete actions.

        Share and Settings open the same dialog, so ``_share_dialog`` is the
        editor's ``_settings_dialog``. The dialog itself is built lazily on first
        open and mounted in ``_share_dialog_host`` for routes without the editor.
        """
        callbacks = {
            "delete": self._open_delete_dialog,
            "rename": self._rename_from_settings,
            "save_sharing": self._save_sharing,
            "sharing": self._sharing_access,
        }
        self._editor._settings_callbacks.update(callbacks)
        if self._editor._settings_view_obj is not None:
            self._editor._settings_view_obj.param.update(**callbacks)
        self._share_dialog_host = pn.ui.Column(margin=0, width=0, height=0, sizing_mode="fixed")
        self._editor._on_settings_dialog = self._mount_share_dialog
        if self._editor._settings_view_obj is not None:
            self._mount_share_dialog(self._editor._settings_view_obj.dialog)
        return self._share_dialog_host

    def _mount_share_dialog(self, dialog):
        if dialog not in self._share_dialog_host:
            self._share_dialog_host.append(dialog)

    @property
    def _share_dialog(self):
        return self._editor._settings_dialog

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------

    def _build_comments(self):
        """Make the Comments button, its badge and the drawer holding the comments panel."""
        self._comments_service = Comments(
            self.store,
            self._identity,
            rights=self._comment_rights,
            people=self._comment_people,
            viewers_comment=self.comment_viewers,
            audit=lambda kind, **fields: self._audit_trail().record(
                kind, person=self._identity.user, **fields
            ),
            hook=self.comment_hook,
            may_open=self._may_open_as,
        )
        self.param.watch(self._on_comment_viewers, "comment_viewers")
        self.param.watch(self._on_comment_hook, "comment_hook")
        self._comments_panel: CommentsPanel | None = None
        self._comments_drawer = pn.ui.Drawer(
            anchor="right",
            variant="temporary",
            size=400,
            css_classes=["fd-comments-drawer"],
        )
        self._comments_button = pn.ui.Button(
            label="Comments",
            icon="chat_bubble_outline",
            variant="text",
            size="small",
            # The badge's margin: it drops its child's once rendered, which would then move the actions beside it.
            margin=0,
            description="Comments",
            stylesheets=[stylesheet("bar-actions")],
            css_classes=["fd-comments-button", "fd-passive", "fd-view-action"],
        )
        self._comments_button.on_click(lambda _event: self._open_comments(None))
        self._comments_offered = False
        self._comments_badge = pn.ui.Badge(
            self._comments_button,
            content=0,
            color="primary",
            offset=(4, 6),
            margin=m(2, 1),
            visible=False,
            css_classes=["fd-comments-badge", "fd-in-menu"],
            # Below this width Comments is in the overflow menu.
            stylesheets=[stylesheet("bar-actions")],
        )

    def _on_comment_hook(self, event):
        self._comments_service.hook = event.new

    def _on_comment_viewers(self, event):
        self._comments_service.viewers_comment = event.new
        self._sync_comments()

    def _comment_rights(self, model: AssetModel) -> CommentRights:
        return CommentRights(
            view=self._authorize_dashboard(model, "view"),
            edit=self._can_edit_dashboard(model),
            administer=self._can_administer_dashboard(model),
        )

    def _comment_people(self) -> dict[str, frozenset[str]]:
        """Return the people the auth config knows, with their groups, for group mentions."""
        return dict(self.auth_config.user_groups) if self.auth_config is not None else {}

    def _comment_mentionable(self) -> list[tuple[str, str]]:
        """Return the names the comment composer offers to mention: people, then groups."""
        people = [(name, "person") for name in self._known_users()]
        taken = {name for name, _ in people}
        return people + [(g, "group") for g in self._known_groups() if g not in taken]

    def _may_open_as(self, model: AssetModel, name: str) -> bool:
        """Whether the person called *name* may open *model*, as far as the static groups tell."""
        groups = self.auth_config.user_groups.get(name, frozenset()) if self.auth_config else ()
        identity = Identity(user=name, groups=frozenset(groups))
        return may_view(model, identity, default_allow=self._default_allow())

    def _comment_anchor_label(self, anchor: dict | None) -> str:
        if not anchor:
            return "this dashboard"
        if anchor["kind"] == "node" and anchor["id"] in self._editor.node_names():
            return self._editor._instance_title(anchor["id"])
        return anchor.get("label") or f"a {anchor['kind']} that was removed"

    def _open_comments(self, anchor: dict | None):
        """Open the comments drawer on the asset on screen, narrowed to *anchor* if given."""
        model = self._editor.shown_asset
        if model is None or not self.comments:
            return
        panel = self._comments_panel
        if panel is None:
            panel = CommentsPanel(
                self._comments_service,
                anchor_label=self._comment_anchor_label,
                people=self._comment_mentionable,
                on_counts=self._on_comment_counts,
                notify=lambda severity, message: self._notify(severity, message, duration=5000),
            )
            panel.close_button.on_click(
                lambda _event: setattr(self._comments_drawer, "open", False)
            )
        if panel.asset_id == model.asset_id and panel.scope == anchor:
            panel.refresh()
        else:
            panel.param.update(asset_id=model.asset_id, scope=anchor)
        if self._comments_panel is None:
            self._comments_drawer.append(panel)
            self._comments_panel = panel
        self._comments_drawer.open = True

    def _on_comment_counts(self, counts: dict[str, int]):
        self._editor.comment_counts = counts
        self._comments_badge.content = sum(counts.values())

    def _sync_comments_button(self, *_events):
        # Like Share in edit mode, Comments is a view action: tiles offer Comment only then.
        self._comments_badge.visible = self._comments_offered and not self._editor.editable

    def _sync_comments(self, *_events):
        """Offer comments on the asset now open, or loading in view mode, if this person may read them."""
        model = self._editor.shown_asset
        panel = self._comments_panel
        threads = None
        if not self.comments or model is None:
            access = None
        elif panel is not None and panel.asset_id == model.asset_id and self._comments_drawer.open:
            access = self._comments_service.access(model.asset_id)
        else:
            access, threads = self._comments_service.read(model.asset_id)
        self._comments_offered = access is not None and access.read
        self._sync_comments_button()
        if panel is not None and (not self._comments_offered or panel.asset_id != model.asset_id):
            self._comments_drawer.open = False
            panel.param.update(asset_id=None, scope=None)
        if not self._comments_offered:
            self._editor.param.update(on_comments=None, can_comment=False, comment_counts={})
            return
        self._editor.param.update(on_comments=self._open_comments, can_comment=access.write)
        if threads is None:
            panel.refresh()
        else:
            self._on_comment_counts(open_counts(threads))

    def _known_groups(self) -> list[str]:
        """Discoverable group names to offer in the sharing dialog."""
        groups: set[str] = set(self._identity.groups)
        if self.auth_config is not None:
            groups |= set(self.auth_config.admin_groups)
            for member_groups in self.auth_config.user_groups.values():
                groups |= set(member_groups)
            for mapped_groups in self.auth_config.group_map.values():
                groups |= set(mapped_groups)
        return sorted(groups)

    def _known_users(self) -> list[str]:
        """Discoverable user names to offer in the sharing dialog."""
        users: set[str] = set(self._identity.user_names)
        if self.auth_config is not None:
            users |= set(self.auth_config.user_groups)
        return sorted(users)

    def _group_sizes(self) -> dict[str, int]:
        """Members per group, as far as the static ``user_groups`` mapping knows them."""
        sizes: dict[str, int] = {}
        if self.auth_config is not None:
            for member_groups in self.auth_config.user_groups.values():
                for group in member_groups:
                    sizes[group] = sizes.get(group, 0) + 1
        return sizes

    def _sharing_access(self, asset_id: str) -> SharingAccess | None:
        """Return what the settings dialog's sharing section shows, for administrators only."""
        if not self._can_administer_dashboard(asset_id):
            return None
        model = self.store._load_any(asset_id)
        if model is None:
            return None
        return SharingAccess(
            shareable=model.kind != CHAT_KIND,
            owner=model.owner,
            permission=model.permission,
            default_allow=self._default_allow(),
            group_sizes=self._group_sizes(),
            groups=self._known_groups(),
            link=share_link(f"{ASSET_ROUTE_PREFIX}{asset_id}"),
            users=self._known_users(),
            you=self._identity.user_names,
        )

    def _open_share_dialog(self, asset_id: str, title: str):
        if self._is_chat(asset_id) or not self._can_administer_dashboard(asset_id):
            self._notify("error", "You are not allowed to share this dashboard.")
            return
        self._editor._settings_view.show("sharing", asset_id=asset_id, title=title)

    def _rename_from_settings(self, asset_id: str, title: str) -> str | None:
        """Rename from the settings dialog, returning why the name was refused, if it was."""
        title = title.strip()
        if not title:
            return "Name cannot be empty."
        if not self._is_chat(asset_id) and self.store.title_exists(
            self._user_id, title, exclude_id=asset_id
        ):
            return "A dashboard with this name already exists."
        if not self._rename_dashboard(asset_id, title):
            return "The dashboard could not be renamed."
        return None

    def _save_sharing(self, asset_id: str, permission: Permission) -> bool:
        """Store a dashboard's sharing rules, returning whether they were stored."""
        if self._is_chat(asset_id) or not self._can_administer_dashboard(asset_id):
            self._notify("error", "You are not allowed to share this dashboard.")
            return False
        try:
            updated = self.store.set_permission(asset_id, permission)
        except Exception as exc:
            self._notify_store_failure("share", exc)
            return False
        if not updated:
            self._notify("error", "Sharing could not be updated.", duration=5000)
            return False
        if self._current_dashboard and self._current_dashboard.asset_id == asset_id:
            self._current_dashboard.permission = permission
        self._refresh_sidebar_dashboards()
        self._notify("success", "Sharing updated.", duration=3000)
        return True

    @property
    def _unsaved_dialog(self):
        return self._unsaved_view.dialog

    @cached_property
    def _unsaved_view(self):
        def _take_pending():
            pending = self._pending_action
            self._pending_action = None
            self._pending_navigation = None
            self._pending_discard = False
            return pending

        def _on_leave():
            if self._admin_dirty():
                self._admin_page.discard_all()
                pending = _take_pending()
                if pending:
                    pending()
                return
            discard = self._pending_discard
            self._dirty = False
            self._editor._drop_config_edits()
            self._editor.drop_code_drafts()
            if discard:
                self._editor._dashboard_bar.discard()
            pending = _take_pending()
            if pending:
                pending()

        def _on_save():
            if self._admin_dirty():
                if not self._admin_page.save_all():
                    _take_pending()
                    return
                pending = _take_pending()
                if pending:
                    pending()
                return
            self._editor._after_config_checks(partial(_save_and_leave, _take_pending()))

        def _save_and_leave(pending):
            if not self._save_current_dashboard():
                return
            # Saving stores what was run; the drafts held in the code panel go with the page.
            self._editor.drop_code_drafts()
            if pending:
                pending()

        view = UnsavedChangesDialog(on_leave=_on_leave, on_save=_on_save, on_stay=_take_pending)
        self._action_dialogs.append(view.dialog)
        return view

    def _unsaved_changes(self) -> list[tuple[str, str]]:
        """List what the canvas changed since the dashboard was loaded or saved."""
        if self._admin_dirty():
            return [
                ("settings", f"{label} settings") for label in self._admin_page.dirty_sections()
            ]
        editor = self._editor
        saved = editor.dashboard
        if saved is not None:
            # Settings never stored are at their defaults, which `to_model` writes out.
            defaults = editor._stored_settings(saved.settings, quiet=True)
            stored = {name: getattr(defaults, name) for name in editor._settings_names}
            saved = dataclasses.replace(saved, settings={**stored, **saved.settings})
        titles = {cid: entry.title for cid, entry in self._component_entries.items()}
        changes = describe_changes(saved, editor.to_model(), titles)
        if editor._pending_edits:
            changes.append(("pending", "Edits waiting for configuration checks"))
        if editor.code_drafts:
            changes.append(("code", "Edits in the code panel that were not run"))
        return changes

    def _navigate_to(self, path: str, search: str = "", replace: bool = False):
        """Show the route *path*, adding a browser history entry, or replacing it with *replace*."""
        if pn.state.location is None:
            return
        self._navigation_requests += 1
        self._loading_navigation = request = self._navigation_requests
        self._loading_destination = (path, search)
        self._navigation_progress.param.update(loading_path=path, loading_page=request)
        try:
            navigate(path, search, replace=replace)
            self._sync_menu_active(path, search)
            self._after_pending_events(partial(self._load_navigated_page, request))
        except Exception as exc:
            if self._loading_navigation != request:
                raise
            self._fail_navigation(request, exc)

    @staticmethod
    def _after_pending_events(callback):
        """Run *callback* once the changes made so far went out and the events received were handled."""
        doc = pn.state.curdoc
        if doc is not None and doc.session_context is not None:
            # Started right away, loading could send the new page before the
            # changes above (URL, breadcrumb) leave, and the browser rejects it:
            # "reference ... isn't known". A next-tick callback runs once they went out.
            doc.add_next_tick_callback(partial(pn.state.execute, callback))
        else:
            pn.state.execute(callback)

    async def _load_navigated_page(self, request: int):
        """Load the page navigated to, ending the loading state once the latest navigation's page shows.

        A page that fails to load shows an error, not the page that was left.
        """
        try:
            await self._load_page_layout()
        except Exception as exc:
            if self._access_ended:
                self._log_retired_failure(exc)
                return
            if self._loading_navigation != request:
                raise
            self._fail_navigation(request, exc)
        finally:
            self._end_navigation(request)

    def _end_navigation(self, request: int):
        if self._loading_navigation == request:
            self._loading_navigation = 0
            self._loading_destination = None
            self._navigation_progress.loading_page = 0

    def _fail_navigation(self, request: int, exc: Exception):
        """Show that the latest navigation failed, in place of the page that was left, and end it.

        The page says no more than that it was refused or failed: the error can
        name what the viewer may not see, or the server's internals. The log
        keeps it, with any credentials masked. A retired session's page
        keeps its notice.
        """
        if self._access_ended:
            return
        path = pn.state.location.pathname if pn.state.location is not None else None
        logger.error(
            "Error loading %r: %s\n%s",
            path,
            error_text(exc),
            redact_secrets("".join(traceback.format_exception(exc))),
        )
        try:
            self._leave_dashboard()
            self._reset_canvas()
        except Exception:
            logger.exception("Error clearing the page left for %r", path)
        if is_restricted(exc):
            message = f"**Access is denied.** {RESTRICTED_ERROR_TEXT}"
        else:
            message = (
                "**This page could not be loaded.** Try again, or ask an administrator "
                "to check the server log."
            )
        self._content_wrapper = self._shown_page = None
        self._page.main = [
            self._nav_content(alert_pane(message, alert_type="danger")),
            self._action_dialogs,
            *self._page_dialogs,
            self._overlay,
            self._share_dialog_host,
        ]
        self._end_navigation(request)

    def _on_navigation_started(self, request: int):
        """Confirm navigation *request* the browser started, once the event behind it was handled.

        If that event navigated, the loading state now follows the page's
        load; if it did not, e.g. a click on the page already shown or one
        that asks about unsaved changes first, the browser ends it.
        """

        def acknowledge():
            if self._navigation_progress.acknowledged < request:
                self._navigation_progress.acknowledged = request

        self._after_pending_events(acknowledge)

    def _retry_navigation(self, navigation: int):
        """Load the page of *navigation* again, superseding its stalled load.

        Only the latest navigation, while its page is still loading: a retry that arrives after it ended, or for a click
        that was held back (e.g. to ask about unsaved changes), does nothing.
        """
        destination = self._loading_destination
        if destination is None or navigation != self._loading_navigation:
            return
        self._navigate_to(*destination)

    def _open_external_url(self, url: str) -> None:
        """Open an external ``http(s)://`` URL in the browser."""
        if self._shell is not None:
            self._shell.open_url(url)

    def _navigate_url(self, url: str, replace: bool = False):
        """Navigate to *url*, opening ``http(s)://`` links externally and routes in-app."""
        if url.startswith(("http://", "https://")):
            self._open_external_url(url)
            return
        route, sep, query = url.partition("?")
        route = "/" + route.strip("/") if route.strip("/") else "/"
        search = f"?{query}" if sep and query else ""
        if pn.state.location is None:
            return
        current_path = route_path()
        current_search = pn.state.location.search or ""
        if route == current_path and search == current_search:
            return
        if route == current_path and not search and "edit=true" in current_search:
            self._on_nav_click({"path": route})
            return
        self._request_navigation(route, search=search, replace=replace)

    @staticmethod
    def _menu_active_for_path(items: list[dict], path: str):
        for si, section in enumerate(items):
            if section.get("path") == path:
                return (si,)
            for pi, item in enumerate(section.get("items", [])):
                if item.get("path") == path:
                    return (si, pi)
        return None

    def _sync_menu_active(self, path: str, search: str = ""):
        self._last_menu_path = path
        if self._shell is not None:
            self._shell.sync(path, search)
        if self._menu_list_obj is None:
            return
        self._menu_list.active = self._menu_active_for_path(self._menu_list.items, path)

    def _confirm_unsaved(
        self,
        action: t.Callable[[], object],
        navigation: tuple[str, str] | None = None,
        *,
        discard_on_leave: bool = False,
    ):
        """Run *action*, after the unsaved-changes dialog if the dashboard has unsaved changes.

        Every navigation or mode change that would discard edits goes through
        here. "Leave without saving" and "Save and leave" run *action*;
        "Keep editing" drops it. *navigation* is the ``(path, search)`` that
        *action* navigates to, if it navigates. When *discard_on_leave* is True,
        "Leave without saving" reloads the saved model into the editor before
        running *action*.
        """
        if not self._has_unsaved_changes():
            return action()
        self._pending_action = action
        self._pending_navigation = navigation
        self._pending_discard = discard_on_leave
        self._unsaved_view.show(self._unsaved_changes())
        return None

    def _request_navigation(self, path: str, search: str = "", replace: bool = False):
        navigation = partial(self._navigate_to, path, search, replace=replace)
        self._confirm_unsaved(navigation, (path, search))

    _SECTION_ICONS: t.ClassVar[dict[str, str]] = {
        "components": "widgets",
        "pages": "description",
    }

    def _section_icon(self, section: str) -> str:
        """Pick a menu icon for a page section, keyed by its (normalized) name."""
        return self._SECTION_ICONS.get(section.replace("_", " ").lower(), "folder")

    def _build_nav_menu_items(self) -> list[dict]:
        """Assemble the nav tree: Home, page sections and the Custom Apps group."""
        sections: dict[str, list[RegistryEntry]] = {}
        for entry in self._accessible_page_entries().values():
            sections.setdefault(entry.section, []).append(entry)

        menu_items = [
            {
                "label": "Home",
                "icon": "home",
                "path": "/",
                "disable_link": True,
            },
        ]
        for section, section_apps in sorted(sections.items()):
            menu_items.append(
                {
                    "label": section.replace("_", " "),
                    "selectable": False,
                    "icon": self._section_icon(section),
                    "items": [
                        {
                            "icon": None,
                            "label": page_entry.title,
                            "path": page_entry.page_path,
                            "href": route_url(page_entry.page_path),
                            "disable_link": True,
                        }
                        for page_entry in sorted(section_apps, key=lambda e: e.name)
                    ],
                }
            )
        menu_items.append(
            {
                "label": "Custom Apps",
                "selectable": False,
                "icon": "dashboard_customize",
                "items": self._get_dashboard_menu_items(),
            }
        )
        return menu_items

    def _initial_menu_active(self, menu_items: list[dict]):
        """Index of the menu item matching the current route, if any."""
        pathname = route_path()
        for si, s in enumerate(menu_items):
            if s.get("path") == pathname:
                return (si,)
            for pi, p in enumerate(s.get("items", [])):
                if p.get("path") == pathname:
                    return (si, pi)
        return None

    def _on_nav_click(self, event):
        """Shared click handler for both the drawer MenuList and header MenuBar."""
        if "path" not in event or pn.state.location is None:
            return
        path = event["path"]
        if path == "__new_dashboard__":
            self._open_create_dialog()
            return
        if "?" in path:
            self._navigate_url(path)
            return
        current_search = pn.state.location.search or ""
        if path == route_path():
            if "edit=true" in current_search:
                # Back to view mode, asking about unsaved changes first like Done.
                if self._has_unsaved_changes():
                    self._request_navigation(path)
                    return
                pn.state.location.search = ""
                self._show_view_mode()
                return
            if not current_search:
                return
        self._request_navigation(path)

    def _ensure_nav_drawer(self):
        if self._nav_drawer_obj is not None:
            return
        menu = self._build_nav_menu()
        self._nav_drawer_obj = pn.ui.Drawer(
            pn.ui.Typography(
                "Navigation",
                variant="overline",
                margin=(8, 16, 0, 16),
                styles={"opacity": "0.6", "letter-spacing": "0.08em"},
            ),
            pn.ui.Divider(margin=(4, 0, 4, 0)),
            menu,
            anchor="left" if self.nav_variant == "left" else "right",
            inline=True,
            variant="docked",
            width_policy="fixed",
        )
        self._nav_row_obj = pn.ui.Row(sizing_mode="stretch_both")

    @property
    def _menu_list(self):
        self._ensure_nav_drawer()
        return self._menu_list_obj

    @property
    def _nav_menu(self):
        self._ensure_nav_drawer()
        return self._menu_list_obj

    @property
    def _nav_drawer(self):
        self._ensure_nav_drawer()
        return self._nav_drawer_obj

    @property
    def _nav_row(self):
        self._ensure_nav_drawer()
        return self._nav_row_obj

    def _build_nav_menu(self):
        menu_items = self._build_nav_menu_items()

        active = (
            self._menu_active_for_path(menu_items, self._last_menu_path)
            if self._last_menu_path is not None
            else self._initial_menu_active(menu_items)
        )
        self._menu_list_obj = pn.ui.MenuList(
            items=menu_items,
            on_click=self._on_nav_click,
            dense=True,
            expanded=list(range(len(menu_items))),
            active=active,
            width_policy="max",
        )

        actions = (
            *self._dashboard_actions(True),
            *self._dashboard_actions(False, True),
            *self._dashboard_actions(False),
        )
        # "Create" lives on the fixed "New Dashboard" row, not in the action tuples.
        keys = dict.fromkeys([*(self._action_key(action) for action in actions), "Create"])
        for key in keys:
            self._menu_list_obj.on_action(key, partial(self._on_nav_menu_action, key))

        return self._menu_list_obj

    def _build_menu_bar_items(self) -> list[dict]:
        """MenuBar equivalent of the nav tree, with dashboard management submenus.

        MenuBar has no inline action buttons, so each dashboard is exposed as a
        submenu (Open plus the actions from :meth:`_dashboard_actions`) and the
        action key is encoded via a ``nav_action`` key routed in
        :meth:`_on_menu_bar_click`.
        """
        sections: dict[str, list[RegistryEntry]] = {}
        for entry in self._accessible_page_entries().values():
            sections.setdefault(entry.section, []).append(entry)

        nav_items: list[dict] = [{"label": "Home", "icon": "home", "path": "/"}]
        for section, section_apps in sorted(sections.items()):
            nav_items.append(
                {
                    "label": section.replace("_", " "),
                    "icon": self._section_icon(section),
                    "items": [
                        {"label": page_entry.title, "path": page_entry.page_path}
                        for page_entry in sorted(section_apps, key=lambda e: e.name)
                    ],
                }
            )

        items: list[dict] = [{"label": "Navigate", "icon": "menu", "items": nav_items}]
        if not self._kind_on(DASHBOARD_KIND):
            return items

        dashboards = self.store.list_accessible(
            self._identity, default_allow=self._default_allow()
        )
        dash_items: list[dict] = [
            {"label": "New Dashboard", "icon": "add", "path": "__new_dashboard__"},
        ]
        if dashboards:
            dash_items.append(None)
        for d in dashboards:
            path = f"{ASSET_ROUTE_PREFIX}{d.asset_id}"
            entries = [{"label": "Open", "icon": "open_in_new", "path": path}]
            for action in self._dashboard_menu_actions(d):
                entries.append(
                    {
                        **{key: action[key] for key in ("label", "icon") if key in action},
                        "path": path,
                        "nav_action": self._action_key(action),
                        "title": d.title,
                    }
                )
            dash_items.append({"label": d.title, "icon": "dashboard", "items": entries})

        items.append({"label": "Dashboards", "icon": "dashboard_customize", "items": dash_items})
        return items

    def _on_menu_bar_click(self, item):
        """Route a MenuBar click, dispatching dashboard management verbs."""
        action = item.get("nav_action") if isinstance(item, dict) else None
        if action is None:
            self._on_nav_click(item)
            return
        asset_id = self._dashboard_id_from_path(item.get("path", ""))
        if asset_id:
            self._on_dashboard_action(action, asset_id, item.get("title", ""))

    def _build_nav_bar(self):
        """Build the header MenuBar and its quick-action icons (menubar variant)."""
        self._menu_bar = pn.ui.MenuBar(
            items=self._build_menu_bar_items(),
            on_click=self._on_menu_bar_click,
            color="default",
            margin=m(l=7),
            variant="outlined",
            sx={"border": "none", "boxShadow": "none"},
        )
        return self._menu_bar

    def _refresh_menu_bar(self):
        """Rebuild the header MenuBar items after the dashboard list changes."""
        if self._menu_bar is not None:
            self._menu_bar.items = self._build_menu_bar_items()

    def __panel__(self):
        """Render the app."""
        return self._page

    def _page_server_doc(self, server_doc):
        """Wrap the page's ``server_doc`` so the served document opens with the tab title.

        The wrapper replaces the bound method on this page instance only.
        However the app is served, Panel hands the page the server's title,
        "Panel Application" when it was given none, and pmui's ``Page``
        prefers that over its own title. A title the server was given also
        becomes the app's title, retitling the header, when neither code nor
        the project file names the app (see `_resolved_title`).
        """

        def wrapped(doc=None, title=None, location=True):
            if title and title != PANEL_DEFAULT_TITLE:
                self._served_title = title
                self._apply_title()
            doc = server_doc(doc, self._page.title, location)
            if self._access_watched:
                # Rendering replaced the document's handler of what the browser sends.
                self._guard_document(doc)
            return doc

        return wrapped

    def _on_title(self, event):
        self._page.site = event.new
        self._sync_document_title()

    def _sync_document_title(self, crumbs: t.Sequence[Crumb] | None = None):
        """Title the browser tab after the page shown and the app's name.

        *crumbs* is the breadcrumb trail when the rail shell just computed it.
        """
        page = getattr(self, "_page", None)
        if page is None:
            return
        page.title = tab_title(self.title, self._page_labels(crumbs))

    def _page_labels(self, crumbs: t.Sequence[Crumb] | None = None) -> list[str]:
        """Return the labels naming the page shown, innermost first; none for the home page."""
        path = route_path()
        admin = path == ADMIN_ROUTE or path.startswith(f"{ADMIN_ROUTE}/")
        current = self._current_dashboard
        if path == "/" or (
            path.startswith(ASSET_ROUTE_PREFIX)
            and (current is None or path != f"{ASSET_ROUTE_PREFIX}{current.asset_id}")
        ):
            # Until an asset has loaded, and been found readable, only the app is named.
            return []
        shell = self._shell
        if crumbs is None and shell is not None:
            crumbs = shell.crumbs()
        if crumbs is not None:
            if not crumbs or crumbs[-1].path == "/":
                return []
            if admin:
                return [crumb.label for crumb in reversed(crumbs)]
            return [crumbs[-1].label]
        if current is not None and path == f"{ASSET_ROUTE_PREFIX}{current.asset_id}":
            return [current.title]
        if admin:
            return ["Admin"]
        label = _ROUTE_LABELS.get(path)
        return [label] if label else []

    @staticmethod
    def _project_context(registry, project_dir) -> dict[str, t.Any]:
        """Return the context section loaders get: the project directory and the registry."""
        return {
            "project_dir": pathlib.Path(project_dir) if project_dir is not None else None,
            "registry": registry,
        }

    @classmethod
    def _load_project(cls, project, registry, project_dir) -> Project:
        if isinstance(project, Project):
            project, _ = resolve_project(project, project_dir)
            return project
        path = pathlib.Path(project_dir or ".") / project
        return load_project(
            path.parent.resolve() / path.name, cls._project_context(registry, project_dir)
        )

    @classmethod
    def build_routes(
        cls,
        project_dir: str | pathlib.Path | None = None,
        registry: dict[str, RegistryEntry] | None = None,
        **params,
    ) -> dict[str, t.Any]:
        """Generate the route mapping for ``pn.serve``: the app on ``/``, or on ``mount``.

        Serve it on every path below its root, so that a page's URL can be
        reloaded and shared::

            pn.serve(
                FlowDashApp.build_routes(...),
                subpaths=True,
                extra_patterns=[trailing_slash_redirect()],
            )

        The extra pattern redirects ``/asset/<id>/`` to ``/asset/<id>``: Panel
        resolves resources without counting a trailing slash, so such a URL
        would render blank.

        Each session reads its page from the URL path (``/asset/<id>``,
        ``/admin/<section>``, a page or a routed
        :class:`~panel_flowdash.SidebarSection`) and follows the browser's
        Back and Forward buttons. A path no page serves renders the app's
        "not found" page with the status 404. Routed sections supplied via
        ``sections`` (a sequence or a zero-argument callable returning one) or
        defined on ``cls.param.sections.default`` are checked for clashes
        here; sections added later with :meth:`add_section` load on reload
        too, once the session added them.

        ``mount`` serves the app on a path of its own, e.g. ``/a``, so one
        ``pn.serve`` can serve several apps: their sign-in gates, page rules
        and links each apply to their own path. ``url_prefix`` is the
        server's ``--prefix``, if any.
        """
        try:
            # Define the point map's Bokeh models before the first page loads. Defined
            # during a session, the browser cannot reference them in that session.
            import panel_flowdash.views._points  # noqa: F401
        except ImportError:
            pass
        if project_dir is not None:
            project_dir = pathlib.Path(project_dir).resolve()
            if project_dir.is_dir():
                # The admin view writes the project file there when there is none yet.
                params["project_dir"] = project_dir
        if registry is None:
            if project_dir is None:
                raise ValueError("build_routes requires either project_dir or registry.")
            registry = build_registry(project_dir, package=params.get("package"))
        # Merged once here, so every session shares the libraries' entries.
        registry = cls._with_libraries(registry, params.get("component_libraries", ()))
        # Loaded once, after the libraries had their chance to register sections.
        project = params.get("project")
        environ = _restrict_env(params.get("env_allowlist"), _project_dirs(project, project_dir))
        with contextlib.nullcontext() if environ is None else use_environ(environ):
            if project is not None:
                project = cls._load_project(project, registry, project_dir)
                params["project"] = project
            if params.get("host_storage") is not None:
                _refuse_host_storage(project)
                params["store"] = params["host_storage"][0]
            elif params.get("store") is None and project is not None and "stores" in project:
                config = database_config(
                    params.get("database_url"), project, project_dir=project_dir
                )
                params["store"] = project_store(project, config, project_dir=project_dir)

        configured_sections = params.get("sections")
        if callable(configured_sections):
            configured_sections = list(configured_sections())
            params["sections"] = configured_sections
        elif configured_sections is None:
            configured_sections = cls.param.sections.default
        page_entries = {k: v for k, v in registry.items() if v.metadata.page}
        section_list = [s for s in (configured_sections or ()) if isinstance(s, SidebarSection)]
        if not any(s.id == DASHBOARDS_SECTION_ID for s in section_list):
            section_list.append(dashboards_section())
        if params.get("chats", cls.param.chats.default) or params.get("home") == "explore":
            if not any(s.id == CHATS_SECTION_ID for s in section_list):
                section_list.append(chats_section())
        if not any(s.id == REPORTS_SECTION_ID for s in section_list):
            section_list.append(reports_section())
        cls._validate_section_routes(section_list, page_entries)

        # Routing options for the sign-in gate, not parameters of the app.
        url_prefix = str(params.pop("url_prefix", None) or "").rstrip("/")
        mount = user_directory.check_mount(params.pop("mount", None) or "")

        gate, branding, contact, auth_config, scoped = cls._access_gate(
            params, project_dir, url_prefix + mount, environ=environ
        )
        # Resolving the identity may read the project file's ${NAME}s (an Entra client secret).
        pages = scoped(
            make_authorize_callback(
                registry,
                auth_config,
                denied_route=ACCESS_DENIED_ROUTE,
                url_prefix=gate.url_prefix,
                trusted_proxies=params.get("trusted_proxies") or (),
            )
        )
        if params.get("store") is not None:
            cls._migrate_aliases(
                params["store"], registry, params.get("include_builtin_components", True)
            )

        def factory():
            # Never build the app for a route the gate admits without checking membership.
            doc = pn.state.curdoc
            route = None
            if doc is not None:
                # Every route and link of the session follows it (`routing.url_prefix`).
                user_directory.set_session_mount(doc, mount)
            if doc is not None and doc.session_context is not None:
                request = doc.session_context.request
                if mount and gate.route(request.path) == request.path:
                    # The gate and page rules never saw this path: the app was given the wrong prefix.
                    raise RuntimeError(
                        f"{request.path} is not under {gate.url_prefix}: pass the server's "
                        "prefix to build_routes as url_prefix."
                    )
                # app_path omits the endpoint suffix (e.g. /autoload.js). Also check
                # the exact path the gate saw, even if the host set a different prefix.
                route = user_directory.sign_in_route(
                    request.app_path or ""
                ) or user_directory.sign_in_route(gate.route(request.path))
            if route is None:
                return cls(registry=registry, **params)
            if route == user_directory.NO_ACCESS_ROUTE:
                return no_access_page(
                    gate,
                    branding(),
                    contact=contact(),
                    url_prefix=gate.url_prefix,
                    server_prefix=url_prefix,
                )
            invite_id = route.removeprefix(user_directory.INVITE_ROUTE).lstrip("/")
            return invite_page(
                gate,
                branding(),
                invite_id or None,
                contact=contact(),
                url_prefix=gate.url_prefix,
                server_prefix=url_prefix,
            )

        user_directory.install_gate(gate, mount, pages=pages)
        return {mount or "/": factory}

    @classmethod
    def _access_gate(
        cls,
        params: dict[str, t.Any],
        project_dir: str | pathlib.Path | None,
        url_prefix: str = "",
        environ: ProjectEnviron | None = None,
    ) -> tuple[
        user_directory.AccessGate,
        t.Callable[[], Branding],
        t.Callable[[], str | None],
        t.Callable[[], AuthConfig],
        t.Callable[[t.Callable], t.Callable],
    ]:
        """Return the sign-in gate of the app *params* describe, its branding, contact and permissions.

        The last item wraps a callable so it reads the app's environment:
        *environ* in workspace mode, else what the project directory is
        restricted to (see `_restrict_env`).

        The gate reads the project file, the user directory and the admins
        on every request, so changes made in Admin apply to the next one.
        The permissions are the code's ``auth_config`` with the project
        file's ``permissions`` under it, as the page rules apply them: a file
        that can't be read keeps what was last read from it (see
        `project_permissions`).
        """
        fixed = params.get("project") if isinstance(params.get("project"), Project) else None
        base = params.get("project_dir", project_dir)
        fixed, file_dir = resolve_project(fixed, base)
        path: pathlib.Path | None = None
        if fixed is None:
            if file_dir is None:
                file_dir = _working_settings_dir().resolve()
            path = file_dir / PROJECT_FILE

        def current_project(strict: bool = False) -> Project | None:
            # The same file the admin view writes (`_settings_project`), read
            # again on every request: it may be made or replaced after startup.
            # *strict* raises when the file exists but can't be read, so the
            # gate refuses rather than taking it for a project with no settings.
            if path is None:
                return fixed
            known = _known_settings_project(str(path))
            if known is not None:
                return known
            try:
                present = file_present(path)
                if not present and strict and file_seen(path):
                    # Deleting the file doesn't lift the limits it set.
                    raise OSError(f"The project file {path} is gone")
            except OSError:
                if strict:
                    raise
                return None
            if not present:
                return None
            if strict:
                return load_project(path, {}, lazy=True)
            return _unloaded_project(path, {})

        database_url = params.get("database_url") or None
        code_auth = params.get("auth_config") or AuthConfig()
        in_code = auth_code_fields(
            code_auth, params.get("settings_sources") or {}, "auth_config" in params
        )
        proxies = tuple(params.get("trusted_proxies") or ())

        def auth_now() -> AuthConfig:
            # The permissions as the file says now, never a copy read before: raises
            # PermissionsUnavailable when it can't be read or is gone.
            project = current_project(strict=True)
            permissions: dict[str, t.Any] = {}
            if project is not None and project.path:
                if file_present(project.path):
                    permissions = project_permissions(project.path, strict=True)
                elif file_seen(project.path):
                    raise PermissionsUnavailable(f"The project file {project.path} is gone")
            elif project is not None:
                permissions = dict(current_section(project, "permissions") or {})
            return effective_auth_config(code_auth, permissions, in_code)

        def auth_config() -> AuthConfig:
            file = path if path is not None else (fixed.path if fixed is not None else None)
            if file:
                permissions = project_permissions(file)
            else:
                permissions = dict(current_section(fixed, "permissions") or {})
            return effective_auth_config(code_auth, permissions, in_code)

        def admins(strict: bool = False) -> list[str]:
            project = current_project(strict=strict)
            return [
                *project_admins(project, fresh=True, strict=strict),
                *user_directory.env_admins(),
            ]

        def is_admin_now() -> bool:
            # The admins named by the project file and FLOWDASH_ADMINS, then the admin
            # groups, each read as it is now: one that can't be read raises, refusing
            # everyone it could have let in. The gate runs before a page exists, so
            # there is no request to read a proxy's group header from.
            user = pn.state.user
            if str(user or "").strip().lower() in ("", "anonymous", "guest"):
                return False
            if is_admin(Identity(user=user, oauth_user=user), (), admins(strict=True)):
                return True
            config = auth_now()
            if not config.admin_groups:
                return False
            identity = resolve_identity(config, with_directory=False, trusted_proxies=proxies)
            if identity.in_groups(config.admin_groups):
                return True
            in_directory = gate.groups_for(pn.state.user_info, user, strict=True)
            return not in_directory.isdisjoint(config.admin_groups)

        def directory(create: bool = False):
            return user_directory.directory_for(
                current_project(strict=True),
                database_url=database_url,
                project_dir=file_dir,
                create=create,
            )

        def audit() -> AuditTrail:
            # As `_audit_trail` finds it.
            if params.get("audit_sink") is not None:
                return trail_for(None, params["audit_sink"])
            if params.get("host_storage") is not None:
                return params["host_storage"][2]
            project = current_project()
            config = database_config(database_url, project, project_dir=file_dir)
            if config is not None:
                return stores(config)[2]
            if path is not None and base is None and not path.is_file():
                return trail_for(None)
            return trail_for(file_dir)

        def branding() -> Branding:
            project = current_project()
            theme = dict(_current(project, "theme") or {})
            general = dict(_current(project, "general") or {})
            title = (
                params.get("title")
                or theme.get("title")
                or general.get("title")
                or cls.param.title.default
            )
            logo = theme.get("logo")
            if logo:
                # Without a project directory only an http(s) URL is shown.
                logo = resolve_image(logo, file_dir)
            primary = theme.get("primary_color")
            return Branding(title=title, logo=logo or None, primary=primary or None)

        def contact() -> str | None:
            for entry in admins():
                name = admin_name(entry)
                if user_directory.is_email(name):
                    return name
            return None

        def scoped(fn):
            # The gate runs outside any session: in workspace mode its project file's
            # ${NAME} references (e.g. an Entra client secret) read only its allowlist.
            @functools.wraps(
                fn
            )  # Panel passes the path only to a callback whose signature takes it.
            def call(*args, **kwargs):
                current = environ if environ is not None else environ_for(file_dir)
                if not isinstance(current, ProjectEnviron):
                    return fn(*args, **kwargs)
                with use_environ(current):
                    return fn(*args, **kwargs)

            return call

        gate = user_directory.AccessGate(
            directory=scoped(directory),
            settings_section=scoped(
                lambda: user_directory.users_section(current_project(strict=True), strict=True)
            ),
            is_admin=scoped(is_admin_now),
            audit=scoped(audit),
            url_prefix=url_prefix,
            provider=None,
            # Everything the decision reads: the project file (or the project given
            # in code, its own app however many there are), the database and the
            # admin groups' policy given in code.
            key=(
                f"{(fixed.path or f'project-{id(fixed)}') if fixed is not None else path}"
                f"|{database_url or ''}|{url_prefix}|{_group_policy(code_auth, in_code, proxies)!r}"
            ),
        )
        return gate, branding, contact, scoped(auth_config), scoped

    @classmethod
    def oauth_patterns(
        cls,
        project_dir: str | pathlib.Path,
        *,
        project_file: str | pathlib.Path | None = None,
        database_url: str | None = None,
        mcp_servers: t.Mapping[str, t.Any] | None = None,
        auth_config: AuthConfig | t.Callable[[], AuthConfig] | None = None,
        trusted_proxies: t.Iterable[str] = (),
        url_prefix: str = "",
        client_name: str = "FlowDash",
        oauth_manager: t.Any = None,
        mount: str = "",
    ) -> list[tuple]:
        """Return Tornado ``extra_patterns`` serving FlowDash's OAuth 2.1 MCP routes.

        Pass the *mount* and *url_prefix* given to :meth:`build_routes`: the
        routes are served under the mount, e.g. ``/a/oauth/start``.
        """
        from panel_flowdash.oauth_routes import build_project_oauth_context, oauth_extra_patterns

        resolved_dir = pathlib.Path(project_dir).resolve()
        resolved_file = (
            (resolved_dir / project_file).resolve()
            if project_file is not None
            else resolved_dir / PROJECT_FILE
        )
        default_auth = AuthConfig() if auth_config is None else auth_config

        def get_auth():
            config = default_auth() if callable(default_auth) else default_auth
            return effective_auth_config(
                config,
                project_permissions(resolved_file, strict=True),
                auth_code_fields(config, {}, auth_config is not None),
            )

        def get_admins():
            project = _unloaded_project(resolved_file, {})
            return [
                *project_admins(project, fresh=True, strict=True),
                *user_directory.env_admins(),
            ]

        ctx = build_project_oauth_context(
            project_dir=resolved_dir,
            project_file=resolved_file,
            database_url=database_url,
            mcp_servers=mcp_servers,
            get_auth_config=get_auth,
            get_project_admins=get_admins,
            trusted_proxies=trusted_proxies,
            url_prefix=url_prefix,
            client_name=client_name,
            oauth_manager=oauth_manager,
            mount=mount,
        )
        return oauth_extra_patterns(ctx)
