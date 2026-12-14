"""The optional frame, title and actions of a dashboard tile in view mode."""

from __future__ import annotations

import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import Child

from panel_flowdash.ui.flush_tables import FLUSH_TABLES_CLASS, FRAME_SURFACE
from panel_flowdash.ui.tokens import SPACE, SURFACE_CARD
from panel_flowdash.ui.waiting import WaitingPlaceholder
from panel_flowdash.ui.warning_note import WarningNote

from .compiled import DIST_PATH, CompiledComponent

if t.TYPE_CHECKING:
    from collections.abc import Callable

    from panel.viewable import Viewable

# Each tile carries a unique CSS class with this prefix, so a tile can be found on the page.
TILE_KEY_PREFIX = "flowdash-tile-key-"

#: The CSS class of a view's own heading. An untitled tile whose view opens
#: with it floats its notes beside the heading rather than above the view; the
#: heading keeps ``var(--fd-tile-corner-width)`` free on its right for them,
#: e.g. with :data:`VIEW_HEADING_STYLESHEET`.
VIEW_HEADING_CLASS = "flowdash-view-heading"

#: Keeps the corner of an untitled tile free for its notes, on the element marked
#: with :data:`VIEW_HEADING_CLASS`: a long heading wraps rather than running under them.
VIEW_HEADING_STYLESHEET = (
    ":host { box-sizing: border-box; padding-right: var(--fd-tile-corner-width, 0px); }"
)

# How far below the tile's top edge an untitled tile's notes float.
_NOTES_TOP = 6

# The size of a note's icon, and the room the notes of an untitled tile keep from its hover actions.
# NOTE_SX in tile.jsx draws notes at this size; change both together.
_NOTE_SIZE = 22
_NOTE_GAP = 2
# How much lower an untitled tile's notes sit while the tiles are arranged, below the grid's drag handle.
_HANDLE_ROOM = 18
# The height of the tallest note, a warning note's button.
_NOTES_HEIGHT = 24

# The frame is drawn only in view mode; while arranging, TileGrid draws its own
# card around the tile, so the tile must not add a second border. Every tile
# keeps the frame's transparent border and inset, framed or not and in either
# mode, so the content of unframed tiles lines up with the content of cards and
# does not move when the frame comes and goes. Unless titles
# are shown, the actions take no row: they float over the top-right corner, so
# the content starts at the top edge, and appear on hover or when keyboard focus
# is inside the tile. They stay focusable while transparent so Tab reaches and
# reveals them.
_TILE_CSS = """
.fd-tile {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  position: relative;
  width: 100%;
}
.flowdash-tile-header {
  align-items: center;
  box-sizing: border-box;
  display: flex;
  flex: none;
  min-width: 0;
}
.flowdash-tile-header[hidden] {
  display: none !important;
}
/* Reachable while the floating bar is transparent, as Bokeh's hosts were. */
.flowdash-tile-header button {
  pointer-events: auto;
}
.flowdash-tile-titles {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}
.flowdash-tile-filters {
  align-items: center;
  display: flex;
  flex: none;
  flex-wrap: nowrap;
  gap: NOTE_GAPpx;
}
.flowdash-tile-body {
  box-sizing: border-box;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}
:host {
  FRAME_SURFACE: var(--fd-surface-page, var(--mui-palette-background-default));
  border: 1px solid transparent;
  border-radius: 12px;
  box-sizing: border-box;
  /* A warning note shows its label only on a tile wide enough for it. */
  container-type: inline-size;
  /* The grid bounds resizing by min_width; a responsive band narrower than it,
     e.g. two to a row on a phone, still keeps the tile inside its cell. */
  min-width: 0 !important;
}
/* Panel repeats min_width inline on the root it renders the tile into. That bound
   is for TileGrid's row shares and includes the gutter (see grid_width_bounds),
   so it must not widen the tile past its cell. */
.tile {
  min-width: 0 !important;
}
:host(.flowdash-tile-framed) {
  FRAME_SURFACE: SURFACE_CARD;
  background-color: SURFACE_CARD;
  border: 1px solid var(--mui-palette-divider, rgba(0, 0, 0, 0.12));
  border-radius: 12px;
  box-sizing: border-box;
}
:host(.flowdash-tile-floating) {
  position: relative;
}
:host(.flowdash-tile-floating) .flowdash-tile-header {
  background-color: SURFACE_CARD;
  border: 1px solid var(--mui-palette-divider, rgba(0, 0, 0, 0.12));
  border-radius: 8px;
  opacity: 0;
  pointer-events: none;
  position: absolute !important;
  right: 4px;
  top: 4px;
  transition: opacity 120ms;
  width: auto !important;
  z-index: 20;
}
:host(.flowdash-tile-stale) {
  position: relative;
}
/* Behind a closed gate: neither the red of a failure nor the amber of stale. */
:host(.flowdash-tile-skipped) {
  outline: 1.5px dashed var(--mui-palette-text-secondary, #666);
  outline-offset: -1.5px;
  background-image: repeating-linear-gradient(
    135deg, transparent 0 8px,
    color-mix(in srgb, var(--mui-palette-text-secondary, #666) 9%, transparent) 8px 9px);
}
/* The room the notes floating in an untitled tile's corner take, which a compact view,
   e.g. a KPI, keeps free beside its first line. */
:host(.flowdash-tile-notes-float.flowdash-tile-noted) {
  --fd-tile-corner-width: calc(6px + var(--fd-tile-notes-width, 0px));
}
@container (max-width: 239.98px) {
  :host(.flowdash-tile-notes-float.flowdash-tile-noted) {
    --fd-tile-corner-width: calc(
      6px + var(--fd-tile-notes-narrow-width, var(--fd-tile-notes-width, 0px))
    );
  }
}
/* An untitled tile's notes sit in its top-right corner; its hover actions open left of them. */
:host(.flowdash-tile-notes-float) .flowdash-tile-filters {
  position: absolute !important;
  right: 6px;
  top: NOTES_TOPpx;
  width: auto !important;
  z-index: 19;
}
:host(.flowdash-tile-floating.flowdash-tile-noted) .flowdash-tile-header {
  right: calc(6px + var(--fd-tile-notes-width, 0px));
}
@container (max-width: 239.98px) {
  :host(.flowdash-tile-floating.flowdash-tile-noted) .flowdash-tile-header {
    right: calc(6px + var(--fd-tile-notes-narrow-width, var(--fd-tile-notes-width, 0px)));
  }
}
/* Shown over the view's top-left corner while its result does not match its spec in the code panel. */
.flowdash-tile-stale-mark {
  left: 8px;
  pointer-events: none;
  position: absolute !important;
  top: 8px;
  width: auto !important;
  z-index: 19;
}
:host(.flowdash-tile-floating:hover) .flowdash-tile-header,
:host(.flowdash-tile-floating:focus-within) .flowdash-tile-header {
  opacity: 1;
  pointer-events: auto;
}
""".replace("NOTES_TOP", str(_NOTES_TOP)).replace("NOTE_GAP", str(_NOTE_GAP))
_TILE_CSS = _TILE_CSS.replace("FRAME_SURFACE", FRAME_SURFACE).replace("SURFACE_CARD", SURFACE_CARD)

_STATUS = {
    "failed": ("Failed", "error"),
    "waiting": ("Waiting", "warning"),
    "pending": ("Updating", "info"),
    "skipped": ("Skipped", "secondary"),
}


#: What the marker of a tile whose result does not match its spec says, by state.
_STALE = {"draft": "Not run", "running": "Running…"}

# The room inside a tile around its title bar and its view, the same for every kind of tile.
_PAD = SPACE[4]
_HEADER_MARGIN = [_PAD, _PAD, SPACE[2], _PAD]


def resolve_framed(tile: bool | None, component: bool | None, dashboard: bool) -> bool:
    """Return whether a tile is framed: its own option, else its component's hint, else the dashboard's."""
    if tile is not None:
        return tile
    if component is not None:
        return component
    return dashboard


def status_chip_sx(color: str) -> dict:
    """Style a small tinted chip with a leading dot, readable in light and dark mode.

    ``statusSx`` in ``tile.jsx`` draws the same chip; change both together.
    """
    main = f"var(--mui-palette-{color}-main)"
    return {
        "alignItems": "center",
        "bgcolor": f"color-mix(in srgb, {main} 16%, transparent)",
        "borderRadius": "12px",
        "color": "text.primary",
        "display": "inline-flex",
        "fontSize": "0.75rem",
        "fontWeight": 500,
        "gap": "8px",
        "lineHeight": "20px",
        "px": 1,
        "whiteSpace": "nowrap",
        "&::before": {
            "bgcolor": f"{color}.main",
            "borderRadius": "50%",
            "content": '""',
            "height": 8,
            "width": 8,
        },
    }


def _opens_with_heading(view: t.Any) -> bool:
    """Whether *view* opens with its own heading, marked with :data:`VIEW_HEADING_CLASS`.

    The heading is *view* itself or, going down through columns, the first
    element of one. The placeholder a gated view shows while it waits for its
    inputs is passed over: the notes float beside its centred message.
    """
    while True:
        if VIEW_HEADING_CLASS in (getattr(view, "css_classes", None) or ()):
            return True
        if not isinstance(view, (pn.Column, pmui.Column)):
            return False
        objects = [o for o in view.objects if not isinstance(o, WaitingPlaceholder)]
        if not objects:
            return False
        view = objects[0]


class UnshownView(pn.layout.Spacer):
    """The stand-in for the view of a hidden tile until it is shown, see ``FlowDash._unshown_view``."""


class Tile(CompiledComponent):
    """A component's view in a frame with a title bar, drawn as one component around the view.

    The title bar holds an optional title and subtitle (FlowDash's own
    tiles set no subtitle), a status chip and the tile actions: Inspect,
    Expand (a full-screen dialog of the tile) and a More menu with what has
    no button of its own (Show in editor, How was this made?), which is
    left out when it would be empty. :meth:`set_style` chooses whether the
    tile is a framed card and whether it shows its title. Only a titled
    card gives the title bar a row; otherwise the bar floats over the
    tile's top-right corner on hover or keyboard focus and takes no space.
    Callers choose which actions apply with :meth:`set_actions` and react to
    them through ``on_inspect``, ``on_show_in_editor`` and ``on_how_made``.

    The chrome is data rendered in the browser: only the view (``object``),
    a warning note and, once the tile was expanded, its dialog are models
    of their own. Hover and the open menu stay in the browser; Python hears
    about Inspect, Expand and the menu's items.

    ``title`` may be a reactive expression; ``label`` is the plain name the
    actions' accessible names and the expand dialog use. ``view`` is the
    wrapped view; the tile only moves it into the expand dialog and back, so
    it is never re-created. An untitled tile keeps room above its view for
    the notes floating in its corner, unless it is ``compact``, like a KPI,
    whose short centred view they do not cover, or its view opens with a
    heading of its own (see :data:`VIEW_HEADING_CLASS`), beside which they sit.
    """

    object = Child(allow_None=True, doc="The view in the body, or None while it is expanded.")

    warning = Child(allow_None=True, doc="The WarningNote among the notes, if any.")

    dialog = Child(allow_None=True, doc="The full-screen dialog, made on the first expand.")

    title = param.String(
        default="", allow_None=True, doc="The title, shown when the tile is titled; may be a ref."
    )

    subtitle = param.String(default="")

    label = param.String(default="", doc="The plain name the actions' accessible names use.")

    titled = param.Boolean(default=False, doc="Whether the title bar takes a row with the title.")

    chrome = param.Boolean(default=True, doc="Whether the actions show (not while arranging).")

    row_limit = param.Number(
        default=None, doc="Maximum width in pixels when the whole row can compact."
    )

    status_color = param.String(
        default=None, allow_None=True, doc="The status chip's color, or None for no chip."
    )

    status_label = param.String(default="")

    stale = param.String(default=None, allow_None=True, doc="The stale mark's text, or None.")

    inspectable = param.Boolean(default=False, doc="Whether the Inspect button shows.")

    menu = param.List(default=[], doc="The More menu's items: label, icon and action.")

    notes = param.List(
        default=[],
        doc="The notes: kind, label, icon, description and classes; kind 'warning' places `warning`.",
    )

    header_margin = param.List(default=[0, 0, 0, 0], doc="The title bar's margin in px.")

    notes_margin = param.List(default=[0, 0, 0, 0], doc="The notes' margin in px.")

    body_margin = param.List(default=[_PAD] * 4, doc="The room around the view in px.")

    expanded = param.Boolean(default=False, doc="Whether the view is shown in the dialog.")

    _bundle = DIST_PATH / "Tile.bundle.js"

    _esm = "tile.jsx"

    def __init__(
        self,
        view: Viewable,
        *,
        title: t.Any,
        label: str,
        subtitle: str | None = None,
        on_inspect: Callable[[], None] | None = None,
        on_show_in_editor: Callable[[], None] | None = None,
        on_how_made: Callable[[], None] | None = None,
        on_node_action: Callable[[str], None] | None = None,
        on_comments: Callable[[], None] | None = None,
        compact: bool = False,
        **params,
    ):
        params.setdefault("css_classes", ["flowdash-tile"])
        # The tile is the table's only frame.
        params["css_classes"] = [*params["css_classes"], FLUSH_TABLES_CLASS]
        params.setdefault("sizing_mode", "stretch_both")
        params.setdefault("margin", 0)
        params["stylesheets"] = [_TILE_CSS, *params.get("stylesheets", [])]
        super().__init__(object=view, title=title, subtitle=subtitle or "", label=label, **params)
        self.view = view
        self.compact = compact
        self._headed = _opens_with_heading(view)
        self.on_inspect = on_inspect
        self.on_show_in_editor = on_show_in_editor
        self.on_how_made = on_how_made
        self.on_node_action = on_node_action
        self.on_comments = on_comments
        self._comments = 0
        self._commentable = False
        self._show_in_editor = False
        self._how_made = False
        self._node_actions: tuple[tuple[str, str, str | None], ...] = ()
        self._provenance: t.Any = (None, None)
        self._provenance_note: dict | None = None
        self._arranging = False
        self._framed = True
        self._titled = False
        self._filter_notes: tuple = ((), "", "")
        self._sync_menu()
        self._sync_style()

    @property
    def shown(self) -> bool:
        """Whether the tile wraps its view rather than the stand-in of a hidden tile."""
        return not isinstance(self.view, UnshownView)

    @property
    def framed(self) -> bool:
        return self._framed

    def set_chrome(self, shown: bool):
        """Show the frame and actions (view mode), or leave both to the grid (arranging)."""
        self._arranging = not shown
        self._sync_style()

    def set_style(self, *, framed: bool, titled: bool):
        """Draw the tile as a framed card or unframed, with or without its title."""
        self._framed = framed
        self._titled = titled
        self._sync_style()

    def _sync_style(self):
        shown = not self._arranging
        titled = self._titled and self._framed
        noted = bool(self.notes)
        keep = {
            "flowdash-tile-framed",
            "flowdash-tile-floating",
            "flowdash-tile-noted",
            "flowdash-tile-notes-float",
        }
        classes = [c for c in self.css_classes if c not in keep]
        if shown and self._framed:
            classes.append("flowdash-tile-framed")
        if shown and not titled:
            classes.append("flowdash-tile-floating")
        if noted:
            classes.append("flowdash-tile-noted")
        if not titled:
            classes.append("flowdash-tile-notes-float")
        icons = sum(1 for n in self.notes if n["kind"] != "warning")
        warning = self.warning if noted else None
        width = icons * _NOTE_SIZE + max(0, icons - 1) * _NOTE_GAP + 4 if noted else 0
        wide = narrow = f"{width}px"
        if warning is not None:
            gap = _NOTE_GAP if icons else 0
            wide = f"calc({width + gap}px + {warning.estimated_width})"
            narrow = f"{width + gap + 24}px"
        styles = {
            **(self.styles or {}),
            "--fd-tile-notes-width": wide,
            "--fd-tile-notes-narrow-width": narrow,
        }
        update: dict[str, t.Any] = {
            "chrome": shown,
            "titled": titled,
            "header_margin": _HEADER_MARGIN if titled else [0, 0, 0, 0],
            **self._margins(titled, noted),
        }
        if classes != self.css_classes:
            update["css_classes"] = classes
        if styles != self.styles:
            update["styles"] = styles
        self.param.update({k: v for k, v in update.items() if getattr(self, k) != v})

    def _margins(self, titled: bool, noted: bool) -> dict[str, list[int]]:
        # Beside the title in its header, or floating in the top-right corner, below
        # the grid's drag handle while the tiles are arranged.
        below = _HANDLE_ROOM if self._arranging else 0
        notes = [0, 4, 0, 8] if titled else [below, 0, 0, 0]
        if titled:
            top = 0
        elif noted and self._headed:
            # The notes sit beside the heading, which keeps their corner free, wherever the handle puts them.
            top = _PAD + below
        elif noted and not self.compact:
            # Floating notes would cover the top of the view, e.g. a table's header.
            top = _NOTES_TOP + below + _NOTES_HEIGHT + _NOTE_GAP
        else:
            top = _PAD
        body = [top, _PAD, _PAD, _PAD]
        return {"notes_margin": notes, "body_margin": body}

    def set_actions(
        self,
        *,
        inspect: bool,
        show_in_editor: bool,
        how_made: bool = False,
        node_actions: t.Sequence[tuple[str, str, str | None]] = (),
    ):
        """Offer Inspect, Show in editor and How was this made? only where they apply to the current viewer.

        *node_actions* are the registered node actions offered, as ``(key,
        label, icon)``, which go to the More menu and call ``on_node_action``
        with their key.
        """
        self._show_in_editor = show_in_editor
        self._how_made = how_made
        self._node_actions = tuple(node_actions)
        self.inspectable = inspect
        self._sync_menu()

    def set_comments(self, count: int, *, offer: bool):
        """Show *count* open comment threads on the tile, and offer Comment in its menu if *offer*.

        The count is a note that opens the tile's comments; both call ``on_comments``.
        """
        changed = count != self._comments
        self._comments = count
        if offer != self._commentable:
            self._commentable = offer
            self._sync_menu()
        if changed:
            self._render_notes()

    def set_status(self, status: str | None, detail: str | None = None):
        """Show the 'failed', 'waiting', 'pending' or 'skipped' chip, or none.

        A skipped tile's chip reads *detail*, the gate's reason, and the tile
        is drawn dashed and hatched.
        """
        classes = [c for c in self.css_classes if c != "flowdash-tile-skipped"]
        if status == "skipped":
            classes.append("flowdash-tile-skipped")
        update: dict[str, t.Any] = {}
        if classes != self.css_classes:
            update["css_classes"] = classes
        if status is None:
            update["status_color"] = None
        else:
            label, color = _STATUS[status]
            if status == "skipped" and detail:
                label = detail
            update.update(status_color=color, status_label=label)
        self.param.update(update)

    def set_stale(self, stale: str | None):
        """Mark the tile while its result does not match its spec: a ``"draft"`` not run, or ``"running"``."""
        classes = [c for c in self.css_classes if c != "flowdash-tile-stale"]
        if stale is not None:
            classes.append("flowdash-tile-stale")
        update: dict[str, t.Any] = {"stale": None if stale is None else _STALE[stale]}
        if classes != self.css_classes:
            update["css_classes"] = classes
        self.param.update(update)

    @property
    def provenance(self) -> tuple[t.Any, t.Any]:
        """The provenance label and the warning the tile shows, as :meth:`set_provenance` set them."""
        return self._provenance

    def set_provenance(self, provenance: t.Any, warning: t.Any = None):
        """Show where the view's numbers come from as a quiet chip, and a warning about them, before its filter notes.

        *provenance* is the :class:`~panel_flowdash.node_actions.Provenance`
        label shown now (in edit mode, or as the editor's
        ``provenance_labels`` says) or None, and *warning* the warning about
        the numbers, which is always shown, as a :class:`WarningNote`, or None.
        """
        if (provenance, warning) == self._provenance:
            return
        self._provenance = (provenance, warning)
        if provenance is None:
            self._provenance_note = None
        else:
            from panel_flowdash.ui.provenance import provenance_chip_params

            params = provenance_chip_params(provenance)
            self._provenance_note = {
                "kind": "provenance",
                "label": params["label"],
                "icon": params["icon"],
                "description": params["description"] or "",
                "classes": params["css_classes"],
            }
        if warning is None:
            note = None
        else:
            kind = (warning.kind or "other").replace(" ", "-")
            note = WarningNote(
                label=warning.label,
                detail=warning.detail,
                icon=warning.icon or "warning",
                margin=0,
                align="center",
                css_classes=["flowdash-provenance-warning", f"flowdash-provenance-{kind}"],
            )
        self.warning = note
        self._render_notes()

    def set_filters(self, chips=(), hint: str = "", detail: str = ""):
        """Note the Filter nodes feeding the view, ``(instance_id, title)``, and *hint*.

        The filters share one filter icon, which names them on hover.

        *hint* says which active global filters do not reach the view, e.g.
        "Not filtered by State", and *detail* why, as its tooltip.
        """
        notes = (tuple(chips), hint, detail)
        if notes == self._filter_notes:
            return
        self._filter_notes = notes
        self._render_notes()

    def _render_notes(self):
        chips, hint, detail = self._filter_notes
        notes = [n for n in (self._provenance_note,) if n is not None]
        if self.warning is not None:
            notes.append({"kind": "warning"})
        if chips:
            titles = ", ".join(title for _, title in chips)
            notes.append(
                {
                    "kind": "filter",
                    "label": titles,
                    "icon": "filter_alt",
                    "description": f"Filtered by {titles}",
                    "classes": ["flowdash-tile-filter-chip"],
                }
            )
        if self._comments and self.on_comments is not None:
            label = f"{self._comments} open comment{'s' if self._comments != 1 else ''}"
            notes.append(
                {
                    "kind": "comments",
                    "label": label,
                    "icon": "chat_bubble_outline",
                    "count": self._comments,
                    "description": label,
                    "action": "comments",
                    "classes": ["flowdash-tile-comments"],
                }
            )
        if hint:
            notes.append(
                {
                    "kind": "hint",
                    "label": hint,
                    "icon": "filter_alt_off",
                    "description": f"{hint}: {detail}" if detail else hint,
                    "classes": ["flowdash-tile-filter-hint"],
                }
            )
        if notes != self.notes:
            self.notes = notes
        self._sync_style()

    def expand(self, _event=None):
        """Show the tile's view in a full-screen dialog until the dialog closes."""
        if self.expanded or not self.shown:
            return
        if self.dialog is None:
            self.dialog = pmui.Dialog(
                title=self.label,
                full_screen=True,
                show_close_button=True,
                close_on_click=True,
                open=False,
            )
            self.dialog.param.watch(self._on_dialog_open, "open")
        self.param.update(object=None, expanded=True)
        self.dialog.param.update(objects=[self.view], open=True)

    def set_view(self, view: Viewable):
        """Wrap *view* in place of the current view, e.g. a hidden tile's once it is shown."""
        if view is self.view:
            return
        if self.expanded:
            self.dialog.open = False
        self.view = view
        self._headed = _opens_with_heading(view)
        self.object = view
        self._sync_style()

    def show_in_place(self, view: Viewable):
        """Show *view* inside the loading placeholder the tile shows, see `view_loading`.

        The placeholder stays the tile's child: a child replaced right after
        the page rendered the tile was at times never drawn in the browser.
        """
        holder = self.object
        holder.param.update(
            objects=[view],
            css_classes=[],
            min_height=None,
            sizing_mode=getattr(view, "sizing_mode", None) or "stretch_width",
        )
        self.view = view
        self._headed = _opens_with_heading(view)
        self._sync_style()

    def _on_dialog_open(self, event):
        if event.new:
            return
        self.dialog.objects = []
        self.param.update(object=self.view, expanded=False)

    def _on_inspect(self, _event=None):
        if self.on_inspect is not None:
            self.on_inspect()

    def _sync_menu(self):
        # Inspect and Expand have buttons of their own, so the menu only holds the rest.
        items = []
        if self._show_in_editor:
            items.append({"label": "Show in editor", "icon": "account_tree", "action": "editor"})
        if self._how_made:
            items.append(
                {"label": "How was this made?", "icon": "manage_search", "action": "how_made"}
            )
        if self._commentable and self.on_comments is not None:
            items.append({"label": "Comment", "icon": "add_comment", "action": "comment"})
        items.extend(
            {"label": label, "icon": icon, "action": f"node:{key}"}
            for key, label, icon in self._node_actions
        )
        if items != self.menu:
            self.menu = items

    def _on_menu(self, item):
        action = item.get("action") if isinstance(item, dict) else None
        if action == "editor" and self.on_show_in_editor is not None:
            self.on_show_in_editor()
        elif action == "how_made" and self.on_how_made is not None:
            self.on_how_made()
        elif action == "comment" and self.on_comments is not None:
            self.on_comments()
        elif (
            isinstance(action, str)
            and action.startswith("node:")
            and self.on_node_action is not None
        ):
            self.on_node_action(action.removeprefix("node:"))

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        # Only what the tile offers runs, whatever the browser sends.
        kind = msg.get("type")
        if not self.chrome:
            return
        if kind == "inspect" and self.inspectable:
            self._on_inspect()
        elif kind == "expand":
            self.expand()
        elif kind == "note":
            action = msg.get("action")
            if action == "comments" and any(n.get("action") == action for n in self.notes):
                if self.on_comments is not None:
                    self.on_comments()
        elif kind == "menu":
            action = msg.get("action")
            if action in {item["action"] for item in self.menu}:
                self._on_menu({"action": action})


def tile_code_loader() -> Viewable:
    """Return a hidden grid holding a tile, for a page to load the code of both with it.

    The browser otherwise fetches that code from the server once it first
    shows a dashboard's grid, while loading the dashboard keeps the server
    busy, so the grid would only appear once the dashboard has loaded.
    """
    from panel_tiles import TileGrid

    return TileGrid(
        # Not a "flowdash-tile", which is how the page finds the dashboard's tiles.
        objects=[
            Tile(pn.Spacer(width=0, height=0), title="", label="", css_classes=["fd-tile-code"])
        ],
        width=0,
        height=0,
        margin=0,
        visible=False,
        css_classes=["fd-tile-code"],
    )
