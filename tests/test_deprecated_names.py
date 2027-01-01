"""Deprecated names and paths keep working until 0.2.0, each warning once per process."""

import types
import warnings

import pytest

import panel_flowdash
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    DEFAULT_DB_NAME,
    LEGACY_DB_NAME,
    AssetModel,
    AssetStore,
    BaseAssetStore,
    MemoryAssetStore,
)
from panel_flowdash.command.serve import _resolve_store
from tests._helpers.stores import all_stores


def _deprecated(match):
    return pytest.warns(DeprecationWarning, match=match)


@pytest.mark.parametrize(
    ("new", "old"), [("AssetModel", "DashboardModel"), ("AssetStore", "DashboardStore")]
)
def test_the_seeders_can_import_the_old_names(new, old):
    with _deprecated(f"panel_flowdash.{old} is deprecated.*panel_flowdash.{new}"):
        cls = getattr(panel_flowdash, old)
    assert cls is getattr(panel_flowdash, new)


def test_the_model_gives_its_id_as_dashboard_id():
    model = AssetModel(asset_id="d", user_id="u", title="T")
    with _deprecated("AssetModel.dashboard_id"):
        assert model.dashboard_id == "d"


@all_stores
def test_the_seeders_can_save_and_delete_by_the_old_names(store):
    model = AssetModel(asset_id="fleet", user_id="u", title="Fleet")
    with _deprecated("save_dashboard.*save_asset"):
        store.save_dashboard(model)
    assert store.load_asset("u", model.asset_id).title == "Fleet"
    with _deprecated("delete_dashboard.*delete_asset"):
        assert store.delete_dashboard("u", model.asset_id)
    assert store.all_assets() == []


def test_overriding_save_dashboard_does_not_implement_save_asset():
    class OldStore(BaseAssetStore):
        def save_dashboard(self, dashboard):
            pass

    with pytest.raises(TypeError, match="save_asset"):
        OldStore()


def test_a_store_overriding_the_new_names_is_reached_through_the_old_ones():
    saved = []

    class New(MemoryAssetStore):
        def save_asset(self, dashboard):
            saved.append(dashboard.title)
            super().save_asset(dashboard)

    store = New()
    with _deprecated("deprecated"):
        store.save_dashboard(AssetModel(asset_id="d", user_id="u", title="Fleet"))
    assert saved == ["Fleet"]


def test_a_deprecated_name_warns_once_per_process_naming_its_removal_and_replacement():
    with _deprecated(
        r"panel_flowdash\.DashboardModel is deprecated and will be removed in "
        r"panel-flowdash 0\.2\.0; use panel_flowdash\.AssetModel instead\."
    ):
        panel_flowdash.DashboardModel  # noqa: B018
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert panel_flowdash.DashboardModel is AssetModel


def test_an_old_name_gives_the_current_value_of_its_replacement(monkeypatch):
    class PatchedStore(AssetStore):
        pass

    monkeypatch.setattr(panel_flowdash, "AssetStore", PatchedStore)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        assert panel_flowdash.DashboardStore is PatchedStore
    assert panel_flowdash.AssetStore is PatchedStore


class TestServe:
    def test_a_project_keeping_dashboards_db_warns_and_still_opens_it(self, tmp_path):
        (tmp_path / LEGACY_DB_NAME).write_bytes(b"")
        with pytest.warns(
            FutureWarning, match=r"dashboards\.db when a project has no assets\.db.*0\.2\.0"
        ):
            store, description = _resolve_store(types.SimpleNamespace(), tmp_path, None)
        assert isinstance(store, AssetStore) and LEGACY_DB_NAME in description

    def test_a_db_path_naming_dashboards_db_does_not_warn(self, tmp_path):
        legacy = tmp_path / LEGACY_DB_NAME
        legacy.write_bytes(b"")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _, description = _resolve_store(types.SimpleNamespace(), tmp_path, str(legacy))
        assert str(legacy) in description

    def test_a_project_with_assets_db_does_not_warn(self, tmp_path):
        (tmp_path / LEGACY_DB_NAME).write_bytes(b"")
        AssetStore(str(tmp_path / DEFAULT_DB_NAME))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _, description = _resolve_store(types.SimpleNamespace(), tmp_path, None)
        assert DEFAULT_DB_NAME in description


@pytest.mark.parametrize(
    "settings",
    [{"admin_hidden_sections": ["dashboards"]}, {"admin_section_redirects": {"dashboards": "/x"}}],
)
def test_the_old_admin_section_name_in_app_settings_warns(tmp_path, settings):
    with pytest.warns(FutureWarning, match=r"admin section name 'dashboards'.*0\.2\.0.*'assets'"):
        FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore(), **settings)


def test_the_current_admin_section_name_does_not_warn(tmp_path):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        FlowDashApp(
            project_dir=tmp_path, store=MemoryAssetStore(), admin_hidden_sections=["assets"]
        )
