"""Hosts building their own agents on the models FlowDash resolves (``agent_factory``)."""

import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import ModelChoice
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.project import PROJECT_FILE


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    for name in ("FLOWDASH_AGENT_MODEL", "FLOWDASH_AGENT_MODELS"):
        monkeypatch.delenv(name, raising=False)


class Factory:
    """Records what FlowDash asked for and builds an agent whose model answers with its id."""

    def __init__(self, create=create_agent):
        self.calls = []
        self.answered = []
        self._create = create

    def __call__(self, model, choice):
        self.calls.append((model, choice.id, choice.label))

        async def stream(messages, info, model_id=choice.id):
            self.answered.append(model_id)
            yield "ok"

        return self._create(FunctionModel(stream_function=stream))


def _app(tmp_path, monkeypatch, ai="", user="ana", groups=(), **params):
    identity = Identity(user=user, groups=frozenset(groups))
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _config: identity)
    (tmp_path / PROJECT_FILE).write_text(ai)
    # FlowDash's own Explore agent cannot be made on the made-up model ids.
    if "explore_agent_factory" not in params:
        params.setdefault("explore_agent", False)
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


async def test_the_factory_builds_the_assistant_on_the_configured_default(tmp_path, monkeypatch):
    factory = Factory()
    app = _app(
        tmp_path,
        monkeypatch,
        agent_model="test:luna",
        agent_models=[{"id": "test:luna", "label": "Luna"}],
        agent_factory=factory,
    )
    session = app._agent_session
    assert factory.calls == [("test:luna", "test:luna", "Luna")]
    (choice,) = session.drawer.chat.model_picker.choices
    assert (choice.id, choice.name) == ("test:luna", "Luna")
    await session.runner.run("Hi")
    assert factory.answered == ["test:luna"] and len(factory.calls) == 1


async def test_the_picked_model_runs_on_an_agent_the_factory_builds(tmp_path, monkeypatch):
    factory = Factory()
    app = _app(
        tmp_path,
        monkeypatch,
        agent_models=[ModelChoice("test:a", label="A"), ModelChoice("test:b", label="B")],
        agent_factory=factory,
    )
    session = app._agent_session
    assert [c.id for c in session.drawer.chat.model_picker.choices] == ["test:a", "test:b"]
    assert factory.calls == [("test:a", "test:a", "A")]
    session.runner.model = "test:b"
    await session.runner.run("Hi")
    await session.runner.run("Again")
    assert factory.calls[1:] == [("test:b", "test:b", "B")]
    assert factory.answered == ["test:b", "test:b"]
    session.runner.model = "test:a"
    await session.runner.run("Back")
    assert factory.answered[-1] == "test:a" and len(factory.calls) == 2


async def test_a_limit_falls_back_to_an_agent_the_factory_builds(tmp_path, monkeypatch):
    from panel_flowdash.ai import ledger_for

    factory = Factory()
    ai = (
        "ai:\n  models:\n    - id: test:main\n      monthly_limit: 1\n      fallback: test:cheap\n"
        "    - id: test:cheap\n"
    )
    app = _app(tmp_path, monkeypatch, ai, agent_factory=factory)
    monkeypatch.setattr(app, "_notify", lambda *_a, **_kw: None)
    ledger_for(tmp_path).add("test:main", 2.0)
    await app._agent_session.runner.run("Hi", model="test:main")
    assert [call[1] for call in factory.calls] == ["test:main", "test:cheap"]
    assert factory.answered == ["test:cheap"]


def test_the_models_offered_to_the_person_are_the_ones_built(tmp_path, monkeypatch):
    ai = (
        "ai:\n  models:\n    - id: test:all\n"
        "    - id: test:analysts\n      groups: [analysts]\n"
        "  default: test:analysts\n"
    )
    factory = Factory()
    session = _app(tmp_path, monkeypatch, ai, agent_factory=factory)._agent_session
    assert [call[1] for call in factory.calls] == ["test:all"]
    assert [c.id for c in session.drawer.chat.model_picker.choices] == ["test:all"]
    factory = Factory()
    session = _app(
        tmp_path, monkeypatch, ai, groups=["analysts"], agent_factory=factory
    )._agent_session
    assert [call[1] for call in factory.calls] == ["test:analysts"]
    assert [c.id for c in session.drawer.chat.model_picker.choices] == [
        "test:all",
        "test:analysts",
    ]


def test_no_model_offered_means_no_agent(tmp_path, monkeypatch):
    factory = Factory()
    assert _app(tmp_path, monkeypatch, agent_factory=factory)._agent_session is None
    ai = "ai:\n  models:\n    - id: test:x\n      groups: [analysts]\n"
    assert _app(tmp_path, monkeypatch, ai, agent_factory=factory)._agent_session is None
    assert factory.calls == []


async def test_the_explore_factory_builds_on_the_models_offered_to_explore(tmp_path, monkeypatch):
    ai = (
        "ai:\n  models:\n    - id: test:edit\n      offered_to: [assistant]\n"
        "    - id: test:ask\n      offered_to: [explore]\n"
    )
    agents, explorers = Factory(), Factory(create_explore_agent)
    session = _app(
        tmp_path,
        monkeypatch,
        ai,
        agent_factory=agents,
        explore_agent_factory=explorers,
    )._agent_session
    assert [call[1] for call in agents.calls] == ["test:edit"]
    assert [call[1] for call in explorers.calls] == ["test:ask"]
    assert session.explore_runner is not None
    await session.explore_runner.run("What is there?")
    session.explore_runner.model = "test:ask"
    await session.explore_runner.run("And now?")
    assert [call[1] for call in explorers.calls] == ["test:ask"]
    assert explorers.answered == ["test:ask", "test:ask"] and agents.answered == []


def test_without_an_explore_factory_explore_gets_the_default_agent(tmp_path, monkeypatch):
    factory = Factory()
    session = _app(
        tmp_path, monkeypatch, agent_models=["test"], agent_factory=factory, explore_agent=None
    )._agent_session
    assert session.explore_runner is not None
    assert session.explore_runner.agent is not session.runner.agent


@pytest.mark.parametrize(
    ("params", "message"),
    [
        (
            {"agent_factory": Factory(), "agent": create_agent("test")},
            "both agent_factory and agent=.*an agent of your own",
        ),
        ({"agent_factory": Factory(), "agent": False}, "drop agent_factory"),
        (
            {"explore_agent_factory": Factory(), "explore_agent": False},
            "drop explore_agent_factory",
        ),
        (
            {"explore_agent_factory": Factory(), "explore_agent": "test:x"},
            "both explore_agent_factory and explore_agent=.*agent_models",
        ),
    ],
)
def test_a_factory_with_an_explicit_agent_is_an_error(tmp_path, monkeypatch, params, message):
    with pytest.raises(ValueError, match=message):
        _app(tmp_path, monkeypatch, agent_models=["test"], **params)


async def test_a_factory_that_fails_for_a_pick_turns_the_request_away(tmp_path, monkeypatch):
    factory = Factory()

    def flaky(model, choice):
        if choice.id == "test:b":
            raise RuntimeError("no key for b")
        return factory(model, choice)

    app = _app(tmp_path, monkeypatch, agent_models=["test:a", "test:b"], agent_factory=flaky)
    notes = []
    monkeypatch.setattr(app, "_notify", lambda severity, message, **_kw: notes.append(message))
    runner = app._agent_session.runner
    runner.model = "test:b"
    assert await runner.run("Hi") is None
    assert notes == ["The model test:b cannot be used: no key for b"]
    assert factory.answered == []


async def test_a_failing_factory_keeps_credentials_out_of_the_toast(tmp_path, monkeypatch):
    def leaky(model, choice):
        if choice.id == "test:b":
            raise RuntimeError("cannot reach https://user:hunter2@example.com")
        return Factory()(model, choice)

    app = _app(tmp_path, monkeypatch, agent_models=["test:a", "test:b"], agent_factory=leaky)
    notes = []
    monkeypatch.setattr(app, "_notify", lambda severity, message, **_kw: notes.append(message))
    app._agent_session.runner.model = "test:b"
    assert await app._agent_session.runner.run("Hi") is None
    assert "hunter2" not in notes[0]


def test_a_model_string_as_agent_is_the_default_the_factory_builds(tmp_path, monkeypatch):
    factory = Factory()
    session = _app(tmp_path, monkeypatch, agent="test:luna", agent_factory=factory)._agent_session
    assert session is not None
    assert [call[1] for call in factory.calls] == ["test:luna"]


def test_a_factory_that_fails_at_start_turns_off_an_assistant_on_project_models(
    tmp_path, monkeypatch, caplog
):
    def broken(model, choice):
        raise RuntimeError("no key")

    ai = "ai:\n  models:\n    - id: test:a\n"
    assert _app(tmp_path, monkeypatch, ai, agent_factory=broken)._agent_session is None
    assert "The assistant is off" in caplog.text


def test_a_factory_that_fails_at_start_on_models_in_code_raises(tmp_path, monkeypatch):
    def broken(model, choice):
        raise RuntimeError("no key")

    with pytest.raises(RuntimeError, match="no key"):
        _app(tmp_path, monkeypatch, agent_models=["test:a"], agent_factory=broken)


@pytest.mark.parametrize("source", ["project", "code"])
def test_an_explore_factory_that_fails_at_start_leaves_the_assistant_on(
    tmp_path, monkeypatch, caplog, source
):
    def broken(model, choice):
        raise RuntimeError("no key")

    if source == "project":
        params = {"ai": "ai:\n  models:\n    - id: test:a\n"}
    else:
        params = {"agent_models": ["test:a"]}
    agents = Factory()
    session = _app(
        tmp_path, monkeypatch, agent_factory=agents, explore_agent_factory=broken, **params
    )._agent_session
    assert session is not None and session.explore_runner is None
    assert [call[1] for call in agents.calls] == ["test:a"]
    assert "Asking in Explore is off" in caplog.text


async def test_an_explore_factory_that_fails_for_a_pick_turns_the_request_away(
    tmp_path, monkeypatch
):
    explorers = Factory(create_explore_agent)

    def flaky(model, choice):
        if choice.id == "test:b":
            raise RuntimeError("no key for b")
        return explorers(model, choice)

    app = _app(
        tmp_path,
        monkeypatch,
        agent_models=["test:a", "test:b"],
        agent_factory=Factory(),
        explore_agent_factory=flaky,
    )
    notes = []
    monkeypatch.setattr(app, "_notify", lambda severity, message, **_kw: notes.append(message))
    runner = app._agent_session.explore_runner
    runner.model = "test:b"
    assert await runner.run("What is there?") is None
    assert notes == ["The model test:b cannot be used: no key for b"]
    assert explorers.answered == []


def test_an_explore_factory_builds_on_a_ready_made_assistant_s_model(tmp_path, monkeypatch):
    explorers = Factory(create_explore_agent)
    agent = create_agent("test")
    session = _app(
        tmp_path, monkeypatch, agent=agent, explore_agent_factory=explorers
    )._agent_session
    assert session.runner.agent is agent
    assert session.explore_runner is not None
    assert [call[0] for call in explorers.calls] == [agent.model]
