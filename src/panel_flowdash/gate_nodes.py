"""Gates: nodes that let a decision control what runs downstream.

A gate passes its ``value`` input on while its decision clears a threshold,
and sends a :class:`~panel_flowdash.util.Skipped` in its place otherwise.
The graph never delivers a ``Skipped``: the nodes behind a closed gate keep
their last values, do not run, and are shown as skipped with the gate's
reason, as is everything downstream of them. So a cheap decision can sit in
front of an expensive summary, query or tool call.

- :class:`Gate` tests one probability of a decision over a whole result.
- :class:`Route` passes its value to the branch of the option a Choice picked.
- :class:`RowGate` splits the table of a per-row decision into the rows that
  pass, those that need review and those rejected.
- :class:`AnyOf` passes the first of its inputs no gate holds, so a node
  behind two gates runs when either is open; wiring two gates into one node's
  inputs instead needs both.

Two thresholds make a review band: a probability between ``review_from``
and ``threshold`` holds the branch until an editor approves or rejects it on
the gate's card. The verdict is stored with the dashboard as a labelled
example (the question, the probability and the answer the person gave) and
written to the audit log. When the decision could not be made (no model, a
limit, a failed provider), a Gate's or Route's failure policy applies: it
fails closed unless set to fail open. A Row gate rejects the rows that have
no decision.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import typing as t
import weakref

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.config_check import CheckWarning
from panel_flowdash.decisions import (
    DECISION_COLUMNS,
    FAILURE_POLICIES,
    QUESTION_ATTR,
    Decision,
    fraction,
    now,
    outcome,
    row_text,
)
from panel_flowdash.model_node import CONTEXT_KEY, ModelService
from panel_flowdash.registry import register
from panel_flowdash.ui.tokens import m
from panel_flowdash.util import Skipped, is_failure, is_skipped

logger = logging.getLogger(__name__)

#: How many outputs a Route has.
BRANCHES = 4

_CSS = """
:host { --fd-decision: #c2185b; }
.fd-gate { display: flex; flex-direction: column; gap: var(--fd-space-3, 8px); font-size: 0.875rem; }
.fd-gate-q { color: var(--mui-palette-text-secondary, #666); font-size: 0.8125rem; }
.fd-gate-state { display: inline-flex; align-items: center; gap: var(--fd-space-2, 4px); font-weight: 600; }
.fd-gate-state .material-icons { font-size: 1.25rem; }
.fd-gate-open { color: var(--mui-palette-success-main, #2e7d32); }
.fd-gate-closed { color: var(--mui-palette-text-secondary, #666); }
.fd-gate-review { color: var(--mui-palette-warning-dark, #b45309); }
.fd-gate-meter { position: relative; height: 8px; border-radius: 4px;
  background: color-mix(in srgb, var(--fd-decision) 14%, transparent); }
.fd-gate-meter > span { position: absolute; inset: 0 auto 0 0; border-radius: 4px;
  background: var(--fd-decision); }
.fd-gate-meter > i { position: absolute; top: -3px; bottom: -3px; width: 2px;
  background: var(--mui-palette-text-primary, #222); }
.fd-gate-text { font-size: 0.875rem; line-height: 1.43; overflow-wrap: anywhere; }
.fd-gate-meta { color: var(--mui-palette-text-secondary, #666); font-size: 0.75rem; }
.fd-review { border: 1px solid var(--mui-palette-warning-main, #ed6c02); border-radius: 8px;
  padding: 8px 12px;
  background: color-mix(in srgb, var(--mui-palette-warning-main, #ed6c02) 6%, transparent); }
"""


def _service(editor_ref) -> ModelService | None:
    editor = editor_ref() if editor_ref is not None else None
    service = editor.context.get(CONTEXT_KEY) if editor is not None else None
    return service if isinstance(service, ModelService) else None


class _GateBase(Viewer):
    """What every gate shares: the stored reviews and who may review."""

    skipped_text = param.String(
        default="",
        label="Line in reports when skipped",
        doc=(
            "What a report shows in place of a block the gate skipped. Empty: the "
            "gate's reason, e.g. 'Skipped: plausible p = 0.32 < 0.70'."
        ),
    )

    reviews = param.Dict(
        default={},
        precedence=-1,
        doc=(
            "The verdicts people gave on decisions that needed review, by decision "
            "(and row), stored with the dashboard as labelled examples."
        ),
        metadata={"flowdash": {"two_way": True, "agent": False}},
    )

    def __init__(self, **params):
        super().__init__(**params)
        from panel_flowdash.editor import current_dashboard

        editor = current_dashboard()
        self._editor = None if editor is None else weakref.ref(editor)

    @property
    def can_review(self) -> bool:
        """Whether the person may decide what needs review: anyone who may edit the dashboard."""
        editor = self._editor() if self._editor is not None else None
        return editor is not None and not editor.read_only

    def _skip(self, reason: str, kind: str = "skipped") -> Skipped:
        return Skipped(reason, report=self.skipped_text or None, kind=kind)

    def record_review(
        self,
        key: str,
        verdict: str,
        example: dict[str, t.Any] | None = None,
        audited: dict[str, t.Any] | None = None,
    ):
        """Record a person's *verdict* on what needed review under *key*, as a labelled example.

        The audit entry gets *audited*, or the example when it is None; a row
        gate passes the row's key in place of the row, which stays out of the log.
        """
        if not self.can_review:
            return
        service = _service(self._editor)
        person = service.user if service is not None else None
        entry = {"verdict": verdict, "by": person, "at": now(), **(example or {})}
        self.reviews = {**self.reviews, key: entry}
        if service is not None and service.audit is not None:
            try:
                service.audit("review", decision=verdict, details=audited or example or {})
            except Exception:
                logger.exception("Could not audit a review")


class _DecisionGate(_GateBase):
    """A gate over one decision about a whole input, with a policy for when it could not be made."""

    on_failure = param.Selector(
        default="closed",
        objects=FAILURE_POLICIES,
        label="When the decision fails",
        doc=(
            "When the decision could not be made (no model, a limit, a failed provider): "
            "skip what the gate holds (fail closed) or let it run (fail open)."
        ),
    )

    def _failure(self, decision: t.Any) -> str | None:
        """Return why *decision* cannot be used, None when it can."""
        if decision is None:
            return "no decision yet"
        if is_failure(decision):
            return "the decision failed"
        if not isinstance(decision, Decision):
            return "its input is not a decision"
        if decision.error:
            return decision.error.rstrip(".")
        return None


@register(
    page=False,
    component=True,
    title="Gate",
    icon="lock_open",
    tags=["model", "gate", "decision"],
    description=(
        "Passes its value on only while a decision clears a threshold; otherwise "
        "everything behind it is skipped and does not run."
    ),
    summary="Passes value on while its decision clears the threshold; otherwise what follows is skipped.",
    config=["option", "threshold", "review_from", "on_failure", "skipped_text", "reviews"],
    requires=[
        {"key": "decision", "label": "Decision", "type": "Decision", "blocking": False},
        {"key": "value", "label": "Value", "required": False, "blocking": False},
    ],
    provides=[{"key": "result", "label": "Value (when open)"}],
    handles_failures=["decision"],
    default_size={"height": 260},
)
class Gate(_DecisionGate):
    """Lets its value through while a decision's probability clears a threshold."""

    decision = param.Parameter(default=None, doc="The decision the gate tests.")

    value = param.Parameter(default=None, doc="What the gate passes on while it is open.")

    result = param.Parameter(default=None, doc="The value, or a Skipped while the gate is closed.")

    option = param.String(
        default="",
        label="Option",
        doc=(
            "The option whose probability is tested. Empty: yes for a yes-or-no "
            "question, otherwise the option the decision picked."
        ),
    )

    threshold = param.Number(
        default=0.7, bounds=(0, 1), label="Open at p ≥", doc="The probability the gate opens at."
    )

    review_from = param.Number(
        default=None,
        bounds=(0, 1),
        allow_None=True,
        label="Needs review from p ≥",
        doc=(
            "With a value below the threshold, a probability between the two holds the "
            "branch until an editor approves or rejects it. Empty: no review band."
        ),
    )

    state = param.Selector(
        default="closed",
        objects=["open", "closed", "review"],
        precedence=-1,
        doc="Whether the gate is open, closed or waiting for a review.",
    )

    reason = param.String(default="", precedence=-1, doc="Why the gate is in its state.")

    def __init__(self, **params):
        super().__init__(**params)
        self._view = pn.Column(margin=0, sizing_mode="stretch_width", stylesheets=[_CSS])
        self._evaluate()

    def _p(self, decision: Decision) -> tuple[str, float]:
        answer = decision.answer
        option = self.option.strip() or None
        if option is not None:
            match = next(
                (o for o in decision.question.options if o.lower() == option.lower()), None
            )
            option = match or option
        p = answer.p(option)
        label = option or ("p" if decision.question.kind == "noul" else f"p({answer.answer})")
        return (label if label == "p" else f"p({label})"), p

    @param.depends(
        "decision",
        "value",
        "option",
        "threshold",
        "review_from",
        "on_failure",
        "reviews",
        "skipped_text",
        watch=True,
    )
    def _evaluate(self):
        decision = self.decision
        failure = self._failure(decision)
        if failure is None and decision.per_row:
            failure = "the decision is per row: use a Row gate"
        if failure is None and decision.answer is None:
            failure = "no decision yet"
        if failure is not None:
            if self.on_failure == "open":
                self._set("open", f"Open: {failure}, and the gate fails open", self.value)
            else:
                reason = f"Skipped: {failure}"
                self._set("closed", reason, self._skip(reason))
            return
        label, p = self._p(decision)
        name = decision.name
        result = outcome(p, self.threshold, self.review_from)
        if result == "review":
            verdict = self.reviews.get(decision.key or "", {}).get("verdict")
            if verdict == "pass":
                result, why = "pass", " (approved)"
            elif verdict == "fail":
                result, why = "fail", " (rejected)"
            else:
                reason = (
                    f"Needs review: {name} {label} = {fraction(p)}, between "
                    f"{fraction(self.review_from)} and {fraction(self.threshold)}"
                )
                self._set("review", reason, self._skip(reason, kind="review"))
                return
        else:
            why = ""
        if result == "pass":
            reason = f"Open: {name} {label} = {fraction(p)} ≥ {fraction(self.threshold)}{why}"
            self._set("open", reason, self.value)
        else:
            reason = f"Skipped: {name} {label} = {fraction(p)} < {fraction(self.threshold)}{why}"
            self._set("closed", reason, self._skip(reason))

    def _set(self, state: str, reason: str, result: t.Any):
        self.param.update(state=state, reason=reason, result=result)
        self._render()

    def approve(self):
        """Open the gate for the decision under review, as a person's verdict."""
        self._review("pass")

    def reject(self):
        """Keep the gate closed for the decision under review, as a person's verdict."""
        self._review("fail")

    def _review(self, verdict: str):
        decision = self.decision
        if self.state != "review" or not isinstance(decision, Decision):
            return
        _label, p = self._p(decision)
        self.record_review(
            decision.key or "",
            verdict,
            {"question": decision.question.text, "answer": decision.answer.answer, "p": p},
        )

    def _render(self):
        decision = self.decision if isinstance(self.decision, Decision) else None
        icon, cls, title = {
            "open": ("lock_open", "fd-gate-open", "Open"),
            "closed": ("lock", "fd-gate-closed", "Closed"),
            "review": ("rate_review", "fd-gate-review", "Needs review"),
        }[self.state]
        parts = []
        if decision is not None:
            parts.append(f'<div class="fd-gate-q">{html.escape(decision.question.text)}</div>')
        parts.append(
            f'<span class="fd-gate-state {cls}" title="{html.escape(self.reason, quote=True)}">'
            f'<span class="material-icons" aria-hidden="true">{icon}</span>{title}</span>'
        )
        if decision is not None and decision.answer is not None and not decision.error:
            _label, p = self._p(decision)
            parts.append(
                f'<div class="fd-gate-meter" role="img" aria-label="p = {fraction(p)}, '
                f'threshold {fraction(self.threshold)}"><span style="width:{100 * p:.0f}%">'
                f'</span><i style="left:{100 * self.threshold:.0f}%"></i></div>'
            )
        if self.state != "review":
            # The review card says it otherwise.
            parts.append(f'<div class="fd-gate-meta">{html.escape(self.reason)}</div>')
        if decision is not None and not decision.error and decision.answer is not None:
            confidence = decision.answer.confidence
            meta = decision.caption() + (
                f" · confidence {fraction(confidence)}" if confidence is not None else ""
            )
            meta += f" · fails {self.on_failure}"
            parts.append(f'<div class="fd-gate-meta">{html.escape(meta)}</div>')
        objects: list[t.Any] = [
            pn.pane.HTML(
                f'<div class="fd-gate">{"".join(parts)}</div>',
                margin=0,
                sizing_mode="stretch_width",
                stylesheets=[_CSS],
            )
        ]
        if self.state == "review":
            actions = [("Reject", "error", self.reject), ("Approve", "success", self.approve)]
            objects.append(_review_card(self.reason, self.can_review, actions))
        self._view.objects = objects

    def __flowdash_preview__(self) -> str:
        """Return the gate's state and why, for its card on the canvas."""
        return self.reason

    def __panel__(self):
        """Return the question, the gate's state against its threshold, and the review card when it needs one."""
        return self._view


def _text(text: str, margin: tuple[int, ...]) -> pn.pane.HTML:
    """Return *text* escaped, since it holds cell values and option names (Typography renders markup)."""
    return pn.pane.HTML(
        f'<div class="fd-gate-text">{html.escape(text)}</div>',
        margin=margin,
        sizing_mode="stretch_width",
        stylesheets=[_CSS],
    )


def _review_card(
    reason: str, can_review: bool, actions: list[tuple[str, str, t.Callable[[], None]]]
) -> pn.Column:
    """Return the approval-card style band asking a person to decide a held decision.

    *actions* are the buttons, as ``(label, color, callback)``, shown only to
    someone who may review.
    """
    buttons = [
        pmui.Button(
            label=label,
            variant="outlined",
            color=color,
            size="small",
            on_click=lambda _e, f=callback: f(),
        )
        for label, color, callback in (actions if can_review else [])
    ]
    note = (
        "Your verdict is kept as a labelled example and written to the audit log."
        if can_review
        else "Waiting for an editor to approve or reject it."
    )
    return pn.Column(
        _text(reason, margin=(0, 0, 4, 0)),
        pmui.Typography(note, variant="caption", sx={"color": "text.secondary"}, margin=0),
        pn.Row(*buttons, margin=m(t=3)),
        css_classes=["fd-review"],
        stylesheets=[_CSS],
        margin=(4, 0),
        sizing_mode="stretch_width",
    )


def _check_route(config: dict, inputs: dict) -> CheckWarning | None:
    """Warn when the Choice wired into a Route has more options than the route has branches."""
    decision = inputs.get("decision")
    if not isinstance(decision, Decision) or len(decision.question.options) <= BRANCHES:
        return None
    extra = ", ".join(decision.question.options[BRANCHES:])
    return CheckWarning(
        f"The route has {BRANCHES} branches but the question has "
        f"{len(decision.question.options)} options: when {extra} is picked, the route "
        "applies its failure policy."
    )


@register(
    page=False,
    component=True,
    title="Route",
    icon="alt_route",
    tags=["model", "gate", "decision"],
    description=(
        "Passes its value to the branch of the option a Choice decision picked; the "
        "other branches are skipped and do not run."
    ),
    summary="Sends value to the branch a Choice decision picked; the others are skipped.",
    config=["min_p", "otherwise", "on_failure", "skipped_text", "reviews"],
    requires=[
        {"key": "decision", "label": "Decision", "type": "Decision", "blocking": False},
        {"key": "value", "label": "Value", "required": False, "blocking": False},
    ],
    provides=[{"key": f"branch_{i}", "label": f"Option {i}"} for i in range(1, BRANCHES + 1)],
    handles_failures=["decision"],
    check_config=_check_route,
    default_size={"height": 180},
)
class Route(_DecisionGate):
    """Sends its value down the branch of the option the decision picked: option *i* to ``branch_i``."""

    decision = param.Parameter(default=None, doc="The Choice decision that picks the branch.")

    value = param.Parameter(default=None, doc="What the chosen branch receives.")

    branch_1 = param.Parameter(default=None, doc="The value when the first option is picked.")
    branch_2 = param.Parameter(default=None, doc="The value when the second option is picked.")
    branch_3 = param.Parameter(default=None, doc="The value when the third option is picked.")
    branch_4 = param.Parameter(default=None, doc="The value when the fourth option is picked.")

    min_p = param.Number(
        default=0.6,
        bounds=(0, 1),
        label="Pick when top p ≥",
        doc="The probability the top option needs for its branch to run.",
    )

    otherwise = param.Selector(
        default="review",
        objects={"Needs review": "review", "Skip every branch": "skip"},
        label="Otherwise",
        doc="Below that probability: hold every branch for an editor to pick, or skip them all.",
    )

    chosen = param.String(default="", precedence=-1, doc="The option whose branch runs.")

    reason = param.String(default="", precedence=-1, doc="Why that branch runs, or none does.")

    def __init__(self, **params):
        super().__init__(**params)
        self._view = pn.Column(margin=0, sizing_mode="stretch_width", stylesheets=[_CSS])
        self._evaluate()

    @param.depends(
        "decision",
        "value",
        "min_p",
        "otherwise",
        "on_failure",
        "reviews",
        "skipped_text",
        watch=True,
    )
    def _evaluate(self):
        decision = self.decision
        failure = self._failure(decision)
        if failure is None and (decision.per_row or decision.answer is None):
            failure = "the decision is per row" if decision.per_row else "no decision yet"
        options = list(decision.question.options) if failure is None else []
        if failure is not None:
            if self.on_failure == "open":
                reason = f"Every branch runs: {failure}, and the route fails open"
                self._route(None, reason, everything=True)
            else:
                self._route(None, f"Skipped: {failure}")
            return
        answer = decision.answer
        top = answer.answer
        p = answer.p(top)
        if p < self.min_p:
            picked = self.reviews.get(decision.key or "", {}).get("verdict")
            if picked in options[:BRANCHES]:
                self._route(picked, f"Chosen: {picked} (picked in review)")
            elif self.otherwise == "review":
                reason = f"Needs review: {top} p = {fraction(p)} < {fraction(self.min_p)}"
                self._route(None, reason, kind="review")
            else:
                self._route(None, f"Skipped: {top} p = {fraction(p)} < {fraction(self.min_p)}")
            return
        if top not in options[:BRANCHES]:
            failure = f"the route has {BRANCHES} branches and option {top} has none"
            if self.on_failure == "open":
                reason = f"Every branch runs: {failure}, and the route fails open"
                self._route(None, reason, everything=True)
            else:
                self._route(None, f"Skipped: {failure}")
            return
        self._route(top, f"Chosen: {top} p = {fraction(p)}")

    def _route(self, chosen: str | None, reason: str, kind: str = "skipped", everything=False):
        decision = self.decision if isinstance(self.decision, Decision) else None
        options = list(decision.question.options) if decision is not None else []
        values = {}
        for i in range(1, BRANCHES + 1):
            option = options[i - 1] if i - 1 < len(options) else None
            if everything or (chosen is not None and option == chosen):
                values[f"branch_{i}"] = self.value
            elif chosen is not None and option is not None:
                p = decision.answer.p(option)
                values[f"branch_{i}"] = self._skip(
                    f"Not chosen: {option} p = {fraction(p)}", kind="not_chosen"
                )
            else:
                values[f"branch_{i}"] = self._skip(reason, kind=kind)
        self.param.update(chosen=chosen or "", reason=reason, **values)
        self._render(kind == "review")

    def pick(self, option: str):
        """Run the branch of *option* for the decision under review, as a person's verdict."""
        decision = self.decision
        if (
            not isinstance(decision, Decision)
            or option not in decision.question.options[:BRANCHES]
        ):
            return
        answer = decision.answer
        self.record_review(
            decision.key or "",
            option,
            {"question": decision.question.text, "answer": answer.answer, "p": answer.p()},
        )

    def _render(self, review: bool):
        decision = self.decision if isinstance(self.decision, Decision) else None
        lines = []
        if decision is not None and decision.answer is not None and not decision.error:
            for i, option in enumerate(decision.question.options[:BRANCHES], start=1):
                p = decision.answer.p(option)
                mark = "✓ " if option == self.chosen else ""
                lines.append(
                    f"<div>{mark}Option {i}: {html.escape(option)} · p = {fraction(p)}</div>"
                )
        lines.append(f'<div class="fd-gate-meta">{html.escape(self.reason)}</div>')
        objects: list[t.Any] = [
            pn.pane.HTML(
                f'<div class="fd-gate">{"".join(lines)}</div>',
                margin=0,
                sizing_mode="stretch_width",
                stylesheets=[_CSS],
            )
        ]
        if review and decision is not None:
            actions = [
                (option, "primary", lambda o=option: self.pick(o))
                for option in decision.question.options[:BRANCHES]
            ]
            objects.append(_review_card(self.reason, self.can_review, actions))
        self._view.objects = objects

    def __flowdash_preview__(self) -> str:
        """Return the branch chosen and why, for the route's card on the canvas."""
        return self.reason

    def __panel__(self):
        """Return each option's probability, the branch chosen and, when held, the options to pick from."""
        return self._view


def _row_key(text: str, column: str, question: str) -> str:
    """Return the key a verdict on a row is stored under: the row, the column tested and the question."""
    parts = json.dumps([question, column, text], ensure_ascii=False)
    return hashlib.sha256(parts.encode()).hexdigest()[:24]


@register(
    page=False,
    component=True,
    title="Row gate",
    icon="filter_alt",
    tags=["model", "gate", "decision", "table"],
    description=(
        "Divides a table with per-row decisions into the rows that pass a threshold, "
        "those that need review and those rejected."
    ),
    summary="Splits a table with per-row decisions into passed, review and rejected rows.",
    config=["column", "threshold", "review_from", "reviews"],
    requires=[
        {"key": "table", "label": "Table with decisions", "type": "DataFrame", "blocking": False}
    ],
    provides=[
        {"key": "passed", "label": "Passed", "type": "DataFrame"},
        {"key": "review", "label": "Needs review", "type": "DataFrame"},
        {"key": "rejected", "label": "Rejected", "type": "DataFrame"},
    ],
    default_size={"height": 260},
)
class RowGate(_GateBase):
    """Splits the rows of a per-row decision's table by the probability in one of its columns.

    It has no failure policy: a row without a probability is rejected, and
    when the decision could not be made the table, and so the split, keeps
    its last value.
    """

    table = param.Parameter(default=None, doc="The table a per-row decision added its columns to.")

    passed = param.Parameter(
        default=None, doc="The rows at or above the threshold, and approved ones."
    )

    review = param.Parameter(default=None, doc="The rows in the review band no one decided yet.")

    rejected = param.Parameter(default=None, doc="The rows below the band, and rejected ones.")

    column = param.String(
        default="",
        label="Probability column",
        doc=(
            "The column tested, e.g. p_yes. Empty: the first p_ column of the table, "
            "or for a Score the top level's."
        ),
    )

    threshold = param.Number(
        default=0.7, bounds=(0, 1), label="Pass at p ≥", doc="The probability a row passes at."
    )

    review_from = param.Number(
        default=0.5,
        bounds=(0, 1),
        allow_None=True,
        label="Needs review from p ≥",
        doc="Rows from here to the threshold wait for an editor. Empty: they are rejected.",
    )

    def __init__(self, **params):
        super().__init__(**params)
        self._view = pn.Column(margin=0, sizing_mode="stretch_width", stylesheets=[_CSS])
        self._evaluate()

    def _column(self, frame) -> str | None:
        if self.column and self.column in frame.columns:
            return self.column
        columns = [c for c in frame.columns if str(c).startswith("p_")]
        if not columns:
            return None
        # A Score's levels are lowest first: gate on its top level.
        return columns[-1] if "score" in frame.columns else columns[0]

    def _keys(self, frame, column: str) -> list[str]:
        """Return a key per row for its review verdict: the row without the decision's columns, under this column and question."""
        own = [c for c in frame.columns if not str(c).startswith("p_")]
        own = [c for c in own if c not in DECISION_COLUMNS]
        question = str(frame.attrs.get(QUESTION_ATTR, ""))
        return [_row_key(row_text(r), column, question) for r in frame[own].to_dict("records")]

    @param.depends("table", "column", "threshold", "review_from", "reviews", watch=True)
    def _evaluate(self):
        frame = self.table
        if frame is None or is_skipped(frame) or not hasattr(frame, "columns"):
            self.param.update(passed=None, review=None, rejected=None)
            self._render(None, [])
            return
        column = self._column(frame)
        if column is None:
            empty = frame.iloc[0:0]
            self.param.update(passed=empty, review=empty, rejected=frame)
            self._render("The table has no p_ column: connect a per-row decision's table.", [])
            return
        keys = self._keys(frame, column)
        outcomes = []
        for key, p in zip(keys, frame[column].astype(float).fillna(0.0), strict=True):
            result = outcome(p, self.threshold, self.review_from)
            verdict = self.reviews.get(key, {}).get("verdict") if result == "review" else None
            outcomes.append(verdict or result)
        mask = {o: [x == o for x in outcomes] for o in ("pass", "review", "fail")}
        self.param.update(
            passed=frame[mask["pass"]], review=frame[mask["review"]], rejected=frame[mask["fail"]]
        )
        held = [
            (key, frame.iloc[i], float(frame[column].iloc[i]))
            for i, key in enumerate(keys)
            if outcomes[i] == "review"
        ]
        counts = (
            f"{sum(mask['pass'])} passed · {sum(mask['review'])} need review · "
            f"{sum(mask['fail'])} rejected ({column} ≥ {fraction(self.threshold)})"
        )
        self._render(counts, held)

    def decide_row(self, key: str, verdict: str):
        """Pass (``"pass"``) or reject (``"fail"``) the row under review with *key*."""
        frame = self.table
        if frame is None or not hasattr(frame, "columns"):
            return
        column = self._column(frame)
        if column is None:
            return
        keys = self._keys(frame, column)
        if key not in keys:
            return
        row = frame.iloc[keys.index(key)]
        p, question = float(row[column]), frame.attrs.get(QUESTION_ATTR)
        self.record_review(
            key,
            verdict,
            {"item": row_text(row.to_dict()), "p": p, "column": column, "question": question},
            audited={"row": key, "p": p, "column": column, "question": question},
        )

    def _render(self, counts: str | None, held: list):
        objects: list[t.Any] = []
        if counts:
            objects.append(
                pn.pane.HTML(
                    f'<div class="fd-gate-meta">{html.escape(counts)}</div>',
                    margin=0,
                    sizing_mode="stretch_width",
                    stylesheets=[_CSS],
                )
            )
        if held:
            rows = []
            for key, row, p in held[:20]:
                first = next((str(v) for v in row.to_dict().values()), "")
                label = f"{first} · p = {fraction(p)}"
                actions = (
                    [
                        pmui.Button(
                            label="Reject",
                            size="small",
                            variant="text",
                            color="error",
                            on_click=lambda _e, k=key: self.decide_row(k, "fail"),
                        ),
                        pmui.Button(
                            label="Approve",
                            size="small",
                            variant="text",
                            color="success",
                            on_click=lambda _e, k=key: self.decide_row(k, "pass"),
                        ),
                    ]
                    if self.can_review
                    else []
                )
                rows.append(
                    pn.Row(
                        _text(label, margin=(4, 8, 4, 0)),
                        pn.layout.HSpacer(),
                        *actions,
                        margin=0,
                        sizing_mode="stretch_width",
                    )
                )
            note = (
                "Each verdict is kept as a labelled example and written to the audit log."
                if self.can_review
                else "Waiting for an editor to approve or reject these rows."
            )
            objects.append(
                pn.Column(
                    pmui.Typography(
                        f"Needs review: {len(held)} row{'s' if len(held) != 1 else ''}",
                        variant="subtitle2",
                        margin=0,
                    ),
                    *rows,
                    pmui.Typography(note, variant="caption", sx={"color": "text.secondary"}),
                    css_classes=["fd-review"],
                    stylesheets=[_CSS],
                    margin=(4, 0),
                    sizing_mode="stretch_width",
                )
            )
        self._view.objects = objects

    def __flowdash_preview__(self) -> str:
        """Return how many rows passed, wait for review and were rejected."""
        if self.passed is None:
            return "No table yet."
        return (
            f"{len(self.passed)} passed · {len(self.review)} need review · "
            f"{len(self.rejected)} rejected"
        )

    def __panel__(self):
        """Return the counts and the review queue of rows in the band."""
        return self._view


@register(
    page=False,
    component=True,
    title="Any of",
    icon="call_split",
    tags=["model", "gate"],
    description=(
        "Passes on the first of its inputs no gate holds, so what follows runs when "
        "any of the gates before it is open."
    ),
    summary="Passes on the first input no gate holds, an OR of gates.",
    requires=[
        {"key": "values", "label": "Values", "type": "list", "multiple": True, "blocking": False}
    ],
    provides=[{"key": "value", "label": "Value"}],
    default_size={"height": 80},
)
class AnyOf(Viewer):
    """The first input no gate holds; skipped only while every input is."""

    values = param.List(default=[], doc="The gated values; the graph leaves out skipped ones.")

    value = param.Parameter(default=None, doc="The first value no gate holds.")

    @param.depends("values", watch=True, on_init=True)
    def _pick(self):
        self.value = next((v for v in self.values if not is_skipped(v)), None)

    @param.depends("values")
    def _count(self):
        n = len(self.values)
        return f"{n} open input{'s' if n != 1 else ''}"

    def __panel__(self):
        """Return a line saying how many inputs are open."""
        return pmui.Typography(self._count, variant="body2", margin=0)


GATE_COMPONENTS = {
    "Models/Gate": Gate,
    "Models/Route": Route,
    "Models/Row gate": RowGate,
    "Models/Any of": AnyOf,
}

__all__ = ["GATE_COMPONENTS", "AnyOf", "Gate", "Route", "RowGate"]
