"""Configuring the models a person may pick for the assistant."""

from types import SimpleNamespace

import pytest
from panel_agents import ModelChoice

from panel_flowdash.agent.models import (
    agent_model_choice,
    configured_models,
    parse_models,
    same_model,
    validate_models,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.ui.home import AskLanding
from tests._helpers.agent import _app


def test_models_are_read_as_ids_with_optional_labels():
    assert parse_models(" openai:a = Fast , anthropic:b,, ") == [
        {"id": "openai:a", "label": "Fast"},
        {"id": "anthropic:b"},
    ]
    assert parse_models(["openai:a=A"]) == [{"id": "openai:a", "label": "A"}]
    assert parse_models(None) == parse_models("") == []
    assert parse_models(["a,b=B", "c"]) == [{"id": "a"}, {"id": "b", "label": "B"}, {"id": "c"}]
    for bad in ("=Fast", " = ", "a,=B"):
        with pytest.raises(ValueError, match="names no model"):
            parse_models(bad, "--agent-model")


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"label": "x"}, r"agent_models\[1\] \(\{'label': 'x'\}\) needs an 'id'"),
        ({"id": "a", "price": 1}, "unknown keys 'price'"),
        ({"id": "a", "label": 3}, "'label' must be a string"),
        ("", "empty model id"),
        (3, "must be a model id"),
    ],
)
def test_invalid_entries_are_refused_by_name(entry, message):
    with pytest.raises(ValueError, match=message):
        validate_models(["test", entry])


def test_ids_are_offered_once(monkeypatch):
    models, _ = configured_models(["test", {"id": "test", "label": "Again"}, "openai:b"], None)
    assert [c.id for c in models] == ["test", "openai:b"] and models[0].label is None
    monkeypatch.setenv("FLOWDASH_AGENT_MODELS", "a=A,a=B")
    assert configured_models(None, None) == ([ModelChoice("a", label="A")], "a")


def test_the_default_is_the_model_or_the_first_listed(monkeypatch):
    assert configured_models([], None) == ([], None)
    assert configured_models(["test", "openai:b"], None) == (
        [ModelChoice("test"), ModelChoice("openai:b")],
        "test",
    )
    models, model = configured_models([{"id": "openai:b", "label": "B"}], "test")
    assert model == "test" and [c.id for c in models] == ["test", "openai:b"]

    monkeypatch.setenv("FLOWDASH_AGENT_MODELS", "openai:a=A,openai:b")
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "openai:b")
    assert configured_models([], None) == ([], None)
    models, model = configured_models(None, None)
    assert model == "openai:b" and models == [
        ModelChoice("openai:a", label="A"),
        ModelChoice("openai:b"),
    ]
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "openai:c")
    assert [c.id for c in configured_models(None, None)[0]] == ["openai:c", "openai:a", "openai:b"]


pytest.importorskip("pydantic_ai")


async def test_the_session_offers_the_configured_models(store, monkeypatch):
    app = _app(store, monkeypatch, agent_models=["test", {"id": "bogus:x", "label": "X"}])
    picker = app._agent_session.drawer.chat.model_picker
    assert [c.id for c in picker.choices] == ["test", "bogus:x"]
    assert picker.value == "test" and picker.unavailable == {"bogus:x": "Unknown model: bogus:x"}
    assert picker.remember == "flowdash-agent-model"
    assert app._agent_session.runner.model == "test"


async def test_the_picker_can_select_a_local_ollama_model_without_configuration(
    store, monkeypatch
):
    pytest.importorskip("openai")
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    session = _app(store, monkeypatch, agent_models=["ollama:gpt-oss:20b", "test"])._agent_session
    picker = session.drawer.chat.model_picker
    assert picker.unavailable == {}
    assert picker.value == "ollama:gpt-oss:20b"
    model = session.runner.model
    assert (model.system, model.model_name) == ("ollama", "gpt-oss:20b")
    assert model.base_url.rstrip("/") == "http://127.0.0.1:11434/v1"


async def test_the_environment_lists_the_models(store, monkeypatch):
    monkeypatch.setenv("FLOWDASH_AGENT_MODELS", "bogus:x=X,test=Test")
    session = _app(store, monkeypatch)._agent_session
    picker = session.drawer.chat.model_picker
    assert picker.value == "test" and session.runner.model == "test"
    assert picker._menu.visible


async def test_one_model_is_named_without_changing_the_agent(store, monkeypatch):
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "test")
    session = _app(store, monkeypatch)._agent_session
    chat = session.drawer.chat
    assert [(c.id, c.name) for c in chat.model_picker.choices] == [("test", "test")]
    assert chat.model_id == "test" and chat.remember_model is None
    assert session.runner.model is session.runner.agent.model
    session = _app(
        store, monkeypatch, agent_models=[{"id": "test", "label": "Test"}]
    )._agent_session
    chat = session.drawer.chat
    assert [(c.id, c.name) for c in chat.model_picker.choices] == [("test", "Test")]
    assert chat.remember_model is None


async def test_a_ready_made_agent_is_named_by_its_own_model(store, monkeypatch):
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    model = TestModel(model_name="tiny")
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "openai:other")
    session = _app(store, monkeypatch, agent=Agent(model))._agent_session
    (choice,) = session.drawer.chat.model_picker.choices
    assert (choice.id, choice.name, choice.model) == ("test:tiny", "test:tiny", model)
    assert session.runner.model is model


@pytest.mark.parametrize(
    ("params", "named"),
    [
        ({"agent_models": [ModelChoice("test", label="Test")]}, ("test", "Test")),
        ({"agent_models": [{"id": "test:other", "label": "Other"}]}, ("test:other", "Other")),
        (
            {"agent_model": "test", "agent_models": [{"id": "test", "label": "Test"}]},
            ("test", "Test"),
        ),
        ({"agent_models": ["test"]}, ("test", "test")),
        ({"agent_model": "test"}, ("test", "test")),
        ({"agent_model": "test:test"}, ("test:test", "test:test")),
        ({"agent_model": "openai:other"}, ("test:test", "test:test")),
        ({}, ("test:test", "test:test")),
    ],
)
async def test_a_ready_made_agent_is_named_as_configured(store, monkeypatch, params, named):
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    model = TestModel()
    session = _app(store, monkeypatch, agent=Agent(model), **params)._agent_session
    chat = session.drawer.chat
    (choice,) = chat.model_picker.choices
    assert (choice.id, choice.name, choice.model) == (*named, model)
    assert chat.remember_model is None
    assert session.runner.model is model


def test_a_configured_id_matches_the_model_an_agent_runs():
    assert same_model("test", "test:test")
    assert same_model("openrouter:openai/gpt-6-luna", "openrouter:openai/gpt-6-luna")
    assert same_model("openai/gpt-6-luna", "openrouter:openai/gpt-6-luna")
    assert not same_model("openai:gpt-6-luna", "openrouter:gpt-6-luna")
    assert not same_model("test", "test:tiny")


def test_the_model_of_an_agent_is_read_from_its_model():
    class Model:
        system = "openrouter"
        model_name = "openai/gpt-6-luna"

    class Agent:
        def __init__(self, model):
            self.model = model

    model = Model()
    assert agent_model_choice(Agent(model)) == ModelChoice(
        "openrouter:openai/gpt-6-luna", model=model
    )
    assert agent_model_choice(Agent("openai:a")) == ModelChoice("openai:a", model="openai:a")
    assert agent_model_choice(Agent(None)) is None and agent_model_choice(object()) is None
    configured = ModelChoice("openai:a", label="A", description="Fast", model=object())
    assert agent_model_choice(Agent(model), configured) == ModelChoice(
        "openai:a", "A", "Fast", model
    )


def test_a_fallback_model_is_named_once():
    from pydantic_ai import Agent
    from pydantic_ai.models.fallback import FallbackModel
    from pydantic_ai.models.test import TestModel

    model = FallbackModel(TestModel(model_name="a"), TestModel(model_name="b"))
    assert agent_model_choice(Agent(model)).id == "fallback:a,b"


async def test_the_app_refuses_an_invalid_model_list(store, monkeypatch):
    with pytest.raises(ValueError, match=r"agent_models\[1\]"):
        _app(store, monkeypatch, agent_models=["test", {"label": "x"}])


async def test_viewers_without_the_assistant_get_no_picker(store, monkeypatch):
    app = _app(
        store,
        monkeypatch,
        agent_models=["test", "openai:b"],
        agent_authorize=lambda identity: False,
    )
    assert app._agent_session is None


async def test_the_project_default_is_tagged_in_every_menu(store, monkeypatch):
    project = {"ai": {"default": "openai:b", "models": [{"id": "test"}, {"id": "openai:b"}]}}
    monkeypatch.setattr(FlowDashApp, "_project_section", lambda self, name: project.get(name, {}))
    session = _app(store, monkeypatch)._agent_session
    choices = session.drawer.chat.model_picker.choices
    assert [(c.id, c.tag) for c in choices] == [("test", None), ("openai:b", "project default")]


@pytest.mark.parametrize("admin", [True, False])
async def test_admins_get_a_way_to_the_ai_settings_in_every_menu(store, monkeypatch, admin):
    monkeypatch.setattr("panel_flowdash.app.is_admin", lambda *args: admin)
    shown = []
    monkeypatch.setattr(
        FlowDashApp, "_show_admin_section", lambda self, section: shown.append(section)
    )
    app = _app(store, monkeypatch, agent_models=["test", "openai:b"], home="explore")
    session = app._agent_session
    landing = AskLanding(app)
    pickers = [
        session.drawer.chat.model_picker,
        app._editor.explore_feed.chat.model_picker,
        landing.picker,
    ]
    labels = [[a["label"] for a in p.actions] for p in pickers]
    assert labels == [["Manage models in Admin"] if admin else []] * 3
    if admin:
        for picker in pickers:
            picker._on_msg(SimpleNamespace(data={"action": 0}))
        assert shown == ["ai"] * 3


async def test_admins_get_the_menu_with_a_single_model(store, monkeypatch):
    monkeypatch.setattr("panel_flowdash.app.is_admin", lambda *args: True)
    monkeypatch.setenv("FLOWDASH_AGENT_MODEL", "test")
    picker = _app(store, monkeypatch)._agent_session.drawer.chat.model_picker
    assert [c.id for c in picker.choices] == ["test"]
    assert [a["label"] for a in picker.actions] == ["Manage models in Admin"]
