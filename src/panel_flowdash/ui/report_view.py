"""The Report view: the dashboard read as a document, its blocks rendered live from the graph.

The view shows :func:`~panel_flowdash.report.report_blocks`: the dashboard's
own report, or the one derived from its groups and tile layout. The
dashboard's controls sit in a bar above a centred column of blocks, with a
list of contents beside it on wide screens. A node block shows the view
object the node's tile shows, so the Report view, the Explore view and the
workspace are never on screen together (see ``FlowDash.surface``). Text
blocks fill their ``{{ node.port }}`` placeholders from the current outputs
and follow them as they change.

In edit mode an editor authors the report: Customize makes the derived
report the dashboard's own, after which every block has a drag handle and a
menu, an insert bar between blocks adds headings, text, nodes, groups and
questions, text is edited in place and the title can be changed (see
:mod:`panel_flowdash.ui.report_editing`). Every change goes through
``FlowDash.set_report``, so it is one version of the edit history. Viewers,
and editors outside edit mode, read the report. A question not run yet has a
Run button, which editors use to ask the assistant (``FlowDash.run_pending``);
its answer fills the question's block.
"""

from __future__ import annotations

import html
import itertools
import logging
import typing as t
from dataclasses import dataclass, field

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent
from panel.viewable import Viewable, Viewer

from panel_flowdash.global_filters import filter_label
from panel_flowdash.report import (
    block_kind,
    control_text,
    dashboard_nodes,
    group_members,
    insert_block,
    move_block,
    placeholder_refs,
    remove_block,
    render_report_text,
    report_blocks,
    set_title,
    shows_table,
    turn_outputs,
    update_block,
)
from panel_flowdash.ui import tile_layout
from panel_flowdash.ui.controls_bar import (
    _FIT_CONTENT,
    _INLINE,
    _ON_LINE,
    _ROW_ALIGN,
    _ROW_GAP,
    _loading_control,
    _row_width,
)
from panel_flowdash.ui.flush_tables import FLUSH_TABLES_CLASS, FRAME_SURFACE
from panel_flowdash.ui.menus import menu_stylesheets, with_danger_last
from panel_flowdash.ui.report_editing import (
    KIND_LABELS,
    MIN_BLOCK_HEIGHT,
    BlockDrag,
    BlockResize,
    InsertBar,
    TextBlockEditor,
)
from panel_flowdash.ui.states import (
    VIEW_LOADING_MIN_HEIGHT,
    render_in_turn,
    swap_in,
    view_loading,
)
from panel_flowdash.ui.text import escape_markdown, text_typography
from panel_flowdash.ui.tokens import (
    BREAKPOINTS,
    GUTTER,
    SURFACE_CARD,
    SURFACE_OVERLAY,
    WIDTH,
    below,
    m,
    notice_sx,
    px,
)

if t.TYPE_CHECKING:
    from panel_flowdash.asset_store import AssetModel
    from panel_flowdash.node_actions import Provenance
    from panel_flowdash.turns import AssetTurn

logger = logging.getLogger(__name__)

#: The width of the document column, in pixels: the reading width.
COLUMN_WIDTH = WIDTH["reading"]

#: The width of the contents list beside the column, shown on wide windows only.
CONTENTS_WIDTH = 220

#: Below this window width the contents list is hidden; below the phone width it becomes a chip.
WIDE_BREAKPOINT = BREAKPOINTS["xl"]
PHONE_BREAKPOINT = BREAKPOINTS["sm"]

# The navigation rail beside the report; without Ask beside it, the body is this much narrower than the window.
RAIL_WIDTH = 80

# The report body's padding above the column and the contents list; the gutter is either side.
BODY_PADDING = 32

#: The height of a chart, table or data block whose tile gives none.
BLOCK_HEIGHT = 320

#: The CSS class of the part of a node block that takes the block's height, as it is resized.
SIZED_CLASS = "fd-report-sized"

DERIVED_NOTICE = "Built from this dashboard's groups and tile layout."
CUSTOMIZE_HINT = "Drag, insert, or edit any block to customize it."
EDIT_HINT = "Click Edit report to customize it."
PENDING_NOTE = "Not answered yet. Running it asks the assistant to build the answer here."
RUN_UNAVAILABLE = "Only editors can run a question, in an app with an assistant."
EMPTY_TEXT = "This dashboard has nothing to show in a report yet."
RESTRICTED_TEXT = "This output uses a component you may not see."

VALUE_CLASS = "fd-report-value"

_COALESCE_MS = 50

_PHONE = f"(max-width: {PHONE_BREAKPOINT - 0.05}px)"
_NARROW = f"(max-width: {WIDE_BREAKPOINT - 0.05}px)"
_HIDE_ON_PHONE = f"@media {_PHONE} {{ :host {{ display: none !important; }} }}"
_PHONE_ONLY = f"@media not {_PHONE} {{ :host {{ display: none !important; }} }}"
_HIDE_WHEN_NARROW = f"@media {_NARROW} {{ :host {{ display: none !important; }} }}"
_HIDE_BELOW_LG = f"@media {below('lg')} {{ :host {{ display: none !important; }} }}"

# A view that stretches makes its frame stretch too, to the height of the section
# it is in; blocks, sections and frames take the height of their content instead.
_HOST_FITS_CONTENT = ":host { height: auto !important; flex: 0 0 auto !important; }"

# A block's optional frame: a line around content that sits on the sheet, not
# a second surface on it.
_FRAME_SX = {"p": 1, "gap": "8px", "overflow": "hidden", "bgcolor": "transparent"}

_LAYOUT_CSS = """
:host {
  background: var(--mui-palette-background-default, #fafafa);
  overflow: hidden;
}
"""

# The document scrolls below the controls. Its height bounds the contents list beside it.
_SCROLL_CSS = """
:host {
  flex: 1 1 auto;
  min-height: 0;
  container-type: size;
}
"""

# The controls stay in view while the document scrolls under them. On a phone
# they fold away behind the Filters chip.
_CONTROLS_CSS = f"""
:host {{
  position: sticky;
  top: 0;
  z-index: 3;
  background: var(--mui-palette-background-paper, #fff);
  border-bottom: 1px solid var(--mui-palette-divider, rgba(0, 0, 0, 0.12));
  box-sizing: border-box;
}}
@media {_PHONE} {{
  :host(:not(.fd-report-filters-open)) {{ display: none !important; }}
}}
"""

_PHONE_ROW_CSS = f"""
:host {{
  border-bottom: 1px solid var(--mui-palette-divider, rgba(0, 0, 0, 0.12));
  background: var(--mui-palette-background-paper, #fff);
  overflow-x: auto;
}}
{_PHONE_ONLY}
"""

_BODY_CSS = f"""
:host {{
  box-sizing: border-box;
  padding: {BODY_PADDING}px var(--fd-gutter) 64px;
  /* The contents list beside the column hides when the body is narrow, e.g. beside Ask. */
  container-type: inline-size;
}}
@container (max-width: 720px) {{
  :host {{ padding: 16px 12px 48px; }}
}}
@media {_PHONE} {{
  :host {{ padding: 0 0 {px(8)}; }}
}}
"""

_ARTICLE_CSS = f"""
:host {{
  flex: 1 1 auto;
  min-width: 0;
  max-width: {COLUMN_WIDTH}px;
  {FRAME_SURFACE}: {SURFACE_CARD};
}}
:host .MuiPaper-root {{
  padding-left: {px(8)};
  padding-right: {px(8)};
}}
@container (max-width: 720px) {{
  :host .MuiPaper-root {{
    padding-left: {px(5)};
    padding-right: {px(5)};
  }}
}}
@media {_PHONE} {{
  :host {{ max-width: 100%; {FRAME_SURFACE}: var(--fd-surface-page, var(--mui-palette-background-default)); }}
  :host .MuiPaper-root {{
    padding-left: {px(5)};
    padding-right: {px(5)};
  }}
}}
"""

_SIDE_CSS = f"""
:host {{ flex: 0 0 {CONTENTS_WIDTH}px; }}
{_HIDE_WHEN_NARROW}
@container (max-width: {WIDE_BREAKPOINT - RAIL_WIDTH - 2 * GUTTER["wide"] - 0.05}px) {{
  :host {{ display: none !important; }}
}}
"""

# The contents list stays in view beside the document as it scrolls, and scrolls itself if longer.
_CONTENTS_SIDE_CSS = f"""
:host {{
  position: sticky;
  top: {BODY_PADDING}px;
  max-height: calc(100cqh - {2 * BODY_PADDING}px);
  overflow-y: auto;
}}
"""

# Prose: the body text of a document, with live values as small tinted chips.
_PROSE_CSS = f"""
:host {{
  font-family: var(--mui-typography-fontFamily, Roboto, sans-serif);
  font-size: 1rem;
  line-height: 1.7;
  letter-spacing: 0.15px;
  color: var(--mui-palette-text-primary, #212121);
}}
:host > div > :first-child {{ margin-top: 0; }}
:host > div > :last-child {{ margin-bottom: 0; }}
p {{ margin: 0 0 0.75em; }}
a {{ color: var(--mui-palette-primary-text, var(--mui-palette-primary-main, #0072b5)); }}
h1, h2, h3, h4, h5, h6 {{ font-weight: 500; line-height: 1.3; margin: 1em 0 0.4em; }}
code {{ font-family: "Roboto Mono", monospace; font-size: var(--fd-text-lg, 0.875rem); }}
/* Fixed steps fit the 16px body; in a heading they take its size instead. */
:is(h1, h2, h3, h4, h5, h6) :is(code, .fd-text-missing) {{ font-size: 1em; }}
/* The primary text colour drawn towards the text colour, so the value keeps
   at least 4.5:1 against its tint in both themes. */
.{VALUE_CLASS} {{
  background: rgba(var(--mui-palette-primary-mainChannel, 0 114 181) / 0.12);
  color: color-mix(
    in srgb,
    var(--mui-palette-primary-text, var(--mui-palette-primary-main, #0072b5)) 70%,
    var(--mui-palette-text-primary, #212121)
  );
  border-radius: var(--fd-radius-sm, 4px);
  padding: 2px 4px;
  font-weight: 500;
  white-space: nowrap;
}}
/* A marker for a value the text cannot show: visible, but quieter than a value.
   One step below the 16px body, as text_components.py puts it one step below its own. */
.fd-text-missing {{
  color: var(--mui-palette-text-secondary, #666);
  font-size: var(--fd-text-lg, 0.875rem);
  font-style: italic;
}}
"""

_META_CSS = """
:host {
  font-family: var(--mui-typography-fontFamily, Roboto, sans-serif);
  font-size: var(--fd-text-md, 0.8125rem);
  color: var(--mui-palette-text-secondary, #666);
}
.fd-report-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; }
.fd-report-live {
  display: inline-flex; align-items: center; gap: 8px; font-weight: 500;
  color: var(--mui-palette-success-main, #2e7d32);
}
.fd-report-live::before {
  content: ""; width: 8px; height: 8px; border-radius: 50%;
  background: var(--mui-palette-success-main, #2e7d32);
}
"""

_ICON_CSS = """
:host { flex: 0 0 auto; }
.fd-report-icon {
  font-family: "Material Icons";
  font-size: 1.5rem;
  line-height: 24px;
  display: block;
}
"""


class ReportContents(JSComponent):
    """The report's contents: a list of its sections, or on phones a chip opening that list.

    A click scrolls the section's heading into view; the list marks the
    section being read. Headings are found by their ``fd-report-anchor-<key>``
    CSS class through the page's shadow roots.
    """

    items = param.List(default=[], doc="The sections, each a dict with label, key and badge.")

    variant = param.Selector(default="list", objects=["list", "chip"])

    _esm = "report_view_report_contents.js"

    _stylesheets: t.ClassVar[list[str]] = [
        """
    :host { font-family: var(--mui-typography-fontFamily, Roboto, sans-serif); }
    .fd-contents-list { display: flex; flex-direction: column; font-size: var(--fd-text-lg, 0.875rem); }
    .fd-contents-label {
      display: block; font-size: var(--fd-text-sm, 0.75rem); padding: 0 16px 8px;
      color: var(--mui-palette-text-secondary, #666);
    }
    .fd-contents-item {
      display: flex; align-items: center; gap: 8px;
      padding: 8px 16px;
      color: var(--mui-palette-text-secondary, #424242); text-decoration: none;
      line-height: 1.4;
    }
    .fd-contents-item:hover { background: var(--mui-palette-action-hover, rgba(0, 0, 0, 0.04)); }
    .fd-contents-item:focus-visible { outline: 2px solid var(--mui-palette-primary-main, #0072b5); }
    .fd-contents-list .fd-active {
      box-shadow: inset 3px 0 0 var(--mui-palette-primary-main, #0072b5);
      background: rgba(var(--mui-palette-primary-mainChannel, 0 114 181) / 0.1);
      color: var(--mui-palette-text-primary, #212121); font-weight: 500;
    }
    .fd-contents-badge {
      font-size: var(--fd-text-xs, 0.6875rem); font-weight: 400; border-radius: var(--fd-radius-full, 999px);
      padding: 0 8px; white-space: nowrap;
      color: var(--mui-palette-Alert-warningColor, #663c00);
      background: var(--mui-palette-Alert-warningStandardBg, #fff4e5);
      border: 1px solid rgba(var(--mui-palette-warning-mainChannel, 237 108 2) / 0.4);
    }
    .fd-contents-chip .fd-contents-list {
      position: fixed; z-index: 1300; min-width: 240px; max-width: calc(100vw - 16px);
      max-height: calc(100vh - 120px); overflow-y: auto; box-sizing: border-box;
      background: SURFACE_OVERLAY; border-radius: var(--fd-radius-sm, 4px);
      padding: 4px 0;
      box-shadow: var(--mui-shadows-8, 0 5px 5px -3px rgba(0,0,0,.2), 0 8px 10px 1px rgba(0,0,0,.14));
    }
    .fd-contents-chip .fd-contents-item { box-shadow: none; padding: 12px 16px; }
    .fd-contents-chip .fd-contents-list[hidden] { display: none; }
    .fd-contents-chip > button {
      height: 32px; padding: 0 12px; border-radius: var(--fd-radius-full, 999px); white-space: nowrap;
      cursor: pointer; font: 400 var(--fd-text-md, 0.8125rem) var(--mui-typography-fontFamily, Roboto, sans-serif);
      color: var(--mui-palette-text-primary, #212121); background: transparent;
      border: 1px solid var(--mui-palette-divider, #c4c4c4);
    }
    """.replace("SURFACE_OVERLAY", SURFACE_OVERLAY)
    ]


def block_height(editor, item: t.Mapping, block: t.Mapping) -> int | None:
    """Return the height a node's block is given: its own, else its tile's, else its component's size hint."""
    if block.get("height"):
        return int(block["height"])
    if entry := tile_layout.tile_entry(editor, item["instance_id"]).get("height"):
        return int(entry)
    spec = editor._component_specs.get(item["component_id"])
    height = ((spec.default_size if spec is not None else None) or {}).get("height")
    return None if height is None else int(height)


def notice_icon(name: str, severity: str) -> pn.pane.HTML:
    """Return a decorative Material icon in a notice's severity colour, hidden from screen readers."""
    return _icon(
        name, f"var(--mui-palette-Alert-{severity}IconColor, var(--mui-palette-{severity}-main))"
    )


def _icon(name: str, color: str) -> pn.pane.HTML:
    return pn.pane.HTML(
        f'<span class="fd-report-icon" aria-hidden="true" style="color: {color}">{name}</span>',
        margin=(2, 0, 0, 0),
        stylesheets=[_ICON_CSS],
    )


@dataclass
class _InlineAsk:
    """State of an inline Ask AI prompt running or failed at a slot in the report."""

    index: int
    prompt: str
    model_id: str | None = None
    status: str = "running"
    step: str = "Asking AI…"
    error: str = ""
    cancel: t.Callable[[], None] | None = None


@dataclass(eq=False)
class _EditItem:
    """A block of the report being edited: its layout and the widgets kept while it stays."""

    kind: str
    key: str | None
    layout: pn.Column
    menu: pmui.MenuButton
    index: int = 0
    ident: t.Any = None
    page_break: Viewable | None = None
    handle: pmui.IconButton | None = None
    body: pn.Column | None = None
    label: pmui.Typography | None = None
    heading: pmui.TextInput | None = None
    text: TextBlockEditor | None = None
    caption: pmui.TextInput | None = None
    caption_open: bool = False
    resize: pmui.IconButton | None = None
    resize_row: pn.FlexBox | None = None
    updating: bool = False
    extras: dict = field(default_factory=dict)


_MENU_SX = {
    "minWidth": 0,
    "px": 0.5,
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}

_PAGE_BREAK_CSS = """
:host { width: 100%; }
.fd-page-break {
  display: flex; align-items: center; gap: 8px; font: 500 var(--fd-text-xs, 0.6875rem) var(--mui-typography-fontFamily, Roboto, sans-serif);
  letter-spacing: 0.06em; text-transform: uppercase; color: var(--mui-palette-text-secondary, #666);
}
.fd-page-break::before, .fd-page-break::after {
  content: ""; flex: 1 1 auto; border-top: 1px dashed var(--mui-palette-divider, rgba(0, 0, 0, 0.23));
}
"""

# A block's handle sits in the margin left of the column, except on phones and narrow split panes.
_BLOCK_CSS = """
:host {
  margin-left: -38px !important;
  width: calc(100% + 38px) !important;
  max-width: none !important;
}
@media (max-width: 599.95px) {
  :host { margin-left: 0 !important; width: 100% !important; }
}
@container (max-width: 720px) {
  :host { margin-left: 0 !important; width: 100% !important; }
}
"""

_SELECTED_CSS = """
:host(.fd-report-selected) {
  outline: 2px solid var(--mui-palette-primary-main, #0072b5);
  outline-offset: 4px;
  border-radius: var(--fd-radius-md, 8px);
}
"""

_NODE_KEY_PREFIX = "fd-report-node-key-"
_SELECTED_CLASS = "fd-report-selected"


class ReportSelection(JSComponent):
    """Scrolls a selected report block into view and reports clicks on node blocks."""

    active = param.Boolean(default=False, doc="Whether clicks select blocks on the canvas.")

    scroll_target = param.Dict(
        default={}, doc="Key and sequence of the block to scroll into view."
    )

    _esm = "report_view_report_selection.js"

    def __init__(self, on_select: t.Callable[[str], None] | None = None, **params):
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "fixed")
        super().__init__(**params)
        self.on_select = on_select

    def _handle_msg(self, msg):
        if isinstance(msg, dict) and msg.get("type") == "select" and self.on_select is not None:
            key = msg.get("key")
            if isinstance(key, str):
                self.on_select(key)


_HANDLE_CSS = """
:host { opacity: 0.6; }
:host(:hover), :host(:focus-within) { opacity: 1; }
"""

# A block's resize handle: a grip centred on its bottom edge, over a line that shows on hover.
_RESIZE_ROW_CSS = """
:host { position: relative; z-index: 1; height: 20px; margin-top: -10px !important; }
:host::before {
  content: ""; position: absolute; left: 0; right: 0; top: 50%; border-top: 2px solid transparent;
  transition: border-color 0.15s;
}
:host(:hover)::before, :host(:focus-within)::before {
  border-top-color: var(--mui-palette-primary-main, #0072b5);
}
"""

# The place to insert a block shows faintly until pointed at or focused.
_SLOT_CSS = """
:host { min-height: 28px; opacity: 0.35; transition: opacity 0.15s; }
:host(:hover), :host(:focus-within), :host(.fd-report-insert-last) { opacity: 1; }
@media (hover: none) { :host { opacity: 1; } }
"""

# Text edited in place reads as text, with its underline only on hover and focus.
_IN_PLACE_SX = {
    "& .MuiInput-underline:not(:hover):not(.Mui-focused)::before": {
        "borderBottomColor": "transparent"
    },
}

_NAME_CSS = """
.fd-report-name {
  font: var(--fd-text-sm, 0.75rem)/20px "Roboto Mono", monospace; padding: 0 8px; border-radius: var(--fd-radius-sm, 4px);
  white-space: nowrap;
  color: var(--mui-palette-text-primary, #212121);
  background: var(--mui-palette-action-selected, rgba(0, 0, 0, 0.08));
}
"""


# The blocks never scroll, and once they are replaced Panel puts the Column's scroll
# button first among them, where the gap after it would move every block down.
_NO_SCROLL_BUTTON = ".scroll-button { display: none !important; }"


class ReportView(Viewer):
    """The Report view of a :class:`~panel_flowdash.editor.FlowDash` editor."""

    editor = param.Parameter(doc="The FlowDash editor whose dashboard the report shows.")

    shown = param.Boolean(
        default=False,
        doc="""
        Whether the view is on screen. While hidden it neither follows the
        outputs its text shows nor rebuilds, and catches up when shown.""",
    )

    def __init__(self, **params):
        super().__init__(**params)
        editor = self.editor
        self._pending = False
        # Whether the view shows a report loading, see `show_loading`, which it then does not rebuild.
        self._loading = False
        # Whether the build in progress shows placeholders for slow views, and the swaps for them.
        self._render_later = False
        self._rendering_later = False
        self._render_generation = 0
        self._swaps: list[t.Callable[[], bool]] = []
        # The wrappers of node views, kept while they show the same view, so a rebuild
        # does not render them again.
        self._wrappers: dict[tuple, Viewable] = {}
        # Rendered node wrappers by instance id in the current build, and stable CSS keys.
        self._node_wrappers: dict[str, Viewable] = {}
        self._node_keys: dict[str, str] = {}
        self._key_nodes: dict[str, str] = {}
        self._node_key_counter = itertools.count()
        self._scroll_seq = 0
        self._selection = ReportSelection(
            on_select=self._on_block_clicked, active=editor._is_split
        )
        # Group and turn sections kept across syncs so moving blocks does not release
        # and recreate the views inside them.
        self._group_sections: dict[str, tuple[pn.Column, pmui.Typography]] = {}
        self._turn_sections: dict[str, dict[str, t.Any]] = {}
        # The warning each node's caption showed at the last rebuild, see `_on_provenance`.
        self._warnings: dict[str, Provenance | None] = {}
        self._control_wrappers: dict[str, pn.Column] = {}
        # Text blocks and the filters line, refilled when an output they read changes.
        self._texts: list[tuple[pn.pane.HTML, str]] = []
        self._watchers: list[tuple[t.Any, t.Any]] = []
        self._filters: list[str] = []

        self._controls = pn.FlexBox(margin=0, stylesheets=[_INLINE])
        # After the last widget, on the line of its input, and right-aligned where there is room.
        self._controls_hint = pmui.Typography(
            "The dashboard's controls. Changing one updates the report.",
            variant="caption",
            margin=(5, 8),
            styles={"margin-left": "auto"},
            # Typography pads the text by 3px, so a 34px line makes it as tall as an input.
            sx={"color": "text.secondary", "lineHeight": "34px", "display": "block"},
            stylesheets=[_HIDE_BELOW_LG],
        )
        from panel_flowdash.ui.global_filters import FilterBar

        # The dashboard's global filters, read only here: they are added in the View.
        self._filter_bar = FilterBar(filters=editor._global_filters)
        self._filter_bar.param.watch(lambda _event: self._sync_controls(), "has_content")
        editor._global_filters.param.watch(self._schedule_values, ["filters", "values"])
        self._controls_row = pn.FlexBox(
            self._filter_bar,
            self._controls,
            self._controls_hint,
            align_items=_ROW_ALIGN,
            flex_wrap="wrap",
            gap=_ROW_GAP,
            margin=0,
            sizing_mode="stretch_width",
            styles={"padding": "8px 24px 4px"},
            css_classes=["fd-report-controls"],
            stylesheets=[_CONTROLS_CSS],
        )
        self._filters_chip = pmui.Button(
            label="Filters",
            icon="tune",
            variant="outlined",
            size="small",
            margin=0,
            sx={
                "borderRadius": "var(--fd-radius-full, 999px)",
                "textTransform": "none",
                "whiteSpace": "nowrap",
            },
            css_classes=["fd-report-filters-chip"],
        )
        self._filters_chip.on_click(self._toggle_filters)
        self._contents = ReportContents(variant="list", margin=0, sizing_mode="stretch_width")
        self._contents_chip = ReportContents(variant="chip", margin=0)
        self._phone_row = pn.Row(
            self._filters_chip,
            self._contents_chip,
            margin=0,
            sizing_mode="stretch_width",
            styles={"padding": "12px 16px", "gap": "8px"},
            css_classes=["fd-report-phone-row"],
            stylesheets=[_PHONE_ROW_CSS],
        )

        self._meta = pn.pane.HTML(
            "",
            margin=0,
            sizing_mode="stretch_width",
            styles={"flex": "1 1 auto", "min-width": "0"},
            stylesheets=[_META_CSS],
        )
        self._title = pmui.Typography(
            "",
            variant="h4",
            margin=0,
            sx={"fontWeight": 400, "fontSize": {"xs": "1.75rem", "sm": "2.125rem"}},
            css_classes=["fd-report-title"],
        )
        self._title_input = pmui.TextInput(
            value="",
            placeholder="Report title",
            variant="standard",
            margin=0,
            sizing_mode="stretch_width",
            visible=False,
            sx={
                **_IN_PLACE_SX,
                "& .MuiInputBase-input": {"fontSize": {"xs": "1.75rem", "sm": "2.125rem"}},
            },
            css_classes=["fd-report-title-input"],
        )
        self._syncing_title = False
        self._title_input.param.watch(self._on_title, "value")
        self._origin_prefix = pmui.Typography(
            "Made from the dashboard",
            variant="caption",
            margin=0,
            sx={"color": "text.secondary"},
        )
        self._origin_link = pmui.Button(
            label="",
            variant="text",
            size="small",
            margin=0,
            sx={
                "minWidth": 0,
                "p": 0,
                "textTransform": "none",
                "fontSize": "var(--fd-text-sm, 0.75rem)",
                "lineHeight": "1.2",
                "fontWeight": 500,
            },
            css_classes=["fd-report-origin-link"],
        )
        self._origin_asset_id: str | None = None
        # The origin line's (cache key, info), so a rebuild does not query the store.
        self._origin_cache: tuple[tuple, t.Any] | None = None
        self._origin_link.on_click(self._on_origin_click)
        self._origin_suffix = pmui.Typography(
            "",
            variant="caption",
            margin=0,
            sx={"color": "text.secondary"},
        )
        self._origin_row = pn.FlexBox(
            self._origin_prefix,
            self._origin_link,
            self._origin_suffix,
            flex_wrap="wrap",
            align_items="center",
            gap=px(2),
            margin=0,
            sizing_mode="stretch_width",
            visible=False,
            css_classes=["fd-report-origin"],
        )
        self._notice_text = pmui.Typography(
            "",
            variant="body2",
            margin=0,
            sx={"color": "inherit"},
            styles={"flex": "1 1 auto", "min-width": "0"},
        )
        self._notice = pmui.Paper(
            pn.FlexBox(
                notice_icon("info", "info"),
                self._notice_text,
                flex_wrap="nowrap",
                align_items="center",
                gap="12px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            elevation=0,
            margin=0,
            sizing_mode="stretch_width",
            sx={
                **notice_sx("info"),
                "py": px(2),
                "pl": px(5),
                "pr": px(3),
            },
            css_classes=["fd-report-derived"],
        )
        self._blocks = pn.Column(
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "24px"},
            stylesheets=[_FIT_CONTENT, _NO_SCROLL_BUTTON],
        )
        # Edit mode: the blocks with handles and menus, and the bar inserting a block between them.
        self._edit_items: list[_EditItem] = []
        self._editors: list[tuple[TextBlockEditor, str]] = []
        self._insert_bar = InsertBar(
            on_insert=self._insert, on_ask=self._ask, on_close=self._close_insert
        )
        self._edit_blocks = pn.Column(
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-report-blocks"],
            stylesheets=[_FIT_CONTENT],
        )
        self._slots: list[tuple[pn.FlexBox, pmui.IconButton]] = []
        self._insert_index: int | None = None
        self._ask_state: _InlineAsk | None = None
        self._ask_dashboard_id: str | None = None
        self._ask_picker: t.Any = None
        self._ask_picker_model_id: str | None = None
        self._ask_progress_text = text_typography(
            "Asking AI…",
            variant="body2",
            margin=0,
            sx={"color": "inherit"},
            styles={"flex": "1 1 auto", "min-width": "0"},
        )
        self._ask_cancel_btn = pmui.Button(
            label="Cancel",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-report-ask-cancel"],
        )
        self._ask_cancel_btn.on_click(lambda _event: self._cancel_ask())
        self._ask_progress_card = pmui.Paper(
            pn.FlexBox(
                pmui.CircularProgress(size=18, margin=0),
                self._ask_progress_text,
                self._ask_cancel_btn,
                flex_wrap="nowrap",
                align_items="center",
                gap="12px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            elevation=0,
            margin=0,
            sizing_mode="stretch_width",
            sx={**notice_sx("info"), "p": px(4)},
            css_classes=["fd-report-ask-progress"],
        )
        self._ask_error_text = text_typography(
            "",
            variant="body2",
            margin=0,
            sx={"color": "inherit"},
            styles={"flex": "1 1 auto", "min-width": "0"},
        )
        self._ask_retry_input = pmui.TextInput(
            placeholder="Describe what to add to the report…",
            size="small",
            margin=0,
            sizing_mode="stretch_width",
            sx={"& .MuiInputBase-root": {"backgroundColor": "background.paper"}},
            css_classes=["fd-report-ask-retry-input"],
        )
        self._ask_retry_input.param.watch(lambda _event: self._retry_ask(), "enter_pressed")
        self._ask_retry_btn = pmui.Button(
            label="Retry",
            icon="refresh",
            variant="contained",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-report-ask-retry"],
        )
        self._ask_retry_btn.on_click(lambda _event: self._retry_ask())
        self._ask_dismiss_btn = pmui.Button(
            label="Dismiss",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["fd-report-ask-dismiss"],
        )
        self._ask_dismiss_btn.on_click(lambda _event: self._dismiss_ask())
        self._ask_error_card = pmui.Paper(
            pn.FlexBox(
                notice_icon("error_outline", "error"),
                self._ask_error_text,
                flex_wrap="nowrap",
                align_items="center",
                gap="8px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            self._ask_retry_input,
            pn.FlexBox(
                pn.Spacer(height=0, margin=0, styles={"flex": "1 1 auto"}),
                self._ask_dismiss_btn,
                self._ask_retry_btn,
                flex_wrap="nowrap",
                align_items="center",
                gap="8px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            elevation=0,
            margin=0,
            sizing_mode="stretch_width",
            sx={**notice_sx("error"), "p": px(4), "gap": "8px"},
            css_classes=["fd-report-ask-error"],
        )
        self._drag = BlockDrag(on_move=self._move)
        self._resize = BlockResize(on_resize=self._resize_block, sized_class=SIZED_CLASS)
        self._open_text: int | None = None
        self._authoring = False
        self._export = editor._report_export
        self._edit_button = pmui.Button(
            label="Edit report",
            icon="edit",
            variant="outlined",
            size="small",
            margin=0,
            sx={
                "textTransform": "none",
                "whiteSpace": "nowrap",
                "&.MuiButton-sizeSmall": {"py": 0.5},
            },
            css_classes=["fd-report-edit"],
            visible=False,
        )
        self._edit_button.on_click(lambda _event: self._enter_edit())
        self._header = pn.Column(
            pn.FlexBox(
                self._meta,
                self._edit_button,
                self._export.button,
                flex_wrap="nowrap",
                align_items="center",
                gap="8px",
                margin=0,
                sizing_mode="stretch_width",
                styles={"min-height": "30px"},
            ),
            self._title,
            self._title_input,
            self._origin_row,
            self._notice,
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "12px"},
        )
        self._article = pmui.Paper(
            self._header,
            self._blocks,
            variant="outlined",
            margin=0,
            sizing_mode="stretch_width",
            sx={
                "pt": {"xs": 2.5, "sm": 5.5},
                "pb": {"xs": 4, "sm": 7},
                "gap": "24px",
                "borderRadius": {"xs": 0, "sm": 1},
                "border": {"xs": 0, "sm": 1},
                "borderColor": {"sm": "divider"},
                # The sheet is a card on the page; on a phone it is the page.
                "bgcolor": {"xs": "transparent", "sm": SURFACE_CARD},
            },
            css_classes=["fd-report-article"],
            stylesheets=[_ARTICLE_CSS],
        )
        self._body = pn.FlexBox(
            pn.Column(
                self._contents,
                margin=0,
                css_classes=["fd-report-side"],
                stylesheets=[_SIDE_CSS, _CONTENTS_SIDE_CSS],
            ),
            self._article,
            pn.Spacer(margin=0, stylesheets=[_SIDE_CSS]),
            flex_wrap="nowrap",
            justify_content="center",
            align_items="flex-start",
            gap="32px",
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[_BODY_CSS],
        )
        self._layout = pn.Column(
            self._controls_row,
            pn.Column(
                self._phone_row,
                self._body,
                self._drag,
                self._resize,
                self._insert_bar.ask_keys,
                self._selection,
                margin=0,
                scroll="y-auto",
                sizing_mode="stretch_both",
                css_classes=["fd-report-scroll"],
                stylesheets=[_SCROLL_CSS],
            ),
            margin=0,
            sizing_mode="stretch_both",
            css_classes=["flowdash-report"],
            stylesheets=[_LAYOUT_CSS],
        )
        editor.param.watch(
            self.schedule,
            ["dashboard", "read_only", "provenance", "editable", "run_pending", "running_pending"],
        )
        editor.param.watch(
            self._sync_ask_controls,
            ["ask_report", "ask_report_models", "read_only"],
        )
        self._sync_ask_controls()
        editor._flow.param.watch(self._on_canvas_selection, "selection")
        # A node's provenance can come to warn about its numbers after a run, which its caption
        # says. The view lives as long as the editor, so the listener is never removed.
        editor._provenance_listeners.append(self._on_provenance)

    def __panel__(self):
        """Render the view."""
        return self._layout

    # ------------------------------------------------------------------
    # Keeping up with the dashboard
    # ------------------------------------------------------------------

    @param.depends("shown", watch=True)
    def _on_shown(self):
        if self.shown:
            self.schedule()
        else:
            self._unwatch()
            if self._rendering_later:
                self._render_generation += 1
                self._rendering_later = False
                self.editor.sync_loading_bar()

    @property
    def rendering_first_view(self) -> bool:
        """Whether the report shows a load's placeholders, or has its first build or block swaps to come."""
        return (
            self._loading
            or self._rendering_later
            or (self._pending and "report" in self.editor._views_later)
        )

    def _document(self):
        """Return the server document the view is rendered in, None if it is not on a page yet.

        Rebuilds are scheduled on it rather than on ``pn.state.curdoc``, which
        is unset or another document when the editor is changed from outside
        the session, e.g. by an agent or a test, so a rebuild always runs on
        the session's event loop, under its lock, in one batch.
        """
        for model, _parent in list(self._layout._models.values()):
            doc = model.document
            if doc is not None and doc.session_context is not None:
                return doc
        return None

    def schedule(self, *_events):
        """Rebuild the report soon, once for a burst of changes, while it is on screen."""
        if not self.shown or self._pending:
            return
        doc = self._document()
        if doc is None:
            self.sync()
            return
        self._pending = True

        def run():
            self._pending = False
            self.sync()
            self.editor.sync_loading_bar()

        doc.add_timeout_callback(run, _COALESCE_MS)

    def _on_provenance(self, only: set[str] | None):
        """Rebuild the report if the warning of a node it shows changed, e.g. after a run."""
        if not self.shown:
            return
        nodes = self._warnings if only is None else [n for n in only if n in self._warnings]
        if any(self._node_warning(n) != self._warnings[n] for n in nodes):
            self.schedule()

    def _node_warning(self, instance_id: str) -> Provenance | None:
        """Return the warning a node's caption shows: none under a placeholder, as in the export."""
        editor = self.editor
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        if item is None or "placeholder" in item or editor._node_restricted(instance_id):
            return None
        return editor.provenance_warning(instance_id)

    def _schedule_values(self, *_events):
        if not self.shown:
            return
        doc = self._document()
        if doc is None:
            self._refill()
            return
        doc.add_next_tick_callback(self._refill)

    def _refill(self):
        for pane, text in self._texts:
            rendered = render_report_text(self.editor, text, VALUE_CLASS)
            if pane.object != rendered:
                pane.object = rendered
        for text_editor, text in self._editors:
            rendered = render_report_text(self.editor, text, VALUE_CLASS)
            if text_editor.editor.html != rendered:
                text_editor.editor.html = rendered
        meta = self._meta_html()
        if self._meta.object != meta:
            self._meta.object = meta

    def _unwatch(self):
        for state, watcher in self._watchers:
            try:
                state.param.unwatch(watcher)
            except Exception:  # pragma: no cover - the state went with its node
                pass
        self._watchers = []

    def _watch_outputs(self, refs: t.Iterable[tuple[str, str]]):
        """Refill the text and the filters line when one of the outputs *refs* (instance id, port) changes."""
        self._unwatch()
        graph = self.editor.graph
        seen = set()
        for instance_id, port in refs:
            if (instance_id, port) in seen:
                continue
            seen.add((instance_id, port))
            state = graph.get_state(instance_id)
            if state is not None and port in state.param:
                self._watchers.append((state, state.param.watch(self._schedule_values, port)))

    # ------------------------------------------------------------------
    # Building the document
    # ------------------------------------------------------------------

    @pn.io.hold()
    def show_loading(self, model: AssetModel, items: dict[str, dict]):
        """Show the report *model* saves while it loads: its title and text, and its nodes as placeholders.

        Built from the saved blocks and *items*, the model's items by instance
        id as the editor holds them once loaded, at the heights the blocks
        saved, in the page the report then shows in, so its blocks take their
        places as it loads. The editor's dashboard is the one before, so the
        view does not rebuild until `end_loading`.
        """
        self._loading = True
        editor = self.editor
        report = model.report or {}
        blocks = report.get("blocks") or ()
        body = {block["node"] for block in blocks if block_kind(block) == "node"}
        # The controls that are not blocks are the report's filters, above it.
        controls = [
            iid
            for iid, item in items.items()
            if iid not in body and editor._loading_kind(item) == "control"
        ]
        self._controls[:] = [_loading_control() for _ in controls]
        self._controls_row.visible = bool(controls)
        self._contents_items = []
        self._anchor = 0
        self._title.object = escape_markdown(report.get("title") or model.title or "")
        self._title.visible = True
        self._title_input.visible = False
        self._edit_button.visible = False
        self._notice.visible = False
        self._meta.object = ""
        self._clear_editing()
        objects = []
        for block in blocks:
            kind = block_kind(block)
            if kind == "heading":
                objects.append(self._heading(block["heading"], block.get("level", 1)))
            elif kind == "text":
                objects.append(self._loading_text(block["text"]))
            elif kind == "node" and block["node"] in items:
                objects.append(
                    self._loading_node(block, editor._loading_kind(items[block["node"]]))
                )
        self._blocks.objects = objects or [self._caption(EMPTY_TEXT)]
        if self._article.objects[1] is not self._blocks:
            self._article.objects = [self._header, self._blocks]
        self._contents.items = self._contents_items
        self._contents_chip.items = self._contents_items
        self._contents.visible = bool(self._contents_items)
        self._contents_chip.visible = bool(self._contents_items)

    def end_loading(self):
        """Let the view rebuild again, from the dashboard the editor has loaded."""
        self._loading = False

    def _loading_text(self, text: str) -> Viewable:
        """Return a text block of a report loading, its placeholders left empty until its nodes run."""
        return pn.pane.HTML(
            render_report_text(None, text, VALUE_CLASS),
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[_PROSE_CSS],
            css_classes=["fd-report-text"],
        )

    def _loading_node(self, block: dict, kind: str | None) -> Viewable:
        """Return a node block of a report loading, framed at the height it saved.

        Charts, tables and data previews, or what is not imported yet, as
        `_node_body` sizes them; the rest takes about a KPI's height.
        """
        sized = kind in (None, "chart", "table", "data")
        height = block.get("height") or (BLOCK_HEIGHT if sized else VIEW_LOADING_MIN_HEIGHT)
        objects: list[Viewable] = [
            pn.Column(
                view_loading(),
                height=int(height),
                margin=0,
                sizing_mode="stretch_width",
                css_classes=[SIZED_CLASS],
            )
        ]
        if caption := block.get("caption"):
            objects.append(
                text_typography(caption, variant="body2", margin=0, sx={"color": "text.secondary"})
            )
        return pmui.Paper(
            *objects,
            variant="outlined",
            margin=0,
            sizing_mode="stretch_width",
            sx=_FRAME_SX,
            css_classes=["fd-report-node"],
            stylesheets=[_HOST_FITS_CONTENT],
        )

    @pn.io.hold()
    def sync(self):
        """Build the report from the dashboard as it is now."""
        if not self.shown or self._loading:
            return
        editor = self.editor
        resolved = report_blocks(editor)
        self._render_later = editor.take_views_later("report")
        self._swaps = []
        self._texts = []
        self._editors = []
        self._contents_items: list[dict] = []
        self._anchor = 0
        self._used: set[str] = set()
        self._node_wrappers = {}
        self._used_groups: set[str] = set()
        self._used_turns: set[str] = set()
        self._warnings = {}
        self._refs: list[tuple[str, str]] = []
        items = {item["instance_id"]: item for item in editor._tile_items}
        body_nodes = {b["node"] for b in resolved.blocks if "node" in b}
        self._filters = [
            iid
            for iid in resolved.filters
            if iid in items and iid not in body_nodes and self._shown_tile(iid)
        ]
        self._used.update(self._filters)
        self._sync_controls()

        editing = self._editing()
        dashboard_id = getattr(editor.dashboard, "asset_id", None)
        if self._ask_state is not None and self._ask_dashboard_id != dashboard_id:
            self._cancel_ask(relayout=False)
        authoring = self._authoring = editing
        self._edit_button.visible = not editing and not editor.read_only
        self._title.object = escape_markdown(resolved.title)
        self._title.visible = not authoring
        self._title_input.visible = authoring
        if authoring and self._title_input.value != resolved.title:
            self._syncing_title = True
            try:
                self._title_input.value = resolved.title
            finally:
                self._syncing_title = False
        self._sync_origin()
        self._notice.visible = resolved.derived
        hint = CUSTOMIZE_HINT if editing else "" if editor.read_only else EDIT_HINT
        self._notice_text.object = escape_markdown(f"{DERIVED_NOTICE} {hint}".strip())

        if authoring:
            if self._blocks.objects:
                self._blocks.objects = []
            self._sync_editing(resolved.blocks)
            body = self._edit_blocks
        else:
            self._clear_editing()
            objects: list[Viewable] = []
            total = len(resolved.blocks)
            for idx, block in enumerate(resolved.blocks):
                try:
                    rendered = self._block(block)
                    objects += rendered
                    if (
                        rendered
                        and editor.provenance
                        and block_kind(block) != "turn"
                        and (origin := block.get("origin"))
                    ):
                        next_origin = (
                            resolved.blocks[idx + 1].get("origin") if idx + 1 < total else None
                        )
                        if (
                            next_origin != origin
                            and (turn := self._agent_turn(origin)) is not None
                        ):
                            objects.append(self._block_how_made_row(block, turn))
                except Exception:
                    logger.exception("Could not show a report block: %r", block)
            objects = self._row_kpis(objects, list(self._blocks.objects))
            if not objects:
                objects = [self._caption(EMPTY_TEXT)]
            self._blocks.objects = objects
            body = self._blocks
        if self._article.objects[1] is not body:
            self._article.objects = [self._header, body]

        self._wrappers = {k: v for k, v in self._wrappers.items() if k[0] in self._used}
        self._group_sections = {
            gid: entry for gid, entry in self._group_sections.items() if gid in self._used_groups
        }
        self._turn_sections = {
            tid: entry for tid, entry in self._turn_sections.items() if tid in self._used_turns
        }
        live_nodes = self._used | {
            item.ident
            for item in self._edit_items
            if item.kind == "node" and item.ident is not None
        }
        if self._node_keys:
            self._node_keys = {
                iid: key for iid, key in self._node_keys.items() if iid in live_nodes
            }
            self._key_nodes = {key: iid for iid, key in self._node_keys.items()}
        self._sync_selection(scroll=False)
        self._contents.items = self._contents_items
        self._contents_chip.items = self._contents_items
        self._contents.visible = bool(self._contents_items)
        self._contents_chip.visible = bool(self._contents_items)
        for iid in self._filters:
            port = self._first_output(iid)
            if port is not None:
                self._refs.append((iid, port))
        self._watch_outputs(self._refs)
        self._meta.object = self._meta_html()
        self._render_later = False
        self._render_generation += 1
        generation = self._render_generation
        if self._swaps:
            self._rendering_later = True
            editor.sync_loading_bar()

            def done():
                if self._render_generation == generation:
                    self._rendering_later = False
                    editor.sync_loading_bar()

            render_in_turn(self._swaps, on_done=done)
        elif self._rendering_later:
            self._rendering_later = False
            editor.sync_loading_bar()

    def _sync_origin(self):
        """Show 'Made from the dashboard <link> on <date> · its own copy of the dataflow' under the title."""
        info = self._origin_info()
        if not info:
            self._origin_asset_id = None
            self._origin_row.visible = False
            return
        source_id, source_title, date_text = info
        self._origin_asset_id = source_id
        self._origin_link.label = source_title
        prefix = f"on {date_text} · " if date_text else "· "
        self._origin_suffix.object = f"{prefix}its own copy of the dataflow"
        self._origin_row.visible = True

    def _origin_info(self):
        """Return the report's origin, cached per asset until the bar reloads its related siblings."""
        editor = self.editor
        provider = getattr(editor, "_report_origin", None)
        report = editor.dashboard
        if not editor.is_report or not callable(provider) or report is None:
            return None
        bar = getattr(editor, "_dashboard_bar", None)
        key = (report.asset_id, report.source, getattr(bar, "related_generation", None))
        if self._origin_cache is None or self._origin_cache[0] != key:
            self._origin_cache = (key, provider(report))
        return self._origin_cache[1]

    def _on_origin_click(self, _event):
        opener = getattr(self.editor, "_on_open_asset", None)
        if self._origin_asset_id and callable(opener):
            opener(self._origin_asset_id)

    def _shown_tile(self, instance_id: str) -> bool:
        return tile_layout.tile_entry(self.editor, instance_id).get("visible") is not False

    def _first_output(self, instance_id: str) -> str | None:
        editor = self.editor
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        return spec.outputs[0].name if spec is not None and spec.outputs else None

    def _node_title(self, item: dict) -> str:
        """Return the title a node goes by in the report: its label, else its tile's title."""
        label = (item.get("config") or {}).get("label")
        if isinstance(label, str) and label.strip():
            return label.strip()
        return tile_layout.tile_title(self.editor, item)

    def _meta_html(self) -> str:
        """Return the line above the title: live, and the values the controls hold."""
        editor = self.editor
        parts = []
        items = {item["instance_id"]: item for item in editor._tile_items}
        for iid in self._filters:
            if editor._node_restricted(iid):
                continue
            port = self._first_output(iid)
            text = control_text(editor, iid, port) if port else ""
            if not text or len(text) > 60:
                continue
            title = self._node_title(items[iid])
            parts.append(f"{html.escape(title)}: {html.escape(text)}")
        filters = editor._global_filters
        for column, keep in filters.active().items():
            entry = filters.entry(column) or {"column": column}
            text = (
                ", ".join(map(str, keep.values))
                if keep.op == "in"
                else " to ".join("…" if v is None else str(v) for v in keep.values)
            )
            if len(text) > 60:
                text = text[:59] + "…"
            parts.append(f"{html.escape(filter_label(entry))}: {html.escape(text)}")
        summary = f"<span>{' · '.join(parts)}</span>" if parts else ""
        return (
            f'<div class="fd-report-meta"><span class="fd-report-live">Live</span>{summary}</div>'
        )

    def _sync_controls(self):
        editor = self.editor
        views = []
        for iid in self._filters:
            view = self._view_of(iid)
            if view is None:
                continue
            wrapper = self._control_wrappers.get(iid)
            if wrapper is None or wrapper[0] is not view:
                wrapper = self._control_wrappers[iid] = pn.Column(
                    view,
                    margin=0,
                    width=_row_width(view),
                    styles={"max-width": "100%"},
                    stylesheets=[
                        *([] if getattr(view, "height", None) else [_FIT_CONTENT]),
                        _ON_LINE,
                    ],
                    css_classes=["fd-report-control"],
                )
            views.append(wrapper)
        self._control_wrappers = {
            iid: w for iid, w in self._control_wrappers.items() if iid in self._filters
        }
        if list(self._controls) != views:
            self._controls[:] = views
        filters = len(editor._global_filters.filters)
        shown = bool(views) or self._filter_bar.has_content
        self._controls_row.visible = shown
        self._filters_chip.visible = shown
        count = len(views) + filters
        self._filters_chip.label = f"Filters · {count}" if count else "Filters"
        self._phone_row.visible = shown or bool(editor._tile_items)

    def _toggle_filters(self, _event):
        classes = list(self._controls_row.css_classes)
        if "fd-report-filters-open" in classes:
            classes.remove("fd-report-filters-open")
        else:
            classes.append("fd-report-filters-open")
        self._controls_row.css_classes = classes
        self._filters_chip.variant = (
            "contained" if "fd-report-filters-open" in classes else "outlined"
        )

    def _next_anchor(self, label: str, badge: str | None = None) -> str:
        self._anchor += 1
        key = f"{id(self):x}-{self._anchor}"
        self._contents_items.append({"label": label, "key": key, "badge": badge})
        return f"fd-report-anchor-{key}"

    def _heading(self, text: str, level: int = 1, contents: bool = True, badge=None) -> Viewable:
        variant = {1: "h5", 2: "h6", 3: "subtitle1"}.get(level, "h5")
        size = {"fontSize": {1: "1.5rem", 2: "1.25rem"}[level]} if level < 3 else {}
        classes = ["fd-report-heading"]
        if contents and level < 3:
            classes.append(self._next_anchor(text, badge))
        return text_typography(
            text,
            variant=variant,
            margin=0,
            sx={"fontWeight": 400 if level == 1 else 500, "scrollMarginTop": "80px", **size},
            css_classes=classes,
        )

    def _sync_heading(
        self,
        heading: pmui.Typography,
        text: str,
        contents: bool = True,
        badge=None,
    ):
        """Update a cached section heading's text and TOC anchor in place."""
        escaped = escape_markdown(text)
        if heading.object != escaped:
            heading.object = escaped
        classes = ["fd-report-heading"]
        if contents:
            classes.append(self._next_anchor(text, badge))
        if list(heading.css_classes) != classes:
            heading.css_classes = classes

    def _caption(self, text: str) -> Viewable:
        return text_typography(text, variant="body2", margin=0, sx={"color": "text.secondary"})

    def _section(self, *objects: Viewable, step: int = 4, styles=None, **params) -> pn.Column:
        # Sections take the height of their content, not of a view that stretches.
        extra_sheets = list(params.pop("stylesheets", []))
        return pn.Column(
            *objects,
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": px(step), **(styles or {})},
            stylesheets=[_FIT_CONTENT, *extra_sheets],
            **params,
        )

    def _block(self, block: dict) -> list[Viewable]:
        kind = block_kind(block)
        if kind == "heading":
            return [self._heading(block["heading"], block.get("level", 1))]
        if kind == "text":
            return [self._text(block["text"])]
        if kind == "node":
            node = self._node(block["node"], block)
            return [node] if node is not None else []
        if kind == "group":
            return self._group(block["group"])
        return self._turn(block["turn"])

    def _watch_text(self, text: str):
        """Follow the outputs the placeholders of *text* read."""
        from panel_flowdash.agent.yaml_format import node_names

        ids = {name: iid for iid, name in node_names(self.editor._tile_items).items()}
        for name, port in dict.fromkeys(placeholder_refs(text)):
            iid = ids.get(name)
            if iid is not None:
                spec_port = self._port_of(iid, port)
                if spec_port is not None:
                    self._refs.append((iid, spec_port))

    def _text(self, text: str) -> Viewable:
        self._watch_text(text)
        pane = pn.pane.HTML(
            render_report_text(self.editor, text, VALUE_CLASS),
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[_PROSE_CSS],
            css_classes=["fd-report-text"],
        )
        self._texts.append((pane, text))
        return pane

    def _port_of(self, instance_id: str, port: str) -> str | None:
        editor = self.editor
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        if spec is None:
            return None
        resolved = spec.resolve_name(port)
        return resolved if any(p.name == resolved for p in spec.outputs) else None

    def _view_of(self, instance_id: str) -> Viewable | None:
        editor = self.editor
        index = next(
            (i for i, item in enumerate(editor._tile_items) if item["instance_id"] == instance_id),
            None,
        )
        if index is None or index >= len(editor._tile_objects):
            return None
        return editor._tile_objects[index]

    def _shows_table(self, item: dict, block: dict) -> bool:
        return shows_table(self.editor, item, block)

    def _node(self, instance_id: str, block: dict | None = None) -> Viewable | None:
        """Return a node's live output in the report: its tile's view, or its value as a table."""
        editor = self.editor
        block = block or {}
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        if item is None:
            return None
        if instance_id in self._used:
            return None
        self._used.add(instance_id)
        caption = block.get("caption")
        warning = self._warnings[instance_id] = self._node_warning(instance_id)
        kind = editor._tile_box(item).kind
        table = self._shows_table(item, block)
        framed = (
            kind != "text"
            and "placeholder" not in item
            and not editor._node_restricted(instance_id)
            and editor._tile_framed(item)
        )
        view = self._view_of(instance_id)
        comments = editor.comment_counts.get(f"node:{instance_id}", 0) if editor.on_comments else 0
        key = (
            instance_id,
            comments,
            id(view),
            kind,
            table,
            framed,
            caption,
            warning,
            block.get("height"),
            tile_layout.tile_entry(editor, instance_id).get("height"),
        )
        cached = self._wrappers.get(key)
        if cached is not None:
            self._node_wrappers[instance_id] = cached
            return cached
        if editor._node_restricted(instance_id) and "placeholder" not in item:
            body = self._caption(RESTRICTED_TEXT)
        else:
            body, kind = self._node_body(item, block, kind, table)
        objects = [body]
        if caption:
            objects.append(
                text_typography(caption, variant="body2", margin=0, sx={"color": "text.secondary"})
            )
        if warning is not None:
            objects.append(self._warning(warning))
        if comments:
            objects.append(self._comments_button(instance_id, comments))
        classes = [
            "fd-report-node",
            f"fd-report-{kind}",
            FLUSH_TABLES_CLASS,
            self._node_key(instance_id),
        ]
        if framed:
            wrapper = pmui.Paper(
                *objects,
                variant="outlined",
                margin=0,
                sizing_mode="stretch_width",
                sx=_FRAME_SX,
                css_classes=classes,
                stylesheets=[_HOST_FITS_CONTENT, _SELECTED_CSS],
            )
        else:
            wrapper = self._section(
                *objects, step=3, css_classes=classes, stylesheets=[_SELECTED_CSS]
            )
        wrapper.tags = [kind]
        self._wrappers[key] = wrapper
        self._node_wrappers[instance_id] = wrapper
        return wrapper

    def _node_key(self, instance_id: str) -> str:
        """Return the stable CSS key class for *instance_id* in this report view."""
        key = self._node_keys.get(instance_id)
        if key is None:
            key = f"{_NODE_KEY_PREFIX}{next(self._node_key_counter)}"
            self._node_keys[instance_id] = key
            self._key_nodes[key] = instance_id
        return key

    @staticmethod
    def _set_selected_class(view: Viewable, selected: bool):
        classes = list(view.css_classes)
        has_it = _SELECTED_CLASS in classes
        if selected and not has_it:
            view.css_classes = [*classes, _SELECTED_CLASS]
        elif not selected and has_it:
            view.css_classes = [c for c in classes if c != _SELECTED_CLASS]

    def _sync_selection(self, *, scroll: bool):
        """Highlight blocks whose nodes are selected on the canvas, and scroll to the first when *scroll*."""
        active = self.editor._is_split
        nodes = ((self.editor._flow.selection or {}).get("nodes") or []) if active else []
        selected = set(nodes)
        handled: set[str] = set()
        if self._authoring:
            for item in self._edit_items:
                if item.kind == "node" and item.ident is not None:
                    handled.add(item.ident)
                    self._set_selected_class(item.layout, item.ident in selected)
                else:
                    self._set_selected_class(item.layout, False)
        for iid, wrapper in self._node_wrappers.items():
            self._set_selected_class(wrapper, iid in selected and iid not in handled)
        if not scroll or not active:
            return
        for iid in nodes:
            if iid in handled or iid in self._node_wrappers:
                self._scroll_seq += 1
                self._selection.scroll_target = {
                    "key": self._node_key(iid),
                    "seq": self._scroll_seq,
                }
                break

    def sync_selection_active(self):
        """Keep block selection highlighting and clicks active only while split is open."""
        active = self.editor._is_split
        if self._selection.active != active:
            self._selection.active = active
        self._sync_selection(scroll=False)

    def _on_canvas_selection(self, _event):
        if self.shown and self.editor._is_split:
            self._sync_selection(scroll=True)

    def _on_block_clicked(self, key: str):
        if not self.editor._is_split:
            return
        iid = self._key_nodes.get(key)
        if iid is not None:
            self.editor._select_node(iid)

    def _comments_button(self, instance_id: str, count: int) -> Viewable:
        """Return the button under a node's block that opens its open comments."""
        button = pmui.Button(
            label=f"{count} open comment{'s' if count != 1 else ''}",
            icon="chat_bubble_outline",
            variant="text",
            size="small",
            margin=0,
            align="start",
            css_classes=["fd-report-comments"],
        )
        anchor = {"kind": "node", "id": instance_id}
        button.on_click(lambda _event: self.editor.open_comments(anchor))
        return button

    def _warning(self, provenance: Provenance) -> Viewable:
        """Return the caption line of a node whose provenance warns about its numbers, e.g. a row limit."""
        from panel_flowdash.ui.provenance import warning_chip

        objects: list[Viewable] = [warning_chip(provenance)]
        if provenance.detail:
            objects.append(
                text_typography(
                    provenance.detail, variant="body2", margin=0, sx={"color": "text.secondary"}
                )
            )
        return pn.Column(
            *objects,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-report-provenance-warning"],
        )

    def _node_body(self, item: dict, block: dict, kind: str, table: bool) -> tuple[Viewable, str]:
        editor = self.editor
        instance_id = item["instance_id"]
        if table:
            spec = editor._component_specs.get(item["component_id"])
            body = self._value(instance_id, spec.outputs[0].name)
            if block.get("height"):
                sized = {"height": int(block["height"]), "scroll": "y-auto"}
            else:
                sized = {"stylesheets": [_FIT_CONTENT]}
            return (
                self._shown_later(
                    pn.Column(
                        body,
                        margin=0,
                        sizing_mode="stretch_width",
                        css_classes=[SIZED_CLASS],
                        **sized,
                    )
                ),
                "table",
            )
        view = self._view_of(instance_id)
        if view is None:
            return self._caption("This output has nothing to show yet."), kind
        if "placeholder" in item:
            return view, "placeholder"
        if kind == "control":
            return pn.Column(view, margin=0, sizing_mode="stretch_width"), kind
        height = block_height(editor, item, block)
        if kind in ("chart", "table", "data"):
            # Taller content scrolls inside the block rather than over the caption below.
            height = int(height or BLOCK_HEIGHT)
            column = pn.Column(
                view,
                height=height,
                margin=0,
                sizing_mode="stretch_width",
                css_classes=[SIZED_CLASS],
                scroll="y-auto",
            )
            return self._shown_later(column), kind
        if block.get("height"):
            return (
                pn.Column(
                    view,
                    height=int(height),
                    margin=0,
                    sizing_mode="stretch_width",
                    scroll="y-auto",
                ),
                kind,
            )
        # KPIs and text take the height of their content.
        return (
            pn.Column(
                view,
                margin=0,
                sizing_mode="stretch_width",
                stylesheets=[_FIT_CONTENT],
            ),
            kind,
        )

    def _shown_later(self, column: pn.Column) -> pn.Column:
        """Show a placeholder in *column* until its view is rendered, while the report loads.

        The view takes the placeholder's place in a tick of its own once the
        report is on screen, see :func:`~panel_flowdash.ui.states.render_in_turn`.
        """
        if not self._render_later:
            return column
        view, placeholder = column.objects[0], view_loading()
        column.objects = [placeholder]

        def place(shown: Viewable):
            column.objects = [shown]

        def swap() -> bool:
            if not column.objects or column.objects[0] is not placeholder:
                return False
            swap_in(place, view, "a report block")
            return True

        self._swaps.append(swap)
        return column

    def _value(self, instance_id: str, port: str) -> Viewable:
        from panel_agents.components.renderers import render

        state = self.editor.graph.get_state(instance_id)

        def show(value):
            if value is None:
                return self._caption("No value yet.")
            try:
                return render(value, page_size=10)
            except Exception:
                logger.exception("Could not show the output of %s", instance_id)
                return self._caption("This output could not be shown.")

        if state is None or port not in state.param:
            return self._caption("No value yet.")
        return pn.panel(param.bind(show, state.param[port]), sizing_mode="stretch_width", margin=0)

    def _row_kpis(
        self, objects: list[Viewable], existing: list[Viewable] | None = None
    ) -> list[Viewable]:
        """Set consecutive KPI blocks side by side, as the dashboard shows them."""
        rows: list[Viewable] = []
        run: list[Viewable] = []
        existing_rows = {
            tuple(id(child) for child in obj.objects): obj
            for obj in (existing or ())
            if isinstance(obj, pn.FlexBox) and "fd-report-kpis" in obj.css_classes
        }

        def flush():
            if len(run) > 1:
                for obj in run:
                    if obj.styles.get("flex") != "1 1 140px" or obj.styles.get("min-width") != "0":
                        obj.styles = {**obj.styles, "flex": "1 1 140px", "min-width": "0"}
                key = tuple(id(obj) for obj in run)
                row = existing_rows.get(key)
                if row is None:
                    row = pn.FlexBox(
                        *run,
                        flex_wrap="wrap",
                        align_items="stretch",
                        gap="12px",
                        margin=0,
                        sizing_mode="stretch_width",
                        css_classes=["fd-report-kpis"],
                    )
                rows.append(row)
            else:
                rows.extend(run)
            run.clear()

        for obj in objects:
            if "kpi" in (getattr(obj, "tags", None) or []):
                run.append(obj)
                continue
            flush()
            if isinstance(obj, pn.Column) and "fd-report-section" in obj.css_classes:
                desired = self._row_kpis(list(obj.objects), list(obj.objects))
                if list(obj.objects) != desired:
                    obj.objects = desired
            rows.append(obj)
        flush()
        return rows

    def _group(self, group_id: str) -> list[Viewable]:
        editor = self.editor
        group = editor._groups.get(group_id)
        if group is None:
            return []
        members = [self._node(iid) for iid in group_members(editor, group_id)]
        members = [m for m in members if m is not None]
        if not members:
            return []
        self._used_groups.add(group_id)
        title = group.label or group_id
        cached = self._group_sections.get(group_id)
        if cached is None:
            heading = self._heading(title, 1)
            body = members if self._authoring else self._row_kpis(members)
            section = self._section(
                heading,
                *body,
                css_classes=["fd-report-section", "fd-report-group"],
            )
            self._group_sections[group_id] = (section, heading)
            return [section]
        section, heading = cached
        self._sync_heading(heading, title)
        body = members if self._authoring else self._row_kpis(members, list(section.objects[1:]))
        objects = [heading, *body]
        if list(section.objects) != objects:
            section.objects = objects
        return [section]

    def _how_made_button(self, instance_id: str) -> pmui.Button:
        how = pmui.Button(
            label="How was this made?",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none", "minWidth": 0, "px": 0.5, "py": 0},
            css_classes=["fd-report-how-made"],
        )
        how.on_click(lambda _event, iid=instance_id: self._how_made(iid))
        return how

    def _turn(self, turn_id: str) -> list[Viewable]:
        editor = self.editor
        turn = next((t for t in editor.turns if t.id == turn_id), None)
        if turn is None:
            return []
        if turn.status == "pending":
            return [self._pending_turn(turn)]
        if turn_id in self._used_turns:
            return []
        self._used_turns.add(turn_id)
        redacted = editor.run_redacted(turn.run) if turn.run is not None else editor.read_only
        who = "Answered by the assistant" if turn.actor == "agent" else "Edited by hand"
        title = turn.question if turn.question and not redacted else who
        outputs = turn_outputs(editor, turn.id)
        made_by_agent = next((iid for iid in outputs if editor.made_by_agent(iid)), None)
        nodes = [self._node(iid) for iid in outputs]
        nodes = [n for n in nodes if n is not None]
        cached = self._turn_sections.get(turn_id)
        if cached is None:
            heading = self._heading(title, 1)
            who_text = text_typography(
                who, variant="body2", margin=0, sx={"color": "text.secondary"}
            )
            meta: list[Viewable] = [who_text]
            if made_by_agent is not None:
                meta.append(self._how_made_button(made_by_agent))
            meta_row = pn.FlexBox(*meta, align_items="center", gap="8px", margin=0)
            header = self._section(heading, meta_row, step=2)
            empty = self._caption("The nodes this request made are no longer here.")
            body = nodes if self._authoring else self._row_kpis(nodes)
            section = self._section(
                header,
                *(body or [empty]),
                step=4,
                css_classes=["fd-report-section", "fd-report-turn"],
            )
            self._turn_sections[turn_id] = {
                "section": section,
                "header": header,
                "heading": heading,
                "who": who_text,
                "meta": meta_row,
                "made_by_agent": made_by_agent,
                "empty": empty,
            }
            return [section]
        section = cached["section"]
        self._sync_heading(cached["heading"], title)
        escaped_who = escape_markdown(who)
        if cached["who"].object != escaped_who:
            cached["who"].object = escaped_who
        if cached["made_by_agent"] != made_by_agent:
            cached["made_by_agent"] = made_by_agent
            meta = [cached["who"]]
            if made_by_agent is not None:
                meta.append(self._how_made_button(made_by_agent))
            cached["meta"].objects = meta
        body = nodes if self._authoring else self._row_kpis(nodes, list(section.objects[1:]))
        objects = [cached["header"], *(body or [cached["empty"]])]
        if list(section.objects) != objects:
            section.objects = objects
        return [section]

    def _run_pending(self, turn_id: str, button: pmui.Button | None = None):
        editor = self.editor
        if editor.run_pending is None or editor.read_only or turn_id in editor.running_pending:
            return
        if button is not None:
            # At once, before the rebuild the run sets off, so a second click does nothing.
            button.param.update(disabled=True, loading=True, label="Running")
        try:
            editor.run_pending(turn_id)
        except Exception:
            logger.exception("Running a question of the report failed")
            editor._notify("warning", "The question could not be run.", duration=5000)
            self.schedule()

    def _how_made(self, instance_id: str):
        self.editor.show_how_made(instance_id)

    def _agent_turn(self, turn_id: str | None) -> AssetTurn | None:
        if not self.editor.provenance or not turn_id:
            return None
        turn = next((t for t in self.editor.turns if t.id == turn_id), None)
        return turn if turn is not None and turn.actor == "agent" else None

    def _block_agent_turn(self, block: dict) -> AssetTurn | None:
        """Return the agent turn that created *block* (or its node), or None."""
        turn = self._agent_turn(block.get("origin"))
        if turn is not None:
            return turn
        if block_kind(block) == "node" and self.editor.made_by_agent(block["node"]):
            return self.editor.origin_turn(block["node"])
        return None

    def _show_block_how_made(self, block: dict):
        if block_kind(block) == "node" and self.editor.made_by_agent(block["node"]):
            self.editor.show_how_made(block["node"])
            return
        turn = self._block_agent_turn(block)
        if turn is not None:
            self.editor.show_turn_how_made(turn.id, title=self._block_label(block))

    def _block_how_made_row(self, block: dict, turn: AssetTurn) -> Viewable:
        button = pmui.Button(
            label="How was this made?",
            icon="auto_awesome",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none", "minWidth": 0, "px": 0.5, "py": 0},
            css_classes=["fd-report-how-made"],
        )
        button.on_click(lambda _event, block=dict(block): self._show_block_how_made(block))
        return pn.FlexBox(
            button,
            align_items="center",
            margin=0,
            css_classes=["fd-report-block-provenance"],
        )

    def _enter_edit(self):
        editor = self.editor
        if editor.read_only or editor.editable:
            return
        bar = getattr(editor, "_dashboard_bar", None)
        if bar is not None:
            bar.enter_edit()
        else:
            editor.editable = True

    def _pending_turn(self, turn: AssetTurn) -> Viewable:
        question = turn.question or "A planned question"
        anchor = self._next_anchor(question, "Not run")
        editor = self.editor
        runnable = editor.run_pending is not None and not editor.read_only
        running = turn.id in editor.running_pending
        run = pmui.Button(
            label="Running" if running else "Run",
            icon="play_arrow",
            variant="contained",
            size="small",
            disabled=not runnable or running,
            loading=running,
            description=None if runnable else RUN_UNAVAILABLE,
            margin=0,
            align="center",
            css_classes=["fd-report-run"],
        )
        run.on_click(
            lambda _event, turn_id=turn.id, button=run: self._run_pending(turn_id, button)
        )
        text = self._section(
            text_typography(
                question,
                variant="subtitle1",
                margin=0,
                sx={"fontWeight": 500, "color": "inherit", "lineHeight": 1.4},
            ),
            text_typography(PENDING_NOTE, variant="body2", margin=0, sx={"color": "inherit"}),
            step=1,
            styles={"flex": "1 1 220px", "min-width": "0"},
        )
        return pmui.Paper(
            pn.FlexBox(
                notice_icon("help", "warning"),
                text,
                run,
                flex_wrap="wrap",
                align_items="center",
                gap="12px 16px",
                margin=0,
                sizing_mode="stretch_width",
            ),
            elevation=0,
            margin=0,
            sizing_mode="stretch_width",
            sx={
                **notice_sx("warning"),
                "p": px(5),
                "scrollMarginTop": "80px",
            },
            css_classes=["fd-report-pending", anchor],
        )

    # ------------------------------------------------------------------
    # Authoring
    # ------------------------------------------------------------------

    def _editing(self) -> bool:
        """Whether the report can be edited here: in edit mode, by someone who may edit the dashboard."""
        editor = self.editor
        return bool(editor.editable and not editor.read_only)

    def _edit(self, report: dict, label: str, coalesce: bool = False) -> bool:
        """Apply a change to the report as one edit, telling the person if it cannot be made.

        Only typing and runs of arrow key resizes (*coalesce*) are batched with
        the quick edits around it, so a caption typed just before an arrow run
        joins the same version; any other gesture is a version of its own, so
        Undo steps back one at a time.
        """
        try:
            self.editor.set_report(report, label=label, coalesce=coalesce)
        except ValueError as exc:
            self.editor._notify(
                "warning", f"The report could not be changed: {exc}", duration=5000
            )
            return False
        return True

    def _current_report(self) -> dict[str, t.Any]:
        """Return the dashboard's report, or its derived blocks ready for an implicit first edit."""
        return self.editor.report or {"blocks": report_blocks(self.editor).blocks}

    def _on_title(self, event):
        if (
            self._syncing_title
            or not self._title_input.visible
            or not self._editing()
            or self._ask_running
        ):
            return
        report = self._current_report()
        title = (event.new or "").strip()
        current = report.get("title")
        dashboard = self.editor.dashboard
        # Match report_blocks()'s default title for an unsaved dashboard so leaving it
        # unchanged does not customize a derived report or store an "Untitled" override.
        own = dashboard.title if dashboard is not None else "Untitled"
        wanted = None if not title or title == own else title
        if wanted != current:
            self._edit(set_title(report, wanted), "Renamed the report", coalesce=True)

    @property
    def _ask_running(self) -> bool:
        return self._ask_state is not None and self._ask_state.status == "running"

    def _sync_ask_lock(self):
        locked = self._ask_running
        if self._authoring:
            self._drag.enabled = not locked
            self._resize.enabled = not locked
        self._title_input.disabled = locked
        for _slot, button in self._slots:
            button.disabled = locked
        for item in self._edit_items:
            item.handle.disabled = locked
            item.menu.disabled = locked
            if item.heading is not None:
                item.heading.disabled = locked
            if item.caption is not None:
                item.caption.disabled = locked
            if item.resize is not None:
                item.resize.disabled = locked
            if item.text is not None:
                if locked:
                    item.text.close()
                item.text.disabled = locked

    def _clear_editing(self):
        self._cancel_ask(relayout=False)
        self._edit_items = []
        self._drag.enabled = False
        self._resize.enabled = False
        self._title_input.disabled = False
        self._insert_index = None
        if self._edit_blocks.objects:
            self._edit_blocks.objects = []

    def _sync_editing(self, blocks: list[dict]):
        """Show the blocks with handles and menus, keeping the widgets of the blocks that stayed."""
        pool: dict[tuple, list[_EditItem]] = {}
        for item in self._edit_items:
            pool.setdefault((item.kind, item.ident), []).append(item)
        reused: set[int] = set()
        chosen: list[_EditItem | None] = []
        for block in blocks:
            kind = block_kind(block)
            matches = [i for i in pool.get((kind, block[kind]), []) if id(i) not in reused]
            item = matches[0] if matches else None
            if item is not None:
                reused.add(id(item))
            chosen.append(item)
        # A block whose text changed keeps the editor it was typed into.
        for index, block in enumerate(blocks):
            if chosen[index] is not None or index >= len(self._edit_items):
                continue
            old = self._edit_items[index]
            if old.kind == block_kind(block) and id(old) not in reused:
                chosen[index] = old
                reused.add(id(old))
        items = []
        labels = []
        for index, block in enumerate(blocks):
            item = chosen[index]
            kind = block_kind(block)
            key = block[kind] if kind in ("node", "group", "turn") else None
            if item is None or item.key != key:
                item = self._make_item(kind, key)
            try:
                self._update_item(item, index, block, len(blocks))
            except Exception:
                logger.exception("Could not show a report block: %r", block)
            items.append(item)
            labels.append(self._block_label(block))
        self._edit_items = items
        self._drag.enabled = not self._ask_running
        self._resize.enabled = not self._ask_running
        if self._insert_index is not None and self._insert_index > len(blocks):
            self._insert_index = None
        if self._ask_state is not None and self._ask_state.index > len(blocks):
            self._ask_state.index = len(blocks)
        if self._insert_index is not None:
            self._sync_insert_choices()
        self._lay_out_blocks(labels)
        if self._open_text is not None:
            index, self._open_text = self._open_text, None
            if index < len(items) and items[index].text is not None:
                items[index].text.open()

    @staticmethod
    def _set_order(obj: Viewable, position: int):
        order = str(position)
        if obj.styles.get("order") != order:
            obj.styles = {**obj.styles, "order": order}

    def _lay_out_blocks(self, labels: list[str] | None = None):
        """Show the blocks with a place to insert before each and after the last, or the open insert bar.

        Visual order is driven by CSS flex ``order`` while ``_edit_blocks.objects``
        keeps existing children in their current relative order (dropping only removed
        children and appending new ones), so reordering never detaches and re-inserts
        block DOM nodes in Panel's ``ColumnView.update_children``. As a trade-off, DOM
        and Tab/screen-reader order stays at insertion order while editing until Panel
        stops detaching or resetting shadow-DOM styles on ``ColumnView.update_children``.
        """
        items = self._edit_items
        if labels is None:
            labels = [item.handle.description.removeprefix("Drag to reorder: ") for item in items]
        objects: list[Viewable] = []
        ask = self._ask_state
        for index in range(len(items) + 1):
            if ask is not None and index == ask.index:
                objects.append(
                    self._ask_progress_card if ask.status == "running" else self._ask_error_card
                )
            elif index == self._insert_index:
                objects.append(self._insert_bar.__panel__())
            else:
                objects.append(self._slot(index, labels[index - 1] if index else None, len(items)))
            if index < len(items):
                objects.append(items[index].layout)
        for position, obj in enumerate(objects):
            self._set_order(obj, position)
        wanted = {id(obj) for obj in objects}
        stable = [obj for obj in self._edit_blocks.objects if id(obj) in wanted]
        seen = {id(obj) for obj in stable}
        stable.extend(obj for obj in objects if id(obj) not in seen)
        if list(self._edit_blocks.objects) != stable:
            self._edit_blocks.objects = stable
        self._sync_ask_lock()

    def _slot(self, index: int, after: str | None, count: int) -> pn.FlexBox:
        """Return the place to insert a block at *index*, after the block labelled *after*."""
        while len(self._slots) <= index:
            position = len(self._slots)
            button = pmui.IconButton(
                icon="add",
                size="small",
                margin=0,
                sx={"border": 1, "borderColor": "divider", "width": "28px", "height": "28px"},
                css_classes=["fd-report-insert-button"],
            )
            button.on_click(lambda _event, position=position: self._open_insert(position))
            slot = pn.FlexBox(
                button,
                justify_content="center",
                align_items="center",
                margin=0,
                sizing_mode="stretch_width",
                css_classes=["fd-report-insert"],
                stylesheets=[_SLOT_CSS],
            )
            self._slots.append((slot, button))
        slot, button = self._slots[index]
        description = f"Insert a block after {after}" if after else "Insert a block at the start"
        if button.description != description:
            button.description = description
        last = "fd-report-insert-last"
        classes = ["fd-report-insert", *([last] if index == count else [])]
        if slot.css_classes != classes:
            slot.css_classes = classes
        return slot

    def _block_label(self, block: dict) -> str:
        """Return a few words naming a block, for its drag handle."""
        editor = self.editor
        kind = block_kind(block)
        if kind == "heading":
            return f"heading {block['heading']}"[:80]
        if kind == "text":
            text = " ".join((block["text"] or "").split())
            return f"text {text[:40]}" if text else "empty text"
        if kind == "node":
            item = next((i for i in editor._tile_items if i["instance_id"] == block["node"]), None)
            return (self._node_title(item) if item else block["node"])[:80]
        if kind == "group":
            group = editor._groups.get(block["group"])
            return f"group {group.label if group and group.label else block['group']}"[:80]
        turn = next((t for t in editor.turns if t.id == block["turn"]), None)
        return f"question {turn.question}"[:80] if turn and turn.question else "question"

    def _make_item(self, kind: str, key: str | None) -> _EditItem:
        menu = pmui.MenuButton(
            label="",
            icon="more_vert",
            icon_size="20px",
            description="Block options",
            items=[],
            size="small",
            variant="text",
            color="default",
            margin=0,
            align="start",
            sx=_MENU_SX,
            stylesheets=menu_stylesheets(danger_last=True),
            css_classes=["fd-report-block-menu"],
        )
        page_break = pn.pane.HTML(
            '<div class="fd-page-break">Page break</div>',
            margin=(0, 0, 8, 0),
            sizing_mode="stretch_width",
            visible=False,
            stylesheets=[_PAGE_BREAK_CSS],
        )
        handle = pmui.IconButton(
            icon="drag_indicator",
            size="small",
            margin=(2, 0, 0, 0),
            sx={"cursor": "grab", "color": "text.secondary", "touchAction": "none"},
            css_classes=["fd-report-handle"],
            stylesheets=[_HANDLE_CSS],
        )
        layout = pn.Column(margin=0, sizing_mode="stretch_width", stylesheets=[_FIT_CONTENT])
        row = pn.FlexBox(
            handle,
            layout,
            flex_wrap="nowrap",
            align_items="flex-start",
            gap="8px",
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-report-block", f"fd-report-block-{kind}"],
            stylesheets=[_BLOCK_CSS, _SELECTED_CSS],
        )
        layout.styles = {"flex": "1 1 auto", "min-width": "0"}
        item = _EditItem(
            kind=kind, key=key, layout=row, menu=menu, page_break=page_break, handle=handle
        )
        menu.on_click(lambda choice, item=item: self._on_menu(item, choice))
        if kind == "heading":
            item.heading = pmui.TextInput(
                value="",
                placeholder="Heading",
                variant="standard",
                margin=0,
                sizing_mode="stretch_width",
                sx={**_IN_PLACE_SX, "& .MuiInputBase-input": {"fontSize": "1.5rem"}},
                css_classes=["fd-report-heading-input"],
            )
            item.heading.param.watch(
                lambda event, item=item: self._on_heading(item, event), "value"
            )
            row = pn.FlexBox(
                item.heading,
                menu,
                flex_wrap="nowrap",
                align_items="flex-start",
                gap="4px",
                margin=0,
                sizing_mode="stretch_width",
            )
            layout.objects = [page_break, row]
            return item
        if kind == "text":
            item.text = TextBlockEditor(
                "",
                "",
                on_commit=lambda text, item=item: self._on_text(item, text),
                on_open=lambda item=item: self._on_text_opened(item),
                stylesheets=[_PROSE_CSS],
            )
            row = pn.FlexBox(
                pn.Column(
                    item.text,
                    margin=0,
                    sizing_mode="stretch_width",
                    styles={"flex": "1 1 auto", "min-width": "0"},
                ),
                menu,
                flex_wrap="nowrap",
                align_items="flex-start",
                gap="4px",
                margin=0,
                sizing_mode="stretch_width",
            )
            layout.objects = [page_break, row]
            return item
        item.label = pmui.Typography(
            "",
            variant="caption",
            margin=0,
            sx={"color": "text.secondary"},
            styles={"flex": "1 1 auto", "min-width": "0"},
        )
        name = pn.pane.HTML(
            "", margin=0, visible=kind != "turn", stylesheets=[_NAME_CSS], styles={"flex": "none"}
        )
        item.extras["name"] = name
        header = pn.FlexBox(
            name,
            item.label,
            menu,
            flex_wrap="nowrap",
            align_items="center",
            gap="8px",
            margin=m(b=3),
            sizing_mode="stretch_width",
            css_classes=["fd-report-block-header"],
        )
        item.body = pn.Column(margin=0, sizing_mode="stretch_width", stylesheets=[_FIT_CONTENT])
        objects: list[Viewable] = [page_break, header, item.body]
        if kind == "node":
            item.resize = pmui.IconButton(
                icon="drag_handle",
                size="small",
                margin=0,
                sx={
                    "cursor": "ns-resize",
                    "touchAction": "none",
                    "color": "text.secondary",
                    "bgcolor": SURFACE_OVERLAY,
                    "width": "28px",
                    "height": "20px",
                    "borderRadius": "var(--fd-radius-full, 999px)",
                },
                css_classes=["fd-report-resize"],
                stylesheets=[_HANDLE_CSS],
            )
            item.resize_row = pn.FlexBox(
                item.resize,
                justify_content="center",
                align_items="center",
                margin=0,
                sizing_mode="stretch_width",
                visible=False,
                css_classes=["fd-report-resize-row"],
                stylesheets=[_RESIZE_ROW_CSS],
            )
            objects.append(item.resize_row)
            item.caption = pmui.TextInput(
                value="",
                label="Caption",
                placeholder="A line under the output",
                size="small",
                margin=(8, 0, 0, 0),
                sizing_mode="stretch_width",
                visible=False,
                css_classes=["fd-report-caption-input"],
            )
            item.caption.param.watch(
                lambda event, item=item: self._on_caption(item, event), "value"
            )
            objects.append(item.caption)
        layout.objects = objects
        return item

    def _update_item(self, item: _EditItem, index: int, block: dict, count: int):
        """Show *block* at *index* of *count* in *item*."""
        editor = self.editor
        kind = item.kind
        item.index = index
        item.ident = block[kind]
        description = f"Drag to reorder: {self._block_label(block)}"
        if item.handle.description != description:
            item.handle.description = description
        item.page_break.visible = bool(block.get("page_break"))
        menu = self._menu_items(item, index, block, count)
        if item.menu.items != menu:
            item.menu.items = menu
        item.updating = True
        try:
            if kind == "heading":
                self._heading_anchor(item, block["heading"])
                if item.heading.value != block["heading"]:
                    item.heading.value = block["heading"]
                return
            if kind == "text":
                text = block["text"]
                self._watch_text(text)
                item.text.update(text, render_report_text(editor, text, VALUE_CLASS))
                item.text.values = self._value_choices()
                self._editors.append((item.text, text))
                return
            name = item.extras["name"]
            if kind == "node":
                iid = block["node"]
                node_key = self._node_key(iid)
                classes = [
                    c for c in item.layout.css_classes if not c.startswith(_NODE_KEY_PREFIX)
                ]
                classes.append(node_key)
                if item.layout.css_classes != classes:
                    item.layout.css_classes = classes
                # The caption is edited below the output, in place of its text.
                body = self._node(iid, {k: v for k, v in block.items() if k != "caption"})
                shown = body is not None
                if body is None:
                    body = self._caption("This node is shown above already.")
                tile = next((i for i in editor._tile_items if i["instance_id"] == iid), None)
                box_kind = editor._tile_box(tile).kind if tile is not None else "chart"
                where = (
                    "also on the dashboard"
                    if iid in dashboard_nodes(editor)
                    else "only in the report"
                )
                name.object = self._name_html(self._node_title(tile) if tile is not None else iid)
                item.label.object = escape_markdown(
                    f"{KIND_LABELS.get(box_kind, 'Node')} · {where}"
                )
                caption = block.get("caption")
                item.caption.visible = bool(caption) or item.caption_open
                if item.caption.value != (caption or ""):
                    item.caption.value = caption or ""
                self._update_resize(item, tile if shown else None, block, box_kind)
                objects = [body]
            elif kind == "group":
                group = editor._groups.get(block["group"])
                name.object = self._name_html(
                    group.label if group and group.label else block["group"]
                )
                item.label.object = "Group · follows the group as nodes join or leave"
                objects = self._group(block["group"]) or [
                    self._caption(
                        "The nodes of this group are shown above already."
                        if group_members(editor, block["group"])
                        else "This group has no nodes shown on the dashboard yet."
                    )
                ]
            else:
                turn = next((t for t in editor.turns if t.id == block["turn"]), None)
                pending = turn is not None and turn.status == "pending"
                item.label.object = "Question, not run yet" if pending else "Answer"
                objects = self._turn(block["turn"]) or [
                    self._caption(
                        "This question is shown above already."
                        if turn is not None
                        else "This question is no longer here."
                    )
                ]
            if list(item.body.objects) != objects:
                item.body.objects = objects
        finally:
            item.updating = False

    def _resizable(self, tile: dict | None, block: dict, kind: str) -> bool:
        """Whether a node block's height can be set: a chart, table or data node showing its output."""
        if tile is None or "placeholder" in tile or kind not in ("chart", "table", "data"):
            return False
        iid = tile["instance_id"]
        if self.editor._node_restricted(iid):
            return False
        return self._shows_table(tile, block) or self._view_of(iid) is not None

    def _update_resize(self, item: _EditItem, tile: dict | None, block: dict, kind: str):
        resizable = self._resizable(tile, block, kind)
        item.resize_row.visible = resizable
        height = block.get("height")
        state = f"{int(height)} pixels high" if height else "default height"
        description = f"Resize {self._block_label(block)} ({state})"
        if item.resize.description != description:
            item.resize.description = description

    @staticmethod
    def _name_html(name: str) -> str:
        return f'<code class="fd-report-name">{html.escape(name)}</code>'

    def _heading_anchor(self, item: _EditItem, text: str):
        classes = [c for c in item.heading.css_classes if not c.startswith("fd-report-anchor-")]
        classes.append(self._next_anchor(text))
        if list(item.heading.css_classes) != classes:
            item.heading.css_classes = classes

    @staticmethod
    def _question_heading(question: str | None) -> str:
        return " ".join((question or "").split())

    def _block_question_shown(self, index: int, question: str) -> bool:
        """Whether the block immediately above *index* already shows *question* as a heading."""
        heading = self._question_heading(question)
        blocks = self._current_report().get("blocks") or []
        return (
            bool(heading)
            and index > 0
            and index <= len(blocks)
            and blocks[index - 1].get("heading") == heading
        )

    def _turn_is_redacted(self, turn: AssetTurn, block: dict) -> bool:
        editor = self.editor
        if block_kind(block) == "node":
            return editor._turn_redacted(turn, block["node"])
        return editor.run_redacted(turn.run)

    def _menu_items(self, item: _EditItem, index: int, block: dict, count: int) -> list[dict]:
        kind = item.kind
        items: list[dict] = []
        if kind == "node":
            if block.get("show") == "table" or self._can_show_table(block["node"]):
                if block.get("show") == "table":
                    items.append({"label": "Show as chart", "icon": "bar_chart", "action": "view"})
                else:
                    items.append(
                        {"label": "Show as table", "icon": "table_chart", "action": "table"}
                    )
            if block.get("caption"):
                items.append(
                    {"label": "Remove caption", "icon": "subtitles_off", "action": "uncaption"}
                )
            else:
                items.append({"label": "Add caption", "icon": "subtitles", "action": "caption"})
            if block.get("height"):
                items.append({"label": "Reset height", "icon": "height", "action": "reset_height"})
        if kind != "turn" and (turn := self._block_agent_turn(block)) is not None:
            items.append(
                {"label": "How was this made?", "icon": "manage_search", "action": "how_made"}
            )
            if self._question_heading(turn.question) and not self._turn_is_redacted(turn, block):
                if self._block_question_shown(index, turn.question):
                    items.append(
                        {
                            "label": "Hide the question",
                            "icon": "help_outline",
                            "action": "hide_question",
                        }
                    )
                else:
                    items.append(
                        {
                            "label": "Show the question",
                            "icon": "help_outline",
                            "action": "show_question",
                        }
                    )
        if block.get("page_break"):
            items.append(
                {"label": "Remove page break", "icon": "insert_page_break", "action": "unbreak"}
            )
        else:
            items.append(
                {"label": "Page break before", "icon": "insert_page_break", "action": "break"}
            )
        if kind == "node":
            items.append({"label": "Select on canvas", "icon": "ads_click", "action": "select"})
        if kind in ("node", "group") and self.editor.may_move():
            items.append({"label": "Move to…", "icon": "drive_file_move", "action": "move_to"})
            items.append({"label": "Copy to…", "icon": "file_copy", "action": "copy_to"})
        if index > 0:
            items.append({"label": "Move up", "icon": "arrow_upward", "action": "up"})
        if index < count - 1:
            items.append({"label": "Move down", "icon": "arrow_downward", "action": "down"})
        items.append({"label": "Remove from report", "icon": "delete", "action": "remove"})
        return with_danger_last(items)

    def _can_show_table(self, instance_id: str) -> bool:
        """Whether a node shows its view by default and has an output a table could show instead."""
        editor = self.editor
        item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
        if item is None or "placeholder" in item or editor._node_restricted(instance_id):
            return False
        spec = editor._component_specs.get(item["component_id"])
        if spec is None or not spec.outputs:
            return False
        return editor._tile_box(item).kind not in ("data", "text", "control")

    def _on_menu(self, item: _EditItem, choice: t.Any):
        action = choice.get("action") if isinstance(choice, dict) else None
        if not self._editing() or self._ask_running:
            return
        report = self._current_report()
        if item.index >= len(report["blocks"]):
            return
        index = item.index
        block = report["blocks"][index]
        if action == "remove":
            self._edit(remove_block(report, index), "Removed a block from the report")
        elif action in ("up", "down"):
            self._move(index, index - 1 if action == "up" else index + 1)
        elif action == "table":
            self._edit(update_block(report, index, show="table"), "Showed a node as a table")
        elif action == "view":
            self._edit(update_block(report, index, show=None), "Showed a node as its view")
        elif action == "caption":
            item.caption_open = True
            item.caption.visible = True
        elif action == "uncaption":
            item.caption_open = False
            self._edit(update_block(report, index, caption=None), "Removed a caption")
        elif action == "how_made":
            self._show_block_how_made(block)
        elif action == "show_question":
            turn = self._block_agent_turn(block)
            if turn is not None and not self._turn_is_redacted(turn, block):
                heading = self._question_heading(turn.question)
                if heading:
                    self._edit(
                        insert_block(report, index, {"heading": heading, "level": 2}),
                        "Showed the question",
                    )
        elif action == "hide_question":
            turn = self._block_agent_turn(block)
            if (
                turn is not None
                and turn.question
                and self._block_question_shown(index, turn.question)
            ):
                self._edit(remove_block(report, index - 1), "Hid the question")
        elif action in ("break", "unbreak"):
            self._edit(
                update_block(report, index, page_break=True if action == "break" else None),
                "Added a page break" if action == "break" else "Removed a page break",
            )
        elif action == "reset_height":
            self._resize_block(index, None)
        elif action == "select" and item.key is not None:
            self._select_on_canvas(item.key)
        elif action in ("move_to", "copy_to"):
            block = report["blocks"][index]
            nodes = (
                [block["node"]]
                if "node" in block
                else group_members(self.editor, block.get("group", ""))
            )
            self.editor.offer_move(nodes, "move" if action == "move_to" else "copy")

    def _select_on_canvas(self, instance_id: str):
        editor = self.editor
        # Selected on the canvas; when split it pans into view beside the report.
        editor._select_node(instance_id)
        if not editor._is_split:
            with param.parameterized.batch_call_watchers(editor):
                if editor.mode == "dashboard":
                    editor.mode = "wiring"
                editor.surface = "workspace"

    def _move(self, index: int, to: int):
        if not self._editing() or self._ask_running:
            return
        report = self._current_report()
        blocks = report["blocks"]
        if not (0 <= index < len(blocks) and 0 <= to < len(blocks)):
            return
        moved = move_block(report, index, to)
        if self._edit(moved, "Moved a block in the report"):
            self._drag.announce(self._move_text(moved["blocks"], to))

    def _resize_block(self, index: int, height: int | None, key: bool = False):
        """Set the height of the node block at *index*, or with None give it its default height back.

        A drag or a reset is a version of its own; a run of arrow key presses
        (*key*) is batched into one.
        """
        if not self._editing() or self._ask_running:
            return
        report = self._current_report()
        blocks = report["blocks"]
        if not 0 <= index < len(blocks) or "node" not in blocks[index]:
            return
        block = blocks[index]
        if height is not None:
            editor = self.editor
            tile = next((i for i in editor._tile_items if i["instance_id"] == block["node"]), None)
            kind = editor._tile_box(tile).kind if tile is not None else "chart"
            if not self._resizable(tile, block, kind):
                return
            height = max(MIN_BLOCK_HEIGHT, int(height))
        if block.get("height") == height:
            return
        label = "Resized a block in the report" if height else "Reset a block's height"
        if self._edit(update_block(report, index, height=height), label, coalesce=key):
            state = f"{height} pixels high" if height else "back to its default height"
            self._drag.announce(f"{self._block_label(block)} is {state}")

    def _move_text(self, blocks: list[dict], to: int) -> str:
        """Return how a move reads to a screen reader: where the block at *to* now is."""
        name = self._block_label(blocks[to])
        if to > 0:
            return f"Moved {name} below {self._block_label(blocks[to - 1])}"
        if len(blocks) > 1:
            return f"Moved {name} above {self._block_label(blocks[1])}"
        return f"Moved {name}"

    def _on_heading(self, item: _EditItem, event):
        if item.updating or not self._editing() or self._ask_running:
            return
        report = self._current_report()
        text = (event.new or "").strip()
        if item.index >= len(report["blocks"]):
            return
        if not text:
            # A heading needs words; an empty one goes back to what it said.
            item.updating = True
            try:
                item.heading.value = event.old
            finally:
                item.updating = False
            return
        if report["blocks"][item.index].get("heading") != text:
            self._edit(
                update_block(report, item.index, heading=text), "Edited a heading", coalesce=True
            )

    def _on_text(self, item: _EditItem, text: str):
        if not self._editing() or self._ask_running:
            return
        report = self._current_report()
        if item.index >= len(report["blocks"]):
            return
        if report["blocks"][item.index].get("text") != text:
            self._edit(
                update_block(report, item.index, text=text),
                "Edited text in the report",
                coalesce=True,
            )

    def _on_text_opened(self, item: _EditItem):
        """Close the other text blocks: one is edited at a time."""
        for other in self._edit_items:
            if other is not item and other.text is not None:
                other.text.close()

    def _on_caption(self, item: _EditItem, event):
        if item.updating or not self._editing() or self._ask_running:
            return
        report = self._current_report()
        if item.index >= len(report["blocks"]):
            return
        caption = (event.new or "").strip() or None
        if report["blocks"][item.index].get("caption") != caption:
            item.caption_open = caption is not None
            self._edit(
                update_block(report, item.index, caption=caption),
                "Edited a caption",
                coalesce=True,
            )

    def _value_choices(self) -> list[dict]:
        """Return the outputs a text can quote, as Insert value lists them."""
        from panel_flowdash.agent.yaml_format import node_names

        editor = self.editor
        names = node_names(editor._tile_items)
        choices = []
        for item in editor._tile_items:
            iid = item["instance_id"]
            if "placeholder" in item or editor._node_restricted(iid):
                continue
            spec = editor._component_specs.get(item["component_id"])
            if spec is None:
                continue
            title = self._node_title(item)
            for port in spec.outputs:
                choices.append(
                    {"label": f"{title}, {port.name}", "ref": f"{names[iid]}.{port.name}"}
                )
        return choices

    # The insert bar

    def _open_insert(self, index: int):
        if not self._editing() or self._ask_running:
            return
        if self._ask_state is not None and self._ask_state.status == "error":
            self._ask_state = None
        self._insert_bar.reset()
        self._sync_insert_choices()
        self._insert_index = index
        self._lay_out_blocks()

    def _close_insert(self):
        if self._insert_index is not None:
            self._insert_index = None
            self._insert_bar.reset()
            self._lay_out_blocks()

    def _clear_ask_picker(self):
        if self._ask_picker is not None:
            self._ask_picker.runner = None
            self._ask_picker = None
            self._ask_picker_model_id = None
            self._insert_bar.set_model_picker(None)

    def _sync_ask_controls(self, *_events):
        editor = self.editor
        self._insert_bar.ask_enabled = editor.ask_report is not None and not editor.read_only
        provider = editor.ask_report_models
        info = provider() if provider is not None else None
        if not info:
            self._clear_ask_picker()
            return
        models, model_id, runner, remember, actions = info
        if len(models) <= 1 or runner is None:
            self._clear_ask_picker()
            return
        actions = list(actions)
        if self._ask_picker is None:
            from panel_agents.components.model_picker import ModelPicker

            from panel_flowdash.ui.chips import MODEL_PILL_CSS

            picker = ModelPicker(
                models=models,
                value=model_id,
                runner=runner,
                remember=remember,
                actions=actions,
            )
            view = picker.__panel__()
            view.margin = 0
            view.stylesheets = [*view.stylesheets, MODEL_PILL_CSS]
            self._ask_picker = picker
            self._ask_picker_model_id = model_id
            self._insert_bar.set_model_picker(picker)
            return
        picker = self._ask_picker
        runner_changed = picker.runner is not runner
        if runner_changed:
            picker.runner = runner
        updates: dict[str, t.Any] = {}
        if picker.models != models:
            updates["models"] = models
        if model_id != self._ask_picker_model_id:
            updates["value"] = model_id
        self._ask_picker_model_id = model_id
        if picker.remember != remember:
            updates["remember"] = remember
        if picker.actions != actions:
            updates["actions"] = actions
        if updates:
            picker.param.update(**updates)
        if runner_changed and "models" not in updates:
            picker._sync_models()

    def _sync_insert_choices(self):
        from panel_flowdash.agent.yaml_format import node_names

        editor = self.editor
        report = self._current_report()
        used_nodes = {b["node"] for b in report["blocks"] if "node" in b}
        used_groups = {b["group"] for b in report["blocks"] if "group" in b}
        for group_id in used_groups:
            used_nodes.update(group_members(editor, group_id))
        shown = dashboard_nodes(editor)
        names = node_names(editor._tile_items)
        nodes = [
            {
                "id": item["instance_id"],
                "title": self._node_title(item),
                "name": names[item["instance_id"]],
                "kind": editor._tile_box(item).kind,
                "on_dashboard": item["instance_id"] in shown,
            }
            for item in editor._tile_items
            if item["instance_id"] not in used_nodes
        ]
        nodes.sort(key=lambda node: (not node["on_dashboard"], node["title"].lower()))
        groups = [
            {
                "id": group.id,
                "label": group.label or group.id,
                "size": len(group_members(editor, group.id)),
            }
            for group in editor._groups.values()
            if group.id not in used_groups
        ]
        self._insert_bar.param.update(nodes=nodes, groups=groups)

    def _insert(self, block: dict):
        index = self._insert_index
        if index is None or not self._editing() or self._ask_running:
            return
        report = self._current_report()
        self._close_insert()
        if "text" in block:
            self._open_text = index
        labels = {
            "heading": "Added a heading to the report",
            "text": "Added text to the report",
            "node": "Added a node to the report",
            "group": "Added a group to the report",
        }
        if not self._edit(insert_block(report, index, block), labels[block_kind(block)]):
            self._open_text = None

    def _ask(self, prompt: str, model_id: str | None = None):
        index = self._insert_index
        if index is None or not self._editing() or self.editor.ask_report is None:
            return
        self._insert_index = None
        self._insert_bar.reset()
        self._start_ask(prompt, index, model_id)

    def _start_ask(self, prompt: str, index: int, model_id: str | None):
        editor = self.editor
        if editor.ask_report is None:
            return
        if self._ask_state is not None and self._ask_state.status == "running":
            self._cancel_ask(relayout=False)
        state = _InlineAsk(index=index, prompt=prompt, model_id=model_id)
        self._ask_state = state
        self._ask_dashboard_id = getattr(editor.dashboard, "asset_id", None)
        self._ask_progress_text.object = escape_markdown(state.step)
        self._lay_out_blocks()

        def on_progress(text: str):
            if self._ask_state is not state or state.status != "running":
                return
            state.step = text
            self._ask_progress_text.object = escape_markdown(text)

        def on_done():
            if self._ask_state is not state:
                return
            self._ask_state = None
            self._lay_out_blocks()
            self.schedule()

        def on_cancel():
            if self._ask_state is not state:
                return
            self._ask_state = None
            self._lay_out_blocks()
            self.schedule()

        def on_error(message: str):
            if self._ask_state is not state:
                return
            state.status = "error"
            state.error = message or "The request failed."
            self._ask_error_text.object = escape_markdown(state.error)
            self._ask_retry_input.value = state.prompt
            self._ask_retry_input.param.trigger("value")
            self._lay_out_blocks()

        try:
            state.cancel = editor.ask_report(
                prompt,
                index,
                model_id=model_id,
                on_progress=on_progress,
                on_done=on_done,
                on_error=on_error,
                on_cancel=on_cancel,
            )
        except Exception as exc:
            logger.exception("Inline Ask AI in the report failed to start")
            on_error(str(exc) or "The request could not be started.")

    def _cancel_ask(self, *, relayout: bool = True):
        state = self._ask_state
        if state is None:
            return
        cancel = state.cancel if state.status == "running" else None
        self._ask_state = None
        if relayout:
            self._lay_out_blocks()
        if callable(cancel):
            try:
                cancel()
            except Exception:
                logger.exception("Could not cancel inline Ask AI request")

    def _retry_ask(self):
        state = self._ask_state
        if state is None or state.status != "error" or not self._editing():
            return
        prompt = (
            self._ask_retry_input.value_input or self._ask_retry_input.value or state.prompt
        ).strip()
        if not prompt:
            return
        self._start_ask(prompt, state.index, state.model_id)

    def _dismiss_ask(self):
        if self._ask_state is not None:
            self._ask_state = None
            self._lay_out_blocks()


__all__ = ["ReportContents", "ReportView"]
