"""Match the shell's route and build its breadcrumb from the visible sections."""

from __future__ import annotations

import logging
import typing as t
from urllib.parse import parse_qsl, urlencode

import panel as pn

from panel_flowdash.admin.page import ADMIN_ROUTE
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.routing import (
    ACCESS_DENIED_ROUTE,
    ASSET_ROUTE_PREFIX,
    COMPONENTS_ROUTE,
    LAUNCHER_ROUTES,
    route_path,
    route_url,
)
from panel_flowdash.sidebar import (
    BreadcrumbSegment,
    SidebarContext,
    SidebarItem,
    SidebarSection,
)
from panel_flowdash.ui.chats import CHATS_ROUTE, CHATS_SECTION_ID, own_chats
from panel_flowdash.ui.dashboards import (
    DASHBOARD_ICON,
    DASHBOARDS_ROUTE,
    DASHBOARDS_SECTION_ID,
)
from panel_flowdash.ui.home import HOME_BROWSE, HOME_BROWSE_URL, home_view
from panel_flowdash.ui.reports import (
    REPORT_ICON,
    REPORTS_ROUTE,
    REPORTS_SECTION_ID,
    accessible_reports,
)

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger("panel_flowdash")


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


class ShellRoutes:
    """Route state shared by the rail, drawer and breadcrumb."""

    def __init__(self, app: FlowDashApp):
        self._app = app
        location = pn.state.location
        self._path = route_path(location)
        self._search = _normalize_search(location.search if location is not None else "")
        self._section_visible_cache: dict[str, bool] = {}
        self._section_paths_cache: dict[str, str | None] = {}
        self._section_items_cache: dict[str, list[SidebarItem]] = {}

    def _set_route(self, path: str, search: str | None = None):
        if "?" in path and search is None:
            self._path, self._search = _split_route(path)
        else:
            self._path = _normalize_pathname(path)
            if search is None:
                location = pn.state.location
                same_path = location is not None and route_path(location) == self._path
                self._search = _normalize_search(location.search or "") if same_path else ""
            else:
                self._search = _normalize_search(search)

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
        if path.startswith(ASSET_ROUTE_PREFIX) and self._on_kind(CHAT_KIND):
            return CHATS_SECTION_ID
        if path.startswith(ASSET_ROUTE_PREFIX) and self._on_kind(REPORT_KIND):
            return REPORTS_SECTION_ID
        if path.startswith(ASSET_ROUTE_PREFIX):
            return "dashboards" if self._section_by_id("dashboards") is not None else "home"
        if path in LAUNCHER_ROUTES:
            return "home"
        if path == COMPONENTS_ROUTE:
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

    def _page_entries(self) -> list:
        entries = self._app._accessible_page_entries().values()
        return sorted(entries, key=lambda e: (e.section, e.name))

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
        if path.startswith(ASSET_ROUTE_PREFIX):
            asset_id = path[len(ASSET_ROUTE_PREFIX) :]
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
        if path in LAUNCHER_ROUTES:
            if self._app.home_dashboard:
                return [Segment("Browse", HOME_BROWSE_URL, "space_dashboard")]
            return []
        if path == COMPONENTS_ROUTE:
            return [Segment("Components", path, "widgets", self._top_level_items("components"))]
        if path.rstrip("/") == ACCESS_DENIED_ROUTE:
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
        return path if _is_external_url(path) else route_url(path)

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
                COMPONENTS_ROUTE,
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
                    ADMIN_ROUTE,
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
        if self._path.startswith(ASSET_ROUTE_PREFIX):
            asset_id = self._path[len(ASSET_ROUTE_PREFIX) :]
            loaded = current is not None and current.asset_id == asset_id
        else:
            loaded = current is not None
            asset_id = current.asset_id if current is not None else ""
        if not loaded and asset_id and app._refused_asset == asset_id:
            return Segment("No access")
        kind = current.kind if loaded else None
        editing = loaded and app._editor.editable
        path = (
            f"{ASSET_ROUTE_PREFIX}{asset_id}" if self._path.startswith(ASSET_ROUTE_PREFIX) else "/"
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
                asset_path = f"{ASSET_ROUTE_PREFIX}{asset_id}" if asset_id else ""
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
                    f"{ASSET_ROUTE_PREFIX}{asset.asset_id}",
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
                    f"{ASSET_ROUTE_PREFIX}{rel.asset_id}",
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
            ADMIN_ROUTE,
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
                f"{ADMIN_ROUTE}/{name}",
                current=name == page.section,
                icon=icon,
                group=group,
            )
            for group, name, label, icon in page.nav_entries()
        ]
        path = f"{ADMIN_ROUTE}/{page.section}"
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

    def _on_kind(self, kind: str) -> bool:
        current = self._app._editor.shown_asset
        return (
            current is not None
            and current.kind == kind
            and self._path == (f"{ASSET_ROUTE_PREFIX}{current.asset_id}")
        )

    def _dashboard_title(self) -> str:
        current = self._app._editor.shown_asset
        prefix = ASSET_ROUTE_PREFIX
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

    def _showing_dashboard(self) -> bool:
        current = self._app._editor.shown_asset
        prefix = ASSET_ROUTE_PREFIX
        if current is None:
            return False
        if self._path.startswith(prefix):
            return self._path[len(prefix) :] == current.asset_id
        return self._path == "/"

    def _is_admin_route(self) -> bool:
        route = ADMIN_ROUTE
        return self._path == route or self._path.startswith(f"{route}/")
