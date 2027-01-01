"""Dashboard bar actions, including refresh, related assets and mode changes."""

from __future__ import annotations

import base64
import threading
import time
import typing as t

import panel as pn
import param

from panel_flowdash.asset_store import MAX_DASHBOARD_FILE_BYTES
from panel_flowdash.ui.dialogs import cancel_button, dialog_actions, primary_button
from panel_flowdash.ui.text import escape_markdown, markdown_pane
from panel_flowdash.util import close_dialog, confirm, open_dialog

if t.TYPE_CHECKING:
    from panel_flowdash.standalone_report import RelatedAsset


# The views shown in place of the workspace on phones, picked in the overflow menu.
_SURFACES = ("explore", "report")

_PERIODS = [
    ("Off", 0),
    ("Every minute", 60),
    ("Every 5 min", 300),
    ("Every 15 min", 900),
    ("Every hour", 3600),
]
_ALLOWED_PERIODS = frozenset(period for _, period in _PERIODS)


def format_period(seconds: float) -> str:
    """Return a refresh period as "15 min", "1 hour" or "30 s"."""
    seconds = int(seconds)
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour{'' if hours == 1 else 's'}"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _view(editor) -> str:
    """Return the phone menu's entry for what the editor shows: a surface, or "view"."""
    return editor.surface if editor.surface in _SURFACES else "view"


def _tab(editor) -> str:
    """Return the edit tab the editor shows: a surface, or its mode, Layout for the report."""
    return editor.surface if editor.surface in _SURFACES else editor.mode


class DashboardActions:
    """Action mixin for DashboardBar, wired once its controls have been built."""

    def _init_actions(self):
        editor = self.editor
        self._saved_at: str | None = None
        self._related: list[RelatedAsset] = []
        # The asset `_related` was loaded for, and a count of loads, so the report
        # view and the breadcrumb can reuse it instead of scanning the store again.
        self._related_for: str | None = None
        self.related_generation = 0
        self._primary_sibling_id: str | None = None
        # An Edit click the server got while the asset on screen was still loading, see
        # `enter_edit`.
        self._edit_when_ready = False
        self.refresh_text = ""
        self._refreshed_at: str | None = None

        self.refresh_button.on_click(lambda _event: editor.trigger_refresh())
        self.refresh_period.on_click(self._on_period_chosen)
        self.sibling_chip.on_click(self._on_sibling_chip_click)
        self.ask_button.param.watch(self._on_ask_toggled, "value")
        self.edit_button.on_click(lambda _event: self.enter_edit())
        self.mode_tabs.param.watch(self._on_tab, "value")
        self.split_button.param.watch(self._on_split_toggled, "value")
        self.discard_button.on_click(lambda _event: self._confirm_discard())
        self.done_button.on_click(lambda _event: self.request_mode("view"))
        self.overflow.on_click(self._on_overflow)

        editor.param.watch(self._on_dashboard_changed, "dashboard")
        editor.param.watch(self._on_saved, "saved")
        self.param.watch(lambda _event: self.refresh_related(), "related_assets")
        editor.settings.param.watch(self._sync_view_meta, ["description", "refresh_period"])
        editor.settings.param.watch(self._on_refresh_enabled, "refresh_enabled")
        self.health.param.watch(self._sync_view_meta, ["tiles"])

    def _offered_actions(self) -> set[str]:
        """Return the actions the overflow menu offers now, the only ones it runs."""
        actions = set()
        pending = list(self._overflow_items())
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                if "action" in item:
                    actions.add(item["action"])
                pending.extend(item.get("items") or [])
        return actions

    def _on_overflow(self, item):
        action = item.get("action") if isinstance(item, dict) else None
        # The page can send any action, e.g. Clear or Download for a viewer,
        # so only those the menu offers this session are run.
        if action is None or action not in self._offered_actions():
            return
        kind, _, value = action.partition(":")
        if kind == "mode":
            self._choose_view(value)
        elif kind == "tab":
            self._choose_tab(value)
        elif kind == "assistant":
            self._show_assistant(value == "open")
        elif kind == "open_sibling" and self.on_open_asset is not None:
            self.on_open_asset(value)
        elif action == "refresh":
            self.editor.trigger_refresh()
        elif action == "share" and self.on_share is not None:
            self.on_share()
        elif action == "about":
            param.parameterized.async_executor(self.toggle_info)
        elif action == "fullscreen":
            self.editor.fullscreen = True
        elif action == "comments":
            self.editor.open_comments()
        elif action == "reset_view":
            self.editor._reset_edit_view()
        elif action == "discard":
            self._confirm_discard()
        elif action == "done":
            self.request_mode("view")
        elif action == "download":
            self.download()
        elif action == "download_yaml":
            self.download("yaml")
        elif action == "import":
            self.open_import()
        elif action == "clear":
            self.editor._clear_dialog.open = True
        elif action == "settings":
            self.editor._settings_view.show("general")
        elif action == "create_report" and self.on_create_report is not None:
            self.on_create_report()
        elif action == "create_dashboard" and self.on_create_dashboard is not None:
            self.on_create_dashboard()
        elif action == "duplicate" and self.on_duplicate is not None:
            self.on_duplicate()
        elif action == "embedded_report" and self.on_embedded_report is not None:
            self.on_embedded_report()
        elif action == "back_to_dashboard":
            self.editor.surface = "workspace"

    def _load_related(self):
        """Query related siblings for the open asset and cache them on the bar."""
        asset = self.editor.dashboard
        if asset is not None and self.related_assets is not None:
            self._related = list(self.related_assets(asset) or ())
        else:
            self._related = []
        self._related_for = asset.asset_id if asset is not None else None
        self.related_generation += 1

    def cached_related(self, asset_id: str) -> tuple[RelatedAsset, ...] | None:
        """Return the siblings last loaded for *asset_id*, or None if another asset's are cached."""
        if self.related_assets is None or asset_id != self._related_for:
            return None
        return tuple(self._related)

    def refresh_related(self):
        """Re-fetch related siblings and update the sibling chip and overflow menu."""
        self._load_related()
        self._sync_sibling_chip()
        self._sync_lead()
        self._sync_overflow()

    def _sync_sibling_chip(self):
        """Update the top-bar sibling link chip from the cached related siblings."""
        if self._related and self.on_open_asset is not None:
            primary = self._related[0]
            self._primary_sibling_id = primary.asset_id
            self.sibling_chip.param.update(
                label=primary.label,
                icon=primary.icon,
                visible=True,
            )
        else:
            self._primary_sibling_id = None
            self.sibling_chip.visible = False

    def _on_sibling_chip_click(self, _event):
        if self._primary_sibling_id and self.on_open_asset is not None:
            self.on_open_asset(self._primary_sibling_id)

    def _related_menu_items(self) -> list[dict]:
        """Entries navigating to related dashboards and reports linked by source/copied_from."""
        if self.on_open_asset is None:
            return []
        return [
            {
                "label": rel.label,
                "icon": rel.icon,
                "action": f"open_sibling:{rel.asset_id}",
            }
            for rel in self._related
            if self.editor.editable
            or self._is_view_narrow
            or rel.asset_id != self._primary_sibling_id
        ]

    def _save_state_text(self) -> tuple[str, bool]:
        editor = self.editor
        if editor.read_only:
            return ("Read-only" if editor.dashboard is not None else ""), False
        if editor.dirty or editor._pending_edits:
            return "Unsaved changes", True
        if editor._has_code_drafts():
            return "Edits not run", True
        if self._saved_at is not None:
            return f"Saved {self._saved_at}", False
        if editor.dashboard is not None:
            return "All changes saved", False
        return "", False

    def _update_view_meta(self):
        settings = self.editor.shown_settings
        period = settings.refresh_period
        text = f"Refreshed {self._refreshed_at}" if self._refreshed_at else ""
        if text and period and settings.refresh_enabled:
            text += f", auto-refresh every {format_period(period)}"
        self.refresh_text = text
        self.refresh_label.object = escape_markdown(text)
        self.refresh_button.description = f"Refresh now. {text}." if text else "Refresh now"
        description = settings.description.strip()
        self.description.object = self._about.object = escape_markdown(description)
        if not description and not self._offers_lineage():
            self.info_popup.open = False
        label = format_period(period) if period else "Off"
        self.refresh_period.param.update(
            label=label,
            # The name includes the visible label.
            description=f"Update automatically: {label}",
            items=[
                {
                    "label": label,
                    "icon": "radio_button_checked"
                    if seconds == period
                    else "radio_button_unchecked",
                    "period": seconds,
                }
                for label, seconds in _PERIODS
            ],
        )

    def _sync_view_meta(self, *_events):
        if self.editor._loading_toolbar:
            return
        if self.editor.editable:
            if _events and _events[0].name == "refresh_period":
                self._update_view_meta()
            return
        self._update_view_meta()
        self._sync_lead()
        # A phone's menu offers the info popup while there is a description.
        self._sync_overflow()

    def _on_refresh_enabled(self, _event):
        if self.editor._loading_toolbar:
            return
        if self.editor.editable:
            self._update_view_meta()
        else:
            self.sync()

    def stamp_refresh(self):
        """Record that the dashboard was refreshed now."""
        self._refreshed_at = time.strftime("%H:%M")
        if self.editor._loading_toolbar:
            return
        with pn.io.hold():
            self._update_view_meta()
            if not self.editor.editable:
                self._sync_lead()

    def _on_period_chosen(self, item):
        """Set the auto-refresh period for this session, without marking the dashboard changed."""
        period = item.get("period") if isinstance(item, dict) else None
        if isinstance(period, bool) or period not in _ALLOWED_PERIODS:
            return
        editor = self.editor
        editor._loading_settings = True
        try:
            editor.settings.refresh_period = int(period)
        finally:
            editor._loading_settings = False

    def _on_dashboard_changed(self, _event):
        self._saved_at = None
        self._load_related()
        self.sync()

    def _on_saved(self, _event):
        self._saved_at = time.strftime("%H:%M")
        self.sync()

    def sync_save_button(self):
        editor = self.editor
        self.save_button.disabled = editor.read_only or not (
            editor.dirty or editor._has_unsent_edits()
        )

    def sync_loading(self):
        """Keep Edit disabled while the asset on screen is still loading or rendering its first view.

        Once it is ready, an Edit click deferred by `enter_edit` enters edit mode.
        """
        loading = self.editor.loading_view
        if self.edit_button.disabled != loading:
            self.edit_button.disabled = loading
            self._sync_overflow()
        if self._edit_when_ready and not loading:
            self._edit_when_ready = False
            # On the next tick, as the load that just finished may still be on the stack.
            doc = pn.state.curdoc
            if doc is not None and doc.session_context is not None:
                doc.add_next_tick_callback(self.enter_edit)
            else:
                self.enter_edit()

    def cancel_edit_when_ready(self):
        """Forget an Edit click deferred by `enter_edit`, as the asset it was meant for is not shown after all."""
        self._edit_when_ready = False

    # Ask opens the drawer or the feed and moves the panels beside it in one message.
    @pn.io.hold()
    def _on_ask_toggled(self, event):
        if not self._syncing and self.editor.ask != event.new:
            self.editor.ask = event.new

    @pn.io.hold()
    def _on_split_toggled(self, event):
        if not self._syncing and self.editor.split != event.new:
            self.editor.split = event.new
            self.editor._remember_edit_view()

    def _show_assistant(self, show: bool):
        """Open or close the host's assistant, first leaving the Explore view, which keeps it closed."""
        editor = self.editor
        if show and editor.surface == "explore":
            editor.surface = "workspace"
        editor.ask = show

    def enter_edit(self):
        """Edit the output on screen: the report's blocks, or the dashboard."""
        editor = self.editor
        if editor.loading_view:
            # The browser sent the click before it got Edit disabled, so it
            # takes effect once the asset is ready, see `sync_loading`.
            self._edit_when_ready = True
            return
        if editor.surface == "explore":
            editor.surface = "workspace"
        self.request_mode("edit")

    def _choose_view(self, view: str):
        """Show a view picked in the phone menu: Ask's feed, the report, the dashboard, or edit it."""
        if view == "edit":
            self.enter_edit()
        elif view in _SURFACES:
            self.editor.surface = view
        else:
            self.editor.surface = "workspace"

    def _on_tab(self, event):
        if not self._syncing and event.new is not None:
            self._choose_tab(event.new)

    def _choose_tab(self, tab: str):
        """Show an edit tab, or a surface picked in the phone menu."""
        editor = self.editor
        if tab in _SURFACES:
            editor.surface = tab
            return
        if tab == "dashboard" and editor.is_report:
            editor.surface = "report"
        else:
            editor.param.update(mode=tab, surface="workspace")
        editor._remember_edit_view()

    def request_mode(self, mode: str):
        """Switch to *mode* ("edit" or "view") through `on_mode`, or directly."""
        if self.on_mode is not None:
            self.on_mode(mode)
        elif mode == "edit":
            self.editor._start_edit()
        elif self.editor.dirty or self.editor._pending_edits:
            self._confirm_leave()
        else:
            self.editor.editable = False
        self.sync()

    def _confirm_leave(self):
        """Ask what to do with unsaved changes before returning to view mode."""
        keep = cancel_button("Keep editing")
        discard = pn.ui.Button(label="Leave without saving", color="error", variant="text")
        save = primary_button("Save and leave")
        answered = threading.Lock()

        def answer_with(handler):
            def answer(_event):
                if answered.acquire(blocking=False):
                    close_dialog()
                    handler()

            return answer

        def save_and_view():
            if self.editor._on_save_clicked():
                self.editor.editable = False

        def discard_and_view():
            self.discard()
            self.editor.editable = False

        keep.on_click(answer_with(lambda: None))
        discard.on_click(answer_with(discard_and_view))
        save.on_click(answer_with(lambda: self.editor._after_config_checks(save_and_view)))
        open_dialog(
            "Save changes before leaving?",
            markdown_pane("Save your changes before returning to the dashboard?"),
            actions=dialog_actions(save, keep, extra=[discard]),
        )

    def _confirm_discard(self):
        confirm(
            "Discard unsaved changes?",
            "Your changes since the last save are lost and the saved dashboard is reloaded.",
            on_confirm=lambda _event: self.discard(),
            confirm_label="Discard changes",
            destructive=True,
        )

    def discard(self):
        """Throw away unsaved changes, reloading the saved dashboard."""
        editor = self.editor
        model = editor.dashboard
        if editor.store is not None and model is not None:
            # Never shows a newer stored version to someone no longer allowed to view it.
            model = editor._load_stored_dashboard() or model
        if model is None:
            editor.clear()
        else:
            editor.load_model(model)
        editor.dirty = False

    def download(self, extension: str = "json"):
        """Send the canvas to the browser as a dashboard file, JSON or YAML.

        Refused while the editor is ``read_only``, as the menu offers it only to editors.
        """
        if self.editor.read_only:
            return
        self.editor._download_format = extension
        button = self.download_button
        # Resending identical data would not change the property, so no download would start.
        button.data = None
        button._transfer()

    def open_import(self):
        """Ask for a dashboard file to replace the canvas with."""
        if self.editor.read_only:
            return
        chooser = pn.ui.FileInput(
            label="Choose a file",
            accept=".json,.yaml,.yml",
            max_file_size=MAX_DASHBOARD_FILE_BYTES,
            icon="upload_file",
            variant="outlined",
        )

        def _on_file(event):
            if not event.new:
                return
            close_dialog()
            name = chooser.filename or "dashboard.json"
            content = event.new
            # The size limit is the browser's alone, so an oversize file is refused before
            # it is decoded; base64 holds three bytes in four characters.
            if isinstance(content, str):
                content = content.split(",", 1)[-1]
                if len(content) > (MAX_DASHBOARD_FILE_BYTES + 2) // 3 * 4:
                    content = None
                else:
                    content = base64.b64decode(content)
            if content is None or len(content) > MAX_DASHBOARD_FILE_BYTES:
                self.editor._notify(
                    "error",
                    f"Could not load {name}: larger than {MAX_DASHBOARD_FILE_BYTES // 1_000_000} MB.",
                    duration=5000,
                )
                return
            self.editor._on_files_dropped([{"name": name, "content": content}])

        chooser.param.watch(_on_file, "value")
        open_dialog(
            "Import a file",
            pn.ui.Column(
                markdown_pane(
                    "Choose a downloaded dashboard file. You can also drop one onto the canvas."
                ),
                chooser,
                sizing_mode="stretch_width",
            ),
            width="small",
        )
