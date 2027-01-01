"""What opening an app session builds and reads, and what it shares with the other apps of the process."""

import pytest

from panel_flowdash import ai, app as app_module
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import Identity
from panel_flowdash.project import PROJECT_FILE, ProjectError
from panel_flowdash.ui.shell import RAIL_PREFERENCE

MCP = """\
mcp:
  servers:
    github:
      transport: http
      url: https://example.com/mcp
      token: ${ALPHA_TOKEN}
"""


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})


def _app(project_dir, **params):
    return FlowDashApp(registry={}, store=MemoryAssetStore(), project_dir=project_dir, **params)


def test_apps_sharing_a_project_file_keep_their_own_secret_allowlist(fresh, sections, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(MCP)
    alpha = _app(tmp_path, mcp_secret_env_vars=["ALPHA_*"])
    beta = _app(tmp_path, mcp_secret_env_vars=["BETA_*"])

    assert beta._settings_project().context["mcp_secret_env_vars"] == ("BETA_*",)
    assert alpha._settings_project().context["mcp_secret_env_vars"] == ("ALPHA_*",)
    assert alpha._settings_project().get("mcp")["servers"]["github"]["token"] == "${ALPHA_TOKEN}"
    with pytest.raises(ProjectError):
        beta._settings_project().get("mcp")
    assert _app(tmp_path, mcp_secret_env_vars=["ALPHA_*"])._settings_project() is (
        alpha._settings_project()
    )


def test_opening_a_session_does_not_build_the_explore_feed(fresh, tmp_path):
    app = _app(tmp_path)

    assert app._editor._explore_feed is None
    assert not app._can_ask()
    feed = app._editor.explore_feed
    assert feed.page_actions["new_chat"] == app._ask_in_new_chat
    assert feed.snackbar is app._snackbar


def test_opening_a_session_reads_who_visited_once(fresh, tmp_path, monkeypatch):
    app = _app(tmp_path)
    ledger = app._usage_ledger()
    ledger.set_preference("ada", RAIL_PREFERENCE, False)
    monkeypatch.setattr(app, "_identity", Identity(user="ada"))
    reads = []
    people = ledger.people
    monkeypatch.setattr(ledger, "people", lambda: reads.append(1) or people())

    assert not app._first_visit()
    assert app._rail_choice() is False
    assert len(reads) == 1
