"""The Assets section of the admin view: every dashboard and chat in the store, whoever owns it.

It works on the asset store, not the project file. Share, Change
owner, Prune history and Delete act on the selected assets after a
confirmation; each checks again that the caller is an admin before it
changes anything and is written to the admin log with who did it and when.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import io
import logging
import os
import typing as t
import zipfile
from functools import partial
from pathlib import Path

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.admin.access import admin_name
from panel_flowdash.admin.form import current_app, current_section
from panel_flowdash.admin.kit import caption, cell, clear_text, esc, heading, toolbar
from panel_flowdash.admin.permissions import _AVATAR_COLORS
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    REPORT_KIND,
    AssetModel,
    AssetStore,
)
from panel_flowdash.component_settings import TURNED_OFF, placement_refusal
from panel_flowdash.history import _size, compact
from panel_flowdash.lineage import Dependents
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.project_archive import strip_secrets
from panel_flowdash.routing_store import RoutingAssetStore
from panel_flowdash.ui.chips import chip as role_chip, style_chip
from panel_flowdash.ui.compiled import AssetSheet
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.lineage import show, what_breaks_markup, what_breaks_pane
from panel_flowdash.ui.multi_choice import ChipsMultiChoice
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

FILTERS = {
    "all": "All",
    "mine": "Mine",
    "private": "Private",
    "issues": "Has issues",
    "stale": "Not opened in 90 days",
}

#: The kinds the section's kind filter offers; "all" lists every kind.
KIND_FILTERS = {
    "all": "All kinds",
    DASHBOARD_KIND: "Dashboards",
    REPORT_KIND: "Reports",
    CHAT_KIND: "Chats",
}

STALE_DAYS = 90

PAGE_SIZE = 25

ASSET_COLUMNS = [
    {"key": "asset", "label": "Asset", "width": "2.4fr"},
    {"key": "owner", "label": "Owner", "width": "1.4fr", "kind": "person"},
    {"key": "edited", "label": "Last edited", "width": "1.3fr", "kind": "date"},
    {"key": "versions", "label": "Versions", "width": "0.9fr", "kind": "number", "align": "left"},
    {"key": "access", "label": "Access", "width": "1.2fr", "kind": "chip"},
    {"key": "health", "label": "Health", "width": "0.8fr", "kind": "status"},
    {"key": "menu", "label": "", "width": "40px", "kind": "actions"},
]


def _when(value: dt.datetime | None) -> str:
    if value is None:
        return "-"
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    seconds = (dt.datetime.now(dt.UTC) - value).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    if seconds < 2 * 86400:
        return "yesterday"
    if seconds < 7 * 86400:
        return f"{int(seconds // 86400)} days ago"
    return f"{value.day} {value:%b %Y}" if seconds > 300 * 86400 else f"{value.day} {value:%b}"


def _bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024**2:
        return f"{size / 1024:.0f} KB"
    return f"{size / 1024**2:.1f} MB"


def _parse_time(value: t.Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


@dataclasses.dataclass
class AssetRow:
    """What the Assets table shows for one asset."""

    model: AssetModel
    versions: int = 0
    history_bytes: int = 0
    edited_by: str | None = None
    last_opened: dt.datetime | None = None
    access: tuple[str, ...] = ()
    private: bool = False
    tiles: int = 0
    issues: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.model.asset_id


def history_stats(records: t.Sequence[dict[str, t.Any]]) -> tuple[int, int, str | None]:
    """Return a stored history's number of versions, their size and who made the latest."""
    published = [r for r in records if r.get("type") == "ARTIFACT_PUBLISHED"]
    if not published:
        return 0, 0, None
    last = published[-1]
    if last.get("actor") == "agent":
        by = "the assistant"
    else:
        by = last.get("user") or None
    return len(published), sum(map(_size, published)), by


class AssetsAdmin(Viewer):
    """The Assets section: the table, its filters, the bulk bar and their dialogs."""

    filter = param.Selector(default="all", objects=list(FILTERS))

    page = param.Integer(default=0, bounds=(0, None))

    kind = param.Selector(
        default=DASHBOARD_KIND,
        objects=list(KIND_FILTERS),
        doc="The kind of asset the table lists, or all of them.",
    )

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self.selection: set[str] = set()
        self._rows: list[AssetRow] = []
        self._alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._chips = {
            key: role_chip(label, "filter", css_classes=[f"filter-{key}"])
            for key, label in FILTERS.items()
        }
        for key, widget in self._chips.items():
            widget.on_click(partial(self._set_filter, key))
        self._store_note = caption("", styles={"white-space": "nowrap"})
        self._kind_select = pn.ui.Select.from_param(
            self.param.kind,
            label="Kind",
            options={label: key for key, label in KIND_FILTERS.items()},
            width=160,
            margin=0,
            css_classes=["kind-filter"],
        )
        chips = toolbar(
            *self._chips.values(),
            self._kind_select,
            pn.layout.HSpacer(),
            self._store_note,
            margin=(0, 0, 16, 0),
            styles={"gap": "8px"},
        )
        self._build_bulk_bar()
        self._table = DataTable(
            columns=ASSET_COLUMNS,
            label_key="title",
            selectable=True,
            searchable=True,
            search_placeholder="Search by title, owner or access",
            page_size=PAGE_SIZE,
            toolbar=self._bulk,
            empty="No assets match.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-assets"],
        )
        self._table.on_action(lambda asset_id, action: self.run(action, asset_id))
        self._table.param.watch(self._on_table_selection, "selection")
        self._table.param.watch(self._on_table_page, "page")
        self._log = cell("", stylesheets=[AssetSheet("admin-log")])
        self._build_dialog()
        self._layout = pn.Column(
            self._alert,
            chips,
            self._table,
            heading("Admin log", margin=(24, 0, 4, 0)),
            self._log,
            self._dialog,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-assets-section"],
        )
        self.refresh()

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def _store(self):
        return self._app.store if self._app is not None else None

    def _ledger(self):
        return self._app._usage_ledger() if self._app is not None else None

    def _default_allow(self) -> bool:
        return self._app._default_allow() if self._app is not None else True

    def _user_names(self) -> set[str]:
        if self._app is None:
            return set()
        return set(self._app._identity.user_names)

    def home_dashboard(self) -> str | None:
        """Return the id or title the app opens as its home page, if any."""
        if self._app is None:
            return None
        return self._app.home_dashboard or None

    def home_locked(self) -> str | None:
        """Return where the home page is set in code, if it is."""
        if self._app is None:
            return None
        return self._app._code_setting_source("home_dashboard")

    def _issues(self, model: AssetModel) -> tuple[int, tuple[str, ...]]:
        app = self._app
        nodes = model.nodes()
        if app is None:
            return len(nodes), ()
        editor = app._editor
        entries = editor._component_entries
        aliases = editor._component_aliases()
        settings = app._component_settings() or {}
        issues = []
        for item in nodes:
            cid = editor._resolve_component_id(item.component_id, aliases)
            entry = entries.get(cid)
            if entry is None:
                issues.append(f"{item.instance_id}: unknown component {cid}")
            elif entry.load_error is not None:
                issues.append(f"{item.instance_id}: {entry.title} failed to load")
            elif placement_refusal(settings, cid, None) == TURNED_OFF:
                issues.append(f"{item.instance_id}: {entry.title} is {TURNED_OFF}")
        return len(nodes), tuple(issues)

    def _access(self, model: AssetModel) -> tuple[tuple[str, ...], bool]:
        """Return who can view *model*, as chips, and whether only its owner can."""
        permission = model.permission
        names = tuple(sorted(permission.allow_groups)) + tuple(
            sorted(u for u in permission.allow_users if u != model.owner)
        )
        if names:
            return names, False
        if permission.allow_users or not self._default_allow():
            return ("Private",), True
        return ("Everyone",), False

    def load_rows(self) -> list[AssetRow]:
        """Read every asset of the chosen kind in the store with its history, access and health."""
        store = self._store()
        if store is None:
            return []
        try:
            models = store.all_assets(None if self.kind == "all" else self.kind)
        except Exception as exc:
            logger.exception("Could not list the dashboards")
            self._show_error(f"Could not list the assets: {error_text(exc)}")
            return []
        ledger = self._ledger()
        opened = ledger.dashboards() if ledger is not None else {}
        rows = []
        for model in models:
            try:
                records = store.load_history(model.asset_id)
            except Exception:
                records = []
            versions, size, by = history_stats(records)
            access, private = self._access(model)
            tiles, issues = self._issues(model)
            rows.append(
                AssetRow(
                    model=model,
                    versions=versions,
                    history_bytes=size,
                    edited_by=by,
                    last_opened=_parse_time((opened.get(model.asset_id) or {}).get("last_opened")),
                    access=access,
                    private=private,
                    tiles=tiles,
                    issues=issues,
                )
            )
        return rows

    def _passes(self, row: AssetRow, key: str) -> bool:
        if key == "mine":
            return row.model.owner in self._user_names()
        if key == "private":
            return row.private
        if key == "issues":
            return bool(row.issues)
        if key == "stale":
            seen = row.last_opened or row.model.updated_at
            if seen is None:
                return True
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=dt.UTC)
            return (dt.datetime.now(dt.UTC) - seen).days >= STALE_DAYS
        return True

    def counts(self) -> dict[str, int]:
        """Return how many assets each filter chip shows."""
        return {key: sum(self._passes(r, key) for r in self._rows) for key in FILTERS}

    def visible(self) -> list[AssetRow]:
        """Return the assets the filter chip passes."""
        return [r for r in self._rows if self._passes(r, self.filter)]

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    @param.depends("kind", watch=True)
    def _on_kind(self):
        self.page = 0
        self.refresh()

    def _set_filter(self, key: str, *_args):
        self.param.update(filter=key, page=0)

    @param.depends("filter", watch=True)
    def _redraw(self):
        self._render()

    @param.depends("page", watch=True)
    def _turn_page(self):
        self._table.page = self.page

    def refresh(self):
        """Read the store again and redraw everything."""
        self._rows = self.load_rows()
        known = {r.id for r in self._rows}
        self.selection &= known
        self._render()

    def _render(self):
        counts = self.counts()
        visible = self.visible()
        with pn.io.hold():
            for key, widget in self._chips.items():
                active = key == self.filter
                style_chip(
                    widget,
                    "filter",
                    selected=active,
                    label=f"{FILTERS[key]} {counts[key]}",
                )
            self._store_note.object = escape_markdown(self._store_text())
            self._table.param.update(
                object=[self.row_data(r) for r in visible],
                page=self.page,
                selection=sorted(self.selection),
            )
            self._sync_bulk()
            self._render_log()

    def _store_text(self) -> str:
        store = self._store()
        if store is None:
            return ""
        if isinstance(store, RoutingAssetStore):
            return f"Stores: {', '.join(store.stores)}"
        if isinstance(store, AssetStore):
            path = Path(store._db_path)
            try:
                size = f" · {_bytes(os.path.getsize(path))}"
            except OSError:
                size = ""
            return f"Store: {path.name} (SQLite){size}"
        folder = getattr(store, "path", None)
        if folder is not None:
            return f"Store: {Path(folder).name}/ (JSON files)"
        return f"Store: {type(store).__name__}"

    def row_data(self, row: AssetRow) -> dict[str, t.Any]:
        """Return what the table shows for *row*, as data."""
        model = row.model
        home = self.home_dashboard()
        if model.kind == CHAT_KIND:
            badge = {"label": "Chat", "tone": "outlined"}
        elif model.kind == REPORT_KIND:
            badge = {"label": "Report", "tone": "outlined"}
        elif home in (model.asset_id, model.title):
            badge = {"label": "Home", "tone": "primary"}
        else:
            badge = None
        badges = [badge] if badge else []
        store = self._store()
        if isinstance(store, RoutingAssetStore):
            badges.append({"label": f"Store: {store.store_name(row.id)}", "tone": "outlined"})
        description = (model.settings or {}).get("description") or ""
        owner = model.owner
        updated = model.updated_at
        if updated is not None and updated.tzinfo is None:
            updated = updated.replace(tzinfo=dt.UTC)
        if row.access == ("Everyone",):
            access = [{"label": "Everyone", "tone": "outlined"}]
        elif row.access == ("Private",):
            access = [{"label": "Private"}]
        else:
            access = [{"label": name, "tone": "outlined"} for name in row.access]
        ok = row.tiles - len(row.issues)
        return {
            "id": row.id,
            "title": model.title,
            "asset": {
                "text": model.title,
                "secondary": description,
                "badges": badges or None,
            },
            "owner": {
                "name": owner,
                "color": _AVATAR_COLORS[sum(map(ord, owner)) % len(_AVATAR_COLORS)],
            },
            "edited": {
                "value": updated.isoformat() if updated else None,
                "text": _when(model.updated_at),
                "secondary": f"by {row.edited_by}" if row.edited_by else None,
            },
            "versions": {
                "value": row.versions,
                "text": str(row.versions),
                "secondary": _bytes(row.history_bytes) if row.versions else "No history",
            },
            "access": access,
            "health": {
                "text": f"{ok}/{row.tiles}",
                "tone": "" if not row.issues else ("error" if ok == 0 else "warning"),
                "title": "; ".join(row.issues),
                "sort": ok - row.tiles,
            },
            "menu": self._menu_items(row),
        }

    def _menu_items(self, row: AssetRow) -> list[dict[str, t.Any]]:
        # A chat is private to its owner, so it is not opened, copied or made the home page.
        if row.model.kind == CHAT_KIND:
            return []
        items = [
            {"label": "Open", "icon": "open_in_new", "action": "open"},
            {"label": "Duplicate", "icon": "content_copy", "action": "duplicate"},
        ]
        if self._app is not None and getattr(self._app, "_agent_session", None) is not None:
            items.append({"label": "Browse history", "icon": "history", "action": "history"})
        items.append({"label": "Dashboard settings", "icon": "settings", "action": "settings"})
        locked = self.home_locked()
        items.append(
            {
                "label": "Make home page",
                "icon": "home",
                "action": "home",
                "disabled": bool(locked) or self.home_dashboard() == row.id,
            }
        )
        return items

    def _render_log(self):
        ledger = self._ledger()
        entries = ledger.admin_log()[-8:] if ledger is not None else []
        if not entries:
            self._log.object = (
                '<div class="k"><span class="muted small">No admin actions yet.</span></div>'
            )
            return
        lines = []
        for entry in reversed(entries):
            titles = ", ".join(
                d.get("title") or d.get("id", "") for d in entry.get("assets") or []
            )
            what = titles or entry.get("component", "")
            extra = f" to {entry['owner']}" if entry.get("owner") else ""
            lines.append(
                f"<li><b>{esc(entry.get('user', '?'))}</b> {esc(entry.get('action', ''))} "
                f"{esc(what)}{esc(extra)} · {esc(_when(_parse_time(entry.get('when'))))}</li>"
            )
        self._log.object = f'<div class="k"><ul>{"".join(lines)}</ul></div>'

    # ------------------------------------------------------------------
    # Selection and the bulk bar
    # ------------------------------------------------------------------

    def _build_bulk_bar(self):
        self._bulk_count = pn.ui.Typography(
            "", variant="body2", margin=0, sx={"color": "primary.text", "fontWeight": 500}
        )

        def button(label, icon, action, color="primary"):
            widget = pn.ui.Button(
                label=label, icon=icon, variant="text", size="small", color=color, margin=0
            )
            widget.on_click(lambda _event: self.ask(action))
            return widget

        clear = pn.ui.IconButton(
            icon="close", description="Clear selection", size="small", margin=0
        )
        clear.on_click(lambda _event: self.clear_selection())
        self._bulk = toolbar(
            self._bulk_count,
            button("Share", "share", "share"),
            button("Change owner", "manage_accounts", "owner"),
            button("Download YAML", "download", "download"),
            button("Prune history", "history", "prune"),
            button("Delete", "delete", "delete", color="error"),
            pn.layout.HSpacer(),
            clear,
            visible=False,
            styles={
                "padding": "8px 12px",
                "gap": "12px",
                "background": "rgba(var(--mui-palette-primary-mainChannel) / 0.08)",
                "border-bottom": "1px solid var(--mui-palette-divider)",
            },
            css_classes=["flowdash-admin-bulk"],
        )

    def _sync_bulk(self):
        count = len(self.selection)
        self._bulk.visible = bool(count)
        self._bulk_count.object = f"{count} selected"

    def select(self, asset_id: str, selected: bool = True):
        """Add *asset_id* to the selection, or take it out."""
        if selected:
            self.selection.add(asset_id)
        else:
            self.selection.discard(asset_id)
        self._sync_bulk()
        self._table.selection = sorted(self.selection)

    def _on_table_selection(self, event):
        self.selection = set(event.new)
        self._sync_bulk()

    def _on_table_page(self, event):
        self.page = event.new

    def clear_selection(self):
        """Select nothing."""
        self.selection.clear()
        self._render()

    def _selected_rows(self) -> list[AssetRow]:
        return [r for r in self._rows if r.id in self.selection]

    # ------------------------------------------------------------------
    # Confirmation dialog
    # ------------------------------------------------------------------

    def _build_dialog(self):
        self._pending: tuple[str, list[str]] | None = None
        self._dialog_text = cell("")
        self._dialog_breaks = what_breaks_pane(css_classes=["flowdash-admin-what-breaks"])
        self._share_choice = pn.ui.RadioBoxGroup(options={}, value=None, margin=0, inline=False)
        self._share_groups = ChipsMultiChoice(
            label="Groups and people", options=[], sizing_mode="stretch_width", margin=0
        )
        self._owner_input = pn.ui.AutocompleteInput(
            label="New owner",
            options=[],
            restrict=False,
            min_characters=0,
            sizing_mode="stretch_width",
            margin=0,
        )
        self._keep_input = pn.ui.IntInput(
            label="Versions to keep", value=20, start=1, width=180, margin=0
        )
        self._dialog_alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        cancel = cancel_button()
        cancel.on_click(lambda _event: self.cancel())
        self._confirm = primary_button("Confirm")
        self._confirm.on_click(lambda _event: self.confirm())
        self._dialog = make_dialog(
            pn.Column(
                self._dialog_alert,
                self._dialog_text,
                self._dialog_breaks,
                self._share_choice,
                self._share_groups,
                self._owner_input,
                self._keep_input,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "12px"},
            ),
            title="",
            primary=self._confirm,
            cancel=cancel,
            close_on_click=True,
            css_classes=["flowdash-admin-confirm"],
        )

    def _known_people(self) -> list[str]:
        people: set[str] = {r.model.owner for r in self._rows}
        app = self._app
        if app is not None:
            try:
                people |= set(app._usage_ledger().people())
            except Exception:
                pass
            people |= {admin_name(entry) for entry in app._configured_admins()}
            config = app._code_auth_config
            if config is not None:
                people |= set(config.user_groups)
        people.discard("anonymous")
        return sorted(people)

    def ask(self, action: str, asset_ids: t.Sequence[str] | None = None):
        """Open the confirmation of *action* (``share``, ``owner``, ``download``, ``prune``, ``delete``)."""
        ids = list(asset_ids) if asset_ids is not None else sorted(self.selection)
        rows = [r for r in self._rows if r.id in ids]
        if not rows:
            return
        n = len(rows)
        noun = f"{n} asset{'' if n == 1 else 's'}"
        titles = ", ".join(r.model.title for r in rows[:5]) + (" and more" if n > 5 else "")
        self._pending = (action, ids)
        widgets = {
            self._share_choice: action == "share",
            self._share_groups: action == "share",
            self._owner_input: action == "owner",
            self._keep_input: action == "prune",
        }
        if action == "share":
            title, text, label, color = (
                f"Share {noun}",
                f"Who can view {esc(titles)}? Edit rights and exclusions stay as they are.",
                "Share",
                "primary",
            )
            options = {"Only the owner": "owner", "These groups and people": "names"}
            if self._default_allow():
                options = {"Everyone": "everyone", **options}
            names = sorted(
                set(self._app._known_groups() if self._app is not None else ())
                | set(self._known_people())
            )
            self._share_choice.param.update(options=options, value=next(iter(options.values())))
            self._share_groups.param.update(options=names, value=[])
        elif action == "owner":
            title, text, label, color = (
                f"Change the owner of {noun}",
                f"The new owner can rename, share and delete {esc(titles)}; the current owners "
                "lose those rights.",
                "Change owner",
                "primary",
            )
            self._owner_input.options = self._known_people()
            clear_text(self._owner_input)
        elif action == "download":
            title, text, label, color = (
                f"Download {noun} as YAML?",
                f"The file{'' if n == 1 else 's'} will hold the specs of {esc(titles)}, "
                "whoever owns them. Items whose component you may not use are left out. The "
                "download is noted in the admin log.",
                "Download",
                "primary",
            )
        elif action == "prune":
            drop = sum(r.versions for r in rows)
            title, text, label, color = (
                f"Prune the history of {noun}",
                f"Keep only the latest versions of {esc(titles)} ({drop} versions now). Older "
                "versions are deleted and can't be restored.",
                "Prune history",
                "warning",
            )
        elif action == "delete":
            title, text, label, color = (
                f"Delete {noun}?",
                f"<b>{esc(titles)}</b> and {'its' if n == 1 else 'their'} history will be deleted "
                "for everyone. This can't be undone.",
                f"Delete {noun}",
                "error",
            )
        else:
            return
        with pn.io.hold():
            for widget, shown in widgets.items():
                widget.visible = shown
            self._dialog_alert.visible = False
            self._dialog_text.object = f'<div class="k"><span>{text}</span></div>'
            show(self._dialog_breaks, "")
            self._confirm.param.update(label=label, color=color)
            self._dialog.param.update(title=title, open=True)
        if action == "delete":
            pn.state.execute(partial(self._show_what_breaks, self._pending, ids))

    async def _show_what_breaks(self, pending: t.Any, asset_ids: t.Sequence[str]) -> None:
        """Fill the dialog's what-breaks list once it is worked out off the event loop."""
        markup = await asyncio.to_thread(self._what_breaks, asset_ids)
        if self._pending is pending:
            show(self._dialog_breaks, markup)

    def _what_breaks(self, asset_ids: t.Sequence[str]) -> str:
        """Return the markup listing what uses the assets *asset_ids*, other than one another."""
        lineage = getattr(self._app, "lineage", None) if self._app is not None else None
        if lineage is None:
            return ""
        deleted = set(asset_ids)
        uses: dict[str, t.Any] = {}
        try:
            for asset_id in asset_ids:
                for use in lineage.used_by_asset(asset_id).uses:
                    if use.asset_id not in deleted:
                        uses.setdefault(use.asset_id, use)
        except Exception:
            logger.exception("Could not work out what uses the assets being deleted")
            return ""
        shown, hidden = Dependents("asset", None, tuple(uses.values())).visible_to(
            getattr(self._app, "_identity", None)
        )
        return what_breaks_markup(
            shown, hidden, "They keep what they copied, but lose their link back to it."
        )

    def cancel(self):
        """Close the confirmation without doing anything."""
        self._pending = None
        self._dialog.open = False

    def confirm(self) -> bool:
        """Carry out the action the dialog asks to confirm."""
        if self._pending is None:
            return False
        action, ids = self._pending
        if action == "share":
            choice = self._share_choice.value
            done = self.share(ids, choice, list(self._share_groups.value or []))
        elif action == "owner":
            owner = (self._owner_input.value_input or self._owner_input.value or "").strip()
            done = self.change_owner(ids, owner)
        elif action == "download":
            done = self.download(ids)
        elif action == "prune":
            done = self.prune(ids, int(self._keep_input.value or 1))
        elif action == "delete":
            done = self.delete(ids)
        else:
            done = False
        if done:
            self._pending = None
            self._dialog.open = False
        else:
            self._dialog_alert.param.update(object=self._alert.object, visible=True)
        return done

    # ------------------------------------------------------------------
    # Actions, each checked on the server
    # ------------------------------------------------------------------

    def _show_error(self, message: str):
        self._alert.param.update(object=escape_markdown(message), visible=True)

    def _allowed(self) -> bool:
        if self._app is not None and self.editable and self._app._still_admin():
            return True
        self._show_error("Only admins can change other people's assets.")
        return False

    def _record(self, action: str, ids: t.Sequence[str], **details):
        ledger = self._ledger()
        if ledger is None:
            return
        titles = {r.id: r.model.title for r in self._rows}
        ledger.record(
            self._app._identity.user,
            action,
            [{"id": i, "title": titles.get(i, i)} for i in ids],
            **details,
        )

    def _done(self, message: str):
        self._alert.visible = False
        if self._app is not None:
            self._app._notify("success", message)
        self.refresh()

    def _not_chats(self, asset_ids: t.Sequence[str]) -> list[str]:
        """Return *asset_ids* without the chats, which are private to their owner."""
        store = self._store()
        ids, chats = [], False
        for did in asset_ids:
            model = store._load_any(did)
            if model is not None and model.kind == CHAT_KIND:
                chats = True
            else:
                ids.append(did)
        if chats and not ids:
            self._show_error("Chats are private to their owner.")
        return ids

    def share(self, asset_ids: t.Sequence[str], who: str, names: t.Sequence[str] = ()) -> bool:
        """Set who can view the dashboards: ``everyone``, the ``owner`` only or ``names``."""
        if not self._allowed():
            return False
        if who == "names" and not names:
            self._show_error("Pick the groups or people to share with.")
            return False
        groups = set(self._app._known_groups())
        store = self._store()
        changed = []
        for did in asset_ids:
            model = store._load_any(did)
            if model is None or model.kind == CHAT_KIND:
                continue
            if who == "everyone":
                users, allowed_groups = frozenset(), frozenset()
            elif who == "owner":
                users, allowed_groups = frozenset({model.owner}), frozenset()
            else:
                allowed_groups = frozenset(n for n in names if n in groups)
                users = frozenset(n for n in names if n not in groups)
            permission = dataclasses.replace(
                model.permission, allow_users=users, allow_groups=allowed_groups
            )
            try:
                store.set_permission(did, permission)
            except Exception as exc:
                self._show_error(f"Could not share {model.title}: {error_text(exc)}")
                return False
            changed.append(did)
        self._record("shared", changed, access=who if who != "names" else sorted(names))
        self._done(f"Shared {len(changed)} dashboard{'' if len(changed) == 1 else 's'}.")
        return True

    def change_owner(self, asset_ids: t.Sequence[str], owner: str) -> bool:
        """Give the assets to *owner*."""
        if not self._allowed():
            return False
        owner = owner.strip()
        if not owner:
            self._show_error("Name the new owner.")
            return False
        store = self._store()
        ids = self._not_chats(asset_ids)
        if asset_ids and not ids:
            return False
        changed = []
        for did in ids:
            try:
                if store.set_owner(did, owner):
                    changed.append(did)
            except Exception as exc:
                self._show_error(f"Could not change the owner: {error_text(exc)}")
                return False
        self._record("gave", changed, owner=owner)
        self._done(f"{owner} now owns {len(changed)} asset{'' if len(changed) == 1 else 's'}.")
        return True

    def prune(self, asset_ids: t.Sequence[str], keep: int) -> bool:
        """Drop all but the latest *keep* versions of each dashboard's history."""
        if not self._allowed():
            return False
        keep = max(1, int(keep))
        store = self._store()
        dropped = 0
        for did in asset_ids:
            before = history_stats(store.load_history(did))[0]
            try:
                kept = store.rewrite_history(did, lambda records: compact(records, keep, None))
            except Exception as exc:
                self._show_error(f"Could not prune the history: {error_text(exc)}")
                return False
            dropped += before - history_stats(kept)[0]
        self._record("pruned the history of", asset_ids, kept=keep, dropped=dropped)
        self._done(f"Dropped {dropped} version{'' if dropped == 1 else 's'}.")
        return True

    def delete(self, asset_ids: t.Sequence[str]) -> bool:
        """Delete the assets and their history."""
        if not self._allowed():
            return False
        store = self._store()
        titles = {r.id: r.model.title for r in self._rows}
        deleted = []
        for did in asset_ids:
            owner = store.get_owner(did)
            if owner is None:
                continue
            try:
                if store.delete_asset(owner, did):
                    deleted.append(did)
            except Exception as exc:
                self._show_error(f"Could not delete {titles.get(did, did)}: {error_text(exc)}")
                break
        if deleted:
            self._record("deleted", deleted)
            ledger = self._ledger()
            if ledger is not None:
                ledger.forget_dashboards(deleted)
            self._forget_home(deleted, titles)
        self.selection -= set(deleted)
        if len(deleted) < len(asset_ids) and self._alert.visible:
            self.refresh()
            return False
        self._done(f"Deleted {len(deleted)} asset{'' if len(deleted) == 1 else 's'}.")
        return True

    def _forget_home(self, deleted: t.Sequence[str], titles: dict[str, str]):
        """Stop opening a deleted dashboard as the home page, unless code sets it."""
        if self.home_locked():
            return
        try:
            general = dict(current_section(self.project, "general") or {})
        except ProjectError:
            return
        home = general.get("home_dashboard")
        if home is None or not any(home in (did, titles.get(did)) for did in deleted):
            return
        general.pop("home_dashboard")
        try:
            self.project.set("general", general)
        except (ProjectError, OSError) as exc:
            logger.warning("Could not clear the deleted home page: %s", exc)
            return
        if self._app is not None:
            self._app.home_dashboard = None

    def download(self, asset_ids: t.Sequence[str]) -> bool:
        """Download the assets as YAML, several in a zip file."""
        if not self._allowed():
            return False
        from panel_flowdash.ui.launcher import export_filename, export_model, export_text

        store = self._store()
        files = []
        downloaded = []
        ids = self._not_chats(asset_ids)
        if not ids:
            return False
        for did in ids:
            model = store._load_any(did)
            if model is not None:
                downloaded.append(did)
                restricted = self._app._editor._restricted_ids(model)
                hidden = [
                    e.to_dict()
                    for e in model.all_edges()
                    if {e.source, e.target} & set(restricted)
                ]
                data, _ = strip_secrets(export_model(model, restricted), redact_inline=True)
                text = export_text(data, "yaml", hidden, asset_id=model.asset_id)
                files.append((export_filename(data["title"], "yaml"), text))
        if not files:
            return False
        downloader = self._app._downloader
        if len(files) == 1:
            name, text = files[0]
            payload: io.IOBase = io.StringIO(text)
        else:
            buffer = io.BytesIO()
            used: set[str] = set()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for filename, text in files:
                    stem, n = filename, 2
                    while filename in used:
                        filename = stem.replace(".yaml", f" {n}.yaml")
                        n += 1
                    used.add(filename)
                    archive.writestr(filename, text)
            buffer.seek(0)
            name, payload = "assets.zip", buffer
        downloader.data = None
        downloader.param.update(callback=lambda: payload, filename=name)
        downloader.transfer(download=True)
        self._record("downloaded", downloaded)
        self._done(f"Downloaded {len(files)} asset{'' if len(files) == 1 else 's'}.")
        return True

    def run(self, action: str | None, asset_id: str):
        """Run the row menu's *action* on *asset_id*."""
        app = self._app
        if app is None or action is None:
            return
        path = f"/asset/{asset_id}"
        if action == "open":
            app._navigate_to(path)
        elif action == "history":
            app._navigate_to(path, "?edit=true&open=history")
        elif action == "settings":
            app._navigate_to(path, "?edit=true&open=settings")
        elif action == "duplicate":
            self.duplicate(asset_id)
        elif action == "home":
            self.make_home(asset_id)

    def duplicate(self, asset_id: str) -> str | None:
        """Copy a dashboard as ``"<title> copy"``, owned by the admin and not shared."""
        if not self._allowed():
            return None
        from panel_flowdash.ui.launcher import copy_dashboard, unique_title

        store = self._store()
        source = store._load_any(asset_id)
        if source is None or source.kind == CHAT_KIND:
            return None
        user = self._app._user_id
        try:
            model = copy_dashboard(
                store, source, user, unique_title(store, user, f"{source.title} copy")
            )
        except Exception as exc:
            self._show_error(f"Could not duplicate {source.title}: {error_text(exc)}")
            return None
        self._record("duplicated", [asset_id])
        self._done(f'Created "{model.title}".')
        return model.asset_id

    def make_home(self, asset_id: str) -> bool:
        """Make *asset_id* the app's home page, in the project file's ``general`` section."""
        if not self._allowed():
            return False
        locked = self.home_locked()
        if locked:
            self._show_error(f"The home page is set in code ({locked}).")
            return False
        model = self._store()._load_any(asset_id)
        if model is not None and model.kind == CHAT_KIND:
            self._show_error("A chat is private to its owner, so it cannot be the home page.")
            return False
        try:
            general = dict(current_section(self.project, "general") or {})
            general["home_dashboard"] = asset_id
            self.project.set("general", general)
        except ProjectError as exc:
            self._show_error("\n\n".join(p.message for p in exc.problems))
            return False
        except OSError as exc:
            self._show_error(f"Could not write the project file: {error_text(exc)}")
            return False
        self._app.home_dashboard = asset_id
        self._record("made the home page", [asset_id])
        self._done("Home page changed.")
        return True

    def __panel__(self):
        """Render the section."""
        return self._layout


def assets_admin(project: Project, editable: bool) -> AssetsAdmin:
    """Build the Assets section of the admin view."""
    return AssetsAdmin(project, editable)


def _no_section(section):
    raise ProjectError([Problem("`assets` is not a project file section.")])


#: The name the Assets section had before, still accepted in links and app settings until 0.2.0.
OLD_SECTION_NAMES = {"dashboards": "assets"}

# Listed in the admin view, but not a section of the project file: it is not registered.
ASSETS = ProjectSection(
    "assets",
    _no_section,
    title="Assets",
    icon="dashboard",
    description="Every dashboard and chat in the store, whoever owns it.",
    settings_view=assets_admin,
    group="Content",
)
