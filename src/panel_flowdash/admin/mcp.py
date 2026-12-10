"""The MCP section of the admin view: MCP servers, credentials, approvals and discovered tools.

Each change is written to the project file's ``mcp`` section as it is made,
and agent runs pick it up on the next request. Secrets (HTTP bearer tokens,
headers and stdio env vars) are write-only: the UI shows where each comes
from and its last four characters for admins, never the value, and clears
typed secrets as soon as they are saved or the drawer closes.

Host apps such as Lumen can embed :class:`MCPSettings` in their own section
(with ``editable=False`` for non-admins, ``show_add=False`` when the host
renders its own header button, ``server_extra`` for per-server host widgets,
and ``FlowDashApp.admin_section_redirects`` to hide/redirect ``/admin/mcp``).
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
import math
import shlex
import types
import typing as t
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path
from urllib.parse import urlencode

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.admin.access import has_sign_in, session_is_local
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import (
    DRAWER_SX,
    KEY_SVG,
    LINK_SVG,
    LOCK_SVG,
    caption,
    cell,
    chip,
    clear_text,
    esc,
    heading,
    toolbar,
)
from panel_flowdash.admin.permission_editor import PermissionEditor
from panel_flowdash.auth import Permission, permission_lockout_reason
from panel_flowdash.mcp import (
    DEFAULT_INIT_TIMEOUT,
    DEFAULT_KILO_PAGES_ORIGIN,
    DEFAULT_TIMEOUT,
    KILO_PAGES_DEFAULT_SCOPES,
    KILO_PAGES_READ_ONLY_TOOLS,
    MCP_SECTION,
    SCHEMA as MCP_SCHEMA,
    STDIO_COMMANDS_ENV,
    STDIO_ENV_VARS_ENV,
    SURFACES,
    MCPServerCheck,
    MCPServerConfig,
    MCPToolInfo,
    OAuthConfig,
    _kilo_pages_endpoint_base,
    access_to_dict,
    allowed_secret_env_vars,
    allowed_stdio_commands,
    allowed_stdio_env,
    check_mcp_secret_ref,
    check_mcp_server,
    check_stdio_command,
    check_stdio_env,
    clear_mcp_check,
    configured_servers,
    dump_mcp,
    format_stdio_prefix,
    get_mcp_check,
    load_mcp,
    mcp_server_authorized,
    mcp_tool_authorized,
    mcp_tool_name,
    split_command,
    url_origin,
    validate_server_name,
)
from panel_flowdash.oauth import (
    OAuthConnectionInfo,
    OAuthError,
    OAuthTokenManager,
    oauth_manager_for,
    oauth_storage_blocked,
    oauth_user_key,
    safe_return_to,
    session_url_prefix,
)
from panel_flowdash.project import (
    _FILE_LOCK,
    Problem,
    Project,
    ProjectError,
    ProjectSection,
    current_section,
    register_section,
)
from panel_flowdash.secret_store import (
    SecretError,
    describe_secret,
    encrypt_secret,
    env_reference,
    storage_blocked,
)
from panel_flowdash.ui.tokens import m
from panel_flowdash.value_text import error_text, redact_secrets

logger = logging.getLogger(__name__)

NOT_ADMIN = "You are no longer an admin of this project, so this was not done."

_CARD_CSS = """
.k .card-head { display: flex; align-items: flex-start; gap: 12px; }
.k .avatar { width: 36px; height: 36px; border-radius: 8px; color: #fff; font-weight: 500;
  display: flex; align-items: center; justify-content: center; font-size: var(--fd-text-lg, 0.875rem); flex: 0 0 auto; }
.k .who { flex: 1 1 auto; min-width: 0; }
.k .who b { font-weight: 500; font-size: 1rem; display: block; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
.k .who .line { display: flex; align-items: center; flex-wrap: wrap; column-gap: var(--fd-space-3, 8px);
  row-gap: var(--fd-space-1, 2px); margin-top: var(--fd-space-1, 2px); }
.k .who .chip { margin: 0; }
.k .desc { margin-top: 8px; color: var(--mui-palette-text-secondary); font-size: 0.8125rem; }
.k .detail { display: flex; align-items: center; flex-wrap: wrap; column-gap: var(--fd-space-3, 8px);
  row-gap: var(--fd-space-1, 2px); margin-top: var(--fd-space-4, 12px); color: var(--mui-palette-text-secondary); min-width: 0; font-size: 0.8125rem; }
.k .detail code { overflow-wrap: anywhere; color: var(--mui-palette-text-primary); }
.k .tools { margin-top: var(--fd-space-4, 12px); display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
.k .tools-label { width: 100%; font-size: 0.75rem; color: var(--mui-palette-text-secondary);
  margin-bottom: 2px; }
"""

_TRANSPORT_COLORS = {"http": "#0072B5", "stdio": "#455a64"}


def _redacted_log(widget, msg: str, *args, level: str = "debug") -> None:
    type(widget)._log(widget, msg, *("<redacted>" for _ in args), level=level)


def _text(widget) -> str:
    value = widget.value_input if widget.value_input is not None else widget.value
    return (value or "").strip()


def _ago(when: dt.datetime) -> str:
    seconds = (dt.datetime.now(dt.UTC) - when).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{when.day} {when:%b}"


def _positive_float(text: str, label: str, default: float) -> tuple[float | None, str | None]:
    if not text:
        return default, None
    try:
        value = float(text)
    except ValueError:
        return None, f"{label} is a number of seconds."
    if value <= 0:
        return None, f"{label} must be greater than zero."
    return value, None


def _secret_summary(value: t.Any) -> str:
    info = describe_secret(value)
    if info.source == "env":
        suffix = f" (ends in {info.last4})" if info.last4 else ""
        if info.error:
            return f"${{{info.env}}} (not set)"
        return f"${{{info.env}}}{suffix}"
    if info.source == "stored":
        suffix = f" (ends in {info.last4})" if info.last4 else ""
        if info.error:
            return "stored encrypted (needs re-entry)"
        return f"stored encrypted{suffix}"
    return "not set"


class ServerStatus(t.NamedTuple):
    """Status chip and tone for an MCP server card."""

    chip: str
    tone: str
    detail: str
    error: bool = False


def server_status(
    config: MCPServerConfig,
    *,
    allowed_stdio: Sequence[str | Sequence[str]] = (),
    allowed_stdio_env: Iterable[str] = (),
    allowed_secret_env: Sequence[str] | None = None,
    project: t.Any = None,
    project_key: str | None = None,
    oauth_info: OAuthConnectionInfo | None = None,
    oauth_blocked: str | None = None,
) -> ServerStatus:
    """Return the status chip, tone and detail message for *config*."""
    if not config.enabled:
        return ServerStatus("Disabled", "outlined", "")
    if config.transport == "stdio" and not config.locked and config.toolset is None:
        problem = check_stdio_command(config.command or "", allowed_stdio, args=config.args)
        if problem is None and config.env:
            problem = check_stdio_env(config.env, allowed_stdio_env)
        if problem is not None:
            return ServerStatus("Blocked by policy", "warning", problem, error=True)
    secret_issues = config.secret_problems(allowed_secret_env=allowed_secret_env)
    if secret_issues:
        return ServerStatus("Needs secret", "error", secret_issues[0], error=True)
    if config.is_oauth and config.auth is not None:
        if oauth_blocked:
            return ServerStatus("Needs setup", "warning", oauth_blocked, error=True)
        shared = config.auth.mode == "shared"
        if oauth_info is None:
            detail = (
                "Not connected (shared). An admin must connect this server."
                if shared
                else "Not connected. Connect your account to use this server."
            )
            return ServerStatus("Not connected", "outlined", detail)
        if oauth_info.status == "revoked":
            return ServerStatus(
                "Revoked",
                "error",
                "Authorization was revoked. Reconnect to use this server.",
                error=True,
            )
        if oauth_info.is_expired():
            return ServerStatus(
                "Expired",
                "warning",
                "Authorization expired. Reconnect to use this server.",
                error=True,
            )
        who = (
            f"Connected as {oauth_info.account_label}" if oauth_info.account_label else "Connected"
        )
        if shared:
            who = f"{who} (shared)"
        days = oauth_info.days_until_expiry()
        if days is not None:
            days_int = max(1, math.ceil(days))
            unit = "day" if days_int == 1 else "days"
            if oauth_info.expiring_soon():
                return ServerStatus(
                    "Expiring soon",
                    "warning",
                    f"{who}, expires in {days_int} {unit}. Reconnect soon to avoid interruption.",
                )
            return ServerStatus("Connected", "success", f"{who}, expires in {days_int} {unit}")
        return ServerStatus("Connected", "success", who)
    check = get_mcp_check(config.name, project=project, project_key=project_key)
    if check is None:
        return ServerStatus("Not tested", "", "")
    if check.ok:
        return ServerStatus("Connected", "success", f"{check.message}, {_ago(check.when)}")
    return ServerStatus("Unreachable", "error", f"{check.message}, {_ago(check.when)}", error=True)


class MCPSettings(Viewer):
    """MCP server configuration cards, discovered tools and admin edit drawer.

    Parameters
    ----------
    project
        The loaded :class:`~panel_flowdash.project.Project` backing ``flowdash.yaml``.
    editable
        True for administrators (shows Add/Edit/Test/Delete/Enable controls);
        False for read-only viewers (hides secrets, stdio commands and edit controls).
    app
        The live :class:`~panel_flowdash.app.FlowDashApp`. Defaults to
        :func:`~panel_flowdash.admin.form.current_app` when built inside ``AdminPage``.
    server_filter
        Optional predicate ``(MCPServerConfig) -> bool`` deciding which server
        cards to show. Defaults to all servers when ``editable=True``, and
        servers allowed by :func:`mcp_server_authorized` when ``editable=False``.
    tool_filter
        Optional predicate ``(server_name, tool_name) -> bool`` deciding which
        discovered tools appear on a card. Defaults to all tools when
        ``editable=True``, and tools allowed by ``mcp_tool_authorized`` plus
        ``app.tool_authorize`` when ``editable=False``.
    server_extra
        Optional callable ``(MCPServerConfig, editable) -> Viewable | None``
        whose returned Panel object is appended inside each server card (used
        by host apps such as Lumen to render custom access rule controls).
    show_access
        Whether to show built-in ``access:`` fields in the edit drawer. Set
        False when a host app manages access rules via *server_extra*.
    show_add
        Whether to render the section's top ``Add server`` button. Set False
        when a host page places the primary button in its own header and
        calls :meth:`open_server`.
    on_change
        Optional callback invoked with no arguments after a server is saved,
        toggled or removed.
    """

    editable = param.Boolean(default=True)

    def __init__(
        self,
        project: Project,
        editable: bool = True,
        *,
        app: t.Any = None,
        server_filter: Callable[[MCPServerConfig], bool] | None = None,
        tool_filter: Callable[[str, str], bool] | None = None,
        server_extra: Callable[[MCPServerConfig, bool], t.Any] | None = None,
        show_access: bool = True,
        show_add: bool = True,
        on_change: Callable[[], None] | None = None,
        oauth_manager: OAuthTokenManager | None = None,
        identity: t.Any = None,
        connect_url_for: Callable[[str], str] | None = None,
        **params,
    ):
        super().__init__(editable=editable, **params)
        self.project = project
        self._app = app if app is not None else current_app()
        self._server_filter = server_filter
        self._tool_filter = tool_filter
        self._server_extra = server_extra
        self._show_access = show_access
        self._show_add = show_add
        self._on_change = on_change
        self._explicit_oauth_manager = oauth_manager
        self._explicit_identity = identity
        self._connect_url_for = connect_url_for

        self._alert = pmui.Alert(
            object="",
            severity="error",
            visible=False,
            sizing_mode="stretch_width",
            margin=(0, 0, 8, 0),
        )
        self._add_button = pmui.Button(
            label="Add server",
            icon="add",
            variant="contained",
            size="small",
            margin=0,
            visible=bool(self.editable and self._show_add),
            css_classes=["flowdash-mcp-add"],
        )
        self._add_button.on_click(lambda _event: self.open_server(None))
        self._cards = pmui.FlexBox(
            margin=0,
            sizing_mode="stretch_width",
            flex_wrap="wrap",
            sx={"gap": "16px"},
            css_classes=["flowdash-admin-mcp-servers"],
        )
        self._header_row = heading(
            "MCP servers",
            self._add_button,
            margin=(8, 0, 12, 0),
        )
        self._policy_note = caption(
            "",
            margin=(0, 0, 12, 0),
            visible=False,
        )

        self._drawer: pmui.Drawer | None = None
        if self.editable:
            self._build_drawer()

        items: list[t.Any] = [self._alert]
        if self.editable and self._show_add:
            items.append(self._header_row)
        items.extend([self._policy_note, self._cards])
        if self._drawer is not None:
            items.append(self._drawer)

        self._layout = pn.Column(
            *items,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-mcp"],
        )
        self.refresh()

    # ------------------------------------------------------------------
    # Data and permissions
    # ------------------------------------------------------------------

    def _allowed_stdio(self) -> tuple[tuple[str, ...], ...]:
        if self._app is not None and hasattr(self._app, "_allowed_stdio_commands"):
            return tuple(self._app._allowed_stdio_commands())
        return allowed_stdio_commands(None)

    def _allowed_stdio_env(self) -> frozenset[str]:
        if self._app is not None and hasattr(self._app, "_allowed_stdio_env"):
            return frozenset(self._app._allowed_stdio_env())
        return allowed_stdio_env(None)

    def _allowed_secret_env_vars(self) -> tuple[str, ...]:
        if self._app is not None and hasattr(self._app, "_allowed_secret_env_vars"):
            return tuple(self._app._allowed_secret_env_vars())
        ctx = getattr(self.project, "context", None) or {}
        if "mcp_secret_env_vars" in ctx and ctx["mcp_secret_env_vars"] is not None:
            return allowed_secret_env_vars(ctx["mcp_secret_env_vars"])
        return allowed_secret_env_vars(None)

    def _project_directory(self) -> Path | None:
        if self.project.directory is not None:
            return self.project.directory
        if self._app is not None and getattr(self._app, "project_dir", None) is not None:
            return Path(self._app.project_dir)
        return None

    def _still_admin(self) -> bool:
        if not self.editable:
            return False
        if self._app is None:
            return True
        if hasattr(self._app, "still_admin"):
            return bool(self._app.still_admin())
        return bool(self._app._still_admin())

    def _identity(self):
        if self._explicit_identity is not None:
            return self._explicit_identity
        return getattr(self._app, "_identity", None) if self._app is not None else None

    def _signed_in(self) -> bool:
        return has_sign_in(self._identity())

    def _oauth_manager(self) -> OAuthTokenManager | None:
        if self._explicit_oauth_manager is not None:
            return self._explicit_oauth_manager
        if self._app is not None and hasattr(self._app, "_oauth_manager"):
            return self._app._oauth_manager()
        directory = self._project_directory()
        try:
            return oauth_manager_for(directory) if directory is not None else None
        except OAuthError as exc:
            logger.warning("OAuth MCP servers are unavailable: %s", exc)
            return None

    def _oauth_storage_blocked(self) -> str | None:
        if self._app is not None and hasattr(self._app, "_oauth_storage_blocked"):
            return self._app._oauth_storage_blocked()
        trusted = getattr(self._app, "trusted_proxies", ()) if self._app is not None else ()
        is_local = session_is_local(pn.state.curdoc, trusted)
        return oauth_storage_blocked(signed_in=self._signed_in(), is_local=is_local)

    def _oauth_connect_url(self, server_name: str) -> str:
        if self._connect_url_for is not None:
            return self._connect_url_for(server_name)
        prefix = session_url_prefix()
        loc = getattr(pn.state, "location", None)
        pathname = getattr(loc, "pathname", None) if loc is not None else None
        default_next = f"{prefix}/admin/mcp"
        next_path = safe_return_to(pathname, default_next)
        return f"{prefix}/oauth/start?{urlencode({'server': server_name, 'next': next_path})}"

    def _oauth_connection_info(self, server: MCPServerConfig) -> OAuthConnectionInfo | None:
        if not server.is_oauth:
            return None
        manager = self._oauth_manager()
        user_key = oauth_user_key(server, self._identity())
        if manager is None or user_key is None:
            return None
        try:
            info = manager.connection_info(server.name, user_key)
        except Exception as exc:
            logger.warning("Could not read OAuth status for %r: %s", server.name, error_text(exc))
            return None
        if info is not None and server.url:
            if info.resource is None or url_origin(info.resource) != url_origin(server.url):
                return None
        return info

    def _is_admin(self) -> bool:
        if self._app is None:
            return bool(self.editable)
        if hasattr(self._app, "_authorize_admin"):
            return bool(self._app._authorize_admin(fresh=True))
        return bool(getattr(self._app, "is_admin", False))

    def _access_lockout_reason(self, permission: Permission) -> str | None:
        identity = self._identity()
        if identity is None:
            return None
        return permission_lockout_reason(permission, identity, is_admin=True)

    def mcp_data(self) -> dict[str, t.Any]:
        """Return the ``mcp`` section as the project file has it now."""
        try:
            return copy.deepcopy(dict(current_section(self.project, MCP_SECTION) or {}))
        except ProjectError as exc:
            self._show_problems(exc.problems)
            return {}

    def servers(self) -> list[MCPServerConfig]:
        """Return configured MCP servers, merging code-defined and project file servers."""
        return list(configured_servers(self.project, self._app).values())

    def _visible_servers(self) -> list[MCPServerConfig]:
        all_servers = self.servers()
        if self._server_filter is not None:
            return [s for s in all_servers if self._server_filter(s)]
        if self.editable:
            return all_servers
        identity = self._identity()
        is_admin = self._is_admin()
        return [
            s
            for s in all_servers
            if s.enabled and mcp_server_authorized(s, identity, is_admin=is_admin)
        ]

    def _visible_tools(
        self, server: MCPServerConfig, tools: t.Sequence[MCPToolInfo]
    ) -> list[MCPToolInfo]:
        if self._tool_filter is not None:
            return [tool for tool in tools if self._tool_filter(server.name, tool.name)]
        if self.editable:
            return list(tools)
        identity = self._identity()
        is_admin = self._is_admin()
        result: list[MCPToolInfo] = []
        for tool in tools:
            if not mcp_tool_authorized(server, tool.name, identity, is_admin=is_admin):
                continue
            if self._app is not None and hasattr(self._app, "_tool_authorized"):
                if not self._app._tool_authorized(mcp_tool_name(server.name, tool.name)):
                    continue
            result.append(tool)
        return result

    def write(self, data: dict[str, t.Any]) -> bool:
        """Write *data* as the project file's ``mcp`` section after re-checking admin rights."""
        if not self._still_admin():
            self._show_problems([Problem(NOT_ADMIN)])
            return False
        try:
            self.project.set(MCP_SECTION, dump_mcp(data))
        except ProjectError as exc:
            self._show_problems(exc.problems)
            return False
        except OSError as exc:
            self._show_problems([Problem(f"Could not write the project file: {error_text(exc)}")])
            return False
        self._alert.visible = False
        self.refresh()
        if self._on_change is not None:
            self._on_change()
        return True

    def _show_problems(self, problems: t.Sequence[Problem]) -> None:
        self._alert.param.update(
            object="\n\n".join(p.message for p in problems),
            visible=bool(problems),
        )

    def _notify(self, severity: str, message: str) -> None:
        if self._app is not None and hasattr(self._app, "_notify"):
            self._app._notify(severity, message, duration=5000)

    # ------------------------------------------------------------------
    # Rendering cards
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Redraw the server cards from the project file and cached status checks."""
        allowed = self._allowed_stdio()
        allowed_env = self._allowed_stdio_env()
        allowed_secret_env = self._allowed_secret_env_vars()
        visible = self._visible_servers()
        with pn.io.hold():
            if self.editable:
                if allowed:
                    cmds = ", ".join(format_stdio_prefix(p) for p in allowed)
                    self._policy_note.object = (
                        f"MCP tools require user approval by default unless auto-approved per server. "
                        f"Allowed stdio prefixes: {cmds}."
                    )
                else:
                    self._policy_note.object = (
                        "MCP tools require user approval by default unless auto-approved per server. "
                        "Stdio commands are disabled until allowlisted by the server operator."
                    )
                self._policy_note.visible = True
            else:
                self._policy_note.visible = False

            if visible:
                self._cards[:] = [
                    self._card(server, allowed, allowed_env, allowed_secret_env)
                    for server in visible
                ]
            else:
                empty = (
                    "No MCP servers configured yet. Click Add server to connect one."
                    if self.editable
                    else "No MCP servers are available."
                )
                self._cards[:] = [caption(empty, margin=(4, 0))]

    def _card(
        self,
        server: MCPServerConfig,
        allowed: tuple[tuple[str, ...], ...],
        allowed_env: frozenset[str],
        allowed_secret_env: tuple[str, ...],
    ):
        oauth_info = self._oauth_connection_info(server) if server.is_oauth else None
        oauth_blocked = self._oauth_storage_blocked() if server.is_oauth else None
        status = server_status(
            server,
            allowed_stdio=allowed,
            allowed_stdio_env=allowed_env,
            allowed_secret_env=allowed_secret_env,
            project=self.project,
            oauth_info=oauth_info,
            oauth_blocked=oauth_blocked,
        )
        color = _TRANSPORT_COLORS.get(server.transport, "#455a64")
        badge_text = "HTTP" if server.transport == "http" else "STDIO"
        chips_html = chip(badge_text, "outlined")
        if server.is_oauth:
            oauth_badge = (
                "OAuth · shared"
                if server.auth is not None and server.auth.mode == "shared"
                else "OAuth"
            )
            chips_html += chip(oauth_badge, "outlined")
        chips_html += chip(status.chip, status.tone)
        if server.locked:
            chips_html += chip("In code", "outlined")
        if self.editable and self._show_access and not server.access.is_empty:
            chips_html += chip("Restricted", "warning")

        desc_html = (
            f'<div class="desc">{esc(server.description)}</div>' if server.description else ""
        )

        detail_html = ""
        if self.editable:
            if server.transport == "http" and server.url:
                parts = [f"{LINK_SVG}<code>{esc(redact_secrets(server.url))}</code>"]
                if server.is_oauth and server.auth is not None:
                    scope_str = ", ".join(server.auth.scopes) if server.auth.scopes else "default"
                    parts.append(
                        f"{LOCK_SVG}<span>OAuth ({esc(server.auth.mode)}, scopes: {esc(scope_str)})</span>"
                    )
                elif server.token is not None:
                    parts.append(
                        f"{KEY_SVG}<span>token: {esc(_secret_summary(server.token))}</span>"
                    )
                if server.headers:
                    parts.append(
                        f"{LOCK_SVG}<span>{len(server.headers)} header"
                        f"{'' if len(server.headers) == 1 else 's'}</span>"
                    )
                detail_html = f'<div class="detail">{" · ".join(parts)}</div>'
            elif server.transport == "stdio" and server.command:
                cmd_str = " ".join([server.command, *server.args])
                parts = [f"<code>{esc(cmd_str)}</code>"]
                if server.env:
                    parts.append(
                        f"{LOCK_SVG}<span>{len(server.env)} env var"
                        f"{'' if len(server.env) == 1 else 's'}</span>"
                    )
                detail_html = f'<div class="detail">{" · ".join(parts)}</div>'
        if status.detail and (self.editable or server.is_oauth or not status.error):
            detail_html += (
                f'<div class="detail"><span class="small muted">{esc(status.detail)}</span></div>'
            )

        check = get_mcp_check(server.name, project=self.project)
        tools_html = ""
        if check is not None and check.ok:
            visible_tools = self._visible_tools(server, check.tools)
            if visible_tools:
                tool_chips = []
                for tool in visible_tools:
                    auto = server.is_auto_approved(tool.name)
                    title = tool.description or tool.name
                    if auto:
                        title = f"{title} (auto-approved)"
                    else:
                        title = f"{title} (requires approval)"
                    tone = "primary" if auto else ""
                    label = f"{tool.name} · auto" if auto else tool.name
                    tool_chips.append(
                        f'<span class="chip {tone}" title="{esc(title)}">{esc(label)}</span>'
                    )
                tools_html = (
                    f'<div class="tools">'
                    f'<span class="tools-label">Tools ({len(visible_tools)})</span>'
                    f"{''.join(tool_chips)}</div>"
                )
            else:
                tools_html = (
                    '<div class="tools"><span class="tools-label">No tools available</span></div>'
                )
        elif self.editable:
            tools_html = (
                '<div class="tools"><span class="tools-label">'
                "No tools discovered yet. Test the connection to list tools."
                "</span></div>"
            )

        body = cell(
            f'<div class="card-head">'
            f'<span class="avatar" style="background:{color}">{esc(server.name[0].upper())}</span>'
            f'<span class="who"><b>{esc(server.name)}</b>'
            f'<span class="line">{chips_html}</span></span></div>'
            f"{desc_html}{detail_html}{tools_html}",
            stylesheets=[_CARD_CSS],
        )

        card_items: list[t.Any] = [body]
        if server.is_oauth and server.enabled and server.auth is not None:
            can_manage_oauth = server.auth.mode == "user" or (self.editable and self._is_admin())
            if can_manage_oauth:
                oauth_buttons: list[t.Any] = []
                connect_url = self._oauth_connect_url(server.name)
                if oauth_info is None or oauth_info.status == "revoked" or oauth_info.is_expired():
                    needs_reconnect = oauth_info is not None
                    connect_btn = pmui.Button(
                        label="Reconnect" if needs_reconnect else "Connect",
                        icon="link",
                        variant="contained",
                        color="warning" if needs_reconnect else "primary",
                        size="small",
                        margin=0,
                        href="" if oauth_blocked else connect_url,
                        disabled=bool(oauth_blocked),
                        css_classes=["flowdash-mcp-oauth-connect"],
                    )
                    oauth_buttons.append(connect_btn)
                else:
                    if oauth_info.expiring_soon():
                        reconnect_btn = pmui.Button(
                            label="Reconnect",
                            icon="refresh",
                            variant="outlined",
                            color="warning",
                            size="small",
                            margin=0,
                            href="" if oauth_blocked else connect_url,
                            disabled=bool(oauth_blocked),
                            css_classes=["flowdash-mcp-oauth-reconnect"],
                        )
                        oauth_buttons.append(reconnect_btn)
                    disconnect_btn = pmui.Button(
                        label="Disconnect",
                        icon="link_off",
                        variant="text",
                        color="error",
                        size="small",
                        margin=0,
                        css_classes=["flowdash-mcp-oauth-disconnect"],
                    )
                    disconnect_btn.on_click(
                        lambda _event, name=server.name: pn.state.execute(
                            partial(self.disconnect_oauth, name)
                        )
                    )
                    oauth_buttons.append(disconnect_btn)
                if oauth_buttons:
                    card_items.append(
                        toolbar(
                            *oauth_buttons,
                            margin=m(4, 0, 0, 0),
                            styles={"flex-wrap": "wrap", "gap": "8px"},
                            css_classes=["flowdash-mcp-oauth-actions"],
                        )
                    )

        if self._server_extra is not None:
            try:
                extra = self._server_extra(server, self.editable)
            except Exception:
                logger.exception("server_extra failed for MCP server %r", server.name)
                extra = None
            if extra is not None:
                card_items.append(extra)

        if self.editable:
            enabled_switch = pmui.Switch(
                label="Enabled",
                value=server.enabled,
                margin=0,
                disabled=bool(server.locked),
                css_classes=["flowdash-mcp-toggle"],
            )
            enabled_switch.param.watch(
                lambda event, name=server.name: self.toggle_server(name, bool(event.new)),
                "value",
            )
            edit_btn = pmui.Button(
                label="Details" if server.locked else "Edit",
                variant="text",
                size="small",
                margin=0,
                css_classes=["flowdash-mcp-edit"],
            )
            edit_btn.on_click(lambda _event, name=server.name: self.open_server(name))
            test_btn = pmui.Button(
                label="Test",
                variant="text",
                size="small",
                margin=0,
                css_classes=["flowdash-mcp-test"],
            )
            test_btn.on_click(
                lambda _event, name=server.name: pn.state.execute(partial(self.test_server, name))
            )
            card_items.append(
                toolbar(
                    enabled_switch,
                    pn.layout.HSpacer(),
                    edit_btn,
                    test_btn,
                    margin=(12, 0, 0, 0),
                    styles={"flex-wrap": "nowrap", "gap": "4px"},
                )
            )

        return pmui.Paper(
            *card_items,
            variant="outlined",
            margin=0,
            width=None,
            styles={"flex": "1 1 320px", "min-width": "280px", "max-width": "480px"},
            sx={
                "p": 2,
                **({"borderColor": "error.main"} if status.error and self.editable else {}),
            },
            css_classes=["flowdash-mcp-card", f"flowdash-mcp-card-{server.name}"],
        )

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def toggle_server(self, name: str, enabled: bool) -> bool:
        """Enable or disable file-configured server *name*."""
        if not self._still_admin():
            self._show_problems([Problem(NOT_ADMIN)])
            self.refresh()
            return False
        with _FILE_LOCK:
            data = self.mcp_data()
            servers = dict(data.get("servers") or {})
            if name not in servers:
                self.refresh()
                return False
            entry = dict(servers[name])
            if enabled:
                entry.pop("enabled", None)
            else:
                entry["enabled"] = False
            servers[name] = entry
            data["servers"] = servers
            return self.write(data)

    async def disconnect_oauth(self, name: str) -> bool:
        """Disconnect the current user's (or shared) OAuth connection for server *name*."""
        server = next((s for s in self.servers() if s.name == name), None)
        if server is None or not server.is_oauth or server.auth is None:
            return False
        if server.auth.mode == "shared" and not self._still_admin():
            self._notify("error", NOT_ADMIN)
            return False
        manager = self._oauth_manager()
        user_key = oauth_user_key(server, self._identity())
        if manager is None or user_key is None:
            return False
        removed = await manager.disconnect(server.name, user_key)
        self.refresh()
        if removed:
            self._notify("info", f"Disconnected {name}.")
        return removed

    async def test_server(self, name: str) -> MCPServerCheck:
        """Test connection to server *name*, cache its tools and refresh the card."""
        if not self._still_admin():
            self._notify("error", NOT_ADMIN)
            return MCPServerCheck(False, NOT_ADMIN)
        server = next((s for s in self.servers() if s.name == name), None)
        if server is None:
            return MCPServerCheck(False, f"MCP server {name!r} was not found.")
        check_kwargs: dict[str, t.Any] = {
            "allowed_stdio": self._allowed_stdio(),
            "allowed_stdio_env": self._allowed_stdio_env(),
            "allowed_secret_env": self._allowed_secret_env_vars(),
            "directory": self._project_directory(),
            "project": self.project,
        }
        if server.is_oauth:
            check_kwargs["identity"] = self._identity()
            check_kwargs["oauth_manager"] = self._oauth_manager()
        result = await check_mcp_server(server, **check_kwargs)
        self.refresh()
        self._notify("success" if result.ok else "error", f"{name}: {result.message}")
        return result

    # ------------------------------------------------------------------
    # Edit / Add drawer
    # ------------------------------------------------------------------

    def _build_drawer(self) -> None:
        self._editing: str | None = None
        self._editing_locked: bool = False
        self._editing_url: str | None = None
        self._editing_preset: str | None = None
        self._editing_oauth: OAuthConfig | None = None
        self._loading_drawer: bool = False
        self._reentered_token: bool = False
        self._reentered_headers: set[str] = set()
        self._existing_token: t.Any = None
        self._existing_headers: dict[str, t.Any] = {}
        self._existing_env: dict[str, t.Any] = {}

        self._drawer_title = pmui.Typography("", variant="h6", margin=0, sx={"fontWeight": 400})
        self._drawer_subtitle = caption("")
        close = pmui.IconButton(icon="close", description="Close", size="small", margin=0)
        close.on_click(lambda _event: self.close_server())

        self._drawer_alert = pmui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._name_input = pmui.TextInput(
            label="Server id",
            placeholder="e.g. github or docs",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._transport = pmui.RadioButtonGroup(
            options={"Streamable HTTP": "http", "Stdio (local)": "stdio"},
            value="http",
            button_style="contained",
            color="primary",
            size="small",
            margin=0,
        )
        self._transport.param.watch(lambda _e: self._sync_drawer(), "value")
        self._description = pmui.TextInput(
            label="Description",
            placeholder="Short summary of what this server provides",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._enabled = pmui.Switch(label="Enabled", value=True, margin=0)
        self._offered = pmui.CheckButtonGroup(
            options={"Assistant": "assistant", "Explore": "explore"},
            value=list(SURFACES),
            size="small",
            margin=0,
            color="primary",
        )

        # HTTP fields
        self._url = pmui.TextInput(
            label="Server URL",
            placeholder="https://example.com/mcp",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._url.param.watch(lambda _e: self._sync_origin_warning(), "value")
        self._url.param.watch(lambda _e: self._sync_origin_warning(), "value_input")
        self._url_origin_warn = pmui.Alert(
            object="",
            severity="warning",
            visible=False,
            sizing_mode="stretch_width",
            margin=0,
        )
        self._token_status = caption("", visible=False)
        self._token_mode = pmui.RadioButtonGroup(
            options={
                "None": "none",
                "Environment var": "env",
                "Encrypted secret": "encrypted",
                "OAuth 2.1": "oauth",
            },
            value="none",
            button_style="outlined",
            color="primary",
            size="small",
            margin=0,
        )
        self._token_mode.param.watch(lambda _e: self._sync_drawer(), "value")
        self._preset_origin = pmui.TextInput(
            label="Kilo Pages origin",
            placeholder=DEFAULT_KILO_PAGES_ORIGIN,
            value=DEFAULT_KILO_PAGES_ORIGIN,
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._apply_kilo_preset_btn = pmui.Button(
            label="Use Kilo Pages preset",
            icon="auto_fix_high",
            variant="outlined",
            size="small",
            margin=0,
            css_classes=["flowdash-mcp-preset-kilo"],
        )
        self._apply_kilo_preset_btn.on_click(lambda _e: self._apply_kilo_pages_preset())
        self._preset_row = toolbar(
            self._preset_origin,
            self._apply_kilo_preset_btn,
            styles={"flex-wrap": "nowrap", "gap": "8px", "align-items": "flex-end"},
        )
        self._oauth_mode = pmui.RadioButtonGroup(
            options={"Per user": "user", "Shared (admin)": "shared"},
            value="user",
            button_style="outlined",
            color="primary",
            size="small",
            margin=0,
        )
        self._oauth_scopes = pmui.TextInput(
            label="OAuth scopes (optional)",
            placeholder="e.g. pages:read, pages:write, offline_access",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._oauth_client_id_url = pmui.TextInput(
            label="Client ID metadata URL (optional)",
            placeholder="https://example.com/oauth/client.json",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._oauth_hint = caption(
            "HTTPS deployments self-serve /oauth/client.json automatically. "
            "Set Client ID metadata URL for localhost or private intranet servers.",
        )
        self._oauth_box = pn.Column(
            self._oauth_mode,
            self._oauth_scopes,
            self._oauth_client_id_url,
            self._oauth_hint,
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "8px"},
            visible=False,
        )
        self._token_env = pmui.TextInput(
            label="Token environment variable",
            placeholder="e.g. FLOWDASH_MCP_GITHUB_TOKEN",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._token_secret = pmui.PasswordInput(
            label="Bearer token",
            sizing_mode="stretch_width",
            margin=0,
        )
        self._token_secret._log = types.MethodType(_redacted_log, self._token_secret)

        def _mark_token_reentered(event) -> None:
            if self._loading_drawer:
                return
            if (event.new or "").strip():
                self._reentered_token = True
            self._sync_origin_warning()

        self._token_env.param.watch(_mark_token_reentered, "value")
        self._token_env.param.watch(_mark_token_reentered, "value_input")
        self._token_secret.param.watch(_mark_token_reentered, "value")
        self._token_secret.param.watch(_mark_token_reentered, "value_input")
        self._token_hint = caption("", visible=False)
        self._storage_note = caption("", visible=False)

        # Custom HTTP headers (secret_store backed)
        self._headers_list = pn.Column(margin=0, sizing_mode="stretch_width")
        self._header_name = pmui.TextInput(
            label="Header name",
            placeholder="e.g. X-API-Key",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._header_use_env = pmui.Switch(label="Env var", value=True, margin=0)
        self._header_use_env.param.watch(lambda _e: self._sync_drawer(), "value")
        self._header_env = pmui.TextInput(
            label="Variable",
            placeholder="e.g. FLOWDASH_MCP_API_KEY",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._header_secret = pmui.PasswordInput(
            label="Secret value", sizing_mode="stretch_width", margin=0
        )
        self._header_secret._log = types.MethodType(_redacted_log, self._header_secret)
        self._add_header_btn = pmui.Button(
            label="Add header", icon="add", variant="text", size="small", margin=0
        )
        self._add_header_btn.on_click(lambda _e: self._add_secret_entry("headers"))

        self._http_box = pn.Column(
            self._preset_row,
            self._url,
            self._url_origin_warn,
            self._token_status,
            self._token_mode,
            self._oauth_box,
            self._token_env,
            self._token_secret,
            self._token_hint,
            caption("Additional secret headers (optional)", margin=m(t=3)),
            self._headers_list,
            toolbar(
                self._header_name,
                self._header_use_env,
                styles={"flex-wrap": "nowrap", "gap": "8px"},
            ),
            toolbar(
                self._header_env,
                self._header_secret,
                self._add_header_btn,
                styles={"flex-wrap": "nowrap", "gap": "8px"},
            ),
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "12px"},
        )

        # Stdio fields
        self._stdio_policy_alert = pmui.Alert(
            object="", severity="warning", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._command = pmui.AutocompleteInput(
            label="Command",
            placeholder="e.g. /opt/mcp/docs-server",
            options=[],
            restrict=False,
            min_characters=0,
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._args = pmui.TextInput(
            label="Arguments",
            placeholder="Space-separated, e.g. --readonly --timeout 10",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._cwd = pmui.TextInput(
            label="Working directory (optional)",
            placeholder="Relative path inside the project directory",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._env_list = pn.Column(margin=0, sizing_mode="stretch_width")
        self._env_name = pmui.TextInput(
            label="Env var name",
            placeholder="e.g. DOCS_API_KEY",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._env_use_ref = pmui.Switch(label="Env ref", value=True, margin=0)
        self._env_use_ref.param.watch(lambda _e: self._sync_drawer(), "value")
        self._env_ref = pmui.TextInput(
            label="Source variable",
            placeholder="e.g. FLOWDASH_MCP_DOCS_KEY",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._env_secret = pmui.PasswordInput(
            label="Secret value", sizing_mode="stretch_width", margin=0
        )
        self._env_secret._log = types.MethodType(_redacted_log, self._env_secret)
        self._add_env_btn = pmui.Button(
            label="Add env var", icon="add", variant="text", size="small", margin=0
        )
        self._add_env_btn.on_click(lambda _e: self._add_secret_entry("env"))

        self._stdio_box = pn.Column(
            self._stdio_policy_alert,
            self._command,
            self._args,
            self._cwd,
            caption("Secret environment variables (optional)", margin=m(t=3)),
            self._env_list,
            toolbar(
                self._env_name,
                self._env_use_ref,
                styles={"flex-wrap": "nowrap", "gap": "8px"},
            ),
            toolbar(
                self._env_ref,
                self._env_secret,
                self._add_env_btn,
                styles={"flex-wrap": "nowrap", "gap": "8px"},
            ),
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "12px"},
        )

        # Timeouts
        self._init_timeout = pmui.TextInput(
            label="Connect timeout (s)",
            placeholder=str(int(DEFAULT_INIT_TIMEOUT)),
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._timeout = pmui.TextInput(
            label="Call timeout (s)",
            placeholder=str(int(DEFAULT_TIMEOUT)),
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )

        # Auto-approve
        self._auto_approve = pmui.MultiChoice(
            label="Auto-approved tools",
            placeholder="None (all tools require approval)",
            options=[],
            value=[],
            sizing_mode="stretch_width",
            margin=0,
        )
        self._auto_pattern = pmui.TextInput(
            placeholder="Add tool name or glob, e.g. list_*",
            sizing_mode="stretch_width",
            margin=0,
            size="small",
        )
        self._add_auto_btn = pmui.Button(
            label="Add pattern", icon="add", variant="text", size="small", margin=0
        )
        self._add_auto_btn.on_click(lambda _e: self._add_auto_pattern())

        # Access rules (shared PermissionEditor; hidden when host manages access)
        self._permission_editor = PermissionEditor(
            framed=False,
            show_title=False,
            show_actions=False,
            caption_text="Leave empty to allow everyone who has access to the assistant.",
            app=self._app,
            project=self.project,
            lockout_check=self._access_lockout_reason,
        )
        self._allow_groups = self._permission_editor.allow_groups_input
        self._allow_users = self._permission_editor.allow_users_input
        self._deny_groups = self._permission_editor.deny_groups_input
        self._deny_users = self._permission_editor.deny_users_input
        self._access_box = pn.Column(
            pmui.Typography(
                "Access rules",
                variant="overline",
                sx={"color": "text.secondary", "fontSize": "0.75rem", "letterSpacing": "1.2px"},
                margin=(8, 0, 0, 0),
            ),
            self._permission_editor,
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "8px"},
            visible=self._show_access,
        )

        self._remove_btn = pmui.Button(
            label="Remove server",
            variant="text",
            color="error",
            margin=0,
            css_classes=["flowdash-mcp-remove"],
        )
        self._remove_btn.on_click(lambda _e: self.remove_server(self._editing))
        cancel = pmui.Button(label="Cancel", variant="outlined", color="default", margin=0)
        cancel.on_click(lambda _e: self.close_server())
        self._save_btn = pmui.Button(
            label="Save", variant="contained", margin=0, css_classes=["flowdash-mcp-save"]
        )
        self._save_btn.on_click(lambda _e: self.save_server())

        def section_label(text: str):
            return pmui.Typography(
                text,
                variant="overline",
                sx={
                    "color": "text.secondary",
                    "fontSize": "0.75rem",
                    "fontWeight": 500,
                    "letterSpacing": "1.2px",
                    "lineHeight": 2,
                },
                margin=(8, 0, 0, 0),
            )

        head = pn.Row(
            pn.Column(
                self._drawer_title,
                self._drawer_subtitle,
                margin=0,
                sizing_mode="stretch_width",
            ),
            close,
            margin=0,
            sizing_mode="stretch_width",
            styles={
                "align-items": "flex-start",
                "padding": "24px 24px 12px 24px",
                "box-sizing": "border-box",
                "flex": "0 0 auto",
            },
        )
        fields = pn.Column(
            self._drawer_alert,
            self._name_input,
            self._transport,
            self._description,
            toolbar(
                self._enabled,
                pn.layout.HSpacer(),
                self._offered,
                styles={"gap": "8px"},
            ),
            section_label("Connection"),
            self._storage_note,
            self._http_box,
            self._stdio_box,
            section_label("Timeouts"),
            pn.Row(
                self._init_timeout,
                self._timeout,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "12px"},
            ),
            section_label("Approvals"),
            pmui.Alert(
                object=(
                    "MCP tools require user approval before running by default. "
                    "Only tools matching the list below run without asking."
                ),
                severity="info",
                sizing_mode="stretch_width",
                margin=0,
            ),
            self._auto_approve,
            toolbar(
                self._auto_pattern,
                self._add_auto_btn,
                styles={"flex-wrap": "nowrap", "gap": "8px"},
            ),
            self._access_box,
            margin=0,
            sizing_mode="stretch_width",
            styles={
                "gap": "12px",
                "padding": "4px 24px 24px 24px",
                "overflow-y": "auto",
                "flex": "1 1 auto",
                "min-height": "0",
                "box-sizing": "border-box",
            },
        )
        foot = pn.Row(
            self._remove_btn,
            pn.layout.HSpacer(),
            cancel,
            self._save_btn,
            margin=0,
            sizing_mode="stretch_width",
            styles={
                "gap": "8px",
                "border-top": "1px solid var(--mui-palette-divider)",
                "padding": "16px 24px",
                "box-sizing": "border-box",
                "flex": "0 0 auto",
            },
        )
        body = pn.Column(
            head,
            fields,
            foot,
            margin=0,
            sizing_mode="stretch_width",
            styles={
                "height": "100vh",
                "display": "flex",
                "flex-direction": "column",
                "box-sizing": "border-box",
            },
            css_classes=["flowdash-admin-mcp-drawer"],
        )
        self._drawer = pmui.Drawer(
            body, anchor="right", variant="temporary", size=480, open=False, sx=DRAWER_SX
        )
        self._drawer.param.watch(self._on_drawer_open, "open")

    def _on_drawer_open(self, event) -> None:
        if not event.new:
            self._clear_secret_inputs()

    def _clear_secret_inputs(self) -> None:
        if self._drawer is None:
            return
        for widget in (self._token_secret, self._header_secret, self._env_secret):
            clear_text(widget)

    def _origin_changed(self, url: str | None = None) -> bool:
        if self._editing is None or self._editing_url is None:
            return False
        current = _text(self._url) if url is None else url
        return url_origin(self._editing_url) != url_origin(current)

    def _sync_origin_warning(self) -> None:
        if self._drawer is None or self._loading_drawer:
            return
        if self._transport.value != "http" or self._editing_locked:
            self._url_origin_warn.visible = False
            return
        has_unreentered_token = self._existing_token is not None and not self._reentered_token
        has_unreentered_headers = any(
            k not in self._reentered_headers for k in self._existing_headers
        )
        if self._origin_changed() and (has_unreentered_token or has_unreentered_headers):
            fix = (
                "; switch them to environment variables before saving."
                if storage_blocked(self._signed_in())
                else " unless you re-enter them before saving."
            )
            self._url_origin_warn.param.update(
                object="Changing the URL scheme, host or port will drop stored token and headers"
                + fix,
                visible=True,
            )
        else:
            self._url_origin_warn.visible = False

    def _render_secret_entries(self, kind: str) -> None:
        entries = self._existing_headers if kind == "headers" else self._existing_env
        container = self._headers_list if kind == "headers" else self._env_list
        rows = []
        for key, value in entries.items():
            remove = pmui.IconButton(
                icon="delete_outline",
                description=f"Remove {key}",
                size="small",
                margin=0,
                disabled=self._editing_locked,
            )
            remove.on_click(lambda _e, k=key, kind=kind: self._remove_secret_entry(kind, k))
            rows.append(
                toolbar(
                    cell(
                        f"<code>{esc(key)}</code> <span class='muted small'>{esc(_secret_summary(value))}</span>"
                    ),
                    remove,
                    styles={"flex-wrap": "nowrap", "gap": "8px"},
                )
            )
        container[:] = rows

    def _remove_secret_entry(self, kind: str, key: str) -> None:
        target = self._existing_headers if kind == "headers" else self._existing_env
        target.pop(key, None)
        if kind == "headers":
            self._reentered_headers.discard(key)
            self._sync_origin_warning()
        self._render_secret_entries(kind)

    def _add_secret_entry(self, kind: str) -> None:
        if self._editing_locked:
            return
        if kind == "headers":
            key = _text(self._header_name)
            use_env = self._header_use_env.value or bool(storage_blocked(self._signed_in()))
            var_name = _text(self._header_env)
            raw_secret = _text(self._header_secret)
            target = self._existing_headers
        else:
            key = _text(self._env_name)
            use_env = self._env_use_ref.value or bool(storage_blocked(self._signed_in()))
            var_name = _text(self._env_ref)
            raw_secret = _text(self._env_secret)
            target = self._existing_env
        if not key:
            self._drawer_alert.param.update(
                object=f"Enter a {'header' if kind == 'headers' else 'variable'} name first.",
                visible=True,
            )
            return
        if kind == "env":
            env_err = check_stdio_env([key], self._allowed_stdio_env())
            if env_err:
                self._drawer_alert.param.update(object=env_err, visible=True)
                return
        try:
            stored: t.Any = (
                env_reference(var_name)
                if use_env
                else encrypt_secret(raw_secret, signed_in=self._signed_in())
            )
        except SecretError as exc:
            self._drawer_alert.param.update(object=str(exc), visible=True)
            return
        ref_err = check_mcp_secret_ref(stored, f"{kind}.{key}", self._allowed_secret_env_vars())
        if ref_err:
            self._drawer_alert.param.update(object=ref_err, visible=True)
            return
        self._drawer_alert.visible = False
        target[key] = stored
        if kind == "headers":
            self._reentered_headers.add(key)
            clear_text(self._header_name)
            clear_text(self._header_env)
            clear_text(self._header_secret)
            self._sync_origin_warning()
        else:
            clear_text(self._env_name)
            clear_text(self._env_ref)
            clear_text(self._env_secret)
        self._render_secret_entries(kind)

    def _add_auto_pattern(self) -> None:
        pattern = _text(self._auto_pattern)
        if not pattern:
            return
        opts = list(dict.fromkeys([*self._auto_approve.options, pattern]))
        vals = list(dict.fromkeys([*self._auto_approve.value, pattern]))
        self._auto_approve.param.update(options=opts, value=vals)
        clear_text(self._auto_pattern)

    def _apply_kilo_pages_preset(self) -> None:
        if self._editing_locked:
            return
        raw_origin = _text(self._preset_origin) or DEFAULT_KILO_PAGES_ORIGIN
        endpoint_base = _kilo_pages_endpoint_base(raw_origin)
        if endpoint_base is None:
            self._drawer_alert.param.update(
                object="Kilo Pages origin must be an http:// or https:// URL.",
                visible=True,
            )
            return
        self._drawer_alert.visible = False
        self._editing_preset = "kilo_pages"
        with pn.io.hold():
            if self._editing is None and not _text(self._name_input):
                self._name_input.value = "pages"
            self._transport.value = "http"
            self._url.value = f"{endpoint_base}/mcp"
            if not _text(self._description):
                self._description.value = "Kilo Pages: read, edit, and comment on shared Pages"
            self._token_mode.value = "oauth"
            self._oauth_mode.value = "user"
            self._oauth_scopes.value = ", ".join(KILO_PAGES_DEFAULT_SCOPES)
            opts = list(dict.fromkeys([*self._auto_approve.options, *KILO_PAGES_READ_ONLY_TOOLS]))
            self._auto_approve.param.update(options=opts, value=list(KILO_PAGES_READ_ONLY_TOOLS))
            self._sync_drawer()

    def _sync_token_options(self) -> str | None:
        """Offer an encrypted token only where it may be stored; return why it may not."""
        blocked = storage_blocked(self._signed_in())
        # A token stored before storing was blocked stays offered, so saving keeps it.
        options = {"None": "none", "Environment var": "env"}
        if blocked is None or isinstance(self._existing_token, Mapping):
            options["Encrypted secret"] = "encrypted"
        options["OAuth 2.1"] = "oauth"
        if self._token_mode.options != options:
            value = self._token_mode.value
            self._token_mode.param.update(
                options=options, value=value if value in options.values() else "env"
            )
        return blocked

    def _sync_drawer(self) -> None:
        if self._drawer is None:
            return
        is_http = self._transport.value == "http"
        blocked = self._sync_token_options()
        can_encrypt = blocked is None
        kept_token = isinstance(self._existing_token, Mapping) and not can_encrypt
        allowed = self._allowed_stdio()
        allowed_secret_env = self._allowed_secret_env_vars()
        locked = self._editing_locked
        self._storage_note.param.update(object=blocked or "", visible=bool(blocked) and not locked)

        self._http_box.visible = is_http
        self._stdio_box.visible = not is_http

        mode = self._token_mode.value
        if mode == "encrypted" and not can_encrypt and not kept_token:
            mode = "env"
        self._preset_row.visible = is_http and not locked and self._editing is None
        self._oauth_box.visible = is_http and mode == "oauth"
        self._token_env.visible = is_http and mode == "env"
        self._token_secret.visible = is_http and mode == "encrypted" and can_encrypt
        if is_http and kept_token and mode == "encrypted":
            self._token_hint.object = (
                "The current token stays stored encrypted and keeps working when you save, "
                "unless the URL's scheme, host or port changes. "
                "To change it, switch to an environment variable."
            )
            self._token_hint.visible = True
        elif is_http and mode == "encrypted":
            self._token_hint.object = (
                "Stored encrypted in flowdash.yaml. Leave blank while editing to keep the current "
                "token (dropped if the URL scheme, host or port changes)."
                if self._existing_token is not None
                else "Stored encrypted in flowdash.yaml and never shown again."
            )
            self._token_hint.visible = True
        elif is_http and mode == "env":
            patterns = ", ".join(allowed_secret_env) if allowed_secret_env else "none"
            self._token_hint.object = (
                f"Read from the server environment at runtime (allowed: {patterns}); "
                "never written to flowdash.yaml."
            )
            self._token_hint.visible = True
        else:
            self._token_hint.visible = False

        header_use_env = self._header_use_env.value or not can_encrypt
        self._header_use_env.disabled = locked
        self._header_use_env.visible = can_encrypt
        self._header_env.visible = header_use_env
        self._header_secret.visible = not header_use_env

        env_use_ref = self._env_use_ref.value or not can_encrypt
        self._env_use_ref.disabled = locked
        self._env_use_ref.visible = can_encrypt
        self._env_ref.visible = env_use_ref
        self._env_secret.visible = not env_use_ref

        if not is_http and not locked:
            self._command.options = list(dict.fromkeys(prefix[0] for prefix in allowed))
            if not allowed:
                self._stdio_policy_alert.object = (
                    "Stdio MCP servers are disabled by server policy. Allowlist command prefixes "
                    f"with `FlowDashApp(mcp_stdio_commands=[...])` or `{STDIO_COMMANDS_ENV}`. "
                    f"Allowlist subprocess env vars with `FlowDashApp(mcp_stdio_env=[...])` or "
                    f"`{STDIO_ENV_VARS_ENV}`."
                )
                self._stdio_policy_alert.visible = True
            else:
                self._stdio_policy_alert.visible = False
        else:
            self._stdio_policy_alert.visible = False

        self._sync_origin_warning()
        self._save_btn.visible = not locked
        self._save_btn.disabled = locked or (not is_http and not allowed)

    def open_server(self, name: str | None = None) -> None:
        """Open the configuration drawer for server *name*, or a new server when None."""
        if not self.editable or self._drawer is None:
            return
        server = next((s for s in self.servers() if s.name == name), None) if name else None
        self._editing = server.name if server is not None else None
        self._editing_locked = bool(server and server.locked)
        self._editing_url = server.url if server is not None else None
        self._editing_preset = server.preset if server is not None else None
        self._editing_oauth = server.auth if server is not None else None
        self._reentered_token = False
        self._reentered_headers = set()
        self._existing_token = server.token if server is not None else None
        self._sync_token_options()
        self._existing_headers = dict(server.headers) if server is not None else {}
        self._existing_env = dict(server.env) if server is not None else {}
        self._clear_secret_inputs()

        check = get_mcp_check(server.name, project=self.project) if server is not None else None
        discovered = [t.name for t in check.tools] if check and check.ok else []
        auto_values = list(server.auto_approve) if server is not None else []
        auto_options = list(dict.fromkeys([*discovered, *auto_values]))

        self._loading_drawer = True
        try:
            with pn.io.hold():
                self._drawer_alert.visible = False
                self._url_origin_warn.visible = False
                if server is None:
                    self._drawer_title.object = "Add an MCP server"
                    self._drawer_subtitle.object = (
                        "Connect a streamable HTTP or allowlisted stdio MCP server"
                    )
                else:
                    self._drawer_title.object = server.name
                    self._drawer_subtitle.object = (
                        f"Configured in code ({server.locked}); read-only here."
                        if server.locked
                        else f"{'Streamable HTTP' if server.transport == 'http' else 'Stdio'} MCP server"
                    )

                locked = self._editing_locked
                self._name_input.param.update(
                    value=server.name if server else "",
                    disabled=server is not None,
                )
                self._transport.param.update(
                    value=server.transport if server else "http",
                    disabled=locked,
                )
                self._description.param.update(
                    value=server.description if server else "",
                    disabled=locked,
                )
                self._enabled.param.update(
                    value=server.enabled if server else True,
                    disabled=locked,
                )
                self._offered.param.update(
                    value=list(server.offered_to) if server else list(SURFACES),
                    disabled=locked,
                )
                self._url.param.update(
                    value=(server.url or "") if server else "",
                    disabled=locked,
                )
                if server is not None and server.is_oauth and server.auth is not None:
                    self._token_status.visible = False
                    self._token_mode.value = "oauth"
                    self._token_env.value = ""
                    self._oauth_mode.value = server.auth.mode
                    self._oauth_scopes.value = ", ".join(server.auth.scopes)
                    self._oauth_client_id_url.value = server.auth.client_id_url or ""
                elif server is not None and server.token is not None:
                    self._token_status.object = f"Current token: {_secret_summary(server.token)}"
                    self._token_status.visible = True
                    if isinstance(server.token, str) and server.token.startswith("${"):
                        self._token_mode.value = "env"
                        self._token_env.value = server.token[2:-1]
                    else:
                        self._token_mode.value = "encrypted"
                        self._token_env.value = ""
                    self._oauth_mode.value = "user"
                    self._oauth_scopes.value = ""
                    self._oauth_client_id_url.value = ""
                else:
                    self._token_status.visible = False
                    self._token_mode.value = "none"
                    self._token_env.value = ""
                    self._oauth_mode.value = "user"
                    self._oauth_scopes.value = ""
                    self._oauth_client_id_url.value = ""
                self._token_mode.disabled = locked
                self._token_env.disabled = locked
                self._token_secret.disabled = locked
                self._oauth_mode.disabled = locked
                self._oauth_scopes.disabled = locked
                self._oauth_client_id_url.disabled = locked
                self._preset_origin.value = DEFAULT_KILO_PAGES_ORIGIN

                self._command.param.update(
                    value=(server.command or "") if server else "",
                    disabled=locked,
                )
                self._args.param.update(
                    value=shlex.join(server.args) if (server and server.args) else "",
                    disabled=locked,
                )
                self._cwd.param.update(
                    value=(server.cwd or "") if server else "",
                    disabled=locked,
                )
                self._init_timeout.param.update(
                    value=f"{server.init_timeout:g}" if server else f"{DEFAULT_INIT_TIMEOUT:g}",
                    disabled=locked,
                )
                self._timeout.param.update(
                    value=f"{server.timeout:g}" if server else f"{DEFAULT_TIMEOUT:g}",
                    disabled=locked,
                )
                self._auto_approve.param.update(
                    options=auto_options,
                    value=auto_values,
                    disabled=locked,
                )
                self._auto_pattern.disabled = locked
                self._add_auto_btn.disabled = locked

                perm = server.access if server is not None else Permission()
                self._permission_editor.load(
                    perm,
                    app=self._app,
                    project=self.project,
                    disabled=locked,
                )

                self._render_secret_entries("headers")
                self._render_secret_entries("env")
                self._remove_btn.visible = server is not None and not locked
                self._sync_drawer()
                self._drawer.open = True
        finally:
            self._loading_drawer = False

    def close_server(self) -> None:
        """Close the drawer without saving and clear typed secrets."""
        if self._drawer is not None:
            self._drawer.open = False
        self._editing = None
        self._editing_locked = False
        self._editing_url = None
        self._editing_preset = None
        self._editing_oauth = None
        self._reentered_token = False
        self._reentered_headers = set()
        self._clear_secret_inputs()

    def _drawer_payload(self) -> tuple[str | None, dict[str, t.Any] | None, list[str]]:
        problems: list[str] = []
        name = self._editing or _text(self._name_input)
        name_err = validate_server_name(name)
        if name_err:
            problems.append(name_err)

        transport = self._transport.value
        entry: dict[str, t.Any] = {"transport": transport}
        allowed_secret_env = self._allowed_secret_env_vars()

        if transport == "http":
            url = _text(self._url)
            if url_origin(url) is None:
                problems.append("Server URL must be an http:// or https:// URL with a host.")
            else:
                entry["url"] = url
            origin_changed = self._origin_changed(url)
            mode = self._token_mode.value
            if mode == "oauth":
                raw_scopes = _text(self._oauth_scopes)
                scopes = tuple(s for s in raw_scopes.replace(",", " ").split() if s)
                client_id_url = _text(self._oauth_client_id_url) or None
                prev = self._editing_oauth
                try:
                    oauth_cfg = OAuthConfig(
                        mode=self._oauth_mode.value,
                        scopes=scopes,
                        client_id_url=client_id_url,
                        extra_scopes_on_demand=prev.extra_scopes_on_demand if prev else (),
                        grant_lifetime_days=prev.grant_lifetime_days if prev else None,
                        whoami_url=None if origin_changed else (prev.whoami_url if prev else None),
                    )
                except ValueError as exc:
                    problems.append(str(exc))
                else:
                    entry["auth"] = oauth_cfg.to_data()
                if self._editing_preset:
                    entry["preset"] = self._editing_preset
            elif mode == "env":
                if not origin_changed or self._reentered_token:
                    var_name = _text(self._token_env)
                    try:
                        ref = env_reference(var_name)
                    except SecretError as exc:
                        problems.append(str(exc))
                    else:
                        ref_err = check_mcp_secret_ref(ref, "token", allowed_secret_env)
                        if ref_err:
                            problems.append(ref_err)
                        else:
                            entry["token"] = ref
            elif mode == "encrypted":
                typed = _text(self._token_secret)
                if typed:
                    try:
                        entry["token"] = encrypt_secret(typed, signed_in=self._signed_in())
                    except SecretError as exc:
                        problems.append(str(exc))
                elif origin_changed:
                    # Drop the stored token when the URL scheme, host or port changed unless re-entered.
                    pass
                elif isinstance(self._existing_token, Mapping):
                    entry["token"] = dict(self._existing_token)
                else:
                    problems.append(
                        "Enter a bearer token or switch to environment variable / None."
                    )
            kept_headers = (
                {k: v for k, v in self._existing_headers.items() if k in self._reentered_headers}
                if origin_changed
                else dict(self._existing_headers)
            )
            for key, val in kept_headers.items():
                ref_err = check_mcp_secret_ref(val, f"headers.{key}", allowed_secret_env)
                if ref_err:
                    problems.append(ref_err)
            if kept_headers:
                entry["headers"] = kept_headers
        else:
            command = _text(self._command)
            parsed_args: list[str] = []
            raw_args = _text(self._args)
            if raw_args:
                try:
                    parsed_args = split_command(raw_args)
                except ValueError as exc:
                    problems.append(f"Arguments could not be parsed: {exc}")
            cmd_err = check_stdio_command(command, self._allowed_stdio(), args=parsed_args)
            if cmd_err:
                problems.append(cmd_err)
            else:
                entry["command"] = command
                if parsed_args:
                    entry["args"] = parsed_args
            cwd = _text(self._cwd)
            if cwd:
                entry["cwd"] = cwd
            if self._existing_env:
                env_err = check_stdio_env(self._existing_env, self._allowed_stdio_env())
                if env_err:
                    problems.append(env_err)
                for key, val in self._existing_env.items():
                    ref_err = check_mcp_secret_ref(val, f"env.{key}", allowed_secret_env)
                    if ref_err:
                        problems.append(ref_err)
                entry["env"] = dict(self._existing_env)

        desc = _text(self._description)
        if desc:
            entry["description"] = desc
        if not self._enabled.value:
            entry["enabled"] = False
        offered = [s for s in SURFACES if s in self._offered.value]
        if offered != list(SURFACES):
            entry["offered_to"] = offered

        init_t, err = _positive_float(
            _text(self._init_timeout), "Connect timeout", DEFAULT_INIT_TIMEOUT
        )
        if err:
            problems.append(err)
        elif init_t is not None and init_t != DEFAULT_INIT_TIMEOUT:
            entry["init_timeout"] = init_t

        call_t, err = _positive_float(_text(self._timeout), "Call timeout", DEFAULT_TIMEOUT)
        if err:
            problems.append(err)
        elif call_t is not None and call_t != DEFAULT_TIMEOUT:
            entry["timeout"] = call_t

        if self._auto_approve.value:
            entry["auto_approve"] = list(self._auto_approve.value)

        if self._show_access:
            acc = access_to_dict(self._permission_editor.permission())
            if acc:
                entry["access"] = acc
        elif self._editing is not None:
            # Preserve existing access / tool_access managed by a host app.
            existing = (self.mcp_data().get("servers") or {}).get(self._editing) or {}
            for key in ("access", "tool_access"):
                if key in existing:
                    entry[key] = copy.deepcopy(existing[key])

        if self._editing is not None:
            existing = (self.mcp_data().get("servers") or {}).get(self._editing) or {}
            if "tool_access" in existing and "tool_access" not in entry:
                entry["tool_access"] = copy.deepcopy(existing["tool_access"])

        return (None if problems else name), (None if problems else entry), problems

    def save_server(self) -> bool:
        """Validate and save the drawer's MCP server to ``flowdash.yaml``."""
        if not self.editable or self._editing_locked:
            return False
        if not self._still_admin():
            self._drawer_alert.param.update(object=NOT_ADMIN, visible=True)
            return False
        name, entry, problems = self._drawer_payload()
        if name is None or entry is None:
            self._drawer_alert.param.update(object="\n\n".join(problems), visible=True)
            return False
        with _FILE_LOCK:
            data = self.mcp_data()
            servers = dict(data.get("servers") or {})
            if self._editing is None and name in {s.name for s in self.servers()}:
                self._drawer_alert.param.update(
                    object=f"An MCP server named {name!r} already exists.", visible=True
                )
                return False
            servers[name] = entry
            data["servers"] = servers
            if not self.write(data):
                self._drawer_alert.param.update(object=self._alert.object, visible=True)
                self._alert.visible = False
                return False
        user = self._app._identity.user if self._app is not None else "someone"
        logger.info("Admin: %s saved MCP server %r (%s).", user, name, entry["transport"])
        clear_mcp_check(name, project=self.project)
        self.close_server()
        return True

    def remove_server(self, name: str | None) -> bool:
        """Remove file-configured MCP server *name* from ``flowdash.yaml``."""
        if not self.editable or not name:
            return False
        if not self._still_admin():
            self._drawer_alert.param.update(object=NOT_ADMIN, visible=True)
            return False
        with _FILE_LOCK:
            data = self.mcp_data()
            servers = dict(data.get("servers") or {})
            if name not in servers:
                return False
            del servers[name]
            data["servers"] = servers
            ok = self.write(data)
        if ok:
            user = self._app._identity.user if self._app is not None else "someone"
            logger.info("Admin: %s removed MCP server %r.", user, name)
            clear_mcp_check(name, project=self.project)
            self.close_server()
        return ok

    def __panel__(self):
        """Render the MCP settings view."""
        return self._layout


def mcp_settings(project: Project, editable: bool) -> MCPSettings:
    """Build the MCP section of the admin view."""
    return MCPSettings(project, editable)


MCP = ProjectSection(
    MCP_SECTION,
    load_mcp,
    title="MCP",
    icon="hub",
    description=(
        "Connect Model Context Protocol (MCP) servers to give the assistant and Explore "
        "extra tools. MCP tools require user approval by default."
    ),
    dump=dump_mcp,
    settings_view=mcp_settings,
    group="App",
    schema=MCP_SCHEMA,
)

register_section(MCP)

__all__ = ["MCP", "MCPSettings", "ServerStatus", "mcp_settings", "server_status"]
