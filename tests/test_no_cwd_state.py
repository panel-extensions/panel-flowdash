"""An app leaves no files in the working directory unless it is told to keep them there."""

import pathlib

import pytest

from panel_flowdash import ai, app as app_module
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.project import PROJECT_FILE, Project


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    """Run in an empty working directory, which the settings file resolves against."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    return tmp_path


def _use(app):
    app._first_visit()
    ledger = app._usage_ledger()
    ledger.see("ada", ["analysts"])
    ledger.add("openai:gpt-5", 0.5, user="ada")
    ledger.record("ada", "delete", asset="sales")
    ledger.set_preference("ada", "home", "browse")
    ledger.opened("sales")
    ledger.flush_opens()
    return ledger


def test_an_app_without_a_project_dir_leaves_the_working_directory_empty(cwd):
    ledger = _use(FlowDashApp(registry={}, store=MemoryAssetStore()))

    assert ledger.spent("openai:gpt-5") == 0.5
    assert ledger.preference("ada", "home") == "browse"
    assert list(cwd.iterdir()) == []


def test_reading_the_usage_of_a_project_with_none_yet_creates_nothing(cwd):
    app = FlowDashApp(
        registry={},
        store=MemoryAssetStore(),
        project_dir=str(cwd),
        project=Project(str(cwd / PROJECT_FILE)),
    )

    assert app._first_visit()
    ledger = app._usage_ledger()
    assert ledger.people() == {}
    assert ledger.spent("openai:gpt-5") == 0.0
    assert ledger.person_spent("openai:gpt-5", "ada") == 0.0
    assert ledger.preference("ada", "home") is None
    assert ledger.admin_log() == []
    assert list(cwd.iterdir()) == []


def test_a_project_dir_keeps_its_usage_in_its_flowdash_folder(cwd, tmp_path_factory):
    project_dir = tmp_path_factory.mktemp("project")

    _use(FlowDashApp(registry={}, store=MemoryAssetStore(), project_dir=str(project_dir)))

    assert (project_dir / ai.USAGE_FILE).is_file()
    assert list(cwd.iterdir()) == []
    ai._LEDGERS.clear()
    ledger = ai.ledger_for(project_dir)
    assert ledger.spent("openai:gpt-5") == 0.5
    assert "ada" in ledger.people()
