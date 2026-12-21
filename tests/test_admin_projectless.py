"""Admin settings of an app served without a project directory."""

import getpass

import pytest

from panel_flowdash import ai, app as app_module
from panel_flowdash.admin import ADMIN_ROUTE
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE, Project
from panel_flowdash.ui.text import escape_markdown

ADMINS = AuthConfig(
    user_groups={getpass.getuser(): frozenset({"admins"})}, admin_groups=frozenset({"admins"})
)


def _app(**params):
    return FlowDashApp(registry={}, store=MemoryAssetStore(), auth_config=ADMINS, **params)


@pytest.fixture
def restart(monkeypatch):
    """Forget the projects the process has read, as a new server process would."""

    def restart():
        monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
        monkeypatch.setattr(ai, "_LEDGERS", {})

    return restart


def test_without_a_project_dir_settings_go_to_the_working_directory(settings_outside_the_repo):
    project = _app()._settings_project()

    assert project.path == str(settings_outside_the_repo.resolve() / PROJECT_FILE)
    assert project.context["project_dir"] == settings_outside_the_repo.resolve()
    assert not (settings_outside_the_repo / PROJECT_FILE).exists()


def test_saving_a_setting_writes_the_file_in_the_working_directory(settings_outside_the_repo):
    _app()._settings_project().set("general", {"tile_titles": False})

    text = (settings_outside_the_repo / PROJECT_FILE).read_text()
    assert "tile_titles: false" in text


def test_a_restart_keeps_the_settings_saved_without_a_project_dir(
    settings_outside_the_repo, restart
):
    _app()._settings_project().set("theme", {"title": "Saved title"})
    restart()

    app = _app()

    assert app._settings_project().get("theme")["title"] == "Saved title"
    assert app.title == "Saved title"


def test_sessions_without_a_project_dir_share_their_settings(settings_outside_the_repo):
    first, second = _app(), _app()
    first._settings_project().set("general", {"tile_titles": False})

    assert second._settings_project().get("general")["tile_titles"] is False


def test_a_restart_keeps_the_spend_and_admin_log_once_settings_are_saved(
    settings_outside_the_repo, restart
):
    app = _app()
    app._settings_project().set("general", {"tile_titles": False})
    app._usage_ledger().add("openai:gpt-5", 1.25, user="ada")
    app._usage_ledger().record("ada", "delete")
    restart()

    ledger = _app()._usage_ledger()

    assert ledger.spent("openai:gpt-5") == 1.25
    assert [entry["action"] for entry in ledger.admin_log()] == ["delete"]
    assert (settings_outside_the_repo / ai.USAGE_FILE).is_file()


def test_opening_an_app_without_a_project_dir_writes_nothing(settings_outside_the_repo):
    app = _app()
    app._first_visit()
    app._usage_ledger().see(getpass.getuser())

    assert list(settings_outside_the_repo.iterdir()) == []


def test_an_in_memory_project_keeps_settings_out_of_any_file(settings_outside_the_repo):
    project = _app(project=Project())._settings_project()
    project.set("general", {"tile_titles": False})

    assert project.path is None
    assert project.get("general")["tile_titles"] is False
    assert list(settings_outside_the_repo.iterdir()) == []


def test_the_admin_view_says_where_settings_are_saved(settings_outside_the_repo):
    page = _app()._admin_view(ADMIN_ROUTE)
    # Escaped as the note shows it as literal text: a Windows path's \ and : are Markdown.
    where = escape_markdown(str(settings_outside_the_repo.resolve() / PROJECT_FILE))

    notes = [
        obj.object
        for obj in page._nav.select()
        if "flowdash-admin-saved-in" in getattr(obj, "css_classes", ())
    ]
    assert notes and f"Saved in {where}." in notes[0]


def test_the_admin_view_says_an_in_memory_project_is_not_saved():
    page = _app(project=Project())._admin_view(ADMIN_ROUTE)

    notes = [
        obj.object
        for obj in page._nav.select()
        if "flowdash-admin-saved-in" in getattr(obj, "css_classes", ())
    ]
    assert notes and "Not saved to a file." in notes[0]
