"""The card of an answer in the Explore view or a chat: what it shows, where it came from, and where it can go.

A card has a human title and a caption ("13 rows · from turbines · line
chart"), and tabs for the answer itself (Chart, Number or Data), the rows it
was built from (Data) and the query that made them (SQL). Its footer adds it
to a dashboard or report with a split button that remembers the last pick,
refines it in a follow-up, copies or downloads its rows, and holds the rest
in ⋮. On a phone the tabs, Copy and Download move into ⋮ and Add to… opens a
bottom sheet.

The card only shows what :class:`~panel_flowdash.explore.ExploreFeed` hands
it; the feed knows the exploration, the targets and how to add.
"""

from __future__ import annotations

import datetime as dt
import html
import io
import math
import re
import typing as t
from dataclasses import dataclass
from functools import partial

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import Child, JSComponent
from panel.io.state import set_curdoc
from panel.viewable import Viewable, Viewer

from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.ui.settled_scroll import SettledScroll
from panel_flowdash.ui.sheet import bottom_sheet
from panel_flowdash.ui.text import text_typography
from panel_flowdash.value_text import safe_frame, safe_str

#: The tabs a card may have, by key, with their labels and icons.
TABS = {
    "chart": ("Chart", "bar_chart"),
    "number": ("Number", "pin"),
    "data": ("Data", "table_rows"),
    "sql": ("SQL", "code"),
}

#: The rows the Data tab shows at most; the download has them all.
MAX_ROWS = 50
#: The rows Copy puts on the clipboard. Each card keeps them in the page, so
#: a large answer's full rows are left to Download.
COPY_ROWS = 1000

#: How many recent dashboards and reports Add to… lists in each group before a search.
RECENT_SHOWN = 3

#: How long the snackbar stays, in milliseconds.
SNACKBAR_MS = 8000

#: Words in a component's title or id that mark a single number, a KPI, rather than a chart.
_NUMBER_WORDS = ("kpi", "number", "indicator", "metric", "big value")

#: Column name suffixes read as units.
_UNITS = {
    "mw": "MW",
    "gw": "GW",
    "kw": "kW",
    "kwh": "kWh",
    "mwh": "MWh",
    "gwh": "GWh",
    "pct": "%",
    "percent": "%",
    "usd": "USD",
    "eur": "EUR",
    "km": "km",
    "kg": "kg",
}

_CARD_CSS = """
:host { container-type: inline-size; }
"""

_TABLE_CSS = """
table.fd-answer-table { border-collapse: collapse; width: 100%; font-size: 0.875rem; }
.fd-answer-table th, .fd-answer-table td {
  padding: 8px 12px; border-bottom: 1px solid var(--mui-palette-divider); text-align: left;
  color: var(--mui-palette-text-primary); white-space: nowrap;
}
.fd-answer-table th { font-weight: 500; vertical-align: bottom; }
.fd-answer-table th .name {
  font-family: monospace; font-weight: 400; font-size: 0.75rem; color: var(--mui-palette-text-secondary);
}
.fd-answer-table .num { text-align: right; font-variant-numeric: tabular-nums; }
.fd-answer-table-wrap { overflow-x: auto; }
.fd-answer-table-foot {
  padding: 8px 12px 4px; font-size: 0.75rem; color: var(--mui-palette-text-secondary);
}
"""

_SQL_CSS = """
pre.fd-sql {
  margin: 0; padding: 12px 14px; border-radius: 8px; background: var(--mui-palette-action-hover);
  color: var(--mui-palette-text-primary); font-size: 0.8125rem; line-height: 1.6; overflow-x: auto;
}
pre.fd-sql .kw { color: var(--mui-palette-secondary-main); font-weight: 500; }
pre.fd-sql .num { color: var(--mui-palette-error-main); }
pre.fd-sql .str { color: var(--mui-palette-success-main); }
"""

# Fixed at the foot of the window, over the composer, as wide as its words.
_SNACKBAR_STYLES = {
    "position": "fixed",
    "left": "50%",
    "bottom": "96px",
    "transform": "translateX(-50%)",
    "z-index": "1400",
    "width": "max-content",
    "max-width": "min(640px, calc(100vw - 32px))",
    "height": "auto",
    "align-items": "center",
    "gap": "4px",
    "padding": "4px 8px 4px 16px",
    "border-radius": "8px",
    "background": "var(--mui-palette-text-primary)",
    "color": "var(--mui-palette-background-paper)",
    "box-shadow": "var(--mui-shadows-6)",
}

# Joins the split button's two halves into one control.
_MAIN_SX = {
    "textTransform": "none",
    "borderTopRightRadius": 0,
    "borderBottomRightRadius": 0,
    "whiteSpace": "nowrap",
}
_CARET_SX = {
    "minWidth": "32px",
    "px": 0,
    "borderTopLeftRadius": 0,
    "borderBottomLeftRadius": 0,
    "borderLeft": "1px solid",
    "borderLeftColor": "primary.dark",
}

_ICON_SX = {"textTransform": "none", "color": "text.secondary"}

# A text button showing its icon only, as tall as the labelled ones beside it.
_ICON_ONLY_SX = {
    "minWidth": "34px",
    "px": 0.75,
    "color": "text.secondary",
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}

# The tabs as a segmented control: the picked one raised on a quiet track.
_TABS_SX = {
    "bgcolor": "action.hover",
    "borderRadius": "8px",
    "p": "2px",
    "& .MuiToggleButton-root": {
        "textTransform": "none",
        "px": 1.5,
        "py": 0.25,
        "border": 0,
        "borderRadius": "6px !important",
        "color": "text.secondary",
    },
    "& .MuiToggleButton-root.Mui-selected": {
        "bgcolor": "background.paper",
        "color": "text.primary",
        "boxShadow": 1,
    },
    "& .MuiToggleButton-root.Mui-selected:hover": {"bgcolor": "background.paper"},
}

_SQL_KEYWORDS = (
    "select|from|where|group|by|order|having|limit|offset|join|left|right|inner|outer|full|on|as|"
    "and|or|not|in|is|null|case|when|then|else|end|with|union|all|distinct|asc|desc|count|sum|avg|"
    "min|max|cast|between|like"
)

_PHONE = 600
# The tabs, Copy and Download leave the card for ⋮ on a phone; CSS, so the first paint is right.
_HIDE_ON_PHONE = f"@media (max-width: {_PHONE - 0.05}px) {{ .answer-card-desktop {{ display: none !important; }} }}"


# ----------------------------------------------------------------------
# Words and numbers
# ----------------------------------------------------------------------


def humanize(name: t.Any) -> str:
    """Return a column name in words: ``capacity_mw`` reads "Capacity (MW)", ``tCap`` "T cap"."""
    text = safe_str(name).strip()
    if not text:
        return text
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    words = [w for w in re.split(r"[_\s.\-]+", spaced) if w]
    if not words:
        return text
    unit = _UNITS.get(words[-1].lower()) if len(words) > 1 else None
    if unit is not None:
        words = words[:-1]
    phrase = " ".join(w if w.isupper() and len(w) > 1 else w.lower() for w in words)
    phrase = phrase[:1].upper() + phrase[1:]
    return f"{phrase} ({unit})" if unit else phrase


def _is_year(column: str, value: float) -> bool:
    return "year" in column.lower() and 1000 <= value <= 3000


def format_value(value: t.Any, column: str = "") -> str:
    """Return a cell's value as people read it: thousands separated, a few decimals, years as years."""
    if value is None:
        return "\u2013"
    if isinstance(value, bool):
        return str(value)
    try:
        import numpy as np

        if isinstance(value, np.generic):
            value = value.item()
    except ImportError:
        pass
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value) if _is_year(column, value) else f"{value:,}"
    if isinstance(value, float):
        if math.isnan(value):
            return "\u2013"
        if math.isinf(value):
            return "∞" if value > 0 else "-∞"
        if value.is_integer() and abs(value) < 1e15:
            return format_value(int(value), column)
        magnitude = abs(value)
        text = (
            f"{value:,.1f}"
            if magnitude >= 100
            else f"{value:,.2f}"
            if magnitude >= 1
            else f"{value:.3g}"
        )
        if "." in text and "e" not in text:
            text = text.rstrip("0").rstrip(".")
        return text
    if isinstance(value, dt.datetime):
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, dt.date):
        return value.isoformat()
    if hasattr(value, "to_pydatetime"):
        return format_value(value.to_pydatetime(), column)
    return safe_str(value)


def _numeric(frame, column) -> bool:
    """Whether a column holds amounts, set right-aligned; years label rows, so they are not."""
    try:
        kind = frame[column].dtype.kind
    except Exception:
        return False
    return kind in "iuf" and not (kind in "iu" and "year" in str(column).lower())


def table_html(
    frame: t.Any, labels: t.Callable[[str], str | None] | None = None, max_rows: int = MAX_ROWS
) -> str:
    """Return *frame* as an HTML table with headers in words over the column names, numbers formatted.

    *labels* gives a column's label where the host knows a better one than
    :func:`humanize`. The table ends with the rows it holds; at most
    *max_rows* are shown.
    """
    frame = safe_frame(frame)
    columns = [str(c) for c in frame.columns]
    numeric = [_numeric(frame, c) for c in frame.columns]
    head = []
    for name, is_num in zip(columns, numeric, strict=True):
        label = (labels(name) if labels is not None else None) or humanize(name)
        cls = ' class="num"' if is_num else ""
        under = (
            f'<div class="name">{html.escape(name)}</div>'
            if label.casefold() != name.casefold()
            else ""
        )
        head.append(f"<th{cls}><div>{html.escape(label)}</div>{under}</th>")
    rows = []
    shown = frame.head(max_rows)
    for record in shown.itertuples(index=False, name=None):
        cells = []
        for value, name, is_num in zip(record, columns, numeric, strict=True):
            cls = ' class="num"' if is_num else ""
            cells.append(f"<td{cls}>{html.escape(format_value(value, name))}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    total = len(frame)
    foot = f"{len(shown):,} of {total:,} rows" if total > len(shown) else _count(total, "row")
    return (
        f'<div class="fd-answer-table-wrap"><table class="fd-answer-table"><thead><tr>{"".join(head)}'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        f'<div class="fd-answer-table-foot">{html.escape(foot)}</div>'
    )


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'s' if n != 1 else ''}"


def frame_text(frame: t.Any, sep: str = "\t", max_rows: int | None = None) -> str:
    """Return *frame*, or its first *max_rows* rows, as delimited text with a header, as Copy puts it on the clipboard."""
    frame = safe_frame(frame)
    if max_rows is not None:
        frame = frame.head(max_rows)
    return frame.to_csv(index=False, sep=sep)


#: How a question names something it is about: ``@`` and a token or a quoted,
#: JSON-escaped label, then for a card refined on, its node in parentheses.
MENTION_PATTERN = r'@(?P<label>"(?:[^"\\]|\\.)*"|[^\s"]\S*)(?:\s*\((?P<node>[^()\s]+)\))?'


def derive_title(question: str | None, limit: int = 60) -> str | None:
    """Return a card title made from the question asked: its first sentence, capitalised, without the question mark."""
    text = " ".join((question or "").split())
    # A refined follow-up starts with the mentions of what it builds on.
    text = re.sub(rf"^(?:{MENTION_PATTERN}\s*)+", "", text)
    if not text:
        return None
    text = re.split(r"(?<=[.?!])\s", text)[0].rstrip("?.! ")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;: ") + "…"
    return text[:1].upper() + text[1:] if text else None


def answer_kind(title: str, component_id: str, role: str | None, tabular: bool) -> str:
    """Return the tab an answer shows itself on: ``"chart"``, ``"number"`` or ``"data"``."""
    if role == "view":
        words = f"{title} {component_id}".lower()
        return "number" if any(w in words for w in _NUMBER_WORDS) else "chart"
    return "data" if tabular else "number"


def find_sql(editor, nodes: t.Iterable[str]) -> tuple[str, str] | None:
    """Return the first of *nodes* whose config holds a query, as the query and the node.

    A host's SQL component keeps its query in its config's ``sql``, as
    Lumen's does.
    """
    items = {item["instance_id"]: item for item in editor._tile_items}
    for node in nodes:
        config = (items.get(node) or {}).get("config") or {}
        sql = config.get("sql")
        if isinstance(sql, str) and sql.strip():
            return sql.strip(), node
    return None


def sql_html(sql: str) -> str:
    """Return *sql* as a ``pre`` block, its keywords, numbers and strings marked for colour."""
    pattern = re.compile(
        rf"('(?:[^']|'')*')|\b({_SQL_KEYWORDS})\b|\b(\d+(?:\.\d+)?)\b", re.IGNORECASE
    )
    out, last = [], 0
    for match in pattern.finditer(sql):
        out.append(html.escape(sql[last : match.start()]))
        cls = "str" if match.group(1) else "kw" if match.group(2) else "num"
        out.append(f'<span class="{cls}">{html.escape(match.group(0))}</span>')
        last = match.end()
    out.append(html.escape(sql[last:]))
    return '<pre class="fd-sql"><code>' + "".join(out) + "</code></pre>"


class ClipboardText(JSComponent):
    """Holds the text a Copy button puts on the clipboard, which the button's own click reads.

    The browser only lets a click write to the clipboard, so the text waits
    here, kept up to date, and the button's ``js_on_click`` copies it with
    :func:`copy_on_click`. It renders nothing, but must be on the page.
    """

    text = param.String(default="")

    _esm = "answer_card_clipboard.js"

    def copy(self):
        """Copy the text from the server, e.g. for a menu item; the browser allows it just after a click."""
        self._send_msg({"copy": True})


class HoverArea(JSComponent):
    """Holds a control and says whether the pointer, or the keyboard's focus, is on it."""

    object = Child()

    hovered = param.Boolean(
        default=False, doc="Whether the pointer or the focus is on the control."
    )

    _esm = "answer_card_hover.js"


def copy_on_click(button, clip: ClipboardText):
    """Make a click on *button* copy the text *clip* holds."""
    button.js_on_click(args={"clip": clip}, code="navigator.clipboard.writeText(clip.data.text)")


# ----------------------------------------------------------------------
# Where an answer goes
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class AddTarget:
    """Somewhere an answer can be added: a new or existing dashboard or report."""

    #: The asset's id, or None for a new one of ``kind``.
    asset_id: str | None
    kind: str
    title: str
    #: Who it belongs to or when it changed, shown under the title.
    detail: str = ""
    last_used: bool = False

    @property
    def new(self) -> bool:
        return self.asset_id is None

    @property
    def icon(self) -> str:
        return "article" if self.kind == REPORT_KIND else "space_dashboard"


# Height of the Add to… search row (field and its margins) under the scrolling list.
SEARCH_ROW = 64
SCROLL_STYLES = {"overflow-y": "auto", "overscroll-behavior": "contain"}


class AddToMenu(Viewer):
    """The targets of Add to…: New, recent dashboards and recent reports, and a search for the rest.

    On a wide window it is a popup opening upwards from the button, so it
    does not cover the card's title; on a phone a bottom sheet.
    """

    def __init__(self, on_pick: t.Callable[[AddTarget], None], **params):
        super().__init__(**params)
        self._on_pick = on_pick
        self._targets: list[AddTarget] = []
        self._new_title = ""
        self.search = pmui.TextInput(
            placeholder="Find another dashboard or report…",
            size="small",
            sizing_mode="stretch_width",
            margin=(4, 12, 8, 12),
            css_classes=["fd-add-to-search"],
        )
        self._query = ""
        self.search.param.watch(self._on_search, "value_input")
        self._lists = pn.Column(sizing_mode="stretch_width", margin=0)
        # The list scrolls inside the popup; the search below it stays in view.
        self._scroll = pn.Column(
            self._lists, scroll="y", sizing_mode="stretch_width", margin=0, styles=SCROLL_STYLES
        )
        body = pn.Column(
            self._scroll, self.search, sizing_mode="stretch_width", margin=0, min_width=300
        )
        self.popup = pmui.Popup(
            body,
            anchor_origin={"vertical": "top", "horizontal": "left"},
            transform_origin={"vertical": "bottom", "horizontal": "left"},
            modal=False,
            label="Add to",
            css_classes=["fd-add-to-menu"],
            sx=self._paper_sx(400),
        )
        self.sheet, self._sheet_body = bottom_sheet("Add to", "fd-add-to-sheet", "auto")
        self._phone = False

    def __panel__(self):
        """Render the popup and the sheet, both closed until :meth:`offer`."""
        return pn.Row(self.popup, self.sheet, margin=0, width=0, height=0)

    @staticmethod
    def _paper_sx(height: int) -> dict:
        # The popover places its paper once, as it opens, before the lists inside have
        # rendered; a height set up front lets it open upwards from the button.
        return {
            "& .MuiPopover-paper": {
                "mb": 1,
                "py": 1,
                "width": "min(360px, calc(100vw - 32px))",
                "height": f"{height}px",
                "maxHeight": "calc(100vh - 96px)",
                "overflowY": "hidden",
                "borderRadius": "12px",
            }
        }

    @property
    def parts(self) -> list:
        """The popup and the sheet, which go beside the button opening them: the popup anchors to it."""
        return [self.popup, self.sheet]

    def offer(self, targets: list[AddTarget], new_title: str, phone: bool = False):
        """Open with *targets*; a new dashboard or report would be titled *new_title*."""
        self._targets, self._new_title, self._phone = list(targets), new_title, phone
        self._query = ""
        self.search.value = ""
        rows = self._fill()
        self.popup.sx = self._paper_sx(rows)
        self._scroll.styles = {
            **SCROLL_STYLES,
            "max-height": f"min({rows - SEARCH_ROW}px, calc(100vh - {96 + SEARCH_ROW}px))",
        }
        if phone:
            self._sheet_body.objects = [self._lists, self.search]
            self.sheet.open = True
        else:
            self.popup.open = True

    def close(self):
        self.popup.open = False
        self.sheet.open = False

    def _fill(self):
        query = self._query
        groups: dict[str, list[AddTarget]] = {}
        if not query:
            groups["New"] = [
                AddTarget(None, "dashboard", "New dashboard", f"Named “{self._new_title}”"),
                AddTarget(
                    None, REPORT_KIND, "New report", "A document with this answer and its text"
                ),
            ]
        for target in self._targets:
            if query and query not in target.title.casefold():
                continue
            group = "Recent reports" if target.kind == REPORT_KIND else "Recent dashboards"
            groups.setdefault(group, []).append(target)
        objects = []
        for name, targets in groups.items():
            if not query and name != "New":
                targets = targets[:RECENT_SHOWN]
            if not targets:
                continue
            if objects:
                objects.append(pmui.Divider(margin=(4, 0)))
            objects.append(
                pmui.Typography(
                    name.upper(),
                    variant="overline",
                    margin=(4, 16, 0, 16),
                    sx={"color": "text.secondary", "lineHeight": 2},
                )
            )
            objects.append(
                pmui.MenuList(
                    items=[
                        {
                            "label": target.title,
                            "secondary": target.detail,
                            "icon": target.icon,
                            "actions": [],
                            "target": i,
                            **({"color": "primary"} if target.last_used else {}),
                        }
                        for i, target in enumerate(targets)
                    ],
                    dense=True,
                    margin=0,
                    sizing_mode="stretch_width",
                    on_click=partial(self._picked, targets),
                    css_classes=[f"fd-add-to-{name.lower().replace(' ', '-')}"],
                )
            )
        if not objects:
            objects.append(
                pmui.Typography(
                    "No dashboard or report matches.",
                    variant="body2",
                    margin=(8, 16),
                    sx={"color": "text.secondary"},
                )
            )
        self._lists.objects = objects
        groups = sum(isinstance(o, pmui.MenuList) for o in objects)
        items = sum(len(o.items) for o in objects if isinstance(o, pmui.MenuList))
        return 16 + 56 + groups * 34 + max(groups - 1, 0) * 9 + items * 52

    def _on_search(self, event):
        self._query = (event.new or "").strip().casefold()
        self._fill()

    def _picked(self, targets: list[AddTarget], item: dict):
        if not isinstance(item, dict):
            return
        index = item.get("target")
        if not isinstance(index, int) or not 0 <= index < len(targets):
            return
        target = targets[index]
        self.close()
        self._on_pick(target)


class Snackbar(Viewer):
    """A short confirmation at the foot of the page with up to two actions, gone after a while."""

    def __init__(self, **params):
        super().__init__(**params)
        self.text = text_typography(
            "", variant="body2", margin=(6, 8, 6, 0), sx={"color": "inherit"}
        )
        self.open_button = pmui.Button(
            label="Open",
            variant="text",
            size="small",
            margin=0,
            css_classes=["fd-snackbar-open"],
            sx={"textTransform": "none", "color": "primary.light"},
        )
        self.undo_button = pmui.Button(
            label="Undo",
            variant="text",
            size="small",
            margin=0,
            css_classes=["fd-snackbar-undo"],
            sx={"textTransform": "none", "color": "primary.light"},
        )
        self._on_open: t.Callable[[], None] | None = None
        self._on_undo: t.Callable[[], t.Any] | None = None
        self.open_button.on_click(lambda _event: self._act(self._on_open))
        self.undo_button.on_click(lambda _event: self._act(self._on_undo))
        self._close = pmui.IconButton(
            icon="close", size="small", description="Dismiss", margin=0, sx={"color": "inherit"}
        )
        self._close.on_click(lambda _event: self.hide())
        self.paper = pn.Row(
            self.text,
            self.open_button,
            self.undo_button,
            self._close,
            visible=False,
            margin=0,
            styles=_SNACKBAR_STYLES,
            css_classes=["fd-snackbar"],
        )
        self._timer = None

    def __panel__(self):
        """Render the snackbar, hidden until :meth:`show`."""
        return self.paper

    def show(
        self,
        text: str,
        on_open: t.Callable[[], None] | None = None,
        on_undo: t.Callable[[], t.Any] | None = None,
        open_label: str = "Open",
    ):
        """Say *text*, with Open and Undo where they are given."""
        self._on_open, self._on_undo = on_open, on_undo
        self.text.object = text_typography(text).object
        self.open_button.param.update(visible=on_open is not None, label=open_label)
        self.undo_button.param.update(visible=on_undo is not None, disabled=False)
        self.paper.visible = True
        self._restart_timer()

    def hide(self):
        self.paper.visible = False
        self._stop_timer()

    def _act(self, action):
        self.hide()
        if action is not None:
            pn.state.execute(action)

    def _stop_timer(self):
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _restart_timer(self):
        self._stop_timer()
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            return
        self._timer = pn.state.add_periodic_callback(
            self.hide, period=SNACKBAR_MS, count=1, start=True
        )


# ----------------------------------------------------------------------
# The card
# ----------------------------------------------------------------------


class AnswerCard(Viewer):
    """One answer as a card: title, caption, tabs, and its actions.

    The callables come from the feed: *data* returns the rows the answer was
    built from, or None; *placed* says where the answer is, e.g. "On Fleet
    Overview"; *primary* names the target the main button adds to directly,
    or None to make it open the menu; *targets* lists the menu's;
    *add* adds the answer to a target; *refine* hands the card to the
    composer. Without *add* or *refine* their buttons are left out.
    """

    tab = param.Selector(default="chart", objects=list(TABS), doc="The tab shown.")

    title = param.String(doc="The card's title, in words.")

    def __init__(
        self,
        *,
        title: str,
        kind: str,
        main: Viewable | None,
        kind_label: str = "",
        data: t.Callable[[], t.Any] | None = None,
        sources: t.Sequence[str] = (),
        sql: str | None = None,
        ran: str | None = None,
        open_sql: t.Callable[[], None] | None = None,
        builds_on: str | None = None,
        builds_on_key: str | None = None,
        placed: t.Callable[[], str | None] | None = None,
        on_placed: t.Callable[[], None] | None = None,
        on_hover: t.Callable[[bool], None] | None = None,
        primary: t.Callable[[], AddTarget | None] | None = None,
        primary_label: t.Callable[[AddTarget], str] | None = None,
        targets: t.Callable[[], list[AddTarget]] | None = None,
        add: t.Callable[[AddTarget], t.Any] | None = None,
        refine: t.Callable[[], None] | None = None,
        phone: t.Callable[[], bool] | None = None,
        compact: bool = False,
        labels: t.Callable[[str], str | None] | None = None,
        filename: str = "answer",
        key: str = "",
        **params,
    ):
        super().__init__(title=title, tab=kind, **params)
        self.kind = kind
        self._main = main
        self._data = data
        self._sql = sql
        self._sources = list(sources)
        self._ran = ran
        self._open_sql = open_sql
        self._labels = labels
        self._placed = placed or (lambda: None)
        self._primary = primary or (lambda: None)
        self._primary_label = primary_label or (lambda target: f"Add to {target.title}")
        self._targets = targets or (list)
        self._has_menu = targets is not None
        self._add = add
        self._phone = phone or (lambda: False)
        # In a narrow dock the tabs, Copy and Download go into ⋮, as on a phone.
        self._compact = compact
        self._filename = filename
        self.key = key
        self._frame = self._read()
        tabs = [kind]
        if kind != "data" and self._frame is not None:
            tabs.append("data")
        if sql:
            tabs.append("sql")
        self.tabs = tabs

        self._title = text_typography(
            title,
            variant="subtitle1",
            margin=0,
            sx={"fontWeight": 500, "lineHeight": 1.3},
            css_classes=["answer-card-title"],
        )
        self._caption = text_typography(
            self._caption_text(kind_label),
            variant="caption",
            margin=0,
            sx={"color": "text.secondary"},
            css_classes=["answer-card-caption"],
        )
        self._kind_label = kind_label
        icon = pmui.Avatar(
            content=f":material/{TABS[kind][1]}:",
            alt_text=TABS[kind][0],
            variant="rounded",
            size="small",
            margin=(2, 10, 0, 0),
            sx={"bgcolor": "action.hover", "color": "primary.main", "width": 32, "height": 32},
        )
        heading = [self._title, self._caption]
        self.builds_on_button = None
        if builds_on:
            link = pmui.Button(
                label=f"Builds on {builds_on}",
                icon="subdirectory_arrow_right",
                variant="text",
                size="small",
                margin=(2, 0, 0, -6),
                sx={"textTransform": "none", "justifyContent": "flex-start", "py": 0},
                css_classes=["answer-card-builds-on"],
            )
            heading.append(link)
            if builds_on_key is not None:
                # Only a follow-up's card has one: one always in the feed left it blank after quick view switches.
                scroller = SettledScroll(width=0, height=0, margin=0)
                link.on_click(lambda _event: scroller.scroll_to(builds_on_key))
                heading.append(scroller)
            self.builds_on_button = link
        self.tab_buttons = pmui.RadioButtonGroup(
            options={TABS[k][0]: k for k in tabs},
            value=kind,
            size="small",
            margin=0,
            visible=len(tabs) > 1 and not compact,
            sx=_TABS_SX,
            css_classes=["answer-card-tabs", "answer-card-desktop"],
        )
        self.tab_buttons.link(self, value="tab", bidirectional=True)
        header = pmui.Row(
            icon,
            pn.Column(*heading, margin=0, sizing_mode="stretch_width", min_width=0),
            self.tab_buttons,
            margin=0,
            sizing_mode="stretch_width",
            sx={"alignItems": "flex-start", "px": 2, "pt": 1.5, "pb": 1, "gap": 1},
            css_classes=["answer-card-header"],
            stylesheets=[_HIDE_ON_PHONE],
        )
        self._body = pn.Column(
            sizing_mode="stretch_width", margin=0, css_classes=["answer-card-body"]
        )
        self._views: dict[str, Viewable] = {}

        # Copy and Download hand over the rows; Copy SQL the query.
        self._clip = ClipboardText(
            text=self._copy_text(),
            width=0,
            height=0,
            margin=0,
        )
        self.copy_button = pmui.Button(
            icon="content_copy",
            label="",
            variant="text",
            color="default",
            sx=_ICON_ONLY_SX,
            description="Copy the data",
            size="small",
            margin=0,
            visible=self._frame is not None and not compact,
            css_classes=["answer-card-copy", "answer-card-desktop"],
        )
        copy_on_click(self.copy_button, self._clip)
        self.download = pmui.FileDownload(
            callback=self._csv,
            filename=f"{filename}.csv",
            label="",
            icon="download",
            variant="text",
            color="default",
            size="small",
            description="Download the data as CSV",
            margin=0,
            visible=self._frame is not None and not compact,
            sx=_ICON_ONLY_SX,
            css_classes=["answer-card-download", "answer-card-desktop"],
        )
        self._downloader = pmui.FileDownload(
            callback=self._csv,
            filename=f"{filename}.csv",
            auto=True,
            visible=False,
            label="Download",
        )
        self.more = pmui.MenuButton(
            icon="more_vert",
            label="",
            variant="text",
            size="small",
            color="default",
            description="More",
            margin=0,
            sx=_ICON_ONLY_SX,
            css_classes=["answer-card-more"],
        )
        self.more.on_click(self._on_more)
        self.refine_button = pmui.Button(
            label="" if compact else "Refine",
            description="Refine",
            icon="edit_note",
            variant="text",
            size="small",
            margin=0,
            visible=refine is not None,
            sx=_ICON_ONLY_SX if compact else _ICON_SX,
            css_classes=["answer-card-refine"],
        )
        if refine is not None:
            self.refine_button.on_click(lambda _event: refine())

        self.add_button = pmui.Button(
            label="Add to…",
            icon="add",
            variant="contained",
            size="small",
            margin=0,
            sx=_MAIN_SX,
            css_classes=["answer-card-add"],
        )
        self.add_caret = pmui.Button(
            label="",
            icon="arrow_drop_down",
            variant="contained",
            size="small",
            margin=0,
            description="Other dashboards and reports",
            sx=_CARET_SX,
            css_classes=["answer-card-add-more"],
        )
        self.add_button.on_click(lambda _event: self._on_add_main())
        self.add_caret.on_click(lambda _event: self.open_menu())
        self.add_caret.visible = targets is not None
        self.menu = AddToMenu(self._pick)
        main: Viewable = self.add_button
        if on_hover is not None:
            # Hovering the main button shows where the answer would land.
            main = HoverArea(object=self.add_button, margin=0)
            main.param.watch(lambda event: on_hover(event.new), "hovered")
        self._add_group = pn.Row(
            main,
            self.add_caret,
            *self.menu.parts,
            margin=0,
            visible=add is not None,
            css_classes=["answer-card-add-group"],
        )
        self.placed_chip = pmui.Chip(
            label="",
            icon="check",
            size="small",
            color="success",
            variant="outlined",
            visible=False,
            margin=(0, 0, 0, 8),
            css_classes=["answer-card-placed"],
        )
        if on_placed is not None:
            self.placed_chip.on_click(lambda _event: on_placed())
        footer = pn.Row(
            self._add_group,
            self.placed_chip,
            pn.layout.HSpacer(),
            self.refine_button,
            self.copy_button,
            self.download,
            self.more,
            self._clip,
            self._downloader,
            margin=0,
            sizing_mode="stretch_width",
            styles={
                "align-items": "center",
                "padding": "8px 12px",
                "gap": "4px",
                "border-top": "1px solid var(--mui-palette-divider)",
            },
            css_classes=["answer-card-footer"],
            stylesheets=[_HIDE_ON_PHONE],
        )
        self._layout = pn.Column(
            header,
            self._body,
            footer,
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_CARD_CSS],
            css_classes=["answer-card", f"answer-card-kind-{kind}", *([key] if key else [])],
        )
        self._show()
        self.refresh()

    def __panel__(self):
        """Render the card."""
        return self._layout

    # The data -------------------------------------------------------

    def _read(self):
        if self._data is None:
            return None
        try:
            frame = self._data()
        except Exception:
            return None
        return frame if hasattr(frame, "columns") and hasattr(frame, "itertuples") else None

    def _caption_text(self, kind_label: str) -> str:
        parts = []
        if self._frame is not None:
            parts.append(_count(len(self._frame), "row"))
        if self._sources:
            parts.append(f"from {', '.join(self._sources)}")
        if kind_label:
            parts.append(kind_label)
        return " · ".join(parts)

    def _copy_text(self) -> str:
        return frame_text(self._frame, max_rows=COPY_ROWS) if self._frame is not None else ""

    def _csv(self):
        frame = self._read()
        return io.StringIO(frame_text(frame, ",") if frame is not None else "")

    def update_data(self):
        """Read the rows again, e.g. after the answer's node ran anew."""
        self._frame = self._read()
        self._caption.object = text_typography(self._caption_text(self._kind_label)).object
        self._clip.text = self._copy_text()
        self._views.pop("data", None)
        if self.tab == "data":
            self._show()

    # The tabs -------------------------------------------------------

    def show_tab(self, name: str):
        """Show the tab *name*: ``"chart"``, ``"number"``, ``"data"`` or ``"sql"``.

        ``"chart"`` and ``"number"`` both mean the answer itself. A tab the
        card does not have is ignored.
        """
        if name in ("chart", "number") and self.kind in ("chart", "number"):
            name = self.kind
        if name in self.tabs:
            self.tab = name

    @param.depends("tab", watch=True)
    def _show(self):
        tab = self.tab
        if tab not in self._views:
            self._views[tab] = self._build(tab)
        self._body.objects = [self._views[tab]]
        if self.tab_buttons.value != tab:
            self.tab_buttons.value = tab

    def _build(self, tab: str) -> Viewable:
        if tab == "sql":
            return self._sql_view()
        if tab == "data" or (tab == self.kind and self._main is None):
            if self._frame is None:
                return text_typography(
                    "No rows to show yet.",
                    variant="body2",
                    margin=(8, 16),
                    sx={"color": "text.secondary"},
                )
            return pn.pane.HTML(
                table_html(self._frame, self._labels),
                sizing_mode="stretch_width",
                margin=(0, 8, 4, 8),
                stylesheets=[_TABLE_CSS],
                css_classes=["answer-card-data"],
            )
        return self._main

    def _sql_view(self) -> Viewable:
        sql = self._sql or ""
        code = pn.pane.HTML(
            sql_html(sql),
            sizing_mode="stretch_width",
            margin=(4, 16, 8, 16),
            stylesheets=[_SQL_CSS],
            css_classes=["answer-card-sql"],
        )
        holder = ClipboardText(text=sql, width=0, height=0, margin=0)
        copy = pmui.Button(
            label="Copy SQL",
            icon="content_copy",
            variant="text",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["answer-card-copy-sql"],
        )
        copy_on_click(copy, holder)
        objects: list = [copy]
        if self._open_sql is not None:
            editor = pmui.Button(
                label="Open in the SQL editor",
                icon="open_in_new",
                variant="text",
                size="small",
                margin=0,
                sx={"textTransform": "none"},
                css_classes=["answer-card-open-sql"],
            )
            editor.on_click(lambda _event: self._open_sql())
            objects.append(editor)
        objects.append(pn.layout.HSpacer())
        if self._ran:
            objects.append(
                text_typography(
                    self._ran,
                    variant="caption",
                    margin=0,
                    sx={"color": "text.secondary"},
                    css_classes=["answer-card-ran"],
                )
            )
        objects.append(holder)
        bar = pn.Row(
            *objects,
            margin=(0, 12, 8, 12),
            sizing_mode="stretch_width",
            styles={"align-items": "center", "gap": "8px"},
        )
        return pn.Column(code, bar, sizing_mode="stretch_width", margin=0)

    # The actions ----------------------------------------------------

    def refresh(self):
        """Say again where the answer is and what the main button adds to."""
        placed = self._placed()
        self.placed_chip.param.update(label=placed or "", visible=bool(placed))
        primary = self._primary()
        label = self._primary_label(primary) if primary is not None else "Add to…"
        if self.add_button.label != label:
            self.add_button.label = label
        self.more.items = self._more_items()

    def _more_items(self) -> list[dict]:
        items: list[dict | None] = []
        if self._compact or self._phone():
            for key in self.tabs:
                label, icon = TABS[key]
                items.append(
                    {
                        "label": f"Show {label.lower() if key != 'sql' else label}",
                        "icon": icon,
                        "tab": key,
                    }
                )
            if self._frame is not None:
                items.append(None)
                items.append({"label": "Copy the data", "icon": "content_copy", "do": "copy"})
                items.append({"label": "Download CSV", "icon": "download", "do": "download"})
        else:
            if self._sql:
                items.append({"label": "Show the SQL", "icon": "code", "tab": "sql"})
            if self._frame is not None:
                items.append({"label": "Download CSV", "icon": "download", "do": "download"})
        if self._add is not None and self._has_menu:
            if items:
                items.append(None)
            items.append({"label": "Add to…", "icon": "add", "do": "menu"})
        return items

    def _on_more(self, item):
        if not isinstance(item, dict):
            return
        if "tab" in item:
            self.show_tab(item["tab"])
        elif item.get("do") == "copy":
            self._clip.copy()
        elif item.get("do") == "download":
            self._downloader.data = None
            self._downloader.transfer(download=True)
        elif item.get("do") == "menu":
            self.open_menu()

    def open_menu(self):
        """Open the menu of everywhere the answer can go: a popup, or a bottom sheet on a phone."""
        self.menu.offer(self._targets(), self.title, phone=self._phone())

    def _on_add_main(self):
        primary = self._primary()
        if primary is None:
            self.open_menu()
        else:
            self._pick(primary)

    def _pick(self, target: AddTarget):
        if self._add is None:
            return

        # The button changes under the document's lock: changed from the task
        # below, the page could get the stale loading state after the new one.
        doc = pn.state.curdoc
        self.add_button.loading = True

        def done():
            self.add_button.loading = False
            self.refresh()

        def locked():
            with set_curdoc(doc):
                done()

        async def run():
            try:
                result = self._add(target)
                if hasattr(result, "__await__"):
                    await result
            finally:
                if doc is not None and doc.session_context is not None:
                    doc.add_next_tick_callback(locked)
                else:
                    done()

        pn.state.execute(run)


def card_time(timestamp: float | None) -> str:
    """Return when a query ran, as the card says it: the time today, else the date and time."""
    if not timestamp:
        return ""
    when = dt.datetime.fromtimestamp(timestamp)
    if when.date() == dt.date.today():
        return when.strftime("%H:%M")
    return f"{when.day} {when:%b %Y, %H:%M}"


__all__ = [
    "COPY_ROWS",
    "MAX_ROWS",
    "MENTION_PATTERN",
    "TABS",
    "AddTarget",
    "AddToMenu",
    "AnswerCard",
    "Snackbar",
    "answer_kind",
    "card_time",
    "derive_title",
    "find_sql",
    "format_value",
    "frame_text",
    "humanize",
    "sql_html",
    "table_html",
]
