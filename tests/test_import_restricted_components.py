"""Importing and downloading dashboards respects which components the user may use."""

import json

import pytest

from panel_flowdash import MemoryAssetStore
from panel_flowdash.editor import RESTRICTED_COMPONENT_ID
from tests._helpers.import_restricted_components import (
    SECRET,
    _app,
    _edges,
    _editor,
    _items,
    _loaded,
)

EVIL = {
    "title": "x",
    "items": [
        {"instance_id": "evil", "component_id": "T/restricted", "config": {"api_query": "DROP"}},
        {"instance_id": "o2", "component_id": "T/open"},
    ],
    "edges": [{"source": "evil", "source_port": "out", "target": "o2", "target_port": "x"}],
}


class TestImport:
    def test_new_restricted_items_and_their_edges_are_dropped(self):
        editor = _editor()
        editor.new_dashboard("mine")
        editor.import_dashboard(EVIL)
        model = editor.to_model()
        assert _items(model) == [("o2", "T/open", {})]
        assert model.edges == []

    def test_restricted_item_keeps_its_stored_config_and_wiring(self, restricted_store):
        editor, did = _loaded(restricted_store)
        editor.import_dashboard(
            {
                "items": [
                    {"instance_id": "r1", "component_id": "T/restricted", "config": {"a": 1}},
                    {"instance_id": "o1", "component_id": "T/open"},
                    {"instance_id": "o2", "component_id": "T/open"},
                ],
                "edges": [
                    {"source": "r1", "source_port": "out", "target": "o2", "target_port": "x"}
                ],
            }
        )
        editor.save()
        saved = restricted_store._load_any(did)
        assert _items(saved)[0] == ("r1", "T/restricted", SECRET)
        assert _edges(saved) == [("r1", "o1")]

    async def test_launcher_import_drops_restricted_items(self, monkeypatch):
        store = MemoryAssetStore()
        app = _app(store, monkeypatch)
        model = app._import_dashboard_file("evil.json", json.dumps(EVIL))
        assert _items(store._load_any(model.asset_id)) == [("o2", "T/open", {})]


class TestExport:
    def test_restricted_items_keep_only_their_id_and_position(self, restricted_store):
        editor, _ = _loaded(restricted_store)
        data = editor.export_dashboard()
        assert data["items"][0] == {
            "instance_id": "r1",
            "component_id": RESTRICTED_COMPONENT_ID,
            "x": 0,
            "y": 0,
            "config": {},
        }
        assert data["edges"] == []
        assert "secret" not in json.dumps(data)

    def test_users_with_access_export_everything(self, restricted_store):
        editor, _ = _loaded(restricted_store, allowed=True)
        data = editor.export_dashboard()
        assert data["items"][0]["config"] == SECRET
        assert len(data["edges"]) == 1

    @pytest.mark.parametrize("allowed", [False, True])
    def test_reimporting_a_redacted_export_restores_the_stored_item(
        self, restricted_store, allowed
    ):
        exported = _loaded(restricted_store)[0].export_dashboard()
        editor, did = _loaded(restricted_store, allowed)
        editor.import_dashboard(exported)
        editor.save()
        saved = restricted_store._load_any(did)
        assert _items(saved) == [("r1", "T/restricted", SECRET), ("o1", "T/open", {})]
        assert _edges(saved) == [("r1", "o1")]

    def test_redacted_export_into_another_dashboard_drops_the_item(self, restricted_store):
        exported = _loaded(restricted_store)[0].export_dashboard()
        editor = _editor(restricted_store, allowed=True)
        editor.new_dashboard("other")
        editor.import_dashboard(exported)
        assert _items(editor.to_model()) == [("o1", "T/open", {})]

    async def test_launcher_download_redacts_restricted_items(self, restricted_store, monkeypatch):
        app = _app(restricted_store, monkeypatch)
        (model,) = restricted_store._all_assets()
        assert app._download_dashboard(model.asset_id)
        data = json.loads(app._downloader.callback().getvalue())
        assert data["items"][0]["component_id"] == RESTRICTED_COMPONENT_ID
        assert "secret" not in json.dumps(data)
