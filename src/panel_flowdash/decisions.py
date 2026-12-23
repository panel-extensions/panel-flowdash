"""Decisions: typed, closed questions a Model node answers, with a probability per option.

A :class:`Question` is a *Noul* (yes or no, answered with the probability of
yes), a *Choice* between named options, or a *Score* on a scale whose levels
have a legend. Its :class:`Answer` gives every option's probability, the
chosen option and, where the provider has one, a confidence. A Model node in
Decide mode asks it about its inputs as a whole, or about every row of a
table, and publishes a :class:`Decision`; the gate nodes in
:mod:`panel_flowdash.gate_nodes` read it to decide what runs downstream.

Who answers is up to the app. ``FlowDashApp(decision_provider=...)`` takes a
:data:`DecisionProvider`, a callable given a :class:`DecisionRequest` (the
question, one text per item and, for a per-row run, the rows) that returns
one answer per item; one that takes a second argument also gets a
:class:`DecisionContext` to report its model calls through, which counts and
audits them and stops the run at the node's cost cap. Lumen registers its
calibrated decision model this way.
Without one, the node asks its configured model for the answer and each
option's probability with structured output; those probabilities are the
model's own estimate, not calibrated, and the node says so.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import json
import math
import threading
import typing as t
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from panel_flowdash.ai import check_cost, model_base_url, provider_config, provider_name

if t.TYPE_CHECKING:
    from panel_flowdash.model_node import ModelService

KINDS = {"Yes or no (Noul)": "noul", "Choice": "choice", "Score": "score"}
NOUL_OPTIONS = ("yes", "no")
#: Items the default provider asks about in one request.
BATCH_SIZE = 20
#: Output tokens the default provider is assumed to use per item, for estimates.
TOKENS_PER_ITEM = 60
_ROW_CACHE_SIZE = 4096

DEFAULT_INSTRUCTIONS = (
    "You answer a closed question about each item you are given. For every item, give the "
    "probability of each allowed option (they sum to 1), the option you pick, and your "
    "confidence from 0 to 1 that the evidence in the item is enough to answer. Use only "
    "what the item says; when it does not say enough, spread the probability and lower "
    "the confidence rather than guess."
)


@dataclass(frozen=True)
class Question:
    """A closed question: its *kind*, its text and its options.

    A Noul's options are always ``yes`` and ``no``. A Score's options are the
    legend of its scale, lowest first, and its levels are numbered from 1.
    """

    kind: str
    text: str
    options: tuple[str, ...] = ()

    def __post_init__(self):
        """Check the kind, give a Noul its options and drop blank or repeated ones."""
        if self.kind not in KINDS.values():
            raise ValueError(f"A question is a noul, choice or score, not {self.kind!r}.")
        if self.kind == "noul":
            object.__setattr__(self, "options", NOUL_OPTIONS)
        else:
            options = tuple(dict.fromkeys(o.strip() for o in self.options if o and o.strip()))
            object.__setattr__(self, "options", options)

    @property
    def ready(self) -> str | None:
        """Return why the question cannot be asked yet, None when it can."""
        if not self.text.strip():
            return "Write the question to ask."
        if self.kind != "noul" and len(self.options) < 2:
            return (
                "Give at least two options."
                if self.kind == "choice"
                else ("Give at least two levels of the scale.")
            )
        names: dict[str, str] = {}
        for option in self.options:
            if (other := names.setdefault(p_column(option), option)) != option:
                return f"{other!r} and {option!r} differ only in case or spacing: rename one."
        return None

    def label(self, option: str) -> str:
        """Return how *option* is shown: a Score's level with its number."""
        if self.kind == "score" and option in self.options:
            return f"{self.options.index(option) + 1} {option}"
        return option

    def to_data(self) -> dict[str, t.Any]:
        """Return the question as JSON-ready data, as a provider and the cache key see it."""
        return {"kind": self.kind, "text": self.text, "options": list(self.options)}

    @classmethod
    def from_data(cls, data: t.Any) -> Question | None:
        """Return the question stored as *data*, None when it is not one."""
        if not isinstance(data, Mapping):
            return None
        try:
            return cls(str(data["kind"]), str(data["text"]), tuple(data.get("options") or ()))
        except (KeyError, ValueError):
            return None


@dataclass(frozen=True)
class Answer:
    """The answer to a question about one item."""

    answer: str
    probabilities: Mapping[str, float]
    confidence: float | None = None
    score: float | None = None
    cost: float | None = None

    def p(self, option: str | None = None) -> float:
        """Return the probability of *option*: by default of yes for a Noul, else of the answer."""
        if option is None:
            option = (
                "yes"
                if "yes" in self.probabilities and "no" in self.probabilities
                else (self.answer)
            )
        return float(self.probabilities.get(option, 0.0))

    def to_data(self) -> dict[str, t.Any]:
        """Return the answer as JSON-ready data."""
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_data(cls, data: t.Any) -> Answer | None:
        """Return the answer stored as *data*, None when it is not one."""
        if not isinstance(data, Mapping):
            return None
        try:
            return cls(
                answer=str(data["answer"]),
                probabilities={str(k): float(v) for k, v in data["probabilities"].items()},
                confidence=None if data.get("confidence") is None else float(data["confidence"]),
                score=None if data.get("score") is None else float(data["score"]),
                cost=None if data.get("cost") is None else float(data["cost"]),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            return None


def _number(value: t.Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalize_answer(question: Question, raw: t.Any) -> Answer:
    """Return *raw*, an :class:`Answer` or a mapping a provider gave, as a valid answer to *question*.

    Probabilities of options the question does not have are dropped, missing
    ones are 0, and the rest are scaled to sum to 1. A Noul may be given just
    ``p``, the probability of yes. The answer is the most probable option
    unless the provider named a valid one. A Score's ``score`` is its
    expected level. Raises ValueError when *raw* gives no probability at all.
    """
    if isinstance(raw, Answer):
        raw = raw.to_data()
    if not isinstance(raw, Mapping):
        raise ValueError(f"An answer is a mapping, not {type(raw).__name__}.")
    given = raw.get("probabilities")
    probabilities: dict[str, float] = {}
    if isinstance(given, Mapping):
        lowered = {str(k).strip().lower(): v for k, v in given.items()}
        for option in question.options:
            value = _number(lowered.get(option.lower()))
            probabilities[option] = max(0.0, value) if value is not None else 0.0
    elif question.kind == "noul" and _number(raw.get("p")) is not None:
        p = min(1.0, max(0.0, _number(raw["p"])))
        probabilities = {"yes": p, "no": 1 - p}
    total = sum(probabilities.values())
    if not probabilities or total <= 0:
        raise ValueError("The answer gives no probability for any option.")
    probabilities = {k: v / total for k, v in probabilities.items()}
    named = str(raw.get("answer") or "").strip().lower()
    answer = next((o for o in question.options if o.lower() == named), None)
    if answer is None:
        answer = max(probabilities, key=probabilities.__getitem__)
    confidence = _number(raw.get("confidence"))
    score = None
    if question.kind == "score":
        score = sum((i + 1) * probabilities[o] for i, o in enumerate(question.options))
    return Answer(
        answer=answer,
        probabilities=probabilities,
        confidence=None if confidence is None else min(1.0, max(0.0, confidence)),
        score=score,
        cost=_number(raw.get("cost")),
    )


@dataclass(frozen=True)
class DecisionRequest:
    """What a decision provider is asked: one answer per item.

    ``items`` are the texts the provider reads, as much of the inputs as the
    node's sharing level and masking let through: the node's whole message,
    or one row each. ``rows`` are those rows as mappings for a per-row run,
    None otherwise. ``model`` is the configured model the node is set to,
    which a provider may use or ignore.
    """

    question: Question
    items: Sequence[str]
    rows: Sequence[Mapping[str, t.Any]] | None = None
    model: str | None = None
    instructions: str = DEFAULT_INSTRUCTIONS


@dataclass
class DecisionContext:
    """Who a decision is for and what the run may spend, given to a provider that takes it.

    ``person`` is who runs the node, ``asset`` the dashboard or report it is
    on (its ``id``, ``title`` and ``kind``) and ``node`` the node's name.
    ``cost_cap`` is the node's cap per run in US dollars (None: no cap).
    ``spent`` and ``calls`` are what the calls recorded so far cost and how
    many there were, and ``refused`` why the run was stopped, if it was;
    they are read, not set, by a provider.

    A provider that calls a model reports each call with
    :meth:`record_model_call`, which counts it in the app's usage ledger and
    audit log. Once the run's spend passes the node's cap, or a model the
    app configures reaches its limit, it raises
    :class:`~panel_flowdash.model_node.ModelRefused`: let that propagate to
    stop the run. A run that was refused fails even if the provider catches
    the refusal and returns answers.
    """

    person: str | None = None
    asset: Mapping[str, t.Any] | None = None
    node: str | None = None
    cost_cap: float | None = None
    spent: float = field(default=0.0, init=False)
    calls: int = field(default=0, init=False)
    refused: str | None = field(default=None, init=False)
    _record: Callable[[str, t.Any, float | None], None] | None = field(default=None, repr=False)
    _limit: Callable[[str], str | None] | None = field(default=None, repr=False)
    _spender: str = field(default="The decision provider", repr=False)

    @property
    def remaining(self) -> float | None:
        """What the run may still spend in US dollars under the node's cap, None without a cap."""
        return None if self.cost_cap is None else max(self.cost_cap - self.spent, 0.0)

    def record_model_call(
        self, model: str, usage: t.Any = None, cost: float | None = None
    ) -> None:
        """Count a call to *model* that used *usage* and cost *cost* US dollars (None: unknown).

        *usage* is a mapping or an object with ``input_tokens`` and
        ``output_tokens``, e.g. pydantic-ai's ``RunUsage``. Raises
        ``ModelRefused`` once the run is over the node's cap, or *model*,
        when the app configures it, is over its limits.
        """
        self._count(model, usage, cost, limits=True)

    def _count(self, model: str, usage: t.Any, cost: float | None, limits: bool) -> None:
        # The default provider plans each batch through the model's limits and
        # fallbacks itself, so it checks only the node's cap (limits=False).
        from panel_flowdash.model_node import ModelRefused, dollars

        check_cost(cost)
        self.calls += 1
        self.spent += cost or 0.0
        if self._record is not None:
            self._record(model, usage, cost)
        if self.cost_cap is not None and self.spent > self.cost_cap:
            self.refused = (
                f"{self._spender} spent {dollars(self.spent)}, over the node's cap of "
                f"{dollars(self.cost_cap)} per run."
            )
        elif limits and self._limit is not None:
            self.refused = self._limit(model)
        if self.refused is not None:
            raise ModelRefused(self.refused)


#: A callable answering a :class:`DecisionRequest` with one answer per item,
#: as :class:`Answer` objects or mappings (``answer``, ``probabilities``,
#: ``confidence``, optionally ``cost``); it may be async. One that takes a
#: second argument is also given a :class:`DecisionContext` to report its
#: model calls through (see :func:`takes_context`). Set ``label`` on it to
#: name it in captions, and ``calibrated = False`` if its probabilities are
#: not calibrated. A provider with its own endpoint can expose
#: ``cache_identity`` as a non-secret (provider name, base URL, model id)
#: tuple. Use a property if the endpoint can change between calls.
DecisionProvider = Callable[..., "Sequence[Answer | Mapping] | Awaitable[Sequence]"]


def takes_context(provider: t.Any) -> bool:
    """Return whether *provider* takes a :class:`DecisionContext` after the request.

    It does when its second parameter is named ``context`` or is a
    positional one without a default; ``def decide(request, batch_size=20)``
    and ``def decide(*args)`` are not given one.
    """
    try:
        params = list(inspect.signature(provider).parameters.values())
    except (TypeError, ValueError):
        return False
    if len(params) < 2 or params[0].kind not in _POSITIONAL:
        return False
    second = params[1]
    return second.kind in _POSITIONAL and (
        second.name == "context" or second.default is inspect.Parameter.empty
    )


_POSITIONAL = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)


def provider_label(provider: t.Any) -> str:
    """Return the name a provider is shown with."""
    return str(getattr(provider, "label", None) or "Decision model")


def _configured_url(service: ModelService, name: str | None) -> str | None:
    if name and (url := provider_config(service.ai, name).get("base_url")):
        return model_base_url(name, str(url).strip())
    return None


def _model_endpoint(
    service: ModelService, model_id: str | None
) -> tuple[str | None, t.Any, str | None]:
    entry = service.entries.get(model_id or "")
    if entry is None or entry.model is None:
        name = provider_name(model_id or "")
        return name, _configured_url(service, name), model_id
    # A supplied client bypasses the project's provider configuration.
    client = entry.model
    if isinstance(client, str):
        return provider_name(client), None, client
    backend = getattr(client, "provider", None)
    base_url = getattr(backend, "base_url", None) or getattr(client, "base_url", None)
    return (
        getattr(client, "system", entry.provider),
        base_url,
        getattr(client, "model_name", model_id),
    )


def _provider_endpoint(service: ModelService) -> tuple[str | None, t.Any, str | None]:
    # The decision provider need not use the node's chat model or its endpoint.
    provider = service.decision_provider
    spec = getattr(provider, "model", None)
    if isinstance(spec, Mapping):
        model, url = spec.get("id"), spec.get("base_url")
    elif isinstance(spec, str):
        model, url = spec, None
    else:
        model = getattr(spec, "id", None) or getattr(spec, "model_name", None)
        url = getattr(spec, "base_url", None)
    if not isinstance(model, str):
        model_id = getattr(provider, "model_id", None)
        model = model_id if isinstance(model_id, str) else None
    name = getattr(provider, "provider", None)
    if not isinstance(name, str):
        name = provider_name(model or "")
    base_url = getattr(provider, "base_url", None) or url or _configured_url(service, name)
    return name, base_url, model


def _endpoint_url(base_url: t.Any) -> tuple[str, str, str] | None:
    if not base_url:
        return None
    raw = str(base_url).strip()
    url = urlsplit(raw)
    if not url.netloc:
        # Without //, urlsplit treats user:password@host as a scheme and path.
        url = urlsplit(f"//{raw}")
    return url.scheme, url.netloc.rsplit("@", 1)[-1].lower(), url.path.rstrip("/")


def decision_identity(service: ModelService, model_id: str | None) -> str:
    """Identify the endpoint before a cache lookup, without building a client or resolving a key."""
    provider = service.decision_provider
    if provider is None:
        name, base_url, model = _model_endpoint(service, model_id)
        # Keep stored keys when the node's model id already identifies the default endpoint.
        if not base_url and model == model_id and name == provider_name(model_id or ""):
            return "model"
        return json.dumps(("model", name, _endpoint_url(base_url), model))

    kind = provider if inspect.isroutine(provider) else type(provider)
    match getattr(provider, "cache_identity", None):
        case (str() | None as name, base_url, str() | None as model):
            label = None
        case _:
            name, base_url, model = _provider_endpoint(service)
            # Instances can share a URL but hide the model behind different labels.
            label = provider_label(provider) if model is None else None
    return json.dumps(
        (kind.__module__, kind.__qualname__, name, _endpoint_url(base_url), model, label)
    )


def provider_calibrated(provider: t.Any) -> bool:
    """Return whether a provider's probabilities are calibrated: True unless it says otherwise."""
    return bool(getattr(provider, "calibrated", True))


async def call_provider(
    provider: t.Any, request: DecisionRequest, context: DecisionContext | None = None
) -> list[Answer]:
    """Ask *provider* and return its answers, normalized, one per item.

    A provider that takes a second argument is given *context*, or an
    empty one. Raises ValueError when it gives a different number of answers.
    """
    if takes_context(provider):
        result = provider(request, context if context is not None else DecisionContext())
    else:
        result = provider(request)
    if inspect.isawaitable(result):
        result = await result
    answers = [normalize_answer(request.question, raw) for raw in (result or [])]
    if len(answers) != len(request.items):
        raise ValueError(
            f"The decision provider gave {len(answers)} answers for {len(request.items)} items."
        )
    return answers


# --------------------------------------------------------------------------
# The default provider: the configured model with structured output
# --------------------------------------------------------------------------


def _batch_prompt(request: DecisionRequest, items: Sequence[str], start: int) -> str:
    q = request.question
    options = ", ".join(f'"{o}"' for o in q.options)
    if q.kind == "score":
        legend = "; ".join(f"{i + 1} = {o}" for i, o in enumerate(q.options))
        kind = f"Score each item on this scale ({legend}); the options are the levels' names."
    elif q.kind == "noul":
        kind = 'Answer "yes" or "no" for each item.'
    else:
        kind = "Pick one option for each item."
    lines = [f"Question: {q.text.strip()}", kind, f"Allowed options: {options}.", ""]
    for i, item in enumerate(items):
        lines.append(f"## Item {start + i}\n{item}")
    return "\n".join(lines)


async def llm_decide(
    service: ModelService,
    model_id: str,
    request: DecisionRequest,
    context: DecisionContext | None = None,
) -> list[Answer]:
    """Answer *request* with the configured model *model_id*, at most :data:`BATCH_SIZE` items per request.

    Each request goes through the model's limits and fallbacks and is
    counted, as a Summarize run is, through *context* when given, so that
    a run past the node's cap asks no further batches. The model gives the
    probabilities itself, so they are not calibrated.
    """
    from pydantic import BaseModel, Field

    from panel_flowdash.model_node import ModelRefused, result_cost

    try:
        from pydantic_ai import Agent
    except ImportError as exc:
        raise ModelRefused("Model nodes need pydantic-ai: install panel-flowdash[agent].") from exc

    class ItemAnswer(BaseModel):
        item: int = Field(description="The item's number.")
        answer: str = Field(description="The option picked.")
        probabilities: dict[str, float] = Field(description="Each allowed option's probability.")
        confidence: float = Field(ge=0, le=1)

    class Answers(BaseModel):
        answers: list[ItemAnswer]

    answers: list[Answer] = []
    for start in range(0, len(request.items), BATCH_SIZE):
        chunk = list(request.items[start : start + BATCH_SIZE])
        chosen, _note = service.plan(model_id)
        if chosen is None:
            raise ModelRefused(_note or "No model is available.")
        entry = service.entries.get(chosen)
        settings = {**(entry.settings if entry is not None else {}), "temperature": 0.0}
        agent = Agent(
            service.model(chosen), instructions=request.instructions, output_type=Answers
        )
        try:
            result = await agent.run(_batch_prompt(request, chunk, start), model_settings=settings)
        except BaseException:
            service.record(
                chosen, None, status="failed", node=context.node if context is not None else None
            )
            raise
        cost = result_cost(result)
        if context is not None:
            try:
                context._count(chosen, result.usage, cost, limits=False)
            except ModelRefused:
                # The last batch is paid for and completes the run, so its answers are kept.
                if start + len(chunk) < len(request.items):
                    raise
                context.refused = None
        else:
            service.record(chosen, cost, usage=result.usage)
        by_item = {a.item: a for a in result.output.answers}
        share = None if cost is None else cost / len(chunk)
        for i in range(start, start + len(chunk)):
            given = by_item.get(i)
            if given is None:
                raise ValueError(f"The model gave no answer for item {i}.")
            answer = normalize_answer(request.question, given.model_dump())
            answers.append(Answer(**{**asdict(answer), "cost": share}))
    return answers


# --------------------------------------------------------------------------
# Rows and the per-row cache
# --------------------------------------------------------------------------


def row_text(row: Mapping[str, t.Any]) -> str:
    """Return what a decision provider reads of one row: its columns and values as JSON."""
    return json.dumps(dict(row), default=str, ensure_ascii=False)


def answer_key(
    question: Question,
    model: str | None,
    provider: str,
    text: str,
    instructions: str = DEFAULT_INSTRUCTIONS,
    scope: str = "",
) -> str:
    """Return the key an answer about *text* is cached under.

    It covers the item, question, model, provider and instructions, and
    *scope*: whom the answer is for, when the provider is told (see
    :func:`takes_context`) and so may answer each person or dashboard
    differently.
    """
    parts: dict[str, t.Any] = {
        "q": question.to_data(),
        "model": model,
        "provider": provider,
        "item": text,
    }
    # Left out at their defaults, so the keys of answers stored with dashboards stay valid.
    if instructions != DEFAULT_INSTRUCTIONS:
        parts["instructions"] = instructions
    if scope:
        parts["scope"] = scope
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:32]


_ROW_CACHE: OrderedDict[tuple[str, str], Answer] = OrderedDict()
# Sessions read and fill the cache from several threads; an eviction between a
# lookup and its move_to_end would otherwise raise KeyError.
_ROW_CACHE_LOCK = threading.Lock()


def cached_answer(key: str, scope: str | None = "") -> Answer | None:
    """Return the answer cached under *key* for *scope* in this process, None if there is none.

    *scope* says whom the answer was for (see
    :meth:`~panel_flowdash.model_node.ModelService.cache_scope`); None
    reads nothing.
    """
    if scope is None:
        return None
    with _ROW_CACHE_LOCK:
        answer = _ROW_CACHE.get((scope, key))
        if answer is not None:
            _ROW_CACHE.move_to_end((scope, key))
    return answer


def remember_answer(key: str, answer: Answer, scope: str | None = "") -> None:
    """Cache *answer* under *key* for the nodes of this process asking for *scope*; None keeps nothing."""
    if scope is None:
        return
    with _ROW_CACHE_LOCK:
        _ROW_CACHE[(scope, key)] = answer
        _ROW_CACHE.move_to_end((scope, key))
        while len(_ROW_CACHE) > _ROW_CACHE_SIZE:
            _ROW_CACHE.popitem(last=False)


# --------------------------------------------------------------------------
# What a decision publishes
# --------------------------------------------------------------------------


def fraction(p: float) -> str:
    """Return a probability as two decimals."""
    return f"{p:.2f}"


@dataclass(frozen=True)
class Decision:
    """A Model node's decision, as published on its ``decision`` output.

    ``answers`` holds one answer for a decision over the whole input, or one
    per row, in the table's order, for a per-row one. ``error`` says why the
    decision could not be made (no model, a limit, a failed provider), which a
    gate treats by its failure policy.
    """

    question: Question
    answers: tuple[Answer, ...] = ()
    per_row: bool = False
    node: str | None = None
    label: str = ""
    calibrated: bool = False
    cost: float | None = None
    at: str | None = None
    key: str | None = None
    error: str | None = None
    row_keys: tuple[str, ...] = field(default=(), repr=False)

    @property
    def answer(self) -> Answer | None:
        """The answer of a decision over the whole input, None for a per-row one."""
        return self.answers[0] if self.answers and not self.per_row else None

    @property
    def name(self) -> str:
        """What the decision is called in reasons: its node's name, else its question."""
        return self.node or self.question.text.strip().rstrip("?")

    def summary(self) -> str:
        """Return one sentence with the decision's outcome, for its text output and the canvas."""
        if self.error:
            return f"No decision: {self.error}"
        if self.per_row:
            counts: dict[str, int] = {}
            for a in self.answers:
                counts[a.answer] = counts.get(a.answer, 0) + 1
            parts = [f"{n} {self.question.label(o)}" for o, n in counts.items()]
            return f"{len(self.answers)} rows: " + ", ".join(parts)
        answer = self.answer
        if answer is None:
            return "No decision yet."
        q = self.question
        if q.kind == "noul":
            return f"{self.name}: p = {fraction(answer.p())}"
        if q.kind == "score":
            return f"{self.name}: {answer.score:.1f} ({q.label(answer.answer)}, p = {fraction(answer.p())})"
        return f"{self.name}: {answer.answer}, p = {fraction(answer.p())}"

    def caption(self) -> str:
        """Return who decided, when and at what cost, and whether the probabilities are calibrated."""
        parts = [f"Decided by {self.label or 'a model'}"]
        if self.at:
            try:
                parts[0] += " at " + dt.datetime.fromisoformat(self.at).astimezone().strftime(
                    "%H:%M"
                )
            except ValueError:
                pass
        if self.per_row:
            parts.append(f"{len(self.answers)} rows")
        if self.cost is not None:
            from panel_flowdash.model_node import dollars

            parts.append(dollars(self.cost))
        if not self.calibrated:
            parts.append("uncalibrated")
        return " · ".join(parts)


#: The columns a per-row decision adds besides its ``p_`` ones.
DECISION_COLUMNS = ("choice", "score", "confidence")

#: The key in a decided table's ``attrs`` that holds the question's text.
QUESTION_ATTR = "flowdash_question"


def p_column(option: str) -> str:
    """Return the name of the column holding *option*'s probability."""
    return "p_" + "_".join(option.lower().split())


def column_clash(question: Question, columns: Iterable[t.Any]) -> list[str]:
    """Return the *columns* of a table a per-row decision about *question* would overwrite."""
    added = {*DECISION_COLUMNS, *(p_column(o) for o in question.options)}
    return [str(c) for c in columns if str(c) in added or str(c).startswith("p_")]


def decision_columns(question: Question, answers: Sequence[Answer]) -> dict[str, list[t.Any]]:
    """Return the columns a per-row decision adds to its table, by name.

    A Choice or Noul adds its answer (named ``choice``), ``p_<option>`` per
    option and ``confidence``; a Score adds ``score`` (the expected level), its
    ``p_<level>`` columns and ``confidence``.
    """
    head = "score" if question.kind == "score" else "choice"
    columns: dict[str, list[t.Any]] = {
        head: [a.score if question.kind == "score" else a.answer for a in answers]
    }
    for option in question.options:
        columns[p_column(option)] = [a.probabilities.get(option, 0.0) for a in answers]
    columns["confidence"] = [a.confidence for a in answers]
    return columns


# --------------------------------------------------------------------------
# Gates
# --------------------------------------------------------------------------

#: What a gate does when its decision could not be made.
FAILURE_POLICIES = {"Fail closed: skip what it holds": "closed", "Fail open: let it run": "open"}


def outcome(p: float, threshold: float, review_from: float | None = None) -> str:
    """Return ``"pass"``, ``"review"`` or ``"fail"`` for probability *p*.

    *p* passes at or above *threshold*. With *review_from* below the
    threshold, a *p* between the two needs a person's review instead of failing.
    """
    if p >= threshold:
        return "pass"
    if review_from is not None and review_from < threshold and p >= review_from:
        return "review"
    return "fail"


def now() -> str:
    """Return the current time as stored with decisions and reviews."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


__all__ = [
    "DECISION_COLUMNS",
    "KINDS",
    "QUESTION_ATTR",
    "Answer",
    "Decision",
    "DecisionContext",
    "DecisionProvider",
    "DecisionRequest",
    "Question",
    "call_provider",
    "column_clash",
    "decision_columns",
    "llm_decide",
    "normalize_answer",
    "outcome",
    "takes_context",
]
