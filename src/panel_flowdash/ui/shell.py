"""The app shell: top bar content (breadcrumb, search slot) and the navigation rail."""

from __future__ import annotations

import logging
import typing as t

import panel as pn

from panel_flowdash.admin.page import ADMIN_ROUTE
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.routing import COMPONENTS_ROUTE
from panel_flowdash.sidebar import SidebarAction, SidebarItem, SidebarSection
from panel_flowdash.ui.breadcrumb import Breadcrumb
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.compiled import CompiledJSComponent, stylesheet
from panel_flowdash.ui.dashboards import DASHBOARDS_SECTION_ID
from panel_flowdash.ui.navigation_progress import NAV_LIST_CLASS
from panel_flowdash.ui.reports import REPORTS_SECTION_ID
from panel_flowdash.ui.shell_routes import ShellRoutes, _crumbs, _is_external_url, _match_url
from panel_flowdash.ui.text import text_typography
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


# The usage ledger preference remembering whether a person keeps the rail shown.
RAIL_PREFERENCE = "rail"

# Whether pn.ui.Page can hide its rail (Page.rail_open, panel-material-ui#866); the
# rail toggle, its palette command and its remembered choice need it.
RAIL_TOGGLE = "rail_open" in pn.ui.Page.param

# Material UI's sm breakpoint, below which the page moves its rail into the
# sidebar drawer: the rail buttons show above it, the navigation list below it.
NARROW_BREAKPOINT = BREAKPOINTS["sm"]


class UrlOpener(CompiledJSComponent):
    """Opens external ``http(s)://`` URLs in a new browser tab."""

    def __init__(self, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)

    def open_url(self, url: str) -> None:
        """Ask the browser to open *url* in a new tab."""
        self._send_msg({"type": "open_url", "url": url})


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


class AppShell(ShellRoutes):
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
        super().__init__(app)

        self.breadcrumb = Breadcrumb()
        self.breadcrumb.on_navigate(self._navigate)
        # Filled by the command palette with its search field.
        self.search_slot = pn.Row(margin=0, align="center")
        # Filled with the dashboard bar's lead (info, health or save state) and
        # actions while a dashboard is shown; the breadcrumb is its title.
        self.dashboard_lead = pn.Row(margin=(0, 0, 0, 4), align="center", min_width=0)
        self.dashboard_actions = pn.Row(margin=0, align="center")

        self.rail = pn.ui.NavigationRail(
            items=[],
            stylesheets=[stylesheet("off-phone"), stylesheet("rail-align")],
            on_click=self._on_rail_click,
        )
        self._known_drawer_groups: set[str] = set()
        self._updating_nav_list = False
        self._nav_list = pn.ui.MenuList(
            items=[],
            dense=False,
            sizing_mode="stretch_width",
            stylesheets=[stylesheet("drawer-align")],
            # Marks its rows as destinations for the navigation progress.
            css_classes=[NAV_LIST_CLASS],
            on_click=self._on_nav_list_click,
        )
        self._nav_list.param.watch(self._on_nav_list_expanded, "expanded")
        self.nav_list = pn.Column(
            text_typography(app.title, variant="h6", margin=(8, 16, 8, 16)),
            self._nav_list,
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[stylesheet("phone-only")],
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
        self._set_route(path, search)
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
                "path": COMPONENTS_ROUTE,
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
                    "path": ADMIN_ROUTE,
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

    def _render_dashboard_slots(self):
        """Seat the dashboard bar's parts in the top bar while a dashboard is shown."""
        bar = self._app._editor._dashboard_bar
        chat = self._showing_dashboard() and self._on_kind(CHAT_KIND)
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
        self.dashboard_actions.css_classes = ["fd-view-tools"] if mode == "view" else []
        self._app._set_dashboard_header(mode)
        stretch = bool(self.breadcrumb.segments) and self.breadcrumb.visible and not showing
        if self.breadcrumb.stretch != stretch:
            self.breadcrumb.stretch = stretch
        if self._header_spacer.visible != (not stretch):
            self._header_spacer.visible = not stretch
