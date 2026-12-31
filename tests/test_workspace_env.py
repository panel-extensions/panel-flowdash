"""Env settings are defaults: explicit settings win, and a workspace's project file reads only its allowlist."""

import pathlib

import pytest

from panel_flowdash import app as app_module, project as project_module
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.database import DATABASE_ENV, database_config
from panel_flowdash.project import (
    PROJECT_FILE,
    ProjectEnviron,
    expand_env,
    load_project,
    restrict_env,
    use_environ,
)
from panel_flowdash.users import USERS_DATABASE_ENV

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
