"""The optional frame, title and actions of a dashboard tile in view mode."""

from __future__ import annotations

import typing as t

import panel as pn
import panel_material_ui as pmui

from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.waiting import WaitingPlaceholder
from panel_flowdash.ui.warning_note import WarningNote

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
:host {
  border: 1px solid transparent;
  border-radius: 12px;
  box-sizing: border-box;
  /* A warning note shows its label only on a tile wide enough for it. */
  container-type: inline-size;
  /* The grid bounds resizing by min_width; a responsive band narrower than it,
     e.g. two to a row on a phone, still keeps the tile inside its cell. */
  min-width: 0 !important;
}
:host(.flowdash-tile-framed) {
  background-color: var(--mui-palette-background-paper, var(--panel-surface-color, #fff));
  border: 1px solid var(--mui-palette-divider, rgba(0, 0, 0, 0.12));
  border-radius: 12px;
  box-sizing: border-box;
}
:host(.flowdash-tile-floating) {
  position: relative;
}
:host(.flowdash-tile-floating) .flowdash-tile-header {
  background-color: var(--mui-palette-background-paper, var(--panel-surface-color, #fff));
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
""".replace("NOTES_TOP", str(_NOTES_TOP))

_STATUS = {
    "failed": ("Failed", "error"),
    "waiting": ("Waiting", "warning"),
    "pending": ("Updating", "info"),
    "skipped": ("Skipped", "secondary"),
}

# The size of a note's icon, and the room the notes of an untitled tile keep from its hover actions.
_NOTE_SIZE = 22
_NOTE_GAP = 2
# How much lower an untitled tile's notes sit while the tiles are arranged, below the grid's drag handle.
_HANDLE_ROOM = 18
# The height of the tallest note, a warning note's button.
_NOTES_HEIGHT = 24

#: What the marker of a tile whose result does not match its spec says, by state.
_STALE = {"draft": "Not run", "running": "Running…"}

# Tile notes (filters, provenance) are quiet icons with their text as the tooltip, so they take
# no line of their own; the label stays for screen readers.
_NOTE_SX = {
    "height": _NOTE_SIZE,
    "width": _NOTE_SIZE,
    "border": "none",
    "backgroundColor": "transparent",
    "color": "text.secondary",
    "cursor": "default",
    "&.MuiChip-clickable:hover, &.MuiChip-clickable:active": {"backgroundColor": "transparent"},
    "& .MuiTouchRipple-root": {"display": "none"},
    "& .MuiChip-label": {
        "position": "absolute",
        "width": "1px",
        "height": "1px",
        "padding": 0,
        "overflow": "hidden",
        "clip": "rect(0 0 0 0)",
        "whiteSpace": "nowrap",
    },
    "& .MuiChip-icon": {"fontSize": 18, "color": "text.secondary", "m": 0},
}
# The notes take their own width beside a tile's title, not the stretched width of a row.
_NOTES_CSS = ":host { width: auto !important; }"
# A flex wrapper, so the chip is not laid out on a text line taller than itself.
_NOTE_CSS = ".chip { display: flex; }"

_ACTION_SX = {"color": "text.secondary"}

_ELLIPSIS = {"overflow": "hidden", "textOverflow": "ellipsis", "whiteSpace": "nowrap"}

# A MenuButton without a label is used as an icon button; its drop-down arrow
# would read as a second control.
_MORE_SX = {
    "color": "text.secondary",
    "minWidth": 0,
    "px": 0.75,
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}


def resolve_framed(tile: bool | None, component: bool | None, dashboard: bool) -> bool:
    """Return whether a tile is framed: its own option, else its component's hint, else the dashboard's."""
    if tile is not None:
        return tile
    if component is not None:
        return component
    return dashboard


def status_chip_sx(color: str) -> dict:
    """Style a small tinted chip with a leading dot, readable in light and dark mode."""
    main = f"var(--mui-palette-{color}-main)"
    return {
        "alignItems": "center",
        "bgcolor": f"color-mix(in srgb, {main} 16%, transparent)",
        "borderRadius": "12px",
        "color": "text.primary",
        "display": "inline-flex",
        "fontSize": "0.75rem",
        "fontWeight": 500,
        "gap": "6px",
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


class Tile(pn.Column):
    """A component's view in a frame with a title bar.

    The title bar holds an optional title and subtitle (FlowDash's own
    tiles set no subtitle), a status chip and
    the tile actions: Inspect, Expand (a full-screen dialog of the tile) and
    a More menu with what has no button of its own (Show in editor, How was
    this made?), which
    is left out when it would be empty. :meth:`set_style` chooses whether
    the tile is a framed card and whether it shows its title. Only a titled
    card gives the title bar a row; otherwise the bar floats over the
    tile's top-right corner on hover or keyboard focus and takes no space.
    Callers choose which actions apply with :meth:`set_actions` and react to
    them through ``on_inspect``, ``on_show_in_editor`` and ``on_how_made``.

    ``title`` may be a reactive expression; ``label`` is the plain name the
    actions' accessible names and the expand dialog use. ``view`` is the
    wrapped view; the tile only moves it into the expand dialog and back, so
    it is never re-created. An untitled tile keeps room above its view for
    the notes floating in its corner, unless it is ``compact``, like a KPI,
    whose short centred view they do not cover, or its view opens with a
    heading of its own (see :data:`VIEW_HEADING_CLASS`), beside which they sit.
    """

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
        compact: bool = False,
        **params,
    ):
        self.view = view
        self.compact = compact
        self._headed = _opens_with_heading(view)
        self.on_inspect = on_inspect
        self.on_show_in_editor = on_show_in_editor
        self.on_how_made = on_how_made
        self.on_node_action = on_node_action
        self._inspect = False
        self._show_in_editor = False
        self._how_made = False
        self._node_actions: tuple[tuple[str, str, str | None], ...] = ()
        self._provenance: t.Any = (None, None)
        self._provenance_chip: Viewable | None = None
        self._warning_note: WarningNote | None = None
        self._arranging = False
        self._framed = True
        self._titled = False
        self.title = text_typography(
            title,
            variant="subtitle1",
            margin=0,
            visible=False,
            sx={"fontWeight": 500, "lineHeight": 1.4, **_ELLIPSIS},
        )
        self.subtitle = text_typography(
            subtitle or "",
            variant="caption",
            margin=0,
            visible=False,
            sx={"color": "text.secondary", "display": "block", **_ELLIPSIS},
        )
        self._has_subtitle = bool(subtitle)
        self.status = pmui.Typography(
            "",
            variant="caption",
            margin=(0, 4),
            align="center",
            visible=False,
            css_classes=["flowdash-tile-status"],
        )
        self.stale_mark = pmui.Typography(
            "",
            variant="caption",
            margin=0,
            visible=False,
            # Opaque, as it sits over the view.
            sx={
                **status_chip_sx("warning"),
                "bgcolor": "color-mix(in srgb, var(--mui-palette-warning-main) 16%, "
                "var(--mui-palette-background-paper, #fff))",
            },
            css_classes=["flowdash-tile-stale-mark"],
        )
        self.inspect_button = pmui.IconButton(
            icon="data_object",
            description=f"Inspect data for {label}",
            size="small",
            margin=0,
            align="center",
            visible=False,
            sx=_ACTION_SX,
        )
        self.expand_button = pmui.IconButton(
            icon="open_in_full",
            description=f"Expand {label}",
            size="small",
            margin=0,
            align="center",
            sx=_ACTION_SX,
        )
        self.more_menu = pmui.MenuButton(
            label="",
            icon="more_vert",
            description=f"More for {label}",
            items=[],
            size="small",
            variant="text",
            margin=0,
            align="center",
            visible=False,
            sx=_MORE_SX,
        )
        self.titles = pn.Column(self.title, self.subtitle, margin=0, sizing_mode="stretch_width")
        self.header = pn.Row(
            self.titles,
            self.status,
            self.inspect_button,
            self.expand_button,
            self.more_menu,
            css_classes=["flowdash-tile-header"],
            margin=(10, 8, 6, 16),
            sizing_mode="stretch_width",
        )
        self.body = pn.Column(view, margin=(0, 8, 8, 8), sizing_mode="stretch_both")
        # The Filter nodes feeding the view, and the global filters that do not reach it.
        self.filter_notes = pn.FlexBox(
            margin=0,
            gap=f"{_NOTE_GAP}px",
            flex_wrap="nowrap",
            align_items="center",
            align="center",
            visible=False,
            styles={"flex": "none"},
            stylesheets=[_NOTES_CSS],
            css_classes=["flowdash-tile-filters"],
        )
        self._filter_notes: tuple = ((), "", "")
        self._expanded_note = pmui.Typography(
            "Shown in full screen",
            variant="body2",
            margin=16,
            sx={"color": "text.secondary"},
        )
        self.expand_dialog = pmui.Dialog(
            title=label,
            full_screen=True,
            show_close_button=True,
            close_on_click=True,
            open=False,
        )
        self.inspect_button.on_click(self._on_inspect)
        self.expand_button.on_click(self.expand)
        self.more_menu.on_click(self._on_menu)
        self.expand_dialog.param.watch(self._on_dialog_open, "open")
        params.setdefault("css_classes", ["flowdash-tile"])
        super().__init__(
            self.header,
            self.filter_notes,
            self.body,
            self.stale_mark,
            self.expand_dialog,
            margin=0,
            sizing_mode="stretch_both",
            stylesheets=[_TILE_CSS],
            **params,
        )
        self._sync_menu()
        self._sync_style()

    @property
    def expanded(self) -> bool:
        return self.expand_dialog.open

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
        self.title.visible = titled
        self.subtitle.visible = titled and self._has_subtitle
        self.titles.visible = titled
        self.header.visible = shown
        self.header.margin = (10, 8, 6, 16) if titled else 0
        self._sync_margins()
        self._place_notes(titled)
        noted = self.filter_notes.visible
        classes = [
            c
            for c in self.css_classes
            if c
            not in (
                "flowdash-tile-framed",
                "flowdash-tile-floating",
                "flowdash-tile-noted",
                "flowdash-tile-notes-float",
            )
        ]
        if shown and self._framed:
            classes.append("flowdash-tile-framed")
        if shown and not titled:
            classes.append("flowdash-tile-floating")
        if noted:
            classes.append("flowdash-tile-noted")
        if not titled:
            classes.append("flowdash-tile-notes-float")
        self.css_classes = classes
        icons = len(self.filter_notes.objects)
        warning = self._warning_note if noted else None
        if warning is not None:
            icons -= 1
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
        if styles != self.styles:
            self.styles = styles

    def _place_notes(self, titled: bool):
        """Put the notes beside the title in the header, or in the tile, floating in its corner."""
        notes = self.filter_notes
        in_header = notes in self.header.objects
        if titled and not in_header:
            if notes in self.objects:
                self.remove(notes)
            self.header.insert(1, notes)
        elif not titled and in_header:
            self.header.remove(notes)
            self.insert(1, notes)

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
        self._inspect = inspect
        self._show_in_editor = show_in_editor
        self._how_made = how_made
        self._node_actions = tuple(node_actions)
        self.inspect_button.visible = inspect
        self._sync_menu()

    def set_status(self, status: str | None, detail: str | None = None):
        """Show the 'failed', 'waiting', 'pending' or 'skipped' chip, or none.

        A skipped tile's chip reads *detail*, the gate's reason, and the tile
        is drawn dashed and hatched.
        """
        classes = [c for c in self.css_classes if c != "flowdash-tile-skipped"]
        if status == "skipped":
            classes.append("flowdash-tile-skipped")
        if classes != self.css_classes:
            self.css_classes = classes
        if status is None:
            self.status.visible = False
            return
        label, color = _STATUS[status]
        if status == "skipped" and detail:
            label = detail
        self.status.param.update(object=label, sx=status_chip_sx(color), visible=True)

    def set_stale(self, stale: str | None):
        """Mark the tile while its result does not match its spec: a ``"draft"`` not run, or ``"running"``."""
        shown = stale is not None
        if shown:
            self.stale_mark.object = _STALE[stale]
        self.stale_mark.visible = shown
        classes = [c for c in self.css_classes if c != "flowdash-tile-stale"]
        if shown:
            classes.append("flowdash-tile-stale")
        if classes != self.css_classes:
            self.css_classes = classes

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
            self._provenance_chip = None
        else:
            from panel_flowdash.ui.provenance import provenance_chip

            self._provenance_chip = provenance_chip(
                provenance, sx=_NOTE_SX, stylesheets=[_NOTE_CSS]
            )
        if warning is None:
            self._warning_note = None
        else:
            kind = (warning.kind or "other").replace(" ", "-")
            self._warning_note = WarningNote(
                label=warning.label,
                detail=warning.detail,
                icon=warning.icon or "warning",
                margin=0,
                align="center",
                css_classes=["flowdash-provenance-warning", f"flowdash-provenance-{kind}"],
            )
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
        objects = [o for o in (self._provenance_chip, self._warning_note) if o is not None]
        if chips:
            titles = ", ".join(title for _, title in chips)
            objects.append(
                pmui.Chip(
                    label=titles,
                    icon="filter_alt",
                    color="default",
                    size="small",
                    variant="outlined",
                    description=f"Filtered by {titles}",
                    margin=0,
                    sx=_NOTE_SX,
                    stylesheets=[_NOTE_CSS],
                    css_classes=["flowdash-tile-filter-chip"],
                )
            )
        if hint:
            objects.append(
                pmui.Chip(
                    label=hint,
                    icon="filter_alt_off",
                    color="default",
                    size="small",
                    variant="outlined",
                    description=f"{hint}: {detail}" if detail else hint,
                    margin=0,
                    sx=_NOTE_SX,
                    stylesheets=[_NOTE_CSS],
                    css_classes=["flowdash-tile-filter-hint"],
                )
            )
        self.filter_notes[:] = objects
        self.filter_notes.visible = bool(objects)
        self._sync_style()

    def _sync_margins(self):
        titled = self._titled and self._framed
        # Beside the title in its header, or floating in the top-right corner, below
        # the grid's drag handle while the tiles are arranged.
        below = _HANDLE_ROOM if self._arranging else 0
        self.filter_notes.margin = (0, 4, 0, 8) if titled else (below, 0, 0, 0)
        if titled:
            self.body.margin = (0, 8, 8, 8)
        elif self.filter_notes.visible and self._headed:
            # The notes sit beside the heading, which keeps their corner free, wherever the handle puts them.
            self.body.margin = (8 + below, 8, 8, 8)
        elif self.filter_notes.visible and not self.compact:
            # Floating notes would cover the top of the view, e.g. a table's header.
            self.body.margin = (_NOTES_TOP + below + _NOTES_HEIGHT + _NOTE_GAP, 8, 8, 8)
        else:
            self.body.margin = 8

    def expand(self, _event=None):
        """Show the tile's view in a full-screen dialog until the dialog closes."""
        if self.expanded or not self.shown:
            return
        self.body[:] = [self._expanded_note]
        self.expand_dialog.param.update(objects=[self.view], open=True)

    def set_view(self, view: Viewable):
        """Wrap *view* in place of the current view, e.g. a hidden tile's once it is shown."""
        if view is self.view:
            return
        if self.expanded:
            self.expand_dialog.open = False
        self.view = view
        self._headed = _opens_with_heading(view)
        self.body[:] = [view]
        self._sync_margins()

    def _on_dialog_open(self, event):
        if event.new:
            return
        self.expand_dialog.objects = []
        self.body[:] = [self.view]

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
        items.extend(
            {"label": label, "icon": icon, "action": f"node:{key}"}
            for key, label, icon in self._node_actions
        )
        self.more_menu.param.update(items=items, visible=bool(items))

    def _on_menu(self, item):
        action = item.get("action") if isinstance(item, dict) else None
        if action == "editor" and self.on_show_in_editor is not None:
            self.on_show_in_editor()
        elif action == "how_made" and self.on_how_made is not None:
            self.on_how_made()
        elif (
            isinstance(action, str)
            and action.startswith("node:")
            and self.on_node_action is not None
        ):
            self.on_node_action(action.removeprefix("node:"))
