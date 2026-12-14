"""The command palette: Ctrl/Cmd+K search over dashboards, components and actions, plus shortcuts."""

from __future__ import annotations

import functools
import logging
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent

from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.ui.dashboards import DASHBOARDS_ROUTE
from panel_flowdash.ui.palette import editor_presets
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

RAIL_TOGGLE = "rail_open" in pmui.Page.param

PLACEHOLDER = "Search dashboards, components and actions"

# Shown in the palette's side column and the `?` list. Only keys that work are listed.
PALETTE_SHORTCUT = {"group": "Viewing", "label": "Search and commands", "keys": ["Mod", "K"]}

SHORTCUTS = [
    PALETTE_SHORTCUT,
    {"group": "Viewing", "label": "Refresh", "keys": ["R"]},
    {"group": "Viewing", "label": "Edit mode", "keys": ["E"]},
    {"group": "Viewing", "label": "Full screen", "keys": ["F"]},
    {"group": "Viewing", "label": "Keyboard shortcuts", "keys": ["?"]},
    {"group": "Editing", "label": "Save", "keys": ["Mod", "S"]},
    {"group": "Editing", "label": "Undo", "keys": ["Mod", "Z"]},
    {"group": "Editing", "label": "Redo", "keys": ["Mod", "Shift", "Z"]},
    {"group": "Editing", "label": "Dataflow and Layout side by side", "keys": ["S"]},
    {"group": "Editing", "label": "Search components, opening a folded palette", "keys": ["/"]},
    {"group": "Editing", "label": "Show or hide node previews", "keys": ["P"]},
    {"group": "Editing", "label": "Collapse or expand all nodes", "keys": ["C"]},
    {"group": "Editing", "label": "Clear the selection, then back to view mode", "keys": ["Esc"]},
]

# The page's own shortcut showing or hiding the navigation rail, listed when the page has one.
RAIL_SHORTCUT = {"group": "Viewing", "label": "Collapse or show navigation", "keys": ["Mod", "\\"]}

# Shortcuts pmui.CommandPalette binds globally, keyed by their label in SHORTCUTS.
# Edit-only shortcuts get their id only while editing, so Mod+S/Z keep browser defaults otherwise.
_VIEW_SHORTCUT_IDS = {
    "Refresh": "refresh",
    "Edit mode": "edit",
}
_EDIT_SHORTCUT_IDS = {
    "Save": "save",
    "Undo": "undo",
    "Redo": "redo",
    "Dataflow and Layout side by side": "split",
}

# Shortcuts the browser sends, each running the action of the same name.
_SHORTCUT_ACTIONS = frozenset({"refresh", "edit", "view", "save", "split", "undo", "redo"})

# Responsive sizing for the non-compact trigger pill in the top bar's fd-bar container.
_TRIGGER_SX = {
    "&:not(.MuiIconButton-root)": {
        "width": "min(480px, 36vw)",
        "minWidth": 0,
        "@container fd-bar (max-width: 899.95px)": {"width": "240px"},
        "@container fd-bar (max-width: 599.95px)": {
            "width": "40px",
            "px": 0,
            "justifyContent": "center",
            "bgcolor": "transparent",
            "& .MuiTypography-root, & kbd": {"display": "none"},
        },
    },
}

_FULLSCREEN_LABELS = ("Full screen", "Exit full screen")


class EditorShortcuts(JSComponent):
    """FlowDash-specific browser hooks alongside ``pmui.CommandPalette``.

    Handles:
    - ``F`` in view mode and choosing Full screen in the palette, dispatching
      ``pmui:fullscreen-toggle`` synchronously inside the user gesture so the
      browser grants native full screen.
    - ``Escape`` in edit mode, capturing ReactFlow canvas selection before the
      canvas clears it and blurring focus inside ``.fd-code-panel`` first.
    """

    editing = param.Boolean(default=False)
    palette_open = param.Boolean(default=False)
    items_loaded = param.Boolean(default=False)

    _esm = """
    const KEY_ROLES = new Set([
      "combobox", "listbox", "option", "menu", "menuitem", "textbox", "spinbutton", "slider",
    ])
    const FULLSCREEN_LABELS = new Set(["Full screen", "Exit full screen"])

    function typing(target) {
      const tag = target?.tagName
      return (
        tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!target?.isContentEditable ||
        KEY_ROLES.has(target?.getAttribute?.("role"))
      )
    }

    function inDialog(path) {
      return path.some((node) => node instanceof Element && (
        node.getAttribute("role") === "dialog" || node.getAttribute("aria-modal") === "true"
      ))
    }

    function inCodePanel(path) {
      return path.some((node) => node instanceof Element && node.classList.contains("fd-code-panel"))
    }

    function findDeep(selector, root = document) {
      const hit = root.querySelector(selector)
      if (hit) { return hit }
      for (const el of root.querySelectorAll("*")) {
        if (el.shadowRoot) {
          const inner = findDeep(selector, el.shadowRoot)
          if (inner) { return inner }
        }
      }
      return null
    }

    function canvasSelection(root = document) {
      for (const el of root.querySelectorAll(".react-flow__node.selected, .react-flow__edge.selected")) {
        if (el.getClientRects().length) {
          return true
        }
      }
      for (const el of root.querySelectorAll("*")) {
        if (el.shadowRoot && canvasSelection(el.shadowRoot)) {
          return true
        }
      }
      return false
    }

    function isFullscreenLabel(el) {
      const label = el?.querySelector?.(".MuiTypography-body2")?.textContent?.trim()
      return FULLSCREEN_LABELS.has(label)
    }

    export function render({model}) {
      let selectedAtEscape = false
      let clearedInert = []
      let pendingEnter = false

      const cancelPending = () => {
        pendingEnter = false
      }

      const runPending = (tries = 10) => {
        if (!pendingEnter) { return }
        const dlg = findDeep(".pmui-command-palette-dialog")
        const chosen = dlg?.querySelector('.pmui-command-palette-item[aria-selected="true"]')
        if (chosen) {
          pendingEnter = false
          chosen.click()
        } else if (model.palette_open && tries > 0) {
          requestAnimationFrame(() => runPending(tries - 1))
        }
      }

      const onItemsLoaded = () => {
        if (model.items_loaded && pendingEnter) {
          // Wait a tick for React to re-render the new items and highlight the top match.
          requestAnimationFrame(() => requestAnimationFrame(() => runPending()))
        }
      }

      const restoreInert = () => {
        const inFullscreen = Boolean(findDeep("[data-pmui-fullscreen]"))
        if (inFullscreen) {
          for (const node of clearedInert) {
            node.inert = true
          }
        }
        clearedInert = []
      }

      // While a dashboard is in full screen, Fullscreen marks the page header
      // inert, which makes the palette's portaled dialog inside the header
      // unfocusable. Release inert on its ancestors while the dialog is open.
      const releaseInertForDialog = (tries = 20) => {
        const dlg = findDeep(".pmui-command-palette-dialog")
        if (!dlg) {
          if (model.palette_open && tries > 0) {
            requestAnimationFrame(() => releaseInertForDialog(tries - 1))
          }
          return
        }
        for (let node = dlg; node && node !== document.body; node = node.parentNode ?? node.host) {
          if (node instanceof HTMLElement && node.inert) {
            node.inert = false
            clearedInert.push(node)
          }
        }
        if (clearedInert.length) {
          dlg.querySelector('input[role="combobox"]')?.focus()
        }
      }

      const onPaletteOpen = () => {
        if (model.palette_open) {
          releaseInertForDialog()
        } else {
          cancelPending()
          restoreInert()
        }
      }

      const onCaptureKey = (event) => {
        if (event.key === "Escape") {
          selectedAtEscape = model.editing && canvasSelection()
          cancelPending()
          return
        }
        if (event.key === "Enter") {
          const path = event.composedPath()
          const dlg = path.find((n) => n instanceof Element && n.classList.contains("pmui-command-palette-dialog"))
          if (dlg) {
            if (!model.items_loaded) {
              // Pressed Enter before on_open returned items; wait for them instead of
              // running a premature fallback (or doing nothing).
              const input = dlg.querySelector('input[role="combobox"]')
              if (input?.value) {
                event.preventDefault()
                event.stopPropagation()
                pendingEnter = true
                input.addEventListener("input", cancelPending, {once: true})
              }
              return
            }
            const active = dlg.querySelector('.pmui-command-palette-item[aria-selected="true"]')
            if (isFullscreenLabel(active)) {
              document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
            }
          }
        }
      }

      const onCaptureClick = (event) => {
        const path = event.composedPath()
        const item = path.find((n) => n instanceof Element && n.classList.contains("pmui-command-palette-item"))
        if (isFullscreenLabel(item)) {
          document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
        }
      }

      const onDocumentKey = (event) => {
        if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) {
          return
        }
        const path = event.composedPath()
        if (typing(path[0]) || inDialog(path)) {
          return
        }
        const key = (event.key || "").toLowerCase()
        if (key === "f" && !event.shiftKey && !model.editing) {
          document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
        } else if (event.key === "Escape" && !event.shiftKey && model.editing) {
          if (inCodePanel(path)) {
            path[0].blur?.()
          } else {
            model.send_msg({type: "shortcut", name: selectedAtEscape ? "deselect" : "escape"})
          }
        }
      }

      model.on("palette_open", onPaletteOpen)
      model.on("items_loaded", onItemsLoaded)
      window.addEventListener("keydown", onCaptureKey, true)
      window.addEventListener("click", onCaptureClick, true)
      document.addEventListener("keydown", onDocumentKey)
      model.on("remove", () => {
        cancelPending()
        restoreInert()
        model.off("palette_open", onPaletteOpen)
        model.off("items_loaded", onItemsLoaded)
        window.removeEventListener("keydown", onCaptureKey, true)
        window.removeEventListener("click", onCaptureClick, true)
        document.removeEventListener("keydown", onDocumentKey)
      })
    }
    """

    def __init__(self, on_shortcut: t.Callable[[str], None] | None = None, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)
        self._on_shortcut = on_shortcut

    def _handle_msg(self, msg: t.Any) -> None:
        if isinstance(msg, dict) and msg.get("type") == "shortcut" and self._on_shortcut:
            name = msg.get("name")
            if isinstance(name, str):
                self._on_shortcut(f"shortcut:{name}")


class CommandPaletteController:
    """Builds the palette's items from an app's state and runs the chosen ones.

    Every action goes through the same methods as the matching button, so
    permissions and the unsaved-changes dialog apply as they do there.
    """

    def __init__(self, app: FlowDashApp):
        self._app = app
        self._ask: t.Callable[[str], None] | None = None
        self.palette = pmui.CommandPalette(
            placeholder=PLACEHOLDER,
            empty_text="No results",
            query_icon="auto_awesome",
            max_results_per_group=20,
            on_open=self.items,
            on_click=self._on_click,
            on_query=self._on_query,
            on_shortcut=self._on_shortcut,
            margin=(0, 8),
            align="center",
            sx=_TRIGGER_SX,
        )
        self.shortcuts_bridge = EditorShortcuts(on_shortcut=self.run)
        self.palette.param.watch(
            lambda event: setattr(self.shortcuts_bridge, "palette_open", bool(event.new)), "open"
        )
        self.palette.param.watch(
            lambda event: setattr(self.shortcuts_bridge, "items_loaded", bool(event.new)), "items"
        )
        self._sync_shortcuts()

    @classmethod
    def install(cls, app: FlowDashApp) -> CommandPaletteController | None:
        """Place a palette in the app shell's search slot; None without a shell."""
        shell = app._shell
        if shell is None:
            return None
        controller = cls(app)
        app._editor.param.watch(controller._sync_shortcuts, ["editable", "read_only", "dashboard"])
        shell.search_slot[:] = [controller.palette]
        return controller

    def _sync_shortcuts(self, *_):
        """Sync the palette's shortcuts list and active edit-mode bindings."""
        editing = self._editing()
        self.shortcuts_bridge.editing = editing
        shortcuts = []
        for entry in SHORTCUTS:
            label = entry["label"]
            if label in _VIEW_SHORTCUT_IDS:
                shortcuts.append({**entry, "id": _VIEW_SHORTCUT_IDS[label]})
            elif editing and label in _EDIT_SHORTCUT_IDS:
                keys: t.Any = (
                    [["Mod", "Shift", "Z"], ["Ctrl", "Y"]] if label == "Redo" else entry["keys"]
                )
                shortcuts.append({**entry, "id": _EDIT_SHORTCUT_IDS[label], "keys": keys})
            else:
                shortcuts.append(entry)
        if self._has_rail_toggle():
            shortcuts.insert(SHORTCUTS.index(PALETTE_SHORTCUT) + 1, RAIL_SHORTCUT)
        self.palette.shortcuts = shortcuts

    def _on_click(self, item: t.Any) -> None:
        command = item.get("id") if isinstance(item, dict) else None
        if isinstance(command, str):
            # Full screen is toggled synchronously inside the browser gesture by
            # _EditorShortcuts so the browser grants native full screen.
            if command == "action:fullscreen":
                return
            self.run(command)

    def _on_query(self, query: str) -> None:
        self.run(f"ask:{query}")

    def _on_shortcut(self, entry: t.Any) -> None:
        name = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(name, str):
            self.run(f"shortcut:{name}")

    @property
    def ask(self) -> t.Callable[[str], None] | None:
        """Called with the query when the user asks the assistant from the palette."""
        return self._ask

    @ask.setter
    def ask(self, ask: t.Callable[[str], None] | None):
        self._ask = ask
        self.palette.query_label = "Ask the assistant" if ask is not None else None

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def _editor(self):
        return self._app._editor

    def _dashboard(self):
        return self._app._current_dashboard

    def _editing(self) -> bool:
        editor = self._editor
        return self._dashboard() is not None and editor.editable and not editor.read_only

    def _canvas_shown(self) -> bool:
        """Whether the dataflow canvas, and the status bar with its view controls, is shown."""
        editor = self._editor
        return (
            editor.editable
            and (
                editor._is_split
                or (
                    editor.mode != "dashboard"
                    and getattr(editor, "surface", "workspace") == "workspace"
                )
            )
            and getattr(editor, "_status_bar", None) is not None
        )

    def _has_rail_toggle(self) -> bool:
        """Whether the page can hide its navigation rail now.

        Below the narrow breakpoint the rail lives in the sidebar drawer and the
        page ignores ``rail_open``, so toggling it there would only change the
        choice remembered for wide screens.
        """
        shell = self._app._shell
        return RAIL_TOGGLE and shell is not None and not shell.narrow

    def _can_edit(self) -> bool:
        dashboard = self._dashboard()
        return dashboard is not None and self._app._dashboard_rights(dashboard)[1]

    # ------------------------------------------------------------------
    # Items
    # ------------------------------------------------------------------

    def items(self) -> list[dict]:
        """Return every entry the palette offers now, in group order."""
        try:
            return [
                *self._dashboard_items(),
                *self._component_items(),
                *self._tile_items(),
                *self._action_items(),
            ]
        except Exception:
            logger.exception("Could not list the command palette's items")
            return self._action_items()

    def _dashboard_items(self) -> list[dict]:
        app = self._app
        if not app._kind_on(DASHBOARD_KIND):
            return []
        current = self._dashboard()
        user_names = app._identity.user_names
        items = []
        dashboards = app.store.list_accessible(app._identity, default_allow=app._default_allow())
        for model in dashboards:
            if current is not None and model.asset_id == current.asset_id:
                description = "Current dashboard"
            elif model.owner in user_names:
                description = "Owned by you"
            else:
                description = f"Shared by {model.owner}"
            items.append(
                {
                    "id": f"dashboard:{model.asset_id}",
                    "group": "Dashboards",
                    "label": model.title,
                    "description": description,
                    "icon": "space_dashboard",
                }
            )
        return items

    def _component_items(self) -> list[dict]:
        editor = self._editor
        adding = self._editing()
        placed = editor._placed_singletons()
        items = []
        for component_id, entry in editor._component_entries.items():
            if not editor._component_offered(component_id):
                continue
            meta = entry.metadata
            if adding and component_id in placed:
                description = "Already on this dashboard"
            elif adding:
                description = "Add to this dashboard"
            else:
                description = meta.description or "Open in the component library"
            items.append(
                {
                    "id": f"component:{component_id}",
                    "group": "Components",
                    "label": entry.title,
                    "description": description,
                    "icon": meta.icon or "widgets",
                    "hint": "Add" if adding else "View",
                    "keywords": " ".join([entry.section, *meta.tags, meta.description or ""]),
                }
            )
            if not adding or component_id in placed:
                continue
            for preset in editor_presets(editor, entry):
                desc = preset.get("description") or ""
                items.append(
                    {
                        "id": f"preset:{preset['key']}:{component_id}",
                        "group": "Components",
                        "label": preset["title"],
                        "description": preset.get("tooltip") or desc or f"Add {entry.title}",
                        "icon": preset.get("icon") or meta.icon or "widgets",
                        "hint": "Add",
                        "keywords": " ".join(
                            [
                                entry.title,
                                entry.section,
                                *meta.tags,
                                *map(str, preset.get("tags") or ()),
                                desc,
                            ]
                        ),
                    }
                )
        return items

    def _tile_items(self) -> list[dict]:
        """Inspect and Expand for each shown tile in view mode, where the tile offers them."""
        editor = self._editor
        if self._dashboard() is None or editor.editable:
            return []
        items = []
        for item in editor._tile_items:
            instance_id = item["instance_id"]
            tile = editor._inspect_tiles.get(instance_id)
            if tile is None or not getattr(tile, "shown", True):
                continue
            title = self._tile_title(item)
            if self._can_inspect(item):
                items.append(
                    {
                        "id": f"inspect:{instance_id}",
                        "group": "On this dashboard",
                        "label": f"Inspect {title}",
                        "description": "Show the data behind the tile",
                        "icon": "data_object",
                    }
                )
            # Tiles framed with a title bar can be expanded to the full window.
            if callable(getattr(tile, "expand", None)):
                items.append(
                    {
                        "id": f"expand:{instance_id}",
                        "group": "On this dashboard",
                        "label": f"Expand {title}",
                        "icon": "open_in_full",
                    }
                )
        return items

    def _tile_title(self, item: dict) -> str:
        instance_title = getattr(self._editor, "_instance_title", None)
        if instance_title is not None:
            return instance_title(item["instance_id"])
        if "placeholder" in item:
            return item["placeholder"].title
        title = item.get("config", {}).get("title")
        if isinstance(title, str) and title:
            return title
        spec = self._editor._component_specs.get(item["component_id"])
        return spec.title if spec is not None else item["instance_id"]

    def _can_inspect(self, item: dict) -> bool:
        editor = self._editor
        if "placeholder" in item or not editor._can_inspect():
            return False
        spec = editor._component_specs.get(item["component_id"])
        return bool(spec and spec.outputs)

    def _action_items(self) -> list[dict]:
        editor = self._editor
        dashboard = self._dashboard()
        actions = []
        if dashboard is not None:
            refreshed = editor._dashboard_bar.refresh_text
            actions.append(
                {
                    "id": "action:refresh",
                    "label": "Refresh all tiles",
                    "description": refreshed or "",
                    "icon": "refresh",
                    "shortcut": ["R"],
                }
            )
            if editor.editable:
                if not editor.read_only:
                    actions.append(
                        {
                            "id": "action:save",
                            "label": "Save dashboard",
                            "description": "Unsaved changes"
                            if editor.dirty
                            else "No unsaved changes",
                            "icon": "save",
                            "shortcut": ["Mod", "S"],
                        }
                    )
                    actions.extend(self._history_items())
                splitting = editor._is_split
                actions.append(
                    {
                        "id": "action:split",
                        "label": "Close split view" if splitting else "Split view",
                        "description": "Hide the dataflow beside"
                        if splitting
                        else "Show the dataflow beside the current view",
                        "icon": "vertical_split",
                        "keywords": "split side by side beside canvas grid layout report explore dataflow",
                        "shortcut": ["S"],
                    }
                )
                if not editor.read_only and editor._tile_items:
                    actions.append(
                        {
                            "id": "action:arrange_canvas",
                            "label": "Arrange dataflow",
                            "description": "Lay out the nodes from sources to views",
                            "icon": "account_tree",
                            "keywords": "arrange layout tidy auto canvas graph nodes",
                        }
                    )
                    actions.append(
                        {
                            "id": "action:arrange_layout",
                            "label": "Arrange layout",
                            "description": "Lay out the tiles by kind for every screen size",
                            "icon": "dashboard",
                            "keywords": "arrange layout tidy auto tiles grid",
                        }
                    )
                if editor.may_move() and self._selected_nodes():
                    count = len(self._selected_nodes())
                    what = "the selected node" if count == 1 else f"the {count} selected nodes"
                    actions.append(
                        {
                            "id": "action:move_to",
                            "label": "Move to…",
                            "description": f"Move {what} to another dashboard or report",
                            "icon": "drive_file_move",
                            "keywords": "move send selection nodes tiles dashboard report",
                        }
                    )
                    actions.append(
                        {
                            "id": "action:copy_to",
                            "label": "Copy to…",
                            "description": f"Copy {what} to another dashboard or report",
                            "icon": "file_copy",
                            "keywords": "copy duplicate selection nodes tiles dashboard report",
                        }
                    )
                actions.extend(self._canvas_view_items())
                actions.append(
                    {
                        "id": "action:view",
                        "label": "Back to view mode",
                        "icon": "visibility",
                        "shortcut": ["Esc"],
                    }
                )
            else:
                if self._can_edit():
                    actions.append(
                        {
                            "id": "action:edit",
                            "label": "Edit dashboard",
                            "icon": "edit",
                            "shortcut": ["E"],
                        }
                    )
                actions.append(
                    {
                        "id": "action:fullscreen",
                        "label": "Exit full screen" if editor.fullscreen else "Full screen",
                        "description": ""
                        if editor.fullscreen
                        else "Show only the tiles and controls",
                        "icon": "fullscreen_exit" if editor.fullscreen else "fullscreen",
                        "shortcut": ["F"],
                        "keywords": "present presentation kiosk wall display maximize",
                    }
                )
            if not editor.read_only:
                actions.append(
                    {
                        "id": "action:settings",
                        "label": "Dashboard settings",
                        "icon": "tune",
                    }
                )
            if (
                dashboard.kind == DASHBOARD_KIND
                and self._app._kind_on(REPORT_KIND)
                and self._app._can_copy_dashboard(dashboard)
            ):
                actions.append(
                    {
                        "id": "action:create_report",
                        "label": "Create report from this dashboard",
                        "description": "A new report with its own copy of the dataflow",
                        "icon": "note_add",
                        "keywords": "create report copy standalone document",
                    }
                )
            elif (
                dashboard.kind == REPORT_KIND
                and self._app._kind_on(DASHBOARD_KIND)
                and self._app._can_copy_dashboard(dashboard)
            ):
                actions.append(
                    {
                        "id": "action:create_dashboard",
                        "label": "Create dashboard from this report",
                        "description": "Its charts as tiles, with its own copy of the dataflow",
                        "icon": "dashboard_customize",
                        "keywords": "create dashboard copy tiles layout",
                    }
                )
        if self._has_rail_toggle():
            shown = self._app._page.rail_open
            actions.append(
                {
                    "id": "action:rail",
                    "label": "Collapse navigation" if shown else "Show navigation",
                    "icon": "keyboard_double_arrow_left"
                    if shown
                    else "keyboard_double_arrow_right",
                    "shortcut": ["Mod", "\\"],
                    "keywords": "rail sidebar menu hide toggle",
                }
            )
        dark = self._app._page.dark_theme
        actions.append(
            {
                "id": "action:theme",
                "label": f"Switch to {'light' if dark else 'dark'} theme",
                "icon": "light_mode" if dark else "dark_mode",
                "keywords": "toggle theme dark light mode",
            }
        )
        if self._app._kind_on(DASHBOARD_KIND):
            actions.append(
                {
                    "id": "action:dashboards",
                    "label": "Dashboards",
                    "description": "All dashboards",
                    "icon": "space_dashboard",
                    "keywords": "all dashboards",
                }
            )
        actions.append(
            {
                "id": "action:home",
                "label": "Browse",
                "description": "Open all assets on Home",
                "icon": "home",
                "keywords": "home browse launcher",
            }
        )
        return [{**action, "group": "Actions"} for action in actions]

    def _canvas_view_items(self) -> list[dict]:
        """Offer the status bar's previews and collapse-all toggles and the palette's fold, on the canvas."""
        if not self._canvas_shown():
            return []
        editor = self._editor
        bar = editor._status_bar
        shown = bar.preview_toggle.value
        items = [
            {
                "id": "action:previews",
                "label": "Hide node previews" if shown else "Show node previews",
                "description": "Values on the dataflow canvas, for this session",
                "icon": "preview",
                "shortcut": ["P"],
                "keywords": "preview previews values canvas nodes cards dataflow",
            }
        ]
        if editor._node_cards():
            collapsed = bar.collapse_toggle.value
            items.append(
                {
                    "id": "action:collapse_all",
                    "label": "Expand all nodes" if collapsed else "Collapse all nodes",
                    "icon": "unfold_more" if collapsed else "unfold_less",
                    "shortcut": ["C"],
                    "keywords": "collapse expand fold unfold all nodes cards canvas dataflow",
                }
            )
        if editor._side_panel.visible:
            folded = not editor._palette_drawer.open
            items.append(
                {
                    "id": "action:palette",
                    "label": "Show components" if folded else "Hide components",
                    "description": "Open the component palette and search it"
                    if folded
                    else "Fold the component palette, giving the canvas its width",
                    "icon": "keyboard_double_arrow_right"
                    if folded
                    else "keyboard_double_arrow_left",
                    "keywords": "palette components drawer sidebar add search fold collapse",
                    **({"shortcut": ["/"]} if folded else {}),
                }
            )
        return items

    def _history_items(self) -> list[dict]:
        """Undo and Redo, while there is something to undo or redo."""
        editor = self._editor
        items = []
        if editor.can_undo:
            items.append(
                {
                    "id": "action:undo",
                    "label": "Undo",
                    "description": editor.edit_history.undo_label,
                    "icon": "undo",
                    "shortcut": ["Mod", "Z"],
                    "keywords": "undo revert back history",
                }
            )
        if editor.can_redo:
            items.append(
                {
                    "id": "action:redo",
                    "label": "Redo",
                    "description": editor.edit_history.redo_label,
                    "icon": "redo",
                    "shortcut": ["Mod", "Shift", "Z"],
                    "keywords": "redo again forward history",
                }
            )
        return items

    def _step_history(self, action: str):
        """Undo or redo, importing the components the version needs off the event loop first."""
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            self._apply_step(action)
            return

        async def step():
            editor = self._editor
            from panel_flowdash.history import components_of

            target = editor.edit_history.step_value(action)
            if target is not None:
                await editor.ensure_components_loaded_async(components_of(target))
            # Applied locked to avoid the unlocked hold race fixed in holoviz/panel#9117.
            pn.state.execute(functools.partial(self._apply_step, action), schedule=True)

        pn.state.execute(step)

    @pn.io.hold()
    def _apply_step(self, action: str):
        from panel_flowdash.history import HistoryBusy

        editor = self._editor
        try:
            done = editor.undo() if action == "undo" else editor.redo()
        except (PermissionError, HistoryBusy) as exc:
            editor._notify("warning", error_text(exc), duration=5000)
            return
        if not done:
            editor._notify("info", f"Nothing to {action}.", duration=2000)

    # ------------------------------------------------------------------
    # Running items
    # ------------------------------------------------------------------

    def run(self, command: str):
        """Run the item or shortcut with id *command*, if it applies now."""
        # The app module imports this one, so its route constants are imported here.
        from panel_flowdash.app import ASSET_ROUTE_PREFIX

        kind, _, value = command.partition(":")
        if kind == "shortcut" and value == "deselect":
            self._clear_selection()
        elif kind == "shortcut" and value == "escape":
            # Escape closes one thing at a time: a selection, wherever it is
            # shown, before it leaves edit mode.
            if not self._clear_selection():
                self.run("shortcut:view")
        elif kind == "shortcut":
            # A shortcut only does what the palette would offer in this state.
            if value in _SHORTCUT_ACTIONS and any(
                item["id"] == f"action:{value}" for item in self._action_items()
            ):
                self._run_action(value)
        elif kind == "dashboard":
            self._navigate(f"{ASSET_ROUTE_PREFIX}{value}")
        elif kind == "component":
            self._run_component(value)
        elif kind == "preset":
            key, _, component_id = value.partition(":")
            self._run_preset(component_id, key)
        elif kind == "inspect":
            self._inspect(value)
        elif kind == "expand":
            tile = self._editor._inspect_tiles.get(value)
            if tile is not None and callable(getattr(tile, "expand", None)):
                tile.expand()
        elif kind == "action":
            self._run_action(value)
        elif kind == "ask" and self._ask is not None:
            self._ask(value)

    def _clear_selection(self) -> bool:
        """Clear the selection on the canvas and the tile grid; return whether there was one.

        Escape sends ``deselect`` while a node or connection is selected on
        the canvas, so it deselects what was clicked last, as on other
        canvases, instead of leaving edit mode, and ``escape`` otherwise,
        which leaves edit mode only when nothing is selected elsewhere,
        e.g. a tile in the Layout tab.
        """
        return self._editor.editable and self._editor._clear_selection()

    def _navigate(self, path: str):
        self._app._on_nav_click({"path": path})

    def _run_component(self, component_id: str):
        editor = self._editor
        if component_id not in editor._component_entries:
            return
        if self._editing():
            editor._add_from_ui(component_id)
        else:
            from panel_flowdash.app import COMPONENTS_ROUTE

            self._navigate(COMPONENTS_ROUTE)

    def _run_preset(self, component_id: str, key: str):
        editor = self._editor
        entry = editor._component_entries.get(component_id)
        if entry is None or not self._editing() or not editor._component_offered(component_id):
            return
        preset = next((p for p in editor_presets(editor, entry) if p["key"] == key), None)
        if preset is not None:
            editor._add_from_ui(component_id, config=preset["config"])

    def _inspect(self, instance_id: str):
        editor = self._editor
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        tile = editor._inspect_tiles.get(instance_id)
        if item is None or tile is None or editor.editable or not self._can_inspect(item):
            return
        editor._on_inspect_clicked(instance_id, tile, None)

    def _selected_nodes(self) -> list[str]:
        editor = self._app._editor
        present = {item["instance_id"] for item in editor._tile_items}
        selected = (editor._flow.selection or {}).get("nodes") or ()
        return [iid for iid in selected if iid in present]

    def _run_action(self, action: str):
        app, editor = self._app, self._editor
        dashboard = self._dashboard()
        if action == "theme":
            app._page.dark_theme = not app._page.dark_theme
        elif action == "dashboards":
            if app._kind_on(DASHBOARD_KIND):
                self._navigate(f"/{DASHBOARDS_ROUTE}")
        elif action == "home":
            self._navigate(app._launcher_path())
        elif action == "rail" and self._has_rail_toggle():
            app._page.rail_open = not app._page.rail_open
        elif dashboard is None:
            return
        elif action == "refresh":
            editor.trigger_refresh()
        elif action == "edit" and not editor.editable and self._can_edit():
            editor._dashboard_bar.request_mode("edit")
        elif action == "view" and editor.editable:
            editor._dashboard_bar.request_mode("view")
        elif action == "split" and editor.editable:
            editor.toggle_split()
        elif action == "palette" and self._canvas_shown() and editor._side_panel.visible:
            editor.toggle_palette()
        elif action == "previews" and self._canvas_shown():
            editor._status_bar.toggle_previews()
        elif action == "collapse_all" and self._canvas_shown():
            editor._status_bar.toggle_collapse_all()
        elif action == "arrange_canvas" and editor.editable and not editor.read_only:
            editor.arrange_canvas()
        elif action == "arrange_layout" and editor.editable and not editor.read_only:
            editor.arrange_layout()
        elif action in ("move_to", "copy_to") and editor.may_move() and self._selected_nodes():
            editor.offer_move(self._selected_nodes(), "move" if action == "move_to" else "copy")
        elif action == "save" and editor.editable:
            app._save_current_dashboard()
        elif action in ("undo", "redo") and editor.editable and not editor.read_only:
            self._step_history(action)
        elif action == "fullscreen" and not editor.editable:
            editor.fullscreen = not editor.fullscreen
        elif action == "settings" and not editor.read_only:
            editor._settings_button.clicks += 1
        elif action == "create_report":
            app._open_create_report_dialog()
        elif action == "create_dashboard":
            app._open_create_dashboard_dialog()
