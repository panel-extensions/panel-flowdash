"""The options of one component's tile, shown in the sidecar's Tile tab.

One vocabulary for every tab: widths are steps of the grid's twelve columns,
heights are bounded by the component's size hints, and the frame, whether the
tile is shown and where the component goes (the grid, the top bar or the
sidebar) are set here too.
"""

from __future__ import annotations

import typing as t
from functools import partial

import panel as pn

from panel_flowdash.ui.tile_layout import (
    AREA_ICONS,
    AREA_NAMES,
    AREAS,
    FRAME_DEFAULT,
    GRID,
    GRID_COLUMNS,
    area_of,
    frame_choices,
    frame_value,
    move_targets,
    move_to_area,
    tile_entry,
    to_columns,
    to_width,
    update_tile,
)

if t.TYPE_CHECKING:
    from panel.viewable import Viewable

    from panel_flowdash.component_spec import ComponentSpec

AUTO = "auto"
HEIGHTS = (200, 300, 400, 500, 600, 800)

_COLUMN_NAMES = {
    12: "Full",
    9: "Three quarters",
    8: "Two thirds",
    6: "Half",
    4: "Third",
    3: "Quarter",
}


def width_label(columns: int) -> str:
    """Return the label of a width spanning *columns* of the grid, e.g. "Half (6/12)"."""
    fraction = f"{columns}/{GRID_COLUMNS}"
    name = _COLUMN_NAMES.get(columns)
    return f"{name} ({fraction})" if name else fraction


def width_options() -> dict[str, t.Any]:
    """Return the width choices by label: automatic, then each number of columns, widest first."""
    return {
        "Automatic": AUTO,
        **{width_label(n): n for n in range(GRID_COLUMNS, 0, -1)},
    }


def size_hints(spec: ComponentSpec | None) -> str:
    """Return a sentence naming a component's starting, smallest and largest size."""
    if spec is None:
        return ""

    def size(hint):
        return " x ".join(f"{hint[k]} px" for k in ("width", "height") if k in hint)

    parts = [
        f"{label} {size(hint)}"
        for label, hint in (
            ("Starts at", spec.default_size),
            ("at least", spec.min_size),
            ("at most", spec.max_size),
        )
        if hint
    ]
    return ("Size hints: " + ", ".join(parts) + ".") if parts else ""


def _caption(text: str, **kwargs) -> pn.ui.Typography:
    return pn.ui.Typography(text, variant="caption", sx={"color": "text.secondary"}, **kwargs)


def _update_select(select: pn.ui.Select, options: dict, value) -> bool:
    """Set a select's options and value if they changed, returning whether the options did.

    The grid sends its layout again on every selection and resize; setting the
    options of a select whose menu is open would rebuild the menu under the pointer.
    """
    changed = select.options != options
    if changed:
        select.param.update(options=options, value=value)
    elif select.value != value:
        select.value = value
    return changed


class TileOptions:
    """The tile options of the component *instance_id*, kept in step with the grid.

    Changes made elsewhere, e.g. a tile resized or hidden on the grid or a frame
    set by the agent, are shown here, and :meth:`release` stops following them.
    """

    def __init__(
        self,
        editor,
        instance_id: str,
        item: dict,
        spec: ComponentSpec | None,
        style: t.Callable[[Viewable], None] | None = None,
    ):
        self.editor = editor
        self.instance_id = instance_id
        self.item = item
        self.spec = spec
        self._syncing = False
        self._area: str | None = None
        self._releases: list[t.Callable[[], None]] = []
        self.show_switch = pn.ui.Switch(label="Show on dashboard", margin=(4, 0, 4, 0))
        self.width_select = pn.ui.Select(
            label="Width",
            options=width_options(),
            sizing_mode="stretch_width",
            margin=(8, 4, 8, 0),
        )
        self.height_select = pn.ui.Select(
            label="Height",
            options={"Automatic": AUTO},
            value=AUTO,
            sizing_mode="stretch_width",
            margin=(8, 0, 8, 4),
        )
        self.frame_select = pn.ui.Select(
            label="Frame",
            options={"Default": FRAME_DEFAULT},
            value=FRAME_DEFAULT,
            description="Whether the tile is drawn as a card in view mode",
            sizing_mode="stretch_width",
            margin=(12, 0, 8, 0),
        )
        for widget in (self.width_select, self.height_select, self.frame_select):
            if style is not None:
                style(widget)
        self.size_hint = _caption("", margin=(0, 0, 4, 0))
        self.band_hint = _caption("", margin=(0, 0, 4, 0), css_classes=["fd-tile-band-hint"])
        self.arrange_button = pn.ui.Button(
            label="Arrange tiles",
            icon="dashboard",
            variant="text",
            size="small",
            margin=(12, 0, 0, 0),
            sx={"textTransform": "none"},
        )
        self.arrange_button.on_click(
            lambda _event: editor.param.update(surface="workspace", mode="dashboard", split=False)
        )
        # One button per area, shown for the areas the component can move to. They
        # and the rest of the tab are kept across moves, as the browser drops the
        # focus asked for a button it has not rendered yet.
        self._move_buttons: dict[str, pn.ui.Button] = {}
        for area in AREAS:
            # Without a tooltip: a button with one cannot be given the focus.
            button = pn.ui.Button(
                label=f"Move to {AREA_NAMES[area]}",
                icon=AREA_ICONS[area],
                variant="text",
                size="small",
                margin=(4, 0, 0, 0),
                sx={"textTransform": "none"},
                visible=False,
            )
            button.on_click(partial(self._on_move, area))
            self._move_buttons[area] = button
        self._moves = pn.FlexBox(*self._move_buttons.values(), margin=0, gap="0px 16px")
        self._elsewhere = _caption("", margin=(12, 0, 0, 0))
        # A switch for each global filter, off where the view opts out of it.
        self._filter_switches: dict[tuple[str, str | None], pn.ui.Switch] = {}
        config = editor._dataflow_graph.get_config_state(instance_id)
        self._selection_mode = None
        if config is not None and "filter_selections" in config.param:
            self._selection_mode = pn.ui.Switch(
                label=config.param.filter_selections.label,
                value=config.filter_selections,
                margin=0,
            )
            self._selection_mode.param.watch(
                partial(self._on_filter, "selection-mode", None), "value"
            )
            watcher = config.param.watch(self._on_changed, "filter_selections")
            self._releases.append(partial(config.param.unwatch, watcher))
        self.filters = pn.Column(margin=(12, 0, 0, 0), sizing_mode="stretch_width", visible=False)
        self.layout = pn.Column(
            margin=0, sizing_mode="stretch_width", css_classes=["fd-tile-options"]
        )
        self.show_switch.param.watch(self._on_show, "value")
        self.width_select.param.watch(self._on_width, "value")
        self.height_select.param.watch(self._on_height, "value")
        self.frame_select.param.watch(self._on_frame, "value")
        for owner, names in (
            (editor._tile_grid, ["layout", "objects", "responsive_layouts", "preview_band"]),
            (editor.settings, ["tile_cards"]),
            (editor._view_controls, ["placed"]),
            (editor, ["mode", "split", "surface"]),
            (editor._global_filters, ["filters", "selections"]),
        ):
            watcher = owner.param.watch(self._on_changed, names)
            self._releases.append(partial(owner.param.unwatch, watcher))
        self.sync()

    def release(self):
        for release in self._releases:
            release()
        self._releases = []

    def _on_changed(self, *_events):
        if not self._syncing:
            self.sync()

    @pn.io.hold()
    def sync(self):
        """Show the tile's current options, and those its component's area allows."""
        editor = self.editor
        area = area_of(editor, self.item)
        self._syncing = True
        try:
            if not self.layout.objects:
                self._grid_options = [
                    self.show_switch,
                    pn.Row(
                        self.width_select,
                        self.height_select,
                        margin=0,
                        sizing_mode="stretch_width",
                    ),
                    self.size_hint,
                    self.band_hint,
                    self.frame_select,
                ]
                self.layout[:] = [
                    self._elsewhere,
                    *self._grid_options,
                    self.filters,
                    self._moves,
                    self.arrange_button,
                ]
            if area != self._area:
                self._area = area
                self._show_area(area)
            if area == GRID:
                self._sync_values()
            self._sync_filters()
        finally:
            self._syncing = False

    def _arranging(self) -> bool:
        editor = self.editor
        return (
            editor.surface == "workspace" and editor.mode == "dashboard" and not editor._is_split
        )

    def _show_area(self, area: str | None):
        on_grid = area == GRID
        self._elsewhere.object = (
            ""
            if on_grid
            else f"This component is shown in the {AREA_NAMES.get(area, 'sidebar')} of the "
            "dashboard rather than as a tile."
        )
        self._elsewhere.visible = not on_grid
        for widget in self._grid_options:
            widget.visible = on_grid
        self.arrange_button.visible = on_grid and not self._arranging()
        targets = move_targets(self.editor, self.item)
        for target, button in self._move_buttons.items():
            button.visible = target in targets

    def _on_move(self, area: str, _event=None):
        if move_to_area(self.editor, self.instance_id, area):
            self._refocus()

    def _refocus(self):
        # The pressed button is hidden with the move; the first move left takes the focus.
        button = next((b for b in self._move_buttons.values() if b.visible), None)
        if button is None:
            return
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            button.focus()
        else:
            # After the browser has shown it, which the change of area sends first.
            pn.state.execute(button.focus, schedule=True)

    def _sync_values(self):
        editor = self.editor
        entry = tile_entry(editor, self.instance_id)
        spec = self.spec
        width = entry.get("width")
        visible = entry.get("visible", True)
        if self.show_switch.value != visible:
            self.show_switch.value = visible
        columns = to_columns(width) if isinstance(width, (int, float)) else AUTO
        if self.width_select.value != columns:
            self.width_select.value = columns
        if editor._follows_content(self.instance_id):
            # The grid sizes the tile to its view, whatever height it is given.
            _update_select(self.height_select, {"Fits its content": AUTO}, AUTO)
            self.height_select.disabled = True
        else:
            height = entry.get("height", ((spec and spec.default_size) or {}).get("height"))
            low = ((spec and spec.min_size) or {}).get("height", 0)
            high = ((spec and spec.max_size) or {}).get("height", float("inf"))
            choices = {h for h in HEIGHTS if low <= h <= high}
            if isinstance(height, (int, float)):
                height = round(height)
                choices.add(height)
            else:
                height = AUTO
            heights = {"Automatic": AUTO, **{f"{h} px": h for h in sorted(choices)}}
            _update_select(self.height_select, heights, height)
            self.height_select.disabled = False
        frames = frame_choices(editor, self.instance_id)
        if _update_select(self.frame_select, frames, frame_value(entry)):
            # The browser shows the label of the value, which changing only the options does not resend.
            self.frame_select.param.trigger("value")
        self.size_hint.object = size_hints(spec)
        self.size_hint.visible = bool(self.size_hint.object)
        arranging = self._arranging()
        band = editor._layout_panel.band_hint() if arranging else ""
        self.band_hint.object = band
        self.band_hint.visible = bool(band)
        self.arrange_button.visible = not arranging

    def _sync_filters(self):
        """Show a switch per global filter, on unless this view opts out of it."""
        from panel_flowdash.global_filters import filter_label

        state = self.editor._global_filters
        entries = {("filter", f["column"]): f for f in state.filters}
        if state.selection_sources and state.can_link(self.instance_id):
            entries.update({("selection", g.get("group")): g for g in state.selections or [{}]})
        switches = []
        for key, entry in entries.items():
            kind, name = key
            switch = self._filter_switches.get(key)
            if switch is None:
                switch = self._filter_switches[key] = pn.ui.Switch(
                    margin=0, css_classes=[f"fd-tile-{kind}-switch"]
                )
                switch.param.watch(partial(self._on_filter, kind, name), "value")
            if kind == "filter":
                switch.label = f"Filtered by {filter_label(entry)}"
            else:
                switch.label = f"Linked selections: {name}" if name else "Linked selections"
            switch.value = self.instance_id not in entry.get("exclude", ())
            switches.append(switch)
        self._filter_switches = {k: self._filter_switches[k] for k in entries}
        links = [s for (kind, _), s in self._filter_switches.items() if kind == "selection"]
        if links and self._selection_mode is not None:
            config = self.editor._dataflow_graph.get_config_state(self.instance_id)
            self._selection_mode.param.update(
                value=config.filter_selections, disabled=not any(s.value for s in links)
            )
            switches.append(self._selection_mode)
        objects = []
        if switches:
            objects = [
                pn.ui.Typography("Global filters", variant="subtitle2", margin=(0, 0, 2, 0)),
                *switches,
                _caption(
                    "Turn a filter off for a view that should always show every row, "
                    "such as a reference chart.",
                    margin=(2, 0, 0, 0),
                ),
            ]
        if [o for o in self.filters if isinstance(o, pn.ui.Switch)] != switches:
            self.filters[:] = objects
        self.filters.visible = bool(switches)

    def _on_filter(self, kind: str, name: str | None, event):
        if self._syncing:
            return
        self._syncing = True
        try:
            if kind == "selection-mode":
                self.editor._apply_config_patch(self.instance_id, {"filter_selections": event.new})
            elif kind == "selection":
                self.editor.exclude_from_selections(
                    self.instance_id, excluded=not event.new, group=name
                )
                self._sync_filters()
            else:
                self.editor.exclude_from_filter(name, self.instance_id, excluded=not event.new)
        finally:
            self._syncing = False

    # ------------------------------------------------------------------
    # Changes
    # ------------------------------------------------------------------

    def _update(self, **patch):
        self._syncing = True
        try:
            update_tile(self.editor, self.instance_id, **patch)
        finally:
            self._syncing = False

    def _on_show(self, event):
        if not self._syncing:
            self._update(visible=event.new)

    def _on_width(self, event):
        if not self._syncing and event.new is not None:
            self._update(width=None if event.new == AUTO else to_width(event.new))

    def _on_height(self, event):
        if not self._syncing and event.new is not None:
            self._update(height=None if event.new == AUTO else event.new)

    def _on_frame(self, event):
        if not self._syncing and event.new is not None:
            self._update(framed=None if event.new == FRAME_DEFAULT else event.new)
