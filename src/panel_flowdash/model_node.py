"""Model nodes: a call to a configured model as a node of the dashboard's graph.

A Model node reads a table, a chart and text from its inputs, fills a prompt
template with them and asks a model, publishing the answer on its ``text``
output, which a text tile or a report reads like any other value
(``{{ summary.text }}``). In *Summarize* mode the answer is prose; in *Decide*
mode it is a typed decision (see :mod:`panel_flowdash.decisions`) about the
inputs as a whole or about every row of a table, published on ``decision``
(for the gates of :mod:`panel_flowdash.gate_nodes`) and, per row, as columns
added to the table on ``table``. Per-row answers are cached by row, so a
filter change only asks about rows not seen before.

The answer is cached by a hash of the message sent (the prompt filled with as
much of the inputs as the sharing level and any masking let through) and the
model, and stored with the dashboard, so a dashboard or report reopens without
asking again. When the inputs change, the node's refresh policy decides
what happens: *manual* keeps the answer, marked stale, until someone
regenerates it; *on change* asks again once the inputs settle; *when shown*
does the same, but only while the node's tile or report block is on screen.

Requests go through the models configured for the app (``ai.models`` in the
project file), with their monthly and per-person limits and fallbacks, and are
counted in the same usage ledger as the assistant's. A node also has a cap per
run. Only people who may edit the dashboard run a node, unless its
``viewers_run_models`` setting lets viewers spend too.

The app hands the node its models through the editor's context, under
:data:`CONTEXT_KEY`; an embedder can do the same with a :class:`ModelService`
of their own::

    editor = FlowDash(components, context={CONTEXT_KEY: ModelService(entries)})
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import html
import json
import logging
import math
import re
import typing as t
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.ai import ModelEntry, UsageLedger, check_cost, model_object, select_model
from panel_flowdash.decisions import (
    DEFAULT_INSTRUCTIONS,
    KINDS,
    QUESTION_ATTR,
    TOKENS_PER_ITEM,
    Answer,
    Decision,
    DecisionContext,
    DecisionRequest,
    Question,
    answer_key,
    cached_answer,
    call_provider,
    column_clash,
    decision_columns,
    decision_identity,
    llm_decide,
    provider_calibrated,
    provider_label,
    remember_answer,
    row_text,
    takes_context,
)
from panel_flowdash.registry import register
from panel_flowdash.text_components import MultilineText
from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, CompiledJSComponent, stylesheet
from panel_flowdash.ui.text import escape_markdown, markdown_pane
from panel_flowdash.util import is_failure

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity

logger = logging.getLogger(__name__)

#: The key of the editor's ``context`` that holds the session's :class:`ModelService`.
CONTEXT_KEY = "flowdash.models"

MODES = {"Summarize": "summarize", "Decide": "decide"}
REFRESH = {"Manual": "manual", "On change": "on_change", "When shown": "when_shown"}
SHARING = {
    "Aggregates + 20-row sample": "sample",
    "Schema only": "schema",
    "Nothing": "none",
}
SAMPLE_ROWS = 20
#: Seconds the inputs of an *on change* node must stay the same before it asks again.
DEBOUNCE = 2.0
#: Output tokens assumed when estimating a run whose model sets no ``max_tokens``.
ESTIMATED_OUTPUT_TOKENS = 400
_CACHE_SIZE = 256
_MAX_TEXT = 20_000
_MAX_CHART_SPEC = 8_000
_PLACEHOLDER = re.compile(r"\{\{\s*(data|chart|context)(?:\.([^}\s]+))?\s*\}\}")
_CONTEXT_PLACEHOLDER = re.compile(r"\{\{\s*context\s*\}\}")
INPUTS = ("data", "chart", "context")

INSTRUCTIONS = {
    "summarize": (
        "You summarize data for a dashboard. Answer with the summary only, in plain prose "
        "without headings, and use only numbers that are in the data you are given. When "
        "the data does not support the summary asked for, say so in one sentence."
    ),
    "decide": DEFAULT_INSTRUCTIONS,
}

DEFAULT_PROMPT = "Summarize {{ data }} in three sentences, naming the largest values."
DEFAULT_QUESTION = "Is this a plausible drug target?"


class ModelRefused(Exception):
    """A model node may not run: no model, a limit or the cap was reached, or the person may not."""


@dataclass(frozen=True)
class ModelResult:
    """What a model node's run produced, as stored with the dashboard."""

    text: str
    key: str
    model: str
    label: str
    at: str
    cost: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    note: str | None = None
    decision: Mapping[str, t.Any] | None = None

    def to_data(self) -> dict[str, t.Any]:
        """Return the result as JSON-ready data."""
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_data(cls, data: t.Any) -> ModelResult | None:
        """Return the result stored as *data*, None when it is not one."""
        if not isinstance(data, Mapping):
            return None
        try:
            return cls(
                text=str(data["text"]),
                key=str(data["key"]),
                model=str(data["model"]),
                label=str(data.get("label") or data["model"]),
                at=str(data["at"]),
                cost=None if data.get("cost") is None else float(data["cost"]),
                input_tokens=data.get("input_tokens"),
                output_tokens=data.get("output_tokens"),
                note=data.get("note"),
                decision=data.get("decision")
                if isinstance(data.get("decision"), Mapping)
                else None,
            )
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def time(self) -> str:
        """Return when the result was generated, as HH:MM in local time."""
        try:
            return dt.datetime.fromisoformat(self.at).astimezone().strftime("%H:%M")
        except ValueError:
            return self.at

    def caption(self) -> str:
        """Return the line saying which model generated the text, when, and what it cost."""
        parts = [f"Generated by {self.label} from data as of {self.time}"]
        if self.input_tokens is not None and self.output_tokens is not None:
            parts.append(f"{self.input_tokens:,} in")
            parts.append(f"{self.output_tokens:,} out")
        if self.cost is not None:
            parts.append(dollars(self.cost))
        return " · ".join(parts)


def dollars(amount: float) -> str:
    """Return *amount* US dollars, in cents, or to two significant digits below a cent."""
    if amount == 0 or amount >= 0.01:
        return f"${amount:,.2f}"
    digits = 1 - math.floor(math.log10(amount))
    return f"${amount:.{digits}f}".rstrip("0")


# --------------------------------------------------------------------------
# What the model sees
# --------------------------------------------------------------------------


def _is_frame(value: t.Any) -> bool:
    return hasattr(value, "columns") and hasattr(value, "dtypes") and hasattr(value, "head")


def _schema(df: t.Any) -> str:
    columns = ", ".join(f"{name} ({dtype})" for name, dtype in df.dtypes.astype(str).items())
    return f"{len(df):,} rows; columns: {columns}"


def _aggregates(df: t.Any) -> str:
    try:
        described = df.describe(include="all").transpose()
    except (ValueError, TypeError):
        return ""
    keep = [c for c in ("count", "unique", "top", "mean", "min", "50%", "max") if c in described]
    return described[keep].to_csv(float_format="%.6g")


def frame_text(df: t.Any, sharing: str) -> str:
    """Return what the model sees of the table *df* at the *sharing* level."""
    if sharing == "none":
        return "(The table's contents are not shared with you.)"
    parts = [_schema(df)]
    if sharing == "sample":
        aggregates = _aggregates(df)
        if aggregates:
            parts.append("Aggregates per column:\n" + aggregates.strip())
        rows = df.head(SAMPLE_ROWS)
        label = "All rows" if len(df) <= SAMPLE_ROWS else f"The first {len(rows)} rows"
        parts.append(f"{label}:\n" + rows.to_csv(index=False, float_format="%.6g").strip())
    return "\n".join(parts)


#: Keys of a chart spec that hold its rows (Vega-Lite's ``datasets`` and inline
#: ``values``, Plotly's binary arrays and ``customdata``) or a theme, never sent.
_CHART_DATA_KEYS = frozenset({"datasets", "values", "bdata", "customdata", "template"})
_SCALARS = (str, int, float, bool)


def _strip_chart_data(value: t.Any) -> t.Any:
    """Return a chart spec without its data: no datasets, inline values or arrays of values.

    Lists of plain values are dropped wholesale, since in a spec they are
    almost always data (Plotly's ``x`` and ``y``, a scale's domain); lists of
    objects (layers, traces, tooltips) are kept and stripped in turn.
    """
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if key in _CHART_DATA_KEYS:
                continue
            if key == "data" and isinstance(item, Mapping):
                item = {k: v for k, v in item.items() if k == "name"}
            stripped = _strip_chart_data(item)
            if stripped is not None:
                out[key] = stripped
        return out
    if isinstance(value, (list, tuple)):
        if not all(isinstance(item, Mapping) for item in value):
            return None
        return [_strip_chart_data(item) for item in value]
    return value if isinstance(value, _SCALARS) else None


def _chart_spec(chart: t.Any) -> Mapping | None:
    if isinstance(chart, Mapping):
        return chart
    if callable(getattr(chart, "to_dict", None)) and not _is_frame(chart):
        with contextlib.suppress(Exception):
            spec = chart.to_dict()
            return spec if isinstance(spec, Mapping) else None
    return None


def chart_data(chart: t.Any) -> t.Any:
    """Return the table a chart draws, None when it has none that can be read."""
    spec = _chart_spec(chart)
    if spec is None:
        with contextlib.suppress(Exception):
            frame = chart.dframe() if hasattr(chart, "dframe") else getattr(chart, "data", None)
            return frame if _is_frame(frame) else None
        return None
    data = spec.get("data")
    values = None
    if isinstance(data, Mapping):
        values = data.get("values")
        datasets = spec.get("datasets")
        if values is None and isinstance(datasets, Mapping) and datasets:
            values = datasets.get(data.get("name"))
    if not isinstance(values, list):
        return None
    with contextlib.suppress(Exception):
        import pandas as pd

        return pd.DataFrame(values)
    return None


def chart_text(chart: t.Any, sharing: str, data: t.Any = None) -> str:
    """Return what the model sees of a chart at the *sharing* level.

    At ``none`` only what kind of chart it is. Otherwise its spec without any
    data in it, plus its table *data* (as :func:`chart_data` reads it, after
    masking) at the same level as a table input.
    """
    from panel_flowdash.ui.node_preview import describe_object

    spec = _chart_spec(chart)
    kind = describe_object(chart)
    if sharing == "none":
        return (
            f"Chart: {kind or type(chart).__name__} (its spec and data are not shared with you.)"
        )
    parts = []
    if spec is not None:
        text = json.dumps(_strip_chart_data(spec), default=str)
        if len(text) > _MAX_CHART_SPEC:
            text = text[:_MAX_CHART_SPEC] + "…"
        parts.append(f"Chart spec, without its data: {text}")
    else:
        parts.append(f"Chart: {kind or type(chart).__name__}")
    if data is not None:
        parts.append("Its data. " + frame_text(data, sharing))
    return "\n".join(parts)


def input_text(port: str, value: t.Any, sharing: str) -> str:
    """Return what the model sees of the value of input *port*.

    Text is sent in full unless the level is ``none``; any other value that
    is not a table or chart is sent only at ``sample``.
    """
    if port == "context":
        return str(value)[:_MAX_TEXT] if sharing != "none" else _WITHHELD
    if port == "chart":
        return chart_text(value, sharing)
    if _is_frame(value):
        return frame_text(value, sharing)
    return str(value)[:_MAX_TEXT] if sharing == "sample" else _WITHHELD


_WITHHELD = "(Not shared with you.)"


def fill_prompt(template: str, inputs: Mapping[str, t.Any], sharing: str = "sample") -> str:
    """Return *template* with its ``{{ data }}``, ``{{ data.column }}``, ``{{ chart }}`` and ``{{ context }}`` filled.

    A table or chart placeholder names what it refers to, which follows the
    prompt in the message; a text placeholder is the text itself, unless the
    sharing level is ``none``.
    """

    def replace(match: re.Match) -> str:
        port, key = match.group(1), match.group(2)
        if inputs.get(port) is None:
            return f"(no {port})"
        if port == "context":
            return str(inputs[port])[:_MAX_TEXT] if sharing != "none" else _WITHHELD
        name = "the table" if port == "data" else "the chart"
        return f"the column `{key}` of {name}" if key else name

    return _PLACEHOLDER.sub(replace, template)


def build_message(
    template: str,
    inputs: Mapping[str, t.Any],
    sharing: str,
    mask: Callable[[t.Any, str], t.Any] | None = None,
) -> str:
    """Return the message a model node sends: its filled prompt, then each connected input.

    *mask* is applied to each table before it is shared: the ``data`` input
    and the table a chart draws.
    """
    parts = [fill_prompt(template, inputs, sharing).strip()]
    titles = {"data": "The table", "chart": "The chart", "context": "The text"}
    for port in INPUTS:
        value = inputs.get(port)
        # Text the prompt already quotes is not sent twice.
        if value is None or (port == "context" and _CONTEXT_PLACEHOLDER.search(template)):
            continue
        if port == "chart":
            data = chart_data(value) if sharing != "none" else None
            if data is not None and mask is not None:
                data = mask(data, sharing)
            text = chart_text(value, sharing, data)
        else:
            if port == "data" and mask is not None and sharing != "none" and _is_frame(value):
                value = mask(value, sharing)
            text = input_text(port, value, sharing)
        parts.append(f"## {titles[port]}\n{text}")
    return "\n\n".join(parts)


def cache_key(mode: str, model: str | None, message: str) -> str:
    """Return the key a model node's answer is cached and stored under.

    It is a hash of the mode, the model and the message as sent, so it
    covers the prompt, the sharing level and whatever masking left of the
    inputs, and two people who would send different messages never share
    an answer.
    """
    parts = {"mode": mode, "model": model, "message": message}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


# --------------------------------------------------------------------------
# Running a model
# --------------------------------------------------------------------------


def _tokens(usage: t.Any, name: str) -> int | None:
    value = usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name, None)
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def response_cost(response: t.Any) -> float | None:
    """Return what a pydantic-ai model response cost in US dollars, None when unknown."""
    cost = getattr(getattr(response, "usage", None), "cost", None)
    if cost is not None:
        return float(cost)
    try:
        return float(response.cost().total_price)
    except Exception:
        return None


def response_costs(response: t.Any) -> Iterator[float | None]:
    """Include failed attempts attached to the answer rather than sent as separate messages."""
    for attempt in getattr(response, "failed_attempts", None) or ():
        yield response_cost(attempt)
    yield response_cost(response)


def result_cost(result: t.Any) -> float | None:
    """Count known charges across provider retries and validation retries."""
    from pydantic_ai.messages import ModelResponse

    costs = []
    for message in result.new_messages():
        if not isinstance(message, ModelResponse):
            continue
        for cost in response_costs(message):
            if cost is not None:
                check_cost(cost)
                costs.append(cost)
    return sum(costs) if costs else None


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> float | None:
    """Return about what a request of so many tokens to *model_id* costs, None when its price is unknown."""
    try:
        from genai_prices import Usage, calc_price
    except ImportError:
        return None
    provider, _, name = model_id.partition(":")
    try:
        price = calc_price(
            Usage(input_tokens=input_tokens, output_tokens=output_tokens),
            model_ref=name or model_id,
            provider_id=provider or None,
        )
    except Exception:
        return None
    return float(price.total_price)


_CACHE: OrderedDict[tuple[str, str], ModelResult] = OrderedDict()


def cached(key: str, scope: str | None = "") -> ModelResult | None:
    """Return the answer cached under *key* for *scope* in this process, None if there is none.

    *scope* says whom the answer was for (see :meth:`ModelService.cache_scope`);
    None reads nothing.
    """
    if scope is None:
        return None
    result = _CACHE.get((scope, key))
    if result is not None:
        _CACHE.move_to_end((scope, key))
    return result


def remember(result: ModelResult, scope: str | None = "") -> None:
    """Cache *result* under its key for the nodes of this process asking for *scope*; None keeps nothing."""
    if scope is None:
        return
    _CACHE[(scope, result.key)] = result
    _CACHE.move_to_end((scope, result.key))
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)


@dataclass
class ModelService:
    """The models a session's model nodes may ask, the ledger counting their spend, and who asks.

    Parameters
    ----------
    entries
        The configured models by id (see :mod:`panel_flowdash.ai`), whose
        limits and fallbacks apply.
    ai
        The project file's ``ai`` section, for the providers' keys.
    ledger
        Where spend is counted; None counts nothing and applies no limits.
    user
        Who asks, for the per-person limits.
    default
        The model a new node starts on.
    identity
        Who asks, to offer only the models of their groups.
    mask
        Called with each table before it is shared with a model (a table
        input, or the data a chart draws) and the node's sharing level, e.g.
        to mask personal data; returns the table to share. Lumen sets this to
        apply its own masking.
    decision_provider
        Answers the questions of nodes in Decide mode, see
        :data:`panel_flowdash.decisions.DecisionProvider`; None asks the
        node's model, whose probabilities are not calibrated. A provider that
        takes a :class:`~panel_flowdash.decisions.DecisionContext` reports
        its model calls through it, which counts and audits them and stops
        the run at the node's cost cap. Otherwise the costs its answers
        report are counted and audited once the run is done, against the
        node's model or, without one, the provider's label.
    audit
        Called as ``audit(kind, **fields)`` to log a person's review of a
        decision and every model call, e.g. ``FlowDashApp``'s audit log.
    asset
        Returns the dashboard or report open now (its ``id``, ``title`` and
        ``kind``), for a decision provider's context.
    """

    entries: Mapping[str, ModelEntry] = field(default_factory=dict)
    ai: Mapping[str, t.Any] | None = None
    ledger: UsageLedger | None = None
    user: str | None = None
    default: str | None = None
    identity: Identity | None = None
    mask: Callable[[t.Any, str], t.Any] | None = None
    decision_provider: t.Any = None
    audit: Callable[..., t.Any] | None = None
    asset: Callable[[], Mapping[str, t.Any] | None] | None = None

    def _asset_id(self) -> tuple[bool, str | None]:
        """Return whether the dashboard open now is known, and its id."""
        try:
            asset = self.asset() if self.asset is not None else None
        except Exception:
            logger.exception("Could not read the dashboard open in the session")
            return False, None
        return True, (asset or {}).get("id")

    def decision_scope(self) -> str:
        """Return whom a decision stored with the dashboard is for.

        The person and the dashboard when the provider is told (see
        :func:`~panel_flowdash.decisions.takes_context`) and so may answer
        each differently; empty for the node's model and other providers,
        so everyone who opens the dashboard reads the answers stored with it.
        """
        if self.decision_provider is None or not takes_context(self.decision_provider):
            return ""
        known, asset_id = self._asset_id()
        # Not knowing the dashboard, the session's answers are its own.
        return json.dumps((self.user, asset_id if known else f"session:{id(self)}"))

    def cache_scope(self) -> str | None:
        """Return whom the answers this session keeps in the process are for.

        The person and the dashboard open, so an answer reached through
        another person's session or dashboard, before this person's access,
        limits and cost cap are checked, is never handed out. None, so
        nothing is kept or read, when the dashboard cannot be told.
        """
        known, asset_id = self._asset_id()
        return json.dumps((self.user, asset_id)) if known else None

    def offered(self) -> list[ModelEntry]:
        """Return the models offered to this person."""
        return [
            e
            for e in self.entries.values()
            if not e.groups or (self.identity is not None and self.identity.in_groups(e.groups))
        ]

    def label(self, model_id: str | None) -> str:
        """Return the label a model is shown with."""
        entry = self.entries.get(model_id or "")
        return entry.name if entry is not None else (model_id or "no model")

    def resolve(self, model_id: str | None) -> str | None:
        """Return the model a node set to *model_id* asks: that one if offered, else the default."""
        offered = [e.id for e in self.offered()]
        if model_id and (model_id in offered or not self.entries):
            return model_id
        if self.default in offered:
            return self.default
        return offered[0] if offered else None

    def plan(self, model_id: str) -> tuple[str | None, str | None]:
        """Return the model a request to *model_id* runs on under the limits, and a note on why if another."""
        if self.ledger is None:
            return select_model(self.entries, model_id, lambda _m: 0.0)
        ledger, user = self.ledger, self.user
        return select_model(
            self.entries, model_id, ledger.spent, lambda m: ledger.person_spent(m, user)
        )

    def estimate(self, model_id: str, message: str, instructions: str = "") -> float | None:
        """Return about what asking *model_id* with *message* costs, None when its price is unknown."""
        entry = self.entries.get(model_id)
        output = (entry.settings.get("max_tokens") if entry is not None else None) or (
            ESTIMATED_OUTPUT_TOKENS
        )
        return estimate_cost(model_id, (len(message) + len(instructions)) // 4, int(output))

    def model(self, model_id: str) -> t.Any:
        """Return the model object, or id, pydantic-ai is given for *model_id*."""
        entry = self.entries.get(model_id)
        if entry is None:
            return model_id
        made = model_object(entry, self.ai)
        return made if made is not None else model_id

    def record(
        self,
        model_id: str,
        cost: float | None,
        usage: t.Any = None,
        status: str = "success",
        **fields: t.Any,
    ) -> None:
        """Count a request's *cost* against *model_id*'s and the person's spend, and audit it.

        *usage* gives the request's ``input_tokens`` and ``output_tokens``,
        as a mapping or attributes; *fields*, e.g. the ``node``, go to the
        audit entry.
        """
        if self.ledger is not None:
            self.ledger.add(model_id, cost, user=self.user)
        if self.audit is not None:
            self.audit(
                "model_call",
                model=model_id,
                status=status,
                input_tokens=_tokens(usage, "input_tokens"),
                output_tokens=_tokens(usage, "output_tokens"),
                cost_usd=cost,
                **fields,
            )

    def decision_context(
        self,
        node: str | None = None,
        cost_cap: float | None = None,
        provider: str | None = None,
        who: str = "The decision provider",
    ) -> DecisionContext:
        """Return the context a decision run of *node* under *cost_cap* records its model calls in.

        A call is counted and audited as one of the node's own; one to a
        model the app configures is refused once that model is over its
        limits. *who* names what spends in the refusal, e.g. a Tool node's tool.
        """

        def record(model: str, usage: t.Any, cost: float | None) -> None:
            self.record(model, cost, usage=usage, node=node, provider=provider)

        def limit(model: str) -> str | None:
            entry = self.entries.get(model)
            if entry is None:
                return None
            # The provider can't switch to the model's fallback, so it is refused with the reason alone.
            alone = {model: replace(entry, fallback=None)}
            chosen, note = (
                select_model(alone, model, lambda _m: 0.0)
                if self.ledger is None
                else select_model(
                    alone,
                    model,
                    self.ledger.spent,
                    lambda m: self.ledger.person_spent(m, self.user),
                )
            )
            return None if chosen == model else note

        return DecisionContext(
            person=self.user,
            asset=self.asset() if self.asset is not None else None,
            node=node,
            cost_cap=cost_cap,
            _record=record,
            _limit=limit,
            _spender=who,
        )

    async def ask(
        self, model_id: str, instructions: str, message: str, node: str | None = None
    ) -> ModelResult:
        """Ask *model_id*, or the fallback its limits give way to, and return its answer.

        Raises :class:`ModelRefused` when every model is over its limits.
        The result's ``key`` is left for the caller to set.
        """
        chosen, note = self.plan(model_id)
        if chosen is None:
            raise ModelRefused(note or "No model is available.")
        try:
            from pydantic_ai import Agent
        except ImportError as exc:
            raise ModelRefused(
                "Model nodes need pydantic-ai: install panel-flowdash[agent]."
            ) from exc
        entry = self.entries.get(chosen)
        settings = {**(entry.settings if entry is not None else {}), "temperature": 0.0}
        agent = Agent(self.model(chosen), instructions=instructions, output_type=str)
        try:
            result = await agent.run(message, model_settings=settings)
        except BaseException:
            # A failed or cancelled request may still have been billed.
            self.record(chosen, None, status="failed", node=node)
            raise
        cost = result_cost(result)
        usage = result.usage
        self.record(chosen, cost, usage=usage, node=node)
        return ModelResult(
            text=str(result.output).strip(),
            key="",
            model=chosen,
            label=self.label(chosen),
            at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            cost=cost,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            note=note,
        )


def app_service(app: t.Any) -> ModelService:
    """Return the :class:`ModelService` of a ``FlowDashApp`` session: its models, ledger and person."""
    ai = app._project_section("ai")
    entries, default = app._model_entries(ai)
    return ModelService(
        entries={e.id: e for e in entries},
        ai=ai,
        ledger=app._usage_ledger(),
        user=app._user_id,
        default=default,
        identity=app.identity,
        decision_provider=app.decision_provider,
        audit=app._audit,
        asset=app._audit_asset,
    )


# --------------------------------------------------------------------------
# The component
# --------------------------------------------------------------------------


class _AutoRefresh:
    """Debounce on the session loop, even when held inputs arrive from a worker."""

    def __init__(self, **params):
        self._disposed = False
        self._calling = False
        self._task: asyncio.Task | None = None
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        super().__init__(**params)

    def _cancel_pending(self):
        task, self._task = self._task, None
        if task is not None and not task.done() and not task.get_loop().is_closed():
            task.get_loop().call_soon_threadsafe(task.cancel)

    def dispose(self):
        self._disposed = True
        self._cancel_pending()

    def _schedule(self, delay: float):
        if self._disposed or self._calling or not self.can_run or self.service is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(self._schedule, delay)
        else:
            self._cancel_pending()
            self._task = loop.create_task(self._debounced(delay))

    async def _debounced(self, delay):
        if delay:
            await asyncio.sleep(delay)
        if self._disposed or self._task is not asyncio.current_task():
            return
        self._task = None
        if self.refresh == "on_change" or (self.refresh == "when_shown" and self._shown.shown):
            await self._refresh()


class _Plan(t.NamedTuple):
    """A run on the current inputs: its cache key, the message sent and the model asked.

    A per-row decision also has the table, its rows as shared, one text per
    row and each row's cache key.
    """

    key: str
    message: str
    model_id: str | None
    frame: t.Any = None
    rows: tuple[Mapping[str, t.Any], ...] = ()
    items: tuple[str, ...] = ()
    row_keys: tuple[str, ...] = ()


class ModelNodeVisibility(CompiledJSComponent):
    """Reports whether the view holding it is on screen."""

    shown = param.Boolean(default=False)


def _model_choices(config: Mapping[str, t.Any], inputs: Mapping[str, t.Any]) -> dict:
    from panel_flowdash.config_choices import Choices
    from panel_flowdash.editor import current_dashboard

    editor = current_dashboard()
    service = editor.context.get(CONTEXT_KEY) if editor is not None else None
    if not isinstance(service, ModelService):
        return {}
    options = {entry.name: entry.id for entry in service.offered()}
    return {"model": Choices(options, restrict=False)} if options else {}


def decision_html(decision: Decision) -> str:
    """Return a decision's probabilities as bars, or for a per-row one the count of each answer."""
    if decision.error:
        return ""
    q = decision.question
    calibrated = (
        ""
        if decision.calibrated
        else '<div class="fd-uncalibrated">Probabilities are the '
        "model's own estimate, not calibrated.</div>"
    )
    if decision.per_row:
        counts: dict[str, int] = dict.fromkeys(q.options, 0)
        for a in decision.answers:
            counts[a.answer] = counts.get(a.answer, 0) + 1
        band = (
            f'<div class="fd-decision-band">Added by {html.escape(decision.name)} · '
            f"{html.escape(q.kind.capitalize())} · {html.escape(decision.label)} · "
            f"{len(decision.answers):,} rows</div>"
        )
        total = max(1, len(decision.answers))
        rows = "".join(
            f"<span>{html.escape(q.label(o))}</span>"
            f'<span class="fd-bar"><span style="width:{100 * n / total:.0f}%"></span></span>'
            f"<span>{n:,}</span>"
            for o, n in counts.items()
        )
        return f'{band}<div class="fd-decision">{rows}</div>{calibrated}'
    answer = decision.answer
    if answer is None:
        return ""
    rows = "".join(
        f'<span class="{"fd-top" if o == answer.answer else ""}">{html.escape(q.label(o))}</span>'
        f'<span class="fd-bar"><span style="width:{100 * answer.probabilities.get(o, 0):.0f}%">'
        f"</span></span><span>{answer.probabilities.get(o, 0):.2f}</span>"
        for o in q.options
    )
    confidence = (
        f'<div class="fd-uncalibrated">Confidence {answer.confidence:.2f}</div>'
        if answer.confidence is not None
        else ""
    )
    return f'<div class="fd-decision">{rows}</div>{confidence}{calibrated}'


@register(
    page=False,
    component=True,
    title="Model",
    icon="auto_awesome",
    tags=["view", "text", "model"],
    description=(
        "Asks a configured model about its inputs, e.g. to summarize a table, or to "
        "answer a yes-or-no, choice or score question about it or each of its rows, and "
        "outputs the answer. "
        "The answer is stored and only asked for again as its refresh policy says."
    ),
    summary=(
        "Asks a model to summarize its inputs or answer a yes-or-no, choice or score "
        "question about them or each row."
    ),
    config=[
        "mode",
        "prompt",
        "question_kind",
        "question",
        "options",
        "per_row",
        "model",
        "sharing",
        "refresh",
        "cost_cap",
        "row_cap",
        "confirm_above",
        "output",
    ],
    config_choices=_model_choices,
    requires=[
        {
            "key": "data",
            "label": "Table",
            "type": "DataFrame",
            "required": False,
            "blocking": False,
        },
        {"key": "chart", "label": "Chart", "required": False, "blocking": False},
        {"key": "context", "label": "Text", "type": "str", "required": False, "blocking": False},
    ],
    provides=[
        {"key": "text", "label": "Text", "type": "str"},
        {"key": "decision", "label": "Decision", "type": "Decision"},
        {"key": "table", "label": "Table with decisions", "type": "DataFrame"},
    ],
    default_size={"height": 220},
)
class Model(_AutoRefresh, Viewer):
    """A model call over the node's inputs, its answer published as text."""

    data = param.Parameter(default=None, doc="The table the model reads.")

    chart = param.Parameter(default=None, doc="A chart, read as its spec and aggregated data.")

    context = param.Parameter(default=None, doc="Text the model reads.")

    text = param.String(
        default="", doc="The model's answer, or a decision's outcome in a sentence."
    )

    decision = param.ClassSelector(
        class_=Decision, default=None, allow_None=True, doc="The decision, in Decide mode."
    )

    table = param.Parameter(
        default=None, doc="The table with a per-row decision's columns added, in Decide mode."
    )

    mode = param.Selector(
        default="summarize", objects=MODES, label="Mode", doc="What the model is asked to do."
    )

    prompt = MultilineText(
        default=DEFAULT_PROMPT,
        label="Prompt",
        doc=(
            "What to ask. `{{ data }}`, `{{ data.column }}`, `{{ chart }}` and `{{ context }}` "
            "refer to the inputs; the table and chart follow the prompt in the message, "
            "as much of them as the sharing level allows."
        ),
        metadata={"flowdash": {"widget": "code", "language": "markdown"}},
    )

    question_kind = param.Selector(
        default="noul",
        objects=KINDS,
        label="Question type",
        doc=(
            "Decide mode: a yes-or-no question answered with the probability of yes (Noul), "
            "a choice between options, or a score on a scale."
        ),
    )

    question = MultilineText(
        default=DEFAULT_QUESTION,
        label="Question",
        doc=(
            "Decide mode: the closed question to answer, about the inputs or each row. "
            "It may refer to the inputs as the prompt does."
        ),
    )

    options = MultilineText(
        default="",
        label="Options",
        doc=(
            "Decide mode: a choice's options, or a score's levels from lowest to highest, "
            "one per line. A yes-or-no question needs none."
        ),
    )

    per_row = param.Boolean(
        default=False,
        label="Decide per row",
        doc=(
            "Decide mode: answer the question for every row of the table, adding the "
            "answer, each option's probability and the confidence as columns."
        ),
    )

    row_cap = param.Integer(
        default=200,
        bounds=(1, None),
        label="Rows per run at most",
        doc="Decide per row: a table with more rows than this is refused.",
    )

    confirm_above = param.Integer(
        default=25,
        bounds=(0, None),
        label="Ask first above (rows)",
        doc=(
            "Decide per row: a run over more rows not decided before than this waits "
            "for someone to start it, whatever the refresh policy."
        ),
    )

    model = param.String(
        default="", label="Model", doc="The configured model to ask; empty asks the default."
    )

    sharing = param.Selector(
        default="sample",
        objects=SHARING,
        label="What the model sees",
        doc=(
            "How much of the inputs the model is sent: a table's (or a chart's data's) "
            "schema, aggregates per column and first 20 rows; the schema only; or "
            "nothing but the prompt. A chart's spec is sent without its data unless "
            "this is Nothing; text is sent in full unless this is Nothing."
        ),
    )

    refresh = param.Selector(
        default="manual",
        objects=REFRESH,
        label="Refresh",
        doc=(
            "When the inputs change: keep the answer, marked stale, until someone "
            "regenerates it (Manual); ask again once they settle (On change); or ask "
            "again only while the tile or report block is on screen (When shown)."
        ),
    )

    cost_cap = param.Number(
        default=0.05,
        bounds=(0, None),
        allow_None=True,
        label="Cost cap per run ($)",
        doc=(
            "A run estimated to cost more than this many US dollars is refused, and one "
            "whose model calls pass it stops. Empty: no cap."
        ),
    )

    output = param.Dict(
        default=None,
        allow_None=True,
        precedence=-1,
        doc="The last answer, with the key of the inputs it answers, stored with the dashboard.",
        metadata={"flowdash": {"two_way": True, "agent": False}},
    )

    stale = param.Boolean(default=False, doc="Whether the inputs changed since the answer.")

    running = param.Boolean(default=False, doc="Whether the model is being asked.")

    message = param.String(default="", doc="Why the node did not run, or how its run failed.")

    def __init__(self, **params):
        super().__init__(**params)
        from panel_flowdash.editor import current_dashboard

        editor = current_dashboard()
        self._editor = None if editor is None else weakref.ref(editor)
        # A stored answer serves only this node: the process-wide cache holds
        # only answers this process generated, so a dashboard file cannot plant
        # one for others.
        self._result = ModelResult.from_data(self.output)
        if self._result is not None:
            self.text = self._result.text
        self._prepared: _Plan | None = None
        self._estimate: float | None = None
        self._pending_rows: int | None = None
        self._shown = ModelNodeVisibility(height=1, margin=0, sizing_mode="stretch_width")
        self._shown.param.watch(self._on_shown, "shown")
        self._build_view()
        self._check()

    @property
    def service(self) -> ModelService | None:
        """The session's models, from the editor's context; None when it has none."""
        editor = self._editor() if self._editor is not None else None
        service = editor.context.get(CONTEXT_KEY) if editor is not None else None
        return service if isinstance(service, ModelService) else None

    @property
    def can_run(self) -> bool:
        """Whether the person may ask the model: an editor, or anyone if the dashboard lets viewers."""
        editor = self._editor() if self._editor is not None else None
        if editor is None:
            return False
        if not editor.read_only:
            return True
        return bool(getattr(editor.settings, "viewers_run_models", False))

    def _inputs(self) -> dict[str, t.Any]:
        return {
            port: value
            for port in INPUTS
            if (value := getattr(self, port)) is not None and not is_failure(value)
        }

    def _model_id(self) -> str | None:
        service = self.service
        if service is None:
            return self.model or None
        return service.resolve(self.model)

    def _question(self) -> Question:
        return Question(self.question_kind, self.question, tuple(self.options.splitlines()))

    def _provider(self) -> t.Any:
        service = self.service
        return service.decision_provider if service is not None else None

    def _prepare(self) -> _Plan | None:
        """Return the cache key, message and model of a run on the current inputs, None without inputs."""
        inputs = self._inputs()
        if not inputs:
            return None
        service = self.service
        model_id = self._model_id()
        mask = service.mask if service is not None else None
        if self.mode != "decide":
            message = build_message(self.prompt, inputs, self.sharing, mask)
            return _Plan(cache_key(self.mode, model_id, message), message, model_id)
        question = self._question()
        decider = decision_identity(service, model_id) if service is not None else "model"
        scope = service.decision_scope() if service is not None else ""
        if not self.per_row:
            message = build_message(self.question, inputs, self.sharing, mask)
            spec = {"q": question.to_data(), "by": decider}
            if scope:
                spec["scope"] = scope
            spec = json.dumps(spec)
            return _Plan(cache_key("decide", model_id, spec + "\n" + message), message, model_id)
        frame = inputs.get("data")
        if not _is_frame(frame):
            return None
        shared = (
            mask(frame, self.sharing) if mask is not None and self.sharing != "none" else frame
        )
        records = shared.to_dict("records")
        items = [row_text(r) for r in records]
        row_keys = tuple(
            answer_key(question, model_id, decider, text, INSTRUCTIONS["decide"], scope)
            for text in items
        )
        key = hashlib.sha256("".join(row_keys).encode()).hexdigest()[:32]
        return _Plan(
            key, "\n".join(items), model_id, frame, tuple(records), tuple(items), row_keys
        )

    def key(self) -> str | None:
        """Return the cache key of the message the current inputs would send, None without inputs."""
        prepared = self._prepare()
        return prepared.key if prepared is not None else None

    def _cache_scope(self) -> str | None:
        service = self.service
        return service.cache_scope() if service is not None else ""

    def _known(self, row_key: str) -> Answer | None:
        """Return the answer about a row asked before: in this session's scope of the process, or stored with this node."""
        answer = cached_answer(row_key, self._cache_scope())
        if answer is not None or self._result is None or not self._result.decision:
            return answer
        stored = (self._result.decision.get("rows") or {}).get(row_key)
        return Answer.from_data(stored)

    def _unknown_rows(self, plan: _Plan) -> list[int]:
        return [i for i, k in enumerate(plan.row_keys) if self._known(k) is None]

    @param.depends(
        "data",
        "chart",
        "context",
        "prompt",
        "mode",
        "model",
        "sharing",
        "question_kind",
        "question",
        "options",
        "per_row",
        watch=True,
    )
    def _check(self):
        """Use the answer for the current inputs if there is one, else mark it stale and maybe ask."""
        self._check_inputs()
        # The estimate and the rows left to decide change without any watched param.
        if hasattr(self, "_view"):
            self._update_view()

    def _prepare_inputs(self) -> _Plan | None:
        # An endpoint can change between runs without triggering a parameter watch.
        self._cancel_pending()
        self._prepared = prepared = self._prepare()
        stale = (
            prepared is not None and self._result is not None and self._result.key != prepared.key
        )
        if self.decision is not None and (prepared is None or self.decision.key != prepared.key):
            self.param.update(decision=None, table=None, stale=stale)
        elif stale and not self.stale:
            self.stale = True
        return prepared

    def _check_inputs(self):
        prepared = self._prepare_inputs()
        self._estimate = None
        self._pending_rows = None
        if prepared is None:
            self.stale = False
            return
        key = prepared.key
        if self._result is not None and self._result.key == key:
            self._publish(self._result)
            self.stale = False
            return
        hit = cached(key, self._cache_scope())
        if hit is not None:
            self._use(hit, store=True)
            return
        service = self.service
        unknown = None
        if prepared.row_keys or (self.mode == "decide" and self.per_row):
            unknown = self._unknown_rows(prepared)
            if not unknown:
                self._use(self._assemble(prepared, {}, cost=None), store=True)
                return
            self._pending_rows = len(unknown)
        if service is not None:
            self._estimate = self._estimate_run(prepared, unknown)
        self.stale = self._result is not None
        if unknown is not None and len(unknown) > self.confirm_above:
            return
        if self.refresh == "on_change" or (self.refresh == "when_shown" and self._shown.shown):
            self._schedule(DEBOUNCE)

    def _estimate_run(self, plan: _Plan, unknown: list[int] | None) -> float | None:
        service = self.service
        if service is None:
            return None
        if self.mode != "decide":
            if plan.model_id is None:
                return None
            return service.estimate(plan.model_id, plan.message, INSTRUCTIONS[self.mode])
        if self._provider() is not None or plan.model_id is None:
            return None
        items = [plan.items[i] for i in unknown] if unknown is not None else [plan.message]
        text = "".join(items) + INSTRUCTIONS["decide"] * math.ceil(len(items) / 20)
        return estimate_cost(plan.model_id, len(text) // 4, TOKENS_PER_ITEM * len(items))

    @param.depends("output", watch=True)
    def _on_output(self):
        """Take an answer the dashboard stored, e.g. one loaded after the node was created."""
        stored = ModelResult.from_data(self.output)
        if stored is None or stored == self._result:
            return
        # A stale stored answer, e.g. the saved one put back for a viewer, does not replace a newer one.
        current = self._prepared.key if self._prepared is not None else None
        if self._result is not None and stored.key != current:
            return
        self._result = stored
        self.text = stored.text
        self._check()

    def _on_shown(self, event):
        if event.new and self.refresh == "when_shown" and (self.stale or self._result is None):
            if self._pending_rows is not None and self._pending_rows > self.confirm_above:
                return
            self._schedule(0)

    async def _refresh(self):
        plan = self._prepare()
        if plan is None or self._prepared is None or plan.key != self._prepared.key:
            return
        if self._result is not None and self._result.key == plan.key:
            return
        if plan.row_keys and len(self._unknown_rows(plan)) > self.confirm_above:
            return
        await self.regenerate()

    def _use(self, result: ModelResult, store: bool):
        self._result = result
        self._pending_rows = None
        self.param.update(text=result.text, stale=False, message=result.note or "")
        self._publish(result)
        if store:
            self.output = result.to_data()

    def _publish(self, result: ModelResult):
        """Publish a stored decision on ``decision``, and per row its columns on ``table``."""
        data = result.decision
        if self.mode != "decide" or not data:
            if self.decision is not None or self.table is not None:
                self.param.update(decision=None, table=None)
            return
        question = Question.from_data(data.get("question")) or self._question()
        plan = self._prepared
        per_row = bool(data.get("per_row"))
        if per_row:
            rows = data.get("rows") or {}
            keys = tuple(plan.row_keys) if plan is not None and plan.row_keys else tuple(rows)
            answers = tuple(Answer.from_data(rows.get(k)) for k in keys)
            if any(a is None for a in answers):
                return
        else:
            answer = Answer.from_data(data.get("answer"))
            answers = (answer,) if answer is not None else ()
            keys = ()
        decision = Decision(
            question=question,
            answers=answers,
            per_row=per_row,
            node=self._node_name(),
            label=result.label,
            calibrated=bool(data.get("calibrated")),
            cost=result.cost,
            at=result.at,
            key=result.key,
            row_keys=keys,
        )
        table = None
        if per_row and plan is not None and plan.frame is not None:
            frame = plan.frame
            if len(frame) == len(answers):
                table = frame.assign(**decision_columns(question, answers))
                table.attrs[QUESTION_ATTR] = question.text
        self.param.update(decision=decision, table=table)

    def _node_name(self) -> str | None:
        editor = self._editor() if self._editor is not None else None
        if editor is None:
            return None
        for instance_id, instance in getattr(editor, "_component_instances", {}).items():
            if instance is self:
                try:
                    from panel_flowdash.agent.yaml_format import node_names
                except ImportError:  # The agent extra is not installed.
                    return instance_id
                return node_names(editor._tile_items).get(instance_id) or instance_id
        return None

    def _assemble(self, plan: _Plan, new: Mapping[str, Answer], cost: float | None) -> ModelResult:
        """Return the result of a per-row decision: the answers asked now and those known before."""
        rows = {}
        for k in plan.row_keys:
            answer = new.get(k) or self._known(k)
            if answer is not None:
                rows[k] = answer.to_data()
        provider = self._provider()
        question = self._question()
        label = provider_label(provider) if provider is not None else self._label(plan.model_id)
        data = {
            "question": question.to_data(),
            "per_row": True,
            "rows": rows,
            "calibrated": provider_calibrated(provider) if provider is not None else False,
        }
        answers = [Answer.from_data(rows[k]) for k in plan.row_keys if k in rows]
        decision = Decision(question, tuple(answers), per_row=True, node=self._node_name())
        return ModelResult(
            text=decision.summary(),
            key=plan.key,
            model=plan.model_id or label,
            label=label,
            at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            cost=cost,
            decision=data,
        )

    def _label(self, model_id: str | None) -> str:
        service = self.service
        return service.label(model_id) if service is not None else (model_id or "a model")

    async def regenerate(self) -> ModelResult | None:
        """Ask the model about the current inputs, unless the answer for them is cached.

        Returns the answer, or None when the node may not run, e.g. for a
        viewer, at a model's limit or over the node's cap, with the reason in
        ``message``.
        """
        if self._calling or self._disposed:
            return None
        prepared = self._prepare_inputs()
        if prepared is not None:
            hit = cached(prepared.key, self._cache_scope())
            if hit is not None:
                self._use(hit, store=True)
                return hit
        self._calling = True
        try:
            return await self._ask(prepared)
        except ModelRefused as exc:
            if self._disposed or (prepared is not None and prepared.key != self.key()):
                return None
            self.message = str(exc)
            if self.mode == "decide" and (self.stale or self._result is None):
                # A gate behind a decision that could not be made applies its failure policy.
                self.decision = Decision(self._question(), node=self._node_name(), error=str(exc))
            return None
        finally:
            self._calling = False
            if not self._disposed and prepared is not None and prepared.key != self.key():
                self._check()

    def _refuse_unless_allowed(self, prepared: _Plan | None) -> tuple[ModelService, _Plan]:
        if not self.can_run:
            raise ModelRefused("Only people who may edit this dashboard can regenerate it.")
        service = self.service
        if service is None:
            raise ModelRefused("No model is configured for this app.")
        if prepared is None:
            if self.mode == "decide" and self.per_row:
                raise ModelRefused("Connect a table to decide about each of its rows.")
            raise ModelRefused("Connect a table, chart or text to ask about.")
        decides = self.mode == "decide"
        if prepared.model_id is None and not (decides and service.decision_provider is not None):
            raise ModelRefused("No model is configured for this app.")
        editor = self._editor() if self._editor is not None else None
        if (
            service.user is None
            and service.ledger is not None
            and editor is not None
            and editor.read_only
        ):
            limited = service.entries.get(prepared.model_id or "")
            if limited is not None and limited.person_limit is not None:
                raise ModelRefused("Sign in to regenerate it: this model has a limit per person.")
        return service, prepared

    def _check_cap(self, estimate: float | None):
        if self.cost_cap is not None and estimate is not None and estimate > self.cost_cap:
            raise ModelRefused(
                f"This run would cost about {dollars(estimate)}, over the node's cap of "
                f"{dollars(self.cost_cap)} per run."
            )

    async def _ask(self, prepared: _Plan | None) -> ModelResult | None:
        service, prepared = self._refuse_unless_allowed(prepared)
        if self.mode == "decide":
            return await self._decide(service, prepared)
        key, message, model_id = prepared.key, prepared.message, prepared.model_id
        instructions = INSTRUCTIONS[self.mode]
        self._check_cap(service.estimate(model_id, message, instructions))
        self.param.update(running=True, message="")
        try:
            result = await service.ask(model_id, instructions, message, node=self._node_name())
        except ModelRefused:
            raise
        except Exception as exc:
            raise self._failed(exc) from exc
        finally:
            self.running = False
        result = ModelResult(**{**asdict(result), "key": key})
        if self._disposed or key != self.key():
            return result
        remember(result, service.cache_scope())
        self._use(result, store=True)
        return result

    def _failed(self, exc: Exception) -> ModelRefused:
        logger.exception("A model node's request failed")
        from panel_flowdash.value_text import redact_secrets

        return ModelRefused(f"The model could not answer: {redact_secrets(str(exc))}")

    async def _decide(self, service: ModelService, plan: _Plan) -> ModelResult | None:
        """Answer the node's question about the whole input, or about each row not answered before."""
        question = self._question()
        if (reason := question.ready) is not None:
            raise ModelRefused(reason)
        provider = service.decision_provider
        if self.per_row:
            if self.sharing != "sample":
                raise ModelRefused(
                    "Deciding per row sends each row: set what the model sees to the sample level."
                )
            if len(plan.row_keys) > self.row_cap:
                raise ModelRefused(
                    f"The table has {len(plan.row_keys):,} rows, over the node's cap of "
                    f"{self.row_cap:,} rows per run."
                )
            if plan.frame is not None and (clash := column_clash(question, plan.frame.columns)):
                raise ModelRefused(
                    "The table already has the columns a decision adds: "
                    f"{', '.join(clash)}. Drop or rename them first."
                )
            unknown = self._unknown_rows(plan)
            items = [plan.items[i] for i in unknown]
            rows = [plan.rows[i] for i in unknown]
        else:
            unknown = None
            items, rows = [plan.message], None
        if provider is None:
            self._check_cap(self._estimate_run(plan, unknown))
        elif plan.model_id is not None and service.plan(plan.model_id)[0] is None:
            raise ModelRefused(service.plan(plan.model_id)[1] or "No model is available.")
        request = DecisionRequest(question, items, rows, plan.model_id, INSTRUCTIONS["decide"])
        label = provider_label(provider) if provider is not None else None
        context = service.decision_context(self._node_name(), self.cost_cap, label)
        self.param.update(running=True, message="")
        try:
            if not items:
                answers = []
            elif provider is not None:
                answers = await call_provider(provider, request, context)
            else:
                answers = await llm_decide(service, plan.model_id, request, context)
        except ModelRefused:
            raise
        except Exception as exc:
            if context.refused is not None:
                raise ModelRefused(context.refused) from exc
            raise self._failed(exc) from exc
        finally:
            self.running = False
        if context.refused is not None:
            # The provider caught the refusal and went on: what it answered is not published.
            raise ModelRefused(context.refused)
        costs = [a.cost for a in answers if a.cost is not None]
        cost = sum(costs) if costs else None
        if context.calls:
            cost = context.spent
        elif provider is not None and cost is not None:
            # A provider that reports costs only on its answers is counted once it is done.
            service.record(plan.model_id or label, cost, node=context.node, provider=label)
        if self._disposed or plan.key != self.key():
            return None
        scope = service.cache_scope()
        if unknown is not None:
            new = {plan.row_keys[i]: a for i, a in zip(unknown, answers, strict=True)}
            for k, a in new.items():
                remember_answer(k, a, scope)
            result = self._assemble(plan, new, cost)
        else:
            answer = answers[0]
            label = (
                provider_label(provider) if provider is not None else self._label(plan.model_id)
            )
            data = {
                "question": question.to_data(),
                "per_row": False,
                "answer": answer.to_data(),
                "calibrated": provider_calibrated(provider) if provider is not None else False,
            }
            summary = Decision(question, (answer,), node=self._node_name()).summary()
            result = ModelResult(
                text=summary,
                key=plan.key,
                model=plan.model_id or label,
                label=label,
                at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                cost=cost,
                decision=data,
            )
            remember(result, scope)
        self._use(result, store=True)
        return result

    def _build_view(self):
        self._stale_text = pn.ui.HTML("", margin=0, sizing_mode="stretch_width")
        self._regenerate_button = pn.ui.Button(
            label="Regenerate",
            icon="refresh",
            variant="outlined",
            color="warning",
            size="small",
            margin=0,
            on_click=self._on_regenerate,
        )
        self._stale_bar = pn.ui.Row(
            self._stale_text,
            self._regenerate_button,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-model-stale"],
            stylesheets=[stylesheet("model-result")],
        )
        self._text_pane = markdown_pane(
            "", margin=0, sizing_mode="stretch_width", css_classes=["fd-model-text"]
        )
        self._decision_pane = AssetHTML(
            "",
            margin=0,
            sizing_mode="stretch_width",
            stylesheets=[AssetSheet("model-result")],
            visible=False,
        )
        self._caption = AssetHTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[AssetSheet("model-result")]
        )
        self._run_link = pn.ui.Button(
            label="Regenerate",
            icon="refresh",
            variant="text",
            size="small",
            margin=0,
            on_click=self._on_regenerate,
        )
        self._note = AssetHTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[AssetSheet("model-result")]
        )
        self._progress = pn.ui.LinearProgress(
            variant="indeterminate", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._view = pn.ui.Column(
            self._stale_bar,
            self._progress,
            self._text_pane,
            self._decision_pane,
            pn.ui.Row(self._caption, self._run_link, margin=0, sizing_mode="stretch_width"),
            self._note,
            self._shown,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-model-node"],
            stylesheets=[stylesheet("model-result")],
        )
        self._update_view()

    async def _on_regenerate(self, _event=None):
        await self.regenerate()

    def _estimate_text(self) -> str:
        estimate = self._estimate
        if estimate is None and self._result is not None and self._result.cost is not None:
            estimate = self._result.cost
        return f" · about {dollars(estimate)}" if estimate is not None else ""

    @param.depends("text", "stale", "running", "message", "output", "decision", watch=True)
    def _update_view(self):
        result = self._result
        decides = self.mode == "decide"
        can_run = self.can_run and self.service is not None
        stale = self.stale and result is not None
        self._stale_bar.visible = stale
        if stale:
            who = "" if can_run else " · an editor can regenerate it"
            self._stale_text.object = f"<b>Stale: data changed</b>{who}"
            rows = f" {self._pending_rows:,} rows" if self._pending_rows is not None else ""
            self._regenerate_button.param.update(
                visible=can_run,
                label=f"{'Decide' + rows if decides else 'Regenerate'}{self._estimate_text()}",
                disabled=self.running,
            )
        if result is None:
            if self.running:
                waiting = "Asking the model…"
            elif not self._inputs():
                waiting = (
                    "Connect a table or text to decide about."
                    if decides
                    else "Connect a table, chart or text to summarize."
                )
            elif decides and self.per_row and self._prepared is None:
                waiting = "Connect a table to decide about each of its rows."
            elif self.service is None:
                waiting = "No model is configured for this app."
            elif not can_run:
                waiting = "Not generated yet. An editor can generate it."
            elif self._pending_rows is not None:
                waiting = f"{self._pending_rows:,} rows to decide{self._estimate_text()}."
            else:
                waiting = "Not generated yet."
            self._text_pane.object = f"*{waiting}*"
        else:
            # The answer may echo whatever the data holds, so it is shown as text, never as markup.
            self._text_pane.object = escape_markdown(result.text)
        self._text_pane.css_classes = ["fd-model-text"] + (["fd-model-faded"] if stale else [])
        if result is not None:
            kept = " · kept from the last run" if stale else ""
            caption = (
                self.decision.caption()
                if decides and self.decision is not None and not self.decision.error
                else result.caption()
            )
            self._caption.object = (
                '<span class="fd-model-caption"><span class="fd-model-spark" '
                f'aria-hidden="true">\u2726</span> {html.escape(caption)}'
                f"{kept}</span>"
            )
        decision = self.decision if decides else None
        self._decision_pane.object = decision_html(decision) if decision is not None else ""
        self._decision_pane.visible = decision is not None and not decision.error
        self._caption.visible = result is not None
        label = "Generate" if result is None else "Regenerate"
        if decides:
            label = "Decide" if result is None else "Decide again"
            if self._pending_rows is not None:
                label = f"Decide {self._pending_rows:,} rows"
        self._run_link.param.update(
            visible=can_run and not stale and self._inputs() != {},
            label=label,
            disabled=self.running,
        )
        self._progress.visible = self.running
        classes = "fd-model-note fd-model-error" if self.message else "fd-model-note"
        self._note.object = (
            f'<span class="{classes}">{html.escape(self.message)}</span>' if self.message else ""
        )
        self._note.visible = bool(self.message)

    def __flowdash_preview__(self) -> str:
        """Return the answer, marked when it is stale, for the node's card."""
        if self.mode == "decide" and self.decision is not None and self.decision.error:
            return self.decision.summary()
        if self._result is None:
            return "Not generated yet."
        return ("Stale: data changed. " if self.stale else "") + self._result.text

    def __export__(self, ctx):
        """Return the answer and its caption for a report export."""
        from panel_flowdash.export import Text

        if self._result is None:
            return Text("*Not generated yet.*")
        stale = " (stale: the data changed since)" if self.stale else ""
        return Text(
            f"{escape_markdown(self._result.text)}\n\n*{escape_markdown(self._result.caption())}{stale}*"
        )

    def __panel__(self):
        """Return the answer with its caption, and a stale bar with Regenerate when the inputs changed."""
        return self._view


MODEL_COMPONENTS = {"Models/Model": Model}

__all__ = [
    "CONTEXT_KEY",
    "MODEL_COMPONENTS",
    "Model",
    "ModelRefused",
    "ModelResult",
    "ModelService",
    "app_service",
    "build_message",
    "cache_key",
]
