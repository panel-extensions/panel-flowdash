"""Model nodes: the answer cache, staleness, refresh policies, spend limits and who may run them."""

import asyncio
import getpass

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("pydantic_ai")

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import model_node, register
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

ME = getpass.getuser()
COST = 0.01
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
            {"gene": ["EGFR", "KRAS", "MET"], "hr": [1.28, 1.35, 1.41], "kind": ["a", "b", "a"]}
        )
        return df if self.subtype == "All" else df[df.kind == self.subtype]

    def __panel__(self):
        return "genes"


class Calls:
    """A FunctionModel that answers with the number of its call and what it was sent."""

    def __init__(self):
        self.messages: list[str] = []

    def __call__(self, messages, info):
        self.messages.append(messages[-1].parts[-1].content)
        self.settings = info.model_settings
        return ModelResponse(parts=[TextPart(f"Answer {len(self.messages)}.")])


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


def test_the_cache_key_changes_with_inputs_prompt_sharing_and_model():
    df = pd.DataFrame({"a": [1, 2]})
    key = cache_key("summarize", "p", "fn:a", "sample", {"data": df})
    assert key == cache_key("summarize", "p", "fn:a", "sample", {"data": df.copy()})
    assert key != cache_key("summarize", "p", "fn:a", "sample", {"data": df.assign(a=[1, 3])})
    assert key != cache_key("summarize", "q", "fn:a", "sample", {"data": df})
    assert key != cache_key("summarize", "p", "fn:b", "sample", {"data": df})
    assert key != cache_key("summarize", "p", "fn:a", "schema", {"data": df})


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


def test_text_quoted_in_the_prompt_is_not_sent_twice():
    message = build_message("Rewrite: {{ context }}", {"context": "Short note."}, "sample")
    assert message == "Rewrite: Short note."


async def test_generating_publishes_the_answer_and_counts_its_spend(calls):
    ledger = UsageLedger()
    editor, _source_id, node = _editor(_service(calls, ledger))
    model = _model(editor, node)
    assert model.text == "" and not model.stale
    result = await model.regenerate()
    assert result.text == "Answer 1."
    assert model.text == "Answer 1."
    assert "EGFR" in calls.messages[0]
    assert calls.settings["temperature"] == 0.0
    assert ledger.month("fn:luna") == (COST, 1)
    assert ledger.person_spent("fn:luna", ME) == COST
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
    await asyncio.sleep(0.3)
    assert not model.stale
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
    await asyncio.sleep(0.1)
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


def test_the_node_is_a_builtin_component():
    editor = FlowDash({}, notifications=False)
    assert MODEL in editor._component_specs
    spec = editor._component_specs[MODEL]
    assert [p.name for p in spec.outputs] == ["text"]
    assert [p.name for p in spec.inputs] == ["data", "chart", "context"]
    assert pn.state is not None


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
