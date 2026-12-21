"""The pieces of the Report view that edit a report: dragging blocks, the insert bar and the text editor.

Every change they make goes through the editor (``FlowDash.set_report`` and
the helpers of :mod:`panel_flowdash.report`), so a gesture is one version of
the edit history and Undo takes it back. :class:`BlockDrag` moves blocks by
their drag handles; :class:`BlockResize` sets a block's height by the
handle on its bottom edge; :class:`InsertBar` offers the kinds of block to insert
between two blocks; and :class:`TextBlockEditor` edits a text block's Markdown in place, with a small
toolbar limited to formatting that round-trips to Markdown and a picker for
the live values a text may quote.
"""

from __future__ import annotations

import typing as t

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.ui.compiled import AssetSheet, CompiledJSComponent
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.text_editor import TextEditor
from panel_flowdash.ui.tokens import aligned_children, m

if t.TYPE_CHECKING:
    from collections.abc import Callable

#: The Material icon of each kind of tile, as the node picker shows them.
KIND_ICONS = {
    "chart": "bar_chart",
    "table": "table_chart",
    "kpi": "speed",
    "data": "storage",
    "control": "tune",
    "text": "notes",
}

KIND_LABELS = {
    "chart": "Chart",
    "table": "Table",
    "kpi": "KPI",
    "data": "Data",
    "control": "Control",
    "text": "Text",
}

#: How many matches the node picker lists at most.
MAX_PICKS = 50

#: The least height, in pixels, a block can be resized to.
MIN_BLOCK_HEIGHT = 120

#: How many pixels an arrow key resizes a block by.
RESIZE_STEP = 10


class BlockDrag(CompiledJSComponent):
    """Moves the blocks of a report being edited by their handles, with the pointer or the arrow keys.

    The blocks are the children carrying ``block_class`` of the layout
    carrying ``list_class``, in order; each has a handle carrying
    ``handle_class``. Dragging a handle shows where the block would go, and
    dropping it, or pressing the up or down arrow while the handle has focus,
    calls ``on_move(index, to)``, *to* being the index the block ends up at.
    """

    list_class = param.String(default="fd-report-blocks")

    block_class = param.String(default="fd-report-block")

    handle_class = param.String(default="fd-report-handle")

    enabled = param.Boolean(default=False, doc="Whether blocks can be moved.")

    _asset_stylesheets = (AssetSheet("hidden-bridge"),)

    def __init__(self, on_move: Callable[[int, int], None] | None = None, **params):
        params.setdefault("margin", 0)
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        super().__init__(**params)
        self._on_move = on_move

    def _process_property_change(self, props: dict[str, t.Any]) -> dict[str, t.Any]:
        # Only the server enables the handles; the browser cannot.
        props = super()._process_property_change(props)
        return {k: v for k, v in props.items() if k != "enabled"}

    def _handle_msg(self, msg):
        if not isinstance(msg, dict) or not self.enabled or self._on_move is None:
            return
        index, to = msg.get("index"), msg.get("to")
        if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (index, to)):
            self._on_move(index, to)

    def announce(self, text: str):
        """Tell screen readers about a move, e.g. "Moved Sales below Revenue"."""
        self._send_msg({"announce": text})


class BlockResize(CompiledJSComponent):
    """Resizes the blocks of a report being edited by the handles on their bottom edge.

    A block is a child carrying ``block_class`` of the layout carrying
    ``list_class``; its resize handle carries ``handle_class`` and the part
    that takes the height carries ``sized_class``. Dragging a handle
    previews the new height in place and, on release, calls
    ``on_resize(index, height, False)``. The up and down arrows, while the
    handle has focus, shrink or grow the block by ``step`` pixels and call
    ``on_resize(index, height, True)``, as a run of presses is one edit.
    Double-clicking the handle calls ``on_resize(index, None, False)``, to
    give the block its default height back.
    """

    list_class = param.String(default="fd-report-blocks")

    block_class = param.String(default="fd-report-block")

    handle_class = param.String(default="fd-report-resize")

    sized_class = param.String(default="fd-report-sized")

    min_height = param.Integer(default=MIN_BLOCK_HEIGHT, bounds=(1, None))

    step = param.Integer(default=RESIZE_STEP, bounds=(1, None))

    enabled = param.Boolean(default=False, doc="Whether blocks can be resized.")

    _asset_stylesheets = (AssetSheet("hidden-bridge"),)

    def __init__(self, on_resize: Callable[[int, int | None, bool], None] | None = None, **params):
        params.setdefault("margin", 0)
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        super().__init__(**params)
        self._on_resize = on_resize

    def _process_property_change(self, props: dict[str, t.Any]) -> dict[str, t.Any]:
        # Only the server enables the handles; the browser cannot.
        props = super()._process_property_change(props)
        return {k: v for k, v in props.items() if k != "enabled"}

    def _handle_msg(self, msg):
        if not isinstance(msg, dict) or not self.enabled or self._on_resize is None:
            return
        index, height = msg.get("index"), msg.get("height")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return
        if height is not None:
            if isinstance(height, bool) or not isinstance(height, (int, float)):
                return
            if not 0 < height < float("inf"):
                return
            height = round(height)
        self._on_resize(index, height, bool(msg.get("key")))


_TOOL_SX = {"width": "32px", "height": "32px"}


class TextBlockEditor(Viewer):
    """A text block in an edited report: its prose, edited in place with a small Markdown toolbar.

    ``on_commit(text)`` is called with the block's new Markdown;
    ``on_open()`` when the block starts being edited. *stylesheets* style
    the rendered prose. ``values`` lists the
    live values the text can quote, each a dict with ``label``, ``ref``
    (``node.port``) and optionally ``secondary`` text and ``more``, which
    puts it in a collapsed group; picking one inserts ``{{ node.port }}``.
    ``choices()``, if given, returns them afresh each time Insert value opens.
    """

    values = param.List(default=[], doc="The values Insert value offers.")

    disabled = param.Boolean(default=False, doc="Whether editing this text block is disabled.")

    def __init__(
        self,
        text: str,
        html: str,
        on_commit: Callable[[str], None],
        on_open: Callable[[], None] | None = None,
        stylesheets: list[str] | None = None,
        choices: Callable[[], list[dict]] | None = None,
        **params,
    ):
        super().__init__(**params)
        self._on_commit = on_commit
        self._on_open = on_open
        self._choices = choices
        self._updating = False
        self.editor = TextEditor(
            value=text,
            html=html,
            inline=True,
            font_size="1rem",
            line_height="1.7",
            toolbar=["bold", "italic", "link", "list"],
            placeholder="Write something…",
            min_rows=3,
            max_rows=None,
            stylesheets=list(stylesheets or []),
            css_classes=["fd-md"],
        )
        self.insert_value = pn.ui.Button(
            label="Insert value",
            icon="data_object",
            end_icon="arrow_drop_down",
            size="small",
            variant="text",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-insert-value"],
        )
        self.insert_value.on_click(self._open_values)
        self.value_list = pn.ui.MenuList(
            items=[],
            dense=True,
            highlight=False,
            margin=0,
            sizing_mode="stretch_width",
            sx={"maxHeight": "min(60vh, 420px)", "overflowY": "auto", "minWidth": "280px"},
            css_classes=["fd-insert-value-list"],
            on_click=self._on_value,
        )
        self.value_popup = pn.ui.Popup(
            self.value_list,
            anchor_origin={"horizontal": "left", "vertical": "bottom"},
            transform_origin={"horizontal": "left", "vertical": "top"},
            modal=False,
            label="Insert value",
            css_classes=["fd-insert-value-popup"],
            stylesheets=menu_stylesheets(),
        )
        self.done = pn.ui.Button(
            label="Done", size="small", variant="text", margin=0, css_classes=["fd-text-done"]
        )
        self.done.on_click(lambda _event: self.close())
        self.toolbar = pn.ui.FlexBox(
            self.insert_value,
            self.value_popup,
            pn.ui.Spacer(height=0, margin=0, styles={"flex": "1 1 auto"}),
            self.done,
            align_items="center",
            sx=aligned_children(),
            flex_wrap="wrap",
            gap="2px",
            margin=m(b=3),
            sizing_mode="stretch_width",
            visible=False,
            styles={
                "border-bottom": "1px solid var(--mui-palette-divider, rgba(0,0,0,0.12))",
                "padding-bottom": "4px",
            },
            css_classes=["fd-text-toolbar"],
        )
        self._layout = pn.ui.Column(
            self.toolbar,
            self.editor,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-report-text-editor"],
        )
        self.editor.param.watch(self._on_value_synced, "value")
        self.editor.param.watch(self._on_active, "active")
        self._sync_values()
        self._sync_disabled()

    def __panel__(self):
        """Render the editor."""
        return self._layout

    @param.depends("disabled", watch=True)
    def _sync_disabled(self):
        self.editor.disabled = self.disabled

    @param.depends("values", watch=True)
    def _sync_values(self):
        def entry(value):
            return {
                "label": value["label"],
                "secondary": value.get("secondary") or None,
                "icon": None,
                "ref": value["ref"],
            }

        items = [entry(value) for value in self.values if not value.get("more")]
        more = [entry(value) for value in self.values if value.get("more")]
        if more:
            items.append(
                {
                    "label": "More",
                    "secondary": "First rows of longer tables",
                    "icon": "more_horiz",
                    "ref": None,
                    "items": more,
                }
            )
        self.value_list.items = items or [
            {"label": "No values to insert", "icon": None, "ref": None, "disabled": True}
        ]

    def update(self, text: str, html: str):
        """Show the block's committed *text*, rendered as *html*."""
        self._updating = True
        try:
            self.editor.param.update(value=text, html=html)
        finally:
            self._updating = False

    def open(self):
        """Start editing the block."""
        self.editor.open()

    def close(self):
        """Stop editing the block, showing its prose."""
        self.editor.close()

    def _on_active(self, event):
        self.toolbar.visible = event.new
        if event.new and self._on_open is not None:
            self._on_open()

    def _on_value_synced(self, event):
        if event.new != event.old and not self._updating and not self.disabled:
            self._on_commit(event.new)

    def _open_values(self, _event=None):
        if self.disabled:
            return
        if self._choices is not None:
            self.values = self._choices()
        self.value_popup.open = not self.value_popup.open

    def _on_value(self, item):
        if self.disabled:
            return
        ref = item.get("ref") if isinstance(item, dict) else None
        if ref:
            self.value_popup.open = False
            self.editor.insert(f"{{{{ {ref} }}}}")


class AskPromptKeys(CompiledJSComponent):
    """Focuses the inline Ask field when opened and cancels the insert bar on Escape."""

    active = param.Boolean(default=False)

    _asset_stylesheets = (AssetSheet("hidden-bridge"),)

    def __init__(self, on_cancel: Callable[[], None] | None = None, **params):
        params.setdefault("margin", 0)
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        super().__init__(**params)
        self._on_cancel = on_cancel

    def _handle_msg(self, msg):
        if isinstance(msg, dict) and msg.get("cancel") and self.active and self._on_cancel:
            self._on_cancel()


class InsertBar(Viewer):
    """The kinds of block that can be inserted at a place in a report, and the pickers for them.

    ``on_insert(block)`` inserts a block; ``on_ask(prompt, model_id)`` runs an
    inline Ask prompt at this position; ``on_close()`` closes the bar.
    ``nodes`` lists the nodes the picker offers, each a dict with ``id``,
    ``title``, ``name``, ``kind`` and ``on_dashboard``; ``groups`` the groups,
    with ``id``, ``label`` and ``size``.
    """

    nodes = param.List(default=[])

    groups = param.List(default=[])

    ask_enabled = param.Boolean(
        default=True, doc="Whether Ask is enabled (requires an assistant)."
    )

    def __init__(
        self,
        on_insert: Callable[[dict], None],
        on_ask: Callable[..., None],
        on_close: Callable[[], None],
        **params,
    ):
        super().__init__(**params)
        self._on_insert = on_insert
        self._on_ask = on_ask
        self._on_close = on_close
        self._picker: t.Any = None
        kinds = []
        for kind, icon, label in (
            ("heading", "title", "Heading"),
            ("text", "notes", "Text"),
            ("node", "insert_chart", "Node"),
            ("group", "workspaces", "Group"),
            ("ask", "auto_awesome", "Ask"),
        ):
            button = pn.ui.Button(
                label=label,
                icon=icon,
                size="small",
                variant="outlined",
                margin=0,
                sx={"textTransform": "none"},
                css_classes=[f"fd-insert-{kind}"],
            )
            button.on_click(lambda _event, kind=kind: self._pick(kind))
            kinds.append(button)
        self._kinds = dict(zip(("heading", "text", "node", "group", "ask"), kinds, strict=True))
        close = pn.ui.IconButton(
            icon="close", size="small", description="Close", margin=0, sx=_TOOL_SX
        )
        close.on_click(lambda _event: self._on_close())
        self.find = pn.ui.TextInput(
            placeholder="Find a node by title",
            label="Find a node",
            size="small",
            margin=0,
            sizing_mode="stretch_width",
        )
        self.find.param.watch(self._sync_nodes, "value_input")
        self.node_list = pn.ui.MenuList(
            items=[], dense=True, margin=0, sizing_mode="stretch_width", on_click=self._on_node
        )
        self.group_list = pn.ui.MenuList(
            items=[], dense=True, margin=0, sizing_mode="stretch_width", on_click=self._on_group
        )
        self.question = pn.ui.TextInput(
            placeholder="Describe what to add to the report…",
            size="small",
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-insert-ask-input"],
        )
        self.question.param.watch(lambda _event: self._ask(), "enter_pressed")
        self._model_slot = pn.ui.Row(margin=0, visible=False, css_classes=["fd-insert-ask-model"])
        ask_cancel = pn.ui.Button(
            label="Cancel",
            size="small",
            variant="text",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-insert-ask-cancel"],
        )
        ask_cancel.on_click(lambda _event: self._on_close())
        ask = pn.ui.Button(
            label="Ask",
            icon="auto_awesome",
            size="small",
            variant="contained",
            margin=0,
            sx={"textTransform": "none", "whiteSpace": "nowrap"},
            css_classes=["fd-insert-ask-add"],
        )
        ask.on_click(lambda _event: self._ask())
        self.ask_keys = AskPromptKeys(on_cancel=self._on_close)
        self.empty = pn.ui.Typography(
            "", variant="body2", margin=(4, 0), sx={"color": "text.secondary"}
        )
        self._node_panel = pn.ui.Column(
            self.find, self.node_list, margin=0, sizing_mode="stretch_width", visible=False
        )
        self._group_panel = pn.ui.Column(
            self.group_list, margin=0, sizing_mode="stretch_width", visible=False
        )
        self._ask_panel = pn.ui.Column(
            self.question,
            pn.ui.FlexBox(
                self._model_slot,
                pn.ui.Spacer(height=0, margin=0, styles={"flex": "1 1 auto"}),
                ask_cancel,
                ask,
                flex_wrap="wrap",
                align_items="center",
                sx=aligned_children(),
                gap="8px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            margin=0,
            sizing_mode="stretch_width",
            sx={"gap": "8px"},
            visible=False,
        )
        self._layout = pn.ui.Paper(
            pn.ui.FlexBox(
                pn.ui.Typography(
                    "Insert", variant="caption", margin=0, sx={"color": "text.secondary"}
                ),
                *kinds,
                pn.ui.Spacer(height=0, margin=0, styles={"flex": "1 1 auto"}),
                close,
                align_items="center",
                sx=aligned_children(),
                flex_wrap="wrap",
                gap="8px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            self._node_panel,
            self._group_panel,
            self._ask_panel,
            self.empty,
            variant="outlined",
            margin=0,
            sizing_mode="stretch_width",
            sx={
                "p": 1.5,
                "gap": "8px",
                "borderColor": "primary.main",
                "borderStyle": "dashed",
                "bgcolor": "transparent",
            },
            css_classes=["fd-report-insert-bar"],
        )
        self._sync_ask_enabled()

    def __panel__(self):
        """Render the editor."""
        return self._layout

    @param.depends("ask_enabled", watch=True)
    def _sync_ask_enabled(self):
        button = self._kinds["ask"]
        button.disabled = not self.ask_enabled
        button.description = (
            "Ask to insert a chart or text here"
            if self.ask_enabled
            else "Ask requires a configured model"
        )
        if not self.ask_enabled and self._ask_panel.visible:
            self._show(None)

    def set_model_picker(self, picker: t.Any | None):
        """Show *picker* in the inline Ask panel when the app offers several models."""
        self._picker = picker
        if picker is None:
            self._model_slot.objects = []
            self._model_slot.visible = False
        else:
            self._model_slot.objects = [picker.__panel__()]
            self._model_slot.visible = True

    @property
    def selected_model_id(self) -> str | None:
        return self._picker.value if self._picker is not None else None

    def reset(self):
        """Show the kinds of block only, closing any picker."""
        self._show(None)
        for widget in (self.find, self.question):
            # Triggered even when unchanged, so text typed but not entered is cleared too.
            widget.value = ""
            widget.param.trigger("value")

    def _show(self, panel: str | None):
        self._node_panel.visible = panel == "node"
        self._group_panel.visible = panel == "group"
        self._ask_panel.visible = panel == "ask"
        self.ask_keys.active = panel == "ask"
        self.empty.object = ""
        for kind, button in self._kinds.items():
            button.variant = "contained" if kind == panel else "outlined"

    def _pick(self, kind: str):
        if kind == "heading":
            self._on_insert({"heading": "New section"})
        elif kind == "text":
            self._on_insert({"text": ""})
        elif kind == "node":
            self._show("node")
            self._sync_nodes()
        elif kind == "group":
            self._show("group")
            self._sync_groups()
        elif self.ask_enabled:
            self._show("ask")

    @param.depends("nodes", watch=True)
    def _sync_nodes(self, *_events):
        query = (self.find.value_input or "").strip().lower()
        matches = [
            node
            for node in self.nodes
            if not query or query in node["title"].lower() or query in node["name"].lower()
        ]
        self.node_list.items = [
            {
                "label": node["title"],
                "secondary": (
                    f"{KIND_LABELS.get(node['kind'], 'Node')} · "
                    f"{'on the dashboard' if node['on_dashboard'] else 'not on the dashboard'}"
                ),
                "icon": KIND_ICONS.get(node["kind"], "widgets"),
                "id": node["id"],
            }
            for node in matches[:MAX_PICKS]
        ]
        if self._node_panel.visible:
            self.empty.object = (
                ""
                if matches
                else "Every node is in the report already."
                if not self.nodes
                else "No node matches."
            )

    @param.depends("groups", watch=True)
    def _sync_groups(self):
        self.group_list.items = [
            {
                "label": group["label"],
                "secondary": f"Group · {group['size']} shown",
                "icon": "workspaces",
                "id": group["id"],
            }
            for group in self.groups
        ]
        if self._group_panel.visible:
            self.empty.object = "" if self.groups else "There are no groups to add."

    def _on_node(self, item):
        if isinstance(item, dict) and item.get("id"):
            self._on_insert({"node": item["id"]})

    def _on_group(self, item):
        if isinstance(item, dict) and item.get("id"):
            self._on_insert({"group": item["id"]})

    def _ask(self):
        text = (self.question.value_input or self.question.value or "").strip()
        if text and self.ask_enabled:
            self._on_ask(text, self.selected_model_id)


__all__ = ["AskPromptKeys", "BlockDrag", "BlockResize", "InsertBar", "TextBlockEditor"]
