"""Model nodes: a call to a configured model as a node of the dashboard's graph.

A Model node reads a table, a chart and text from its inputs, fills a prompt
template with them and asks a model, publishing the answer on its ``text``
output, which a text tile or a report reads like any other value
(``{{ summary.text }}``). Its only mode so far is Summarize.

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
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent
from panel.viewable import Viewer

from panel_flowdash.ai import ModelEntry, UsageLedger, model_object, select_model
from panel_flowdash.registry import register
from panel_flowdash.text_components import MultilineText
from panel_flowdash.ui.text import escape_markdown, markdown_pane
from panel_flowdash.util import is_failure

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity

logger = logging.getLogger(__name__)

#: The key of the editor's ``context`` that holds the session's :class:`ModelService`.
CONTEXT_KEY = "flowdash.models"

MODES = {"Summarize": "summarize"}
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
}

DEFAULT_PROMPT = "Summarize {{ data }} in three sentences, naming the largest values."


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


def response_cost(response: t.Any) -> float | None:
    """Return what a pydantic-ai model response cost in US dollars, None when unknown."""
    cost = getattr(getattr(response, "usage", None), "cost", None)
    if cost is not None:
        return float(cost)
    try:
        return float(response.cost().total_price)
    except Exception:
        return None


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


_CACHE: OrderedDict[str, ModelResult] = OrderedDict()


def cached(key: str) -> ModelResult | None:
    """Return the answer cached under *key* in this process, None if there is none."""
    result = _CACHE.get(key)
    if result is not None:
        _CACHE.move_to_end(key)
    return result


def remember(result: ModelResult) -> None:
    """Cache *result* under its key for the nodes of every session of this process."""
    _CACHE[result.key] = result
    _CACHE.move_to_end(result.key)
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
    """

    entries: Mapping[str, ModelEntry] = field(default_factory=dict)
    ai: Mapping[str, t.Any] | None = None
    ledger: UsageLedger | None = None
    user: str | None = None
    default: str | None = None
    identity: Identity | None = None
    mask: Callable[[t.Any, str], t.Any] | None = None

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

    def record(self, model_id: str, cost: float | None) -> None:
        """Count a request's *cost* against *model_id*'s and the person's spend."""
        if self.ledger is not None:
            self.ledger.add(model_id, cost, user=self.user)

    async def ask(self, model_id: str, instructions: str, message: str) -> ModelResult:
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
            self.record(chosen, None)
            raise
        response = result.response
        cost = response_cost(response)
        self.record(chosen, cost)
        usage = response.usage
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
    )


# --------------------------------------------------------------------------
# The component
# --------------------------------------------------------------------------


class ModelNodeVisibility(JSComponent):
    """Reports whether the view holding it is on screen."""

    shown = param.Boolean(default=False)

    _esm = "model_node_visibility.js"


def _model_choices(config: Mapping[str, t.Any], inputs: Mapping[str, t.Any]) -> dict:
    from panel_flowdash.config_choices import Choices
    from panel_flowdash.editor import current_dashboard

    editor = current_dashboard()
    service = editor.context.get(CONTEXT_KEY) if editor is not None else None
    if not isinstance(service, ModelService):
        return {}
    options = {entry.name: entry.id for entry in service.offered()}
    return {"model": Choices(options, restrict=False)} if options else {}


_CSS = """
:host { --fd-model: #7c4dff; }
:host(.fd-model-node) { border-left: 3px solid var(--fd-model); padding-left: 12px; }
.fd-model-stale {
  align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 6px 10px; border-radius: 6px;
  background: color-mix(in srgb, var(--mui-palette-warning-main, #ed6c02) 12%, transparent);
  color: var(--mui-palette-warning-dark, #b45309); font-size: 0.875rem;
}
.fd-model-text { line-height: 1.55; }
.fd-model-text.fd-model-faded { opacity: 0.55; }
.fd-model-caption { color: var(--mui-palette-text-secondary, #666); font-size: 0.75rem; }
.fd-model-caption .fd-model-spark { color: var(--fd-model); }
.fd-model-note { color: var(--mui-palette-text-secondary, #666); font-size: 0.8125rem; }
.fd-model-note.fd-model-error { color: var(--mui-palette-error-main, #d32f2f); }
"""


@register(
    page=False,
    component=True,
    title="Model",
    icon="auto_awesome",
    tags=["view", "text", "model"],
    description=(
        "Asks a configured model about its inputs, e.g. to summarize a table, and "
        "outputs the answer as text. The answer is stored and only asked for again "
        "as its refresh policy says."
    ),
    config=["mode", "prompt", "model", "sharing", "refresh", "cost_cap", "output"],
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
    provides=[{"key": "text", "label": "Text", "type": "str"}],
    default_size={"height": 220},
)
class Model(Viewer):
    """A model call over the node's inputs, its answer published as text."""

    data = param.Parameter(default=None, doc="The table the model reads.")

    chart = param.Parameter(default=None, doc="A chart, read as its spec and aggregated data.")

    context = param.Parameter(default=None, doc="Text the model reads.")

    text = param.String(default="", doc="The model's answer.")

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
        doc="A run estimated to cost more than this many US dollars is refused. Empty: no cap.",
    )

    output = param.Dict(
        default=None,
        allow_None=True,
        precedence=-1,
        doc="The last answer, with the key of the inputs it answers, stored with the dashboard.",
        metadata={"flowdash": {"two_way": True}},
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
        self._task: asyncio.Task | None = None
        self._asking = False
        self._prepared: tuple[str, str, str | None] | None = None
        self._estimate: float | None = None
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

    def _prepare(self) -> tuple[str, str, str | None] | None:
        """Return the cache key, message and model of a run on the current inputs, None without inputs."""
        inputs = self._inputs()
        if not inputs:
            return None
        service = self.service
        model_id = self._model_id()
        mask = service.mask if service is not None else None
        message = build_message(self.prompt, inputs, self.sharing, mask)
        return cache_key(self.mode, model_id, message), message, model_id

    def key(self) -> str | None:
        """Return the cache key of the message the current inputs would send, None without inputs."""
        prepared = self._prepare()
        return prepared[0] if prepared is not None else None

    @param.depends("data", "chart", "context", "prompt", "mode", "model", "sharing", watch=True)
    def _check(self):
        """Use the answer for the current inputs if there is one, else mark it stale and maybe ask."""
        self._prepared = prepared = self._prepare()
        self._estimate = None
        if prepared is None:
            self.stale = False
            return
        key, message, model_id = prepared
        if self._result is not None and self._result.key == key:
            self.stale = False
            return
        hit = cached(key)
        if hit is not None:
            self._use(hit, store=True)
            return
        service = self.service
        if service is not None and model_id is not None:
            self._estimate = service.estimate(model_id, message, INSTRUCTIONS[self.mode])
        self.stale = self._result is not None
        if self.refresh == "on_change" or (self.refresh == "when_shown" and self._shown.shown):
            self._schedule(DEBOUNCE)

    @param.depends("output", watch=True)
    def _on_output(self):
        """Take an answer the dashboard stored, e.g. one loaded after the node was created."""
        stored = ModelResult.from_data(self.output)
        if stored is None or stored == self._result:
            return
        # A stale stored answer, e.g. the saved one put back for a viewer, does not replace a newer one.
        current = self._prepared[0] if self._prepared is not None else None
        if self._result is not None and stored.key != current:
            return
        self._result = stored
        self.text = stored.text
        self._check()

    def _on_shown(self, event):
        if event.new and self.refresh == "when_shown" and (self.stale or self._result is None):
            self._schedule(0)

    def _schedule(self, delay: float):
        if not self.can_run or self.service is None:
            return
        if self._asking:
            # A request in flight is not cancelled, since it is billed anyway;
            # the node checks its inputs again once the answer is in.
            return
        if self._task is not None and not self._task.done():
            self._task.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._debounced(delay))

    async def _debounced(self, delay: float):
        if delay:
            await asyncio.sleep(delay)
        await self.regenerate()

    def _use(self, result: ModelResult, store: bool):
        self._result = result
        self.param.update(text=result.text, stale=False, message=result.note or "")
        if store:
            self.output = result.to_data()

    async def regenerate(self) -> ModelResult | None:
        """Ask the model about the current inputs, unless the answer for them is cached.

        Returns the answer, or None when the node may not run, e.g. for a
        viewer, at a model's limit or over the node's cap, with the reason in
        ``message``.
        """
        if self._asking:
            return None
        prepared = self._prepare()
        if prepared is not None:
            hit = cached(prepared[0])
            if hit is not None:
                self._use(hit, store=True)
                return hit
        self._asking = True
        try:
            return await self._ask(prepared)
        except ModelRefused as exc:
            self.message = str(exc)
            return None
        finally:
            self._asking = False
            if prepared is not None and self._prepared != prepared:
                self._check()

    async def _ask(self, prepared: tuple[str, str, str | None] | None) -> ModelResult:
        if not self.can_run:
            raise ModelRefused("Only people who may edit this dashboard can regenerate it.")
        service = self.service
        if service is None:
            raise ModelRefused("No model is configured for this app.")
        if prepared is None:
            raise ModelRefused("Connect a table, chart or text to ask about.")
        key, message, model_id = prepared
        if model_id is None:
            raise ModelRefused("No model is configured for this app.")
        editor = self._editor() if self._editor is not None else None
        if (
            service.user is None
            and service.ledger is not None
            and editor is not None
            and editor.read_only
        ):
            limited = service.entries.get(model_id)
            if limited is not None and limited.person_limit is not None:
                raise ModelRefused("Sign in to regenerate it: this model has a limit per person.")
        instructions = INSTRUCTIONS[self.mode]
        if self.cost_cap is not None:
            estimate = service.estimate(model_id, message, instructions)
            if estimate is not None and estimate > self.cost_cap:
                raise ModelRefused(
                    f"This run would cost about {dollars(estimate)}, over the node's cap of "
                    f"{dollars(self.cost_cap)} per run."
                )
        self.param.update(running=True, message="")
        try:
            result = await service.ask(model_id, instructions, message)
        except ModelRefused:
            raise
        except Exception as exc:
            logger.exception("A model node's request failed")
            from panel_flowdash.value_text import redact_secrets

            self.message = f"The model could not answer: {redact_secrets(str(exc))}"
            raise ModelRefused(self.message) from exc
        finally:
            self.running = False
        result = ModelResult(**{**asdict(result), "key": key})
        remember(result)
        self._use(result, store=True)
        return result

    def _build_view(self):
        self._stale_text = pn.pane.HTML("", margin=0, sizing_mode="stretch_width")
        self._regenerate_button = pmui.Button(
            label="Regenerate",
            icon="refresh",
            variant="outlined",
            color="warning",
            size="small",
            margin=0,
            on_click=self._on_regenerate,
        )
        self._stale_bar = pn.Row(
            self._stale_text,
            self._regenerate_button,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-model-stale"],
            stylesheets=[_CSS],
        )
        self._text_pane = markdown_pane(
            "", margin=0, sizing_mode="stretch_width", css_classes=["fd-model-text"]
        )
        self._caption = pn.pane.HTML("", margin=0, sizing_mode="stretch_width", stylesheets=[_CSS])
        self._run_link = pmui.Button(
            label="Regenerate",
            icon="refresh",
            variant="text",
            size="small",
            margin=0,
            on_click=self._on_regenerate,
        )
        self._note = pn.pane.HTML("", margin=0, sizing_mode="stretch_width", stylesheets=[_CSS])
        self._progress = pmui.LinearProgress(
            variant="indeterminate", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._view = pn.Column(
            self._stale_bar,
            self._progress,
            self._text_pane,
            pn.Row(self._caption, self._run_link, margin=0, sizing_mode="stretch_width"),
            self._note,
            self._shown,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-model-node"],
            stylesheets=[_CSS],
        )
        self._update_view()

    async def _on_regenerate(self, _event=None):
        await self.regenerate()

    def _estimate_text(self) -> str:
        estimate = self._estimate
        if estimate is None and self._result is not None and self._result.cost is not None:
            estimate = self._result.cost
        return f" · about {dollars(estimate)}" if estimate is not None else ""

    @param.depends("text", "stale", "running", "message", "output", watch=True)
    def _update_view(self):
        result = self._result
        can_run = self.can_run and self.service is not None
        stale = self.stale and result is not None
        self._stale_bar.visible = stale
        if stale:
            who = "" if can_run else " · an editor can regenerate it"
            self._stale_text.object = f"<b>Stale: data changed</b>{who}"
            self._regenerate_button.param.update(
                visible=can_run,
                label=f"Regenerate{self._estimate_text()}",
                disabled=self.running,
            )
        if result is None:
            if self.running:
                waiting = "Asking the model…"
            elif not self._inputs():
                waiting = "Connect a table, chart or text to summarize."
            elif self.service is None:
                waiting = "No model is configured for this app."
            elif not can_run:
                waiting = "Not generated yet. An editor can generate it."
            else:
                waiting = "Not generated yet."
            self._text_pane.object = f"*{waiting}*"
        else:
            # The answer may echo whatever the data holds, so it is shown as text, never as markup.
            self._text_pane.object = escape_markdown(result.text)
        self._text_pane.css_classes = ["fd-model-text"] + (["fd-model-faded"] if stale else [])
        if result is not None:
            kept = " · kept from the last run" if stale else ""
            self._caption.object = (
                '<span class="fd-model-caption"><span class="fd-model-spark" '
                f'aria-hidden="true">\u2726</span> {html.escape(result.caption())}'
                f"{kept}</span>"
            )
        self._caption.visible = result is not None
        self._run_link.param.update(
            visible=can_run and not stale and self._inputs() != {},
            label="Generate" if result is None else "Regenerate",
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
