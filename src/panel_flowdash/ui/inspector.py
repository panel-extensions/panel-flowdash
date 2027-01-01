"""The inspector, a persistent panel beside the wiring canvas bound to its selection.

With a component selected it shows a compact one-line header with status dot and
overflow menu, its settings, live input summaries, current outputs and tile
options. With a connection selected it describes the connection and edits its
transform steps (see :meth:`Inspector._edge_view`). With nothing selected it
summarizes the dashboard and lists its issues.
"""

from __future__ import annotations

import copy
import html
import re
import threading
import typing as t
import weakref
from functools import partial

import panel as pn
import param
from panel.io.state import set_curdoc
from panel.viewable import Viewer

from panel_flowdash.config_check import CheckResult
from panel_flowdash.config_choices import (
    Choices,
    columns_of,
    has_choices,
    node_choices,
    spec_fields,
)
from panel_flowdash.dataflow_engine import failure_text
from panel_flowdash.groups import component_nodes, group_id_of
from panel_flowdash.input_literals import takes_literal
from panel_flowdash.transforms import parse_transform, summarize_transform
from panel_flowdash.ui.choice_widgets import form_widgets, setting_choices, widgets_key
from panel_flowdash.ui.code_field import CodeField
from panel_flowdash.ui.column_types import column_icon_html
from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, stylesheet
from panel_flowdash.ui.config_draft import ConfigDraft
from panel_flowdash.ui.dock_handle import DockHandle
from panel_flowdash.ui.input_editor import LiteralEditor
from panel_flowdash.ui.input_rows import InputRows, IssueList
from panel_flowdash.ui.menus import menu_stylesheets, with_danger_last
from panel_flowdash.ui.node_card import (
    STATUS_TEXT,
    component_icon,
    node_status,
    port_label,
    summarize_value,
)
from panel_flowdash.ui.node_preview import (
    PREVIEW_HOOK,
    PREVIEW_KIND_KEY,
    PreviewCaller,
    call_preview_hook,
    chart_svg,
    describe_object,
    format_value,
    holoviews_pane,
    run_off_loop,
)
from panel_flowdash.ui.provenance import provenance_chip, update_provenance_chip
from panel_flowdash.ui.sidecar import (
    BOTTOM_HEIGHT,
    CANVAS_STRIP,
    FOLDED_WIDTH,
    SIDECAR_MIN_WIDTH,
    SIDECAR_WIDTH,
)
from panel_flowdash.ui.spec_field import SpecEditor
from panel_flowdash.ui.status_bar import (
    CanvasWatcher,
    canvas_issues,
    connection_title,
    select_on_canvas,
)
from panel_flowdash.ui.text import (
    escape_markdown,
    field_label,
    markdown_renderer,
    text_alert,
    text_typography,
)
from panel_flowdash.ui.tile_layout import tile_entry, update_tile
from panel_flowdash.ui.tile_options import TileOptions
from panel_flowdash.ui.tokens import m
from panel_flowdash.util import is_failure
from panel_flowdash.value_text import held_table_names, is_plain, safe_frame, safe_str

if t.TYPE_CHECKING:
    from panel.viewable import Viewable

    from panel_flowdash.component_spec import ComponentSpec

SETTINGS, SPEC, DATA, TILE, HISTORY = "Settings", "Spec", "Data", "Tile", "History"


_STATUS_COLOR = {
    "ok": "success",
    "waiting": "warning",
    "pending": "info",
    "failed": "error",
    "unavailable": "default",
    "held": "warning",
    "refused": "error",
}

_MAX_ISSUES = 20
_MAX_SUMMARY_ITEMS = 3
_MAX_CHIPS = 6
_MAX_CHIP_LEN = 24

# How many rows of a table the Data tab shows.
_DATA_ROWS = 15
_DATA_COLUMNS = 50
# A component whose preview arrives later, e.g. once its rows are fetched, bumps this parameter.
PREVIEW_REVISION = "_preview_rev"
_MAX_TEXT = 2000
# The height of a HoloViews chart drawn in the Data tab.
_CHART_HEIGHT = 260


# A component's own text preview: as tight as a caption, from the left edge of the tables.
_TEXT_SX = {"whiteSpace": "pre-wrap", "overflowWrap": "anywhere", "lineHeight": 1.45}

# Lines that make a component's text Markdown rather than a caption: a heading, a list
# item, a table row or a code fence, or bold text, a link or inline code anywhere.
_MARKDOWN_RE = re.compile(
    r"^(#{1,6}\s|\s*([-*+]|\d{1,3}\.)\s|\s*\|.*\|\s*$|\s*```)|\*\*\S|\[[^\]]+\]\([^)]+\)|`[^`\n]+`",
    re.MULTILINE,
)

_MARKDOWN = markdown_renderer().enable("table")


_OVERFLOW_SX = {
    "minWidth": 0,
    "width": "28px",
    "height": "28px",
    "p": 0,
    "color": "text.secondary",
    "flexShrink": 0,
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}

_HEADER_ICON_SX = {
    "color": "text.secondary",
    "width": "28px",
    "height": "28px",
    "p": 0,
    "flexShrink": 0,
}

_PANEL_SX = {"borderColor": "divider", "bgcolor": "background.paper"}

# In a bottom sheet on a touch screen the header's buttons are 44 px touch targets.
_SHEET_TARGET_SX = {"width": "44px", "height": "44px", "minWidth": "44px"}


_SECTION_SX = {"color": "text.secondary", "fontWeight": 500}


# The section headings of a component's settings, as small capitals.
_CAPS_SX = {
    **_SECTION_SX,
    "fontSize": "0.6875rem",
    "letterSpacing": "0.5px",
    "textTransform": "uppercase",
}

# DENSE_SX in input_rows.jsx copies the input part; change both together.
_DENSE_SX = {
    "& .MuiInputBase-input": {
        "py": "8px",
        "fontSize": "0.875rem",
        "lineHeight": "20px",
        "height": "20px",
    },
    "& .MuiSelect-select": {"minHeight": "20px"},
    "& .MuiInputLabel-root:not(.MuiInputLabel-shrink)": {
        "fontSize": "0.875rem",
        "transform": "translate(14px, 8px) scale(1)",
    },
}

_NUMBER_FIELDS = (pn.ui.IntInput, pn.ui.FloatInput)
_LINE_FIELDS = (pn.ui.TextInput, pn.ui.Select, pn.ui.AutocompleteInput, *_NUMBER_FIELDS)

_TABS_SX = {
    "& .MuiTabs-root": {
        "minHeight": "36px",
        "px": "12px",
        "borderBottom": 1,
        "borderColor": "divider",
    },
    "& .MuiTab-root": {
        "textTransform": "none",
        "minWidth": 0,
        "minHeight": "36px",
        "py": 0.5,
        # The text lines up with the content below, the indicator just outside it.
        "px": 0.5,
        "mr": 1,
        "fontSize": "0.8125rem",
    },
}


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _caption(text: str, sx: dict | None = None, **kwargs) -> pn.ui.Typography:
    style = {"color": "text.secondary"}
    if sx:
        style.update(sx)
    return text_typography(text, variant="caption", sx=style, **kwargs)


def _heading(text: str, margin=(16, 0, 4, 0), caps: bool = False) -> pn.ui.Typography:
    sx = _CAPS_SX if caps else _SECTION_SX
    return text_typography(text, variant="subtitle2", margin=margin, sx=sx)


def _avatar(icon: str) -> pn.pane.HTML:
    return AssetHTML(
        f'<div class="fd-avatar"><span aria-hidden="true">{_esc(icon)}</span></div>',
        width=36,
        height=36,
        margin=(2, 12, 0, 0),
        stylesheets=[AssetSheet("inspector-avatar")],
    )


def _status_dot_html(label: str, color: str) -> str:
    # Focusable and named, so the status is not only in a hover tooltip.
    return (
        '<div class="fd-status-wrap">'
        f'<span class="fd-status-dot fd-status-{_esc(color)}" tabindex="0" role="img" '
        f'aria-label="Status: {_esc(label)}"></span></div>'
    )


def _code_list(names: t.Sequence[str], limit: int = _MAX_SUMMARY_ITEMS) -> str:
    shown = [f"<code>{_esc(str(n))}</code>" for n in names[:limit]]
    suffix = " …" if len(names) > limit else ""
    return ", ".join(shown) + suffix


def _is_table(value: t.Any) -> bool:
    shape = getattr(value, "shape", None)
    return (
        isinstance(shape, tuple)
        and len(shape) == 2
        and hasattr(value, "columns")
        and hasattr(value, "head")
    )


def _port_heading(port, margin) -> Viewable:
    """Return the port's name as a heading, with its type id, if any, only in a tooltip."""
    label = port_label(port)
    if label == port.name:
        label = label.replace("_", " ").capitalize()
    heading = text_typography(
        label, variant="subtitle2", margin=0, sx=_SECTION_SX, css_classes=["fd-data-heading"]
    )
    if not port.type:
        return pn.Row(heading, margin=margin)
    return pn.ui.Tooltip(
        object=heading, title=f"Type: {port.type}", placement="left", margin=margin
    )


def wants_preview_hook(value: t.Any, instance: t.Any) -> bool:
    """Whether *instance* is asked for its own preview of *value*: not of a table, a failure or nothing."""
    if instance is None or not callable(getattr(instance, PREVIEW_HOOK, None)):
        return False
    return not (value is None or is_failure(value) or _is_table(value))


def hooked_preview(
    value: t.Any, instance: t.Any, port_name: str, caller: PreviewCaller = "inspector"
) -> tuple[t.Any, bool]:
    """Return the component's own preview of *port_name*, or *value* when it gives none."""
    hooked = call_preview_hook(instance, output=port_name, caller=caller)
    if hooked is None or (isinstance(hooked, str) and not hooked.strip()):
        return value, False
    return hooked, True


def value_preview(editor: t.Any, value: t.Any, hooked: bool = False) -> list[Viewable]:
    """Show a table's first rows, a short caption for an empty or failed value, or the value.

    *hooked* says *value* is a component's own preview, whose text is shown
    as a caption, or as Markdown when it has Markdown structure. A chart
    preview is drawn as the thumbnail its node card shows.
    """
    if value is None:
        return [_caption("No value yet. It appears once the component has run.", margin=0)]
    if is_failure(value):
        message = failure_text(value).strip().splitlines()
        return [
            _caption(message[0] if message else "Failed", sx={"color": "error.main"}, margin=0)
        ]
    if _is_table(value):
        return _table_preview(value)
    if isinstance(value, str):
        text = value if len(value) <= _MAX_TEXT else value[:_MAX_TEXT] + "…"
        if hooked:
            if _MARKDOWN_RE.search(text):
                return [_markdown(text)]
            return [_caption(text, sx=_TEXT_SX, margin=0, css_classes=["fd-data-text"])]
        return [
            text_typography(
                text or "Empty text",
                variant="body2",
                margin=0,
                sx={"whiteSpace": "pre-wrap", "overflowWrap": "anywhere"},
            )
        ]
    if isinstance(value, t.Mapping) and value.get(PREVIEW_KIND_KEY) == "chart":
        return _chart_preview(value)
    summary = summarize_value(value)
    if (
        getattr(editor, "value_repr", None) is None
        and (chart := holoviews_pane(value, height=_CHART_HEIGHT)) is not None
    ):
        return [_caption(summary, margin=(0, 0, 4, 0)), chart]
    if isinstance(value, (pn.viewable.Viewable, Viewer)):
        # A live object, which may be on the dashboard already, has no copy to show here.
        return [_caption(f"{summary}. This component gives no preview of it.", margin=0)]
    if getattr(editor, "value_repr", None) is None and not (
        is_plain(value) or isinstance(value, (list, tuple, set, frozenset, dict))
    ):
        # Named only: an object's own text may list secrets, e.g. a source's URI and token.
        if tables := held_table_names(value):
            summary += " · " + ", ".join(tables[:_MAX_SUMMARY_ITEMS])
            if len(tables) > _MAX_SUMMARY_ITEMS:
                summary += " …"
        return [_caption(summary, margin=0)]
    return [_caption(summary, margin=(0, 0, 4, 0)), editor._value_preview(value)]


def _markdown(text: str) -> pn.pane.HTML:
    """Render a component's Markdown with no outer margins, and its HTML shown as typed."""
    rendered = _MARKDOWN.render(text)
    return AssetHTML(
        rendered,
        margin=0,
        sizing_mode="stretch_width",
        stylesheets=[AssetSheet("inspector-markdown")],
        css_classes=["fd-data-markdown"],
    )


def _chart_preview(payload: t.Mapping) -> list[Viewable]:
    """Draw a component's chart preview as the thumbnail its node card shows, under its caption."""
    svg, caption = chart_svg(payload, width=360, height=180)
    chart = AssetHTML(
        f'<div class="fd-data-chart">{svg}</div>',
        margin=0,
        sizing_mode="stretch_width",
        stylesheets=[AssetSheet("inspector-chart"), AssetSheet("chart-preview")],
        css_classes=["fd-data-chart-pane"],
    )
    if not caption:
        return [chart]
    return [_caption(caption, margin=m(b=3), css_classes=["fd-data-summary"]), chart]


def _count(count: t.Any, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def _index_as_columns(frame: t.Any) -> t.Any:
    """Return *frame* with an index that carries data, e.g. group labels, moved into columns.

    An unnamed integer index, the default one or what is left of it after
    filtering, sorting or sampling rows, says nothing and is dropped. A level
    named like a column is suffixed, so every column keeps its own name.
    """
    index = getattr(frame, "index", None)
    if index is None or not hasattr(frame, "reset_index"):
        return frame
    names = list(index.names)
    if index.nlevels == 1 and names[0] is None and getattr(index.dtype, "kind", "") in "iu":
        return frame.reset_index(drop=True)
    taken = {str(c) for c in frame.columns}
    out = frame.reset_index(drop=True)
    for level, name in enumerate(names):
        label = (
            str(name)
            if name is not None
            else ("index" if index.nlevels == 1 else f"level {level}")
        )
        while label in taken:
            label += " (index)"
        taken.add(label)
        out.insert(level, label, index.get_level_values(level), allow_duplicates=True)
    return out


def _flat_columns(frame: t.Any) -> t.Any:
    """Return *frame* with nested column labels joined, so the table has one header row."""
    columns = frame.columns
    if getattr(columns, "nlevels", 1) == 1:
        return frame
    frame = frame.copy()
    frame.columns = [" / ".join(str(part) for part in label if str(part)) for label in columns]
    return frame


def _as_pandas(frame: t.Any) -> t.Any:
    """Return the rows of a table that is not a pandas one, e.g. a polars frame, as pandas."""
    if hasattr(frame, "iloc") or not callable(getattr(frame, "to_pandas", None)):
        return frame
    try:
        return frame.to_pandas()
    except Exception:
        return frame


def _table_preview(value: t.Any) -> list[Viewable]:
    """Return the first rows and columns of a table, under its size."""
    rows, cols = value.shape
    head = safe_frame(_as_pandas(value.head(_DATA_ROWS)))
    shown = []
    if len(head) < rows:
        shown.append(f"{len(head):,} rows")
    if cols > _DATA_COLUMNS:
        if hasattr(head, "iloc"):
            head = head.iloc[:, :_DATA_COLUMNS]
        else:
            head = head[list(head.columns)[:_DATA_COLUMNS]]
        shown.append(f"{_DATA_COLUMNS} columns")
    summary = f"{_count(rows, 'row')} \u00d7 {_count(cols, 'column')}"
    if shown == [f"{len(head):,} rows"]:
        summary += f", first {len(head):,} shown"
    elif shown:
        summary += f", first {' and '.join(shown)} shown"
    caption = _caption(summary, margin=m(b=3), css_classes=["fd-data-summary"])
    if not len(head) and not cols:
        return [caption]
    head = _index_as_columns(_flat_columns(head))
    # Positions in the rendered table, which has no index column.
    numeric = [
        i + 1
        for i, dtype in enumerate(getattr(head, "dtypes", []))
        if getattr(dtype, "kind", "") in "iuf"
    ]
    align = ""
    if numeric:
        selectors = ", ".join(
            f":host table.panel-df td:nth-child({i}), :host table.panel-df th:nth-child({i})"
            for i in numeric
        )
        align = f"{selectors} {{ text-align: right; }}\n"
    table = pn.pane.DataFrame(
        head,
        index=False,
        sizing_mode="stretch_width",
        margin=0,
        stylesheets=[stylesheet("inspector-table"), *([align] if align else [])],
        css_classes=["fd-data-table"],
    )
    objects: list[Viewable] = [caption, table]
    if not rows:
        objects.append(_caption("No rows.", margin=m(t=3)))
    return objects


def _is_raw_repr(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith("<") and stripped.endswith(">")


def _table_summary_html(
    rows: int | None, cols: t.Sequence[str], types: t.Sequence[t.Any] | None = None
) -> str:
    """Summarise a table: its size and its first columns, each after its type's icon."""
    parts: list[str] = []
    if rows is not None:
        parts.append(f"{rows:,} rows \u00d7 {len(cols)}")
    else:
        parts.append(f"{len(cols):,} {'column' if len(cols) == 1 else 'columns'}")
    if cols:
        types = list(types) if types is not None else [None] * len(cols)
        shown = [
            f"{column_icon_html(kind)}<code>{_esc(str(name))}</code>"
            for name, kind in zip(cols[:_MAX_SUMMARY_ITEMS], types, strict=False)
        ]
        parts.append(", ".join(shown) + (" …" if len(cols) > _MAX_SUMMARY_ITEMS else ""))
    body = " · ".join(parts)
    return (
        '<div class="fd-inp-data">'
        '<span class="fd-mi" aria-hidden="true">table_chart</span>'
        f'<span class="fd-inp-text">{body}</span></div>'
    )


def _chips_summary_html(items: t.Sequence[t.Any]) -> str:
    if not items:
        return (
            '<div class="fd-inp-data">'
            '<span class="fd-mi" aria-hidden="true">checklist</span>'
            '<span class="fd-inp-text">Empty</span></div>'
        )
    formatted = [format_value(item, _MAX_CHIP_LEN) for item in items[:_MAX_CHIPS]]
    chips = "".join(
        f'<span class="fd-inp-chip" title="{_esc(text)}">{_esc(text)}</span>' for text in formatted
    )
    if len(items) > _MAX_CHIPS:
        chips += f'<span class="fd-inp-chip">+{len(items) - _MAX_CHIPS}</span>'
    return (
        '<div class="fd-inp-data">'
        '<span class="fd-mi" aria-hidden="true">checklist</span>'
        f'<span class="fd-inp-chips">{chips}</span></div>'
    )


def summarize_input_html(value: t.Any, port_type: str | None = None) -> str:
    """Return a one-line escaped HTML summary of an input value: its shape, columns or items.

    It only reads what the value already holds (a frame's shape, the columns
    its port type lists, a source's table names) and never calls a node's
    preview hook, so showing a node's inputs does not run queries.
    """
    if value is None:
        return '<div class="fd-inp-data"><span class="fd-inp-text">No value yet</span></div>'
    if is_failure(value):
        return (
            '<div class="fd-inp-data fd-inp-err">'
            '<span class="fd-mi" aria-hidden="true">error</span>'
            '<span class="fd-inp-text">Failed</span></div>'
        )
    if _is_table(value):
        cols = [safe_str(c) for c in value.columns]
        dtypes = getattr(value, "dtypes", None)
        types = list(dtypes) if dtypes is not None else None
        return _table_summary_html(int(value.shape[0]), cols, types)

    try:
        cols_info = columns_of(value, port_type)
    except Exception:
        cols_info = None
    if cols_info:
        cols = [name for name, _ in cols_info]
        types = [kind for _, kind in cols_info]
        shape = getattr(value, "shape", None)
        rows = (
            int(shape[0])
            if isinstance(shape, tuple) and len(shape) == 2 and isinstance(shape[0], int)
            else None
        )
        return _table_summary_html(rows, cols, types)

    tables = held_table_names(value)
    if tables:
        kind = _esc(type(value).__name__)
        return (
            '<div class="fd-inp-data">'
            '<span class="fd-mi" aria-hidden="true">storage</span>'
            f'<span class="fd-inp-text">{kind} · {_code_list(tables)}</span></div>'
        )

    if isinstance(value, (list, tuple, set, frozenset)):
        seq = list(value)
        if not seq or all(
            len(format_value(x, _MAX_CHIP_LEN)) <= _MAX_CHIP_LEN for x in seq[:_MAX_CHIPS]
        ):
            return _chips_summary_html(seq)

    if isinstance(value, dict):
        count = len(value)
        label = f"{count:,} {'entry' if count == 1 else 'entries'}"
        keys = _code_list([safe_str(k) for k in list(value)[:_MAX_SUMMARY_ITEMS]]) if count else ""
        body = f"{label} · {keys}" if keys else label
        return (
            '<div class="fd-inp-data">'
            '<span class="fd-mi" aria-hidden="true">data_object</span>'
            f'<span class="fd-inp-text">{body}</span></div>'
        )

    described = describe_object(value)
    if described is not None:
        return f'<div class="fd-inp-data"><span class="fd-inp-text">{_esc(described)}</span></div>'

    text = summarize_value(value)
    if _is_raw_repr(text):
        text = type(value).__name__
    return (
        '<div class="fd-inp-data">'
        f'<span class="fd-inp-text" title="{_esc(text)}">{_esc(text)}</span></div>'
    )


def _literal_caption(is_set: bool, required: bool) -> str:
    if is_set:
        return "Set here; a connection would replace it."
    if required:
        return "Required: set a value or connect it."
    return "Not connected; set a value or connect it."


def _dense(widget: Viewable, stretch: bool = True) -> None:
    """Make a form field about 36px high and, with *stretch*, as wide as the panel."""
    if isinstance(widget, pn.widgets.CompositeWidget):
        # e.g. a number format's preset and custom fields.
        for part in widget._composite.select(pn.widgets.Widget):
            if part is not widget and isinstance(part, _LINE_FIELDS):
                _dense(part, stretch=False)
    params: dict[str, t.Any] = {"width": None, "sizing_mode": "stretch_width"} if stretch else {}
    size = widget.param["size"] if "size" in widget.param else None
    if isinstance(size, param.Selector) and "small" in (size.objects or []):
        params["size"] = "small"
    if "sx" in widget.param:
        params["sx"] = {**(widget.sx or {}), **_DENSE_SX}
    widget.param.update(**params)


def _pair_fields(layout: pn.Column) -> None:
    """Put a number field on one row with the one-line field before it, e.g. Table and Limit."""
    objects, pairs = list(layout.objects), []
    i = 0
    while i < len(objects):
        first = objects[i]
        second = objects[i + 1] if i + 1 < len(objects) else None
        if isinstance(first, _LINE_FIELDS) and isinstance(second, _NUMBER_FIELDS):
            first.margin, second.margin = (6, 4, 6, 0), (6, 0, 6, 4)
            pairs.append(
                pn.Row(
                    first,
                    second,
                    margin=0,
                    sizing_mode="stretch_width",
                    css_classes=["fd-field-pair"],
                )
            )
            i += 2
        else:
            pairs.append(first)
            i += 1
    if len(pairs) != len(objects):
        layout[:] = pairs


class InspectorHeader:
    """The node header and tab strip stay mounted as the selection changes."""

    def __init__(self, inspector: Inspector, tabs: pn.ui.Tabs | None):
        self.inspector = inspector
        self.sheet = inspector.sheet
        self.tabs = tabs
        self._bottom = None
        self.icon = AssetHTML(
            "",
            width=22,
            height=22,
            margin=0,
            align="center",
            stylesheets=[AssetSheet("inspector-header")],
            styles={"flex": "0 0 auto"},
        )
        self.title = text_typography(
            "",
            variant="subtitle2",
            margin=0,
            sx={
                "fontFamily": '"Roboto Mono", ui-monospace, monospace',
                "fontSize": "var(--fd-text-md, 0.8125rem)",
                "fontWeight": 500,
                "lineHeight": "18px",
                "overflow": "hidden",
                "textOverflow": "ellipsis",
                "whiteSpace": "nowrap",
                "& > p": {"marginBlock": "0 !important"},
            },
            styles={"min-width": "0", "flex-shrink": "1"},
            css_classes=["fd-inspector-title"],
        )
        self.subtitle = text_typography(
            "",
            variant="caption",
            margin=0,
            sx={
                "color": "text.secondary",
                "fontSize": "0.75rem",
                "lineHeight": "16px",
                "overflow": "hidden",
                "textOverflow": "ellipsis",
                "whiteSpace": "nowrap",
                "& > p": {"marginBlock": "0 !important"},
            },
            css_classes=["fd-inspector-subtitle"],
        )
        self.info = pn.ui.IconButton(
            icon="info_outline",
            icon_size="15px",
            size="small",
            width=16,
            height=16,
            margin=0,
            sx={"p": 0, "color": "text.disabled", "cursor": "default"},
            css_classes=["fd-inspector-info"],
            # The tooltip renders inside the 16px button, which would wrap it.
            stylesheets=[stylesheet("inspector-tooltip")],
        )
        self.subheading = pn.ui.FlexBox(
            self.subtitle,
            self.info,
            align_items="center",
            flex_wrap="nowrap",
            gap="4px",
            margin=0,
            sizing_mode="fixed",
            styles={"min-width": "0"},
        )
        self.heading = pn.ui.FlexBox(
            self.title,
            self.subheading,
            flex_direction="column",
            flex_wrap="nowrap",
            margin=0,
            align="center",
            sizing_mode="stretch_width",
            css_classes=["fd-inspector-heading"],
        )
        self.status_dot_pane = AssetHTML(
            _status_dot_html(STATUS_TEXT["ok"], "success"),
            width=18,
            height=18,
            margin=0,
            stylesheets=[AssetSheet("inspector-header")],
        )
        self.status_dot = pn.ui.Tooltip(
            object=self.status_dot_pane,
            title="Up to date",
            arrow=True,
            margin=0,
            align="center",
            css_classes=["fd-inspector-status"],
        )
        row_items = [self.icon, self.heading]
        if tabs is not None:
            self.field = pn.ui.TextInput(
                placeholder="Add a description...",
                variant="standard",
                size="small",
                sizing_mode="stretch_width",
                margin=0,
                sx={
                    "& .MuiInputBase-input": {
                        "textOverflow": "ellipsis",
                        "fontSize": "var(--fd-text-sm, 0.75rem)",
                        "lineHeight": "18px",
                        "py": "2px",
                        "color": "text.secondary",
                    },
                    "& .MuiInput-underline:before": {
                        "borderBottomColor": "transparent",
                    },
                    "& .MuiInput-underline:hover:not(.Mui-disabled):before": {
                        "borderBottomColor": "divider",
                    },
                },
                css_classes=["fd-inspector-description"],
            )
            self.provenance = pn.ui.Row(
                margin=0, align="center", visible=False, css_classes=["fd-inspector-provenance"]
            )
            # Keep Tabs mounted so moving the tab strip preserves the form and code draft.
            self.tab_menu = pn.ui.TabMenu(
                items=list(inspector._tab_labels),
                active=tabs.active,
                variant="scrollable",
                sizing_mode="stretch_width",
                align="center",
                margin=0,
                min_width=148,
                sx={
                    "minHeight": "36px",
                    "& .MuiTab-root": _TABS_SX["& .MuiTab-root"],
                    "& .MuiTabs-scrollButtons": {"width": "24px"},
                },
            )
            tabs.param.watch(self._sync_tab_menu, ["objects", "active"])
            self.tab_menu.param.watch(self._select_tab, "active")
            self.summary = pn.ui.Tooltip(
                object=self.field,
                title=self.field.param.value,
                visible=self.field.param.visible,
                sizing_mode="stretch_width",
                margin=0,
                align="center",
                css_classes=["fd-inspector-summary"],
            )
            row_items.extend([self.summary, self.provenance, self.tab_menu])
        self.status_line = AssetHTML(
            "",
            visible=False,
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[AssetSheet("inspector-header")],
            css_classes=["fd-inspector-status-text"],
        )
        row_items.extend([self.status_line, self.status_dot])
        # IconButton renders its initial icon, so keep one button for each action.
        self.edit_buttons = {}
        if tabs is not None:
            self.edit_buttons = {
                "spec": self._edit_button("edit", "Edit spec", "fd-edit-spec"),
                "definition": self._edit_button("code", "Show definition", "fd-edit-definition"),
            }
            row_items.extend(self.edit_buttons.values())
        self.menu = pn.ui.MenuButton(
            label="",
            icon="more_vert",
            icon_size="18px",
            description="More actions",
            size="small",
            variant="text",
            color="default",
            margin=0,
            align="center",
            sx={**_OVERFLOW_SX, **_SHEET_TARGET_SX} if inspector.sheet else _OVERFLOW_SX,
            stylesheets=menu_stylesheets(danger_last=True),
            css_classes=["fd-inspector-menu"],
        )

        self.menu.on_click(self._choose)
        row_items.extend([self.menu, *inspector._node_dock_buttons])
        close_btn = pn.ui.IconButton(
            icon="close",
            icon_size="18px",
            description="Hide inspector",
            size="small",
            margin=0,
            align="center",
            sx={**_HEADER_ICON_SX, **_SHEET_TARGET_SX} if inspector.sheet else _HEADER_ICON_SX,
            css_classes=["fd-inspector-close", "fd-passive"],
            stylesheets=[stylesheet("bar-actions")],
        )
        close_btn.on_click(lambda _event: inspector.fold(True))
        row_items.append(close_btn)
        self.row = pn.ui.Row(
            *row_items,
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[stylesheet("inspector-bar")],
        )

    def _sync_tab_menu(self, *_events):
        if not self.inspector.bottom:
            return
        # TabMenu derives the bounds of active from items.
        if self.tab_menu.items != self.inspector._tab_labels:
            self.tab_menu.items = list(self.inspector._tab_labels)
        if self.tab_menu.active != self.tabs.active:
            self.tab_menu.active = self.tabs.active

    def _select_tab(self, event):
        if self.inspector.bottom and event.new is not None and event.new != self.tabs.active:
            self.tabs.active = event.new

    def _choose(self, item):
        if not isinstance(item, dict):
            return
        if item.get("action") == "description":
            if self.tabs is not None:
                self.field.focus()
        else:
            self.inspector._on_node_menu(self.instance_id, item)

    def _edit_button(self, icon, label, css_class):
        button = pn.ui.IconButton(
            icon=icon,
            icon_size="18px",
            description=label,
            size="small",
            margin=0,
            align="center",
            sx={**_HEADER_ICON_SX, **_SHEET_TARGET_SX}
            if self.inspector.sheet
            else _HEADER_ICON_SX,
            css_classes=[css_class, "fd-inspector-edit", "fd-passive"],
            visible=False,
            stylesheets=[stylesheet("bar-actions")],
        )
        button.on_click(lambda _event: self.inspector.editor.edit_spec(self.instance_id))
        return button

    def update(self, instance_id, icon, title, menu_items, *, spec=None, offered=None):
        self.instance_id = instance_id
        self.menu_items = menu_items
        self.icon.object = (
            f'<div class="fd-insp-icon"><span aria-hidden="true">{_esc(icon)}</span></div>'
        )
        self.title.object = escape_markdown(title)
        subtitle = spec.title if spec else None
        description = spec.description if spec else None
        self.subtitle.param.update(object=escape_markdown(subtitle), visible=bool(subtitle))
        self.info.param.update(description=description or "", visible=bool(description))
        self.subheading.visible = bool(subtitle or description)
        for action, button in self.edit_buttons.items():
            if button.visible != (action == offered):
                button.visible = action == offered
        inspector = self.inspector
        watcher = inspector.param.watch(self.layout, "dock")
        inspector._releases.append(partial(inspector.param.unwatch, watcher))
        if spec is not None:
            self._watch_metadata()
        self.layout()

    def _watch_metadata(self):
        inspector = self.inspector
        editor = inspector.editor
        field = self.field
        instance_id = self.instance_id
        self._label = None
        self._syncing = False
        self._sync_metadata()
        for owner, name, callback in (
            (field, "value", self._on_description),
            (field, "value", self.layout),
            (editor, "edited", self._sync_metadata),
        ):
            watcher = owner.param.watch(callback, name)
            inspector._releases.append(partial(owner.param.unwatch, watcher))

        def refreshed(only):
            if only is None or instance_id in only:
                self._sync_metadata()

        editor._provenance_listeners.append(refreshed)
        inspector._releases.append(partial(editor._provenance_listeners.remove, refreshed))

    def _on_description(self, event):
        editor = self.inspector.editor
        if self._syncing or editor.read_only:
            return
        try:
            editor.set_node_description(self.instance_id, event.new)
        except (KeyError, PermissionError):
            return
        self._sync_description()

    def _sync_description(self):
        editor = self.inspector.editor
        latest = editor.node_description(self.instance_id)
        self._syncing = True
        try:
            self.field.param.update(
                value=latest,
                disabled=editor.read_only,
                visible=not editor.read_only or bool(latest),
            )
        finally:
            self._syncing = False

    def _sync_metadata(self, *_events):
        self._sync_description()
        editor = self.inspector.editor
        found = editor.node_provenance(self.instance_id)
        kept = self._label is not None and not self._label.warning
        if found is None and kept and editor._keeps_provenance(self.instance_id):
            return
        label = None if found is None else found[0]
        if self.provenance.visible != (label is not None):
            self.provenance.visible = label is not None
        if label == self._label:
            return
        self._label = label
        if label is not None and len(self.provenance):
            update_provenance_chip(self.provenance[0], label)
        elif label is not None:
            self.provenance[:] = [provenance_chip(label)]

    def layout(self, *_events):
        bottom = self.inspector.bottom and self.tabs is not None
        if bottom != self._bottom:
            self._layout_dock(bottom)
            self._bottom = bottom
        items = list(self.menu_items)
        if self.tabs is not None:
            classes = ["fd-inspector-summary"] + ([] if self.field.value else ["fd-empty"])
            if self.summary.css_classes != classes:
                self.summary.css_classes = classes
            if bottom and not self.inspector.editor.read_only:
                label = "Edit description" if self.field.value else "Add a description"
                items.insert(0, {"label": label, "icon": "notes", "action": "description"})
        items = with_danger_last(items)
        if self.menu.items != items:
            self.menu.items = items

    def _layout_dock(self, bottom):
        self.row.sx = {
            "alignItems": "center",
            "flexWrap": "nowrap" if bottom else "wrap",
            "minHeight": "40px" if bottom else "54px",
            "pl": 1 if bottom else 2,
            "pr": 1,
            "columnGap": "4px",
            "borderBottom": int(bottom),
            "borderColor": "divider",
        }
        mode = "fd-inline" if bottom else "fd-stacked"
        self.row.css_classes = ["fd-inspector-header", mode]
        self.status_line.css_classes = ["fd-inspector-status-text", mode]
        if self.tabs is None:
            return
        self.heading.param.update(
            flex_direction="row" if bottom else "column",
            align_items="center" if bottom else "stretch",
            gap="6px" if bottom else "0px",
        )
        self._sync_tab_menu()
        self.tab_menu.visible = bottom
        self.tabs.sx = {"& > .MuiTabs-root": {"display": "none"}} if bottom else _TABS_SX


class Inspector(Viewer):
    """The selected node's editor, docked beside or below the workspace.

    On phones the same tabs are shown in a sheet. The editor's
    :class:`~panel_flowdash.ui.sidecar.SidecarFold` decides when to fold it.
    """

    collapsed = param.Boolean(default=False, doc="Whether the panel is folded to a narrow strip.")

    dock = param.Selector(
        default="sidecar", objects=["sidecar", "bottom"], doc="The preferred desktop dock."
    )

    height = param.Integer(
        default=BOTTOM_HEIGHT,
        bounds=(SIDECAR_MIN_WIDTH, None),
        doc="The height of the bottom panel, set by dragging its top edge.",
    )

    width = param.Integer(
        default=SIDECAR_WIDTH,
        bounds=(SIDECAR_MIN_WIDTH, None),
        doc="The width of the open panel, set by dragging its left edge.",
    )

    editor = param.Parameter(doc="The FlowDash editor whose canvas selection is inspected.")

    visible = param.Boolean(default=True, doc="Whether the panel is shown.")

    editing_spec = param.Boolean(
        default=False, doc="Whether a component's Spec tab is shown, which wants more room."
    )

    sheet = param.Boolean(
        default=False,
        doc="""
        Whether the panel fills a bottom sheet, as on a phone, rather than a
        column beside the canvas. Folding it then closes the sheet.""",
    )

    def __init__(self, **params):
        super().__init__(**params)
        self._flow = self.editor._flow
        # Watchers following the shown component, released when it is replaced.
        self._releases: list[t.Callable[[], None]] = []
        self._shown: tuple[str, str] | None = None
        self._summary: tuple[tuple, list[Viewable]] | None = None
        self._header: InspectorHeader | None = None
        self._status_info: tuple[str, str] = ("Up to date", "success")
        self._node_status: tuple[str, str] | None = None
        self._config_status: tuple[str, str] | None = None
        self._last_check_status: tuple[str, str] | None = None
        self._code_fields: list[CodeField] = []
        self._spec_fields: list[SpecEditor] = []
        self._has_inline_close = False
        self._no_settings = False
        self._data_column: pn.ui.Column | None = None
        self._data_view: tuple[str, ComponentSpec] | None = None
        self._node_tabs: pn.ui.Tabs | None = None
        self._doc = None
        self._data_generation = 0
        self._data_pending = False
        self._data_lock = threading.Lock()
        self._inputs: InputRows | None = None
        # The shown fields of the inputs without a connection, and the edge and
        # source component of each connected input.
        self._literal_editors: dict[str, LiteralEditor] = {}
        self._input_targets: dict[str, tuple[str, str]] = {}
        # The shown Tile tab's options.
        self.tile_options: TileOptions | None = None
        # The tab last chosen for each kind of component, by its role.
        self._tab_memory: dict[str, str] = {}
        # A tab asked for a component about to be shown: (instance id, tab label).
        self._pending_tab: tuple[str, str] | None = None
        # The labels of the shown component's tabs, and the later turn its History shows.
        self._tab_labels: list[str] = []
        self._history_column: pn.ui.Column | None = None
        self._history_turn: str | None = None
        self._history_release: t.Callable[[], None] | None = None
        self._spec_column: pn.ui.Column | None = None
        self._opening = False
        self._refresh_inputs: t.Callable[[], None] = lambda: None
        self._filling_inputs = False
        # The latest config check started per node, see ConfigDraft.
        self._check_runs: dict[str, int] = {}
        self._check_results: dict[str, tuple[dict, tuple, CheckResult]] = {}
        self._draft: ConfigDraft | None = None
        # The choices last offered per node, so a form shown again starts with them.
        self._choices: dict[str, dict[str, Choices]] = {}
        self._choice_holder: pn.Column | None = None
        # The form whose choices are being asked for, and whether to ask again after.
        self._choices_busy: pn.Column | None = None
        self._choices_again = False
        self._form_key: tuple = ()

        # IconButton keeps its initial icon on mount. Switch between fixed icons
        # without remounting the inspector or its tabs.
        self._collapse_buttons = {
            position: pn.ui.IconButton(
                icon=icon,
                description="Hide inspector",
                size="small",
                icon_size="18px",
                margin=0,
                align="center",
                sx=_SHEET_TARGET_SX if position == "sheet" else _HEADER_ICON_SX,
            )
            for position, icon in (
                ("sidecar", "keyboard_double_arrow_right"),
                ("bottom", "expand_more"),
                ("sheet", "close"),
            )
        }
        self._expand_buttons = {
            position: pn.ui.IconButton(
                icon=icon,
                description="Show inspector",
                size="small",
                margin=(8, 4),
                stylesheets=[stylesheet("inspector-badge")],
            )
            for position, icon in (
                ("sidecar", "keyboard_double_arrow_left"),
                ("bottom", "expand_less"),
            )
        }
        for button in self._collapse_buttons.values():
            button.on_click(lambda _event: self.fold(True))
        for button in self._expand_buttons.values():
            button.on_click(lambda _event: self.fold(False))
        # Beside the canvas the column fills the panel's height: a component's
        # header and tabs stay put while its tab scrolls, and any other view scrolls
        # here. In the sheet it follows its contents' height instead, so what follows
        # the tabs moves down as a form grows.
        self._body = pn.ui.Column(
            sizing_mode="stretch_both", scroll="y-auto", margin=(0, 16, 16, 16)
        )
        self._node_dock_buttons = self._dock_buttons()
        self._actions = pn.ui.Row(
            pn.ui.HSpacer(),
            *self._dock_buttons(),
            *self._collapse_buttons.values(),
            sizing_mode="stretch_width",
            margin=(4, 4, 0, 0),
        )
        self._panel = pn.ui.Column(
            self._actions,
            self._body,
            *self._expand_buttons.values(),
            sizing_mode="stretch_both",
            margin=0,
            styles={"overflow": "auto", "min-width": "0", "min-height": "0"},
            sx=_PANEL_SX,
        )
        self.handle = DockHandle(
            orientation="vertical",
            min_size=SIDECAR_MIN_WIDTH,
            reserve=CANVAS_STRIP,
            label="Resize the side panel",
            sizing_mode="stretch_height",
            margin=0,
        )
        self.bottom_handle = DockHandle(
            min_size=SIDECAR_MIN_WIDTH,
            reserve=CANVAS_STRIP,
            label="Resize the bottom panel",
            sizing_mode="stretch_width",
            margin=0,
        )
        self.handle.param.watch(self._on_resized, "size")
        self.bottom_handle.param.watch(self._on_resized, "size")
        self._frame = pn.Row(
            self.handle,
            self.bottom_handle,
            self._panel,
            margin=0,
            sizing_mode="stretch_both",
            visible=self.param.visible,
            css_classes=["fd-sidecar"],
        )
        self._sync_collapsed()
        self._flow.param.watch(self._on_selection, "selection")
        self._watcher = CanvasWatcher(self._flow, self._on_canvas_changed)

    # ------------------------------------------------------------------
    # What is shown
    # ------------------------------------------------------------------

    def _selected(self) -> tuple[str, t.Any] | None:
        selection = self._flow.selection or {}
        nodes, edges = selection.get("nodes") or [], selection.get("edges") or []
        components = tuple(n for n in nodes if group_id_of(n) is None)
        if len(nodes) == 1 and not edges and (group_id := group_id_of(nodes[0])):
            return ("group", group_id)
        if len(components) > 1 and not edges:
            return ("nodes", components)
        if len(nodes) == 1 and not edges:
            return ("node", nodes[0])
        if len(edges) == 1 and not nodes:
            return ("edge", edges[0])
        return None

    def _on_selection(self, _event):
        if self.visible:
            self.refresh()
        self._sync_badge()

    def fold(self, folded: bool):
        """Fold the panel to its strip or open it, as the person chose."""
        sidecar = getattr(self.editor, "_sidecar", None)
        if sidecar is None:
            self.collapsed = folded
        else:
            sidecar.user_toggle(not folded)

    @property
    def bottom(self) -> bool:
        return self.dock == "bottom" and not self.sheet

    def _dock_buttons(self):
        buttons = []
        for position, icon, description in (
            ("sidecar", "horizontal_split", "Dock at bottom"),
            ("bottom", "view_sidebar", "Dock on right"),
        ):
            button = pn.ui.IconButton(
                icon=icon,
                description=description,
                visible=(self.param.dock.rx() == position) & self.param.sheet.rx.not_(),
                icon_size="18px",
                size="small",
                margin=0,
                align="center",
                sx=_HEADER_ICON_SX,
                css_classes=["fd-inspector-dock", "fd-passive"],
                stylesheets=[stylesheet("bar-actions")],
            )
            button.on_click(lambda _event: self.toggle_dock())
            buttons.append(button)
        return buttons

    @pn.io.hold()
    def toggle_dock(self):
        """Move all tabs together without changing the selection."""
        self.dock = "sidecar" if self.bottom else "bottom"
        self.fold(False)

    def _on_resized(self, event):
        if event.new:
            size = max(SIDECAR_MIN_WIDTH, event.new)
            if event.obj is self.handle:
                self.width = size
            else:
                self.height = size

    @property
    def current_width(self) -> int:
        """The width the panel takes beside the canvas: open, folded or 0 when hidden."""
        if not self.visible or self.bottom or self.sheet:
            return 0
        return FOLDED_WIDTH if self.collapsed else self.width

    def open_tab(self, instance_id: str, tab: str, turn_id: str | None = None):
        """Show *tab* of the component *instance_id*, now if it is shown or else once selected.

        *turn_id* names the later turn the History tab shows, None for the request that made it.
        """
        if tab == HISTORY:
            self._history_turn = turn_id
        elif tab == SPEC and (item := self._item(instance_id)) is not None:
            # Editing a spec in the sidecar, the next node selected shows its spec too.
            self._tab_memory[self.editor._node_role(item["component_id"])] = SPEC
        if self._shown == ("node", instance_id) and self._node_tabs is not None:
            if tab in self._tab_labels:
                index = self._tab_labels.index(tab)
                if self._node_tabs.active == index and tab == HISTORY:
                    self._fill_history()
                # Asked for, not chosen, so the tab kept for the component's kind stays.
                self._opening = True
                try:
                    self._node_tabs.active = index
                finally:
                    self._opening = False
            return
        self._pending_tab = (instance_id, tab)

    @param.depends("visible", watch=True)
    def _sync_visible(self):
        # Hidden, it holds nothing, so it neither follows the canvas nor
        # duplicates text that is on screen elsewhere.
        if self.visible:
            self.refresh(force=True)
        else:
            self._release()
            self.editing_spec = False
            self._shown = self._summary = None
            self._body[:] = []

    def _on_canvas_changed(self):
        # A component's view follows its own state, so a form being typed
        # into is not rebuilt.
        if not self.visible:
            return
        if self._shown is None or self._shown != self._selected() or not self._exists():
            self.refresh(force=True)
        else:
            if self._inputs is not None:
                self._refresh_inputs()
            if self._draft is not None:
                self._draft.rewired()

    def _exists(self) -> bool:
        kind, item_id = self._shown or ("", "")
        placed = {item["instance_id"] for item in self.editor._tile_items}
        if kind == "node":
            return item_id in placed
        if kind == "nodes":
            return all(i in placed for i in item_id)
        if kind == "group":
            return item_id in self.editor._groups
        return item_id in self.editor._edge_id_map

    @pn.io.hold()
    def refresh(self, force: bool = False):
        """Show the selected component or connection, or the dashboard summary."""
        selected = self._selected()
        if selected == self._shown and not force and selected is not None:
            return
        header = self._header
        self._release()
        self._shown = selected
        if selected is not None:
            self._shown = selected if self._exists() else None
        if self._shown is not None:
            self._summary = None
        inline_close = self._shown is not None and self._shown[0] == "node"
        self._has_inline_close = inline_close
        self._body.margin = 0 if inline_close else (0, 16, 16, 16)
        self._sync_collapsed()
        if self._shown is None:
            objects = self._summary_view()
        elif self._shown[0] == "node":
            objects = self._node_view(self._shown[1], header)
        elif self._shown[0] == "nodes":
            objects = self._selection_view(self._shown[1])
        elif self._shown[0] == "group":
            objects = self._group_view(self._shown[1])
        else:
            objects = self._edge_view(self._shown[1])
        self.editing_spec = self._spec_tab_active()
        self.sync_spec_tab()
        if list(self._body) != objects:
            self._body[:] = objects
        self.editor._dashboard_bar.sync_save_button()

    def refresh_node(self):
        """Rebuild a node's view if it is shown, e.g. once its spec moves to or from the code panel."""
        if self.visible and (self._shown or ("",))[0] == "node":
            self.refresh(force=True)

    def refresh_history(self):
        """Offer and fill the shown component's History tab with the editor's current rights.

        Only the tab changes, so the Settings form and an edit it is checking are kept.
        """
        self._release_history()
        tabs = self._node_tabs
        if not self.visible or tabs is None or (self._shown or ("",))[0] != "node":
            return
        has = HISTORY in self._tab_labels
        if self.editor.made_by_agent(self._shown[1]) == has:
            if has and self._tab_labels[tabs.active] == HISTORY:
                self._fill_history()
            elif self._history_column is not None:
                self._history_column[:] = []
            return
        if has:
            index = self._tab_labels.index(HISTORY)
            if tabs.active == index:
                self._opening = True
                try:
                    tabs.active = self._tab_labels.index(SETTINGS)
                finally:
                    self._opening = False
            del self._tab_labels[index]
            tabs.pop(index)
            self._history_column = None
        else:
            self._tab_labels.append(HISTORY)
            tabs.append((HISTORY, self._tab_page()))

    def refresh_summary(self):
        """Update the dashboard summary if it is shown, e.g. after the issues changed."""
        if self.visible and self._shown is None:
            self.refresh(force=True)

    def _release(self):
        for release in self._releases:
            release()
        self._releases = []
        self._draft = None
        self._choice_holder = None
        self._header = None
        self._node_status = self._config_status = None
        self._last_check_status = None
        self._code_fields = []
        self._spec_fields = []
        self._data_column = None
        self._data_view = None
        self._node_tabs = None
        self._tab_labels = []
        self._release_history()
        self._history_column = None
        self._release_spec_tab()
        if self.tile_options is not None:
            self.tile_options.release()
            self.tile_options = None
        self._data_generation += 1
        self._data_pending = False
        self._inputs = None
        self._literal_editors = {}
        self._input_targets = {}

    # ------------------------------------------------------------------
    # Dashboard summary, shown without a selection
    # ------------------------------------------------------------------

    def _summary_view(self) -> list[Viewable]:
        editor = self.editor
        dashboard = editor.dashboard
        nodes, edges = len(component_nodes(editor._flow.nodes)), len(editor._flow.edges)
        title = dashboard.title if dashboard is not None else "Untitled dashboard"
        issues = canvas_issues(editor)
        layout_panel = getattr(editor, "_layout_panel", None)
        off_grid = None
        if layout_panel is not None and not self.sheet and editor.editable:
            layout_panel.refresh()
            off_grid = layout_panel.off_grid_section
        # Mode switches can change the off-grid rows without changing the summary.
        key = (title, nodes, edges, issues, off_grid)
        if self._summary is not None and self._summary[0] == key:
            return self._summary[1]
        objects: list[Viewable] = [
            text_typography(title, variant="h6", margin=(0, 0, 4, 0)),
            _caption(
                f"{nodes} component{'' if nodes == 1 else 's'}, "
                f"{edges} connection{'' if edges == 1 else 's'}"
            ),
            self._issue_list(issues),
        ]
        if off_grid is not None:
            objects.append(off_grid)
        objects.append(
            _caption(
                "Select a component or a tile to see its settings and data.",
                margin=(16, 0, 0, 0),
            )
        )
        self._summary = (key, objects)
        return objects

    def _issue_list(self, issues) -> IssueList:
        shown = issues[:_MAX_ISSUES]
        payload = []
        for issue in shown:
            severity = "error" if issue.status == "failed" else "warning"
            if issue.status == "unavailable":
                severity = "info"
            payload.append(
                {
                    "label": f"{issue.title}: {issue.detail}",
                    "severity": severity,
                    "target": issue.instance_id is not None or issue.edge_id is not None,
                }
            )
        view = IssueList(issues=payload, more=len(issues) - len(shown))
        flow = self._flow

        def select(index):
            issue = shown[index]
            select_on_canvas(flow, node_id=issue.instance_id, edge_id=issue.edge_id)

        view.on_select(select)
        return view

    # ------------------------------------------------------------------
    # A selected component
    # ------------------------------------------------------------------

    def _item(self, instance_id: str) -> dict | None:
        return next((i for i in self.editor._tile_items if i["instance_id"] == instance_id), None)

    def _set_status(self, status: str, detail: str):
        self._node_status = (status, detail)
        self._show_status()

    def _set_config_status(self, draft: ConfigDraft, result: CheckResult, pending: dict):
        """Show in the status that the config check refused the config or held an edit back.

        The outputs are still up to date with the config applied last, but a
        status saying so beside a refused edit reads as if the edit went
        through. A check that finishes after another node was selected is
        ignored, since the header now shows that node.
        """
        if draft is not self._draft:
            return
        if not result:
            self._config_status = None
            if result.warnings:
                count = len(result.warnings)
                self._last_check_status = (
                    "warning",
                    f"{count} warning" if count == 1 else f"{count} warnings",
                )
            else:
                self._last_check_status = ("ok", "Check passed")
        else:
            count = len(result)
            self._last_check_status = (
                "error",
                f"{count} problem" if count == 1 else f"{count} problems",
            )
            if pending:
                self._config_status = ("held", "Edit not applied")
            else:
                self._config_status = ("refused", "Config refused")
        self._show_status()

    def _show_status(self):
        node_status = self._node_status or ("ok", "")
        failed = node_status[0] == "failed"
        status, detail = node_status if failed else self._config_status or node_status
        label = detail or STATUS_TEXT[status]
        color = _STATUS_COLOR[status]
        self._status_info = (label, color)
        if self._header is not None:
            self._header.status_dot.title = label
            self._header.status_dot_pane.object = _status_dot_html(label, color)
            self._header.status_line.param.update(
                object=f'<div class="fd-status-text fd-status-text-{_esc(color)}" role="status">'
                f"{_esc(label)}</div>",
                visible=status != "ok",
            )
        self._sync_code_status()

    def _duplicate_component(self, instance_id: str):
        """Place a copy of a component with its config, input values and tile size."""
        from panel_flowdash.graph_ops import RenameError, copy_nodes

        editor = self.editor
        item = self._item(instance_id)
        if item is None or "placeholder" in item:
            return
        model = editor.to_model()
        copy_name = self._copy_name(instance_id)
        try:
            copied = copy_nodes(
                model,
                [instance_id],
                model,
                include_upstream=False,
                preferred_names={instance_id: copy_name} if copy_name is not None else None,
                source_asset_id=editor.dashboard.asset_id
                if editor.dashboard is not None
                else None,
                record_provenance=editor.dashboard is not None,
                renamed_config=editor._renamed_config,
            )
        except RenameError as exc:
            editor._notify("error", str(exc))
            return
        new_item = copied.items[0]
        node = next((n for n in self._flow.nodes if n["id"] == instance_id), None)
        pos = node.get("position") if node else None
        new_pos = {"x": pos["x"] + 32, "y": pos["y"] + 32} if isinstance(pos, dict) else None
        try:
            new_id = editor.add_component(
                new_item.component_id,
                config=copy.deepcopy(new_item.config) or None,
                position=new_pos,
                instance_id=copy_name,
                description=new_item.description or None,
                uid=new_item.uid,
                copied_from=new_item.copied_from,
            )
        except PermissionError:
            return
        for port_name, val in editor.input_values(instance_id).items():
            editor.set_input_value(new_id, port_name, copy.deepcopy(val))
        size = {
            k: v for k, v in tile_entry(editor, instance_id).items() if k in ("width", "height")
        }
        if size:
            update_tile(editor, new_id, **size)
        select_on_canvas(self._flow, node_id=new_id)

    def _copy_name(self, instance_id: str) -> str | None:
        """Name a copy after the original, e.g. ``by_state_copy``, or None for a generated id."""
        from panel_flowdash.agent.yaml_format import NAME_PATTERN
        from panel_flowdash.editor import MAX_NAME_LENGTH

        stem = f"{self.editor.node_name(instance_id)[: MAX_NAME_LENGTH - 8]}_copy"
        if "__" in stem or not NAME_PATTERN.match(stem):
            return None
        _, taken = self.editor._taken_names()
        name, n = stem, 2
        while name in taken:
            name, n = f"{stem}_{n}", n + 1
        return name

    def _on_node_menu(self, instance_id: str, item: dict):
        action = item.get("action")
        if action == "duplicate":
            self._duplicate_component(instance_id)
        elif action in ("move", "copy"):
            self.editor.offer_move([instance_id], action)
        elif action == "remove":
            self.editor.remove_component(instance_id)
        elif isinstance(action, str) and action.startswith("node:"):
            self.editor._on_node_action(instance_id, action.removeprefix("node:"))

    # ------------------------------------------------------------------
    # Several selected components, and a selected group
    # ------------------------------------------------------------------

    def _selection_view(self, instance_ids: tuple[str, ...]) -> list[Viewable]:
        editor = self.editor
        count = len(instance_ids)
        grouped = [i for i in instance_ids if editor.group_of(i) is not None]
        objects: list[Viewable] = [
            pn.Row(
                _avatar("select_all"),
                text_typography(
                    f"{count} components selected",
                    variant="subtitle1",
                    margin=0,
                    sx={"fontWeight": 500},
                ),
                margin=(0, 0, 8, 0),
                sizing_mode="stretch_width",
            )
        ]
        button = pn.ui.Button(
            label="Group",
            icon="workspaces",
            variant="outlined",
            disabled=bool(grouped),
            margin=(8, 0, 0, 0),
            sx={"textTransform": "none"},
        )
        button.on_click(lambda _event: self._group(instance_ids))
        objects.append(button)
        if editor.may_move():
            move_button = pn.ui.Button(
                label="Move to…",
                icon="drive_file_move",
                variant="outlined",
                margin=(8, 8, 0, 0),
                sx={"textTransform": "none"},
                css_classes=["fd-selection-move"],
            )
            copy_button = pn.ui.Button(
                label="Copy to…",
                icon="file_copy",
                variant="outlined",
                margin=(8, 0, 0, 0),
                sx={"textTransform": "none"},
                css_classes=["fd-selection-copy"],
            )
            move_button.on_click(lambda _event: editor.offer_move(instance_ids, "move"))
            copy_button.on_click(lambda _event: editor.offer_move(instance_ids, "copy"))
            objects.append(pn.Row(move_button, copy_button, margin=0))
        objects.append(
            _caption(
                f"{len(grouped)} of them already belong to a group. Ungroup them first."
                if grouped
                else "Frames the components together on the canvas. A group can be "
                "collapsed into one node showing the connections that cross it.",
                margin=(8, 0, 0, 0),
            )
        )
        return objects

    def _group(self, instance_ids: tuple[str, ...]):
        group_id = self.editor.group_nodes(instance_ids)
        select_on_canvas(self._flow, node_id=self.editor._group_node_id(group_id))

    def _group_view(self, group_id: str) -> list[Viewable]:
        editor = self.editor
        group = editor._groups[group_id]
        names = {i["instance_id"]: editor.node_name(i["instance_id"]) for i in editor._tile_items}
        inputs, outputs = editor._group_ports(group)
        label = pn.ui.TextInput(
            label="Label",
            value=group.title,
            sizing_mode="stretch_width",
            margin=(0, 0, 4, 0),
        )
        label.param.watch(lambda event: editor.rename_group(group_id, event.new), "value")
        objects: list[Viewable] = [
            pn.Row(
                _avatar("workspaces"),
                pn.Column(
                    text_typography(
                        group.title, variant="subtitle1", margin=0, sx={"fontWeight": 500}
                    ),
                    _caption(
                        f"{len(group.nodes)} component{'' if len(group.nodes) == 1 else 's'}"
                        + (", collapsed" if group.collapsed else ""),
                        margin=(2, 0, 0, 0),
                    ),
                    margin=0,
                    sizing_mode="stretch_width",
                ),
                margin=(0, 0, 8, 0),
                sizing_mode="stretch_width",
            ),
            label,
        ]
        for heading, ports in (("Inputs", inputs), ("Outputs", outputs)):
            objects.append(_heading(heading))
            if not ports:
                objects.append(
                    _caption(
                        f"No connection {'into' if heading == 'Inputs' else 'out of'} the group.",
                        margin=(0, 0, 2, 0),
                    )
                )
            for port in ports:
                ends = ", ".join(f"{names.get(n, n)}.{p}" for n, p in port.ends)
                objects.append(_caption(f"{port.label}: {ends}", margin=(0, 0, 2, 0)))
        objects.append(_heading("Components"))
        objects.append(_caption(", ".join(names.get(n, n) for n in group.nodes), margin=0))
        ungroup = pn.ui.Button(
            label="Ungroup",
            icon="layers_clear",
            variant="text",
            margin=(16, 0, 0, 0),
            sx={"textTransform": "none"},
        )
        ungroup.on_click(lambda _event: editor.ungroup(group_id))
        count = len(group.nodes)
        delete = pn.ui.Button(
            label=f"Delete group and its {count} component{'' if count == 1 else 's'}",
            icon="delete_outline",
            color="error",
            variant="text",
            margin=(4, 0, 0, 0),
            sx={"textTransform": "none"},
        )
        delete.on_click(lambda _event: editor.delete_group(group_id))
        objects.extend([ungroup, delete])
        return objects

    def _node_view(self, instance_id: str, header: InspectorHeader | None) -> list[Viewable]:
        editor = self.editor
        item = self._item(instance_id)
        if "placeholder" in item:
            placeholder = item["placeholder"]
            menu_items = [
                {"label": "Remove from dashboard", "icon": "delete_outline", "action": "remove"}
            ]
            self._header = InspectorHeader(self, None)
            self._header.update(instance_id, "extension_off", placeholder.title, menu_items)
            self._set_status("unavailable", STATUS_TEXT["unavailable"])
            return [self._header.row, _caption(placeholder.message, margin=m(4, 5, 5))]
        spec = editor._component_specs[item["component_id"]]
        graph = editor._dataflow_graph
        state, failures = graph.get_state(instance_id), graph.get_failures(instance_id)
        menu_items: list[dict] = [
            {"label": "Duplicate", "icon": "content_copy", "action": "duplicate"}
        ]
        if editor.may_move():
            menu_items.extend(
                [
                    {"label": "Move to…", "icon": "drive_file_move", "action": "move"},
                    {"label": "Copy to…", "icon": "file_copy", "action": "copy"},
                ]
            )
        menu_items.extend(
            {"label": action.label, "icon": action.icon, "action": f"node:{action.key}"}
            for action in editor.node_actions(instance_id)
        )
        menu_items.append(
            {"label": "Remove from dashboard", "icon": "delete_outline", "action": "remove"}
        )
        offered = editor._spec_to_edit(instance_id)
        self._data_column = pn.ui.Column(margin=m(4, 5, 5), sizing_mode="stretch_width")
        self._inputs = None
        if spec.inputs:
            self._inputs = InputRows()
            self._inputs.on_action(partial(self._on_input_action, instance_id))
        self._refresh_inputs = partial(self._fill_inputs, instance_id, spec)
        config_state = graph.get_config_state(instance_id)
        self._no_settings = not any(
            n != "name" for n in (config_state.param if config_state else [])
        )

        inspector = weakref.ref(self)
        running = editor._pending.node(instance_id)

        def update(*_events):
            if (owner := inspector()) is None or owner._data_column is None:
                return
            owner._set_status(*node_status(spec, state, failures, running))
            owner._schedule_data()
            owner._refresh_inputs()

        def refresh_data(*_events):
            if (owner := inspector()) is not None:
                owner._schedule_data()

        names = [p.name for p in (*spec.outputs, *spec.inputs) if p.name in state.param]
        if names:
            watcher = state.param.watch(update, names)
            self._releases.append(partial(state.param.unwatch, watcher))
        instance = editor._component_instances.get(instance_id)
        if (
            spec.outputs
            and callable(getattr(instance, PREVIEW_HOOK, None))
            and PREVIEW_REVISION in instance.param
        ):
            watcher = instance.param.watch(refresh_data, PREVIEW_REVISION)
            self._releases.append(partial(instance.param.unwatch, watcher))
        if failures is not None:
            watcher = failures.param.watch(update, "failed")
            self._releases.append(partial(failures.param.unwatch, watcher))

        def update_status(*_events):
            if (owner := inspector()) is not None and owner._data_column is not None:
                owner._set_status(*node_status(spec, state, failures, running))

        watcher = running.param.watch(update_status, "message")
        self._releases.append(partial(running.param.unwatch, watcher))

        pages = [
            (SETTINGS, self._settings_tab(instance_id, spec)),
            (DATA, self._data_column),
            (TILE, None),
        ]
        if offered is not None:
            self._spec_column = pn.ui.Column(
                margin=0,
                sizing_mode="stretch_width" if self.sheet else "stretch_both",
                css_classes=["fd-spec-tab", "fd-in-sheet"] if self.sheet else ["fd-spec-tab"],
                styles=self._spec_styles(),
                stylesheets=[stylesheet("inspector-spec")],
            )
            pages.insert(1, (SPEC, self._spec_column))
        if editor.made_by_agent(instance_id):
            pages.append((HISTORY, None))
        self._tab_labels = [label for label, _ in pages]
        kind = editor._node_role(item["component_id"])
        tab = self._tab_memory.get(kind, SETTINGS)
        # Follow a spec across node kinds unless a tile or action requested another tab.
        if self.editing_spec and SPEC in self._tab_labels:
            tab = SPEC
        # Kept while the component stays shown, as its view may be rebuilt meanwhile.
        pending = self._pending_tab
        if pending is not None and pending[0] == instance_id:
            tab = pending[1]
        else:
            self._pending_tab = None
        if tab not in self._tab_labels:
            tab = SETTINGS
        contents = [(label, self._tab_page(page)) for label, page in pages]
        active = self._tab_labels.index(tab)
        if header is None or header.tabs is None or header.sheet != self.sheet:
            tabs = pn.ui.Tabs(
                *contents,
                active=active,
                dynamic=True,
                sizing_mode="stretch_width" if self.sheet else "stretch_both",
                margin=0,
                sx=_TABS_SX,
                css_classes=["fd-sidecar-tabs"],
                stylesheets=[stylesheet("phone-touch")],
            )
            header = InspectorHeader(self, tabs)
        else:
            tabs = header.tabs
            with param.parameterized.batch_call_watchers(tabs):
                tabs[:] = contents
                tabs.active = active
        self._header = header
        header.update(
            instance_id,
            component_icon(spec),
            editor.node_name(instance_id),
            menu_items,
            spec=spec,
            offered=offered,
        )
        # The Data tab runs the components' preview hooks, which may query, only while it is shown.
        self._node_tabs = tabs
        self._data_view = (instance_id, spec)
        doc = pn.state.curdoc
        self._doc = doc if doc is not None and doc.session_context is not None else None

        def on_tab(event):
            if (owner := inspector()) is None or owner._node_tabs is not tabs:
                return
            label = owner._tab_labels[event.new]
            if not owner._opening:
                owner._tab_memory[kind] = label
                owner._pending_tab = None
            if owner._tab_labels[event.old] == SPEC:
                # Hidden, the tab renders afresh when shown again, from the text applied.
                owner._keep_spec_text()
            owner._fill_page(label)
            if label == SPEC:
                owner.sync_spec_tab()
            owner.editing_spec = label == SPEC
            owner._schedule_data()

        watcher = tabs.param.watch(on_tab, "active")
        self._releases.append(partial(tabs.param.unwatch, watcher))
        update()
        self._fill_page(tab)
        return [header.row, tabs]

    def _fill_page(self, label: str):
        if label == HISTORY:
            self._fill_history()
        elif label == TILE and self.tile_options is None and self._data_view is not None:
            instance_id, spec = self._data_view
            item = self._item(instance_id)
            if item is None:
                return
            page = self._node_tabs[self._tab_labels.index(TILE)]
            page[:] = [self._tile_tab(instance_id, item, spec)]

    def _tab_page(self, page: Viewable | None = None) -> Viewable:
        """Hold a tab's content, scrolling on its own beside the canvas.

        In a sheet the sheet scrolls as a whole instead.
        """
        if self.sheet:
            return (
                page if page is not None else pn.ui.Column(margin=0, sizing_mode="stretch_width")
            )
        return pn.ui.Column(
            *([page] if page is not None else []),
            margin=0,
            sizing_mode="stretch_both",
            scroll="y-auto",
            # A tab's Column is capped at 100% of the page's height, so taller content
            # would overflow it and overlap what follows; the page scrolls instead.
            sx={"& > .child-wrapper > *": {"maxHeight": "none", "flexShrink": 0}},
            css_classes=["fd-tab-page"],
        )

    # Spec

    def _spec_styles(self):
        # The two panes share the height only in the sidebar.
        if self.bottom:
            return {"min-height": "220px", "min-width": "500px"}
        return {"min-height": "360px", "min-width": "0"}

    def _spec_tab_active(self) -> bool:
        tabs = self._node_tabs
        return tabs is not None and self._tab_labels[tabs.active] == SPEC

    def sync_spec_tab(self):
        """Attach the one spec editor when the selected node's tab opens."""
        column = self._spec_column
        if column is None or not self._spec_tab_active() or self._selected() != self._shown:
            return
        instance_id = self._shown[1]
        panel = self.editor.code_panel
        if panel.instance_id != instance_id:
            panel.open(instance_id, self.editor._primary_spec_field(instance_id), focus=False)
        if not column.objects:
            column[:] = [panel]

    def _mounted_spec_panel(self, column):
        panel = self.editor._code_panel
        if panel is not None and column is not None and panel._layout in column.objects:
            return panel
        return None

    def _keep_spec_text(self, column: pn.ui.Column | None = None):
        """Apply text typed in the code panel the Spec tab holds, before it renders afresh."""
        panel = self._mounted_spec_panel(column or self._spec_column)
        if panel is not None:
            panel._keep_text()

    def _release_spec_tab(self):
        column, self._spec_column = self._spec_column, None
        if column is not None and column.objects:
            self._keep_spec_text(column)
            column[:] = []

    def _release_history(self):
        # The span the History tab follows, released apart from the rest of the view.
        release, self._history_release = self._history_release, None
        if release is not None:
            release()

    def _fill_history(self):
        """Show how the shown component was made, or how a later turn changed it."""
        if self._node_tabs is None or HISTORY not in self._tab_labels:
            return
        if self._history_column is None:
            self._history_column = pn.ui.Column(
                margin=m(4, 5, 5), sizing_mode="stretch_width", css_classes=["fd-history"]
            )
            self._node_tabs[self._tab_labels.index(HISTORY)][:] = [self._history_column]
        column = self._history_column
        instance_id = self._shown[1]
        self._release_history()
        caption, body, span = self.editor._how_made_parts(instance_id, self._history_turn)
        if span is not None:
            self._history_release = span.release
        heading = [_caption(caption, margin=(0, 0, 8, 0), css_classes=["fd-history-caption"])]
        if self._history_turn is not None:
            back = pn.ui.Button(
                label="Back to how it was made",
                variant="text",
                size="small",
                margin=(0, 0, 4, 0),
                sx={"minWidth": 0, "px": 0, "textTransform": "none"},
            )
            back.on_click(lambda _event: self.open_tab(instance_id, HISTORY))
            heading.insert(0, back)
        column[:] = [*heading, *body]

    # Settings

    def _settings_tab(self, instance_id: str, spec: ComponentSpec) -> Viewable:
        return pn.Column(
            self._config_form(instance_id, spec),
            *([self._inputs] if self._inputs is not None else []),
            margin=m(4, 5, 5),
            sizing_mode="stretch_width",
        )

    def _config_form(self, instance_id: str, spec: ComponentSpec) -> Viewable:
        """Build the config form: the component's own `config_editor`, or one from its params.

        With a `check_config` declared, the form edits a draft that is applied
        once the check passes, see `ConfigDraft`.
        """
        editor = self.editor
        config_state = editor._dataflow_graph.get_config_state(instance_id)
        names = [n for n in (config_state.param if config_state else []) if n != "name"]
        # The spec is edited in the code panel, where it can be shown.
        in_panel = (
            [n for n in spec_fields(spec) if n in names]
            if spec.config_editor is None and editor._code_panel_allowed()
            else []
        )
        if in_panel:
            names = [n for n in names if n not in in_panel]
            return pn.Column(
                self._spec_caption(instance_id, config_state, in_panel),
                self._settings_form(instance_id, spec, config_state, names, True),
                margin=0,
                sizing_mode="stretch_width",
            )
        return self._settings_form(instance_id, spec, config_state, names, False)

    def _spec_caption(
        self, instance_id: str, config_state: param.Parameterized, fields: list[str]
    ) -> Viewable:
        """Say where the spec fields are edited, naming those holding an edit not run yet."""
        panel = self.editor.code_panel
        labels = {name: field_label(config_state.param[name]) or name for name in fields}

        def text(*_events) -> str:
            where = "Edited in the Spec tab."
            drafted = [labels[n] for n in fields if n in panel.drafted_fields(instance_id)]
            if drafted:
                where += f" {', '.join(drafted)}: draft not run."
            return where

        caption = _caption(text(), margin=(0, 0, 8, 0), css_classes=["fd-spec-in-panel-caption"])

        def sync(*_events):
            caption.object = escape_markdown(text())

        watcher = panel.param.watch(sync, ["dirty", "instance_id", "field"])
        self._releases.append(partial(panel.param.unwatch, watcher))
        return pn.Column(
            caption,
            margin=(0, 0, 4, 0),
            sizing_mode="stretch_width",
            css_classes=["fd-spec-in-panel"],
        )

    def _settings_form(
        self,
        instance_id: str,
        spec: ComponentSpec,
        config_state: param.Parameterized | None,
        names: list[str],
        has_spec: bool,
    ) -> Viewable:
        """Build the form of the settings *names*; *has_spec* when the spec is edited elsewhere."""
        editor = self.editor
        if not names:
            caption = (
                _caption("This component has no settings.")
                if not spec.inputs and not has_spec
                else pn.Column(margin=0, visible=False)
            )
            if not has_choices(spec) or not any(takes_literal(p) for p in spec.inputs):
                return caption
            # The choices are offered for the values of the unconnected inputs.
            self._form_key = ()
            holder = pn.Column(pn.Column(margin=0), self._choices_progress(), margin=0)
            self._watch_choices(instance_id, spec, None, None, [], holder)
            return pn.Column(caption, holder, margin=0, sizing_mode="stretch_width")
        draft = None
        if spec.check_config is not None:
            draft = editor._pending_edits.get(instance_id) or ConfigDraft(
                editor, instance_id, self._check_runs, self._check_results
            )
            draft.on_result = partial(self._set_config_status, draft)
            self._draft = draft
            # A node placed from the palette or gallery has not been checked yet.
            if not draft.busy:
                draft.show_current()
        if spec.config_editor is not None:
            type_key = spec.component_id.replace("/", "__")
            node_type = editor._flow.node_types.get(type_key) or {}
            from panel_flowdash.editor import using_dashboard

            with using_dashboard(editor):
                custom = spec.config_editor(
                    {name: getattr(config_state, name) for name in names},
                    node_type.get("schema"),
                    id=instance_id,
                    type=type_key,
                    on_patch=partial(editor._apply_config_patch, instance_id)
                    if draft is None
                    else draft.propose,
                )
            form = custom.__panel__() if hasattr(custom, "__panel__") else pn.panel(custom)
            labels = {(config_state.param[n].label or n): n for n in names}
            self._wire_code_fields(
                instance_id,
                form,
                {
                    field: field.name
                    if field.name in names
                    else labels.get(field.label, field.name)
                    for field in form.select(CodeField)
                },
            )
            if draft is None:
                return form
            return pn.Column(form, draft.alert, margin=0, sizing_mode="stretch_width")

        if draft is not None:
            self._releases += draft.bind(config_state, names)
            edited = draft.state
        else:

            def record(*events):
                editor._apply_config_patch(instance_id, {e.name: e.new for e in events})

            watcher = config_state.param.watch(record, names)
            self._releases.append(partial(config_state.param.unwatch, watcher))
            edited = config_state
        holder = pn.Column(
            self._param_form(instance_id, edited, names, self._choices.get(instance_id, {})),
            margin=0,
            sizing_mode="stretch_width",
        )
        if has_choices(spec):
            holder.append(self._choices_progress())
            self._watch_choices(instance_id, spec, config_state, edited, names, holder)
        objects = [holder] if draft is None else [holder, draft.alert]
        if self.editor._rejected_config.get(instance_id):
            rejected = pn.Column(margin=0, sizing_mode="stretch_width")

            def show_rejected(*_events):
                alert = self._rejected_alert(instance_id, config_state)
                rejected[:] = [] if alert is None else [alert]

            show_rejected()
            watcher = config_state.param.watch(show_rejected, names)
            self._releases.append(partial(config_state.param.unwatch, watcher))
            objects.insert(0, rejected)
        if len(objects) == 1:
            return holder
        return pn.Column(*objects, margin=0, sizing_mode="stretch_width")

    @staticmethod
    def _choices_progress() -> pn.ui.LinearProgress:
        return pn.ui.LinearProgress(
            variant="indeterminate",
            visible=False,
            sizing_mode="stretch_width",
            margin=(4, 0, 0, 0),
            css_classes=["fd-choices-loading"],
        )

    def _rejected_alert(self, instance_id: str, config_state) -> Viewable | None:
        """Say which saved config values the node refused on load, and what it uses instead."""
        rejected = self.editor._rejected_config.get(instance_id)
        if not rejected:
            return None
        lines = [
            f"{field_label(config_state.param[key]) or key}: {value!r} is not available, "
            f"using {getattr(config_state, key)!r}."
            for key, value in rejected.items()
            if key in config_state.param
        ]
        if not lines:
            return None
        return text_alert(
            "\n\n".join(lines),
            severity="warning",
            title="Saved settings not applied",
            margin=(0, 0, 8, 0),
            sizing_mode="stretch_width",
            css_classes=["fd-config-rejected"],
        )

    def _edit_code_field(self, instance_id: str, field_name: str, field: CodeField):
        if not self.editor.open_code_panel(instance_id, field_name):
            field.open_dialog()

    def _param_form(
        self,
        instance_id: str,
        state: param.Parameterized,
        names: list[str],
        choices: dict[str, Choices],
    ) -> pn.Param:
        widgets = form_widgets(state, names, choices)
        self._form_key = widgets_key(widgets)
        for name in names:
            label = field_label(state.param[name])
            if label != state.param[name].label:
                widgets[name] = {**widgets.get(name, {}), "label": label}
        form = pn.Param(
            state,
            parameters=names,
            widgets=widgets or None,
            show_name=False,
            expand_button=False,
            sizing_mode="stretch_width",
            margin=0,
        )
        widget_names = {
            widget: name
            for name, widget in getattr(form, "_widgets", {}).items()
            if name != "_title"
        }
        for widget in widget_names:
            if isinstance(widget, (CodeField, SpecEditor)):
                continue
            widget.margin = (6, 0)
            if not isinstance(widget, (pn.ui.Checkbox, pn.ui.Switch)):
                _dense(widget)
        _pair_fields(form.layout)
        self._wire_code_fields(instance_id, form, widget_names)
        return form

    def _wire_code_fields(
        self, instance_id: str, form: Viewable, field_names: dict | None = None
    ) -> None:
        """Open the code fields of *form* in the code panel and show the check status on them.

        *field_names* maps the fields to the params they edit.
        """
        bar = weakref.ref(self.editor._dashboard_bar)
        field_names = field_names or {}
        code_fields = [*form.select(CodeField)]
        for field in code_fields:
            field_name = field_names.get(field, field.name)
            field.on_edit = partial(self._edit_code_field, instance_id, field_name)
        self._spec_fields = list(form.select(SpecEditor))
        for field in (*code_fields, *self._spec_fields):
            # Typed text is applied on blur, so Save is offered while some waits.
            field.param.watch(
                lambda _event: (b := bar()) is not None and b.sync_save_button(), "unsent"
            )
        self._code_fields = code_fields
        self._sync_code_status()

    def _sync_code_status(self):
        """Show the config check's result under each code field, or that the node failed."""
        status = self._last_check_status
        failed = (self._node_status or ("ok", ""))[0] == "failed"
        if failed and (status is None or status[0] != "error"):
            status = ("error", "Run failed")
        for field in self._code_fields:
            field.check_status = status

    def has_unsent_text(self) -> bool:
        """Whether a code field shown holds typed text it has not applied yet."""
        if any(field.unsent for field in self._code_fields) or any(
            field.unsent for field in self._spec_fields
        ):
            return True
        panel = self._mounted_spec_panel(self._spec_column)
        return (
            panel is not None
            and panel.spec_editor.unsent
            and self._spec_tab_active()
            and panel._kind() == "spec"
        )

    async def settle(self) -> bool:
        """Wait for all pending edits, including forms no longer on screen."""
        while self.editor._pending_edits:
            for draft in list(self.editor._pending_edits.values()):
                if not await draft.settle() or draft._pending:
                    return False
        return True

    def _watch_choices(self, instance_id, spec, config_state, edited, names, holder):
        """Offer the node's config choices in *holder*'s form, asking again as its inputs or config change."""
        self._choice_holder = holder
        refresh = partial(self._update_choices, instance_id, spec, edited, names, holder)
        state = self.editor._dataflow_graph.get_state(instance_id)
        for owner, watched in (
            (config_state, names),
            (state, [p.name for p in spec.inputs if state is not None and p.name in state.param]),
        ):
            if owner is not None and watched:
                watcher = owner.param.watch(lambda *_events: refresh(), watched)
                self._releases.append(partial(owner.param.unwatch, watcher))
        refresh()

    def _update_choices(self, instance_id, spec, state, names, holder):
        """Ask for the node's choices and rebuild its form if they change its widgets.

        The declared column choices are shown first, then the component's
        ``config_choices`` is asked, with a progress bar under the form
        meanwhile. One request runs at a time per form; changes meanwhile ask
        once more after it, so a fast-changing input does not pile up calls
        of a slow ``config_choices``.
        """
        if self._choices_busy is holder:
            self._choices_again = True
            return
        self._choices_busy, self._choices_again = holder, False
        inspector = weakref.ref(self)
        declared_names = {f.name for f in spec.config if f.choices}
        loading = holder[1]

        def show(owner, choices):
            owner._choices[instance_id] = choices
            if widgets_key(form_widgets(state, names, choices)) != owner._form_key:
                holder[0] = owner._param_form(instance_id, state, names, choices)
                owner.editor._dashboard_bar.sync_save_button()
            for name, widget in getattr(holder[0], "_widgets", {}).items():
                if isinstance(widget, SpecEditor):
                    widget.choices = setting_choices(choices, name)
            owner._refresh_inputs()

        async def update():
            try:
                again = True
                while again:
                    owner = inspector()
                    if owner is None or owner._choice_holder is not holder:
                        return
                    owner._choices_again = False
                    declared = await node_choices(owner.editor, instance_id, hook=False)
                    if owner._choice_holder is not holder:
                        return
                    earlier = owner._choices.get(instance_id, {})
                    kept = {k: v for k, v in earlier.items() if k not in declared_names}
                    show(owner, {**kept, **declared})
                    if spec.config_choices is not None:
                        loading.visible = True
                        try:
                            choices = await node_choices(
                                owner.editor, instance_id, declared=declared
                            )
                        finally:
                            loading.visible = False
                        if owner._choice_holder is not holder:
                            return
                        show(owner, choices)
                    again = owner._choices_again
            finally:
                owner = inspector()
                if owner is not None and owner._choices_busy is holder:
                    owner._choices_busy = None

        param.parameterized.async_executor(update)

    def _fill_inputs(self, instance_id: str, spec: ComponentSpec):
        """Show the node's inputs, making a value field anew only for an input whose wiring changed.

        The other fields are updated in place, and new choices for an input are
        offered in its field, so a value being typed into one input's field is
        not replaced while another input changes or choices arrive.
        """
        if self._inputs is None or not spec.inputs:
            return
        self._filling_inputs = True
        try:
            self._fill_input_rows(self._inputs, instance_id, spec)
        finally:
            self._filling_inputs = False

    def _fill_input_rows(self, view: InputRows, instance_id: str, spec: ComponentSpec):
        editor = self.editor
        incoming = self._incoming(instance_id)
        literals = editor.input_values(instance_id)
        choices = self._choices.get(instance_id, {})
        state = editor._dataflow_graph.get_state(instance_id)
        rows: list[dict] = []
        fields: list[Viewable] = []
        self._input_targets = {}
        for port in spec.inputs:
            name, wired = port.name, incoming.get(port.name)
            if wired is not None:
                self._literal_editors.pop(name, None)
                edge_id, mapping = wired
                self._input_targets[name] = (edge_id, mapping[0])
                rows.append(
                    {
                        "name": name,
                        "label": port_label(port),
                        "wired": True,
                        "origin": self._origin_text(mapping),
                        "summary": summarize_input_html(getattr(state, name, None), port.type),
                        "ignored": summarize_value(literals[name]) if name in literals else None,
                    }
                )
                continue
            row = {
                "name": name,
                "label": port_label(port),
                "wired": False,
                "optional": not port.required,
                "editor": None,
                "set": False,
            }
            if takes_literal(port, self.editor._live_parameter(instance_id, port)):
                literal = self._literal_editors.get(name)
                if literal is None:
                    literal = self._literal_editor(instance_id, port, literals, choices)
                else:
                    literal.set_choices(choices.get(name))
                    literal.sync(literals.get(name), name in literals)
                row["editor"] = len(fields)
                row["set"] = literal.is_set
                row["caption"] = _literal_caption(row["set"], port.required)
                fields.append(literal.__panel__())
            else:
                row["caption"] = "Required, not connected" if port.required else "Not connected"
            rows.append(row)
        changes: dict[str, t.Any] = {
            "connected": f"{len(self._input_targets)} of {len(rows)} connected",
            # Right under the tabs when there are no settings above.
            "top": 0 if self._no_settings else 16,
        }
        # Sending the same fields again would render them anew in the browser.
        if len(fields) != len(view.editors) or any(
            a is not b for a, b in zip(fields, view.editors, strict=False)
        ):
            changes["editors"] = fields
        view.show(rows, **changes)

    def _literal_editor(self, instance_id: str, port, literals: dict, choices: dict):
        name = port.name
        literal = LiteralEditor(
            port,
            literals.get(name),
            name in literals,
            partial(self.editor.set_input_value, instance_id, name),
            choices=choices.get(name),
            style=_dense,
            live=self.editor._live_parameter(instance_id, port),
        )
        self._literal_editors[name] = literal
        inspector = weakref.ref(self)

        def shown(event):
            owner = inspector()
            # While the rows are filled, they take the new state with the rest.
            if (
                owner is None
                or owner._filling_inputs
                or owner._inputs is None
                or owner._literal_editors.get(name) is not literal
            ):
                return
            owner._inputs.update_row(
                name, set=event.new, caption=_literal_caption(event.new, port.required)
            )

        literal.param.watch(shown, "is_set")
        return literal

    def _on_input_action(self, instance_id: str, action: str, name: str):
        if action == "clear":
            literal = self._literal_editors.get(name)
            if literal is not None:
                literal.clear()
            return
        target = self._input_targets.get(name)
        if target is None:
            return
        edge_id, source_id = target
        if action == "edge":
            select_on_canvas(self._flow, edge_id=edge_id)
        elif action == "source":
            select_on_canvas(self._flow, node_id=source_id)
        elif action == "disconnect":
            self.editor.disconnect_input(instance_id, name)

    def _incoming(self, instance_id: str) -> dict[str, tuple[str, tuple]]:
        return {
            mapping[3]: (edge_id, mapping)
            for edge_id, mapping in self.editor._edge_id_map.items()
            if mapping[2] == instance_id
        }

    def _origin_text(self, mapping: tuple) -> str:
        editor = self.editor
        source_id, source_port = mapping[0], mapping[1]
        source_component = editor._component_id_for_instance(source_id)
        source_spec = editor._component_specs.get(source_component or "")
        source_title = source_spec.title if source_spec else source_id
        source_port_spec = editor._port_spec(source_id, source_port, output=True)
        origin = f"from {source_title}, {port_label(source_port_spec) if source_port_spec else source_port}"
        steps = parse_transform(editor._dataflow_graph.get_edge_transform(*mapping))
        transform = summarize_transform(steps)
        if transform:
            origin += f", with transform {transform}"
        return origin

    # Data

    def _schedule_data(self):
        """Rebuild the Data tab once per burst of changes, and only while it is shown.

        Changes may come from any thread, so in a session the rebuild runs on
        the event loop, on its next tick.
        """
        if self._data_column is None:
            return
        tabs = self._node_tabs
        if tabs is None or self._tab_labels[tabs.active] != DATA:
            self._data_column[:] = []
            return
        doc = self._doc
        if doc is None:
            self._refresh_data()
            return
        with self._data_lock:
            if self._data_pending:
                return
            self._data_pending = True
        try:
            doc.add_next_tick_callback(partial(self._refresh_data_in, doc))
        except Exception:
            # The session is being torn down, so there is nothing left to update.
            self._data_pending = False

    def _refresh_data_in(self, doc):
        with set_curdoc(doc):
            self._refresh_data()

    def _refresh_data(self):
        with self._data_lock:
            self._data_pending = False
        if self._data_column is None or self._data_view is None:
            return
        tabs = self._node_tabs
        if tabs is None or self._tab_labels[tabs.active] != DATA:
            # Switched away since the refresh was scheduled; it runs again once shown.
            self._data_column[:] = []
            return
        self._data_generation += 1
        self._data_column[:] = self._data_objects(*self._data_view)

    def _data_objects(self, instance_id: str, spec: ComponentSpec) -> list[Viewable]:
        editor = self.editor
        state = editor._dataflow_graph.get_state(instance_id)
        ports = spec.outputs or spec.inputs
        if not ports:
            return [_caption("This component has no outputs or inputs.", margin=(8, 0, 0, 0))]
        # A component previews its outputs itself; what a view shows is its input as it is.
        instance = editor._component_instances.get(instance_id) if spec.outputs else None
        failures = editor._dataflow_graph.get_failures(instance_id)
        failed = {} if spec.outputs or failures is None else failures.failed
        objects: list[Viewable] = []
        for index, port in enumerate(ports):
            value = failed.get(port.name, getattr(state, port.name, None))
            objects += [
                _port_heading(port, margin=m(t=0 if index == 0 else 6, b=1)),
                self._port_preview(value, instance, port.name),
            ]
        return objects

    def _port_preview(self, value, instance, port_name: str) -> Viewable:
        """Preview one port's value, asking the component for its preview first.

        The hook may query a database, so in a session it runs on a worker
        thread while the tab says the preview is loading.
        """
        holder = pn.Column(margin=0, sizing_mode="stretch_width")
        if not wants_preview_hook(value, instance):
            holder[:] = value_preview(self.editor, value)
            return holder
        work = partial(hooked_preview, value, instance, port_name)
        doc = self._doc
        if doc is None:
            holder[:] = value_preview(self.editor, *work())
            return holder
        holder[:] = [_caption("Loading the preview…", margin=0)]
        generation = self._data_generation

        def show(result):
            # A later rebuild or selection supersedes this preview.
            if generation == self._data_generation:
                holder[:] = value_preview(self.editor, *result)

        run_off_loop(work, show, doc)
        return holder

    # Tile

    def _tile_tab(self, instance_id: str, item: dict, spec: ComponentSpec) -> Viewable:
        """Return the tile's options, which follow the grid and the component's area."""
        self.tile_options = TileOptions(self.editor, instance_id, item, spec, style=_dense)
        return pn.ui.Column(
            self.tile_options.layout, sizing_mode="stretch_width", margin=m(4, 5, 5)
        )

    # ------------------------------------------------------------------
    # A selected connection
    # ------------------------------------------------------------------

    def _edge_view(self, edge_id: str) -> list[Viewable]:
        """Show a selected connection: its ends and the editor of its transform steps.

        It receives the canvas edge id; the wired ports are
        ``editor._edge_id_map[edge_id]``. The transform editor is the edge's
        own, kept by the editor, so a draft survives the edge being deselected.
        """
        editor = self.editor
        mapping = editor._edge_id_map[edge_id]
        source_id, source_port, target_id, target_port = mapping

        def end(instance_id, port, output):
            port_spec = editor._port_spec(instance_id, port, output=output)
            label = port_label(port_spec) if port_spec else port
            port_type = port_spec.type if port_spec else None
            return f"{label} ({port_type})" if port_type else label

        disconnect = pn.ui.IconButton(
            icon="link_off",
            description="Remove connection",
            size="small",
            color="error",
            margin=(4, 0, 0, 0),
        )
        disconnect.on_click(lambda _event: editor.disconnect(*mapping))
        header = pn.Row(
            _avatar("functions"),
            pn.Column(
                _caption("Connection", margin=0),
                text_typography(
                    connection_title(editor, mapping),
                    variant="subtitle1",
                    margin=(2, 0, 0, 0),
                    sx={"fontWeight": 500, "lineHeight": 1.3},
                ),
                _caption(
                    f"{end(source_id, source_port, True)} into "
                    f"{end(target_id, target_port, False)}",
                    margin=(2, 0, 0, 0),
                ),
                margin=0,
                sizing_mode="stretch_width",
            ),
            disconnect,
            margin=(0, 0, 8, 0),
            sizing_mode="stretch_width",
        )
        steps = pn.Row(
            _heading("Transform steps"),
            pn.layout.HSpacer(),
            _caption("Applied in order", margin=m(t=5)),
            margin=0,
            sizing_mode="stretch_width",
        )
        transform = editor._transform_editor(edge_id)
        transform.show()
        self._releases.append(transform.hide)
        return [header, steps, transform]

    # ------------------------------------------------------------------
    # Collapsing
    # ------------------------------------------------------------------

    @pn.io.hold()
    @param.depends("collapsed", "width", "height", "dock", watch=True)
    def _sync_collapsed(self):
        collapsed = self.collapsed and not self.sheet
        bottom = self.bottom
        self._actions.visible = not collapsed and not self._has_inline_close
        self._body.visible = not collapsed
        self.collapse_button = self._collapse_buttons["sheet" if self.sheet else self.dock]
        self.expand_button = self._expand_buttons[self.dock]
        for button in self._collapse_buttons.values():
            button.visible = self._actions.visible and button is self.collapse_button
        for button in self._expand_buttons.values():
            button.visible = collapsed and button is self.expand_button
        self.handle.visible = not self.sheet and not collapsed and not bottom
        self.bottom_handle.visible = not collapsed and bottom
        if self.sheet:
            self._frame.styles = {}
            return
        # Only the content scrolls at strip sizes. The handle stays on the outer edge.
        sx = {"borderTop" if bottom else "borderLeft": 1, **_PANEL_SX}
        if not collapsed:
            sx.update(minWidth="300px", minHeight="220px")
        self._panel.sx = sx
        if self._spec_column is not None:
            self._spec_column.styles = self._spec_styles()
        size = self.height if bottom else self.width
        dimension = "height" if bottom else "width"
        self._frame.styles = {
            "flex": "none",
            "flex-direction": "column" if bottom else "row",
            "min-width": "0",
            "min-height": "0",
            "width": "100%",
            "height": "100%",
            dimension: f"{FOLDED_WIDTH if collapsed else size}px",
            "max-width": "none" if bottom else f"calc(100% - {CANVAS_STRIP}px)",
            "max-height": f"calc(100% - {CANVAS_STRIP}px)" if bottom else "none",
        }
        self._sync_badge()

    def _sync_badge(self):
        """Mark the folded strip while something is selected, as a selection does not open it."""
        selection = self._flow.selection or {}
        selected = bool(selection.get("nodes") or selection.get("edges"))
        classes = [c for c in self.expand_button.css_classes if c != "fd-sidecar-badge"]
        if self.collapsed and selected:
            classes.append("fd-sidecar-badge")
        if classes != self.expand_button.css_classes:
            self.expand_button.css_classes = classes
        self.expand_button.description = (
            "Show inspector, something is selected"
            if self.collapsed and selected
            else "Show inspector"
        )

    @pn.io.hold()
    @param.depends("sheet", watch=True)
    def _sync_sheet(self):
        sheet = self.sheet
        if sheet:
            self._panel.param.update(
                width=None, sizing_mode="stretch_width", sx={"bgcolor": "background.paper"}
            )
            self._body.param.update(sizing_mode="stretch_width", scroll=False)
            self._frame.sizing_mode = "stretch_width"
        else:
            self._panel.sizing_mode = "stretch_both"
            self._body.param.update(sizing_mode="stretch_both", scroll="y-auto")
            self._frame.sizing_mode = "stretch_both"
        self._sync_collapsed()
        # The header's buttons follow the sheet's touch target size.
        if self.visible:
            self.refresh(force=True)

    def __panel__(self):
        """Render the panel."""
        return self._frame
