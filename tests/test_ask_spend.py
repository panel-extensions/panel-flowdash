"""Ask runs (Explore, the Ask home, chats) count against the models' spend limits like the assistant's."""

import getpass
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic_ai")

from panel_agents import ModelChoice
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from panel_flowdash.agent.assistant import create_agent, create_explore_agent
from panel_flowdash.ai import ledger_for
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.explore import is_explore_run
from panel_flowdash.project import PROJECT_FILE

ME = getpass.getuser()
COST = 0.25


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("FLOWDASH_AGENT_MODEL", "FLOWDASH_AGENT_MODELS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user=ME))
    # Give the audit log and the budget check the same price for the test models.
    monkeypatch.setattr(ModelResponse, "cost", lambda self: SimpleNamespace(total_price=COST))


class Models:
    """FunctionModels that record which of them answered."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, name: str, fail: bool = False) -> FunctionModel:
        async def stream(messages, info):
            self.calls.append(name)
            yield "ok"

        async def fail_later(messages, info):
            self.calls.append(name)
            if len(messages) > 1:
                raise RuntimeError("The provider went away")
            yield {0: DeltaToolCall(name="no_such_tool", json_args="{}")}

        return FunctionModel(stream_function=fail_later if fail else stream)


def _app(tmp_path, monkeypatch, ai, **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n{ai}")
    app = FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        auth_config=AuthConfig(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )
    return app


def _notes(app):
    """What the notices above the Explore composer say, each as its title and text."""
    stack = app._editor.explore_feed.notices.stack
    return [" ".join(filter(None, (i["title"], i.get("text")))) for i in stack.items]


def _single(tmp_path, monkeypatch, models, entry="monthly_limit: 1", **params):
    """An app offering one model, fn:main, to the assistant and Explore."""
    main = models("main", **params)
    ai = f"ai:\n  models:\n    - id: fn:main\n      {entry}\n"
    return _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(main),
        agent_models=[ModelChoice("fn:main", model=main)],
    )


async def test_an_explore_run_is_recorded_against_its_model_and_person(tmp_path, monkeypatch):
    models = Models()
    app = _single(tmp_path, monkeypatch, models)
    await app._agent_session.explore_runner.run("How many rows?")
    assert models.calls == ["main"]
    ledger = ledger_for(tmp_path)
    assert ledger.month("fn:main") == (COST, 1)
    assert ledger.person_spent("fn:main", ME) == COST


async def test_an_explore_run_through_the_composer_is_recorded(tmp_path, monkeypatch):
    # The composer's picker names the Explore agent's own model, not the assistant's.
    models = Models()
    app = _ready_made(tmp_path, monkeypatch, models)
    session = app._agent_session
    feed = app._editor.explore_feed
    feed.chat  # noqa: B018
    assert session.explore_runner.model is session.explore_runner.agent.model
    await feed.chat.submit("How many rows?")
    assert models.calls == ["explore"]
    assert ledger_for(tmp_path).month("function::stream") == (COST, 1)


async def test_an_explore_run_is_refused_at_the_monthly_limit(tmp_path, monkeypatch):
    models = Models()
    app = _single(tmp_path, monkeypatch, models)
    ledger_for(tmp_path).add("fn:main", 1.0, user="someone-else")
    assert await app._agent_session.explore_runner.run("How many rows?") is None
    assert models.calls == []
    assert "reached its monthly limit of $1.00" in _notes(app)[0]


async def test_an_explore_run_is_refused_at_the_person_limit(tmp_path, monkeypatch):
    models = Models()
    app = _single(tmp_path, monkeypatch, models, entry="person_limit: 1")
    runner = app._agent_session.explore_runner
    ledger_for(tmp_path).add("fn:main", 1.0, user="someone-else")
    await runner.run("How many rows?")
    assert models.calls == ["main"]
    ledger_for(tmp_path).add("fn:main", 1.0, user=ME)
    assert await runner.run("And now?") is None
    assert models.calls == ["main"]
    assert "reached your monthly limit of $1.00" in _notes(app)[0]


async def test_an_explore_run_over_the_limit_runs_on_the_fallback(tmp_path, monkeypatch):
    models = Models()
    main, cheap = models("main"), models("cheap")
    ai = (
        "ai:\n  models:\n    - id: fn:main\n      monthly_limit: 1\n      fallback: fn:cheap\n"
        "    - id: fn:cheap\n"
    )
    app = _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(main),
        explore_agent=create_explore_agent(main),
        agent_models=[ModelChoice("fn:main", model=main), ModelChoice("fn:cheap", model=cheap)],
    )
    ledger = ledger_for(tmp_path)
    ledger.add("fn:main", 1.0)
    await app._agent_session.explore_runner.run("How many rows?", model=main)
    assert models.calls == ["cheap"]
    assert ledger.month("fn:cheap") == (COST, 1) and ledger.person_spent("fn:cheap", ME) == COST
    assert "so this request uses fn:cheap" in _notes(app)[0]


def _ready_made(tmp_path, monkeypatch, models):
    """Ready-made agents, as Lumen passes them, the Explore one on a model object of its own."""
    ai = "ai:\n  models:\n    - id: function::stream\n      monthly_limit: 1\n"
    return _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(models("main")),
        explore_agent=create_explore_agent(models("explore")),
    )


async def test_a_ready_made_explore_agent_on_its_own_model_is_capped(tmp_path, monkeypatch):
    models = Models()
    app = _ready_made(tmp_path, monkeypatch, models)
    runner = app._agent_session.explore_runner
    await runner.run("How many rows?")
    assert models.calls == ["explore"]
    assert ledger_for(tmp_path).month("function::stream") == (COST, 1)
    ledger_for(tmp_path).add("function::stream", 1.0)
    assert await runner.run("And now?") is None
    assert models.calls == ["explore"]


async def test_a_ready_made_explore_agent_among_several_models_is_charged_to_its_own(
    tmp_path, monkeypatch
):
    # With several models offered, nothing is picked for Explore until its composer is shown.
    models = Models()
    a, b = models("a"), models("b")
    ai = (
        "ai:\n  models:\n"
        "    - id: fn:a\n      monthly_limit: 1\n"
        "    - id: test:test\n      monthly_limit: 1\n"
    )
    app = _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(a),
        agent_models=[ModelChoice("fn:a", model=a), ModelChoice("fn:b", model=b)],
        explore_agent=create_explore_agent(TestModel(call_tools=[])),
    )
    runner = app._agent_session.explore_runner
    assert runner.model is None
    await runner.run("How many rows?")
    ledger = ledger_for(tmp_path)
    assert ledger.month("test:test") == (COST, 1)
    assert ledger.month("fn:a") == (0.0, 0)


async def test_a_model_no_entry_matches_is_warned_about_once(tmp_path, monkeypatch, caplog):
    # Its spend is neither limited nor recorded, so the operator is told.
    models = Models()
    a, b = models("a"), models("b")
    ai = "ai:\n  models:\n    - id: fn:a\n      monthly_limit: 1\n"
    app = _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(a),
        agent_models=[ModelChoice("fn:a", model=a), ModelChoice("fn:b", model=b)],
        explore_agent=create_explore_agent(TestModel(call_tools=[])),
    )
    runner = app._agent_session.explore_runner
    with caplog.at_level("WARNING", logger="panel_flowdash.agent.session"):
        await runner.run("How many rows?")
        await runner.run("And now?")
    warnings = [r for r in caplog.records if "matches no configured model" in r.getMessage()]
    assert [r.getMessage().split()[2] for r in warnings] == ["test:test"]


async def test_an_explore_run_that_fails_midway_records_what_it_spent(tmp_path, monkeypatch):
    models = Models()
    app = _single(tmp_path, monkeypatch, models, fail=True)
    await app._agent_session.explore_runner.run("How many rows?")
    assert models.calls == ["main", "main"]
    usd, _requests = ledger_for(tmp_path).month("fn:main")
    assert usd == COST


async def test_the_audit_log_and_the_ledger_count_the_same_explore_calls(tmp_path, monkeypatch):
    models = Models()
    app = _single(tmp_path, monkeypatch, models)
    runner = app._agent_session.explore_runner
    await runner.run("How many rows?")
    await runner.run("And columns?")
    calls = [
        entry
        for entry in app._audit_trail().entries()
        if entry.get("kind") == "model_call" and is_explore_run(entry.get("run") or "")
    ]
    usd, requests = ledger_for(tmp_path).month("fn:main")
    assert sum(entry.get("cost_usd") or 0 for entry in calls) == usd == 2 * COST
    assert len({entry["run"] for entry in calls}) == requests == 2


async def test_an_explore_agent_from_the_host_s_factory_is_capped(tmp_path, monkeypatch):
    from tests._helpers.agent import Factory

    factory = Factory(create_explore_agent)
    ai = "ai:\n  models:\n    - id: test:main\n      monthly_limit: 1\n"
    app = _app(
        tmp_path,
        monkeypatch,
        ai,
        agent=create_agent(Models()("main")),
        agent_models=["test:main"],
        explore_agent_factory=factory,
    )
    runner = app._agent_session.explore_runner
    await runner.run("How many rows?")
    assert factory.answered == ["test:main"]
    assert ledger_for(tmp_path).month("test:main") == (COST, 1)
    ledger_for(tmp_path).add("test:main", 1.0)
    assert await runner.run("And now?") is None
    assert factory.answered == ["test:main"]
