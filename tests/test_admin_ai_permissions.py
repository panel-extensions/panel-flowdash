"""Tests for the admin view's AI and Permissions sections and how the app applies them."""

import asyncio
import copy
import datetime as dt
import json
import logging
import os
import sys
import weakref

import panel as pn
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import ai as ai_module, util as util_module
from panel_flowdash.admin import ADMIN_ROUTE, AISettings, PermissionsForm
from panel_flowdash.admin.access import has_sign_in
from panel_flowdash.admin.ai import provider_status
from panel_flowdash.admin.form import using_app
from panel_flowdash.ai import (
    KEY_CHECKS,
    ModelEntry,
    UsageLedger,
    _fetch_body,
    check_key,
    ledger_for,
    plan_model,
    select_model,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity, make_authorize_callback
from panel_flowdash.command import serve as serve_module
from panel_flowdash.permissions import (
    PermissionsUnavailable,
    approval_rules,
    project_permissions,
)
from panel_flowdash.project import PROJECT_FILE, ProjectError, load_project, parse_project
from panel_flowdash.secret_store import (
    KEY_ENV,
    SIGN_IN_HINT,
    SecretError,
    describe_secret,
    encrypt_secret,
    fernet_key,
    resolve_secret,
    storage_blocked,
    valid_endpoint,
)
from panel_flowdash.util import watch_models
from tests._helpers.admin import ME, _section, configured_app as _app

from ._docs import LockedDoc

cryptography = pytest.importorskip("cryptography")

SECRET = "sk-or-v1-this-is-the-secret-0123456789"
ENV_SECRET = "sk-env-another-secret-abcdefgh"


@pytest.fixture(autouse=True)
def secret_key(monkeypatch, tmp_path):
    """Encrypt with a key of the test's own, and never touch the real keyring or key file."""
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setenv("FLOWDASH_SECRET_KEY_FILE", str(tmp_path / "keys" / "secret.key"))
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    for name in ("FLOWDASH_AGENT_MODEL", "FLOWDASH_AGENT_MODELS", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    KEY_CHECKS.clear()
    yield
    KEY_CHECKS.clear()


def _document_text(viewable) -> str:
    """Return everything the browser would receive for *viewable*, as one JSON string."""
    doc = Document()
    doc.add_root(pn.panel(viewable).get_root(doc))
    return json.dumps(doc.to_json().content, default=str)


class TestSecrets:
    def test_a_stored_secret_round_trips_and_names_its_key(self):
        stored = encrypt_secret(SECRET)
        assert SECRET not in str(stored)
        assert set(stored) == {"encrypted", "key_id"}
        assert resolve_secret(stored) == SECRET

    def test_rotation_decrypts_values_made_with_an_older_key(self, monkeypatch):
        old = os.environ[KEY_ENV]
        stored = encrypt_secret(SECRET)
        monkeypatch.setenv(KEY_ENV, f"{fernet_key()},{old}")
        assert resolve_secret(stored) == SECRET
        assert encrypt_secret(SECRET)["key_id"] != stored["key_id"]

    def test_a_value_whose_key_is_gone_asks_to_be_entered_again(self, monkeypatch):
        stored = encrypt_secret(SECRET)
        monkeypatch.setenv(KEY_ENV, fernet_key())
        with pytest.raises(SecretError, match="enter it again") as info:
            resolve_secret(stored)
        assert SECRET not in str(info.value)
        assert describe_secret(stored).error and describe_secret(stored).source == "stored"

    def test_without_a_configured_key_one_is_made_in_a_private_file(self, monkeypatch, tmp_path):
        monkeypatch.delenv(KEY_ENV)
        stored = encrypt_secret(SECRET)
        key_file = tmp_path / "keys" / "secret.key"
        assert key_file.is_file()
        if os.name != "nt":
            assert key_file.stat().st_mode & 0o777 == 0o600
        assert resolve_secret(stored) == SECRET

    def test_a_reference_reads_its_variable_and_shows_only_the_last_four(self, monkeypatch):
        monkeypatch.setenv("MY_KEY", ENV_SECRET)
        info = describe_secret("${MY_KEY}")
        assert (info.source, info.env, info.last4) == ("env", "MY_KEY", ENV_SECRET[-4:])
        monkeypatch.delenv("MY_KEY")
        assert "MY_KEY" in describe_secret("${MY_KEY}").error

    @pytest.mark.parametrize(
        "setting",
        [
            "api_key: ${OTHER_KEY}",
            "base_url: https://example.org/v1?x=1",
            "base_url: http://169.254.169.254/latest/meta-data/",
            "base_url: https://user@example.com/",
        ],
    )
    def test_provider_rejects_unscoped_keys_and_invalid_urls(self, sections, setting):
        with pytest.raises(ProjectError):
            parse_project(f"ai:\n  providers:\n    openai:\n      {setting}\n")

    def test_a_cloud_provider_url_sends_its_key_over_https(self, sections, monkeypatch):
        monkeypatch.setenv("FLOWDASH_ALLOW_PRIVATE_ENDPOINTS", "127.0.0.1 10.0.0.0/8")
        with pytest.raises(ProjectError, match="https"):
            parse_project(
                "ai:\n  providers:\n    openai:\n      base_url: http://gateway.example/v1\n"
            )
        config = {"providers": {"openrouter": {"base_url": "http://8.8.8.8/v1"}}}
        with pytest.raises(SecretError, match="https"):
            ai_module.model_object(ModelEntry("openrouter:test"), config)
        for url in (
            "https://gateway.example/v1",
            "http://localhost:4000/v1",
            "http://10.0.0.5/v1",
        ):
            parse_project(f"ai:\n  providers:\n    openai:\n      base_url: {url}\n")
        parse_project("ai:\n  providers:\n    ollama:\n      base_url: http://gpu.example:11434\n")

    def test_a_plain_http_provider_url_fails_before_pydantic_ai_is_needed(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "pydantic_ai", None)
        monkeypatch.setitem(sys.modules, "pydantic_ai.models", None)
        config = {"providers": {"openrouter": {"base_url": "http://8.8.8.8/v1"}}}
        with pytest.raises(SecretError, match="https"):
            ai_module.model_object(ModelEntry("openrouter:test"), config)

    @pytest.mark.parametrize(
        "url",
        [
            "http://[fd00:ec2::254]",
            "http://100.100.100.200",
            "https://example.org/\x00",
            "https://example.org/\x7f",
        ],
    )
    def test_endpoint_rejects_metadata_and_controls(self, url):
        assert not valid_endpoint(url)

    def test_missing_configured_key_never_uses_default(self, monkeypatch):
        pytest.importorskip("pydantic_ai")
        monkeypatch.delenv("FLOWDASH_AI_MISSING", raising=False)
        config = {"providers": {"openai": {"api_key": "${FLOWDASH_AI_MISSING}"}}}
        with pytest.raises(SecretError):
            ai_module.model_object(ModelEntry("openai:test"), config)

    def test_the_project_file_refuses_a_key_written_in_it(self, sections, tmp_path):
        text = "ai:\n  providers:\n    openai:\n      api_key: sk-plain-text\n"
        with pytest.raises(ProjectError) as info:
            parse_project(text, tmp_path / PROJECT_FILE)
        (problem,) = info.value.problems
        assert problem.keys == ("providers", "openai", "api_key") and problem.line == 4
        assert "never written in the file" in problem.message


class TestKeysNeverReachTheBrowserOrTheFile:
    def test_web_settings_only_show_key_presence(self, sections, tmp_path, monkeypatch):
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", SECRET)
        app = _app(tmp_path)
        view = _section(app, "ai")
        assert view._web_provider.value == "off"
        view._web_provider.value = "brave"
        view._web_limit.value = 12
        view._web_allow.value = "example.org, example.com"
        view._web_deny.value = "private.example.org"
        view._save_web(None)
        assert view.ai()["web_tables"] == {
            "provider": "brave",
            "monthly_limit": 12,
            "allow": ["example.org", "example.com"],
            "deny": ["private.example.org"],
        }
        assert "brave: set" in view._web_usage.object
        assert SECRET not in _document_text(app._admin_view(f"{ADMIN_ROUTE}/ai"))
        assert SECRET not in (tmp_path / PROJECT_FILE).read_text()

    def test_a_stored_key_is_encrypted_in_the_file_and_never_sent(
        self, sections, tmp_path, caplog
    ):
        caplog.set_level(logging.DEBUG)
        app = _app(tmp_path, "ai:\n  models:\n    - id: openrouter:ibm/granite\n")
        view = _section(app, "ai")
        assert isinstance(view, AISettings)
        view.open_key_dialog("openrouter")
        view._use_env.value = False
        # What the browser sends as the admin types the key.
        view._key.value = SECRET
        assert view.save_key()
        written = (tmp_path / PROJECT_FILE).read_text()
        assert SECRET not in written
        stored = load_project(tmp_path / PROJECT_FILE).get("ai")["providers"]["openrouter"][
            "api_key"
        ]
        assert resolve_secret(stored) == SECRET
        assert view._key.value == "" and view._key.value_input == ""
        page = app._admin_view(f"{ADMIN_ROUTE}/ai")
        text = _document_text(page)
        assert SECRET not in text and SECRET[-4:] in text
        assert SECRET not in caplog.text

    def test_a_key_from_the_environment_is_written_as_a_reference(
        self, sections, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("FLOWDASH_AI_ENV_VARS", "TEAM_OPENAI_KEY")
        monkeypatch.setenv("TEAM_OPENAI_KEY", ENV_SECRET)
        app = _app(tmp_path, "ai:\n  models:\n    - id: openai:gpt-6\n")
        view = _section(app, "ai")
        view.open_key_dialog("openai")
        view._env_name.value = "TEAM_OPENAI_KEY"
        assert view.save_key()
        written = (tmp_path / PROJECT_FILE).read_text()
        assert "${TEAM_OPENAI_KEY}" in written and ENV_SECRET not in written
        assert ENV_SECRET not in _document_text(app._admin_view(f"{ADMIN_ROUTE}/ai"))

    def test_the_model_gets_the_key_without_it_entering_the_environment(self, sections, tmp_path):
        pytest.importorskip("pydantic_ai")
        pytest.importorskip("openai")
        stored = encrypt_secret(SECRET)
        text = (
            "ai:\n  providers:\n    openai:\n      api_key: {encrypted: "
            f"{stored['encrypted']!r}, key_id: {stored['key_id']!r}}}\n"
            "  models:\n    - id: openai:gpt-6\n"
        )
        app = _app(tmp_path, text)
        from panel_flowdash.ai import model_object

        ai = app._project_section("ai")
        (entry,), _ = app._model_entries(ai)
        model = model_object(entry, ai)
        assert model is not None and model.model_name == "gpt-6"
        assert SECRET not in os.environ.values()

    def test_ollama_status_shows_the_active_server(self, monkeypatch):
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.setenv("OLLAMA_HOST", "gpu")

        def urls(ai):
            return [item["text"] for item in provider_status(ai, "ollama").detail]

        detail = provider_status({}, "ollama").detail
        assert detail == [{"icon": "link", "text": "http://gpu:11434", "mono": True}]
        monkeypatch.setenv("OLLAMA_BASE_URL", "https://proxy.example/ollama/v1/")
        assert urls({}) == ["https://proxy.example/ollama"]
        ai = {"providers": {"ollama": {"base_url": "https://project.example/v1"}}}
        assert urls(ai) == ["https://project.example"]

    def test_ollama_status_hides_invalid_environment_credentials(self, monkeypatch):
        monkeypatch.setenv("OLLAMA_BASE_URL", "https://user:password@gpu.example/v1")
        status = provider_status({}, "ollama")
        assert not status.usable
        assert "password" not in repr(status.detail)

    async def test_key_check_uses_the_url_being_typed(self, sections, tmp_path, monkeypatch):
        async def check(name, key, url):
            assert url == "http://localhost:11331"
            return ai_module.KeyCheck(True, "Reachable.")

        monkeypatch.setattr("panel_flowdash.admin.ai.check_key", check)
        view = _section(_app(tmp_path), "ai")
        view.open_key_dialog("ollama")
        view._base_url._process_events({"value_input": "http://localhost:11331"})
        assert (await view.test_typed()).ok

    async def test_provider_requests_decline_redirects(self, monkeypatch):
        from types import SimpleNamespace

        from tornado.httpclient import AsyncHTTPClient

        redirects = []

        async def fetch(self, url, **kwargs):
            redirects.append(kwargs.get("follow_redirects", True))
            return SimpleNamespace(code=302, reason="Found", body=b"")

        monkeypatch.setattr(AsyncHTTPClient, "fetch", fetch)
        assert not (await check_key("openai", SECRET)).ok
        await ai_module.list_models("openai", SECRET, fetch=_fetch_body)
        assert redirects == [False, False]

    async def test_a_rejected_key_says_so_without_the_key(self):
        seen = {}

        async def fetch(url, headers):
            seen.update(headers)
            return 401, "Unauthorized"

        result = await check_key("openrouter", SECRET, fetch=fetch)
        assert not result.ok and "401 Unauthorized" in result.message
        assert SECRET not in result.message and seen["Authorization"] == f"Bearer {SECRET}"


def _live_model_sessions(monkeypatch):
    """Isolate the open model sessions and let every model be picked without a provider key."""
    pytest.importorskip("pydantic_ai")
    from panel_agents.adapters.pydantic_ai import AgentRunner

    monkeypatch.setattr(util_module, "_MODEL_SESSIONS", weakref.WeakKeyDictionary())
    monkeypatch.setattr(AgentRunner, "unavailable_reason", lambda self, target: None)


class TestModels:
    def test_zero_limit_shows_a_full_spend_bar(self, sections, tmp_path):
        app = _app(tmp_path, "ai:\n  models: [{id: openai:a, monthly_limit: 0}]\n")
        (row,) = _section(app, "ai")._table.object
        assert row["spend"]["bar"]["share"] == 1

    def test_models_withdrawn_only_from_explore(self, sections, tmp_path, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from panel_agents import ModelChoice
        from panel_agents.adapters.pydantic_ai import AgentRunner

        monkeypatch.setattr(AgentRunner, "unavailable_reason", lambda self, target: None)
        app = _app(tmp_path, "ai:\n  models: [{id: openai:a}, {id: openai:b}]\n")
        session = app._agent_session
        session.set_models(
            [ModelChoice("openai:a")], "openai:a", [], list(session.entries.values())
        )
        assert session.plan_request("openai:a", surface="explore")[0] is None
        assert session.plan_request("openai:a")[0] == "openai:a"

    def test_refresh_preserves_a_code_only_agent(self, sections, tmp_path):
        pytest.importorskip("pydantic_ai")
        from pydantic_ai.models.test import TestModel

        from panel_flowdash.agent.assistant import create_agent

        app = _app(tmp_path, agent=create_agent(TestModel()))
        session = app._agent_session
        target = session.runner.agent.model
        before = session.plan_request(target)
        assert before[0] is not None
        app._refresh_models()
        assert session.plan_request(target) == before

    async def test_destroy_stops_runners_and_checks(self, sections, tmp_path):
        pytest.importorskip("pydantic_ai")
        from panel_agents import events
        from pydantic_ai.exceptions import ApprovalRequired
        from pydantic_ai.toolsets import FunctionToolset

        from panel_flowdash.agent.assistant import create_agent
        from tests._helpers.agent import scripted

        active = []
        paused = asyncio.Event()

        class Tools(FunctionToolset):
            async def __aenter__(self):
                active.append(self)
                return await super().__aenter__()

            async def __aexit__(self, *args):
                active.remove(self)
                return await super().__aexit__(*args)

        def publish():
            raise ApprovalRequired()

        agent = create_agent(scripted(("publish", {})), toolsets=[Tools([publish])])
        doc = Document()
        with set_curdoc(doc):
            app = _app(tmp_path, agent=agent)
        session = app._agent_session
        runner = session.runner

        def on_event(event):
            if isinstance(event, events.ApprovalRequested):
                paused.set()

        runner.state.subscribe(on_event)
        pending = asyncio.get_running_loop().create_future()
        session._checks.add(pending)
        run = asyncio.create_task(runner.run("Publish"))
        try:
            await asyncio.wait_for(paused.wait(), timeout=5)
            assert active and not run.done()
        finally:
            for callback in list(doc.session_destroyed_callbacks):
                callback(None)
        await asyncio.wait_for(run, timeout=5)
        assert pending.cancelled()
        assert not active
        assert [run.status for run in runner.state.runs.values()] == ["cancelled"]

    def test_destroy_continues_after_cleanup_errors(self, sections, tmp_path, monkeypatch):
        pytest.importorskip("pydantic_ai")
        from pydantic_ai.models.test import TestModel

        from panel_flowdash.agent.assistant import create_agent

        session = _app(tmp_path, agent=create_agent(TestModel()))._agent_session
        stopped = []

        def fail():
            raise RuntimeError("already closed")

        monkeypatch.setattr(session.runner, "close", fail)
        session._audit_stops.extend([fail, lambda: stopped.append(True)])
        session._destroy(None)
        assert stopped

    def test_code_models_come_first_and_the_file_adds_limits_and_models(self, sections, tmp_path):
        text = (
            "ai:\n  default: anthropic:claude-haiku\n  models:\n"
            "    - id: openai:luna\n      monthly_limit: 50\n      fallback: anthropic:claude-haiku\n"
            "    - id: anthropic:claude-haiku\n      label: Haiku\n      offered_to: [assistant]\n"
            "      groups: [analysts]\n      settings: {temperature: 0}\n"
        )
        app = _app(
            tmp_path,
            text,
            agent_models=[{"id": "openai:luna", "label": "Luna"}],
            settings_sources={"agent_models": "--agent-model"},
        )
        entries, default = app._model_entries(app._project_section("ai"))
        luna, haiku = entries
        assert (luna.label, luna.locked, luna.monthly_limit) == (
            "Luna",
            "set with --agent-model",
            50,
        )
        assert haiku.settings == {"temperature": 0} and haiku.locked is None
        assert default == "anthropic:claude-haiku"
        analyst = Identity(user="ana", groups=frozenset({"analysts"}))
        assert haiku.offered(analyst, "assistant") and not haiku.offered(analyst, "explore")
        assert not haiku.offered(Identity(user="bo"), "assistant")

    def test_the_drawer_saves_a_model_and_the_table_shows_it(self, sections, tmp_path):
        app = _app(tmp_path)
        view = _section(app, "ai")
        view.open_model(None)
        view._model_id.value = "openai:gpt-6"
        view._label.value = "Six"
        view._offered.value = ["explore"]
        view._settings_inputs["max_tokens"].value = "2,000"
        view._limit.value = "25"
        assert view.save_model()
        (model,) = load_project(tmp_path / PROJECT_FILE).get("ai")["models"]
        assert model == {
            "id": "openai:gpt-6",
            "label": "Six",
            "offered_to": ["explore"],
            "settings": {"max_tokens": 2000},
            "monthly_limit": 25.0,
        }
        assert not view._drawer.open
        view.open_model(None)
        view._model_id.value = "no-provider"
        assert not view.save_model()
        assert "names the provider" in view._drawer_alert.object

    async def test_the_drawer_suggests_the_models_of_providers_with_a_key(
        self, sections, tmp_path, monkeypatch
    ):
        for provider in ai_module.PROVIDERS.values():
            if provider.env:
                monkeypatch.delenv(provider.env, raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", SECRET)
        monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_SECRET)
        lists = {
            "https://api.openai.com/v1/models": {"data": [{"id": "gpt-6"}]},
            "https://api.anthropic.com/v1/models": {"data": [{"id": "claude-x"}]},
        }
        asked = []

        async def fetch(url, headers):
            asked.append(url.split("?")[0])
            return 200, json.dumps(lists[url.split("?")[0]])

        monkeypatch.setattr(ai_module, "_fetch_body", fetch)
        view = _section(_app(tmp_path), "ai")
        assert await view.suggest_models() == ["openai:gpt-6", "anthropic:claude-x"]
        assert view._model_id.options == ["openai:gpt-6", "anthropic:claude-x"]
        assert view._model_id.helper_text == "Models listed by OpenAI and Anthropic."
        assert sorted(asked) == sorted(lists)
        view._model_id.value = "openai:not-listed"
        assert view._model_id.value == "openai:not-listed"

    async def test_the_drawer_says_when_no_provider_has_a_key(
        self, sections, tmp_path, monkeypatch
    ):
        for provider in ai_module.PROVIDERS.values():
            if provider.env:
                monkeypatch.delenv(provider.env, raising=False)
        view = _section(_app(tmp_path), "ai")
        assert await view.suggest_models() == []
        assert "Set a provider's key" in view._model_id.helper_text

    def test_a_model_added_without_touching_offered_to_is_offered_everywhere(
        self, sections, tmp_path
    ):
        view = _section(_app(tmp_path), "ai")
        view.open_model(None)
        assert view._offered.value == ["assistant", "explore"]
        assert not view._offered_note.visible
        view._model_id.value = "openai:gpt-6.2-sol"
        view._label.value = "Sol"
        assert view.save_model()
        (model,) = load_project(tmp_path / PROJECT_FILE).get("ai")["models"]
        assert model == {"id": "openai:gpt-6.2-sol", "label": "Sol"}

    def test_a_model_offered_to_no_one_says_it_is_hidden(self, sections, tmp_path):
        text = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n      offered_to: []\n"
        view = _section(_app(tmp_path, text), "ai")
        rows = {row["id"]: row for row in view._table.object}
        assert rows["openai:b"]["status"]["label"] == "Hidden: offered to no one"
        assert rows["openai:b"]["offered"] == "No one"
        assert rows["openai:a"]["status"]["label"] != "Hidden: offered to no one"
        view.open_model("openai:b")
        assert view._offered.value == [] and view._offered_note.visible
        view._offered.value = ["explore"]
        assert not view._offered_note.visible

    def test_only_a_model_offered_to_the_assistant_can_be_the_default(self, sections, tmp_path):
        text = (
            "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n      offered_to: [explore]\n"
        )
        app = _app(tmp_path, text)
        view = _section(app, "ai")
        rows = {row["id"]: row for row in view._table.object}
        assert rows["openai:b"]["default"]["disabled"]
        assert "Offer openai:b to Ask" in rows["openai:b"]["default"]["title"]
        assert not rows["openai:a"]["default"]["disabled"]
        assert not view.set_default("openai:b")
        assert "Offer openai\\:b to Ask" in view._alert.object
        assert "default" not in load_project(tmp_path / PROJECT_FILE).get("ai")
        assert view.set_default("openai:a")

    def test_a_default_the_assistant_is_not_offered_is_passed_over(self, sections, tmp_path):
        text = (
            "ai:\n  default: openai:b\n  models:\n    - id: openai:a\n"
            "    - id: openai:b\n      offered_to: []\n"
        )
        app = _app(tmp_path, text)
        assert app._model_entries(app._project_section("ai"))[1] == "openai:a"
        rows = {row["id"]: row for row in _section(app, "ai")._table.object}
        assert rows["openai:a"]["default"]["icon"] == "radio_button_checked"

    def test_the_drawer_keeps_the_default_offered_to_the_assistant(self, sections, tmp_path):
        text = "ai:\n  default: openai:b\n  models:\n    - id: openai:a\n    - id: openai:b\n"
        view = _section(_app(tmp_path, text), "ai")
        view.open_model("openai:b")
        view._offered.value = ["explore"]
        assert not view.save_model()
        assert "is the default model" in view._drawer_alert.object
        assert "offered_to" not in load_project(tmp_path / PROJECT_FILE).get("ai")["models"][1]
        view.open_model("openai:a")
        view._offered.value = ["explore"]
        assert view.save_model()

    def test_open_sessions_offer_a_saved_model_without_a_reload(
        self, sections, tmp_path, monkeypatch
    ):
        _live_model_sessions(monkeypatch)
        text = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n      offered_to: [assistant]\n"
        app = _app(tmp_path, text, home="explore")
        other = _app(tmp_path, text, home="explore")
        session = app._agent_session
        docs = [Document(), Document()]
        for doc, each in zip(docs, (app, other), strict=True):
            watch_models(doc, tmp_path / PROJECT_FILE, each._refresh_models)
        chat, feed = session.drawer.chat, app._editor.explore_feed
        assert [c.id for c in chat.model_picker.choices] == ["openai:a", "openai:b"]
        assert [c.id for c in feed.chat.model_picker.choices] == ["openai:a"]
        chat.model_id = "openai:b"
        app._home_content("/")
        landing = app._home_page.ask
        assert [c.id for c in landing.picker.choices] == ["openai:a"]
        view = _section(app, "ai")
        view.open_model(None)
        view._model_id.value = "openai:c"
        view._label.value = "Sea"
        assert view.save_model()
        for picker in (chat.model_picker, other._agent_session.drawer.chat.model_picker):
            assert [(c.id, c.name) for c in picker.choices] == [
                ("openai:a", "openai:a"),
                ("openai:b", "openai:b"),
                ("openai:c", "Sea"),
            ]
        assert chat.model_id == "openai:b"
        assert [c.id for c in feed.chat.model_picker.choices] == ["openai:a", "openai:c"]
        assert "openai:c" in session.entries
        assert [c.id for c in landing.picker.choices] == ["openai:a", "openai:c"]
        assert session.plan_request("openai:c")[0] == "openai:c"

    async def test_a_save_reaches_the_open_sessions_on_the_same_project_file_only(
        self, sections, tmp_path, monkeypatch
    ):
        _live_model_sessions(monkeypatch)
        text = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n"
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        sessions = {}
        for name, directory in (("mine", tmp_path), ("same", tmp_path), ("other", elsewhere)):
            doc = LockedDoc()
            with set_curdoc(doc):
                sessions[name] = (doc, _app(directory, text))
        assert set(util_module._MODEL_SESSIONS) == {doc for doc, _ in sessions.values()}
        # The admin saves from a session of their own, outside the served ones here.
        view = _section(_app(tmp_path, text), "ai")
        view.open_model(None)
        view._model_id.value = "openai:c"
        assert view.save_model()
        await asyncio.sleep(0)

        def picked(name):
            chat = sessions[name][1]._agent_session.drawer.chat
            return [c.id for c in chat.model_picker.choices]

        assert picked("mine") == picked("same") == ["openai:a", "openai:b", "openai:c"]
        assert picked("other") == ["openai:a", "openai:b"]
        doc, _ = sessions["same"]
        doc.end()
        assert doc not in util_module._MODEL_SESSIONS

    def test_a_saved_model_limited_to_a_group_stays_out_of_other_peoples_pickers(
        self, sections, tmp_path, monkeypatch
    ):
        _live_model_sessions(monkeypatch)
        text = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n"
        from panel_flowdash.app import resolve_identity

        apps, docs = {}, {ME: Document(), "bo": Document()}
        for user, groups in ((ME, {"analysts"}), ("bo", set())):
            monkeypatch.setattr(
                "panel_flowdash.app.resolve_identity",
                lambda config, user=user, groups=groups: Identity(
                    user=user, groups=frozenset(groups)
                ),
            )
            apps[user] = _app(tmp_path, text)
            watch_models(docs[user], tmp_path / PROJECT_FILE, apps[user]._refresh_models)
        monkeypatch.setattr("panel_flowdash.app.resolve_identity", resolve_identity)
        view = _section(_app(tmp_path, text), "ai")
        view.open_model(None)
        view._model_id.value = "openai:c"
        view._groups.param.update(options=["analysts"], value=["analysts"])
        assert view.save_model()
        for user, offered in (
            (ME, ["openai:a", "openai:b", "openai:c"]),
            ("bo", ["openai:a", "openai:b"]),
        ):
            chat = apps[user]._agent_session.drawer.chat
            assert [c.id for c in chat.model_picker.choices] == offered
        assert apps["bo"]._agent_session.plan_request("openai:c")[0] is None

    def test_an_open_session_left_with_no_model_refuses_requests(
        self, sections, tmp_path, monkeypatch
    ):
        _live_model_sessions(monkeypatch)
        text = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n"
        app, doc = _app(tmp_path, text), Document()
        watch_models(doc, tmp_path / PROJECT_FILE, app._refresh_models)
        session = app._agent_session
        chat = session.drawer.chat
        chat.model_id = "openai:b"
        assert session.plan_request("openai:b")[0] == "openai:b"
        view = _section(app, "ai")
        for model_id in ("openai:a", "openai:b"):
            view.open_model(model_id)
            view._groups.param.update(options=["nobody"], value=["nobody"])
            assert view.save_model()
        assert chat.model_picker.choices == []
        assert session.plan_request("openai:b") == (
            None,
            {},
            "No model is offered to you any more.",
        )
        view.open_model("openai:a")
        view._groups.value = []
        assert view.save_model()
        assert [c.id for c in chat.model_picker.choices] == ["openai:a"]
        assert session.plan_request("openai:a")[0] == "openai:a"
        assert session.plan_request("openai:b")[0] is None

    def _edited_model_app(
        self, tmp_path, monkeypatch, models="    - id: openai:a\n    - id: openai:b\n", **params
    ):
        """Return an app on *models*, openai:a and openai:b, keyed by ``$FD_KEY_OLD``, and its watched doc."""
        _live_model_sessions(monkeypatch)
        monkeypatch.setenv("FLOWDASH_AI_ENV_VARS", "FD_KEY_OLD,FD_KEY_NEW")
        monkeypatch.setenv("FD_KEY_OLD", "sk-old")
        monkeypatch.setenv("FD_KEY_NEW", "sk-new")
        from pydantic_ai.models.function import FunctionModel

        async def stream(messages, info):
            yield "ok"

        def keyed_model(entry, ai):
            # Like the provider's model, made with the key the file names; no client package needed.
            model = FunctionModel(stream_function=stream, model_name=entry.id)
            model.api_key = resolve_secret(ai_module.provider_config(ai, "openai")["api_key"])
            return model

        monkeypatch.setattr(ai_module, "model_object", keyed_model)
        text = (
            f"ai:\n  models:\n{models}"
            "  providers:\n    openai:\n      api_key: '${FD_KEY_OLD}'\n"
        )
        app, doc = _app(tmp_path, text, **params), Document()
        watch_models(doc, tmp_path / PROJECT_FILE, app._refresh_models)
        monkeypatch.setattr(app, "_notify", lambda *_a, **_kw: None)
        return app, doc

    @staticmethod
    def _replace_key(app, variable):
        view = _section(app, "ai")
        view.open_key_dialog("openai")
        view._use_env.value = True
        view._env_name.value = variable
        assert view.save_key()

    async def test_an_edited_key_reaches_an_open_session_on_its_next_request(
        self, sections, tmp_path, monkeypatch
    ):
        pytest.importorskip("pydantic_ai")
        from pydantic_ai.models.function import FunctionModel

        from panel_flowdash.agent.assistant import create_agent

        built = []

        async def stream(messages, info):
            yield "ok"

        def factory(target, choice):
            built.append((choice.id, target.api_key))
            return create_agent(FunctionModel(stream_function=stream))

        app, _doc = self._edited_model_app(
            tmp_path, monkeypatch, agent_factory=factory, explore_agent_factory=factory
        )
        session = app._agent_session
        runner = session.runner
        session.drawer.chat.model_id = "openai:b"
        await runner.run("Hi")
        assert built[-1] == ("openai:b", "sk-old")
        self._replace_key(app, "FD_KEY_NEW")
        for each in session.runners:
            assert each.model.api_key == "sk-new"
        await runner.run("Again")
        assert built[-1] == ("openai:b", "sk-new")
        assert session.drawer.chat.model_id == "openai:b"
        await session.explore_runner.run("Explore")
        assert built[-1] == ("openai:a", "sk-new")
        # A save that leaves a model's key as it was keeps its agent.
        count = len(built)
        view = _section(app, "ai")
        view.open_model("openai:b")
        view._label.value = "Bee"
        assert view.save_model()
        await runner.run("Once more")
        assert len(built) == count

    def test_an_edited_key_reaches_a_runner_on_its_agent_s_own_model(
        self, sections, tmp_path, monkeypatch
    ):
        app, _doc = self._edited_model_app(tmp_path, monkeypatch)
        session = app._agent_session
        runner = session.explore_runner
        runner.model = None
        assert session.model_id(session.running_model("explore", runner.agent)) == "openai:a"
        self._replace_key(app, "FD_KEY_NEW")
        assert runner.model.api_key == "sk-new"

    def test_an_edited_label_shows_in_the_open_session_s_picker(
        self, sections, tmp_path, monkeypatch
    ):
        app, _doc = self._edited_model_app(tmp_path, monkeypatch)
        chat = app._agent_session.drawer.chat
        chat.model_id = "openai:b"
        view = _section(app, "ai")
        view.open_model("openai:b")
        view._label.value = "Bee"
        assert view.save_model()
        assert [(c.id, c.name) for c in chat.model_picker.choices] == [
            ("openai:a", "openai:a"),
            ("openai:b", "Bee"),
        ]
        assert chat.model_id == "openai:b"

    async def test_a_removed_model_is_still_refused_after_an_edit(
        self, sections, tmp_path, monkeypatch
    ):
        app, _doc = self._edited_model_app(tmp_path, monkeypatch)
        session = app._agent_session
        session.drawer.chat.model_id = "openai:b"
        view = _section(app, "ai")
        assert view.remove_model("openai:b")
        self._replace_key(app, "FD_KEY_NEW")
        assert [c.id for c in session.drawer.chat.model_picker.choices] == ["openai:a"]
        model_id, _kwargs, note = session.plan_request("openai:b")
        assert model_id is None and "no longer offered" in note
        assert session.runner.model.api_key == "sk-new"
        assert session.plan_request(session.runner.model)[0] == "openai:a"

    def test_refresh_refuses_the_last_withdrawn_model(self, sections, tmp_path, monkeypatch):
        app, _doc = self._edited_model_app(tmp_path, monkeypatch)
        session = app._agent_session
        assert session.plan_request("openai:a")[0] == "openai:a"
        (tmp_path / PROJECT_FILE).write_text("ai: {models: []}\n")
        app._refresh_models()
        assert session.plan_request("openai:a")[0] is None

    def test_a_fallback_no_longer_offered_runs_with_its_edited_key(
        self, sections, tmp_path, monkeypatch
    ):
        models = (
            "    - id: openai:a\n      monthly_limit: 5\n      fallback: openai:b\n"
            "    - id: openai:b\n"
        )
        app, _doc = self._edited_model_app(tmp_path, monkeypatch, models=models)
        session = app._agent_session
        view = _section(app, "ai")
        view.open_model("openai:b")
        view._groups.param.update(options=["nobody"], value=["nobody"])
        assert view.save_model()
        self._replace_key(app, "FD_KEY_NEW")
        ledger_for(tmp_path).add("openai:a", 5.0)
        model_id, kwargs, _note = session.plan_request("openai:a")
        assert model_id == "openai:b"
        assert kwargs["model"].api_key == "sk-new"

    def test_removing_a_model_drops_the_fallbacks_to_it(self, sections, tmp_path):
        text = "ai:\n  models:\n    - id: openai:a\n      fallback: openai:b\n    - id: openai:b\n"
        view = _section(_app(tmp_path, text), "ai")
        assert view.remove_model("openai:b")
        assert load_project(tmp_path / PROJECT_FILE).get("ai")["models"] == [{"id": "openai:a"}]


def _entries(*entries):
    return {entry.id: entry for entry in entries}


def _fallback_app(tmp_path, monkeypatch, text, settings=None):
    """Return an app on *text* whose models fn:main and fn:cheap record each run, signed in as ME.

    Returns the app, the main model, the names of the models that ran and a function returning
    the titles of the notices above the drawer's input.
    *settings*, when given, collects each run's model settings.
    """
    pytest.importorskip("pydantic_ai")
    from panel_agents import ModelChoice
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent.assistant import create_agent

    calls = []

    def model(name):
        async def stream(messages, info):
            calls.append(name)
            if settings is not None:
                settings.append(dict(info.model_settings or {}))
            yield "ok"

        return FunctionModel(stream_function=stream)

    main, cheap = model("main"), model("cheap")
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user=ME))
    app = _app(
        tmp_path,
        text,
        agent=create_agent(main),
        agent_models=[ModelChoice("fn:main", model=main), ModelChoice("fn:cheap", model=cheap)],
    )

    def notes():
        return [i["title"] for i in app._agent_session.drawer.notices.items]

    return app, main, calls, notes


class TestFallback:
    LUNA = ModelEntry("openai:luna", "Luna", monthly_limit=50, fallback="openai:mini")
    MINI = ModelEntry("openai:mini", "Mini", monthly_limit=10)

    def test_a_model_under_its_limit_is_used(self):
        assert select_model(_entries(self.LUNA, self.MINI), "openai:luna", lambda _m: 49.99) == (
            "openai:luna",
            None,
        )

    def test_a_model_at_its_limit_falls_back_and_says_so(self):
        spent = {"openai:luna": 50.0, "openai:mini": 1.0}.get
        model, note = select_model(_entries(self.LUNA, self.MINI), "openai:luna", spent)
        assert model == "openai:mini" and "Luna reached its monthly limit of $50.00" in note

    def test_with_every_fallback_over_its_limit_the_request_is_refused(self):
        spent = {"openai:luna": 50.0, "openai:mini": 10.0}.get
        model, note = select_model(_entries(self.LUNA, self.MINI), "openai:luna", spent)
        assert model is None and "fallback is over its limit" in note

    def test_a_fallback_that_is_no_longer_a_model_refuses(self):
        model, _note = select_model(_entries(self.LUNA), "openai:luna", lambda _m: 60.0)
        assert model is None

    def test_a_model_without_an_entry_has_no_limit(self):
        assert select_model({}, "openai:other", lambda _m: 1e9) == ("openai:other", None)

    async def test_a_request_over_the_limit_runs_on_the_fallback_and_counts_there(
        self, sections, tmp_path, monkeypatch
    ):
        seen: list = []
        text = (
            "ai:\n  models:\n    - id: fn:main\n      monthly_limit: 5\n      fallback: fn:cheap\n"
            "    - id: fn:cheap\n      settings: {temperature: 0.5}\n"
        )
        app, main, calls, notes = _fallback_app(tmp_path, monkeypatch, text, settings=seen)
        ledger = ledger_for(tmp_path)
        ledger.add("fn:main", 5.0)
        runner = app._agent_session.runner
        runner.model = main
        await runner.run("Hi")
        assert calls == ["cheap"] and seen[-1]["temperature"] == 0.5
        assert ledger.month("fn:cheap")[1] == 1 and ledger.month("fn:main")[1] == 1
        assert "reached its monthly limit" in notes()[0]


class TestPersonLimit:
    LUNA = ModelEntry("openai:luna", "Luna", person_limit=5, fallback="openai:mini")
    MINI = ModelEntry("openai:mini", "Mini", person_limit=1)

    def test_a_person_under_their_limit_uses_the_model(self):
        mine = {"openai:luna": 4.99}.get
        assert select_model(
            _entries(self.LUNA, self.MINI), "openai:luna", lambda _m: 0.0, lambda m: mine(m, 0.0)
        ) == ("openai:luna", None)

    def test_a_person_at_their_limit_falls_back_and_says_so(self):
        mine = {"openai:luna": 5.0}.get
        model, note = select_model(
            _entries(self.LUNA, self.MINI), "openai:luna", lambda _m: 0.0, lambda m: mine(m, 0.0)
        )
        assert model == "openai:mini"
        assert note == "Luna reached your monthly limit of $5.00, so this request uses Mini."

    def test_a_person_over_every_limit_is_refused(self):
        model, note = select_model(
            _entries(self.LUNA, self.MINI), "openai:luna", lambda _m: 0.0, lambda _m: 5.0
        )
        assert model is None and note.startswith("Luna reached your monthly limit of $5.00")

    def test_the_model_s_own_limit_is_named_first(self):
        luna = ModelEntry("openai:luna", "Luna", monthly_limit=50, person_limit=5)
        _model, note = select_model(_entries(luna), "openai:luna", lambda _m: 50.0, lambda _m: 5.0)
        assert note.startswith("Luna reached its monthly limit of $50.00")

    def test_the_ledger_counts_each_person_s_spend(self, tmp_path):
        ledger = UsageLedger(tmp_path / "usage.json")
        ledger.add("openai:luna", 1.5, user="ana")
        ledger.add("openai:luna", 2.0, user="ana")
        ledger.add("openai:luna", 0.25, user="bo")
        ledger.add("openai:luna", 1.0)
        assert ledger.month("openai:luna") == (4.75, 4)
        assert ledger.people_spent("openai:luna") == {"ana": 3.5, "bo": 0.25}
        assert ledger.person_spent("openai:luna", "ana") == 3.5
        assert ledger.person_spent("openai:luna", None) == 0.0
        assert UsageLedger(tmp_path / "usage.json").person_spent("openai:luna", "bo") == 0.25

    def test_the_file_checks_the_limit(self, sections, tmp_path):
        text = "ai:\n  models:\n    - id: openai:luna\n      person_limit: lots\n"
        with pytest.raises(ProjectError) as info:
            parse_project(text, tmp_path / PROJECT_FILE)
        (problem,) = info.value.problems
        assert problem.keys == ("models", 0, "person_limit")
        assert "`person_limit` is an amount" in problem.message

    def test_the_drawer_saves_and_shows_the_limit(self, sections, tmp_path):
        app = _app(tmp_path)
        view = _section(app, "ai")
        view.open_model(None)
        view._model_id.value = "openai:gpt-6"
        view._person_limit.value = "2.5"
        assert view.save_model()
        (model,) = load_project(tmp_path / PROJECT_FILE).get("ai")["models"]
        assert model == {"id": "openai:gpt-6", "person_limit": 2.5}
        ledger = view._ledger()
        ledger.add("openai:gpt-6", 3.0, user="ana")
        ledger.add("openai:gpt-6", 1.0, user="bo")
        view.open_model("openai:gpt-6")
        assert view._person_limit.value == "2.5"
        assert "most by ana ($3.00)" in view._spend.object
        assert "1 person at their limit" in view._spend.object
        view._person_limit.value = "-1"
        assert not view.save_model()
        assert "per-person limit" in view._drawer_alert.object

    async def test_a_person_over_their_limit_runs_on_the_fallback(
        self, sections, tmp_path, monkeypatch
    ):
        text = (
            "ai:\n  models:\n    - id: fn:main\n      person_limit: 2\n      fallback: fn:cheap\n"
            "    - id: fn:cheap\n"
        )
        app, main, calls, notes = _fallback_app(tmp_path, monkeypatch, text)
        ledger = ledger_for(tmp_path)
        ledger.add("fn:main", 2.0, user="someone-else")
        runner = app._agent_session.runner
        runner.model = main
        await runner.run("Hi")
        assert calls == ["main"] and not notes()
        ledger.add("fn:main", 2.0, user=ME)
        await runner.run("Again")
        assert calls == ["main", "cheap"] and "your monthly limit" in notes()[0]
        assert ME in ledger.people_spent("fn:cheap")


class TestPermissions:
    def test_a_group_is_added_with_the_button_beside_its_field(self, sections, tmp_path):
        form = _section(_app(tmp_path), "permissions")
        chosen = form._widgets["admin_groups"]
        (field,) = chosen._flowdash_parts
        button = next(
            obj
            for obj in chosen._flowdash_layout.select(pn.ui.IconButton)
            if "flowdash-names-add" in obj.css_classes
        )
        assert field.placeholder == "Add a group" and button.disabled
        field._process_events({"value_input": "  ops "})
        assert not button.disabled
        button.clicks += 1
        assert chosen.value == ["ops"] and field.value_input == "" and button.disabled
        field._process_events({"value_input": "ops"})
        field.param.trigger("enter_pressed")
        assert chosen.value == ["ops"]
        form.editable = False
        field._process_events({"value_input": "eng"})
        assert button.disabled

    def test_a_new_group_is_offered_to_everyone_without_being_given_to_anyone(
        self, sections, tmp_path
    ):
        form = _section(_app(tmp_path), "permissions")
        form.add_person("dana")
        assert form._add_group.disabled
        form._new_group._process_events({"value_input": " analysts "})
        assert not form._add_group.disabled
        form._add_group.clicks += 1
        assert form._new_group.value_input == "" and form._add_group.disabled
        row = next(row for row in form._people.object if row["id"] == "dana")
        assert "analysts" in row["groups"]["options"] and row["groups"]["value"] == []
        assert "people" not in form.changes()
        form._on_person_edit("dana", "groups", ["analysts"])
        assert form.changes()["people"] == {"dana": {"groups": ["analysts"]}}

    def test_saved_permissions_apply_to_new_sessions(self, sections, tmp_path, monkeypatch):
        store = MemoryAssetStore()
        app = _app(tmp_path, store=store)
        form = _section(app, "permissions")
        assert isinstance(form, PermissionsForm)
        form._widgets["default_allow"].value = False
        form._widgets["admin_groups"].value = ["ops"]
        form.add_person("bo")
        form.set_groups("bo", ["ops"])
        form.add_person("cy")
        form.set_assistant("cy", False)
        form.add_pattern("Sources/*")
        assert form.add_rule("run_command", "command=action:refresh")
        assert form.dirty
        assert app._admin_page.save("permissions")
        assert not form.dirty
        saved = load_project(tmp_path / PROJECT_FILE).get("permissions")
        assert saved == {
            "default_allow": False,
            "admin_groups": ["ops"],
            "people": {"bo": {"groups": ["ops"]}, "cy": {"assistant": False}},
            "sensitive_components": ["Sources/*"],
            "approval_rules": [{"tool": "run_command", "when": {"command": "action:refresh"}}],
        }
        # A new session of bo: admin through the file's group, and dashboards are private.
        monkeypatch.setattr(
            "panel_flowdash.app.resolve_identity",
            lambda config: Identity(user="bo", groups=frozenset(config.user_groups.get("bo", ()))),
        )
        bo = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=store,
            notifications=False,
            include_builtin_components=False,
            auth_config=AuthConfig(),
        )
        assert bo._default_allow() is False and bo._is_admin
        store.create_asset("ana", "Ana's")
        assert store.list_accessible(bo._identity, default_allow=bo._default_allow()) == []
        (rule,) = approval_rules(bo._permissions)
        assert rule.matches("run_command", {"command": "action:refresh"})
        assert not rule.matches("run_command", {"command": "action:save"})
        # cy gets no assistant, whatever model is configured.
        monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user="cy"))
        cy = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=store,
            notifications=False,
            include_builtin_components=False,
            auth_config=AuthConfig(),
            agent_model="test",
        )
        assert not cy._assistant_allowed() and cy._agent_session is None

    def test_settings_given_in_code_show_locked_and_win(self, sections, tmp_path):
        text = "permissions:\n  default_allow: true\n  admin_groups: [file-admins]\n"
        app = _app(
            tmp_path,
            text,
            auth_config=AuthConfig(default_allow=False),
            settings_sources={
                "auth_config": "__init__.py",
                "auth_config.default_allow": "__init__.py",
            },
        )
        assert app._default_allow() is False
        assert app._admin_groups() == frozenset({"file-admins"})
        form = _section(app, "permissions")
        assert form.locks == {"default_allow": "default_allow in __init__.py"}
        assert (
            form._widgets["default_allow"].value is False
            and form._widgets["default_allow"].disabled
        )

    def test_assistant_groups_limit_who_gets_the_assistant(self, sections, tmp_path, monkeypatch):
        text = "permissions:\n  assistant_groups: [analysts]\n"
        for groups, allowed in ((frozenset({"analysts"}), True), (frozenset(), False)):
            monkeypatch.setattr(
                "panel_flowdash.app.resolve_identity",
                lambda _c, groups=groups: Identity(user="ana", groups=groups),
            )
            assert _app(tmp_path, text)._assistant_allowed() is allowed

    def test_page_routes_follow_the_project_files_policy(self, sections, tmp_path, monkeypatch):
        path = tmp_path / PROJECT_FILE
        path.write_text("permissions:\n  admin_groups: [ops]\n")
        current = serve_module._project_auth_config(AuthConfig(), {}, path, tmp_path)
        assert current().admin_groups == frozenset({"ops"})
        locked = serve_module._project_auth_config(
            AuthConfig(admin_groups=frozenset({"code"})), {"admin_groups": "x"}, path, tmp_path
        )
        assert locked().admin_groups == frozenset({"code"})

    def test_a_read_only_form_ignores_changes_sent_from_the_browser(self, sections, tmp_path):
        text = (
            "permissions:\n"
            "  people:\n    bo:\n      groups: [ops]\n"
            "  sensitive_components: [Sources/*]\n"
            "  approval_rules:\n    - tool: run_sql\n"
        )
        app = _app(tmp_path, text)
        with using_app(app):
            form = PermissionsForm(load_project(tmp_path / PROJECT_FILE), editable=False)
        before = copy.deepcopy(form._extra)
        (rule,) = [row["id"] for row in form._rules.object if row["id"].startswith("file-")]

        form._people._handle_msg({"type": "action", "row": "bo", "action": "remove"})
        form._people._handle_msg({"type": "edit", "row": "bo", "key": "groups", "value": []})
        form._people._handle_msg({"type": "edit", "row": "bo", "key": "assistant", "value": False})
        form._sensitive._handle_msg({"type": "action", "row": "Sources/*", "action": "remove"})
        form._rules._handle_msg({"type": "edit", "row": rule, "key": "on", "value": False})
        form._rules._handle_msg({"type": "action", "row": rule, "action": "remove"})

        assert form._extra == before and not form.dirty

    def test_the_assistant_switch_ignores_the_browser_when_code_decides(self, sections, tmp_path):
        text = "permissions:\n  people:\n    bo:\n      groups: [ops]\n"
        form = _section(_app(tmp_path, text, agent_authorize=lambda identity: True), "permissions")

        form._people._handle_msg({"type": "edit", "row": "bo", "key": "assistant", "value": False})
        assert not form.dirty
        form._people._handle_msg({"type": "edit", "row": "bo", "key": "groups", "value": []})
        assert form.dirty

    def test_a_rule_without_a_tool_is_refused(self, sections, tmp_path):
        form = _section(_app(tmp_path), "permissions")
        assert not form.add_rule(" ", "")
        assert not form.add_rule("run_sql", "rows")
        assert form._agent_alert.visible and not form.dirty


class TestFailClosed:
    BROKEN = "permissions:\n  default_allow: false\n<<<<<<< HEAD\n  admin_groups: [ops]\n"

    @pytest.fixture(autouse=True)
    def fresh(self, monkeypatch):
        monkeypatch.setattr("panel_flowdash.permissions._LAST_GOOD", {})

    def test_missing_permissions_keep_last_good_or_fail_closed(self, sections, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("permissions:\n  default_allow: false\n")
        assert not project_permissions(path)["default_allow"]
        path.unlink()
        assert not project_permissions(path)["default_allow"]
        with pytest.raises(PermissionsUnavailable):
            project_permissions(path, strict=True)

    def test_schedules_recheck_workspace_membership(self, sections, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("users:\n  access: invited\n")
        app = FlowDashApp._without_session(
            {}, project=path, project_dir=tmp_path, store=MemoryAssetStore()
        )
        ctx = app._schedule_context(follow_settings=True)
        directory = app._user_directory(create=True)
        user = "ada@example.com"
        directory.add_member(user)
        directory.set_groups(user, ["editors"])
        assert ctx.workspace_groups(user) == {"editors"}
        directory.revoke(user)
        assert ctx.workspace_groups(user) is None

    def test_schedules_recognize_admins_outside_the_directory(
        self, sections, tmp_path, monkeypatch
    ):
        path = tmp_path / PROJECT_FILE
        path.write_text(
            "general: {admins: [auth:admin@example.com]}\nusers: {access: invited}\n"
            "permissions: {admin_groups: [ops], people: {alice: {groups: [ops]}}}\n"
        )
        monkeypatch.setenv("FLOWDASH_ADMINS", "bob")
        app = FlowDashApp._without_session(
            {}, project=path, project_dir=tmp_path, store=MemoryAssetStore()
        )
        ctx = app._schedule_context(follow_settings=True)
        assert ctx.workspace_groups("admin@example.com") == set()
        assert ctx.workspace_groups("bob") == set()
        assert ctx.workspace_groups("alice") == {"ops"}
        assert ctx.workspace_groups("guest@example.com") is None

    def test_local_schedules_allow_anonymous(self, sections, tmp_path):
        app = _app(
            tmp_path, auth_config=AuthConfig(user_groups={"anonymous": frozenset({"local"})})
        )
        with pn.config.set(oauth_provider=None, basic_auth=None):
            assert app._schedule_context().workspace_groups("anonymous") == {"local"}

    @pytest.mark.parametrize("provider", [None, "github"])
    def test_schedules_refuse_removed_logins(self, sections, tmp_path, provider):
        path = tmp_path / PROJECT_FILE
        path.write_text("users: {access: signed_in}\n")
        app = FlowDashApp._without_session(
            {}, project=path, project_dir=tmp_path, store=MemoryAssetStore()
        )
        directory = app._user_directory(create=True)
        email = "ada@example.com"
        directory.add_member(email)
        directory.see(email, provider="github", login="octo")
        directory.revoke(email)
        assert directory.remove(email)
        with pn.config.set(oauth_provider=provider):
            assert app._schedule_context().workspace_groups("octo") is None

    def test_permissions_apply_to_schedules_and_refresh(self, sections, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("permissions:\n  default_allow: false\n")
        app = FlowDashApp._without_session(
            {}, project=path, project_dir=tmp_path, store=MemoryAssetStore()
        )
        ctx = app._schedule_context(follow_settings=True)
        assert not ctx.allow_by_default()
        path.write_text("permissions:\n  default_allow: true\n")
        ctx.refresh()
        assert ctx.allow_by_default()
        path.unlink()
        with pytest.raises(PermissionsUnavailable):
            ctx.refresh()

    def test_named_basic_auth_watches_admin_group_changes(self, sections, tmp_path, monkeypatch):
        app = _app(tmp_path)
        app._identity = Identity(user="alice", oauth_user="alice")
        doc = LockedDoc()
        monkeypatch.setattr(pn.state, "add_periodic_callback", lambda *a, **kw: None)
        with pn.config.set(oauth_provider=None, basic_auth={"alice": "pw"}), set_curdoc(doc):
            app._watch_access()
            assert app._access_watched and app._document_guarded(doc)
            (tmp_path / PROJECT_FILE).write_text("permissions: {admin_groups: [ops]}\n")
            assert not app._refresh_groups()
            assert app._access_ended

    def test_refresh_groups_without_an_auth_config(self, sections, tmp_path):
        app = _app(tmp_path)
        app.auth_config = None
        assert app._refresh_groups()

    def test_default_allow_change_retires_session(self, sections, tmp_path, monkeypatch):
        app = _app(tmp_path, store=MemoryAssetStore())
        monkeypatch.setattr(app, "_retire_session", lambda: None)
        monkeypatch.setattr(
            app, "_fresh_auth_config", lambda: AuthConfig(default_allow=not app._default_allow())
        )
        assert not app._refresh_groups()

    def test_a_broken_file_after_a_good_read_keeps_the_permissions(self, sections, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("permissions:\n  default_allow: false\n")
        assert project_permissions(path) == {"default_allow": False}
        path.write_text(self.BROKEN)
        os.utime(path, ns=(1, 1))
        assert project_permissions(path) == {"default_allow": False}
        current = serve_module._project_auth_config(AuthConfig(), {}, path, tmp_path)
        assert current().default_allow is False

    def test_a_broken_file_at_startup_denies(self, sections, tmp_path, monkeypatch):
        path = tmp_path / PROJECT_FILE
        path.write_text(self.BROKEN)
        with pytest.raises(PermissionsUnavailable):
            project_permissions(path)
        current = serve_module._project_auth_config(AuthConfig(), {}, path, tmp_path)
        callback = make_authorize_callback({"Sec/page": _page()}, current)
        assert callback({}, "/Sec/page") is False
        monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user=ME))
        app = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            notifications=False,
            include_builtin_components=False,
            auth_config=AuthConfig(user_groups={ME: frozenset({"ops"})}),
            agent_model="test",
        )
        assert app._permissions_error and "cannot be read" in app._permissions_error
        assert not app._is_admin and app._agent_session is None

    def test_an_invalid_section_at_startup_denies_too(self, sections, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text("permissions:\n  default_allow: maybe\n")
        with pytest.raises(PermissionsUnavailable):
            project_permissions(path)


def _page():
    from panel_flowdash.registry import PanelAppMetadata, RegistryEntry

    return RegistryEntry(
        app_id="Sec/page",
        section="Sec",
        name="page",
        page_path="/Sec/page",
        module_name="Sec.page",
        metadata=PanelAppMetadata(page=True, component=False),
    )


async def test_taking_the_assistant_away_applies_to_an_open_session(
    sections, tmp_path, monkeypatch
):
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent.assistant import create_agent

    calls = []

    async def stream(messages, info):
        calls.append(1)
        yield "ok"

    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda _c: Identity(user="cy"))
    app = _app(tmp_path, agent=create_agent(FunctionModel(stream_function=stream)))
    runner = app._agent_session.runner
    await runner.run("Hi")
    assert calls == [1]
    notices = app._agent_session.drawer.notices
    path = tmp_path / PROJECT_FILE
    path.write_text(path.read_text() + "permissions:\n  people:\n    cy: {assistant: false}\n")
    os.utime(path, ns=(10**18, 10**18))
    assert await runner.run("Again") is None
    # Said above the drawer's input while it lasts, rather than in a snackbar.
    row = next(i for i in notices.items if i["id"] == "access")
    assert calls == [1] and "no longer have access" in row["title"]


async def test_a_caller_passed_model_does_not_skip_the_fallback(sections, tmp_path, monkeypatch):
    text = (
        "ai:\n  models:\n    - id: fn:main\n      monthly_limit: 1\n      fallback: fn:cheap\n"
        "    - id: fn:cheap\n"
    )
    app, main, calls, _notes = _fallback_app(tmp_path, monkeypatch, text)
    ledger_for(tmp_path).add("fn:main", 2.0)
    await app._agent_session.runner.run("Hi", model=main)
    assert calls == ["cheap"]


@pytest.mark.parametrize("amount", [-1.0, float("nan"), float("inf")])
def test_invalid_cost_does_not_change_file_usage(tmp_path, amount):
    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.add("a", 0.25)
    with pytest.raises(ValueError, match="finite and non-negative"):
        ledger.add("a", amount)
    assert ledger.month("a") == (0.25, 1)


async def test_budget_counts_failed_attempts(tmp_path):
    pytest.importorskip("pydantic_ai")
    from types import SimpleNamespace

    from panel_flowdash.agent.session import _Budget

    ledger = UsageLedger(tmp_path / "usage.json")
    budget = _Budget(ModelEntry("a", monthly_limit=1), ledger, "ada")
    attempt = SimpleNamespace(usage=SimpleNamespace(cost=0.25))
    response = SimpleNamespace(usage=SimpleNamespace(cost=0.75), failed_attempts=[attempt])
    await budget.after_model_request(None, request_context=None, response=response)
    assert ledger.person_spent("a", "ada") == 1


def test_unreadable_usage_denies_spend_and_preserves_data(tmp_path):
    path = tmp_path / "usage.json"
    path.write_text("{")
    ledger = UsageLedger(path)
    assert ledger.spent("a") == float("inf")
    assert ledger.person_spent("a", "me") == float("inf")
    ledger.add("a", 0.1)
    assert path.read_text() == "{"


async def test_budget_stops_next_model_request(sections, tmp_path, monkeypatch):
    pytest.importorskip("pydantic_ai")
    from panel_agents import ModelChoice
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from panel_flowdash.agent.assistant import create_agent

    calls = []

    async def stream(messages, info):
        calls.append(1)
        if len(calls) == 1:
            yield {0: DeltaToolCall(name="list_components", json_args="{}", tool_call_id="one")}
        else:
            yield "done"

    model = FunctionModel(stream_function=stream)
    app = _app(
        tmp_path,
        "ai:\n  models: [{id: 'fn:main', monthly_limit: 1}]\n",
        agent=create_agent(model),
        agent_models=[ModelChoice("fn:main", model=model)],
    )
    monkeypatch.setattr("panel_flowdash.model_node.response_cost", lambda response: 1.5)
    await app._agent_session.runner.run("List components", model=model)
    assert len(calls) == 1
    assert app._usage_ledger().spent("fn:main") == 1.5


@pytest.mark.parametrize("limits", ["", ", monthly_limit: 100", ", person_limit: 100"])
async def test_a_run_counts_each_provider_request_with_or_without_a_limit(
    sections, tmp_path, limits
):
    pytest.importorskip("pydantic_ai")
    from panel_agents import ModelChoice
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from panel_flowdash.agent.assistant import create_agent

    calls = []

    async def stream(messages, info):
        calls.append(1)
        if len(calls) < 3:
            name = f"c{len(calls)}"
            yield {0: DeltaToolCall(name="list_components", json_args="{}", tool_call_id=name)}
        else:
            yield "done"

    model = FunctionModel(stream_function=stream)
    app = _app(
        tmp_path,
        f"ai:\n  models: [{{id: 'fn:main'{limits}}}]\n",
        agent=create_agent(model),
        agent_models=[ModelChoice("fn:main", model=model)],
    )
    await app._agent_session.runner.run("List components", model=model)
    assert len(calls) == 3
    assert app._usage_ledger().month("fn:main")[1] == 3


@pytest.mark.parametrize("limits", ["", ", monthly_limit: 100"])
async def test_a_failed_attempt_counts_as_a_request_with_or_without_a_limit(
    sections, tmp_path, limits
):
    pytest.importorskip("pydantic_ai")
    from panel_agents import ModelChoice
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.models.fallback import FallbackModel
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent.assistant import create_agent

    async def fail(messages, info):
        raise ModelHTTPError(503, "fn:down")
        yield

    async def answer(messages, info):
        yield "done"

    model = FallbackModel(
        FunctionModel(stream_function=fail), FunctionModel(stream_function=answer)
    )
    app = _app(
        tmp_path,
        f"ai:\n  models: [{{id: 'fn:main'{limits}}}]\n",
        agent=create_agent(model),
        agent_models=[ModelChoice("fn:main", model=model)],
    )
    await app._agent_session.runner.run("Hello", model=model)
    assert app._usage_ledger().month("fn:main")[1] == 2


async def test_a_negative_attempt_cost_is_refused_before_it_is_counted(tmp_path):
    pytest.importorskip("pydantic_ai")
    from types import SimpleNamespace

    from panel_flowdash.agent.session import _Budget

    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.add("a", 0.5, user="ada")
    budget = _Budget(ModelEntry("a", monthly_limit=10), ledger, "ada")
    attempt = SimpleNamespace(usage=SimpleNamespace(cost=-0.25))
    response = SimpleNamespace(usage=SimpleNamespace(cost=1.0), failed_attempts=[attempt])
    with pytest.raises(ValueError, match="non-negative"):
        await budget.after_model_request(None, request_context=None, response=response)
    assert ledger.month("a") == (0.5, 1)


async def test_a_negative_usage_cost_is_refused_when_a_run_is_counted(tmp_path):
    pytest.importorskip("pydantic_ai")
    from types import SimpleNamespace

    from panel_flowdash.agent.session import AgentSession

    ledger = UsageLedger(tmp_path / "usage.json")
    session = SimpleNamespace(ledger=ledger, app=SimpleNamespace(_user_id="ada"))
    usage = [SimpleNamespace(cost_usd=1.0), SimpleNamespace(cost_usd=-0.25)]
    run = SimpleNamespace(usage=usage, requests=2, cost_usd=0.75)
    runner = SimpleNamespace(state=SimpleNamespace(runs={"r": run}))
    with pytest.raises(ValueError, match="non-negative"):
        await AgentSession.record_spend(session, "a", runner, "r")
    assert ledger.month("a") == (0.0, 0)


def _counted_reads(monkeypatch):
    reads = []
    read = UsageLedger._read
    monkeypatch.setattr(UsageLedger, "_read", lambda self: reads.append(1) or read(self))
    return reads


async def test_a_capped_request_reads_the_spend_once_per_decision(tmp_path, monkeypatch):
    pytest.importorskip("pydantic_ai")
    from types import SimpleNamespace

    from panel_flowdash.agent.ops import OperationError
    from panel_flowdash.agent.session import _Budget

    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.add("a", 0.5, user="ada")
    budget = _Budget(ModelEntry("a", monthly_limit=1, person_limit=1), ledger, "ada")
    reads = _counted_reads(monkeypatch)
    await budget.before_model_request(None, None)
    assert len(reads) == 1
    attempt = SimpleNamespace(usage=SimpleNamespace(cost=0.25))
    response = SimpleNamespace(usage=SimpleNamespace(cost=0.25), failed_attempts=[attempt])
    reads.clear()
    await budget.after_model_request(None, request_context=None, response=response)
    assert len(reads) == 1
    assert ledger.month("a") == (1.0, 3)
    with pytest.raises(OperationError, match="monthly limit"):
        await budget.before_model_request(None, None)


def test_a_fallback_chain_reads_the_spend_once(tmp_path, monkeypatch):
    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.add("openai:luna", 60.0, user="ada")
    entries = _entries(TestFallback.LUNA, TestFallback.MINI)
    reads = _counted_reads(monkeypatch)
    assert plan_model(entries, "openai:luna", ledger, "ada")[0] == "openai:mini"
    assert len(reads) == 1


def test_select_model_checks_each_model_once():
    asked = []
    spent = lambda model: asked.append(model) or 0.0
    entries = _entries(TestFallback.LUNA, TestFallback.MINI)
    assert select_model(entries, "openai:luna", spent) == ("openai:luna", None)
    assert asked == ["openai:luna"]


def test_a_reservation_reads_the_ledger_once(tmp_path, monkeypatch):
    ledger = UsageLedger(tmp_path / "usage.json")
    assert ledger.reserve_request("web", 1)
    reads = _counted_reads(monkeypatch)
    assert not ledger.reserve_request("web", 1)
    assert ledger.reserve_request("web", 2)
    assert len(reads) == 2
    assert ledger.month("web") == (0.0, 2)


def _add_spend(directory, times):
    ledger = UsageLedger(directory / ".flowdash" / "usage.json")
    for _ in range(times):
        ledger.add("openai:luna", 0.5)


def test_processes_sharing_the_ledger_lose_no_spend(tmp_path):
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_add_spend, args=(tmp_path, 25)) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert worker.exitcode == 0
    usd, requests = UsageLedger(tmp_path / ".flowdash" / "usage.json").month("openai:luna")
    assert requests == 100 and usd == pytest.approx(50.0)


class TestStoredSecretsWithSignIn:
    """With sign-in, a key is stored encrypted only with FLOWDASH_SECRET_KEY."""

    @pytest.fixture
    def signed_in(self, monkeypatch):
        monkeypatch.setattr("panel_flowdash.admin.kit.has_sign_in", lambda identity: True)

    def test_without_sign_in_the_keyring_or_key_file_may_store(self, monkeypatch):
        monkeypatch.delenv(KEY_ENV)
        assert storage_blocked() is None
        assert resolve_secret(encrypt_secret(SECRET)) == SECRET

    def test_with_sign_in_only_the_environment_key_may_store(self, monkeypatch):
        assert storage_blocked(signed_in=True) is None
        assert resolve_secret(encrypt_secret(SECRET, signed_in=True)) == SECRET
        monkeypatch.setenv(KEY_ENV, " ")
        assert storage_blocked(signed_in=True) == SIGN_IN_HINT
        monkeypatch.delenv(KEY_ENV)
        assert storage_blocked(signed_in=True) == SIGN_IN_HINT
        with pytest.raises(SecretError, match=KEY_ENV):
            encrypt_secret(SECRET, signed_in=True)

    def test_a_key_stored_with_the_key_file_still_reads_with_sign_in(self, monkeypatch, tmp_path):
        monkeypatch.delenv(KEY_ENV)
        stored = encrypt_secret(SECRET)
        assert (tmp_path / "keys" / "secret.key").exists()
        assert storage_blocked(signed_in=True) == SIGN_IN_HINT
        assert resolve_secret(stored) == SECRET

    def test_sign_in_is_oauth_or_users_not_one_shared_password(self):
        assert not has_sign_in(None)
        assert not has_sign_in(Identity(user=ME))
        alice = Identity(user="alice", oauth_user="alice")
        assert has_sign_in(alice)
        try:
            pn.config.basic_auth = "shared-password"
            assert not has_sign_in(alice)
            pn.config.basic_auth = {"alice": "pw"}
            assert has_sign_in(alice)
        finally:
            pn.config.basic_auth = None

    def test_the_dialog_offers_only_a_reference(self, sections, tmp_path, monkeypatch, signed_in):
        monkeypatch.delenv(KEY_ENV)
        app = _app(tmp_path, "ai:\n  models:\n    - id: openrouter:ibm/granite\n")
        view = _section(app, "ai")
        view.open_key_dialog("openrouter")
        assert not view._use_env.visible
        assert view._env_name.visible and not view._key.visible
        assert SIGN_IN_HINT in view._key_info.object
        # Even a forced switch cannot store the key without FLOWDASH_SECRET_KEY.
        view._use_env.value = False
        view._env_name.value = "OPENROUTER_API_KEY"
        assert view.save_key()
        stored = load_project(tmp_path / PROJECT_FILE).get("ai")["providers"]["openrouter"]
        assert stored["api_key"] == "${OPENROUTER_API_KEY}"

    def test_the_dialog_reads_the_apps_signed_in_identity(self, sections, tmp_path, monkeypatch):
        monkeypatch.delenv(KEY_ENV)
        app = _app(tmp_path, "ai:\n  models:\n    - id: openrouter:ibm/granite\n")
        (tmp_path / PROJECT_FILE).write_text(
            f"general:\n  admins: [{ME}, auth:alice]\nai:\n  models:\n    - id: openrouter:ibm/granite\n"
        )
        app._identity = Identity(user="alice", oauth_user="alice")
        view = _section(app, "ai")
        view.open_key_dialog("openrouter")
        assert SIGN_IN_HINT in view._key_info.object
        assert not view._use_env.visible

    def test_the_dialog_stores_with_the_environment_key(self, sections, tmp_path, signed_in):
        app = _app(tmp_path, "ai:\n  models:\n    - id: openrouter:ibm/granite\n")
        view = _section(app, "ai")
        view.open_key_dialog("openrouter")
        assert view._use_env.visible
        view._use_env.value = False
        view._key.value = SECRET
        assert view.save_key()
        stored = load_project(tmp_path / PROJECT_FILE).get("ai")["providers"]["openrouter"]
        assert resolve_secret(stored["api_key"]) == SECRET

    def test_a_key_stored_before_keeps_working_until_replaced(
        self, sections, tmp_path, monkeypatch, signed_in
    ):
        monkeypatch.delenv(KEY_ENV)
        stored = encrypt_secret(SECRET)
        app = _app(
            tmp_path,
            "ai:\n  models:\n    - id: openrouter:ibm/granite\n  providers:\n    openrouter:\n"
            f"      api_key: {{encrypted: {stored['encrypted']!r}, key_id: {stored['key_id']!r}}}\n",
        )
        assert describe_secret(stored).usable
        view = _section(app, "ai")
        view.open_key_dialog("openrouter")
        assert "keeps working until you save" in view._key_info.object
        # Closing the dialog leaves the stored key in the file.
        view.close_key_dialog()
        kept = load_project(tmp_path / PROJECT_FILE).get("ai")["providers"]["openrouter"]
        assert resolve_secret(kept["api_key"]) == SECRET


def test_last_used_older_than_a_day_shows_the_day_without_padding():
    import datetime as dt

    from panel_flowdash.value_text import ago

    now = dt.datetime(2026, 3, 1, tzinfo=dt.UTC)
    assert ago(dt.datetime(2026, 1, 5, tzinfo=dt.UTC), now, days=0, year=False) == "5 Jan"


def test_a_model_s_fingerprint_follows_its_key_without_holding_it(monkeypatch):
    entry = ModelEntry("openai:a", "A")
    ai = {"providers": {"openai": {"api_key": "${FD_KEY}"}}}
    monkeypatch.setenv("FLOWDASH_AI_ENV_VARS", "FD_KEY")
    monkeypatch.setenv("FD_KEY", "sk-first")
    first = ai_module.model_fingerprint(entry, ai)
    assert len(first) == 64
    assert ai_module.model_fingerprint(ModelEntry("openai:a", "Renamed"), ai) == first
    # Settings go into every request, so they don't make the model again.
    settings = ModelEntry("openai:a", settings={"temperature": 0.2})
    assert ai_module.model_fingerprint(settings, ai) == first
    coded = ModelEntry("openai:a", model=object())
    coded_first = ai_module.model_fingerprint(coded, ai)
    monkeypatch.setenv("FD_KEY", "sk-second")
    assert ai_module.model_fingerprint(entry, ai) != first
    # A model given in code ignores the provider's key.
    assert ai_module.model_fingerprint(coded, ai) == coded_first


async def test_an_emptied_field_is_read_as_empty_before_the_browser_commits_it(
    sections, tmp_path, monkeypatch
):
    app = _app(tmp_path, "ai:\n  models:\n    - id: openai:gpt-5\n")
    view = _section(app, "ai")

    # Variable field emptied before commit must not write or resolve the stale name.
    view.open_key_dialog("openai")
    view._env_name.value = "CUSTOM_OPENAI_KEY"
    view._env_name._process_events({"value_input": ""})
    assert "CUSTOM_OPENAI_KEY" not in view._key_info.object
    assert "OPENAI_API_KEY" in view._key_info.object
    with pytest.raises(SecretError):
        view._dialog_key()
    assert not view.save_key()
    assert "providers" not in view.ai()

    # _typed_key must return empty when emptied before commit.
    view._use_env.value = False
    view._key.value = SECRET
    view._key._process_events({"value_input": ""})
    assert view._typed_key() == ""

    # Server URL emptied before commit must pass None to test and not save the stale URL.
    seen_urls = []

    async def check(name, key, url):
        seen_urls.append(url)
        return ai_module.KeyCheck(True, "ok")

    monkeypatch.setattr("panel_flowdash.admin.ai.check_key", check)
    view.open_key_dialog("ollama")
    view._base_url.value = "http://localhost:11331"
    view._base_url._process_events({"value_input": ""})
    await view.test_typed()
    assert seen_urls == [None]
    assert not view.save_key()
    assert "ollama" not in view.ai().get("providers", {})

    # Model id emptied before commit must fail validation instead of using stale id.
    view._editing = None
    view._model_id.value = "openai:gpt-5"
    view._model_id._process_events({"value_input": ""})
    entry, problems = view._drawer_entry()
    assert entry is None and problems


@pytest.mark.parametrize(
    "case",
    [
        "wizard_variable",
        "wizard_key",
        "wizard_model",
        "wizard_label",
        "permissions_person",
        "permissions_group",
        "permissions_pattern",
        "permissions_tool",
        "permissions_when",
        "assets_owner",
        "form_names",
        "users_emails",
        "users_domains",
        "users_contact",
    ],
)
def test_sibling_admin_fields_read_empty_before_commit(sections, tmp_path, case):
    from panel_flowdash import users
    from panel_flowdash.admin.form import Group, Setting, SettingsForm
    from panel_flowdash.admin.users import AccessDialog, InviteDialog
    from panel_flowdash.admin.wizard import AIStep

    app = _app(tmp_path, "")
    project = load_project(tmp_path / PROJECT_FILE)

    def empty(widget, value):
        widget.value = value
        widget._process_events({"value_input": ""})

    if case == "wizard_variable":
        step = AIStep(project, app)
        empty(step._env, "CUSTOM_OPENAI_KEY")
        assert step._variable() == ""
    elif case == "wizard_key":
        step = AIStep(project, app)
        step._source.value = "stored"
        empty(step._key, SECRET)
        assert step._resolved_key() is None
    elif case == "wizard_model":
        step = AIStep(project, app)
        empty(step._model, "openai:gpt-5")
        assert not any(line.startswith("Model:") for line in step.summary())
    elif case == "wizard_label":
        step = AIStep(project, app)
        step._model.value = "openai:gpt-5"
        empty(step._label, "GPT 5")
        models = step.changes()["ai"]["models"]
        assert "label" not in models[0]
    elif case == "permissions_person":
        view = _section(app, "permissions")
        empty(view._new_person, "alice")
        view.add_person()
        assert "alice" not in view._extra["people"]
    elif case == "permissions_group":
        view = _section(app, "permissions")
        empty(view._new_group, "analysts")
        view.add_group()
        assert "analysts" not in view._added_groups
    elif case == "permissions_pattern":
        view = _section(app, "permissions")
        empty(view._new_pattern, "secret_*")
        view.add_pattern()
        assert "secret_*" not in view._extra["sensitive_components"]
    elif case == "permissions_tool":
        view = _section(app, "permissions")
        empty(view._new_tool, "run_command")
        assert not view.add_rule()
        assert view._extra["approval_rules"] == []
    elif case == "permissions_when":
        view = _section(app, "permissions")
        view._new_tool.value = "run_command"
        empty(view._new_when, "command=action:refresh")
        assert view.add_rule()
        assert view._extra["approval_rules"] == [{"tool": "run_command"}]
    elif case == "assets_owner":
        store = MemoryAssetStore()
        dash = store.create_asset("alice", "Board")
        app = _app(tmp_path, store=store)
        view = _section(app, "assets")
        view._pending = ("owner", [dash.asset_id])
        empty(view._owner_input, "bob")
        assert not view.confirm()
        assert store.get_owner(dash.asset_id) == "alice"
    elif case == "form_names":
        form = SettingsForm(
            project, "general", (Group("G", (Setting("items", "Items", "", kind="names"),)),)
        )
        add = form._widgets["items"]._flowdash_parts[0]
        empty(add, "alice")
        add.param.trigger("enter_pressed")
        assert form._widgets["items"].value == []
    elif case == "users_emails":
        dialog = InviteDialog(None, set(), [])
        empty(dialog.emails, "ada@example.com")
        assert dialog.addresses() == []
    elif case in ("users_domains", "users_contact"):
        saved = []

        class StubSection:
            def save_access(self, _settings, mode, domains, contact):
                saved.append((mode, domains, contact))
                return True

            def _close(self):
                pass

        settings = users.AccessSettings(
            mode=users.DOMAINS,
            domains=["example.com"],
            contact="ada@example.com",
            locked=frozenset(),
        )
        dialog = AccessDialog(StubSection(), settings)
        if case == "users_domains":
            empty(dialog.domains, "example.com")
            assert dialog.save()
            assert saved == [(users.DOMAINS, [], "ada@example.com")]
        else:
            empty(dialog.contact, "ada@example.com")
            assert dialog.save()
            assert saved == [(users.DOMAINS, ["example.com"], "")]


def test_last_seen_reads_a_naive_timestamp_as_utc():
    from panel_flowdash.admin.permissions import _seen

    naive = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)).replace(tzinfo=None).isoformat()
    assert _seen(naive) == "2 h ago"
