"""Shared chat turn components and column layout for live, restored and private turns.

Every chat turn (streamed live in :class:`~panel_flowdash.ui.chat_steps.AnswerChat`,
reopened from a saved chat, or rendered from a private :class:`~panel_flowdash.agent.chat_policy.ChatPolicy`)
uses these helpers so question bubbles, step summaries, answer prose, cards,
accordions and notices share one left edge, one right edge and one component tree.
"""

from __future__ import annotations

import math
import re
import typing as t
from collections.abc import Mapping, Sequence
from datetime import datetime

import panel as pn

# Host-provided turn views may use either Panel's base Column or pn.ui.Column.
from panel.layout import Column as _PanelColumn
from panel.pane.markup import HTMLBasePane
from panel.viewable import Viewable
from panel_agents import StepList
from panel_agents.components.step_list import StepItem
from panel_agents.security import untrusted_markdown

from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.tokens import m

#: Default Bokeh horizontal margin stripped from direct children of vertical turn columns.
_DEFAULT_MARGIN = (5, 10)

#: Column layout classes whose direct vertical children share the turn's left/right edges.
_VERTICAL_COLUMNS = (_PanelColumn, pn.ui.Column)

#: Padding-inline used by the chat column on chat pages vs compact panels.
CHAT_GUTTER_CSS = "var(--fd-gutter, 16px)"
COMPACT_GUTTER_CSS = "var(--fd-space-4, 12px)"


def is_valid_turn_timestamp(value: t.Any) -> bool:
    """Return whether *value* is an accepted timestamp type and value for a resolved turn."""
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (datetime, str)):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    return False


def parse_turn_timestamp(value: datetime | float | int | str | None) -> datetime | None:
    """Coerce a stored ISO string, epoch float or datetime into a local ``datetime``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value
        try:
            return value.astimezone()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value).astimezone()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).astimezone()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def turn_column_styles(column_width: int | None = None) -> dict[str, str]:
    """Return the shared horizontal gutter styles for a chat feed, composer or private turn slot."""
    gutter = CHAT_GUTTER_CSS if column_width else COMPACT_GUTTER_CSS
    return {
        "padding-left": gutter,
        "padding-right": gutter,
        "box-sizing": "border-box",
    }


def apply_turn_message_defaults(
    params: dict[str, t.Any], *, column_width: int | None = None
) -> dict[str, t.Any]:
    """Apply FlowDash's shared turn margin, centered class and stylesheet to ``ChatMessage`` params."""
    params["margin"] = m(2, 0)
    classes = list(params.get("css_classes") or [])
    if column_width and "fd-turn-centered" not in classes:
        classes.append("fd-turn-centered")
    params["css_classes"] = classes
    sheets = list(params.get("stylesheets") or [])
    turn_sheet = stylesheet("chat-turn")
    if turn_sheet not in sheets:
        sheets.insert(0, turn_sheet)
    params["stylesheets"] = sheets
    return params


def turn_message_params(
    *,
    user: str,
    placement: t.Literal["left", "right"] = "left",
    timestamp: datetime | float | int | str | None = None,
    compact: bool = False,
    column_width: int | None = None,
    css_classes: t.Iterable[str] = (),
    stylesheets: t.Iterable[str] = (),
    **extra: t.Any,
) -> dict[str, t.Any]:
    """Return ``pn.ui.ChatMessage`` parameters matching FlowDash's one-column turn layout."""
    params: dict[str, t.Any] = {
        "user": user,
        "placement": placement,
        "show_avatar": False,
        "show_user": False,
        "show_reaction_icons": False,
        "show_copy_icon": False,
        "show_edit_icon": False,
        "show_timestamp": not compact,
        "sizing_mode": "stretch_width",
        "css_classes": list(css_classes),
        "stylesheets": list(stylesheets),
    }
    apply_turn_message_defaults(params, column_width=column_width)
    if column_width:
        params["max_width"] = column_width
        params["align"] = "center"
    parsed = parse_turn_timestamp(timestamp)
    if parsed is not None:
        params["timestamp"] = parsed
    params.update(extra)
    return params


def style_question_message(
    message: pn.ui.ChatMessage, *, follow_up: bool = False
) -> pn.ui.ChatMessage:
    """Apply the shared question-bubble classes and stylesheets to a user ``ChatMessage``."""
    classes = list(message.css_classes)
    for cls in ("fd-question", *(["fd-follow-up"] if follow_up else [])):
        if cls not in classes:
            classes.append(cls)
    sheets = list(message.stylesheets)
    for name in ("chat-turn", "follow-up"):
        sheet = stylesheet(name)
        if sheet not in sheets:
            sheets.append(sheet)
    message.param.update(css_classes=classes, stylesheets=sheets, margin=m(2, 0))
    return message


def style_answer_message(message: pn.ui.ChatMessage) -> pn.ui.ChatMessage:
    """Align a left-aligned assistant text ``ChatMessage`` flush with the chat column."""
    classes = list(message.css_classes)
    if "fd-turn-answer" not in classes:
        classes.append("fd-turn-answer")
    sheets = list(message.stylesheets)
    turn_sheet = stylesheet("chat-turn")
    if turn_sheet not in sheets:
        sheets.append(turn_sheet)
    message.param.update(css_classes=classes, stylesheets=sheets, margin=m(2, 0))
    pane = message.object
    if isinstance(pane, HTMLBasePane):
        pane_classes = list(pane.css_classes)
        for cls in ("message", "fd-turn-markdown"):
            if cls not in pane_classes:
                pane_classes.append(cls)
        pane.param.update(
            margin=m(2, 0),
            css_classes=pane_classes,
            stylesheets=[
                *pane.stylesheets,
                *([] if turn_sheet in pane.stylesheets else [turn_sheet]),
            ],
        )
    return message


def question_message(
    text: str,
    *,
    timestamp: datetime | float | int | str | None = None,
    user: str = "You",
    column_width: int | None = None,
    follow_up: bool = False,
) -> pn.ui.ChatMessage:
    """Build a right-aligned user question bubble with timestamp matching live turns."""
    pane = untrusted_markdown(text)
    message = pn.ui.ChatMessage(
        pane,
        **turn_message_params(
            user=user,
            placement="right",
            timestamp=timestamp,
            compact=False,
            column_width=column_width,
        ),
    )
    return style_question_message(message, follow_up=follow_up)


def _valid_step_metric(value: t.Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float)) and math.isfinite(value)


def coerce_steps(steps: t.Any) -> list[dict[str, t.Any]]:
    """Validate and normalize turn steps with :meth:`StepItem.coerce`.

    Raises ``TypeError`` or ``ValueError`` for non-sequences, unsupported
    entries, invalid statuses, or non-finite/boolean timing fields.
    """
    if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
        raise TypeError("Steps must be a sequence of step labels, StepItems or mappings.")
    normalized: list[dict[str, t.Any]] = []
    for index, item in enumerate(steps):
        if isinstance(item, str):
            label = item.strip()
            if label:
                normalized.append({"id": f"step-{index}", "status": "success", "label": label})
            continue
        if isinstance(item, StepItem):
            if not (_valid_step_metric(item.duration) and _valid_step_metric(item.started)):
                raise ValueError("Step timing fields must be finite numbers.")
            coerced_item = item
        elif isinstance(item, Mapping):
            if isinstance(item.get("duration"), bool) or isinstance(item.get("started"), bool):
                raise TypeError("Step timing fields cannot be booleans.")
            coerced_item = StepItem.coerce(item)
            if not (
                _valid_step_metric(coerced_item.duration)
                and _valid_step_metric(coerced_item.started)
            ):
                raise ValueError("Step timing fields must be finite numbers.")
        else:
            raise TypeError(f"Unsupported step entry type: {type(item).__name__}.")
        coerced = coerced_item.to_dict()
        if not any(
            str(coerced.get(field) or "").strip()
            for field in ("label", "detail", "error", "approval", "code", "action_label")
        ):
            continue
        if not coerced.get("id"):
            coerced["id"] = f"step-{index}"
        normalized.append(coerced)
    return normalized


def _normalize_steps(
    steps: Sequence[t.Any] | None,
) -> list[dict[str, t.Any]]:
    if steps is None:
        return []
    return coerce_steps(steps)


def _as_clause(text: str) -> str:
    # Lowers a leading capital, but not one starting an acronym or a name such as "SQL".
    return text[0].lower() + text[1:] if re.match(r"[A-Z][a-z]", text) else text


def steps_message(
    summary: str | None = None,
    *,
    steps: Sequence[t.Any] = (),
    status: str = "success",
    duration: float | None = None,
    open: bool = False,
    user: str = "Ask",
    column_width: int | None = None,
) -> pn.ui.ChatMessage:
    """Build a collapsed ``StepList`` block wrapped in the same ``ChatMessage`` as live turns."""
    step_dicts = _normalize_steps(steps)
    heading = (summary or "").strip()
    if not heading and step_dicts:
        # StepList reads the heading as a clause after the time and step count.
        labels = [_as_clause(s["label"]) for s in step_dicts if s.get("label")]
        heading = ", ".join(labels) if len(labels) <= 3 else f"{labels[0]} and more"
    view = StepList(
        summary=heading,
        status=status,
        open=open,
        duration=duration,
        steps=step_dicts,
        show_trace=False,
    )
    return pn.ui.ChatMessage(
        view,
        **turn_message_params(
            user=user,
            placement="left",
            compact=True,
            column_width=column_width,
            css_classes=("fd-what-i-did-message",),
        ),
    )


def answer_message(
    text: str,
    *,
    timestamp: datetime | float | int | str | None = None,
    user: str = "Ask",
    column_width: int | None = None,
    css_classes: t.Iterable[str] = (),
) -> pn.ui.ChatMessage:
    """Build a left-aligned answer prose message flush with the chat column."""
    pane = untrusted_markdown(text, sizing_mode="stretch_width", margin=m(2, 0))
    message = pn.ui.ChatMessage(
        pane,
        **turn_message_params(
            user=user,
            placement="left",
            timestamp=timestamp,
            compact=True,
            column_width=column_width,
            css_classes=css_classes,
        ),
    )
    return style_answer_message(message)


def _strip_default_horizontal_margin(obj: Viewable) -> None:
    """Align vertical children of host-supplied turn views with the chat column edges.

    Panel panes and widgets default to ``margin=(5, 10)`` while layouts like
    ``FlexBox`` and ``Accordion`` default to ``margin=0``. Clearing untouched
    horizontal margins on direct vertical children of Columns aligns paragraphs,
    badges, accordions, notices and captions on one left and right edge without
    disturbing spacing inside horizontal Rows or cards.
    """
    if isinstance(obj, _VERTICAL_COLUMNS):
        if getattr(obj, "margin", None) == _DEFAULT_MARGIN:
            obj.margin = m(2, 0)
        if obj.sizing_mode is None and obj.width is None:
            obj.sizing_mode = "stretch_width"
        if "min_width" in obj.param and obj.min_width is None:
            obj.min_width = 0
        for child in obj.objects:
            if isinstance(child, _VERTICAL_COLUMNS):
                _strip_default_horizontal_margin(child)
            elif isinstance(child, Viewable):
                if getattr(child, "margin", None) == _DEFAULT_MARGIN:
                    child.margin = m(2, 0)
                if isinstance(child, HTMLBasePane):
                    classes = list(child.css_classes)
                    for cls in ("message", "fd-turn-markdown"):
                        if cls not in classes:
                            classes.append(cls)
                    child.css_classes = classes
    elif isinstance(obj, Viewable):
        if getattr(obj, "margin", None) == _DEFAULT_MARGIN:
            obj.margin = m(2, 0)
        if isinstance(obj, HTMLBasePane):
            classes = list(obj.css_classes)
            for cls in ("message", "fd-turn-markdown"):
                if cls not in classes:
                    classes.append(cls)
            obj.css_classes = classes


def view_message(
    view: Viewable,
    *,
    user: str = "Ask",
    column_width: int | None = None,
    css_classes: t.Iterable[str] = (),
) -> pn.ui.ChatMessage:
    """Wrap a host-provided answer view (cards, citations, sources) in a column-aligned message."""
    _strip_default_horizontal_margin(view)
    return pn.ui.ChatMessage(
        view,
        **turn_message_params(
            user=user,
            placement="left",
            compact=True,
            column_width=column_width,
            css_classes=("fd-turn-view", *css_classes),
        ),
    )


def unavailable_turn_view(
    *,
    column_width: int | None = None,
    follow_up: bool = False,
) -> pn.ui.Column:
    """Render an unavailable private turn inside the same turn container as live turns."""
    note = pn.ui.Typography(
        "Private answer unavailable",
        variant="body2",
        margin=m(2, 0),
        sx={"color": "text.secondary"},
    )
    classes = ["fd-unavailable-turn", *(["fd-follow-up"] if follow_up else [])]
    sheets = [stylesheet("follow-up")] if follow_up else []
    message = pn.ui.ChatMessage(
        note,
        **turn_message_params(
            user="Ask",
            placement="left",
            compact=True,
            column_width=column_width,
            css_classes=classes,
            stylesheets=sheets,
        ),
    )
    return pn.ui.Column(
        message,
        sizing_mode="stretch_width",
        min_width=0,
        margin=0,
        css_classes=["fd-chat-turn", "fd-chat-turn-unavailable"],
    )


def render_turn(
    *,
    question: str | None = None,
    answer: str | None = None,
    view: Viewable | None = None,
    steps: Sequence[t.Any] = (),
    summary: str | None = None,
    timestamp: datetime | float | int | str | None = None,
    follow_up: bool = False,
    column_width: int | None = None,
    progress: str | None = None,
    on_cancel: t.Callable[[t.Any], t.Any] | None = None,
    unavailable: bool = False,
) -> pn.ui.Column:
    """Render one chat turn through the same ``ChatMessage`` and ``StepList`` components as live turns."""
    if unavailable:
        return unavailable_turn_view(column_width=column_width, follow_up=follow_up)
    parts: list[Viewable] = []
    if question:
        parts.append(
            question_message(
                question,
                timestamp=timestamp,
                column_width=column_width,
                follow_up=follow_up,
            )
        )
    if progress is not None:
        progress_pane = untrusted_markdown(progress, margin=0)
        row_items: list[Viewable] = [progress_pane]
        if on_cancel is not None:
            cancel = pn.ui.Button(label="Cancel", variant="text", size="small", margin=0)
            cancel.on_click(on_cancel)
            row_items.append(cancel)
        progress_row = pn.ui.Row(
            *row_items,
            sizing_mode="stretch_width",
            align="center",
            margin=m(2, 0),
            styles={"align-items": "center", "gap": "var(--fd-space-3, 8px)"},
        )
        parts.append(
            pn.ui.ChatMessage(
                progress_row,
                **turn_message_params(
                    user="Ask",
                    placement="left",
                    compact=True,
                    column_width=column_width,
                    css_classes=("fd-turn-progress",),
                ),
            )
        )
    else:
        step_dicts = _normalize_steps(steps)
        clean_summary = (summary or "").strip()
        if clean_summary or step_dicts:
            parts.append(
                steps_message(
                    summary=clean_summary,
                    steps=step_dicts,
                    open=False,
                    column_width=column_width,
                )
            )
        if answer:
            parts.append(
                answer_message(
                    answer,
                    timestamp=timestamp,
                    column_width=column_width,
                )
            )
        if view is not None:
            parts.append(
                view_message(
                    view,
                    column_width=column_width,
                )
            )
    return pn.ui.Column(
        *parts,
        sizing_mode="stretch_width",
        min_width=0,
        margin=0,
        css_classes=["fd-chat-turn"],
    )


__all__ = [
    "CHAT_GUTTER_CSS",
    "COMPACT_GUTTER_CSS",
    "answer_message",
    "apply_turn_message_defaults",
    "coerce_steps",
    "is_valid_turn_timestamp",
    "parse_turn_timestamp",
    "question_message",
    "render_turn",
    "steps_message",
    "style_answer_message",
    "style_question_message",
    "turn_column_styles",
    "turn_message_params",
    "unavailable_turn_view",
    "view_message",
]
