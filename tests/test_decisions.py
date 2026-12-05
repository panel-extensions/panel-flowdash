"""Decide mode, gates, routes, row gates and lazy evaluation behind a closed gate."""

import getpass
import json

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
    assert skipped is not None and "0.32" in skipped.reason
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
    assert audited[0][0] == "review" and audited[0][1]["decision"] == "pass"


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
    gate._editor = lambda: type("E", (), {"read_only": False, "context": {}})()
    key = gate._keys(table)[1]
    gate.decide_row(key, "pass")
    assert list(gate.passed.gene) == ["MET", "AURKA"] and gate.review.empty
    assert gate.reviews[key]["column"] == "p_yes"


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


async def test_a_choice_needs_options():
    editor, _source, node = _editor(_service(Provider()), question_kind="choice", options="one")
    assert await _i(editor, node).regenerate() is None
    assert _i(editor, node).message == "Give at least two options."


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
