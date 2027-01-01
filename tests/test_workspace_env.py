"""Env settings are defaults: explicit settings win, and a workspace's project file reads only its allowlist."""

import os
import pathlib

import pytest

from panel_flowdash import ai, app as app_module, auth, delivery, project as project_module
from panel_flowdash.agent.models import MODEL_ENV, MODELS_ENV, configured_models
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.database import DATABASE_ENV, database_config
from panel_flowdash.project import (
    PROJECT_FILE,
    Project,
    ProjectEnviron,
    environ_for,
    expand_env,
    load_project,
    restrict_env,
    use_environ,
)
from panel_flowdash.routing_store import project_store
from panel_flowdash.users import USERS_DATABASE_ENV, directory_url

SECRET = "s3cr3t-cookie-value"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PANEL_OAUTH_SECRET", SECRET)
    monkeypatch.setenv("SALES_DIR", "/data/sales")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shared")
    monkeypatch.delenv(USERS_DATABASE_ENV, raising=False)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(project_module, "_RESTRICTED", {})
    return monkeypatch


def _project_dir(root: pathlib.Path, name: str, text: str = "") -> pathlib.Path:
    directory = root / name
    directory.mkdir()
    (directory / PROJECT_FILE).write_text(text)
    return directory


def _app(directory, **params):
    return FlowDashApp(
        registry={},
        project_dir=directory,
        notifications=False,
        include_builtin_components=False,
        **params,
    )


class TestAllowlist:
    @pytest.mark.parametrize("reference", ["${PANEL_OAUTH_SECRET}", "${PANEL_OAUTH_SECRET:-x}"])
    def test_a_reference_outside_the_allowlist_names_the_variable_not_its_value(
        self, env, reference
    ):
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET") as info:
            expand_env(f"postgresql://u:{reference}@db/x", ProjectEnviron(["SALES_DIR"]))
        assert SECRET not in str(info.value)

    def test_allowed_names_resolve(self, env):
        environ = ProjectEnviron(["SALES_DIR", "MISSING"])
        assert expand_env("${SALES_DIR}/q1", environ) == "/data/sales/q1"
        assert expand_env("${MISSING:-none}", environ) == "none"
        assert dict(environ) == {"SALES_DIR": "/data/sales"}
        assert environ.get("PANEL_OAUTH_SECRET") is None

    def test_the_current_environment_applies_without_one_given(self, env):
        with use_environ(ProjectEnviron([])), pytest.raises(ValueError, match="SALES_DIR"):
            expand_env("${SALES_DIR}")
        assert expand_env("${SALES_DIR}") == "/data/sales"

    def test_a_workspace_project_file_cannot_read_the_servers_secrets(self, env, tmp_path):
        directory = _project_dir(
            tmp_path,
            "a",
            "database:\n  url: postgresql://flowdash:${PANEL_OAUTH_SECRET}@db/flowdash\n",
        )
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET") as info:
            _app(directory, env_allowlist=["SALES_DIR"])
        assert SECRET not in str(info.value)

    def test_a_workspace_reads_its_allowlist_and_the_shared_ai_key(self, env, tmp_path):
        env.setenv("SALES_DIR", str(tmp_path))
        directory = _project_dir(
            tmp_path, "a", "database:\n  url: sqlite:///${SALES_DIR}/flowdash.db\n"
        )
        FlowDashApp._without_session(
            {}, project_dir=directory, store=MemoryAssetStore(), env_allowlist=["SALES_DIR"]
        )
        project = load_project(directory / PROJECT_FILE)
        assert database_config(project=project).url == f"sqlite:///{tmp_path}/flowdash.db"
        assert expand_env("${OPENAI_API_KEY}", directory=directory) == "sk-shared"
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET"):
            expand_env("${PANEL_OAUTH_SECRET}", directory=directory)

    def test_a_single_project_reads_every_variable_as_before(self, env, tmp_path):
        directory = _project_dir(
            tmp_path, "a", "database:\n  url: sqlite:///${PANEL_OAUTH_SECRET}.db\n"
        )
        project = load_project(directory / PROJECT_FILE)
        assert database_config(project=project).url.endswith(f"{SECRET}.db")
        assert expand_env("${PANEL_OAUTH_SECRET}", directory=directory) == SECRET

    def test_lifting_the_restriction(self, env, tmp_path):
        restrict_env(tmp_path, [])
        with pytest.raises(ValueError):
            expand_env("${SALES_DIR}", directory=tmp_path)
        restrict_env(tmp_path, None)
        assert expand_env("${SALES_DIR}", directory=tmp_path) == "/data/sales"


class TestDatabase:
    def test_explicit_database_urls_win_over_the_environment(self, env, tmp_path):
        pytest.importorskip("sqlalchemy")
        operator = tmp_path / "operator.db"
        env.setenv(DATABASE_ENV, f"sqlite:///{operator}")
        apps = []
        for name in ("a", "b"):
            directory = _project_dir(tmp_path, name)
            app = _app(directory, database_url=f"sqlite:///{directory / 'flowdash.db'}")
            app._usage_ledger().add("openai:gpt-5", 0.5, user=name)
            apps.append((name, directory, app))
        for name, directory, app in apps:
            assert (directory / "flowdash.db").is_file()
            assert app._usage_ledger().people_spent("openai:gpt-5") == {name: 0.5}
        assert not operator.exists()

    def test_a_workspace_never_reads_the_operators_database(self, env, tmp_path):
        operator = f"sqlite:///{tmp_path / 'operator.db'}"
        env.setenv(DATABASE_ENV, operator)
        directory = _project_dir(tmp_path, "a")
        project = load_project(directory / PROJECT_FILE)
        assert database_config(project=project).url == operator
        restrict_env(directory, [])
        try:
            assert database_config(project=project) is None
        finally:
            restrict_env(directory, None)


OTHER = "other-workspace-secret"


@pytest.fixture
def others(env):
    for name in ("FLOWDASH_WEBHOOK_OTHER", "FLOWDASH_ENTRA_OTHER", "FLOWDASH_AI_OTHER"):
        env.setenv(name, OTHER)
    return env


class TestOutsideASession:
    """Schedules, the sign-in gate and project loading run without a session but as their app."""

    def _workspace(self, tmp_path, text=""):
        directory = _project_dir(tmp_path, "a", text)
        app = FlowDashApp._without_session(
            {}, project_dir=directory, store=MemoryAssetStore(), env_allowlist=[]
        )
        return directory, app

    @pytest.mark.parametrize(
        ("resolve", "reference"),
        [
            (lambda v: delivery._resolve(v, "WEBHOOK"), "${FLOWDASH_WEBHOOK_OTHER}"),
            (auth._resolve_graph_secret, "${FLOWDASH_ENTRA_OTHER}"),
            (ai.resolve_provider_key, "${FLOWDASH_AI_OTHER}"),
        ],
        ids=["delivery", "entra", "ai"],
    )
    def test_a_schedule_reads_only_its_workspaces_variables(
        self, others, tmp_path, resolve, reference
    ):
        _, app = self._workspace(tmp_path)
        assert resolve(reference) == OTHER
        with app._schedule_context().scope(), pytest.raises(Exception) as info:
            resolve(reference)
        assert reference[2:-1] in str(info.value)
        assert OTHER not in str(info.value)

    def test_each_scheduled_run_enters_the_apps_scope(self, env, tmp_path):
        import asyncio
        import dataclasses
        from types import SimpleNamespace

        from panel_flowdash.schedules import run_schedule

        _, app = self._workspace(tmp_path)
        seen = []

        class Assets:
            def _load_any(self, _asset_id):
                seen.append(environ_for())
                raise LookupError

        context = dataclasses.replace(app._schedule_context(), assets=Assets())
        schedule = SimpleNamespace(id="s", asset_id="x", channel="c")
        with pytest.raises(LookupError):
            asyncio.run(run_schedule(context, schedule))
        assert seen == [app._environ]

    def test_the_sign_in_gate_reads_only_its_workspaces_variables(self, env, tmp_path):
        directory = _project_dir(tmp_path, "a")
        FlowDashApp.build_routes(project_dir=directory, registry={}, env_allowlist=[])
        seen = []
        env.setattr(app_module, "trail_for", lambda *args, **kwargs: seen.append(environ_for()))
        gate, *_ = FlowDashApp._access_gate({"project_dir": directory}, directory)
        gate.audit_trail()
        assert isinstance(seen[0], ProjectEnviron)
        assert environ_for() is os.environ

    def test_build_routes_restricts_the_project_file(self, env, tmp_path):
        directory = _project_dir(tmp_path, "a")
        FlowDashApp.build_routes(project_dir=directory, registry={}, env_allowlist=["SALES_DIR"])
        assert expand_env("${SALES_DIR}", directory=directory) == "/data/sales"
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET"):
            expand_env("${PANEL_OAUTH_SECRET}", directory=directory)

    def test_the_project_file_is_read_restricted(self, env, tmp_path):
        directory = _project_dir(tmp_path, "a")
        seen = []
        load = FlowDashApp._load_project.__func__

        def recording(cls, *args):
            seen.append(environ_for())
            return load(cls, *args)

        env.setattr(FlowDashApp, "_load_project", classmethod(recording))
        FlowDashApp._without_session(
            {},
            project=PROJECT_FILE,
            project_dir=directory,
            store=MemoryAssetStore(),
            env_allowlist=[],
        )
        FlowDashApp.build_routes(
            project_dir=directory, registry={}, project=PROJECT_FILE, env_allowlist=[]
        )
        assert len(seen) == 2
        assert all(isinstance(environ, ProjectEnviron) for environ in seen)

    def test_an_app_without_a_project_directory_restricts_no_directory(self, env, tmp_path):
        app = FlowDashApp._without_session(
            {}, project=Project(), store=MemoryAssetStore(), env_allowlist=[]
        )
        assert project_module._RESTRICTED == {}
        with app._env_scope(), pytest.raises(ValueError, match="SALES_DIR"):
            expand_env("${SALES_DIR}")

    def test_a_session_reads_its_workspaces_variables(self, env, tmp_path):
        from bokeh.document import Document
        from panel.io.state import set_curdoc

        with set_curdoc(Document()):
            _app(None, project=Project(), store=MemoryAssetStore(), env_allowlist=[])
            with pytest.raises(ValueError, match="SALES_DIR"):
                expand_env("${SALES_DIR}")
        assert expand_env("${SALES_DIR}") == "/data/sales"


class TestStores:
    def test_a_store_path_reads_only_the_allowlist(self, env, tmp_path):
        directory = _project_dir(
            tmp_path,
            "a",
            "stores:\n  a: {type: json, path: '${PANEL_OAUTH_SECRET}'}\nstore_routing: [{default: a}]\n",
        )
        project = load_project(directory / PROJECT_FILE)
        restrict_env(directory, [])
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET") as info:
            project_store(project, project_dir=directory)
        assert SECRET not in str(info.value)

    def test_a_users_url_reads_only_the_allowlist(self, env, tmp_path):
        restrict_env(tmp_path, [])
        with pytest.raises(ValueError, match="PANEL_OAUTH_SECRET") as info:
            directory_url({"url": "sqlite:///${PANEL_OAUTH_SECRET}.db"}, project_dir=tmp_path)
        assert SECRET not in str(info.value)


def _configured(directory, **params):
    return FlowDashApp._without_session(
        {}, project_dir=directory, store=MemoryAssetStore(), **params
    )


class TestAgentModels:
    @pytest.fixture
    def models(self, env):
        env.setenv(MODEL_ENV, "openai:gpt-5")
        env.setenv(MODELS_ENV, "anthropic:claude")
        return env

    def test_models_given_in_code_win_over_the_environment(self, models, tmp_path):
        app = _configured(_project_dir(tmp_path, "a"), agent_models=["google:gemini"])
        choices, default = app._code_models()
        assert [c.id for c in choices] == ["google:gemini"]
        assert default == "google:gemini"
        assert configured_models([], None) == ([], None)

    def test_the_environment_is_the_default(self, models, tmp_path):
        choices, default = _configured(_project_dir(tmp_path, "a"))._code_models()
        assert [c.id for c in choices] == ["openai:gpt-5", "anthropic:claude"]
        assert default == "openai:gpt-5"

    def test_no_models_given_in_code_start_no_agent(self, models, tmp_path):
        app = _app(_project_dir(tmp_path, "a"), agent_models=[], store=MemoryAssetStore())
        assert app._build_agent_session() is None

    def test_a_workspace_reads_the_models_only_from_its_allowlist(self, models, tmp_path):
        app = _configured(_project_dir(tmp_path, "a"), env_allowlist=[])
        assert app._code_models() == ([], None)
        app = _configured(_project_dir(tmp_path, "b"), env_allowlist=[MODEL_ENV])
        assert [c.id for c in app._code_models()[0]] == ["openai:gpt-5"]


class TestOutsideSessions:
    """Requests a workspace answers outside any session read only its allowlist."""

    @pytest.fixture
    def installed(self, env):
        gates = {}
        env.setattr(
            app_module.user_directory,
            "install_gate",
            lambda gate, mount="", *, pages=None: gates.update(gate=gate, pages=pages),
        )
        return gates

    def test_the_page_rules_read_only_its_workspaces_variables(self, env, installed, tmp_path):
        import inspect

        seen = []

        def make(*args, **kwargs):
            def authorize(user_info, path):
                seen.append(environ_for())
                return True

            return authorize

        env.setattr(app_module, "make_authorize_callback", make)
        directory = _project_dir(tmp_path, "a")
        FlowDashApp.build_routes(project_dir=directory, registry={}, env_allowlist=[], mount="/a")
        pages = installed["pages"]
        # Panel passes the path only to a callback that takes it.
        assert list(inspect.signature(pages).parameters) == ["user_info", "path"]
        assert pages({"user": "u"}, "/a/x") is True
        assert isinstance(seen[0], ProjectEnviron)
        assert environ_for() is os.environ

    def test_an_in_memory_project_reads_only_its_workspaces_variables(
        self, env, installed, tmp_path
    ):
        project = Project(
            data={"users": {"url": f"sqlite:///{tmp_path}/${{PANEL_OAUTH_SECRET}}.db"}}
        )
        FlowDashApp.build_routes(registry={}, project=project, env_allowlist=[], mount="/mem")
        with pytest.raises(Exception, match="PANEL_OAUTH_SECRET") as info:
            installed["gate"].directory(create=True)
        assert SECRET not in str(info.value)
        assert not (tmp_path / f"{SECRET}.db").exists()

    def test_the_entra_prefetch_keeps_the_apps_variables(self, env):
        import asyncio

        tenant = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        config = auth.EntraGraphConfig(
            tenant_id=tenant, client_id="c", client_secret="${PANEL_OAUTH_SECRET}"
        )
        claims = {"oid": "ws5-environ-user", "tid": tenant, "uti": "ws5", "hasgroups": True}
        seen = []

        def token(*args, **kwargs):
            seen.append(environ_for())
            raise RuntimeError("no Graph here")

        env.setattr(auth, "_graph_access_token", token)
        environ = ProjectEnviron([])

        async def fetch():
            with use_environ(environ):
                return await auth._fetch_entra_groups_async(claims, config)

        assert asyncio.run(fetch()) == frozenset()
        assert seen == [environ]

    def test_the_oauth_routes_read_only_its_workspaces_variables(self, env, tmp_path):
        from panel_flowdash import oauth_routes

        directory = _project_dir(tmp_path, "a")
        FlowDashApp.build_routes(project_dir=directory, registry={}, env_allowlist=[], mount="/a")
        ctx = FlowDashApp.oauth_patterns(directory, mount="/a")[0][2]["oauth_ctx"]
        seen = []
        env.setattr(
            oauth_routes, "_request_identity", lambda handler, ctx: seen.append(environ_for())
        )
        oauth_routes._resolve_request_identity(None, ctx)
        assert isinstance(seen[0], ProjectEnviron)
        assert environ_for() is os.environ

        unrestricted = FlowDashApp.oauth_patterns(_project_dir(tmp_path, "b"))[0][2]["oauth_ctx"]
        oauth_routes._resolve_request_identity(None, unrestricted)
        assert seen[1] is os.environ
