"""Model nodes: the answer cache, staleness, refresh policies, spend limits and who may run them."""

import asyncio
import datetime as dt
import getpass
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
from panel.tests.util import async_wait_until

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import (
    ModelRequest,
    ModelRequestAttempt,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from panel_flowdash import model_node
from panel_flowdash.ai import ModelEntry, UsageLedger
from panel_flowdash.editor import FlowDash
from panel_flowdash.model_node import (
    CONTEXT_KEY,
    Model,
    ModelResult,
    ModelService,
    build_message,
    cache_key,
)
from panel_flowdash.report import render_report_text
from tests._helpers.model_node import MODEL, Calls, Genes

ME = getpass.getuser()
COST = 0.01

REAL_RESPONSE_COST = model_node.response_cost
REAL_ESTIMATE_COST = model_node.estimate_cost

PEOPLE = [{"name": "alice@x.com", "v": 1}, {"name": "bob@y.com", "v": 2}]

#: What Altair's ``to_dict()`` gives: the rows under top-level ``datasets``.
ALTAIR_SPEC = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "data": {"name": "data-1a2b"},
    "datasets": {"data-1a2b": PEOPLE},
    "mark": {"type": "bar"},
    "encoding": {
        "x": {"field": "name", "type": "nominal"},
        "y": {"field": "v", "type": "quantitative"},
        "tooltip": [{"field": "name"}],
    },
    "layer": [{"data": {"values": PEOPLE}, "mark": "point"}],
}

#: What a Plotly figure's ``to_dict()`` gives: the values inline in each trace.
PLOTLY_SPEC = {
    "data": [
        {
            "type": "bar",
            "name": "v",
            "x": ["alice@x.com", "bob@y.com"],
            "y": [1, 2],
            "customdata": [["alice@x.com"], ["bob@y.com"]],
        }
    ],
    "layout": {"title": {"text": "People"}, "template": {"data": {"bar": [{"x": 1}]}}},
}


class Figure:
    """A chart object that gives its spec with ``to_dict()``, as Altair and Plotly charts do."""

    def __init__(self, spec):
        self.spec = spec

    def to_dict(self):
        return self.spec


@pytest.fixture(autouse=True)
def priced(monkeypatch):
    model_node._CACHE.clear()
    monkeypatch.setattr(model_node, "response_cost", lambda _r: COST)
    monkeypatch.setattr(model_node, "estimate_cost", lambda *_a: None)
    yield
    model_node._CACHE.clear()


@pytest.fixture
def calls():
    return Calls()


def _service(calls, ledger=None, **entry):
    luna = ModelEntry("fn:luna", label="Luna", model=FunctionModel(calls), **entry)
    return ModelService(
        entries={"fn:luna": luna}, ledger=ledger or UsageLedger(), user=ME, default="fn:luna"
    )


def _editor(service, **config):
    editor = FlowDash(
        {"Demo/genes": Genes},
        notifications=False,
        include_builtin_components=True,
        context={CONTEXT_KEY: service},
    )
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(MODEL, config=config or None, position=(320, 0))
    editor.connect(source, "rows", node, "data")
    return editor, source, node


def _model(editor, node) -> Model:
    return editor._component_instances[node]


def _source(editor, source) -> Genes:
    return editor._component_instances[source]


def test_the_cache_key_changes_with_the_message_mode_and_model():
    df = pd.DataFrame({"a": [1, 2]})
    message = build_message("p {{ data }}", {"data": df}, "sample")
    key = cache_key("summarize", "fn:a", message)
    assert key == cache_key(
        "summarize", "fn:a", build_message("p {{ data }}", {"data": df.copy()}, "sample")
    )
    changed = build_message("p {{ data }}", {"data": df.assign(a=[1, 3])}, "sample")
    assert key != cache_key("summarize", "fn:a", changed)
    assert key != cache_key("summarize", "fn:b", message)
    schema = build_message("p {{ data }}", {"data": df}, "schema")
    assert key != cache_key("summarize", "fn:a", schema)


def test_the_message_shares_as_much_of_the_table_as_the_sharing_level_allows():
    df = pd.DataFrame({"gene": ["EGFR", "KRAS"], "hr": [1.28, 1.35]})
    prompt = "Which of {{ data }} lead on {{ data.hr }}?"
    sample = build_message(prompt, {"data": df}, "sample")
    assert sample.startswith("Which of the table lead on the column `hr` of the table?")
    assert "hr (float64)" in sample and "EGFR" in sample and "Aggregates" in sample
    schema = build_message(prompt, {"data": df}, "schema")
    assert f"2 rows; columns: gene ({df.gene.dtype}), hr (float64)" in schema
    assert "EGFR" not in schema
    nothing = build_message(prompt, {"data": df}, "none")
    assert "EGFR" not in nothing and "hr (float64)" not in nothing


@pytest.mark.parametrize("backend", ["polars", "pyarrow", "narwhals"])
def test_an_in_memory_table_of_any_backend_is_shared_like_a_pandas_one(backend):
    data = {"gene": ["EGFR", "KRAS"], "hr": [1.28, 1.35]}
    if backend == "narwhals":
        frame = pytest.importorskip("narwhals").from_native(pd.DataFrame(data))
    else:
        module = pytest.importorskip(backend)
        frame = module.table(data) if backend == "pyarrow" else module.DataFrame(data)
    sample = build_message("Rank {{ data }}", {"data": frame}, "sample")
    assert "2 rows; columns: gene (" in sample and "hr (float64)" in sample
    assert "EGFR,1.28" in sample and "Aggregates" in sample


@pytest.mark.parametrize("spec", [ALTAIR_SPEC, PLOTLY_SPEC], ids=["altair", "plotly"])
@pytest.mark.parametrize("sharing", ["sample", "schema", "none"])
def test_a_charts_spec_is_never_sent_with_its_data(spec, sharing):
    for chart in (spec, Figure(spec)):
        message = build_message("Summarize {{ chart }}", {"chart": chart}, sharing)
        spec_text = message.split("Its data.")[0]
        assert "alice@x.com" not in spec_text
        if sharing != "sample":
            assert "alice@x.com" not in message
        assert '"datasets"' not in message and '"template"' not in message
        if sharing == "none":
            assert "Chart spec" not in message and "spec and data are not shared" in message
        else:
            assert "Chart spec, without its data:" in message


def test_a_charts_data_is_shared_like_a_table():
    sample = build_message("{{ chart }}", {"chart": ALTAIR_SPEC}, "sample")
    assert '"encoding"' in sample and '"field": "name"' in sample
    assert "Its data. 2 rows; columns: name (" in sample
    assert "bob@y.com" in sample.split("Its data.")[1]
    schema = build_message("{{ chart }}", {"chart": ALTAIR_SPEC}, "schema")
    assert "Its data. 2 rows; columns: name (" in schema and "bob@y.com" not in schema
    plotly = build_message("{{ chart }}", {"chart": PLOTLY_SPEC}, "sample")
    assert '"type": "bar"' in plotly and '"text": "People"' in plotly
    assert "bob@y.com" not in plotly


def test_the_mask_applies_to_a_charts_data():
    calls = []

    def mask(df, sharing):
        calls.append(sharing)
        return df.drop(columns=["name"])

    message = build_message("{{ chart }}", {"chart": Figure(ALTAIR_SPEC)}, "sample", mask)
    assert calls == ["sample"]
    assert "alice@x.com" not in message and "bob@y.com" not in message
    assert "Its data. 2 rows; columns: v (int64)" in message


def test_text_and_other_values_follow_the_sharing_level():
    inputs = {"context": "Revenue rose in Q3.", "data": {"total": 41}}
    sample = build_message("Note: {{ context }}", inputs, "sample")
    assert "Revenue rose" in sample and "41" in sample
    schema = build_message("Note: {{ context }}", inputs, "schema")
    assert "Revenue rose" in schema and "41" not in schema
    nothing = build_message("Note: {{ context }}", inputs, "none")
    assert "Revenue rose" not in nothing and "41" not in nothing
    assert "Revenue rose" not in build_message("Summarize.", inputs, "none")


def test_text_quoted_in_the_prompt_is_not_sent_twice():
    message = build_message("Rewrite: {{ context }}", {"context": "Short note."}, "sample")
    assert message == "Rewrite: Short note."


async def test_generating_publishes_the_answer_and_counts_its_spend(calls):
    ledger = UsageLedger()
    audited = []
    service = _service(calls, ledger)
    service.audit = lambda kind, **fields: audited.append((kind, fields))
    editor, _source_id, node = _editor(service)
    model = _model(editor, node)
    assert model.text == "" and not model.stale
    result = await model.regenerate()
    assert result.text == "Answer 1."
    assert model.text == "Answer 1."
    assert "EGFR" in calls.messages[0]
    assert calls.settings["temperature"] == 0.0
    assert ledger.month("fn:luna") == (COST, 1)
    assert ledger.person_spent("fn:luna", ME) == COST
    ((kind, fields),) = audited
    assert kind == "model_call" and fields["model"] == "fn:luna" and fields["cost_usd"] == COST
    assert fields["status"] == "success" and fields["node"] == model._node_name()
    assert model.output["key"] == model.key()
    assert result.caption().startswith("Generated by Luna from data as of ")
    assert result.caption().endswith(" · $0.01")


async def test_a_manual_node_keeps_its_answer_marked_stale_until_regenerated(calls):
    editor, source, node = _editor(_service(calls))
    model = _model(editor, node)
    await model.regenerate()
    _source(editor, source).subtype = "a"
    assert model.stale
    assert model.text == "Answer 1."
    await asyncio.sleep(0.05)
    assert len(calls.messages) == 1
    await model.regenerate()
    assert not model.stale and model.text == "Answer 2."


async def test_returning_to_inputs_already_answered_reuses_the_cached_answer(calls):
    editor, source, node = _editor(_service(calls))
    model = _model(editor, node)
    await model.regenerate()
    _source(editor, source).subtype = "a"
    await model.regenerate()
    _source(editor, source).subtype = "All"
    assert not model.stale
    assert model.text == "Answer 1."
    assert len(calls.messages) == 2


async def test_an_on_change_node_asks_again_once_its_inputs_settle(calls, monkeypatch):
    monkeypatch.setattr(model_node, "DEBOUNCE", 0.05)
    editor, source, node = _editor(_service(calls), refresh="on_change")
    model = _model(editor, node)
    await model.regenerate()
    _source(editor, source).subtype = "a"
    _source(editor, source).subtype = "b"
    assert model.stale
    await async_wait_until(lambda: not model.stale, interval=10)
    assert len(calls.messages) == 2
    assert "KRAS" in calls.messages[-1] and "MET" not in calls.messages[-1]


async def test_a_when_shown_node_waits_until_it_is_on_screen(calls, monkeypatch):
    monkeypatch.setattr(model_node, "DEBOUNCE", 0.01)
    editor, source, node = _editor(_service(calls), refresh="when_shown")
    model = _model(editor, node)
    await model.regenerate()
    _source(editor, source).subtype = "a"
    await asyncio.sleep(0.1)
    assert model.stale and len(calls.messages) == 1
    model._shown.shown = True
    await async_wait_until(lambda: not model.stale, interval=10)
    assert not model.stale and len(calls.messages) == 2


async def test_a_model_at_its_limit_refuses_without_asking(calls):
    ledger = UsageLedger()
    ledger.add("fn:luna", 1.0, user=ME)
    editor, _source_id, node = _editor(_service(calls, ledger, person_limit=0.5))
    model = _model(editor, node)
    assert await model.regenerate() is None
    assert "your monthly limit of $0.50" in model.message
    assert calls.messages == []


async def test_a_run_over_the_nodes_cap_is_refused(calls, monkeypatch):
    monkeypatch.setattr(model_node, "estimate_cost", lambda *_a: 0.2)
    editor, _source_id, node = _editor(_service(calls), cost_cap=0.05)
    model = _model(editor, node)
    assert await model.regenerate() is None
    assert model.message == (
        "This run would cost about $0.20, over the node's cap of $0.05 per run."
    )
    assert calls.messages == []


async def test_only_editors_run_a_node_unless_the_dashboard_lets_viewers(calls):
    editor, _source_id, node = _editor(_service(calls))
    model = _model(editor, node)
    editor.read_only = True
    assert not model.can_run
    assert await model.regenerate() is None
    assert model.message == "Only people who may edit this dashboard can regenerate it."
    assert calls.messages == []
    editor.settings.viewers_run_models = True
    assert (await model.regenerate()).text == "Answer 1."


async def test_a_stored_answer_reopens_without_asking_again(calls):
    editor, _source_id, node = _editor(_service(calls))
    stored = (await _model(editor, node).regenerate()).to_data()
    model_node._CACHE.clear()
    reopened, _source2, node2 = _editor(_service(calls), output=stored)
    model = _model(reopened, node2)
    assert model.text == "Answer 1."
    assert not model.stale
    assert len(calls.messages) == 1
    assert ModelResult.from_data(model.output).key == model.key()


async def test_the_answer_fills_report_text_and_exports(calls):
    editor, _source_id, node = _editor(_service(calls))
    await _model(editor, node).regenerate()
    from panel_flowdash.agent.yaml_format import node_names

    name = node_names(editor._tile_items)[node]
    assert "Answer 1." in render_report_text(editor, f"{{{{ {name}.text }}}}")
    exported = _model(editor, node).__export__(None)
    assert "Answer 1." in exported.markdown and "Generated by Luna" in exported.markdown


async def test_without_a_model_the_node_says_so():
    editor = FlowDash({"Demo/genes": Genes}, notifications=False)
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(MODEL, position=(320, 0))
    editor.connect(source, "rows", node, "data")
    model = _model(editor, node)
    assert await model.regenerate() is None
    assert model.message == "No model is configured for this app."


def test_the_app_gives_its_editor_the_models_and_the_ledger(tmp_path, monkeypatch):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import MemoryAssetStore
    from panel_flowdash.auth import AuthConfig, Identity
    from panel_flowdash.project import PROJECT_FILE

    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user=ME))
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{ME}]\nai:\n  models:\n    - id: fn:luna\n      label: Luna\n"
        "      person_limit: 2\n"
    )
    app = FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
    )
    service = app._editor.context[CONTEXT_KEY]
    assert service.user == ME
    assert service.entries["fn:luna"].person_limit == 2
    assert service.ledger is app._usage_ledger()
    assert service.label("fn:luna") == "Luna"
    (tmp_path / PROJECT_FILE).write_text("ai:\n  models: [{id: 'fn:luna', person_limit: 1}]\n")
    app._refresh_models()
    assert service.entries["fn:luna"].person_limit == 1


def test_the_node_is_a_builtin_component():
    editor = FlowDash({}, notifications=False)
    assert MODEL in editor._component_specs
    spec = editor._component_specs[MODEL]
    assert [p.name for p in spec.outputs] == ["text", "decision", "table"]
    assert [p.name for p in spec.inputs] == ["data", "chart", "context"]


async def test_the_answer_is_shown_as_text_not_markup():
    def answer(messages, info):
        return ModelResponse(parts=[TextPart("See ![x](https://example.com/a.png) **now**")])

    luna = ModelEntry("fn:luna", label="Luna", model=FunctionModel(answer))
    editor, _source_id, node = _editor(ModelService(entries={"fn:luna": luna}))
    model = _model(editor, node)
    await model.regenerate()
    assert model.text == "See ![x](https://example.com/a.png) **now**"
    shown = model._text_pane.object
    assert "![x](" not in shown and "**now**" not in shown


class Blocked:
    """A FunctionModel that waits until released before it answers."""

    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.messages: list[str] = []

    async def __call__(self, messages, info):
        self.messages.append(messages[-1].parts[-1].content)
        self.started.set()
        await self.release.wait()
        self.release.clear()
        return ModelResponse(parts=[TextPart(f"Answer {len(self.messages)}.")])


async def test_a_run_under_way_finishes_and_counts_when_the_inputs_change(monkeypatch):
    monkeypatch.setattr(model_node, "DEBOUNCE", 0.01)
    blocked = Blocked()
    ledger = UsageLedger()
    luna = ModelEntry("fn:luna", label="Luna", model=FunctionModel(function=blocked))
    service = ModelService(entries={"fn:luna": luna}, ledger=ledger, user=ME, default="fn:luna")
    editor, source, node = _editor(service, refresh="on_change")
    model = _model(editor, node)
    run = asyncio.ensure_future(model.regenerate())
    await blocked.started.wait()
    _source(editor, source).subtype = "a"
    await asyncio.sleep(0.05)
    assert model.running and len(blocked.messages) == 1
    blocked.started.clear()
    blocked.release.set()
    assert (await run).text == "Answer 1."
    assert ledger.month("fn:luna") == (COST, 1)
    # Once the first answer is in, the node sees its inputs changed and asks again.
    await asyncio.wait_for(blocked.started.wait(), 1)
    assert "KRAS" not in blocked.messages[-1]
    blocked.release.set()
    await async_wait_until(lambda: model.text == "Answer 2.", interval=10)
    assert not model.stale
    assert ledger.month("fn:luna") == (2 * COST, 2)


async def test_a_cancelled_request_still_counts(calls):
    blocked = Blocked()
    ledger = UsageLedger()
    luna = ModelEntry("fn:luna", label="Luna", model=FunctionModel(function=blocked))
    audited = []
    service = ModelService(
        entries={"fn:luna": luna},
        ledger=ledger,
        user=ME,
        audit=lambda kind, **fields: audited.append((kind, fields)),
    )
    task = asyncio.ensure_future(service.ask("fn:luna", "", "Hello"))
    await blocked.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger.month("fn:luna")[1] == 1
    ((kind, fields),) = audited
    assert kind == "model_call" and fields["status"] == "failed" and fields["cost_usd"] is None


async def test_people_whose_masking_differs_never_share_an_answer(calls):
    admin = _service(calls)
    editor, _source_id, node = _editor(admin)
    assert (await _model(editor, node).regenerate()).text == "Answer 1."
    masked = _service(calls)
    masked.mask = lambda df, _sharing: df.drop(columns=["gene"])
    other, _source2, node2 = _editor(masked)
    model = _model(other, node2)
    assert model.text == "" and model.key() != _model(editor, node).key()
    assert (await model.regenerate()).text == "Answer 2."
    assert "EGFR" not in calls.messages[-1]


async def test_a_stored_answer_is_not_offered_to_other_nodes(calls):
    editor, _source_id, node = _editor(_service(calls))
    key = _model(editor, node).key()
    planted = ModelResult(text="Planted.", key=key, model="fn:luna", label="Luna", at="2026-01-01")
    planting, _source2, node2 = _editor(_service(calls), output=planted.to_data())
    assert _model(planting, node2).text == "Planted."
    fresh, _source3, node3 = _editor(_service(calls))
    assert model_node.cached(key) is None
    assert _model(fresh, node3).text == ""
    assert (await _model(fresh, node3).regenerate()).text == "Answer 1."


async def test_the_estimate_is_made_once_per_change_of_inputs(calls, monkeypatch):
    estimates = []
    monkeypatch.setattr(model_node, "estimate_cost", lambda *a: estimates.append(a) or 0.001)
    editor, source, node = _editor(_service(calls), cost_cap=None)
    model = _model(editor, node)
    await model.regenerate()
    _source(editor, source).subtype = "a"
    assert model.stale
    count = len(estimates)
    for _ in range(3):
        model.message = "x"
        model.message = ""
    assert len(estimates) == count
    assert "about $0.001" in model._regenerate_button.label


def test_a_node_outside_an_editor_does_not_run():
    assert not Model().can_run


async def test_an_anonymous_viewer_cannot_spend_under_a_per_person_limit(calls):
    service = _service(calls, person_limit=1.0)
    service.user = None
    editor, _source_id, node = _editor(service)
    editor.read_only = True
    editor.settings.viewers_run_models = True
    model = _model(editor, node)
    assert await model.regenerate() is None
    assert model.message.startswith("Sign in to regenerate it")
    assert calls.messages == []


@pytest.mark.parametrize("limit", ["monthly_limit", "person_limit"])
@pytest.mark.parametrize(("price", "expected"), [(None, 0.75), (Decimal("0.25"), 1.0)])
async def test_billed_attempts_count_towards_limits(tmp_path, monkeypatch, limit, price, expected):
    monkeypatch.setattr(model_node, "response_cost", REAL_RESPONSE_COST)

    def respond(messages, info):
        attempt = ModelRequestAttempt(
            model_name="fn:luna",
            outcome="rejected",
            timestamp=dt.datetime.now(dt.UTC),
            duration=dt.timedelta(seconds=1),
            usage=RequestUsage(cost=Decimal("0.75")),
        )
        return ModelResponse(
            parts=[TextPart("Answer")], usage=RequestUsage(cost=price), failed_attempts=[attempt]
        )

    path = tmp_path / "usage.json"
    service = _service(respond, ledger=UsageLedger(path), **{limit: 1.0})
    service.ledger.add("fn:luna", 0.25, user=ME)
    answer = await service.ask("fn:luna", "", "Question")

    assert answer.cost == expected
    ledger = UsageLedger(path)
    assert ledger.spent("fn:luna") == ledger.person_spent("fn:luna", ME) == 0.25 + expected
    # The earlier request, the rejected attempt and the answer.
    assert ledger.month("fn:luna")[1] == 3
    assert service.plan("fn:luna")[0] is None


def test_each_attempt_and_validation_retry_is_a_request():
    attempt = ModelRequestAttempt(
        model_name="fn:luna",
        outcome="rejected",
        timestamp=dt.datetime.now(dt.UTC),
        duration=dt.timedelta(seconds=1),
    )
    messages = [
        ModelResponse(parts=[TextPart("Invalid")], failed_attempts=[attempt]),
        ModelRequest(parts=[UserPromptPart("Try again")]),
        ModelResponse(parts=[TextPart("Answer")]),
    ]
    assert model_node.result_requests(SimpleNamespace(new_messages=lambda: messages)) == 3


def test_a_negative_retry_cost_cannot_reduce_the_total(monkeypatch):
    monkeypatch.setattr(model_node, "response_cost", REAL_RESPONSE_COST)
    messages = [
        ModelResponse(parts=[], usage=RequestUsage(cost=Decimal(price)))
        for price in ("1", "-0.25")
    ]
    with pytest.raises(ValueError, match="non-negative"):
        model_node.result_cost(SimpleNamespace(new_messages=lambda: messages))


def test_the_cost_of_a_response_is_priced_from_its_usage():
    pytest.importorskip("genai_prices")
    response = ModelResponse(
        parts=[TextPart("x")],
        usage=RequestUsage(input_tokens=1_000_000, output_tokens=0),
        model_name="gpt-4o",
        provider_name="openai",
    )
    cost = REAL_RESPONSE_COST(response)
    assert cost is not None and 1 < cost < 10


def test_a_run_is_estimated_from_the_models_price():
    pytest.importorskip("genai_prices")
    cost = REAL_ESTIMATE_COST("openai:gpt-4o", 1_000_000, 0)
    assert cost is not None and 1 < cost < 10
    assert REAL_ESTIMATE_COST("fn:luna", 1000, 100) is None


def test_direct_construction_with_stored_output():
    stored = ModelResult(
        text="hi",
        key="k",
        model="m",
        label="m",
        at="2026-01-01T00:00:00+00:00",
    ).to_data()
    model = Model(output=stored)
    assert model.text == "hi"
    assert model._result is not None and model._result.text == "hi"
