"""The dashboard's controls: a slim row above the tiles, or a collapsible panel beside them."""

from __future__ import annotations

import typing as t
from contextlib import contextmanager

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent
from panel.viewable import Viewer
from panel_material_ui.widgets.base import MaterialWidget

from panel_flowdash.auto_layout import TILE_GUTTER
from panel_flowdash.ui.tokens import (
    BREAKPOINTS,
    SHADOW,
    SHADOW_OVERLAY,
    SURFACE_EDGE,
    SURFACE_OVERLAY,
    m,
    px,
    space,
)

# Controls in the row are about this wide. The panel leaves its controls the
# width of the sidebar they were laid out for before there was a controls row.
_CONTROL_WIDTH = 240
_PANEL_WIDTH = 320

# Below MUI's sm breakpoint, a phone's width, two controls don't fit side by
# side, so each control in the row takes the whole row instead of a select's width.
_FULL_ROW_BREAKPOINT = BREAKPOINTS["sm"]
# Each full-row sheet by the px of side margin it leaves, so a wrapper's old one can be found.
_FULL_ROW_SHEETS: dict[int, str] = {}


def _full_row_on_phone(sides: int) -> str:
    """Return a stylesheet giving an item of the row its full width on a phone, less its *sides* px of margin."""
    if sides not in _FULL_ROW_SHEETS:
        _FULL_ROW_SHEETS[sides] = (
            f"@media (max-width: {_FULL_ROW_BREAKPOINT - 0.05}px) "
            f"{{ :host {{ width: calc(100% - {sides}px) !important; }} }}"
        )
    return _FULL_ROW_SHEETS[sides]


# Below this window width, MUI's md breakpoint where the dashboard bar moves
# actions into its menu too, the sidebar starts collapsed and, opened, lies
# over the grid instead of squeezing it: beside a 320 px panel a phone's grid
# would keep about 70 px.
NARROW_BREAKPOINT = BREAKPOINTS["md"]

# The rules belong to the row holding the panel. Until the window has been
# found narrow (the row then carries _NARROW_KNOWN) the panel is not painted
# there, as it would be open for a round trip before it collapses.
_NARROW_KNOWN = "fd-narrow-known"
_NARROW_CSS = f"""
@media (max-width: {NARROW_BREAKPOINT - 0.05}px) {{
  :host(:not(.{_NARROW_KNOWN})) .fd-controls-panel {{
    display: none !important;
  }}
  .fd-controls-panel {{
    position: absolute !important;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 5;
    max-width: 85vw;
    background: {SURFACE_OVERLAY};
    background-image: var(--mui-overlays-{SHADOW["overlay"]}, none);
    box-shadow: {SHADOW_OVERLAY};
  }}
}}
"""


class NarrowQuery(JSComponent):
    """Reports a window narrower than ``breakpoint``, where the open sidebar lies over the grid.

    There Escape, or a tap outside the elements marked with the class ``area``,
    sets ``open`` to False, as for a drawer. Escape then moves the focus to the
    toggle that reopens it, a tap leaves it where the tap put it.
    :meth:`focus_toggle` moves the focus to the sidebar's toggle.
    """

    breakpoint = param.Integer(default=NARROW_BREAKPOINT, doc="Window width in pixels.")

    phone = param.Boolean(default=False, doc="Whether the window is narrower than the breakpoint.")

    area = param.String(default="", doc="The CSS class of the sidebar's elements.")

    open = param.Boolean(default=False, doc="Whether the sidebar is open.")

    _esm = "controls_bar_narrow_query.js"

    def focus_toggle(self):
        """Focus the sidebar's toggle once it shows, as the one pressed hides on its click."""
        self._send_msg({"focus": True})


# Views are laid out for a tile, which most fill with stretch_both. Inside the
# bar there is no height to fill, so the stretched view (and the wrapper, which
# Panel makes stretch to match) would collapse to nothing and the content
# would spill onto the tiles below; in the left panel's column each wrapper
# would instead take an equal share of the height. Sizing the wrapper and the
# view to their content keeps the controls as tall as they are. Widths go the
# other way: a stretched widget keeps its default width as a minimum, which
# would spill out of the wrapper onto the next control, so the view may not
# get wider than the wrapper.
_FIT_CONTENT = """
:host {
  height: auto;
  max-height: none;
  flex: 0 0 auto;
}
[class*="bk-"] {
  height: auto;
  max-height: none;
  flex: 0 0 auto;
  min-width: 0 !important;
  max-width: 100% !important;
}
"""

# Material UI shows an outlined input's label inside the empty box and hides
# its placeholder, and moves the label into the notch once there is a value,
# so in a row of controls an empty one looks unlike its neighbours. These rules
# keep every label in the notch, with the placeholder shown while empty. A
# select's height also follows its font's line height, which differs from a
# text input's with some fonts, so small outlined inputs get MUI's 40px.
_NOTCHED_LABEL = """
.MuiOutlinedInput-root.MuiInputBase-sizeSmall {
  min-height: 40px;
}
.MuiInputLabel-outlined[data-shrink="false"] {
  transform: translate(14px, -9px) scale(0.75);
  max-width: calc(133% - 32px);
}
.MuiOutlinedInput-notchedOutline > legend {
  max-width: 100% !important;
}
:host label[data-shrink="false"] + .MuiInputBase-formControl .MuiInputBase-input::placeholder {
  opacity: 0.6 !important;
}
"""

# The filter bar and the controls are each a flex box of their own, but on the
# page their widgets share one row, which wraps as a whole: the boxes give way
# to their children in the row they are in.
_INLINE = """
:host, [id^="flexbox-"] {
  display: contents !important;
}
"""

# Inputs, switches and sliders differ in height. Aligned at the bottom, a
# slider's track lines up with the middle of the inputs beside it, where
# centred they would sit halfway down the slider's label and value. A control
# shorter than an input with its margins, such as a switch, is centred in that
# height, so it too sits on the inputs' middle.
_ROW_ALIGN = "flex-end"
_ON_LINE = """
:host {
  min-height: 50px;
  justify-content: center;
}
"""

# The widgets' own margins space them as far apart as the tiles across the
# row; the rows a narrow window wraps it into get as much room between them.
_ROW_GAP = "6px 0px"

# Panel's side margin of a widget, which every item in the row keeps: from its
# view, or from its wrapper, which makes up what the view lacks (a KPI or text
# has none) and takes back what it brings beyond it (a slider's 20 px) with a
# negative margin. The row is then inset by the rest of the grid's gutter, so an
# input's outline or a KPI's label starts and ends where the tiles below do.
_ITEM_MARGIN = pn.widgets.Widget.param.margin.default[1]
_ROW_INSET = TILE_GUTTER - _ITEM_MARGIN

# The items start a gutter below the top, as the tiles start a gutter below the row.
# Padding rather than margin, so the sticky row's background covers it.
_ROW_TOP_CSS = f"""
:host {{
  padding-top: {TILE_GUTTER}px;
}}
"""

POSITIONS = ("top", "left")

# The margin of the notes above a control, clear of the floating label Material UI fits into the input's top margin.
_NOTE_MARGIN = m(b=2, l=4)


#: The height and the spacing steps of the top and bottom margins of the placeholder of a KPI and of a control, by kind.
_LOADING_SIZES = {"kpi": (72, 2, 2), None: (40, 4, 1)}


def _loading_control(kind: str | None = None, in_row: bool = True) -> pmui.Skeleton:
    """Return the placeholder of a control or KPI of *kind* while its dashboard loads, about its size.

    A control is an outlined input below the room for its floating label. In a
    row of controls one takes a select's width, as `_row_width` gives, else the
    sidebar's.
    """
    height, top, bottom = _LOADING_SIZES.get(kind, _LOADING_SIZES[None])
    # The wrapper of a control in the row is its width, the item's side margins included.
    side = _ITEM_MARGIN if in_row else space(4)
    width = _CONTROL_WIDTH - 2 * side if in_row else None
    return pmui.Skeleton(
        pn.Spacer(height=height),
        variant="rounded",
        animation="wave",
        height=height,
        width=width,
        margin=(space(top), side, space(bottom), side),
        sizing_mode="fixed" if width else "stretch_width",
        stylesheets=[_full_row_on_phone(2 * side)] if in_row else [],
    )


def _row_width(view) -> int:
    """Return the width of *view* in the row: a select's, or a widget's minimum and margins if wider.

    A layout gets a select's width whatever its minimum, since _FIT_CONTENT lets
    it shrink, but a widget's minimum also sizes its input, which would spill
    out of a narrower wrapper onto the next control.
    """
    minimum = view.min_width if isinstance(view, pn.widgets.WidgetBase) else None
    if not minimum:
        return _CONTROL_WIDTH
    return max(_CONTROL_WIDTH, minimum + sum(_sides(view)))


def _sides(view) -> tuple[int, int]:
    """Return the left and right margin of *view*, in px."""
    margin = getattr(view, "margin", 0) or 0
    if isinstance(margin, int):
        return margin, margin
    if len(margin) == 2:
        return margin[1], margin[1]
    return margin[3], margin[1]


def _side_margins(view) -> tuple[int, int]:
    """Return the left and right margin *view* draws its content inside, in px.

    A layout holding one object without margins of its own, such as the
    column a control's view is often wrapped in, draws it inside its child's.
    One holding several is taken as it is, without margins if it has none.
    """
    while True:
        sides = _sides(view)
        if any(sides) or not isinstance(view, pn.layout.ListPanel) or len(view) != 1:
            return sides
        view = view[0]


def _on_line(stylesheets: list, sides: int | None) -> list:
    """Return *stylesheets* with :data:`_ON_LINE` and the phone's full row width, less *sides* px, or neither for None."""
    rest = [
        sheet
        for sheet in stylesheets
        if sheet != _ON_LINE and sheet not in _FULL_ROW_SHEETS.values()
    ]
    return rest if sides is None else [*rest, _ON_LINE, _full_row_on_phone(sides)]


def compact_inputs(view):
    """Switch the Material UI widgets in *view* to their small size, where they have one.

    Their labels also stay in the outline's notch, as a filled input shows it.
    """
    if not hasattr(view, "select"):
        return
    for widget in view.select(MaterialWidget):
        if _NOTCHED_LABEL not in widget.stylesheets:
            widget.stylesheets = [*widget.stylesheets, _NOTCHED_LABEL]
        # Selects keep the number of visible rows in `size` and the MUI size in `visual_size`.
        for name in ("visual_size", "size"):
            size = widget.param[name] if name in widget.param else None
            if isinstance(size, param.Selector) and "small" in size.objects:
                if getattr(widget, name) != "small":
                    setattr(widget, name, "small")
                break


# Where a control's drag handle sits from the left of its wrapper. In the row
# it moves by as much as the wrapper's margin, so every item has it the same
# distance before its content, clear of the nav rail.
_HANDLE_LEFT = -6

_HANDLE_CSS = f"""
:host {{
  position: absolute;
  left: {_HANDLE_LEFT}px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 2;
}}
.fd-control-handle {{
  font-family: "Material Icons";
  font-size: 1rem;
  line-height: 24px;
  width: 16px;
  height: 24px;
  overflow: hidden;
  cursor: grab;
  color: var(--mui-palette-text-secondary, #666);
  opacity: 0.6;
  user-select: none;
  touch-action: none;
}}
.fd-control-handle:hover {{
  opacity: 1;
}}
"""


# While tiles are arranged the top bar stays in view as the grid scrolls, so a
# tile dragged down a long dashboard, which scrolls it, can still be dropped there.
STICKY_CLASS = "fd-controls-sticky"
_STICKY_CSS = """
:host(.fd-controls-sticky) {
  position: sticky;
  top: 0;
  z-index: 3;
  background: var(--mui-palette-background-default, #fff);
}
"""


# A note beside the grid has the room to say itself, so its label shows, quietly.
_FILTER_CHIP_SX = {
    "border": "none",
    "backgroundColor": "transparent",
    "color": "text.secondary",
    "cursor": "default",
    "& .MuiChip-label": {"px": 0},
    "& .MuiChip-icon": {"color": "text.secondary", "ml": 0, "mr": "4px"},
}


def filter_chips(chips=(), hint: str = "", detail: str = "") -> list[pmui.Chip]:
    """Return the chips noting a component's own Filter nodes, ``(instance_id, title)``, and *hint*.

    The same notes as a tile's (see :meth:`panel_flowdash.ui.tile.Tile.set_filters`),
    for a component shown in the top bar or the sidebar.
    """
    objects = []
    if chips:
        titles = ", ".join(title for _, title in chips)
        objects.append(
            pmui.Chip(
                label=f"Filtered by {titles}",
                icon="filter_alt",
                color="default",
                size="small",
                variant="outlined",
                margin=0,
                sx=_FILTER_CHIP_SX,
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
                sx=_FILTER_CHIP_SX,
                css_classes=["flowdash-tile-filter-hint"],
            )
        )
    return objects


class ControlsBar(Viewer):
    """The views of the components shown beside the tiles: a top bar and a sidebar.

    Components in the top bar sit in one slim row above the tile grid that
    wraps on narrow screens; those in the sidebar are stacked in a panel left
    of the grid that collapses to a narrow strip. Controls (components
    registered with ``sidebar=True``) go where the dashboard's
    ``controls_position`` says unless they were moved, and controls, KPIs and
    text can be moved between the grid and either area (see
    :func:`panel_flowdash.ui.tile_layout.move_to_area`). Either way the
    inputs use Material UI's small size and the areas take no room while they
    are empty (or the editor's ``controls_bar`` is off, except in full screen,
    where nothing around the editor is visible). :meth:`sync` re-reads the
    editor, which calls it whenever its components change, and
    :meth:`layout` places the areas around the tile grid.
    """

    editor = param.Parameter(doc="The FlowDash editor whose controls are shown.")

    position = param.Selector(
        default="top",
        objects=list(POSITIONS),
        doc="Where controls that were not moved go: the top bar or the sidebar.",
    )

    collapsed = param.Boolean(default=False, doc="Whether the sidebar is collapsed.")

    beside_canvas = param.Boolean(
        default=False,
        doc="""
        Whether the grid is shown beside the canvas (the editor's Split tab).
        The pane is too narrow for a sidebar there, so its components sit in
        the row above the grid too.""",
    )

    placed = param.Dict(
        default={},
        doc="The area of each component shown beside the grid, by instance id.",
    )

    editing = param.Boolean(
        default=False,
        doc="Whether the tiles are being arranged, which gives each component a drag handle.",
    )

    def __init__(self, **params):
        super().__init__(**params)
        self._wrappers: dict[str, pn.Column] = {}
        # The note row of each wrapper (its provenance and filter chips), by instance id, with what it says.
        self._provenance: dict[str, tuple[t.Any, pn.Row]] = {}
        self._handles: dict[str, pn.pane.HTML] = {}
        # The key each component's handle and wrapper carry on the page, by instance id.
        self.keys: dict[str, str] = {}
        self._uid = f"fd{id(self):x}"
        self._key_count = 0
        self._controls = pn.FlexBox(margin=0, stylesheets=[_INLINE])
        from panel_flowdash.ui.global_filters import FilterBar

        # The dashboard's global filters, first in the row.
        self._filter_bar = FilterBar(
            filters=self.editor._global_filters, editable=self.editor.editable
        )
        self.editor.param.watch(
            lambda event: setattr(self._filter_bar, "editable", event.new), "editable"
        )
        self._filter_bar.param.watch(lambda _event: self.sync(), "has_content")
        self._row = pn.FlexBox(
            self._filter_bar,
            self._controls,
            align_items=_ROW_ALIGN,
            flex_wrap="wrap",
            gap=_ROW_GAP,
            # Material UI reserves the floating label's room above the widgets' top margin.
            margin=(0, _ROW_INSET, 0, _ROW_INSET),
            sizing_mode="stretch_width",
            visible=False,
            css_classes=["fd-controls-bar", f"fd-area-top-{self._uid}"],
            stylesheets=[_ROW_TOP_CSS, _STICKY_CSS],
        )
        self._hide = pmui.IconButton(
            icon="chevron_left",
            description="Hide sidebar",
            size="small",
            margin=0,
            # Each button shows only in its state: Hide while open, Show while collapsed.
            aria_expanded=True,
        )
        self._hide.on_click(lambda _event: self._toggle(collapsed=True))
        self._show = pmui.IconButton(
            icon="tune",
            description="Show sidebar",
            size="small",
            margin=0,
            aria_expanded=False,
        )
        self._show.on_click(lambda _event: self._toggle(collapsed=False))
        self._narrow_query = NarrowQuery(
            breakpoint=NARROW_BREAKPOINT,
            area=f"fd-area-sidebar-{self._uid}",
            open=not self.collapsed,
            width=0,
            height=0,
            margin=0,
        )
        self._narrow_query.param.watch(self._on_narrow, "phone")
        # Closed by Escape or a tap; the browser moves the focus for Escape itself.
        self._narrow_query.param.watch(
            lambda event: event.new or setattr(self, "collapsed", True), "open"
        )
        # A group of controls has no surface of its own: no fill, only an edge
        # towards the grid. On a phone the narrow rules make it an overlay.
        panel_sx = {
            "borderRadius": 0,
            "borderRight": SURFACE_EDGE,
            "bgcolor": "transparent",
            "px": px(3),
            "py": px(3),
            "gap": px(4),
            "overflowY": "auto",
            "flexShrink": 0,
        }
        self._panel = pmui.Paper(
            # No heading: what the sidebar holds can be any control, KPI or text.
            pn.Row(pn.HSpacer(), self._hide, margin=0, align="center"),
            margin=0,
            elevation=0,
            width=_PANEL_WIDTH,
            sizing_mode="stretch_height",
            visible=False,
            css_classes=["fd-controls-panel", f"fd-area-sidebar-{self._uid}"],
            sx=panel_sx,
        )
        # Collapsed, the panel gives way to a strip holding the button that reopens it.
        self._strip = pmui.Paper(
            self._show,
            margin=0,
            elevation=0,
            width=48,
            sizing_mode="stretch_height",
            visible=False,
            css_classes=["fd-controls-strip", f"fd-area-sidebar-{self._uid}"],
            sx={**panel_sx, "alignItems": "center"},
        )
        # Built once: a new Row on every layout would re-render the grid and all its tiles.
        # The grid scrolls beside the sidebar, which so stays in view.
        self._grid_slot = pn.Column(
            margin=0, sizing_mode="stretch_both", scroll="y-auto", css_classes=["fd-controls-grid"]
        )
        self._left_row = pn.Row(
            self._panel,
            self._strip,
            self._grid_slot,
            self._narrow_query,
            margin=0,
            sizing_mode="stretch_both",
            styles={"position": "relative"},
            stylesheets=[_NARROW_CSS],
        )
        self._side = False
        # Whether the grid sits beside the sidebar on the page, which only
        # layout() changes, and how many hold() blocks keep it there.
        self._placed_side = False
        self._holds = 0
        self._shown: list[pn.Column] = []
        self.editor.param.watch(lambda *_events: self.sync(), ["controls_bar", "fullscreen"])

    def _on_narrow(self, event):
        # Only on narrowing: a sidebar opened on a phone stays open when it turns.
        if event.new:
            self.collapsed = True
            if _NARROW_KNOWN not in self._left_row.css_classes:
                self._left_row.css_classes = [*self._left_row.css_classes, _NARROW_KNOWN]

    def _toggle(self, collapsed: bool):
        """Open or close the sidebar from one of its buttons, which hides that button.

        Focus moves to the button that takes its place rather than to the page. The
        buttons' own ``focus`` misses as their tooltip takes the ref it uses.
        """
        if self.collapsed == collapsed:
            return
        self.collapsed = collapsed
        self._narrow_query.focus_toggle()

    @param.depends("collapsed", watch=True)
    def _sync_open(self):
        self._narrow_query.open = not self.collapsed

    @property
    def uid(self) -> str:
        """The suffix of the CSS classes that mark this bar's areas on the page."""
        return self._uid

    @property
    def controls(self) -> list:
        """The component views currently shown beside the grid, top bar first."""
        return [wrapper[-1] for wrapper in self._shown]

    @property
    def visible(self) -> bool:
        """Whether there are controls to show."""
        return bool(self._shown)

    @property
    def side(self) -> bool:
        """Whether the sidebar (open or collapsed) is shown, which :meth:`layout` places left of the grid."""
        return self._side

    def _handle(self, key: str) -> pn.pane.HTML:
        handle = self._handles.get(key)
        if handle is None:
            handle = self._handles[key] = pn.pane.HTML(
                f'<div class="fd-control-handle" data-fd-key="{key}" '
                'title="Drag to move">drag_indicator</div>',
                margin=0,
                stylesheets=[_HANDLE_CSS],
            )
        return handle

    def _wrap(self, instance_id: str, view) -> pn.Column:
        # Reusing the wrapper keeps a control from re-rendering when the bar is rebuilt.
        wrapper = self._wrappers.get(instance_id)
        if wrapper is None or wrapper[-1] is not view:
            self._handles.pop(self.keys.get(instance_id, ""), None)
            compact_inputs(view)
            self._key_count += 1
            key = self.keys[instance_id] = f"{self._uid}-{self._key_count}"
            note = pn.Row(
                margin=_NOTE_MARGIN, visible=False, css_classes=["fd-control-provenance"]
            )
            self._provenance[instance_id] = ((None, None), note)
            wrapper = pn.Column(
                self._handle(key),
                note,
                view,
                margin=0,
                styles={"max-width": "100%", "position": "relative"},
                stylesheets=[] if getattr(view, "height", None) else [_FIT_CONTENT],
                css_classes=[f"fd-control-{self._uid}", f"fd-key-{key}"],
            )
        wrapper[0].visible = self.editing
        self._sync_note(instance_id)
        return wrapper

    def _sync_note(self, instance_id: str):
        from panel_flowdash.ui.provenance import provenance_chip, warning_chip

        shown, note = self._provenance.get(instance_id, (None, None))
        if note is None:
            return
        editor = self.editor
        provenance = editor._provenance_notes(instance_id)
        if shown[0] is not None and editor._keeps_provenance(instance_id):
            provenance = tuple(
                now or before for now, before in zip(provenance, shown[0], strict=True)
            )
        filters = editor._global_filters.shown_notes(instance_id)
        notes = (provenance, filters)
        if notes == shown:
            return
        self._provenance[instance_id] = (notes, note)
        label, warning = provenance
        chips = [] if label is None else [provenance_chip(label)]
        if warning is not None:
            chips.append(warning_chip(warning))
        chips += filter_chips(*filters)
        note[:] = chips
        note.visible = bool(chips)

    def sync_notes(self, only: t.Collection[str] | None = None):
        """Show each component's provenance and filter notes anew, or those of *only*, after an edit or a change of mode."""
        for instance_id in self._wrappers:
            if only is None or instance_id in only:
                self._sync_note(instance_id)

    @pn.io.hold()
    def show_loading(self, top: list[str | None], side: list[str | None]):
        """Hold the room of the controls and KPIs in the row and the sidebar while a dashboard loads.

        *top* and *side* hold the kind of each, None while not known. The grid
        is placed beside a sidebar right away, so it stays where it is once
        :meth:`sync` shows them in place of these.
        """
        self._controls[:] = [_loading_control(kind) for kind in top]
        self._row.visible = bool(top)
        body = [] if self.collapsed else [_loading_control(kind, in_row=False) for kind in side]
        self._panel[1:] = body
        self._panel.visible = bool(body)
        self._strip.visible = bool(side) and self.collapsed
        self._side = bool(side)

    @pn.io.hold()
    @param.depends("collapsed", "beside_canvas", "editing", watch=True)
    def sync(self) -> bool:
        """Re-read the editor's areas and lay them out; return whether the sidebar came or went.

        When it did, the caller places the areas around the grid again with :meth:`layout`.
        """
        from panel_flowdash.ui.tile_layout import SIDEBAR, TOP

        editor = self.editor
        shown = editor.controls_bar or editor.fullscreen
        areas = getattr(editor, "_area_views", {}) if shown else {}
        top_views, side_views = list(areas.get(TOP, ())), list(areas.get(SIDEBAR, ()))
        if self.beside_canvas:
            top_views, side_views = top_views + side_views, []
        top = [self._wrap(iid, view) for iid, view in top_views]
        side = [self._wrap(iid, view) for iid, view in side_views]
        self._shown = top + side
        live = {iid for iid, _ in top_views + side_views}
        for iid in [iid for iid in self._wrappers if iid not in live]:
            self._handles.pop(self.keys.pop(iid, ""), None)
            self._provenance.pop(iid, None)
            del self._wrappers[iid]
        self._wrappers.update(
            {iid: w for (iid, _), w in zip(top_views + side_views, self._shown, strict=True)}
        )
        for wrapper in top:
            # In the row a control takes about a select's width, or more where it needs it.
            own_left, own_right = _side_margins(wrapper[-1])
            left, right = _ITEM_MARGIN - own_left, _ITEM_MARGIN - own_right
            # The notes above an item start where its content does.
            wrapper[1].margin = (0, 0, space(2), own_left)
            wrapper[0].styles = {"left": f"{_HANDLE_LEFT - left}px"}
            wrapper.param.update(
                width=_row_width(wrapper[-1]) - left - right,
                margin=(0, right, 0, left),
                sizing_mode="fixed",
                stylesheets=_on_line(wrapper.stylesheets, left + right),
            )
        for wrapper in side:
            wrapper[1].margin = _NOTE_MARGIN
            wrapper[0].styles = {}
            wrapper.param.update(
                width=None,
                margin=0,
                sizing_mode="stretch_width",
                stylesheets=_on_line(wrapper.stylesheets, None),
            )
        if list(self._controls) != top:
            self._controls[:] = top
        self._row.visible = bool(top) or (shown and self._filter_bar.has_content)
        classes = [c for c in self._row.css_classes if c != STICKY_CLASS]
        self._row.css_classes = [*classes, STICKY_CLASS] if self.editing else classes
        body = side if not self.collapsed else []
        if list(self._panel)[1:] != body:
            self._panel[1:] = body
        self._panel.visible = bool(body)
        self._strip.visible = bool(side) and self.collapsed
        changed, self._side = self._side != bool(side), bool(side)
        return changed

    @property
    def grid_placed(self) -> bool:
        """Whether the grid is placed as :attr:`side` says, or :meth:`layout` must place it again."""
        return self._placed_side == self._side

    @contextmanager
    def hold(self):
        """Keep the grid where it is placed until the block ends, whatever the sidebar holds meanwhile.

        Loading a dashboard empties the sidebar and fills it again. When that
        moved the grid out of the sidebar's row and back inside one held Bokeh
        patch, the patch referenced a TileGrid id the browser had never
        received, so it was dropped ("reference ... isn't known") and the
        previous dashboard stayed on screen. :meth:`layout` places the grid for
        the sidebar as it is once the last hold ends.
        """
        self._holds += 1
        try:
            yield
        finally:
            self._holds -= 1

    def layout(self, grid) -> list:
        """Return the workspace items placing the areas around *grid*."""
        if not self._holds:
            self._placed_side = self._side
        if self._placed_side:
            if list(self._grid_slot) != [self._row, grid]:
                self._grid_slot[:] = [self._row, grid]
            return [self._left_row]
        if len(self._grid_slot):
            # The grid and the row may only have one parent once they move out of the slot.
            self._grid_slot[:] = []
        return [self._row, grid]

    def __panel__(self):
        """Render the row of controls (the sidebar is placed by :meth:`layout`)."""
        return self._row
