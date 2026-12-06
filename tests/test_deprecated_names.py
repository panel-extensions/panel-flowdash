"""Deprecated names and paths keep working until 0.2.0, each warning once per process."""

import importlib
import types
import warnings

import pytest

import panel_flowdash
from panel_flowdash import asset_store, json_store, turns
from panel_flowdash._deprecated import RENAMED_CLASSES, RENAMED_METHODS
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.agent.starters import StarterContext
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    DEFAULT_DB_NAME,
    LEGACY_DB_NAME,
    AssetConflictError,
    AssetModel,
    AssetStore,
    BaseAssetStore,
    MemoryAssetStore,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.command.serve import _resolve_store
from panel_flowdash.editor import FlowDash
from panel_flowdash.history import artifact_id_for
from panel_flowdash.json_store import JSONFolderAssetStore


def _deprecated(match):
    return pytest.warns(DeprecationWarning, match=match)


@pytest.mark.parametrize(("new", "old"), sorted(RENAMED_CLASSES.items()))
def test_every_old_class_name_imports_from_the_package(new, old):
    with _deprecated(f"panel_flowdash.{old} is deprecated.*panel_flowdash.{new}"):
        cls = getattr(panel_flowdash, old)
    assert cls is getattr(panel_flowdash, new)


@pytest.mark.parametrize(("new", "old"), sorted(RENAMED_CLASSES.items()))
def test_every_old_class_name_imports_from_its_module(new, old):
    module = json_store if new.startswith("JSON") else turns if new == "AssetTurn" else asset_store
    with _deprecated(f"{old} is deprecated"):
        cls = getattr(module, old)
    assert cls is getattr(module, new)


def test_the_old_module_still_imports_with_its_old_and_unchanged_names():
    old = importlib.import_module("panel_flowdash.dashboard_store")
    with _deprecated("panel_flowdash.asset_store.AssetStore"):
        assert old.DashboardStore is AssetStore
    with _deprecated("panel_flowdash.asset_store.MODEL_VERSION"):
        assert old.MODEL_VERSION == asset_store.MODEL_VERSION
    with pytest.raises(AttributeError):
        old.Nothing  # noqa: B018


def test_from_imports_of_old_names_work():
    with _deprecated("deprecated"):
        from panel_flowdash import DashboardModel, MemoryDashboardStore
    with _deprecated("deprecated"):
        from panel_flowdash.dashboard_store import DashboardEdge, DashboardItem
    assert DashboardModel is AssetModel and MemoryDashboardStore is MemoryAssetStore
    assert DashboardItem is asset_store.AssetItem and DashboardEdge is asset_store.AssetEdge


def test_the_model_takes_and_gives_its_id_as_dashboard_id():
    with _deprecated("The dashboard_id argument"):
        model = AssetModel(dashboard_id="d", user_id="u", title="T")
    assert model.asset_id == "d"
    with _deprecated("AssetModel.dashboard_id"):
        assert model.dashboard_id == "d"
    with pytest.raises(TypeError):
        AssetModel(dashboard_id="d", asset_id="d", user_id="u", title="T")


def test_setting_the_model_id_as_dashboard_id_warns():
    model = AssetModel(asset_id="d", user_id="u", title="T")
    with _deprecated("AssetModel.dashboard_id"):
        model.dashboard_id = "e"
    assert model.asset_id == "e"


def test_the_conflict_and_starter_context_give_dashboard_id():
    with _deprecated("AssetConflictError.dashboard_id"):
        assert AssetConflictError("d", 1, 2).dashboard_id == "d"
    context = StarterContext(Identity(user="u"), "d", "T", "blank", None, ())
    with _deprecated("StarterContext.dashboard_id"):
        assert context.dashboard_id == "d"


@pytest.fixture(params=["memory", "sqlite", "json"])
def store(request, tmp_path):
    if request.param == "memory":
        return MemoryAssetStore()
    if request.param == "sqlite":
        return AssetStore(tmp_path / "assets.db")
    return JSONFolderAssetStore(tmp_path / "assets")


def test_every_old_store_method_still_works(store):
    with _deprecated("deprecated"):
        model = store.create_dashboard("u", "Fleet")
    with _deprecated("deprecated"):
        assert store.load_dashboard("u", dashboard_id=model.asset_id).title == "Fleet"
    model.title = "Saved"
    with _deprecated("deprecated"):
        store.save_dashboard(model)
    with _deprecated("deprecated"):
        assert [m.title for m in store.all_dashboards()] == ["Saved"]
    with _deprecated("deprecated"):
        assert [m.title for m in store.list_dashboards("u")] == ["Saved"]
    with _deprecated("deprecated"):
        assert [m.title for m in store._all_dashboards()] == ["Saved"]
    with _deprecated("deprecated"):
        assert store.rename_dashboard("u", model.asset_id, "Renamed")
    assert store.load_asset("u", model.asset_id).title == "Renamed"
    with _deprecated("deprecated"):
        assert store.delete_dashboard("u", model.asset_id)
    assert store.all_assets() == []


def test_every_renamed_method_has_its_old_name_on_the_base_class():
    for old, new in RENAMED_METHODS.items():
        assert getattr(BaseAssetStore, old).__name__ == old
        assert hasattr(BaseAssetStore, new)


def test_a_store_written_against_the_old_names_still_serves_the_app():
    with _deprecated("deprecated"):

        class OldStore(BaseAssetStore):
            def __init__(self):
                self.models = {}

            def save_dashboard(self, dashboard):
                self.models[dashboard.asset_id] = dashboard

            def _load_any(self, asset_id):
                return self.models.get(asset_id)

            def _all_dashboards(self):
                return list(self.models.values())

            def delete_dashboard(self, user_id, asset_id):
                return self.models.pop(asset_id, None) is not None

            def rename_dashboard(self, user_id, asset_id, new_title):
                self.models[asset_id].title = new_title
                return True

            def set_permission(self, asset_id, permission):
                return False

            def set_owner(self, asset_id, owner):
                return False

    store = OldStore()
    model = store.create_asset("u", "Fleet")
    assert store.models == {model.asset_id: model}
    assert [m.title for m in store.all_assets()] == ["Fleet"]
    assert store.rename_asset("u", model.asset_id, "Renamed")
    assert store.load_asset("u", model.asset_id).title == "Renamed"
    assert store.delete_asset("u", model.asset_id) and store.all_assets() == []


def test_an_old_override_calling_its_parent_does_not_recurse():
    with _deprecated("deprecated"):

        class Counting(MemoryAssetStore):
            saves = 0

            def save_dashboard(self, dashboard):
                type(self).saves += 1
                super().save_dashboard(dashboard)

    store = Counting()
    with _deprecated("deprecated"):
        model = store.create_asset("u", "Fleet")
    assert Counting.saves == 1 and store.load_asset("u", model.asset_id) is not None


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


_ID_KEYWORD_CALLS = {
    "load_asset": lambda store, i: store.load_asset("u", dashboard_id=i),
    "get_owner": lambda store, i: store.get_owner(dashboard_id=i),
    "guessable_id": lambda store, i: store.guessable_id(dashboard_id=i),
    "set_owner": lambda store, i: store.set_owner(dashboard_id=i, owner="v"),
    "set_permission": lambda store, i: store.set_permission(
        dashboard_id=i, permission=Permission()
    ),
    "append_history": lambda store, i: store.append_history(dashboard_id=i, record={"n": 1}),
    "load_history": lambda store, i: store.load_history(dashboard_id=i),
    "replace_history": lambda store, i: store.replace_history(dashboard_id=i, records=[]),
    "rewrite_history": lambda store, i: store.rewrite_history(dashboard_id=i, rewrite=list),
    "delete_history": lambda store, i: store.delete_history(dashboard_id=i),
    "rename_asset": lambda store, i: store.rename_asset("u", dashboard_id=i, new_title="R"),
    "delete_asset": lambda store, i: store.delete_asset("u", dashboard_id=i),
}


@pytest.mark.parametrize("method", sorted(_ID_KEYWORD_CALLS))
def test_every_store_method_taking_an_id_accepts_the_old_keyword(store, method):
    model = store.create_asset("u", "Fleet")
    with _deprecated(rf"dashboard_id argument of \w+\.{method} is deprecated.*asset_id"):
        result = _ID_KEYWORD_CALLS[method](store, model.asset_id)
    if method == "load_asset":
        assert result.title == "Fleet"
    elif method == "get_owner":
        assert result == "u"
    elif method in ("rename_asset", "delete_asset"):
        assert result is True


def test_the_json_store_loads_by_the_old_keyword(tmp_path):
    store = JSONFolderAssetStore(tmp_path)
    model = store.create_asset("u", "Fleet")
    with _deprecated("dashboard_id argument"):
        assert store.load(dashboard_id=model.asset_id).title == "Fleet"


def test_a_subclass_method_taking_an_id_accepts_the_old_keyword():
    class Custom(MemoryAssetStore):
        def get_owner(self, asset_id):
            return f"owner of {asset_id}"

    with _deprecated("dashboard_id argument"):
        assert Custom().get_owner(dashboard_id="d") == "owner of d"


def test_passing_both_the_old_and_new_keyword_is_refused():
    with pytest.raises(TypeError, match="Pass asset_id only"):
        MemoryAssetStore().get_owner(asset_id="d", dashboard_id="d")


def test_the_public_functions_taking_an_id_accept_the_old_keyword(tmp_path):
    with _deprecated("dashboard_id argument"):
        assert artifact_id_for(dashboard_id="d") == artifact_id_for("d")
    ledger = UsageLedger(tmp_path / "usage.json")
    with _deprecated("dashboard_id argument"):
        ledger.opened(dashboard_id="d")
    with _deprecated("dashboard_ids argument.*asset_ids"):
        ledger.forget_dashboards(dashboard_ids=["d"])
    assert "dashboard_id" in FlowDash.load._flowdash_keywords


def test_a_deprecated_name_warns_once_per_process_naming_its_removal_and_replacement():
    with _deprecated(
        r"panel_flowdash\.DashboardModel is deprecated and will be removed in "
        r"panel-flowdash 0\.2\.0; use panel_flowdash\.AssetModel instead\."
    ):
        panel_flowdash.DashboardModel  # noqa: B018
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert panel_flowdash.DashboardModel is AssetModel


def test_dashboard_ops_arrange_layout_warns_and_arranges_the_tiles(monkeypatch):
    ops = DashboardOps(FlowDash(components={}, include_builtin_components=False))
    calls = []
    monkeypatch.setattr(ops, "arrange_tiles", lambda: calls.append(1))
    with _deprecated(r"DashboardOps\.arrange_layout\(\).*DashboardOps\.arrange_tiles\(\)"):
        ops.arrange_layout()
    assert calls == [1]


def test_the_old_dashboard_tool_name_warns_and_selects_the_new_tool():
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.tools import dashboard_toolset

    with _deprecated("'arrange_layout' dashboard tool.*'arrange_tiles'"):
        assert set(dashboard_toolset(["arrange_layout", "arrange_tiles"]).tools) == {
            "arrange_tiles"
        }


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
