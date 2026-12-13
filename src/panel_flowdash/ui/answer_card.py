"""The card of an answer in the Explore view or a chat: what it shows, where it came from, and where it can go.

A card has a human title and a caption ("13 rows · from turbines · line
chart"), and tabs for the answer itself (Chart, Number or Data), the rows it
was built from (Data) and the query that made them (SQL). Its footer adds it
to a dashboard or report with a split button that remembers the last pick,
refines it in a follow-up, copies or downloads its rows, and holds the rest
in ⋮. On a phone the tabs, Copy and Download move into ⋮ and Add to… opens a
bottom sheet.

The card only shows what :class:`~panel_flowdash.explore.ExploreFeed` hands
it; the feed knows the exploration, the targets and how to add. The UI
chrome itself comes from :class:`panel_agents.AnswerCard`.
"""

from __future__ import annotations

import datetime as dt
import re
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent
from panel.viewable import Viewable
from panel_agents import AnswerAction, AnswerCard as _BaseAnswerCard
from panel_agents.components.answer_card import (
    ANSWER_TABS,
    COPY_ROWS,
    MAX_ROWS,
    UNITS as _PA_UNITS,
    format_value as _pa_format_value,
    frame_text as _pa_frame_text,
    humanize as _pa_humanize,
    sql_html,
    table_html as _pa_table_html,
)

from panel_flowdash.ui.add_to_menu import AddTarget, AddToMenu
from panel_flowdash.ui.chips import chip_sx
from panel_flowdash.ui.controls_bar import STICKY_CLASS
from panel_flowdash.ui.tokens import TINT
from panel_flowdash.util import run_locked
from panel_flowdash.value_text import is_plain, safe_frame, safe_str

#: The tabs a card may have, by key, with their labels and icons.
TABS = {key: ANSWER_TABS[key] for key in ("chart", "number", "data", "sql")}

#: Words in a component's title or id that mark a single number, a KPI, rather than a chart.
_NUMBER_WORDS = ("kpi", "number", "indicator", "metric", "big value")

#: The tag of a view that draws its rows as a table, e.g. FlowDash's and Lumen's Table views.
TABLE_TAG = "table"

#: Energy column name suffixes registered on panel-agents' column humanizer.
_ENERGY_UNITS = {
    "mw": "MW",
    "gw": "GW",
    "kw": "kW",
    "kwh": "kWh",
    "mwh": "MWh",
    "gwh": "GWh",
}
for _suffix, _unit in _ENERGY_UNITS.items():
    _PA_UNITS.setdefault(_suffix, _unit)


# ----------------------------------------------------------------------
# Words and numbers
# ----------------------------------------------------------------------


def humanize(name: t.Any) -> str:
    """Return a column name in words: ``capacity_mw`` reads "Capacity (MW)", ``tCap`` "T cap"."""
    return _pa_humanize(safe_str(name))


def format_value(value: t.Any, column: str = "") -> str:
    """Return a cell's value as people read it: thousands separated, a few decimals, years as years."""
    if not is_plain(value):
        return safe_str(value)
    return _pa_format_value(value, column)


def table_html(
    frame: t.Any, labels: t.Callable[[str], str | None] | None = None, max_rows: int = MAX_ROWS
) -> str:
    """Return *frame* as an HTML table with headers in words over the column names, numbers formatted."""
    return _pa_table_html(safe_frame(frame), labels=labels, max_rows=max_rows)


def frame_text(frame: t.Any, sep: str = "\t", max_rows: int | None = None) -> str:
    """Return *frame*, or its first *max_rows* rows, as delimited text with a header, as Copy puts it on the clipboard."""
    return _pa_frame_text(safe_frame(frame), sep=sep, max_rows=max_rows)


#: How a question names something it is about: ``@`` and a token or a quoted,
#: JSON-escaped label, then for a card refined on, its node in parentheses.
MENTION_PATTERN = r'@(?P<label>"(?:[^"\\]|\\.)*"|[^\s"]\S*)(?:\s*\((?P<node>[^()\s]+)\))?'


def _request_text(question: str | None) -> str:
    text = " ".join((question or "").split())
    # A refined follow-up starts with the mentions of what it builds on.
    return re.sub(rf"^(?:{MENTION_PATTERN}\s*)+", "", text)


def _truncate(text: str, limit: int) -> str:
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;: ") + "…"
    return text


def derive_title(question: str | None, limit: int = 60) -> str | None:
    """Return a card title made from the question asked: its first sentence, capitalised, without the question mark."""
    text = re.split(r"(?<=[.?!])\s", _request_text(question))[0].rstrip("?.! ")
    text = _truncate(text, limit)
    return text[:1].upper() + text[1:] if text else None


_QUESTION_WORDS = frozenset(
    "what which who whom whose where when why how is are was were do does did can could "
    "should would will has have may".split()
)


def asks(question: str | None) -> bool:
    """Whether *question* asks something, rather than reporting a problem or giving an instruction."""
    text = _request_text(question)
    if not text:
        return False
    first = re.split(r"[^\w']", text, maxsplit=1)[0].lower()
    return "?" in text or first in _QUESTION_WORDS


def shown_title(config: t.Mapping[str, t.Any] | None) -> str | None:
    """Return the title a node's config gives what it shows: its ``title``, or its chart spec's."""
    config = config or {}
    title = config.get("title")
    spec = config.get("spec")
    if not (isinstance(title, str) and title.strip()) and isinstance(spec, t.Mapping):
        title = spec.get("title")
        if isinstance(title, t.Mapping):
            title = title.get("text")
        if isinstance(title, list):
            title = " ".join(line for line in title if isinstance(line, str) and line.strip())
    return " ".join(title.split()) if isinstance(title, str) and title.strip() else None


def answer_title(
    config: t.Mapping[str, t.Any] | None,
    question: str | None,
    node: str,
    *,
    follow_up: bool = False,
    limit: int = 60,
) -> str | None:
    """Return an answer card's title: the node's own, else the question, else what it shows.

    A follow-up that asks nothing, e.g. "That chart is empty" or "Use bars",
    would make a poor title, so its answer is titled by what it shows: the
    title of its chart, else its node's name.
    """
    title = (config or {}).get("title")
    if isinstance(title, str) and title.strip():
        return title
    if not follow_up or asks(question):
        if (derived := derive_title(question, limit)) is not None:
            return derived
    if (shown := shown_title(config)) is not None:
        return _truncate(shown, limit)
    name = " ".join(node.replace("_", " ").split())
    return name[:1].upper() + name[1:] if name else None


def is_table_view(tags: t.Iterable[t.Any]) -> bool:
    """Whether a view's component *tags* mark it as one that draws its rows as a table."""
    return any(str(tag).strip().lower() == TABLE_TAG for tag in tags)


def answer_kind(
    title: str,
    component_id: str,
    role: str | None,
    tabular: bool,
    tags: t.Iterable[t.Any] = (),
) -> str:
    """Return the tab an answer shows itself on: ``"chart"``, ``"number"`` or ``"data"``.

    A table view (its component is tagged ``"table"``) is shown on the Data
    tab, which formats its rows better than the table tile does, so pass its
    *tags* only when the card has its rows.
    """
    if role == "view":
        if is_table_view(tags):
            return "data"
        words = f"{title} {component_id}".lower()
        return "number" if any(w in words for w in _NUMBER_WORDS) else "chart"
    return "data" if tabular else "number"


def table_view_rows(frame: t.Any, spec: t.Mapping[str, t.Any] | None) -> t.Any:
    """Return a pandas *frame* as a table view with *spec* shows it: sorted, without its hidden columns.

    The spec is a Table view's Tabulator options, FlowDash's or Lumen's.
    """
    try:
        import pandas as pd
    except ImportError:
        return frame
    if not spec or not isinstance(frame, pd.DataFrame):
        return frame
    columns = {str(c): c for c in frame.columns}
    sorters = [
        s
        for s in spec.get("sorters") or ()
        if isinstance(s, t.Mapping) and s.get("field") in columns
    ]
    if sorters:
        try:
            frame = frame.sort_values(
                [columns[s["field"]] for s in sorters],
                ascending=[s.get("dir", "asc") != "desc" for s in sorters],
                kind="stable",
            )
        except TypeError:
            pass
    hidden = [columns[c] for c in spec.get("hidden_columns") or () if c in columns]
    return frame.drop(columns=hidden) if hidden else frame


def table_view_labels(
    spec: t.Mapping[str, t.Any] | None, labels: t.Callable[[str], str | None] | None
) -> t.Callable[[str], str | None] | None:
    """Return the column labels of a table view: its spec's ``titles``, else *labels*."""
    titles = (spec or {}).get("titles")
    if not isinstance(titles, t.Mapping) or not titles:
        return labels

    def label(name: str) -> str | None:
        title = titles.get(name)
        if isinstance(title, str) and title.strip():
            return title
        return labels(name) if labels is not None else None

    return label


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


def card_time(timestamp: float | None) -> str:
    """Return when a query ran, as the card says it: the time today, else the date and time."""
    if not timestamp:
        return ""
    when = dt.datetime.fromtimestamp(timestamp)
    if when.date() == dt.date.today():
        return when.strftime("%H:%M")
    return f"{when.day} {when:%b %Y, %H:%M}"


# ----------------------------------------------------------------------
# FlowDash extensions over panel_agents.AnswerCard
# ----------------------------------------------------------------------


# Placed is a status chip that also takes you to where the answer is.
_PLACED_STATUS = chip_sx("status", tone="success")
_PLACED_HOVER_BG = (
    f"rgba(var(--mui-palette-success-mainChannel) / {TINT['selected'] + TINT['hover']})"
)

# ArtifactCell already frames the card with a border, radius and paper background,
# so drop the inner frame; match FlowDash's 22 px tonal status chip on Placed.
_FD_CARD_CSS = f"""
:host {{ container-type: inline-size; }}
.pa-answer-card-inner {{
  border: 0;
  border-radius: 0;
  background: transparent;
  overflow: visible;
}}
.pa-answer-card-status.MuiChip-root {{
  height: {_PLACED_STATUS["height"]};
  font-size: {_PLACED_STATUS["fontSize"]};
  border-radius: {_PLACED_STATUS["borderRadius"]};
  border: {_PLACED_STATUS["border"]};
  background-color: {_PLACED_STATUS["bgcolor"]};
  color: var(--mui-palette-success-text, var(--mui-palette-success-main));
}}
.pa-answer-card-status.MuiChip-root:hover,
.pa-answer-card-status.MuiChip-root.Mui-focusVisible {{
  background-color: {_PLACED_HOVER_BG};
}}
"""


class SlotBridge(JSComponent):
    """Forward hover and focus on the card's primary button to Explore's DropSlot."""

    text = param.String(default="")

    _esm = """
    export function render({el, model}) {
      let current = null
      const dispatch = (show) => {
        if (!show || model.text) {
          window.dispatchEvent(new CustomEvent("fd-answer-slot", {detail: {text: model.text, show}}))
        }
      }
      const onEnter = () => dispatch(true)
      const onLeave = () => dispatch(false)
      const events = [
        ["pointerenter", onEnter],
        ["pointerleave", onLeave],
        ["focusin", onEnter],
        ["focusout", onLeave],
      ]
      const detach = () => {
        if (current) {
          for (const [name, fn] of events) current.removeEventListener(name, fn)
          current = null
        }
      }
      const findRoot = () => {
        let root = el.getRootNode()
        while (root && root.host) {
          if (root.querySelector(".pa-answer-card-inner")) return root
          root = root.host.getRootNode()
        }
        return null
      }
      const bind = () => {
        const root = findRoot()
        const btn = model.text && root ? root.querySelector(".pa-answer-card-primary") : null
        if (btn === current) return
        detach()
        if (btn) {
          current = btn
          for (const [name, fn] of events) current.addEventListener(name, fn)
        }
      }
      let observer = null
      let observed = null
      const sync = () => {
        const root = findRoot()
        const target = root ? (root.querySelector(".pa-answer-card-footer") ?? root) : null
        if (target && target !== observed) {
          observer?.disconnect()
          observer = new MutationObserver(bind)
          observer.observe(target, {childList: true, subtree: true})
          observed = target
        }
        bind()
        if (!model.text) dispatch(false)
      }
      queueMicrotask(sync)
      model.on("after_layout", sync)
      model.on("text", sync)
      model.on("remove", () => {
        observer?.disconnect()
        observer = null
        observed = null
        detach()
        dispatch(false)
      })
    }
    """


class AnswerCard(_BaseAnswerCard):
    """FlowDash's answer card built on :class:`panel_agents.AnswerCard`.

    Wires FlowDash's feed callbacks (*placed*, *primary*, *targets*, *add*,
    *refine*, *feedback*, *comment*, *slot*, *builds_on_key*) to
    :class:`panel_agents.AnswerCard`, gating every action on server-side state,
    wrapping tabular data with :func:`~panel_flowdash.value_text.safe_frame`,
    and hosting FlowDash's lazy :class:`AddToMenu`, :class:`pmui.Reveal`
    scroller and docked hover slot in ``overlay``.
    """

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
        slot: t.Callable[[], str | None] | None = None,
        primary: t.Callable[[], AddTarget | None] | None = None,
        primary_label: t.Callable[[AddTarget], str] | None = None,
        targets: t.Callable[[], list[AddTarget]] | None = None,
        new_kinds: t.Callable[[], t.Sequence[str]] | None = None,
        add: t.Callable[[AddTarget], t.Any] | None = None,
        refine: t.Callable[[], None] | None = None,
        feedback: Viewable | None = None,
        comment: t.Callable[[], None] | None = None,
        may_comment: t.Callable[[], bool] | None = None,
        phone: t.Callable[[], bool] | None = None,
        compact: bool = False,
        labels: t.Callable[[str], str | None] | None = None,
        filename: str = "answer",
        key: str = "",
        **params,
    ):
        self.feedback = feedback
        self._open_sql = open_sql
        self._placed = placed or (lambda: None)
        self._on_placed = on_placed
        self._slot = slot or (lambda: None)
        self._slot_text = ""
        self._primary = primary or (lambda: None)
        self._primary_label = primary_label or (lambda target: f"Add to {target.title}")
        self._targets = targets or list
        self._new_kinds = new_kinds
        self._has_menu = targets is not None
        self._add = add
        self._refine = refine
        self._comment = comment
        self._may_comment = may_comment or (lambda: True)
        self._phone = phone or (lambda: False)
        self._builds_on_key = builds_on_key
        self._add_menu: AddToMenu | None = None
        self._add_menu_view: Viewable | None = None
        self._scroller: pmui.Reveal | None = None
        self._slot_bridge: SlotBridge | None = None
        self._overlay_row: pn.Row | None = None
        self._busy = False
        self.key = key

        safe_data: t.Callable[[], t.Any] | None = None
        if data is not None:

            def safe_data():
                raw = data()
                return safe_frame(raw) if raw is not None else None

        actions = (
            [AnswerAction("refine", "Refine", icon="edit_note")] if refine is not None else []
        )
        params["stylesheets"] = [*params.get("stylesheets", []), _FD_CARD_CSS]
        params.setdefault(
            "css_classes",
            ["pa-answer-card", "answer-card", f"answer-card-kind-{kind}", *([key] if key else [])],
        )
        super().__init__(
            object=None if kind == "data" else main,
            footer_view=feedback,
            title=title,
            kind=kind,
            kind_label=kind_label,
            data=safe_data,
            sources=list(sources),
            column_labels=labels,
            filename=filename,
            sql=sql or "",
            sql_meta=ran or "",
            sql_action_label="Open in the SQL editor" if open_sql is not None else "",
            builds_on=builds_on or "",
            compact=compact,
            primary_menu=add is not None and targets is not None,
            primary_menu_tooltip="Other dashboards and reports",
            actions=actions,
            **params,
        )
        self.on_action(self._on_card_action)
        self.refresh()

    @property
    def summary(self) -> str:
        """What the answer is, as its caption says it, e.g. "13 rows · from turbines · line chart"."""
        return self.caption

    @property
    def slot(self) -> str:
        """The hover slot's text, or empty for none."""
        return self._slot_text

    def show_tab(self, name: str) -> None:
        """Show the tab *name*: ``"chart"``, ``"number"``, ``"data"`` or ``"sql"``.

        ``"chart"`` and ``"number"`` both mean the answer itself. A tab the
        card does not have is ignored.
        """
        if name in ("chart", "number") and self.kind in ("chart", "number"):
            name = self.kind
        super().show_tab(name)

    def _extra_more_actions(self) -> list[AnswerAction | None]:
        items: list[AnswerAction | None] = []
        if self._add is not None and self._has_menu:
            items.append(AnswerAction("menu", "Add to…", icon="add"))
        if self._comment is not None and self._may_comment():
            if items:
                items.append(None)
            items.append(AnswerAction("comment", "Comment", icon="add_comment"))
        return items

    def _sync_overlay(self) -> None:
        children = [
            c for c in (self._add_menu_view, self._scroller, self._slot_bridge) if c is not None
        ]
        if not children:
            target = None
        elif len(children) == 1:
            target = children[0]
        else:
            if self._overlay_row is None:
                self._overlay_row = pn.Row(*children, margin=0, width=0, height=0)
            elif list(self._overlay_row.objects) != children:
                self._overlay_row.objects = children
            target = self._overlay_row
        if self.overlay is not target:
            self.overlay = target

    def refresh(self) -> None:
        """Say again where the answer is and what the main button adds to."""
        primary = self._primary()
        primary_action = (
            (self._primary_label(primary) if primary is not None else "Add to…")
            if self._add is not None
            else ""
        )
        update = {
            "status_label": self._placed() or "",
            "primary_action": primary_action,
            "more_actions": self._extra_more_actions(),
        }
        changed = {k: v for k, v in update.items() if getattr(self, k) != v}
        if changed:
            self.param.update(changed)
        slot_text = self._slot() or ""
        self._slot_text = slot_text
        if slot_text:
            if self._slot_bridge is None:
                self._slot_bridge = SlotBridge(text=slot_text, width=0, height=0, margin=0)
                self._sync_overlay()
            elif self._slot_bridge.text != slot_text:
                self._slot_bridge.text = slot_text
        elif self._slot_bridge is not None and self._slot_bridge.text:
            self._slot_bridge.text = ""

    def open_menu(self) -> None:
        """Open the menu of everywhere the answer can go: a popup above the button, or a bottom sheet on a phone."""
        if self._add_menu is None:
            self._add_menu = AddToMenu(self._pick)
            self._add_menu_view = self._add_menu.__panel__()
            self._sync_overlay()
        kinds = {} if self._new_kinds is None else {"kinds": self._new_kinds()}
        self._add_menu.offer(self._targets(), self.title, phone=self._phone(), **kinds)

    def _on_add_main(self) -> None:
        primary = self._primary()
        if primary is None:
            self.open_menu()
        else:
            self._pick(primary)

    def _pick(self, target: AddTarget) -> None:
        if self._add is None or self._busy:
            return

        # The add changes the page and the editor, and so does clearing the
        # button: from an unlocked task those changes could reach the page
        # after later locked ones, the cleared state before the set one.
        doc = pn.state.curdoc
        self._busy = True
        self.busy = True

        async def add():
            try:
                result = self._add(target)
                if hasattr(result, "__await__"):
                    await result
            finally:
                self._busy = False
                self.busy = False
                self.refresh()

        async def run():
            await run_locked(doc, add())

        pn.state.execute(run)

    def _scroll_to_builds_on(self) -> None:
        if self._builds_on_key is None:
            return
        if self._scroller is None:
            self._scroller = pmui.Reveal(settled=True, sticky_class=STICKY_CLASS)
            self._sync_overlay()
        self._scroller.scroll_to(self._builds_on_key, highlight=False, block="nearest")

    def _on_card_action(self, kind: str, msg: dict[str, t.Any]) -> None:
        # Gate every browser event on server-side state rather than browser-writable params.
        if kind == "primary" and self._add is not None and not self._busy:
            self._on_add_main()
        elif kind == "primary_menu" and self._add is not None and self._has_menu:
            self.open_menu()
        elif kind == "status" and self._on_placed is not None and self._placed():
            self._on_placed()
        elif kind == "builds_on" and self._builds_on_key is not None:
            self._scroll_to_builds_on()
        elif kind == "sql_action" and self._open_sql is not None:
            self._open_sql()
        elif kind == "action":
            action_id = msg.get("action")
            if action_id == "refine" and self._refine is not None:
                self._refine()
            elif action_id == "menu" and self._add is not None and self._has_menu:
                self.open_menu()
            elif action_id == "comment" and self._comment is not None and self._may_comment():
                self._comment()


__all__ = [
    "COPY_ROWS",
    "MAX_ROWS",
    "MENTION_PATTERN",
    "TABS",
    "AddTarget",
    "AddToMenu",
    "AnswerCard",
    "answer_kind",
    "answer_title",
    "asks",
    "card_time",
    "derive_title",
    "find_sql",
    "format_value",
    "frame_text",
    "humanize",
    "is_table_view",
    "shown_title",
    "sql_html",
    "table_html",
    "table_view_labels",
    "table_view_rows",
]
