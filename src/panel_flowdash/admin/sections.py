"""The built-in sections of the project file the admin view edits: ``general`` and ``theme``.

Each setting names the app parameter it configures (its ``target``). When
the app starts a session, a value the project file sets is used for every
parameter the app was not given in code; one given in code wins and the
admin view shows the setting locked.
"""

from __future__ import annotations

import base64
import html
import logging
import typing as t
from collections.abc import Callable, Mapping
from pathlib import Path

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent
from panel.viewable import Viewer

from panel_flowdash.admin.access import (
    adding_admins_allowed,
    check_token,
    consume_token,
    namespaced_entry,
)
from panel_flowdash.admin.form import (
    Group,
    Setting,
    SettingsForm,
    current_app,
    current_section,
    settings_loader,
    settings_schema,
)
from panel_flowdash.admin.kit import toolbar
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, KINDS, REPORT_KIND
from panel_flowdash.document_title import APP_TITLE
from panel_flowdash.favicon import (
    given_icon,
    image_uri,
    is_image,
    page_icons,
    write_favicon,
    write_icon,
)
from panel_flowdash.history import BURST_SECONDS, HISTORY_MAX_BYTES
from panel_flowdash.project import (
    _FILE_LOCK,
    Project,
    ProjectSection,
    register_section,
)
from panel_flowdash.ui.tokens import SURFACE_CARD

logger = logging.getLogger(__name__)

_MB = 2**20


def _admin_entry(name: str, app: t.Any) -> str:
    identity = getattr(app, "_identity", None)
    return namespaced_entry(name, signed_in=bool(identity and identity.oauth_user))


def _home_options() -> dict[str, t.Any]:
    options: dict[str, t.Any] = {"Dashboard grid": ""}
    app = current_app()
    if app is not None:
        dashboards = app.store.list_accessible(app._identity, default_allow=app._default_allow())
        for dashboard in sorted(dashboards, key=lambda d: d.title.lower()):
            options[dashboard.title] = dashboard.asset_id
    return options


#: The kinds of asset Admin can turn off, by their key in ``general``.
ASSET_KIND_KEYS = {"chats": CHAT_KIND, "dashboards": DASHBOARD_KIND, "reports": REPORT_KIND}


def _keep_a_kind(key: str) -> Callable[[bool, t.Any], str | None]:
    def check(value: bool, section) -> str | None:
        values = section.value or {}
        if any(values.get(name, True) is not False for name in ASSET_KIND_KEYS):
            return None
        # Said once, at the first kind turned off.
        first = next(name for name in ASSET_KIND_KEYS if name in values)
        return "Keep at least one kind of asset on." if key == first else None

    return check


def _kind_setting(key: str, label: str, description: str) -> Setting:
    return Setting(key, label, description, default=True, validate=_keep_a_kind(key))


def asset_kinds(project: Project | None) -> frozenset[str]:
    """Return the kinds of asset the project file's ``general`` section leaves on, by default all.

    A kind that is off is hidden everywhere: its pages, menus and the
    assistant's ways of making one. Its assets are kept.
    """
    general = (project.get("general") if project is not None else None) or {}
    kinds = frozenset(
        kind for key, kind in ASSET_KIND_KEYS.items() if general.get(key, True) is not False
    )
    return kinds or frozenset(KINDS)


GENERAL_GROUPS = (
    Group(
        "Administrators",
        (
            Setting(
                "admins",
                "Admins",
                "People who may open Admin, besides the admin groups set in code: "
                "auth:<name> for a signed-in user, local:<name> for the account that runs the "
                "server without sign-in, which is admin only in a browser on that machine. A "
                "name you add gets the prefix of how this server runs.",
                kind="names",
                unit="a user",
                default=[],
                normalize=_admin_entry,
            ),
        ),
    ),
    Group(
        "Assets",
        (
            _kind_setting("chats", "Chats", "Questions asked on Home, kept to reread."),
            _kind_setting("dashboards", "Dashboards", "Tiles wired from components."),
            _kind_setting("reports", "Reports", "Documents of text and outputs."),
        ),
        description=(
            "What people can make and open. Turning a kind off hides it everywhere and "
            "keeps its assets, so turning it on again brings them back."
        ),
    ),
    Group(
        "Dashboards",
        (
            Setting(
                "edit_workspace",
                "Edit workspace",
                "Where Edit lands: the wiring canvas, the tile layout or both.",
                kind="choice",
                options={"Dataflow": "dataflow", "Layout": "layout", "Split": "split"},
                default="dataflow",
                target="editor_options.mode",
                from_target={"wiring": "dataflow", "dashboard": "layout", "split": "split"}.get,
            ),
            Setting(
                "home_dashboard",
                "Home page",
                "The dashboard grid, or one dashboard by id or title.",
                kind="select",
                options=_home_options,
                default=None,
                allow_none=True,
                target="home_dashboard",
            ),
            Setting(
                "templates",
                "Dashboard templates",
                "Offer templates when someone creates a dashboard, besides a blank one.",
                default=True,
                target="templates",
            ),
            Setting(
                "live_values",
                "Live values on ports",
                "Open a port's value on click, on hover or not at all.",
                kind="choice",
                options={"Click": "click", "Hover": "hover", "Off": "off"},
                default="click",
                target="editor_options.popup_trigger",
                from_target=lambda value: "off" if value == "none" else value,
            ),
        ),
    ),
    Group(
        "Edit history",
        (
            Setting(
                "history",
                "Record edit history",
                "Every edit becomes a version people can undo, browse and restore.",
                default=True,
                target="editor_options.history",
            ),
            Setting(
                "history_coalesce",
                "Group edits within",
                "A burst of edits becomes one version.",
                kind="number",
                unit="Seconds",
                bounds=(0, None),
                step=0.5,
                default=BURST_SECONDS,
                target="editor_options.history_coalesce",
            ),
            Setting(
                "history_keep",
                "Keep at most",
                "Whichever limit is reached first; the latest version is always kept.",
                kind="numbers",
                parts=(
                    Setting(
                        "history_limit",
                        "Versions",
                        kind="number",
                        unit="Versions",
                        integer=True,
                        bounds=(1, None),
                        default=500,
                        allow_none=True,
                        target="editor_options.history_limit",
                    ),
                    Setting(
                        "history_max_days",
                        "Days",
                        kind="number",
                        unit="Days",
                        integer=True,
                        bounds=(0, None),
                        default=90,
                        allow_none=True,
                        target="editor_options.history_max_days",
                    ),
                    Setting(
                        "history_max_mb",
                        "MB",
                        kind="number",
                        unit="MB",
                        integer=True,
                        bounds=(0, None),
                        default=HISTORY_MAX_BYTES // _MB,
                        allow_none=True,
                        target="editor_options.history_max_bytes",
                        from_target=lambda value: None if value is None else round(value / _MB),
                    ),
                ),
            ),
        ),
    ),
    Group(
        "Explore and the assistant",
        (
            Setting(
                "explore",
                "Explore view",
                "Ask about a dashboard's data, or keep a read-only record of its turns.",
                kind="choice",
                options={"Ask": "ask", "Read only": "read_only"},
                default="ask",
                target="explore_agent",
                from_target=lambda value: "read_only" if value is False else "ask",
            ),
            Setting(
                "agent_palette",
                "Assistant may run commands",
                "Give the agent the command palette, e.g. to open or refresh a dashboard.",
                default=True,
                target="agent_palette",
            ),
            Setting(
                "provenance",
                "Show how a node was made",
                "“How was this made?” on nodes an agent request created.",
                default=True,
                target="editor_options.provenance",
            ),
        ),
        column=1,
    ),
    Group(
        "New dashboard defaults",
        (
            Setting(
                "tile_cards",
                "Frame tiles",
                "Draw tiles as cards. Each dashboard can turn it off.",
                default=True,
                target="editor_options.tile_cards",
            ),
            Setting(
                "tile_titles",
                "Show tile titles",
                "Off: components show their own headings.",
                default=False,
                target="editor_options.tile_titles",
            ),
            Setting(
                "node_previews",
                "Preview values on the canvas",
                "Cards show the first rows, a sparkline or a few items.",
                default=False,
                target="editor_options.node_previews",
            ),
            Setting(
                "controls_position",
                "Controls",
                "Where controls go.",
                kind="choice",
                options={"Above": "top", "Left": "left"},
                default="top",
                target="controls_position",
            ),
        ),
        column=1,
    ),
)

PRIMARY = "#0072B5"

SWATCHES = (PRIMARY, "#006D77", "#5E35B1", "#C2185B", "#E65100", "#37474F")

# Fonts offered for the interface, with the Google Fonts family each loads (None: built in).
FONTS: dict[str, str | None] = {
    "Roboto": None,
    "Inter": "Inter:wght@400;500;600",
    "IBM Plex Sans": "IBM+Plex+Sans:wght@400;500;600",
    "Source Sans 3": "Source+Sans+3:wght@400;500;600",
    "Open Sans": "Open+Sans:wght@400;500;600",
    "System UI": None,
}


def _project_directory(project: Project) -> Path | None:
    if project.directory is not None:
        return project.directory
    project_dir = project.context.get("project_dir") if project.context else None
    return Path(project_dir) if project_dir is not None else None


def resolve_image(value: str, directory: Path | None) -> str | None:
    """Return the image *value* names: an http(s) URL, or a file inside *directory*.

    None for anything else, such as a path that leads out of the project
    directory with ``..``, an absolute path elsewhere or another URL scheme.
    """
    if "://" in value:
        return value if value.lower().startswith(("http://", "https://")) else None
    if directory is None:
        return None
    root = directory.resolve()
    path = (root / value).resolve()
    return str(path) if path.is_relative_to(root) else None


def _check_image(key: str) -> Callable[[str, t.Any], str | None]:
    def check(value: str, section) -> str | None:
        path = resolve_image(value, _project_directory(section.project))
        if path is None:
            return f"`{key}` is an http(s) URL or the path of a file inside the project directory."
        if "://" in path:
            return None
        # A missing file only shows no image, but pages fail to render with
        # a file that isn't one.
        try:
            content = Path(path).read_bytes()
        except OSError:
            return None
        if not is_image(content, Path(path).suffix):
            return f"`{key}`: {value} is not an image."
        return None

    return check


THEME_GROUPS = (
    Group(
        "Colours",
        (
            Setting(
                "color_scheme",
                "Colour scheme",
                "What people see before they pick light or dark themselves.",
                kind="choice",
                options={"Follow the system": "system", "Light": "light", "Dark": "dark"},
                default="system",
                target="page_options.dark_theme",
                from_target=lambda value: "dark" if value else "light",
            ),
            Setting(
                "primary_color",
                "Primary colour",
                "Buttons, the selected rail item, links and focus rings.",
                kind="color",
                swatches=SWATCHES,
                default=PRIMARY,
                target="page_options.theme_config.palette.primary",
                from_target=lambda value: value.get("main") if isinstance(value, dict) else value,
            ),
        ),
    ),
    Group(
        "Type and shape",
        (
            Setting(
                "font_family",
                "Font",
                "The interface font. Fonts other than Roboto load from Google Fonts.",
                kind="select",
                options={name: name for name in FONTS},
                default="Roboto",
                target="page_options.theme_config.typography.fontFamily",
                from_target=lambda value: value.split(",")[0].strip().strip("\"'"),
            ),
            Setting(
                "border_radius",
                "Corner radius",
                "Cards, buttons and fields.",
                kind="slider",
                unit="px",
                bounds=(0, 16),
                integer=True,
                default=4,
                target="page_options.theme_config.shape.borderRadius",
            ),
        ),
    ),
    Group(
        "Branding",
        (
            Setting(
                "title",
                "Title",
                "In the top bar and the browser tab.",
                kind="text",
                default=None,
                allow_none=True,
                target="title",
            ),
            Setting(
                "logo",
                "Logo",
                "An image URL, or a path relative to the project file.",
                kind="text",
                unit="logo.svg",
                default=None,
                allow_none=True,
                target="page_options.logo",
                validate=_check_image("logo"),
            ),
            Setting(
                "favicon",
                "Favicon",
                "The browser tab's icon: an image URL, or a path relative to the project "
                "file. Without one, it is made from the logo.",
                kind="text",
                unit="favicon.png",
                default=None,
                allow_none=True,
                target="page_options.favicon",
                validate=_check_image("favicon"),
            ),
        ),
    ),
)


def _font_stack(name: str) -> str:
    if name == "System UI":
        return 'system-ui, -apple-system, "Segoe UI", sans-serif'
    return f'"{name}", "Roboto", "Helvetica", "Arial", sans-serif'


# How a setting's value becomes its target parameter's value; others are used as they are.
CONVERT: dict[str, Callable[[t.Any], t.Any]] = {
    "edit_workspace": {"dataflow": "wiring", "layout": "dashboard", "split": "split"}.get,
    "live_values": lambda value: "none" if value == "off" else value,
    "history_max_mb": lambda value: None if value is None else int(value * _MB),
    "explore": lambda value: False if value == "read_only" else None,
    "color_scheme": lambda value: value == "dark",
    "primary_color": lambda value: {"main": value},
    "font_family": _font_stack,
}


def _leaves(groups) -> dict[str, Setting]:
    return {leaf.key: leaf for group in groups for s in group.settings for leaf in s.leaves()}


GENERAL_SETTINGS = _leaves(GENERAL_GROUPS)
THEME_SETTINGS = _leaves(THEME_GROUPS)


def project_overrides(project: Project | None, in_code: Callable[[str], bool]) -> dict[str, t.Any]:
    """Return the target values the project file's ``general`` and ``theme`` sections set.

    A target ``in_code`` says the app was given in code is left out, so
    code wins over the file.
    """
    overrides: dict[str, t.Any] = {}
    if project is None:
        return overrides
    for name, settings in (("general", GENERAL_SETTINGS), ("theme", THEME_SETTINGS)):
        values = project.get(name) or {}
        for key, value in values.items():
            setting = settings.get(key)
            if setting is None or setting.target is None or in_code(setting.target):
                continue
            if key == "color_scheme" and value == "system":
                continue
            if key in ("logo", "favicon") and value:
                value = resolve_image(value, _project_directory(project))
                if value is None:
                    continue
            overrides[setting.target] = CONVERT.get(key, lambda v: v)(value)
    return overrides


def project_admins(
    project: Project | None, fresh: bool = False, strict: bool = False
) -> list[str]:
    """Return the entries of the project file's ``general.admins`` (see `access.entry_matches`).

    With *fresh*, the file is read again rather than the loaded copy used.
    A section the loader rejects names no one, or raises when *strict*:
    deciding whether admins exist must not take an unreadable file for none.
    """
    if project is None:
        return []
    try:
        general = (
            current_section(project, "general", strict=strict) if fresh else project.get("general")
        )
    except Exception:
        if strict:
            raise
        return []
    return list((general or {}).get("admins") or [])


def add_admin(project: Project, user: str) -> None:
    """Add the entry *user* to ``general.admins``, keeping the section's other settings."""
    with _FILE_LOCK:
        general = dict(current_section(project, "general") or {})
        admins = list(general.get("admins") or [])
        if user not in admins:
            general["admins"] = [*admins, user]
            project.set("general", general)


def claim_admin(
    project: Project,
    user: str | None,
    token: str,
    admin_groups: t.Iterable[str] = (),
    *,
    other_admins: t.Callable[[], bool] | None = None,
) -> str:
    """Make *user*, a ``general.admins`` entry, an admin with the admin *token*; return how it went.

    ``"claimed"`` when the token was valid and *user* is now recorded (or,
    for no user, admin for the session only), ``"invalid"`` for a wrong or
    already used token, ``"taken"`` when the project already has admins
    or admin groups and the server was not started to add one
    (``--admin-link``), and ``"unreadable"`` when an admin source can't be
    read, the token left unused. *admin_groups* may be a callable reading
    them, and *other_admins* tells whether admins exist outside the project
    file (``FLOWDASH_ADMINS``, the user directory); either raising refuses
    the claim. Checking, using the token and recording the user happen
    under one lock, so of two claims at once only one succeeds. A write
    that fails raises after the token was used.
    """
    with _FILE_LOCK:
        if not check_token(token):
            return "invalid"
        try:
            # Every source is read before deciding, so one that can't be is never skipped,
            # and --admin-link (`adding_admins_allowed`) overrides admins, not unreadability.
            found = [
                bool(list(admin_groups() if callable(admin_groups) else admin_groups)),
                bool(project_admins(project, fresh=True, strict=True)),
                other_admins is not None and bool(other_admins()),
            ]
            taken = any(found)
        except Exception:
            logger.exception("Could not read the admins; refusing the admin link")
            return "unreadable"
        if taken and not adding_admins_allowed():
            return "taken"
        if not consume_token(token):
            return "invalid"
        if user:
            add_admin(project, user)
        return "claimed"


def font_href(font_family: str | None) -> str | None:
    """Return the Google Fonts stylesheet of *font_family*, if it loads one."""
    family = FONTS.get(font_family or "")
    if family is None:
        return None
    return f"https://fonts.googleapis.com/css2?family={family}&display=swap"


class FontLoader(JSComponent):
    """Adds a font's stylesheet to the document head, where its font faces apply page-wide."""

    href = param.String(default=None, allow_None=True)

    _esm = "sections_font_loader.js"


# ---------------------------------------------------------------------------
# The theme preview
# ---------------------------------------------------------------------------

_BARS = (18, 30, 24, 38, 48, 42, 70, 60, 44, 30, 54, 66)

# A miniature of the app: its 8 and 9 px labels and 2 px icon corners are below
# the type and radius scales on purpose, so they stay in the lint allowlist.
_PREVIEW_CSS = """
:host { width: 100%; }
.previews { display: flex; flex-direction: column; gap: 16px; }
.app { border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden;
  background: var(--bg); color: var(--text); font-family: var(--font); }
.top { display: flex; align-items: center; gap: 8px; padding: 8px 12px;
  border-bottom: 1px solid var(--line); font-size: var(--fd-text-md, 0.8125rem); }
.top b { font-weight: 600; white-space: nowrap; }
.top .crumb { color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.top .search { margin-left: auto; width: 120px; height: 18px; border-radius: var(--fd-radius-full, 999px);
  background: var(--fill); }
.body { display: flex; }
.rail { width: 44px; display: flex; flex-direction: column; align-items: center; gap: 12px;
  padding: 12px 0; border-right: 1px solid var(--line); }
.rail i { display: block; width: 10px; height: 10px; border-radius: 2px; background: var(--muted); opacity: .7; }
.rail .on { width: 26px; height: 14px; border-radius: var(--fd-radius-full, 999px); background: var(--tint);
  display: flex; align-items: center; justify-content: center; }
.rail .on i { background: var(--primary); opacity: 1; }
.main { flex: 1; padding: var(--fd-space-3, 8px); display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.kpis { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
.card { border: 1px solid var(--line); border-radius: var(--radius);
  padding: var(--fd-space-2, 4px) var(--fd-space-3, 8px); background: var(--paper); }
.kpi small { display: block; font-size: 8px; letter-spacing: .6px; color: var(--muted); text-transform: uppercase; }
.kpi span { font-size: var(--fd-title-sm, 1rem); }
.actions { display: flex; gap: var(--fd-space-2, 4px); margin-bottom: var(--fd-space-3, 8px); }
.btn { font-size: 9px; padding: var(--fd-space-1, 2px) var(--fd-space-3, 8px); border-radius: var(--radius); border: 1px solid var(--primary);
  color: var(--link); white-space: nowrap; }
.btn.fill { background: var(--primary); color: #fff; }
.chart { display: flex; align-items: flex-end; gap: var(--fd-space-2, 4px); height: 72px; }
.chart b { flex: 1; background: var(--primary); border-radius: min(var(--radius), 3px) min(var(--radius), 3px) 0 0; }
"""


def _rgb(color: str) -> list[int]:
    color = color.lstrip("#")
    if len(color) == 3:
        color = "".join(c * 2 for c in color)
    return [int(color[i : i + 2], 16) for i in (0, 2, 4)]


def _hex(rgb: t.Sequence[float]) -> str:
    return "#" + "".join(f"{round(c):02x}" for c in rgb)


def _mix(color: str, other: str, amount: float) -> str:
    """Mix *amount* of *other* into the hex *color*."""
    return _hex(
        a * (1 - amount) + b * amount for a, b in zip(_rgb(color), _rgb(other), strict=True)
    )


def _contrast(fg: t.Sequence[float], bg: t.Sequence[float]) -> float:
    def luminance(rgb):
        lin = [
            (v / 12.92) if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            for v in (c / 255 for c in rgb)
        ]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    high, low = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def dark_primary_text(primary: str, backgrounds: t.Sequence[str]) -> str:
    """Return the tint panel-material-ui shows primary text in on dark *backgrounds*.

    Mirrors pmui's ``primary_text_color``: a primary reaching 4.5:1 on every
    background is kept, else it is lightened by the least amount, but at least
    35%, that does.
    """
    rgb = _rgb(primary)
    bgs = [_rgb(bg) for bg in backgrounds]
    if min(_contrast(rgb, bg) for bg in bgs) >= 4.5:
        return primary
    for step in range(35, 101):
        tint = [c + (255 - c) * step / 100 for c in rgb]
        if min(_contrast(tint, bg) for bg in bgs) >= 4.5:
            return _hex(tint)
    return primary


def preview_html(
    *, title: str, primary: str, font: str, radius: int, schemes: t.Sequence[str]
) -> str:
    """Return the preview of a light and/or dark mini app in the given theme."""
    try:
        tint = _mix(primary, "#ffffff", 0.82)
        dark_tint = _mix(primary, "#121212", 0.6)
    except ValueError:
        primary, tint, dark_tint = PRIMARY, "#dcebf5", "#0b3a55"
    dark_link = dark_primary_text(primary, ["#121212", "#1a1a1a"])
    palettes = {
        "light": {
            "bg": "#ffffff",
            "paper": "#ffffff",
            "text": "rgba(0,0,0,.87)",
            "muted": "rgba(0,0,0,.6)",
            "line": "rgba(0,0,0,.12)",
            "fill": "rgba(0,0,0,.06)",
            "tint": tint,
            "link": primary,
        },
        "dark": {
            "bg": "#121212",
            "paper": "#1a1a1a",
            "text": "#ffffff",
            "muted": "rgba(255,255,255,.7)",
            "line": "rgba(255,255,255,.12)",
            "fill": "rgba(255,255,255,.08)",
            "tint": dark_tint,
            "link": dark_link,
        },
    }
    bars = "".join(f'<b style="height:{h}px"></b>' for h in _BARS)
    apps = []
    for scheme in schemes:
        tokens = {**palettes[scheme], "primary": primary, "radius": f"{radius}px", "font": font}
        style = ";".join(f"--{name}:{value}" for name, value in tokens.items())
        apps.append(
            f'<div class="app {scheme}" style="{html.escape(style)}">'
            f'<div class="top"><b>{html.escape(title)}</b>'
            '<span class="crumb">Home \u203a Fleet Overview</span><span class="search"></span></div>'
            '<div class="body"><div class="rail"><i></i><span class="on"><i></i></span><i></i></div>'
            '<div class="main"><div class="kpis">'
            '<div class="card kpi"><small>Turbines</small><span>71,790</span></div>'
            '<div class="card kpi"><small>Capacity</small><span>138.2 GW</span></div>'
            '<div class="card kpi"><small>Projects</small><span>1,711</span></div></div>'
            '<div class="card"><div class="actions"><span class="btn fill">New dashboard</span>'
            f'<span class="btn">Share</span></div><div class="chart">{bars}</div></div>'
            "</div></div></div>"
        )
    return f'<div class="previews">{"".join(apps)}</div>'


class ThemePreview(Viewer):
    """A mini app in the theme the form's controls describe, in light and dark."""

    def __init__(
        self,
        form_values: Callable[[], Mapping[str, t.Any]],
        project: Project,
        app_name: str = APP_TITLE,
    ):
        super().__init__()
        self._values = form_values
        self._app_name = app_name
        self._schemes = pmui.RadioButtonGroup(
            options={"Both": "both", "Light": "light", "Dark": "dark"},
            value="both",
            button_style="contained",
            color="primary",
            size="small",
            margin=0,
        )
        self._html = pn.pane.HTML(
            "", sizing_mode="stretch_width", margin=0, stylesheets=[_PREVIEW_CSS]
        )
        where = Path(project.path).name if project.path else "the project file"
        self._note = pmui.Typography(
            f"Saved to {where} under theme. Pages opened after saving use it; "
            "values set in code win.",
            variant="caption",
            sx={"color": "text.secondary"},
            margin=(12, 0, 0, 0),
        )
        self._schemes.param.watch(lambda _event: self.refresh(), "value")
        self._layout = pmui.Paper(
            toolbar(
                pmui.Typography("Preview", variant="subtitle1", sx={"fontWeight": 500}, margin=0),
                pn.layout.HSpacer(),
                self._schemes,
                margin=(0, 0, 12, 0),
                styles={"flex-wrap": "nowrap"},
            ),
            self._html,
            self._note,
            variant="outlined",
            margin=(16, 0, 0, 0),
            sizing_mode="stretch_width",
            styles={"flex": "1 1 420px", "min-width": "0", "max-width": "520px"},
            sx={"p": 2, "bgcolor": SURFACE_CARD},
            css_classes=["flowdash-theme-preview"],
        )
        self.refresh()

    def refresh(self):
        """Draw the preview from the form's current values."""
        values = self._values()
        scheme = self._schemes.value
        self._html.object = preview_html(
            title=values.get("title") or self._app_name,
            primary=values.get("primary_color") or PRIMARY,
            font=_font_stack(values.get("font_family") or "Roboto"),
            radius=int(values.get("border_radius") or 0),
            schemes=["light", "dark"] if scheme == "both" else [scheme],
        )

    def __panel__(self):
        """Render the preview."""
        return self._layout


# ---------------------------------------------------------------------------
# The favicon
# ---------------------------------------------------------------------------

_FAVICON_TYPES = (".png", ".svg", ".ico", ".jpg", ".jpeg", ".gif", ".webp")


class FaviconTools(Viewer):
    """The favicon pages will show, with an upload and a "Generate from logo" action.

    Both write the file into the project directory and fill in the form's
    favicon field, which saving the form then records.
    """

    def __init__(self, form: SettingsForm):
        super().__init__()
        self._form = form
        self._directory = _project_directory(form.project)
        self._preview = pn.pane.HTML(
            "", margin=0, sizing_mode="stretch_width", css_classes=["flowdash-favicon-preview"]
        )
        self._upload = pmui.FileInput(
            label="Upload",
            accept=",".join(_FAVICON_TYPES),
            icon="upload_file",
            variant="outlined",
            size="small",
            margin=0,
        )
        self._generate = pmui.Button(
            label="Generate from logo",
            icon="auto_fix_high",
            variant="outlined",
            size="small",
            margin=0,
        )
        self._message = pmui.Typography("", variant="caption", visible=False, margin=0)
        self._upload.param.watch(self._on_upload, "value")
        self._generate.on_click(self._on_generate)
        for key in ("favicon", "logo"):
            form.widget(key).param.watch(lambda _event: self.refresh(), "value")
        form.param.watch(lambda _event: self.refresh(), "editable")
        self._layout = pn.Column(
            toolbar(
                self._preview,
                self._upload,
                self._generate,
                styles={"gap": "8px"},
            ),
            self._message,
            margin=(0, 0, 12, 0),
            sizing_mode="stretch_width",
            css_classes=["flowdash-favicon-tools"],
        )
        self.refresh()

    def _resolve(self, key: str) -> str | None:
        value = self._form.values.get(key)
        return resolve_image(value, self._directory) if value else None

    def refresh(self):
        """Show the favicon the form's values give and which actions are possible."""
        favicon = self._resolve("favicon")
        logo = self._resolve("logo")
        icons = page_icons(favicon, None, logo)
        if favicon and not given_icon(favicon):
            where = "The favicon above is missing or not an image, so it is not used."
        elif favicon:
            where = "The favicon above."
        elif icons.favicon:
            where = "Made from the logo when pages open."
        else:
            where = "None set: browsers show Panel's icon."
        src = image_uri(icons.favicon)
        image = (
            f'<img src="{html.escape(src)}" alt="Favicon" width="32" height="32" '
            'style="object-fit:contain;flex:none">'
            if src
            else ""
        )
        self._preview.object = (
            '<div style="display:flex;align-items:center;gap:12px;min-height:32px">'
            f'{image}<span style="font-size:var(--fd-text-md, 0.8125rem);opacity:.7">{html.escape(where)}</span></div>'
        )
        locked = not self._form.editable or "favicon" in self._form.locks
        self._upload.disabled = locked or self._directory is None
        self._generate.disabled = locked or self._directory is None or not logo

    def _say(self, message: str, error: bool = True):
        self._message.param.update(
            object=message,
            visible=bool(message),
            sx={"color": "error.main" if error else "text.secondary"},
        )

    def _on_upload(self, event):
        content, name = event.new, self._upload.filename or ""
        if not content or self._directory is None:
            return
        if isinstance(content, str):
            content = base64.b64decode(content.split(",", 1)[-1])
        suffix = Path(name).suffix.lower()
        if suffix not in _FAVICON_TYPES or not is_image(content, suffix):
            self._say(f"{name} is not an image; use one of {', '.join(_FAVICON_TYPES)}.")
            return
        target = f"favicon{suffix}"
        try:
            replaced = write_icon(self._directory / target, content)
        except OSError as exc:
            self._say(f"Could not write {target}: {exc}")
            return
        self._say(f"Replaced {target}." if replaced else "", error=False)
        self._form.widget("favicon").value = target

    def _on_generate(self, _event=None):
        logo = self._resolve("logo")
        if not logo or self._directory is None:
            return
        if "://" in logo:
            self._say(
                "A logo URL is linked as the favicon as it is; only a logo file can be made into one."
            )
            return
        try:
            written = write_favicon(logo, self._directory)
        except OSError as exc:
            self._say(f"Could not write the favicon: {exc}")
            return
        if written is None:
            self._say("Could not read the logo as an image.")
            return
        name, replaced = written
        self._say(f"Replaced {name}." if replaced else "", error=False)
        self._form.widget("favicon").value = name

    def __panel__(self):
        """Render the favicon and its actions."""
        return self._layout


# ---------------------------------------------------------------------------
# Settings views and registration
# ---------------------------------------------------------------------------


def general_settings(project: Project, editable: bool) -> SettingsForm:
    """Build the General section of the admin view."""
    return SettingsForm(project, "general", GENERAL_GROUPS, editable=editable, columns=2)


def theme_settings(project: Project, editable: bool) -> SettingsForm:
    """Build the Theme section of the admin view, with its live preview."""
    holder: dict[str, SettingsForm] = {}
    app = current_app()
    # Without a title in the file, the app is named by the server or its default_title.
    app_name = app._fallback_title() if app is not None else APP_TITLE
    preview = ThemePreview(
        lambda: holder["form"].values if "form" in holder else {}, project, app_name
    )
    form = SettingsForm(
        project,
        "theme",
        THEME_GROUPS,
        editable=editable,
        columns=1,
        aside=preview,
        below={"favicon": FaviconTools},
        placeholders={"title": app_name},
    )
    holder["form"] = form
    for key in ("primary_color", "font_family", "border_radius", "title"):
        form.widget(key).param.watch(lambda _event: preview.refresh(), "value")
    preview.refresh()
    return form


GENERAL = ProjectSection(
    "general",
    settings_loader(GENERAL_GROUPS),
    title="General",
    icon="tune",
    description=(
        "Behaviour and defaults for everyone using this app. Each dashboard's own "
        "settings still override the dashboard defaults."
    ),
    settings_view=general_settings,
    group="App",
    schema=settings_schema(GENERAL_GROUPS),
)

THEME = ProjectSection(
    "theme",
    settings_loader(THEME_GROUPS),
    title="Theme",
    icon="palette",
    description="Colours, type and branding for every page, in light and dark.",
    settings_view=theme_settings,
    group="App",
    schema=settings_schema(THEME_GROUPS),
)

#: The AI section, where admins set up the models.
AI_SECTION = "ai"

BUILTIN_SECTIONS = ("general", "users", "theme", AI_SECTION, "permissions", "mcp")

for _section in (GENERAL, THEME):
    register_section(_section)
