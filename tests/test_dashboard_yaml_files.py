"""Dashboard files in the YAML format: importing, dropping and downloading them."""

import asyncio

import yaml

from panel_flowdash import MemoryAssetStore
from panel_flowdash.editor import RESTRICTED_COMPONENT_ID, export_filename
from panel_flowdash.ui.launcher import parse_dashboard_file
from tests._helpers.import_restricted_components import _app, _editor, _loaded

YAML_FILE = "flowdash: 1\ntitle: From YAML\nnodes:\n  o: {component: T/open}\n"


async def test_export_filename_takes_the_format():
    assert export_filename("Plant A") == "Plant_A.json"
    assert export_filename("Plant A", "yaml") == "Plant_A.yaml"


async def test_dropping_a_yaml_file_loads_it():
    editor = _editor()
    editor.new_dashboard("mine")
    editor._on_files_dropped([{"name": "board.yml", "content": YAML_FILE}])
    # With a running loop the import is scheduled on it.
    for _ in range(50):
        if editor._tile_items:
            break
        await asyncio.sleep(0.01)
    assert [i["component_id"] for i in editor._tile_items] == ["T/open"]
    editor.dispose()


async def test_the_editor_downloads_yaml_with_restricted_stand_ins(restricted_store):
    editor, _ = _loaded(restricted_store)
    editor._download_format = "yaml"
    text = editor._download_callback().getvalue()
    assert editor._download_button.filename.endswith(".yaml")
    doc = yaml.safe_load(text)
    assert doc["nodes"]["r1"]["component"] == RESTRICTED_COMPONENT_ID
    assert {"from": "r1", "to": "o1.x"} in doc["edges"]
    assert "SELECT secret" not in text


async def test_the_launcher_reads_yaml_files():
    model = parse_dashboard_file(YAML_FILE, "alice")
    assert model.title == "From YAML" and [i.component_id for i in model.items] == ["T/open"]


async def test_the_launcher_downloads_yaml(restricted_store, monkeypatch):
    app = _app(restricted_store, monkeypatch)
    (model,) = restricted_store._all_assets()
    assert app._download_dashboard(model.asset_id, "yaml")
    assert app._downloader.filename.endswith(".yaml")
    text = app._downloader.callback().getvalue()
    assert yaml.safe_load(text)["nodes"]["r1"]["component"] == RESTRICTED_COMPONENT_ID
    assert "SELECT secret" not in text


async def test_the_launcher_imports_yaml_files(monkeypatch):
    empty = MemoryAssetStore()
    app = _app(empty, monkeypatch)
    model = app._import_dashboard_file("board.yaml", YAML_FILE)
    assert [i.component_id for i in empty._load_any(model.asset_id).items] == ["T/open"]
