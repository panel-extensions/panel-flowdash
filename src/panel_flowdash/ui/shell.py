"""The app shell: top bar content (breadcrumb, search slot) and the navigation rail."""

from __future__ import annotations

import logging
import typing as t
from urllib.parse import parse_qsl, urlencode

import panel as pn
import panel_material_ui as pmui
from panel.custom import JSComponent

# The app module imports this one; its route constants are only read at runtime.
from panel_flowdash import app as app_module
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.sidebar import (
    BreadcrumbSegment,
    SidebarAction,
    SidebarContext,
    SidebarItem,
    SidebarSection,
)
from panel_flowdash.ui.breadcrumb import Breadcrumb
from panel_flowdash.ui.chats import CHATS_ROUTE, CHATS_SECTION_ID, own_chats
from panel_flowdash.ui.compiled import prefixed
from panel_flowdash.ui.dashboards import (
    DASHBOARD_ICON,
    DASHBOARDS_ROUTE,
    DASHBOARDS_SECTION_ID,
)
from panel_flowdash.ui.home import HOME_BROWSE, HOME_BROWSE_URL, home_view
from panel_flowdash.ui.navigation_progress import NAV_LIST_CLASS
from panel_flowdash.ui.reports import (
    REPORT_ICON,
    REPORTS_ROUTE,
    REPORTS_SECTION_ID,
    accessible_reports,
)
from panel_flowdash.ui.tokens import BAR_CONTAINER_STYLE, BREAKPOINTS, below

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger("panel_flowdash")

DOCS_URL = "https://panel-extensions.github.io/panel-flowdash/"

# The rail's sections and the keys of the destinations they group, in order.
_RAIL_SECTIONS = (
    ("Assets", (DASHBOARDS_SECTION_ID, CHATS_SECTION_ID, REPORTS_SECTION_ID)),
    ("Data", ("data", "components")),
)


def _is_external_url(url: str) -> bool:
    return url.startswith(("http://", "https://"))


def _normalize_pathname(path: str) -> str:
    stripped = path.strip("/")
    return f"/{stripped}" if stripped else "/"


def _normalize_search(search: str) -> str:
    raw = search.lstrip("?")
    if not raw:
        return ""
    pairs = sorted(parse_qsl(raw, keep_blank_values=True))
    return f"?{urlencode(pairs)}" if pairs else ""


def _split_route(url: str) -> tuple[str, str]:
    raw_path, sep, raw_query = url.partition("?")
    return _normalize_pathname(raw_path), _normalize_search(raw_query) if sep else ""


def _match_url(
    candidates: t.Iterable[tuple[str, t.Any]],
    current_path: str,
    current_search: str,
) -> t.Any:
    """Match ``(url, payload)`` pairs against the current route.

    Matches exact ``(pathname, search)`` first, then falls back to a path-only
    match for candidates that declare no query string.
    """
    path_fallback = None
    for url, payload in candidates:
        if _is_external_url(url):
            continue
        cand_path, cand_search = _split_route(url)
        if cand_path != current_path:
            continue
        if cand_search == current_search:
            return payload
        if not cand_search and path_fallback is None:
            path_fallback = payload
    return path_fallback


# Align iconless menu entries with entries that carry an icon (such as "+ New").
_RAIL_MENU_ALIGN_CSS = """
.MuiMenu-list:has(.MuiIcon-root, .MuiSvgIcon-root) .MuiMenuItem-root:not(:has(.MuiIcon-root, .MuiSvgIcon-root))::before {
  content: "";
  display: inline-block;
  width: 1em;
  font-size: 1.5rem;
  padding-right: 1.5em;
  box-sizing: border-box;
  flex-shrink: 0;
}
"""

# Align iconless drawer entries inside an expanded section with entries that carry an icon.
_DRAWER_ALIGN_CSS = """
.MuiCollapse-root .MuiList-root:has(.MuiListItemIcon-root) .MuiListItemButton-root:not(:has(.MuiListItemIcon-root)) .MuiListItemText-root {
  padding-left: 32px;
}
"""


# The usage ledger preference remembering whether a person keeps the rail shown.
RAIL_PREFERENCE = "rail"

# Whether pmui.Page can hide its rail (Page.rail_open, panel-material-ui#866); the
# rail toggle, its palette command and its remembered choice need it.
RAIL_TOGGLE = "rail_open" in pmui.Page.param

# Material UI's sm breakpoint, below which the page moves its rail into the
# sidebar drawer: the rail buttons show above it, the navigation list below it.
NARROW_BREAKPOINT = BREAKPOINTS["sm"]


class UrlOpener(JSComponent):
    """Opens external ``http(s)://`` URLs in a new browser tab."""

    _esm = """
    export function render({ model }) {
      const onMsg = (msg) => {
        if (msg && msg.type === "open_url" && typeof msg.url === "string") {
          window.open(msg.url, "_blank", "noopener,noreferrer")
        }
      }
      model.on("msg:custom", onMsg)
      model.on("remove", () => model.off("msg:custom", onMsg))
    }
    """

    def __init__(self, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)

    def open_url(self, url: str) -> None:
        """Ask the browser to open *url* in a new tab."""
        self._send_msg({"type": "open_url", "url": url})


_HIDE_WHEN_NARROW = (
    f"@media (max-width: {NARROW_BREAKPOINT - 0.05}px) {{ :host {{ display: none !important; }} }}"
)
_HIDE_WHEN_WIDE = (
    f"@media (min-width: {NARROW_BREAKPOINT}px) {{ :host {{ display: none !important; }} }}"
)

HEADER_SX = {
    # The items in the top bar adapt to its width, which is the window's.
    "& .header": dict(BAR_CONTAINER_STYLE),
    # The top bar is one 56px row; the page's spacers below it follow suit.
    "& .MuiToolbar-root": {"minHeight": "56px"},
    # Its height with the busy indicator under the row and its bottom border, for
    # what is laid out below it, e.g. the inspect sheet.
    "--fd-header-height": "61px",
    "& .header .MuiToolbar-root": {"gap": "4px"},
    # Centred in the bar, the 20 px name's baseline sits about 2 px below the
    # 14 px breadcrumb's. The name rises 1 px here and the trail drops 1 px
    # (breadcrumb._BREADCRUMB_SX), so they share a baseline while both stay
    # within a pixel of the bar's centre line, which the buttons sit on.
    "& .header .site": {"fontSize": "1.25rem", "fontWeight": 600, "paddingBottom": "2px"},
    # The header items may get narrower than their content, so the breadcrumb
    # can truncate.
    "& .header .MuiToolbar-root > .MuiBox-root": {"minWidth": 0},
    # The brand keeps its width and some room before the trail, also where the
    # name is hidden and the trail starts over the rail.
    "& .header .MuiToolbar-root > .MuiBox-root:has(.site)": {
        "flexShrink": 0,
        "marginRight": "8px",
    },
    f"@media (max-width: {NARROW_BREAKPOINT - 0.05}px)": {"& .header .site": {"display": "none"}},
}

# On a dashboard the top bar also holds the dashboard's actions, so the brand
# gives way to them on screens narrower than this, in view and edit mode alike:
# the view actions keep their labels from lg, the edit actions from xl.
_BRAND_BREAKPOINT = "xl"

DASHBOARD_HEADER_SX = {
    f"@media {below(_BRAND_BREAKPOINT)}": {"& .header .site": {"display": "none"}},
    # On a phone the logo gives way too, and the menu button keeps only the
    # toolbar's gap after it, so the dashboard's title shows its first words.
    f"@media {below('sm')}": {
        "& .header .MuiToolbar-root > .MuiBox-root:has(.logo, .site)": {"display": "none"},
        "& .header .MuiToolbar-root > .MuiIconButton-edgeStart": {"marginRight": 0},
    },
}
DASHBOARD_EDIT_HEADER_SX = DASHBOARD_HEADER_SX

# On a phone a page with a trail shows it as `< current`: the logo
# gives way to the back arrow, which goes up, and Home is the drawer's first item.
TRAIL_HEADER_SX = {
    f"@media {below('sm')}": {
        "& .header .MuiToolbar-root > .MuiBox-root:has(.logo, .site)": {"display": "none"},
        "& .header .MuiToolbar-root > .MuiIconButton-edgeStart": {"marginRight": 0},
    },
}


class Crumb(t.NamedTuple):
    """One breadcrumb: a label and the path it links to (None for the current page)."""

    label: str
    path: str | None = None


class Segment(t.NamedTuple):
    """One place in the trail: its label, the route it opens, its icon and its menu.

    ``items`` are the menu's rows as the breadcrumb takes them, with the
    current one marked, or None for a segment without a menu.
    """

    label: str
    path: str | None = None
    icon: str | None = None
    items: list[dict] | None = None


def _crumbs(segments: t.Sequence[Segment]) -> list[Crumb]:
    return [
        Crumb(seg.label, None if i == len(segments) - 1 else seg.path)
        for i, seg in enumerate(segments)
    ]


class AppShell:
    """The chrome around a FlowDashApp page in the ``rail`` navigation variant.

    It provides the top bar content placed in the page header (the
    breadcrumb, whose segments navigate and switch between siblings, and
    :attr:`search_slot`) and the navigation
    placed in the page's rail (:attr:`rail_content`): the rail buttons, and on
    narrow screens, where the page moves its rail into the sidebar drawer, a
    navigation list. The menu, theme and contextbar toggles are the page's own.

    Call :meth:`sync` with the route after every navigation and
    :meth:`refresh` when the dashboards or pages the user can see change.
    """

    def __init__(self, app: FlowDashApp):
        self._app = app
        location = pn.state.location
        self._path = _normalize_pathname(location.pathname if location is not None else "")
        self._search = _normalize_search(location.search if location is not None else "")

        self.breadcrumb = Breadcrumb()
        self.breadcrumb.on_navigate(self._navigate)
        # Filled by the command palette with its search field.
        self.search_slot = pn.Row(margin=0, align="center")
        # Filled with the dashboard bar's lead (info, health or save state) and
        # actions while a dashboard is shown; the breadcrumb is its title.
        self.dashboard_lead = pn.Row(margin=(0, 0, 0, 4), align="center", min_width=0)
        self.dashboard_actions = pn.Row(margin=0, align="center")

        self.rail = pmui.NavigationRail(
            items=[],
            stylesheets=[_HIDE_WHEN_NARROW, _RAIL_MENU_ALIGN_CSS],
            on_click=self._on_rail_click,
        )
        self._section_visible_cache: dict[str, bool] = {}
        self._section_paths_cache: dict[str, str | None] = {}
        self._section_items_cache: dict[str, list[SidebarItem]] = {}
        self._known_drawer_groups: set[str] = set()
        self._updating_nav_list = False
        self._nav_list = pmui.MenuList(
            items=[],
            dense=False,
            sizing_mode="stretch_width",
            stylesheets=[_DRAWER_ALIGN_CSS],
            # Marks its rows as destinations for the navigation progress.
            css_classes=[NAV_LIST_CLASS],
            on_click=self._on_nav_list_click,
        )
        self._nav_list.param.watch(self._on_nav_list_expanded, "expanded")
        self.nav_list = pn.Column(
            pmui.Typography(app.title, variant="h6", margin=(8, 16, 8, 16)),
            self._nav_list,
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_HIDE_WHEN_WIDE],
        )
        self._url_opener = UrlOpener()
        app._editor._dashboard_bar.param.watch(lambda _event: self._render_breadcrumb(), "layout")
        app._editor.param.watch(
            lambda *_events: self._render_breadcrumb(), ["editable", "fullscreen"]
        )
        self._header_spacer = pn.layout.HSpacer()
        self._header = [
            self.breadcrumb.widget,
            self.dashboard_lead,
            self._header_spacer,
            self.dashboard_actions,
            self.search_slot,
        ]
        self.refresh()

    # ------------------------------------------------------------------
    # Placement
    # ------------------------------------------------------------------

    @property
    def header(self) -> list:
        """Items for the page header, left to right."""
        return self._header

    @property
    def narrow(self) -> bool:
        """Whether the viewport is below the sm breakpoint (rail in drawer)."""
        page = getattr(self._app, "_page", None)
        return page is not None and page.breakpoint == "xs"

    def open_url(self, url: str) -> None:
        """Ask the browser to open *url* in a new tab."""
        self._url_opener.open_url(url)

    @property
    def rail_content(self) -> list:
        """Items for the page rail: the rail buttons and, for narrow screens, the list."""
        return [self.rail, self.nav_list, self._url_opener]

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def sync(self, path: str, search: str | None = None):
        """Point the breadcrumb and the active rail item at the route *path* (and optional *search*)."""
        if "?" in path and search is None:
            self._path, self._search = _split_route(path)
        else:
            self._path = _normalize_pathname(path)
            if search is None:
                location = pn.state.location
                same_path = (
                    location is not None
                    and _normalize_pathname(location.pathname or "") == self._path
                )
                self._search = _normalize_search(location.search or "") if same_path else ""
            else:
                self._search = _normalize_search(search)
        with pn.io.hold():
            self._mark_active()
            self._render_breadcrumb()

    def refresh(self, section_id: str | None = None):
        """Rebuild the rail and switcher after sections, dashboards or pages changed."""
        with pn.io.hold():
            self._refresh_section_cache(section_id)
            self._render_rail()
            self._mark_active()
            self._render_breadcrumb()

    # ------------------------------------------------------------------
    # Navigation rail
    # ------------------------------------------------------------------

    def _section_by_id(self, section_id: str) -> SidebarSection | None:
        return next((s for s in self._app.sections if s.id == section_id), None)

    def _eval_section_visible(self, section: SidebarSection, ctx: SidebarContext) -> bool:
        if section.visible is None:
            return True
        try:
            return bool(section.visible(ctx))
        except Exception:
            logger.exception(
                "SidebarSection %r visible predicate failed; hiding section", section.id
            )
            return False

    def _eval_section_path(self, section: SidebarSection, ctx: SidebarContext) -> str | None:
        if section.path is None:
            if section.route and section.items is None and section.new_action is None:
                return f"/{section.route}"
            return None
        if callable(section.path):
            try:
                resolved = section.path(ctx)
            except Exception:
                logger.exception("SidebarSection %r path callable failed", section.id)
                return None
        else:
            resolved = section.path
        if resolved is None:
            return None
        if not isinstance(resolved, str):
            logger.warning(
                "Ignoring invalid path %r from SidebarSection %r: expected str or None",
                resolved,
                section.id,
            )
            return None
        return resolved.strip() or None

    def _fetch_section_items(
        self, section: SidebarSection, ctx: SidebarContext | None = None
    ) -> list[SidebarItem]:
        if section.items is None:
            return []
        if ctx is None:
            ctx = self._app._sidebar_context(section)
        try:
            raw = section.items(ctx) or ()
        except Exception:
            logger.exception("SidebarSection %r items callable failed", section.id)
            return []
        items: list[SidebarItem] = []
        for item in raw:
            if not isinstance(item, SidebarItem):
                logger.warning(
                    "Skipping invalid item %r from SidebarSection %r: expected SidebarItem",
                    item,
                    section.id,
                )
                continue
            items.append(item)
        return items

    def _refresh_section_cache(self, section_id: str | None = None):
        valid_ids = {s.id for s in self._app.sections}
        for cache in (
            self._section_visible_cache,
            self._section_paths_cache,
            self._section_items_cache,
        ):
            for key in list(cache):
                if key not in valid_ids:
                    del cache[key]
        for section in self._app.sections:
            if section_id is not None and section.id != section_id:
                continue
            ctx = self._app._sidebar_context(section)
            visible = self._eval_section_visible(section, ctx)
            self._section_visible_cache[section.id] = visible
            if not visible:
                self._section_paths_cache[section.id] = None
                self._section_items_cache[section.id] = []
                continue
            resolved_path = self._eval_section_path(section, ctx)
            self._section_paths_cache[section.id] = resolved_path
            if resolved_path is None and section.items is not None:
                self._section_items_cache[section.id] = self._fetch_section_items(section, ctx)
            else:
                self._section_items_cache[section.id] = []

    def _visible_sections(self) -> list[SidebarSection]:
        return [s for s in self._app.sections if self._section_visible_cache.get(s.id, False)]

    def _section_landing_path(self, section: SidebarSection) -> str | None:
        section_path = self._section_paths_cache.get(section.id)
        if section_path is not None and not _is_external_url(section_path):
            return section_path
        if section.route:
            return f"/{section.route}"
        return None

    def _match_visible_section(self) -> tuple[SidebarSection | None, SidebarItem | None]:
        """Match the current route against all visible sections.

        Exact ``(pathname, search)`` matches across all visible sections beat any
        path-only fallback, matching ``_nav_list_active``.
        """
        visible = self._visible_sections()
        candidates: list[tuple[str, tuple[SidebarSection, SidebarItem | None]]] = [
            (item.url, (section, item))
            for section in visible
            for item in self._section_items_cache.get(section.id, ())
        ]
        for section in visible:
            if section.new_action is not None and isinstance(section.new_action.action, str):
                candidates.append((section.new_action.action, (section, None)))
        for section in visible:
            section_path = self._section_paths_cache.get(section.id)
            if section_path is not None and not _is_external_url(section_path):
                sp, _ = _split_route(section_path)
                if sp != "/":
                    candidates.append((section_path, (section, None)))
        matched = _match_url(candidates, self._path, self._search)
        if matched is not None:
            return matched

        best_prefix: tuple[int, SidebarSection] | None = None
        for section in visible:
            prefixes: list[str] = []
            if section.route:
                prefixes.append(f"/{section.route}")
            section_path = self._section_paths_cache.get(section.id)
            if section_path is not None and not _is_external_url(section_path):
                sp, _ = _split_route(section_path)
                if sp != "/":
                    prefixes.append(sp)
            for prefix in prefixes:
                if self._path == prefix or self._path.startswith(f"{prefix}/"):
                    if best_prefix is None or len(prefix) > best_prefix[0]:
                        best_prefix = (len(prefix), section)
        if best_prefix is not None:
            return best_prefix[1], None
        return None, None

    def _active(self) -> str:
        path = self._path
        if path.startswith(app_module.ASSET_ROUTE_PREFIX) and self._on_chat():
            return CHATS_SECTION_ID
        if path.startswith(app_module.ASSET_ROUTE_PREFIX) and self._on_report():
            return REPORTS_SECTION_ID
        if path.startswith(app_module.ASSET_ROUTE_PREFIX):
            return "dashboards" if self._section_by_id("dashboards") is not None else "home"
        if path in app_module.LAUNCHER_ROUTES:
            return "home"
        if path == app_module.COMPONENTS_ROUTE:
            return "components"
        if self._is_admin_route():
            return "admin"
        if path == "/":
            return "home"
        matched_section, _item = self._match_visible_section()
        if matched_section is not None:
            return matched_section.id
        if path.strip("/") in {e.page_path.strip("/") for e in self._page_entries()}:
            return "pages"
        return ""

    @staticmethod
    def _item_dict(item: SidebarItem) -> dict:
        entry: dict[str, t.Any] = {"label": item.title, "icon": item.icon}
        if _is_external_url(item.url):
            entry["href"] = item.url
        else:
            entry["path"] = item.url
        if item.subtitle:
            entry["secondary"] = item.subtitle
        return entry

    @staticmethod
    def _action_dict(section_id: str, action: SidebarAction) -> dict:
        entry: dict[str, t.Any] = {"label": action.label, "icon": action.icon}
        if isinstance(action.action, str):
            if _is_external_url(action.action):
                entry["href"] = action.action
            else:
                entry["path"] = action.action
        else:
            entry["section_action"] = section_id
        return entry

    def _section_rail_item(self, section: SidebarSection) -> dict:
        section_path = self._section_paths_cache.get(section.id)
        if section_path is not None:
            key = "href" if _is_external_url(section_path) else "path"
            return {
                "key": section.id,
                "label": section.label,
                "icon": section.icon,
                key: section_path,
            }
        section_items = self._section_items_cache.get(section.id, ())
        menu_items: list[dict | None] = [self._item_dict(item) for item in section_items]
        if section.new_action is not None:
            if menu_items:
                menu_items.append(None)
            menu_items.append(self._action_dict(section.id, section.new_action))
        return {
            "key": section.id,
            "label": section.label,
            "icon": section.icon,
            "items": menu_items,
        }

    def _run_section_action(self, section_id: str):
        section = next((s for s in self._visible_sections() if s.id == section_id), None)
        if section is None or section.new_action is None:
            return
        action = section.new_action.action
        if isinstance(action, str):
            self._navigate(action)
            return
        try:
            action(self._app._sidebar_context(section))
        except Exception:
            logger.exception("SidebarSection %r new_action failed", section.id)

    def _on_rail_click(self, item):
        if not isinstance(item, dict):
            return
        if "menu" in item:
            # The destination opens its menu: fetch the section's items as it opens.
            if self._section_by_id(item["key"]) is not None:
                self.refresh(item["key"])
            return
        self._on_menu_item(item)
        # The rail selects the clicked item before on_click runs; restore the
        # route's destination if the navigation was held back (e.g. Keep editing).
        self._mark_active()

    def _on_drawer_open(self, event):
        if event.new and self.narrow:
            self.refresh()

    def _on_nav_list_expanded(self, event):
        if self._updating_nav_list:
            return
        old = {tuple(p) if isinstance(p, (list, tuple)) else (p,) for p in (event.old or ())}
        new = {tuple(p) if isinstance(p, (list, tuple)) else (p,) for p in (event.new or ())}
        for path in new - old:
            if len(path) == 1 and 0 <= path[0] < len(self._nav_list.items):
                item = self._nav_list.items[path[0]]
                key = item.get("key") if isinstance(item, dict) else None
                if isinstance(key, str) and self._section_by_id(key) is not None:
                    self.refresh(key)

    def _page_entries(self) -> list:
        entries = self._app._accessible_page_entries().values()
        return sorted(entries, key=lambda e: (e.section, e.name))

    def _page_items(self) -> list[dict]:
        items: list = []
        section = None
        for entry in self._page_entries():
            if section is not None and entry.section != section:
                items.append(None)
            section = entry.section
            items.append(
                {
                    "label": entry.title,
                    "icon": self._app._section_icon(entry.section),
                    "path": entry.page_path,
                }
            )
        return items

    def rail_items(self) -> list[dict]:
        """Return the rail destinations: a ``path`` to open, ``items`` for a menu or an ``href``."""
        items: list[dict] = [{"key": "home", "label": "Home", "icon": "home", "path": "/"}]
        for section in self._visible_sections():
            items.append(self._section_rail_item(section))
        items.append(
            {
                "key": "components",
                "label": "Components",
                "icon": "widgets",
                "path": app_module.COMPONENTS_ROUTE,
            }
        )
        pages = self._page_items()
        if pages:
            items.append({"key": "pages", "label": "Pages", "icon": "article", "items": pages})
        if self._app._is_admin:
            items.append(
                {
                    "key": "admin",
                    "label": "Admin",
                    "icon": "admin_panel_settings",
                    "path": app_module.ADMIN_ROUTE,
                }
            )
        items.append({"key": "help", "label": "Help", "icon": "help_outline", "href": DOCS_URL})
        return items

    def _expanded_drawer_keys(self) -> set[str]:
        keys: set[str] = set()
        for path in self._nav_list.expanded or ():
            idx = path[0] if isinstance(path, (list, tuple)) and path else path
            if isinstance(idx, int) and 0 <= idx < len(self._nav_list.items):
                item = self._nav_list.items[idx]
                if isinstance(item, dict) and isinstance(item.get("key"), str):
                    keys.add(item["key"])
        return keys

    def _render_rail(self):
        items = self.rail_items()
        drawer_items = self._drawer_items(items)
        prev_expanded = self._expanded_drawer_keys()
        new_expanded: list[tuple[int, ...]] = []
        current_groups: set[str] = set()
        for i, item in enumerate(drawer_items):
            if "items" not in item:
                continue
            key = item["key"]
            current_groups.add(key)
            if key not in self._known_drawer_groups or key in prev_expanded:
                new_expanded.append((i,))
        self._known_drawer_groups = current_groups
        self._updating_nav_list = True
        try:
            self._nav_list.items = drawer_items
            # Set expanded after items: TreeLikeBase._update_expanded remaps expanded on items change.
            self._nav_list.expanded = new_expanded
        finally:
            self._updating_nav_list = False
        rail_items = self._navigation_rail_items(items)
        if rail_items != self.rail.items:
            self.rail.items = rail_items

    def _navigation_rail_items(self, rail_items: list[dict]) -> list[dict | None]:
        """Return the rail destinations as NavigationRail items.

        Home comes first, followed by destinations outside the rail's sections
        (e.g. a host app's own sections and Pages), then the Assets and Data
        sections, and admin and help at the bottom.
        """
        bottom = {"admin", "help"}
        grouped = {key for _, keys in _RAIL_SECTIONS for key in keys}
        entries = [self._rail_entry(item) for item in rail_items]
        items: list[dict | None] = [e for e in entries if e["key"] not in grouped | bottom]
        for label, keys in _RAIL_SECTIONS:
            members = [e for e in entries if e["key"] in keys]
            if members:
                items.append({"key": f"section-{label.lower()}", "label": label, "items": members})
        items.append(None)
        items.extend(e for e in entries if e["key"] in bottom)
        return items

    @classmethod
    def _rail_entry(cls, item: dict) -> dict:
        entry = dict(item)
        if "items" in entry:
            entry["menu"] = [None if i is None else cls._rail_entry(i) for i in entry.pop("items")]
        if "href" in entry:
            entry.update(target="_blank", selectable=False)
        elif "section_action" in entry:
            entry["selectable"] = False
        return entry

    def _rail_index(self, key: str) -> int | tuple[int, int] | None:
        """Return the NavigationRail index of a destination, a path if it is in a section."""
        for i, item in enumerate(self.rail.items):
            if item is None:
                continue
            if item.get("key") == key:
                return i
            for j, child in enumerate(item.get("items", [])):
                if child is not None and child.get("key") == key:
                    return (i, j)
        return None

    def _nav_list_active(self, active: str) -> tuple[int, ...] | None:
        candidates: list[tuple[str, tuple[int, ...]]] = []
        for si, item in enumerate(self._nav_list.items):
            if not isinstance(item, dict):
                continue
            item_path = item.get("path")
            if isinstance(item_path, str):
                candidates.append((item_path, (si,)))
            for pi, child in enumerate(item.get("items", [])):
                if not isinstance(child, dict):
                    continue
                child_path = child.get("path")
                if isinstance(child_path, str):
                    candidates.append((child_path, (si, pi)))
        matched = _match_url(candidates, self._path, self._search)
        if matched is not None:
            return matched
        if active:
            for si, item in enumerate(self._nav_list.items):
                if (
                    isinstance(item, dict)
                    and item.get("key") == active
                    and item.get("selectable", True)
                ):
                    return (si,)
        return None

    def _mark_active(self):
        active = self._active()
        rail_active = self._rail_index(active)
        if self.rail.active != rail_active:
            self.rail.active = rail_active
        nav_active = self._nav_list_active(active)
        if self._nav_list.active != nav_active:
            self._nav_list.active = nav_active
        self._publish_idle_paths(rail_active, nav_active)

    def _publish_idle_paths(self, rail_active, nav_active):
        """Tell the browser which selected destinations a click leaves where it is."""
        progress = getattr(self._app, "_navigation_progress", None)
        if progress is None:
            return
        paths: list[str] = []
        for items, active in ((self.rail.items, rail_active), (self._nav_list.items, nav_active)):
            if active is None:
                continue
            index = (active,) if isinstance(active, int) else tuple(active)
            try:
                item = items[index[0]]
                if len(index) > 1:
                    item = item["items"][index[1]]
            except (IndexError, KeyError, TypeError):
                continue
            path = item.get("path") if isinstance(item, dict) else None
            if isinstance(path, str) and "?" not in path and path not in paths:
                paths.append(path)
        if progress.idle_paths != paths:
            progress.idle_paths = paths

    def _drawer_items(self, rail_items: list[dict]) -> list[dict]:
        """Return the rail as a list for the narrow-screen drawer, menus expanded inline."""
        items = []
        for item in rail_items:
            entry = {k: item[k] for k in ("key", "label", "icon", "path", "href") if k in item}
            if "items" in item:
                entry["items"] = [i for i in item["items"] if i is not None]
                entry["selectable"] = False
            items.append(entry)
        return items

    def _on_nav_list_click(self, item):
        if not isinstance(item, dict):
            return
        if "section_action" in item:
            self._app._page.sidebar_open = False
            self._run_section_action(item["section_action"])
            return
        if "path" not in item:
            return
        # On narrow screens the list sits in the page's temporary sidebar drawer.
        self._app._page.sidebar_open = False
        self._navigate(item["path"])

    def _on_menu_item(self, item):
        if not isinstance(item, dict):
            return
        if "section_action" in item:
            self._run_section_action(item["section_action"])
        elif "path" in item:
            self._navigate(item["path"])

    def _navigate(self, path: str):
        self._app._navigate_url(path)

    # ------------------------------------------------------------------
    # Breadcrumb
    # ------------------------------------------------------------------

    def crumbs(self) -> list[Crumb]:
        """Return the breadcrumb trail for the current route, the current page last."""
        return _crumbs(self.segments())

    def segments(self) -> list[Segment]:
        """Return the places the breadcrumb shows, starting at the asset kind or top-level page.

        Home has no trail (the logo and rail already go there); every other
        route starts at its top-level destination (Dashboards, Chats, Reports,
        Data, Components, Pages or Admin), whose menu switches between them.
        """
        path = self._path
        if path.startswith(app_module.ASSET_ROUTE_PREFIX):
            asset_id = path[len(app_module.ASSET_ROUTE_PREFIX) :]
            current = self._app._editor.shown_asset
            loaded = current is not None and current.asset_id == asset_id
            if not loaded and asset_id and self._app._refused_asset == asset_id:
                return [Segment("No access")]
            kind = current.kind if loaded else None
            return [self._asset_kind_segment(kind), self._asset_segment()]
        if path == "/":
            if self._app._current_dashboard is not None:
                current = self._app._editor.shown_asset
                kind = current.kind if current is not None else None
                return [self._asset_kind_segment(kind), self._asset_segment()]
            if self._app.home_dashboard and home_view(self._search) == HOME_BROWSE:
                return [Segment("Browse", HOME_BROWSE_URL, "space_dashboard")]
            return []
        if path in app_module.LAUNCHER_ROUTES:
            if self._app.home_dashboard:
                return [Segment("Browse", HOME_BROWSE_URL, "space_dashboard")]
            return []
        if path == app_module.COMPONENTS_ROUTE:
            return [Segment("Components", path, "widgets", self._top_level_items("components"))]
        if path.rstrip("/") == app_module.ACCESS_DENIED_ROUTE:
            return [Segment("No access")]
        if self._is_admin_route():
            return self._admin_segments() if self._app._is_admin else [Segment("No access")]
        sidebar_section, item = self._match_visible_section()
        if sidebar_section is not None:
            return self._section_segments(sidebar_section, item)
        for entry in self._page_entries():
            if path.strip("/") == entry.page_path.strip("/"):
                return [
                    Segment("Pages", None, "article", self._top_level_items("pages")),
                    self._page_segment(entry),
                ]
        return [Segment("Page not found")]

    def _href(self, path: str) -> str:
        """Return *path* as a link the browser can open in a new tab, under the server's prefix."""
        return path if _is_external_url(path) else prefixed(path)

    def _top_level_items(self, current_key: str | None) -> list[dict] | None:
        """Return the top-level destinations for the first segment's menu, in rail order."""
        items: list[dict] = []
        for section in self._visible_sections():
            is_current = section.id == current_key
            path = self._section_landing_path(section)
            if path is None and not is_current:
                path = next(
                    (
                        item.url
                        for item in self._section_items_cache.get(section.id, ())
                        if not _is_external_url(item.url)
                    ),
                    None,
                )
            if path is None and not is_current:
                continue
            items.append(
                self._menu_item(
                    section.label,
                    path,
                    current=is_current,
                    icon=section.icon,
                )
            )
        items.append(
            self._menu_item(
                "Components",
                app_module.COMPONENTS_ROUTE,
                current=current_key == "components",
                icon="widgets",
            )
        )
        entries = self._page_entries()
        if entries:
            is_current = current_key == "pages"
            items.append(
                self._menu_item(
                    "Pages",
                    None if is_current else entries[0].page_path,
                    current=is_current,
                    icon="article",
                )
            )
        if self._app._is_admin:
            items.append(
                self._menu_item(
                    "Admin",
                    app_module.ADMIN_ROUTE,
                    current=current_key == "admin",
                    icon="admin_panel_settings",
                )
            )
        return items or None

    def _asset_kind_segment(self, kind: str | None) -> Segment:
        if kind == CHAT_KIND:
            return self._kind_segment(CHATS_SECTION_ID, "Chats", f"/{CHATS_ROUTE}", "forum")
        if kind == REPORT_KIND:
            return self._kind_segment(
                REPORTS_SECTION_ID, "Reports", f"/{REPORTS_ROUTE}", REPORT_ICON
            )
        return self._kind_segment(
            DASHBOARDS_SECTION_ID, "Dashboards", f"/{DASHBOARDS_ROUTE}", DASHBOARD_ICON
        )

    def _kind_segment(
        self,
        section_id: str,
        default_label: str,
        default_path: str,
        default_icon: str,
    ) -> Segment:
        section = self._section_by_id(section_id)
        if section is not None and self._section_visible_cache.get(section.id, False):
            label, path, icon = section.label, self._section_landing_path(section), section.icon
        else:
            label, path, icon = default_label, default_path, default_icon
        return Segment(label, path, icon, self._top_level_items(section_id))

    def _menu_item(
        self,
        label: str,
        path: str | None,
        *,
        current: bool,
        icon: str | None = None,
        meta: str | None = None,
        group: str | None = None,
    ) -> dict:
        return {
            "label": label,
            "path": path,
            "href": self._href(path) if path else None,
            "icon": icon,
            "meta": meta,
            "group": group,
            "current": current,
        }

    def _is_current(self, url: str) -> bool:
        return _match_url([(url, True)], self._path, self._search) is not None

    def _asset_segment(self) -> Segment:
        """Return the asset shown, with its kind's other assets, most recently edited first."""
        from panel_flowdash.ui.launcher import relative_time

        app = self._app
        current = app._editor.shown_asset
        if self._path.startswith(app_module.ASSET_ROUTE_PREFIX):
            asset_id = self._path[len(app_module.ASSET_ROUTE_PREFIX) :]
            loaded = current is not None and current.asset_id == asset_id
        else:
            loaded = current is not None
            asset_id = current.asset_id if current is not None else ""
        if not loaded and asset_id and app._refused_asset == asset_id:
            return Segment("No access")
        kind = current.kind if loaded else None
        editing = loaded and app._editor.editable
        path = (
            f"{app_module.ASSET_ROUTE_PREFIX}{asset_id}"
            if self._path.startswith(app_module.ASSET_ROUTE_PREFIX)
            else "/"
        )
        if kind == CHAT_KIND:
            icon = "forum"
            assets = own_chats(app) if app._kind_on(CHAT_KIND) else []
        elif kind == REPORT_KIND:
            icon = REPORT_ICON
            assets = accessible_reports(app) if app._kind_on(REPORT_KIND) else []
        else:
            section = self._section_by_id("dashboards")
            if section is not None and section.items is not None:
                asset_path = f"{app_module.ASSET_ROUTE_PREFIX}{asset_id}" if asset_id else ""
                items = []
                for item in self._fetch_section_items(section):
                    if _is_external_url(item.url):
                        continue
                    item_path, _ = _split_route(item.url)
                    is_current = bool(
                        (asset_path and item_path == asset_path) or self._is_current(item.url)
                    )
                    items.append(
                        self._menu_item(
                            item.title,
                            item.url,
                            current=is_current,
                            icon=item.icon,
                            meta="Editing" if is_current and editing else item.subtitle,
                        )
                    )
                return Segment(self._dashboard_title(), path, "dashboard", items or None)
            icon = "dashboard"
            assets = (
                app.store.list_accessible(app._identity, default_allow=app._default_allow())
                if app._kind_on(DASHBOARD_KIND)
                else []
            )
        # Timestamps, as a custom store may return naive times.
        ordered = sorted(
            assets,
            key=lambda a: a.updated_at.timestamp() if a.updated_at is not None else float("-inf"),
            reverse=True,
        )
        related = []
        if loaded and current is not None and kind in (DASHBOARD_KIND, REPORT_KIND):
            cached = app._editor._dashboard_bar.cached_related(current.asset_id)
            related = (
                list(cached)
                if cached is not None
                else app._related_assets(current, prefetched={kind: assets})
            )
        same_group = ("Reports" if kind == REPORT_KIND else "Dashboards") if related else None
        items = []
        for asset in ordered:
            is_current = asset.asset_id == asset_id
            meta = "Editing" if is_current and editing else relative_time(asset.updated_at)
            items.append(
                self._menu_item(
                    asset.title,
                    f"{app_module.ASSET_ROUTE_PREFIX}{asset.asset_id}",
                    current=is_current,
                    icon=icon,
                    meta=meta,
                    group=same_group,
                )
            )
        for rel in related:
            items.append(
                self._menu_item(
                    rel.label,
                    f"{app_module.ASSET_ROUTE_PREFIX}{rel.asset_id}",
                    current=False,
                    icon=rel.icon,
                    meta=rel.subtitle(kind or DASHBOARD_KIND),
                    group="Related",
                )
            )
        return Segment(self._dashboard_title(), path, icon, items)

    def _admin_segments(self) -> list[Segment]:
        page = self._app._admin_page
        section = page.sections.get(page.section) if page is not None else None
        admin = Segment(
            "Admin",
            app_module.ADMIN_ROUTE,
            "admin_panel_settings",
            self._top_level_items("admin"),
        )
        if section is None:
            items = [
                {**item, "path": None, "href": None} if item.get("current") else item
                for item in (admin.items or ())
            ]
            return [admin._replace(path=None, items=items or None)]
        items = [
            self._menu_item(
                label,
                f"{app_module.ADMIN_ROUTE}/{name}",
                current=name == page.section,
                icon=icon,
                group=group,
            )
            for group, name, label, icon in page.nav_entries()
        ]
        path = f"{app_module.ADMIN_ROUTE}/{page.section}"
        return [admin, Segment(section.label, path, section.icon or "settings", items)]

    def _page_segment(self, entry) -> Segment:
        items = [
            self._menu_item(
                other.title,
                other.page_path,
                current=other.page_path.strip("/") == entry.page_path.strip("/"),
                icon=self._app._section_icon(other.section),
                group=other.section.replace("_", " "),
            )
            for other in self._page_entries()
        ]
        return Segment(entry.title, entry.page_path, self._app._section_icon(entry.section), items)

    def _section_segments(
        self, section: SidebarSection, item: SidebarItem | None
    ) -> list[Segment]:
        landing = self._section_landing_path(section)
        head = Segment(section.label, landing, section.icon, self._top_level_items(section.id))
        if section.crumbs is not None and section.route:
            route = f"/{section.route}"
            if self._path == route or self._path.startswith(f"{route}/"):
                subpath = self._path[len(route) :].strip("/")
                hooked = self._hooked_segments(section, subpath)
                if hooked is not None:
                    return [head, *hooked] if hooked else [head]
        if item is not None:
            items = [
                self._menu_item(
                    other.title,
                    other.url,
                    current=self._is_current(other.url) and other.url == item.url,
                    icon=other.icon,
                    meta=other.subtitle,
                )
                for other in self._section_items_cache.get(section.id, ())
                if not _is_external_url(other.url)
            ]
            return [head, Segment(item.title, item.url, item.icon, items)]
        return [head]

    def _hooked_segments(self, section: SidebarSection, subpath: str) -> list[Segment] | None:
        """Return the segments a section's ``crumbs`` names for *subpath*, or None if it fails."""
        ctx = self._app._sidebar_context(section)
        try:
            raw = list(section.crumbs(ctx, subpath, self._search.lstrip("?")) or ())
        except Exception:
            logger.exception("SidebarSection %r crumbs callable failed", section.id)
            return None
        segments = []
        for seg in raw:
            if not isinstance(seg, BreadcrumbSegment):
                logger.warning(
                    "Skipping invalid segment %r from SidebarSection %r: expected BreadcrumbSegment",
                    seg,
                    section.id,
                )
                continue
            own = _split_route(seg.url) if seg.url else None
            items = [
                self._menu_item(
                    item.title,
                    item.url,
                    current=own is not None and _split_route(item.url) == own,
                    icon=item.icon,
                    meta=item.meta,
                    group=item.group,
                )
                for item in seg.items
                if not _is_external_url(item.url)
            ]
            segments.append(Segment(seg.label, seg.url, seg.icon, items or None))
        return segments

    def _on_chat(self) -> bool:
        """Whether the dashboard route shows a chat, which lives under Chats rather than Browse."""
        return self._on_kind(CHAT_KIND)

    def _on_report(self) -> bool:
        """Whether the dashboard route shows a standalone report, which lives under Reports."""
        return self._on_kind(REPORT_KIND)

    def _on_kind(self, kind: str) -> bool:
        current = self._app._editor.shown_asset
        return (
            current is not None
            and current.kind == kind
            and self._path == (f"{app_module.ASSET_ROUTE_PREFIX}{current.asset_id}")
        )

    def _dashboard_title(self) -> str:
        current = self._app._editor.shown_asset
        prefix = app_module.ASSET_ROUTE_PREFIX
        on_route = not self._path.startswith(prefix) or (
            current is not None and self._path[len(prefix) :] == current.asset_id
        )
        # Until the dashboard has loaded, the previous one's title would be wrong.
        return current.title if current is not None and on_route else "Dashboard"

    def _segment_dict(self, segment: Segment) -> dict:
        menu = {"items": segment.items} if segment.items else None
        return {
            "label": segment.label,
            "path": segment.path,
            "href": self._href(segment.path) if segment.path else None,
            "icon": segment.icon,
            "menu": menu,
        }

    def _render_breadcrumb(self):
        segments = self.segments()
        self._app._sync_document_title(_crumbs(segments))
        showing = self._showing_dashboard()
        editing = showing and self._app._editor.editable
        fullscreen = showing and self._app._editor.fullscreen
        trail = [self._segment_dict(seg) for seg in segments]
        with pn.io.hold():
            if self.breadcrumb.segments != trail:
                self.breadcrumb.segments = trail
            if self.breadcrumb.compact != editing:
                self.breadcrumb.compact = editing
            if self.breadcrumb.visible != (not fullscreen):
                self.breadcrumb.visible = not fullscreen
            self._app._set_header_trail(bool(segments))
        self._render_dashboard_slots()

    def _showing_dashboard(self) -> bool:
        current = self._app._editor.shown_asset
        prefix = app_module.ASSET_ROUTE_PREFIX
        if current is None:
            return False
        if self._path.startswith(prefix):
            return self._path[len(prefix) :] == current.asset_id
        return self._path == "/"

    def _render_dashboard_slots(self):
        """Seat the dashboard bar's parts in the top bar while a dashboard is shown."""
        bar = self._app._editor._dashboard_bar
        chat = self._showing_dashboard() and self._on_chat()
        # A chat is read, not edited: its own bar has its title and actions.
        showing = self._showing_dashboard() and bar.in_header and not chat
        lead, actions = ([bar.lead], [bar.actions]) if showing else ([], [])
        if list(self.dashboard_lead) != lead:
            self.dashboard_lead[:] = lead
        if list(self.dashboard_actions) != actions:
            self.dashboard_actions[:] = actions
        for palette in self.search_slot:
            if "compact" in palette.param:
                palette.compact = showing
        editing = self._app._editor.editable
        mode = ("edit" if editing else "view") if showing else ("chat" if chat else None)
        self._app._set_dashboard_header(mode)
        stretch = bool(self.breadcrumb.segments) and self.breadcrumb.visible and not showing
        if self.breadcrumb.stretch != stretch:
            self.breadcrumb.stretch = stretch
        if self._header_spacer.visible != (not stretch):
            self._header_spacer.visible = not stretch

    def _is_admin_route(self) -> bool:
        route = app_module.ADMIN_ROUTE
        return self._path == route or self._path.startswith(f"{route}/")
