"""Exercise the transfer controls without building an app or opening a browser."""

from unittest.mock import Mock, patch

import pytest

from panel_flowdash.admin import kit, transfer
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetItem, MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.project import Project
from panel_flowdash.project_archive import export_project
from panel_flowdash.sources import ConnectedSource

from .fake_sources import FakeRegistry


@pytest.fixture
def archive():
    store = MemoryAssetStore()
    model = store.create_asset("ana", "Sales")
    model.items = [AssetItem(instance_id="n", component_id="T/table", config={"source": "dev"})]
    store.save_asset(model)
    return export_project(None, store)


@pytest.fixture
def app(monkeypatch):
    app = Mock(
        spec=FlowDashApp,
        store=MemoryAssetStore(),
        source_registry=FakeRegistry(defined=[ConnectedSource("prod", "postgres")]),
    )
    app._identity = Identity(user="bo", system_user="bo")
    app._admin_by_token = False
    app._code_auth_config = AuthConfig()
    app._auth_code_fields.return_value = {}
    app._still_admin.return_value = True
    app.still_admin = app._still_admin
    monkeypatch.setattr(kit, "current_app", lambda: app)
    return app


@pytest.mark.parametrize(
    ("policy", "action", "expected"),
    [
        ("skip", "skip", {"Sales": ("cy", None)}),
        ("overwrite", "overwrite", {"Sales": ("cy", "prod")}),
        ("keep_both", "keep both", {"Sales": ("cy", None), "Sales (2)": ("bo", "prod")}),
    ],
)
def test_source_and_conflict_choices_replan_without_writing(
    app, archive, policy, action, expected
):
    existing = app.store.create_asset("cy", "Sales")
    view = transfer.ProjectTransfer(Project())
    assert view.load(archive)
    assert view.plan.counts() == {"missing": 1, "conflict": 1}
    assert not view.plan.changes

    view.set_source("dev", "prod")
    view.policy = policy
    assert view.plan.source_map == {"dev": "prod"}
    assert {row.kind: row.action for row in view.plan.rows} == {
        "source": "use as prod",
        "dashboard": action,
    }
    assert [m.asset_id for m in app.store.all_assets()] == [existing.asset_id]
    assert not app.store.get_asset(existing.asset_id).items
    assert view.apply() == (policy != "skip")
    assert {
        m.title: (m.user_id, m.items[0].config["source"] if m.items else None)
        for m in app.store.all_assets()
    } == expected


def test_removing_admin_rights_after_preview_blocks_import(app, archive):
    view = transfer.ProjectTransfer(Project())
    assert view.load(archive) and view.plan.changes
    app._still_admin.return_value = False
    assert not view.apply()
    assert not app.store.all_assets()
    FlowDashApp._build_downloader(app)
    with patch.object(app._downloader, "transfer") as download:
        assert not view.export()
        download.assert_not_called()
    assert "Only admins" in view._alert.object


@pytest.mark.parametrize(
    "admins, allowed", [(["local:ana"], False), (["local:ana", "local:bo"], True)]
)
def test_overwriting_access_must_keep_the_importing_admin(app, admins, allowed):
    store = MemoryAssetStore()
    store.create_asset("ana", "Sales")
    archive = export_project(Project(data={"general": {"admins": admins}}), store)
    project = Project(data={"general": {"admins": ["local:bo"]}})
    view = transfer.ProjectTransfer(project)
    assert view.load(archive)
    view.policy = "overwrite"
    view.include_access = True
    actions = {row.key: row.action for row in view.plan.changes}
    assert actions["access:general.admins"] == "overwrite"

    assert view.apply() is allowed
    assert project.raw("general")["admins"] == (admins if allowed else ["local:bo"])
    assert [asset.title for asset in app.store.all_assets()] == (["Sales"] if allowed else [])
    if not allowed:
        assert "take away your own admin access" in view._alert.object


def test_bad_replacement_upload_discards_the_previous_plan(app, archive):
    view = transfer.ProjectTransfer(Project())
    assert view.load(archive) and view.plan.changes
    assert not view.load(b"not a zip")
    assert view.plan is None
    assert not view.apply()
    assert not app.store.all_assets()
