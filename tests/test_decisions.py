"""Decide mode, gates, routes, row gates and lazy evaluation behind a closed gate."""

import asyncio
import getpass
import json
from types import SimpleNamespace

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import decisions, model_node, register
from panel_flowdash.ai import ModelEntry, UsageLedger
from panel_flowdash.decisions import Answer, Decision, Question, normalize_answer, outcome
from panel_flowdash.editor import FlowDash
from panel_flowdash.export.build import ExportContext, _Builder
from panel_flowdash.gate_nodes import Gate, Route, RowGate
from panel_flowdash.model_node import CONTEXT_KEY, ModelService
from panel_flowdash.util import Skipped

ME = getpass.getuser()
MODEL = "Models/Model"


@register(
    page=False, component=True, title="Genes", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Genes(Viewer):
    """Publishes a few genes, all of them or one subtype's."""

    subtype = param.String(default="All")

    @param.output(param.DataFrame)
    @param.depends("subtype")
    def rows(self):
        df = pd.DataFrame(
            {
                "gene": ["EGFR", "KRAS", "MET", "NKX2-1"],
                "hr": [0.95, 0.55, 0.91, 0.32],
                "kind": ["a", "b", "a", "b"],
            }
        )
        return df if self.subtype == "All" else df[df.kind == self.subtype].reset_index(drop=True)

    def __panel__(self):
        return "genes"


RUNS: list[str] = []


@register(
    page=False,
    component=True,
    title="Expensive",
    requires=[{"key": "value", "required": False, "blocking": False}],
    provides=[{"key": "out"}],
)
class Expensive(Viewer):
    """Counts its runs, standing in for a costly summary or query."""

    value = param.Parameter(default=None)
    out = param.Parameter(default=None)

    @param.depends("value", watch=True)
    def _run(self):
        RUNS.append(self.name)
        self.out = self.value

    def __panel__(self):
        return "expensive"


@register(
    page=False,
    component=True,
    title="Pair",
    requires=[
        {"key": "a", "required": False, "blocking": False},
        {"key": "b", "required": False, "blocking": False},
    ],
    provides=[{"key": "out"}],
)
class Pair(Viewer):
    """Counts its runs over two inputs."""

    a = param.Parameter(default=None)
    b = param.Parameter(default=None)
    out = param.Parameter(default=None)

    @param.depends("a", "b", watch=True)
    def _run(self):
        RUNS.append(self.name)
        self.out = (self.a, self.b)

    def __panel__(self):
        return "pair"


class Provider:
    """A calibrated decision provider: a Noul's p is a row's ``hr``, or a fixed value."""

    label = "Jev Calibrated"

    def __init__(self, p=0.9):
        self.p = p
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.rows is not None:
            return [{"p": row["hr"], "confidence": 0.8, "cost": 0.001} for row in request.rows]
        return [{"p": self.p, "confidence": 0.7, "cost": 0.002} for _ in request.items]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    model_node._CACHE.clear()
    decisions._ROW_CACHE.clear()
    RUNS.clear()
    monkeypatch.setattr(model_node, "estimate_cost", lambda *_a: None)
    yield
    model_node._CACHE.clear()
    decisions._ROW_CACHE.clear()


def _service(provider=None, ledger=None, function=None, audit=None):
    luna = ModelEntry(
        "fn:luna", label="Luna", model=FunctionModel(function or (lambda m, i: None))
    )
    return ModelService(
        entries={"fn:luna": luna},
        ledger=ledger or UsageLedger(),
        user=ME,
        default="fn:luna",
        decision_provider=provider,
        audit=audit,
    )


def _editor(service, **config):
    editor = FlowDash(
        {"Demo/genes": Genes, "Demo/expensive": Expensive, "Demo/pair": Pair},
        notifications=False,
        include_builtin_components=True,
        context={CONTEXT_KEY: service},
    )
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(MODEL, config={"mode": "decide", **config}, position=(320, 0))
    editor.connect(source, "rows", node, "data")
    return editor, source, node


def _gated(editor, source, node, **gate_config):
    gate = editor.add_component("Models/Gate", config=gate_config or None, position=(640, 0))
    editor.connect(node, "decision", gate, "decision")
    editor.connect(source, "rows", gate, "value")
    first = editor.add_component("Demo/expensive", position=(960, 0))
    second = editor.add_component("Demo/expensive", position=(1280, 0))
    editor.connect(gate, "result", first, "value")
    editor.connect(first, "out", second, "value")
    return gate, first, second


def _i(editor, node):
    return editor._component_instances[node]


# --------------------------------------------------------------------------
# Answers and outcomes
# --------------------------------------------------------------------------


def test_answers_are_normalized_to_the_questions_options():
    choice = Question("choice", "Which modality?", ("small molecule", "antibody", "PROTAC"))
    answer = normalize_answer(
        choice, {"probabilities": {"Antibody": 3, "small molecule": 1, "other": 5}}
    )
    assert answer.answer == "antibody"
    assert answer.probabilities == {"small molecule": 0.25, "antibody": 0.75, "PROTAC": 0.0}
    noul = normalize_answer(Question("noul", "Plausible?"), {"p": 0.3, "confidence": 2})
    assert noul.answer == "no" and noul.p() == pytest.approx(0.3) and noul.confidence == 1.0
    score = normalize_answer(
        Question("score", "Quality?", ("poor", "fair", "good")),
        {"probabilities": {"poor": 0, "fair": 0.5, "good": 0.5}},
    )
    assert score.score == pytest.approx(2.5)
    with pytest.raises(ValueError):
        normalize_answer(choice, {"probabilities": {"other": 1}})


def test_two_thresholds_give_pass_review_and_fail():
    assert outcome(0.8, 0.7, 0.5) == "pass"
    assert outcome(0.6, 0.7, 0.5) == "review"
    assert outcome(0.4, 0.7, 0.5) == "fail"
    assert outcome(0.6, 0.7) == "fail"


# --------------------------------------------------------------------------
# Lazy evaluation in the graph
# --------------------------------------------------------------------------


async def test_nothing_behind_a_closed_gate_runs():
    provider = Provider(p=0.32)
    editor, source, node = _editor(_service(provider), question="Plausible target?")
    gate, first, second = _gated(editor, source, node)
    RUNS.clear()
    await _i(editor, node).regenerate()
    assert _i(editor, gate).state == "closed"
    assert _i(editor, gate).reason.startswith("Skipped: ")
    assert "p = 0.32 < 0.70" in _i(editor, gate).reason
    # A change upstream reaches the gate, but nothing behind it computes.
    _i(editor, source).subtype = "a"
    assert RUNS == []
    skipped = editor.graph.skipped(first)
    assert skipped is not None and "no decision yet" in skipped.reason
    assert editor.graph.skipped(second) == skipped


async def test_a_gate_that_opens_runs_what_it_held_once_with_the_latest_inputs():
    provider = Provider(p=0.32)
    editor, source, node = _editor(_service(provider), question="Plausible target?")
    gate, first, second = _gated(editor, source, node)
    model = _i(editor, node)
    await model.regenerate()
    RUNS.clear()
    _i(editor, source).subtype = "b"
    assert RUNS == []
    provider.p = 0.91
    await model.regenerate()
    assert _i(editor, gate).state == "open"
    assert RUNS == [_i(editor, first).name, _i(editor, second).name]
    assert list(_i(editor, second).out.gene) == ["KRAS", "NKX2-1"]
    assert editor.graph.skipped(first) is None and editor.graph.skipped(second) is None


async def test_two_gates_on_a_node_need_both_and_any_of_needs_one():
    provider = Provider(p=0.9)
    editor, source, node = _editor(_service(provider), question="Plausible?")
    await _i(editor, node).regenerate()
    open_gate = editor.add_component("Models/Gate", position=(0, 300))
    closed_gate = editor.add_component(
        "Models/Gate", config={"threshold": 0.95}, position=(0, 400)
    )
    for gate in (open_gate, closed_gate):
        editor.connect(node, "decision", gate, "decision")
        editor.connect(source, "rows", gate, "value")
    either = editor.add_component("Models/Any of", position=(300, 300))
    editor.connect(open_gate, "result", either, "values")
    editor.connect(closed_gate, "result", either, "values")
    after_either = editor.add_component("Demo/expensive", position=(600, 300))
    editor.connect(either, "value", after_either, "value")
    assert editor.graph.skipped(either) is None
    assert list(_i(editor, after_either).out.gene) == ["EGFR", "KRAS", "MET", "NKX2-1"]
    both = editor.add_component("Demo/pair", position=(600, 400))
    RUNS.clear()
    editor.connect(open_gate, "result", both, "a")
    editor.connect(closed_gate, "result", both, "b")
    assert editor.graph.skipped(both) is not None
    RUNS.clear()
    _i(editor, closed_gate).threshold = 0.5
    assert editor.graph.skipped(both) is None and RUNS.count(_i(editor, both).name) == 1


async def test_removing_the_gated_edge_releases_the_node():
    editor, source, node = _editor(_service(Provider(p=0.1)), question="Plausible?")
    gate, first, _second = _gated(editor, source, node)
    await _i(editor, node).regenerate()
    assert editor.graph.skipped(first) is not None
    editor.disconnect(gate, "result", first, "value")
    assert editor.graph.skipped(first) is None


async def test_a_skipped_block_exports_the_gates_line():
    editor, source, node = _editor(_service(Provider(p=0.1)), question="Plausible?")
    _gate, first, _second = _gated(
        editor, source, node, skipped_text="Not summarized: not plausible."
    )
    await _i(editor, node).regenerate()
    blocks = _Builder(editor, "md", False, 50).node(first)
    assert [b.reason for b in blocks] == ["Not summarized: not plausible."]


# --------------------------------------------------------------------------
# Review band and failure policy
# --------------------------------------------------------------------------


async def test_a_decision_in_the_review_band_waits_for_a_person():
    audited = []
    service = _service(Provider(p=0.6), audit=lambda kind, **f: audited.append((kind, f)))
    editor, source, node = _editor(service, question="Plausible?")
    gate, first, _second = _gated(editor, source, node, review_from=0.5)
    await _i(editor, node).regenerate()
    g = _i(editor, gate)
    assert g.state == "review"
    assert editor.graph.skipped(first).kind == "review"
    RUNS.clear()
    g.approve()
    assert g.state == "open" and g.reason.endswith("(approved)")
    assert RUNS and editor.graph.skipped(first) is None
    example = next(iter(g.reviews.values()))
    assert example["verdict"] == "pass" and example["p"] == pytest.approx(0.6)
    assert example["question"] == "Plausible?" and example["by"] == ME
    assert [kind for kind, _f in audited] == ["model_call", "review"]
    assert audited[1][1]["decision"] == "pass"


async def test_a_viewer_cannot_review():
    editor, source, node = _editor(_service(Provider(p=0.6)), question="Plausible?")
    gate, *_ = _gated(editor, source, node, review_from=0.5)
    await _i(editor, node).regenerate()
    editor.read_only = True
    _i(editor, gate).approve()
    assert _i(editor, gate).state == "review" and _i(editor, gate).reviews == {}


async def test_a_gate_fails_closed_unless_set_to_fail_open():
    service = _service()
    service.entries = {}
    service.default = None
    editor, source, node = _editor(service, question="Plausible?")
    gate, first, _second = _gated(editor, source, node)
    await _i(editor, node).regenerate()
    assert _i(editor, node).decision.error
    assert _i(editor, gate).state == "closed"
    assert editor.graph.skipped(first).reason.startswith("Skipped: No model")
    _i(editor, gate).on_failure = "open"
    assert _i(editor, gate).state == "open"
    assert editor.graph.skipped(first) is None


def test_a_gate_without_a_decision_is_closed():
    gate = Gate(value=1)
    assert gate.state == "closed" and isinstance(gate.result, Skipped)
    assert gate.result.reason == "Skipped: no decision yet"


# --------------------------------------------------------------------------
# Routes and row gates
# --------------------------------------------------------------------------


def _choice(probabilities, key="k"):
    q = Question("choice", "Modality?", tuple(probabilities))
    answer = normalize_answer(q, {"probabilities": probabilities})
    return Decision(q, (answer,), node="tractability", key=key, label="Jev", calibrated=True)


def test_a_route_runs_only_the_chosen_branch():
    route = Route(
        decision=_choice({"small molecule": 0.1, "antibody": 0.81, "PROTAC": 0.09}), value="df"
    )
    assert route.branch_2 == "df"
    assert isinstance(route.branch_1, Skipped) and route.branch_1.kind == "not_chosen"
    assert route.branch_1.reason == "Not chosen: small molecule p = 0.10"
    assert isinstance(route.branch_4, Skipped)
    assert route.reason == "Chosen: antibody p = 0.81"


def test_a_route_below_its_threshold_holds_every_branch_for_review():
    route = Route(decision=_choice({"small molecule": 0.45, "antibody": 0.55}), value="df")
    assert all(isinstance(getattr(route, f"branch_{i}"), Skipped) for i in (1, 2))
    assert route.branch_1.kind == "review"
    route.otherwise = "skip"
    assert route.branch_1.kind == "skipped"


def test_a_row_gate_splits_rows_and_a_review_moves_one():
    table = pd.DataFrame(
        {"gene": ["MET", "AURKA", "NKX2-1"], "p_yes": [0.91, 0.62, 0.32], "confidence": [1, 1, 1]}
    )
    gate = RowGate(table=table)
    assert list(gate.passed.gene) == ["MET"]
    assert list(gate.review.gene) == ["AURKA"]
    assert list(gate.rejected.gene) == ["NKX2-1"]
    gate._editor = _editable()
    key = gate._keys(table, "p_yes")[1]
    gate.decide_row(key, "pass")
    assert list(gate.passed.gene) == ["MET", "AURKA"] and gate.review.empty
    assert gate.reviews[key]["column"] == "p_yes"


def _editable(service=None):
    context = {CONTEXT_KEY: service} if service is not None else {}
    editor = type("E", (), {"read_only": False, "context": context})()
    return lambda: editor


def _rendered(viewer) -> str:
    """Return the text of every pane in a gate's view, as the browser would get it."""
    out = []

    def walk(obj):
        if hasattr(obj, "objects"):
            for o in obj.objects:
                walk(o)
        elif hasattr(obj, "object"):
            out.append(str(obj.object))

    walk(viewer._view)
    return "\n".join(out)


def test_a_row_gate_escapes_the_cells_in_its_review_queue():
    table = pd.DataFrame({"gene": ["<img src=x onerror=alert(1)>"], "p_yes": [0.6]})
    gate = RowGate(table=table)
    gate._editor = _editable()
    gate._evaluate()
    text = _rendered(gate)
    assert "&lt;img src=x onerror=alert(1)&gt;" in text and "<img" not in text


def test_a_gate_escapes_its_reason_on_the_review_card():
    q = Question("noul", "Plausible?")
    decision = Decision(q, (normalize_answer(q, {"p": 0.6}),), node="<b onmouseover=x>", key="k")
    gate = Gate(decision=decision, value=1, review_from=0.5)
    assert gate.state == "review"
    text = _rendered(gate)
    assert "&lt;b onmouseover=x&gt;" in text and "<b onmouseover" not in text


def test_a_row_verdict_holds_only_for_its_column_and_question():
    table = pd.DataFrame({"gene": ["AURKA"], "p_yes": [0.62], "p_no": [0.6]})
    table.attrs[decisions.QUESTION_ATTR] = "Plausible?"
    gate = RowGate(table=table)
    gate._editor = _editable()
    gate.decide_row(gate._keys(table, "p_yes")[0], "pass")
    assert list(gate.passed.gene) == ["AURKA"]
    gate.column = "p_no"
    assert list(gate.review.gene) == ["AURKA"]
    gate.column = "p_yes"
    other = table.copy()
    other.attrs[decisions.QUESTION_ATTR] = "Druggable?"
    gate.table = other
    assert list(gate.review.gene) == ["AURKA"]


def test_a_row_review_audits_the_row_key_not_the_row():
    audited = []
    service = _service(audit=lambda kind, **f: audited.append((kind, f)))
    table = pd.DataFrame({"gene": ["AURKA"], "secret": ["s3cr3t"], "p_yes": [0.62]})
    gate = RowGate(table=table)
    gate._editor = _editable(service)
    key = gate._keys(table, "p_yes")[0]
    gate.decide_row(key, "fail")
    assert "s3cr3t" in gate.reviews[key]["item"]
    ((kind, fields),) = audited
    assert kind == "review" and fields["details"]["row"] == key
    assert "s3cr3t" not in json.dumps(fields)


def test_a_failing_audit_is_logged(caplog):
    def audit(kind, **fields):
        raise RuntimeError("disk full")

    table = pd.DataFrame({"gene": ["AURKA"], "p_yes": [0.62]})
    gate = RowGate(table=table)
    gate._editor = _editable(_service(audit=audit))
    gate.decide_row(gate._keys(table, "p_yes")[0], "pass")
    assert list(gate.passed.gene) == ["AURKA"]
    assert "Could not audit a review" in caplog.text


def test_a_row_gate_tests_a_scores_top_level_and_rejects_rows_without_p():
    table = pd.DataFrame(
        {
            "gene": ["MET", "KRAS"],
            "score": [2.9, None],
            "p_low": [0.0, None],
            "p_mid": [0.1, None],
            "p_high": [0.9, None],
        }
    )
    gate = RowGate(table=table)
    assert list(gate.passed.gene) == ["MET"] and list(gate.rejected.gene) == ["KRAS"]
    assert "on_failure" not in RowGate.param


def test_a_route_with_a_choice_past_its_branches_applies_its_failure_policy():
    probabilities = {"a": 0.05, "b": 0.05, "c": 0.05, "d": 0.05, "e": 0.8}
    route = Route(decision=_choice(probabilities), value="df")
    assert route.chosen == "" and route.reason.startswith("Skipped: the route has 4 branches")
    assert all(getattr(route, f"branch_{i}").kind == "skipped" for i in range(1, 5))
    route.on_failure = "open"
    assert all(getattr(route, f"branch_{i}") == "df" for i in range(1, 5))


def test_a_route_warns_about_options_past_its_branches():
    from panel_flowdash import CheckWarning
    from panel_flowdash.gate_nodes import _check_route

    five = _choice({o: 0.2 for o in "abcde"})
    warning = _check_route({}, {"decision": five})
    assert isinstance(warning, CheckWarning) and "when e is picked" in warning
    assert _check_route({}, {"decision": _choice({"a": 0.5, "b": 0.5})}) is None


# --------------------------------------------------------------------------
# Decide mode
# --------------------------------------------------------------------------


async def test_a_provider_decides_about_the_whole_input():
    provider = Provider(p=0.91)
    editor, _source, node = _editor(_service(provider), question="Plausible target?")
    model = _i(editor, node)
    await model.regenerate()
    request = provider.requests[0]
    assert request.question.kind == "noul" and request.rows is None
    assert "EGFR" in request.items[0]
    assert model.decision.answer.p() == pytest.approx(0.91)
    assert model.decision.calibrated and model.decision.label == "Jev Calibrated"
    assert model.text.endswith("p = 0.91")
    assert model.output["decision"]["calibrated"] is True


async def test_per_row_decisions_add_columns_and_ask_only_about_new_rows():
    provider = Provider()
    editor, source, node = _editor(_service(provider), question="Plausible?", per_row=True)
    model = _i(editor, node)
    _i(editor, source).subtype = "a"
    await model.regenerate()
    assert [json.loads(i)["gene"] for i in provider.requests[0].items] == ["EGFR", "MET"]
    assert list(model.table.columns) == [
        "gene",
        "hr",
        "kind",
        "choice",
        "p_yes",
        "p_no",
        "confidence",
    ]
    assert list(model.table.choice) == ["yes", "yes"]
    _i(editor, source).subtype = "All"
    await model.regenerate()
    assert [json.loads(i)["gene"] for i in provider.requests[1].items] == ["KRAS", "NKX2-1"]
    assert list(model.table.p_yes) == pytest.approx([0.95, 0.55, 0.91, 0.32])
    # Back to rows all decided before: no request at all.
    _i(editor, source).subtype = "b"
    assert len(provider.requests) == 2
    assert list(model.table.gene) == ["KRAS", "NKX2-1"] and not model.stale


async def test_debounce_rechecks_confirmation(monkeypatch):
    monkeypatch.setattr(model_node, "DEBOUNCE", 0)
    provider = Provider()
    editor, source, node = _editor(
        _service(provider), question="Pass?", per_row=True, confirm_above=2, refresh="on_change"
    )
    model = _i(editor, node)
    _i(editor, source).subtype = "a"
    scheduled = model._task
    _i(editor, source).subtype = "All"
    await asyncio.gather(scheduled, return_exceptions=True)
    assert not provider.requests
    await model.regenerate()
    assert len(provider.requests[0].items) == 4


async def test_stale_decision_closes_gate_before_new_rows_run():
    editor, source, node = _editor(_service(Provider()), question="Pass?")
    gate, _, _ = _gated(editor, source, node)
    model = _i(editor, node)
    await model.regenerate()
    assert _i(editor, gate).state == "open"
    RUNS.clear()
    _i(editor, source).subtype = "b"
    assert not RUNS
    assert model.decision is None and model.stale
    await model.regenerate()
    assert len(RUNS) == 2


@pytest.mark.parametrize("change", ["rows", "to_rows", "to_whole", "remove"])
async def test_late_decision_does_not_replace_current_output(change):
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        started.set()
        await release.wait()
        return Provider()(request)

    editor, source, node = _editor(
        _service(delayed), question="Pass?", per_row=change == "to_whole"
    )
    model = _i(editor, node)
    run = asyncio.create_task(model.regenerate())
    await asyncio.wait_for(started.wait(), 3)
    if change == "rows":
        _i(editor, source).subtype = "a"
    elif change == "remove":
        editor.remove_component(node)
    else:
        model.per_row = not model.per_row
    release.set()
    await run
    assert model.decision is None and model.table is None


@pytest.mark.parametrize("remove", [False, True])
async def test_model_refresh_after_held_load_or_removal(monkeypatch, remove):
    monkeypatch.setattr(model_node, "DEBOUNCE", 0)
    provider = Provider()
    editor, _, node = _editor(_service(provider), question="Pass?", refresh="on_change")
    if remove:
        task = _i(editor, node)._task
        editor.remove_component(node)
        await asyncio.gather(task, return_exceptions=True)
        assert not provider.requests
    else:
        _i(editor, node)._task.cancel()
        with editor.holding_inputs():
            editor.load_model(editor.to_model())
        await editor.settle_held_inputs()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(provider.requests) == 1


async def test_a_large_per_row_run_waits_to_be_started_and_respects_the_row_cap(monkeypatch):
    provider = Provider()
    scheduled = []
    editor, _source, node = _editor(
        _service(provider),
        question="Plausible?",
        per_row=True,
        confirm_above=1,
        refresh="on_change",
    )
    model = _i(editor, node)
    monkeypatch.setattr(model, "_schedule", lambda delay: scheduled.append(delay))
    model.question = "Plausible target?"
    assert scheduled == [] and model._pending_rows == 4
    model.row_cap = 2
    assert await model.regenerate() is None
    assert "over the node's cap of 2 rows" in model.message
    assert provider.requests == []


async def test_a_per_row_run_needs_the_rows_shared():
    editor, _source, node = _editor(_service(Provider()), per_row=True, sharing="schema")
    assert await _i(editor, node).regenerate() is None
    assert "sample level" in _i(editor, node).message


def _structured(calls):
    def respond(messages, info):
        prompt = messages[-1].parts[-1].content
        calls.append(prompt)
        items = [
            int(line.split()[-1]) for line in prompt.splitlines() if line.startswith("## Item")
        ]
        answers = [
            {
                "item": i,
                "answer": "yes",
                "probabilities": {"yes": 0.8, "no": 0.2},
                "confidence": 0.6,
            }
            for i in items
        ]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"answers": answers})])

    return respond


async def test_structured_retry_counts_every_response(monkeypatch):
    monkeypatch.setattr(model_node, "response_cost", lambda response: 0.01)
    calls = []

    def respond(messages, info):
        if not calls:
            calls.append(messages[-1].parts[-1].content)
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {})])
        return _structured(calls)(messages[:1], info)

    ledger = UsageLedger()
    editor, _, node = _editor(
        _service(ledger=ledger, function=respond), question="Plausible?", per_row=True
    )
    await _i(editor, node).regenerate()
    assert ledger.spent("fn:luna") == pytest.approx(0.02)


async def test_without_a_provider_the_model_decides_uncalibrated_and_spends(monkeypatch):
    monkeypatch.setattr(model_node, "response_cost", lambda _r: 0.01)
    calls = []
    ledger = UsageLedger()
    service = _service(ledger=ledger, function=_structured(calls))
    editor, _source, node = _editor(service, question="Plausible?", per_row=True)
    model = _i(editor, node)
    await model.regenerate()
    assert len(calls) == 1 and 'Allowed options: "yes", "no".' in calls[0]
    assert list(model.table.p_yes) == pytest.approx([0.8] * 4)
    assert not model.decision.calibrated
    assert model.decision.caption().endswith("uncalibrated")
    assert ledger.month("fn:luna") == (0.01, 1)


class Recording:
    """A provider that takes the context and reports one model call per item."""

    label = "Jev Calibrated"

    def __init__(self, cost=0.002, model="jev:calibrated"):
        self.cost, self.model = cost, model
        self.contexts = []
        self.asked = 0

    async def __call__(self, request, context):
        self.contexts.append(context)
        answers = []
        for _ in request.items:
            self.asked += 1
            context.record_model_call(
                self.model, {"input_tokens": 40, "output_tokens": 2}, self.cost
            )
            answers.append({"p": 0.9, "confidence": 0.8, "cost": self.cost})
        return answers


def _audited():
    entries = []
    return entries, lambda kind, **fields: entries.append((kind, fields))


async def test_a_provider_gets_the_context_and_its_calls_are_counted_and_audited():
    provider = Recording()
    ledger = UsageLedger()
    audited, audit = _audited()
    service = _service(provider, ledger=ledger, audit=audit)
    service.asset = lambda: {"id": "d1", "title": "Targets", "kind": "dashboard"}
    editor, _source, node = _editor(service, question="Plausible?", per_row=True, cost_cap=0.05)
    model = _i(editor, node)
    await model.regenerate()
    (context,) = provider.contexts
    assert context.person == ME and context.asset["title"] == "Targets"
    assert context.node == model._node_name() and context.cost_cap == 0.05
    assert context.spent == pytest.approx(0.008) and context.remaining == pytest.approx(0.042)
    # Each call is counted once, not again from the answers' costs.
    assert ledger.month("jev:calibrated") == (0.008, 4) and ledger.month("fn:luna") == (0.0, 0)
    assert [kind for kind, _f in audited] == ["model_call"] * 4
    assert audited[0][1] == {
        "model": "jev:calibrated",
        "status": "success",
        "input_tokens": 40,
        "output_tokens": 2,
        "cost_usd": 0.002,
        "node": model._node_name(),
        "provider": "Jev Calibrated",
    }
    assert model._result.cost == pytest.approx(0.008)


async def test_a_provider_is_stopped_at_the_nodes_cap():
    provider = Recording(cost=0.02)
    editor, source, node = _editor(
        _service(provider), question="Plausible?", per_row=True, cost_cap=0.05
    )
    gate, first, _second = _gated(editor, source, node)
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert provider.asked == 3
    assert "spent $0.06, over the node's cap of $0.05 per run" in model.message
    # The gate behind the stopped run fails closed.
    assert model.decision.error and _i(editor, gate).state == "closed"
    assert editor.graph.skipped(first) is not None


async def test_a_provider_calling_a_configured_model_stops_at_its_limit():
    provider = Recording(cost=0.02, model="fn:luna")
    ledger = UsageLedger()
    service = _service(provider, ledger=ledger)
    service.entries["fn:luna"] = ModelEntry(
        "fn:luna", label="Luna", model=FunctionModel(lambda m, i: None), monthly_limit=0.03
    )
    editor, source, node = _editor(service, question="Plausible?", per_row=True, cost_cap=None)
    gate, first, _second = _gated(editor, source, node)
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert provider.asked == 2 and ledger.month("fn:luna") == (0.04, 2)
    assert model.message.startswith("Luna reached its monthly limit of $0.03.")
    assert "so this request uses" not in model.message
    assert model.decision.error and _i(editor, gate).state == "closed"
    assert editor.graph.skipped(first) is not None


async def test_a_provider_calling_a_model_with_a_fallback_is_still_stopped_at_its_limit():
    provider = Recording(cost=0.02, model="fn:luna")
    service = _service(provider)
    service.entries["fn:luna"] = ModelEntry(
        "fn:luna",
        label="Luna",
        model=FunctionModel(lambda m, i: None),
        monthly_limit=0.03,
        fallback="fn:sol",
    )
    service.entries["fn:sol"] = ModelEntry(
        "fn:sol", label="Sol", model=FunctionModel(lambda m, i: None)
    )
    editor, _source, node = _editor(service, question="Plausible?", per_row=True, cost_cap=None)
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert provider.asked == 2 and "Luna reached its monthly limit" in model.message
    assert "Sol" not in model.message


class Swallowing(Recording):
    """A provider that catches every error around its model call and goes on."""

    async def __call__(self, request, context):
        answers = []
        for _ in request.items:
            self.asked += 1
            try:
                context.record_model_call(self.model, None, self.cost)
            except Exception:
                pass
            answers.append({"p": 0.9, "confidence": 0.8})
        return answers


async def test_a_provider_that_swallows_the_refusal_is_still_stopped():
    provider = Swallowing(cost=0.02)
    editor, source, node = _editor(
        _service(provider), question="Plausible?", per_row=True, cost_cap=0.05
    )
    gate, _first, _second = _gated(editor, source, node)
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert provider.asked == 4 and model._result is None
    assert "over the node's cap of $0.05 per run" in model.message
    assert model.decision.error and _i(editor, gate).state == "closed"


async def test_a_provider_without_a_context_has_its_reported_cost_counted_and_audited():
    ledger = UsageLedger()
    audited, audit = _audited()
    service = _service(Provider(), ledger=ledger, audit=audit)
    editor, _source, node = _editor(service, question="Plausible?", per_row=True)
    model = _i(editor, node)
    await model.regenerate()
    assert ledger.month("fn:luna") == (0.004, 1)
    ((kind, fields),) = audited
    assert kind == "model_call" and fields["cost_usd"] == pytest.approx(0.004)
    assert fields["provider"] == "Jev Calibrated" and fields["node"] == model._node_name()


def test_only_a_provider_with_a_second_argument_gets_the_context():
    assert not decisions.takes_context(Provider())
    assert not decisions.takes_context(lambda request: [])
    assert decisions.takes_context(Recording())
    assert decisions.takes_context(lambda request, context: [])
    assert decisions.takes_context(lambda request, ctx: [])
    assert decisions.takes_context(lambda request, context=None: [])
    assert not decisions.takes_context(lambda request, batch_size=20: [])
    assert not decisions.takes_context(lambda *args: [])


async def test_the_model_stops_between_batches_past_the_nodes_cap(monkeypatch):
    monkeypatch.setattr(model_node, "response_cost", lambda _r: 0.02)
    monkeypatch.setattr(decisions, "BATCH_SIZE", 1)
    calls = []
    audited, audit = _audited()
    service = _service(function=_structured(calls), audit=audit)
    editor, _source, node = _editor(service, question="Plausible?", per_row=True, cost_cap=0.05)
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert len(calls) == 3 and "over the node's cap of $0.05" in model.message
    assert [f["model"] for _k, f in audited] == ["fn:luna"] * 3
    # The last batch completes the run, so a run that passes the cap with it is kept.
    calls.clear()
    model.cost_cap = 0.07
    await model.regenerate()
    assert (
        len(calls) == 4 and model.table is not None and model._result.cost == pytest.approx(0.08)
    )


async def test_the_model_falls_back_between_batches_at_its_limit(monkeypatch):
    monkeypatch.setattr(model_node, "response_cost", lambda _r: 0.02)
    monkeypatch.setattr(decisions, "BATCH_SIZE", 1)
    calls = []
    ledger = UsageLedger()
    service = _service(function=_structured(calls), ledger=ledger)
    service.entries["fn:luna"] = ModelEntry(
        "fn:luna",
        label="Luna",
        model=FunctionModel(_structured(calls)),
        monthly_limit=0.03,
        fallback="fn:sol",
    )
    service.entries["fn:sol"] = ModelEntry(
        "fn:sol", label="Sol", model=FunctionModel(_structured(calls))
    )
    editor, _source, node = _editor(service, question="Plausible?", per_row=True, cost_cap=None)
    model = _i(editor, node)
    assert await model.regenerate() is not None, model.message
    assert len(calls) == 4 and model.table is not None
    assert ledger.month("fn:luna") == (0.04, 2) and ledger.month("fn:sol") == (0.04, 2)


async def test_a_choice_needs_options():
    editor, _source, node = _editor(_service(Provider()), question_kind="choice", options="one")
    assert await _i(editor, node).regenerate() is None
    assert _i(editor, node).message == "Give at least two options."


def test_options_that_share_a_column_are_refused():
    assert (
        "differ only in case or spacing" in Question("choice", "Q", ("Big one", "big  one")).ready
    )


@register(
    page=False, component=True, title="Scored", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Scored(Viewer):
    """Publishes a table that already has a confidence column."""

    @param.output(param.DataFrame)
    def rows(self):
        return pd.DataFrame({"gene": ["MET"], "hr": [0.9], "confidence": [1.0]})

    def __panel__(self):
        return "scored"


async def test_a_per_row_decision_refuses_to_overwrite_columns():
    provider = Provider()
    editor = FlowDash(
        {"Demo/scored": Scored},
        notifications=False,
        include_builtin_components=True,
        context={CONTEXT_KEY: _service(provider)},
    )
    source = editor.add_component("Demo/scored", position=(0, 0))
    config = {"mode": "decide", "question": "Plausible?", "per_row": True}
    node = editor.add_component(MODEL, config=config, position=(320, 0))
    editor.connect(source, "rows", node, "data")
    model = _i(editor, node)
    assert await model.regenerate() is None
    assert "already has the columns a decision adds: confidence" in model.message
    assert provider.requests == []


def test_answers_round_trip_through_storage():
    answer = Answer("yes", {"yes": 0.9, "no": 0.1}, confidence=0.5)
    assert Answer.from_data(answer.to_data()) == answer
    assert Question.from_data(Question("choice", "Q", ("a", "b")).to_data()).options == ("a", "b")


def test_the_gate_nodes_are_builtin_components():
    editor = FlowDash({}, notifications=False)
    for component in ("Models/Gate", "Models/Route", "Models/Row gate", "Models/Any of"):
        assert component in editor._component_specs


def test_export_context_is_importable():
    assert ExportContext().format is None


def test_an_answers_key_covers_the_instructions_and_whom_it_is_for():
    question = Question("noul", "Plausible?")
    key = decisions.answer_key(question, "m", "model", "row")
    assert key == decisions.answer_key(
        question, "m", "model", "row", decisions.DEFAULT_INSTRUCTIONS, ""
    )
    assert key != decisions.answer_key(question, "m", "model", "row", "Answer no.")
    assert key != decisions.answer_key(question, "m", "model", "row", scope='["bob", "d1"]')


@pytest.mark.parametrize("per_row", [True, False])
async def test_decisions_follow_the_configured_endpoint_but_not_its_credentials(
    per_row, monkeypatch
):
    calls = []
    entry = ModelEntry("openrouter:luna", label="Luna")
    config = {"base_url": "https://first.example/v1", "api_key": "${FIRST_KEY}"}
    service = ModelService(entries={entry.id: entry}, ai={"providers": {"openrouter": config}})
    monkeypatch.setattr(service, "model", lambda _: FunctionModel(_structured(calls)))
    editor, _, node = _editor(service, question="Plausible?", per_row=per_row)
    model = _i(editor, node)
    await model.regenerate()
    first = model.decision.key

    config = {"base_url": "https://second.example/v1"}
    other = ModelService(entries={entry.id: entry}, ai={"providers": {"openrouter": config}})
    monkeypatch.setattr(other, "model", lambda _: FunctionModel(_structured(calls)))
    editor, _, node = _editor(other, question="Plausible?", per_row=per_row, output=model.output)
    model = _i(editor, node)
    assert model.stale and model.decision is None
    await model.regenerate()
    assert len(calls) == 2
    assert model.decision.key == model.key() != first

    config.update(base_url="https://first.example/v1", api_key="${ROTATED_KEY}")
    await model.regenerate()
    assert model.decision.key == first
    assert len(calls) == 2


def test_decisions_use_the_endpoint_of_a_model_supplied_in_code():
    pytest.importorskip("openai")
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    def key(url):
        backend = OpenAIProvider(base_url=url, api_key="unused")
        client = OpenAIChatModel("luna", provider=backend)
        entry = ModelEntry("custom:luna", label="Luna", model=client)
        service = ModelService(entries={entry.id: entry})
        editor, _, node = _editor(service, question="Plausible?")
        return _i(editor, node).key()

    assert key("https://first.example/v1") != key("https://second.example/v1")


def test_unqualified_model_ids_do_not_hide_the_client_system():
    def identity(system):
        client = SimpleNamespace(system=system, model_name="luna")
        service = ModelService(entries={"luna": ModelEntry("luna", model=client)})
        return decisions.decision_identity(service, "luna")

    assert identity("openai") != identity("anthropic")


@pytest.mark.parametrize("url", [None, "https://shared.example/v1"])
def test_opaque_providers_keep_their_labels_independently_of_the_chat_endpoint(url):
    provider = Provider()
    provider.base_url = url
    config = {"base_url": "http://127.0.0.1:11434"}
    service = ModelService(decision_provider=provider, ai={"providers": {"ollama": config}})
    provider.label = "Staging"
    first = decisions.decision_identity(service, "ollama:llama3")
    other = Provider()
    other.label = "Prod"
    other.base_url = url
    service.decision_provider = other
    assert decisions.decision_identity(service, "ollama:llama3") != first
    other.label = "Staging"
    config["base_url"] = "http://localhost:11435"
    assert decisions.decision_identity(service, "ollama:llama3") == first


def test_an_explicit_provider_identity_never_depends_on_its_label():
    provider = Provider()
    provider.cache_identity = ("typesafe", None, None)
    service = _service(provider)
    first = decisions.decision_identity(service, None)
    provider.label = "Renamed"
    assert decisions.decision_identity(service, None) == first


@pytest.mark.parametrize("identity", ["abc", ("short",), 42])
def test_invalid_provider_metadata_falls_back_to_the_label(identity):
    provider = Provider()
    service = _service(provider)
    first = decisions.decision_identity(service, None)
    provider.cache_identity = identity
    provider.model_id = 42
    assert decisions.decision_identity(service, None) == first


def test_a_provider_model_mapping_can_supply_its_own_endpoint():
    URL = pytest.importorskip("httpx").URL
    provider = Provider()
    provider.model = {"id": "openai:luna", "base_url": URL("https://first.example/v1")}
    service = _service(provider)
    first = decisions.decision_identity(service, None)
    provider.model["base_url"] = URL("https://second.example/v1")
    assert decisions.decision_identity(service, None) != first


@pytest.mark.parametrize("scheme", ["https://", ""])
def test_decision_identity_excludes_credentials_and_normalizes_hosts(scheme):
    config = {"base_url": f"{scheme}first.example/v1", "api_key": "private-key"}
    service = ModelService(ai={"providers": {"openai": config}})
    first = decisions.decision_identity(service, "openai:luna")
    config["base_url"] = f" {scheme}user:secret@FIRST.example/v1/?key=abc#frag "
    identity = decisions.decision_identity(service, "openai:luna")
    for value in ("private-key", "user", "secret", "key=abc", "frag"):
        assert value not in identity
    assert identity == first


def test_ollama_decisions_use_the_same_v1_path_as_the_client():
    config = {"base_url": "http://127.0.0.1:11434"}
    service = ModelService(ai={"providers": {"ollama": config}})
    first = decisions.decision_identity(service, "ollama:llama3")
    config["base_url"] += "/v1/"
    assert decisions.decision_identity(service, "ollama:llama3") == first


async def test_disconnecting_the_input_does_not_signal_a_stale_decision():
    editor, source, node = _editor(_service(Provider()), question="Plausible?")
    model = _i(editor, node)
    await model.regenerate()
    changes = []
    model.param.watch(lambda event: changes.append(event.new), "stale")
    editor.disconnect(source, "rows", node, "data")
    assert model.decision is None and not model.stale
    assert changes == []


async def test_a_failed_endpoint_change_closes_the_gate(monkeypatch):
    provider = Provider()
    service = _service(provider)
    editor, source, node = _editor(service, question="Plausible?")
    gate, _, _ = _gated(editor, source, node)
    model = _i(editor, node)
    await model.regenerate()
    assert _i(editor, gate).state == "open"

    provider.base_url = "https://second.example/v1"
    monkeypatch.setattr(service, "plan", lambda _: (None, "Unavailable"))
    assert await model.regenerate() is None
    assert model.stale and model.decision.error == "Unavailable"
    assert _i(editor, gate).state == "closed"


@pytest.mark.parametrize("published", [True, False])
async def test_a_failed_endpoint_change_publishes_the_error_instead_of_old_rows(published):
    provider = Provider()
    provider.base_url = "https://first.example/v1"
    editor, _, node = _editor(_service(provider), question="Plausible?", per_row=True)
    model = _i(editor, node)
    await model.regenerate()
    assert model.table is not None
    if not published:
        stored = dict(model.output)
        del stored["decision"]
        editor, _, node = _editor(
            _service(provider), question="Plausible?", per_row=True, output=stored
        )
        model = _i(editor, node)
        assert model.decision is None and not model.stale

    provider.base_url = "https://second.example/v1"
    model.row_cap = 2
    assert await model.regenerate() is None
    assert model.stale and model.table is None
    assert model.decision.error


@pytest.mark.parametrize("spec", ["openrouter:luna", {"id": "openrouter:luna"}])
def test_decision_keys_follow_the_providers_model_instead_of_the_node_model(spec):
    provider = Provider()
    provider.model = spec
    config = {"base_url": "https://first.example/v1"}
    service = _service(provider)
    service.ai = {"providers": {"openrouter": config}}
    editor, _, node = _editor(service, question="Plausible?")
    model = _i(editor, node)
    first = model.key()
    config["base_url"] = "https://second.example/v1"
    assert model.key() != first


@pytest.mark.parametrize("per_row", [True, False])
async def test_same_label_decision_providers_do_not_share_stored_answers(per_row):
    first, second = Provider(), Provider()
    first.cache_identity = ("openrouter", "https://first.example/v1", "luna")
    second.cache_identity = ("openrouter", "https://second.example/v1", "luna")
    editor, _, node = _editor(_service(first), question="Plausible?", per_row=per_row)
    await _i(editor, node).regenerate()
    stored = _i(editor, node).output

    other, _, other_node = _editor(
        _service(second), question="Plausible?", per_row=per_row, output=stored
    )
    model = _i(other, other_node)
    assert model.stale and model.decision is None
    await model.regenerate()
    assert len(second.requests) == 1
    assert model.decision.key != stored["key"]

    second.label = "Renamed"
    url = "https://user:pass@second.example/v1/?key=abc#def"
    second.cache_identity = ("openrouter", url, "luna")
    assert model.key() == model.decision.key
    second.cache_identity = ("openrouter", url, "sol")
    assert model.key() != model.decision.key
    second.cache_identity = ("openai", url, "luna")
    assert model.key() != model.decision.key


@pytest.mark.parametrize("per_row", [True, False])
async def test_a_providers_answers_for_one_person_are_not_reused_for_another(per_row):
    provider = Recording()
    for user in (ME, "bob"):
        service = _service(provider)
        service.user = user
        service.asset = lambda: {"id": "d1", "title": "Targets", "kind": "dashboard"}
        editor, _source, node = _editor(service, question="Plausible?", per_row=per_row)
        await _i(editor, node).regenerate()
    assert [c.person for c in provider.contexts] == [ME, "bob"]


@pytest.mark.parametrize("per_row", [True, False])
async def test_answers_kept_in_the_process_are_not_reused_for_another_person(per_row):
    # A provider not told whom it answers may still answer from the session's tenant.
    provider = Provider()
    for user in (ME, "bob"):
        service = _service(provider)
        service.user = user
        editor, _source, node = _editor(service, question="Plausible?", per_row=per_row)
        await _i(editor, node).regenerate()
    assert len(provider.requests) == 2


@pytest.mark.parametrize("provider", [Provider, Recording])
async def test_answers_kept_in_the_process_are_not_reused_on_another_dashboard(provider):
    provider = provider()
    for asset in ("d1", "d2", "d1"):
        service = _service(provider)
        service.asset = lambda asset=asset: {"id": asset, "title": asset, "kind": "dashboard"}
        editor, _source, node = _editor(service, question="Plausible?", per_row=True)
        await _i(editor, node).regenerate()
    asked = provider.contexts if isinstance(provider, Recording) else provider.requests
    assert len(asked) == 2


async def test_answers_stored_with_a_dashboard_are_read_by_everyone_who_opens_it():
    provider = Provider()
    service = _service(provider)
    service.asset = lambda: {"id": "d1", "title": "Targets", "kind": "dashboard"}
    editor, _source, node = _editor(service, question="Plausible?", per_row=True)
    await _i(editor, node).regenerate()
    stored = _i(editor, node).output

    bob = _service(provider)
    bob.user, bob.asset = "bob", service.asset
    shared, _source, shared_node = _editor(bob, question="Plausible?", per_row=True, output=stored)
    shared.read_only = True
    assert _i(shared, shared_node).decision is not None
    assert len(provider.requests) == 1


def test_nothing_is_kept_in_the_process_when_the_dashboard_cannot_be_told():
    service = _service(Provider())

    def broken():
        raise RuntimeError("no session")

    service.asset = broken
    assert service.cache_scope() is None
    decisions.remember_answer("k", decisions.Answer("yes", {"yes": 1.0}), service.cache_scope())
    assert not decisions._ROW_CACHE
