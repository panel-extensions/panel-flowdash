"""Project and store options from the command line through to the affected assets."""

import sys
from types import SimpleNamespace

import pytest

from panel_flowdash.asset_store import CHAT_KIND, MemoryAssetStore
from panel_flowdash.command import main, serve
from panel_flowdash.database import DATABASE_ENV
from panel_flowdash.project import PROJECT_FILE, Project
from panel_flowdash.project_archive import export_project, read_archive
from panel_flowdash.routing_store import RoutingAssetStore


@pytest.fixture(autouse=True)
def local_project(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    # Opening a project puts its directory on sys.path.
    monkeypatch.setattr(sys, "path", list(sys.path))


def test_project_export_includes_chats_and_history_only_on_request(monkeypatch, tmp_path):
    store = MemoryAssetStore()
    chat = store.create_asset("ana", "Sales question", kind=CHAT_KIND)
    store.append_history(chat.asset_id, {"version": 1})
    monkeypatch.setattr(serve, "_load_project_init", lambda *_: SimpleNamespace(store=store))
    path = tmp_path / f"{tmp_path.name}-project.zip"
    main(["project", "export"])
    assert not read_archive(path).assets
    main(["project", "export", "--chats"])
    assert not read_archive(path).histories
    main(["project", "export", "--chats", "--history"])
    archive = read_archive(path)
    assert [asset.asset_id for asset in archive.assets] == [chat.asset_id]
    assert archive.histories == {chat.asset_id: [{"version": 1}]}


def test_import_only_assets_assigns_the_requested_owner(monkeypatch, tmp_path):
    source = MemoryAssetStore()
    model = source.create_asset("ana", "Sales")
    project = Project(data={"theme": {"title": "Dev"}})
    (tmp_path / "sales.zip").write_bytes(export_project(project, source))
    target = MemoryAssetStore()
    monkeypatch.setattr(serve, "_load_project_init", lambda *_: SimpleNamespace(store=target))
    main(["project", "import", "sales.zip", "--owner", "bo", "--no-settings"])
    assert target.get_asset(model.asset_id).user_id == "bo"
    assert not (tmp_path / PROJECT_FILE).exists()


@pytest.mark.parametrize("option", ["--source", "--env", "--secret"])
def test_import_reports_incomplete_mappings_even_in_a_dry_run(tmp_path, capsys, option):
    (tmp_path / "empty.zip").write_bytes(export_project(None, MemoryAssetStore()))
    with pytest.raises(SystemExit) as exc:
        main(["project", "import", "empty.zip", "--dry-run", option, "old="])
    assert exc.value.code == 1
    assert f"{option} takes OLD=NEW" in capsys.readouterr().err


def test_move_reports_an_unknown_store_and_leaves_the_asset_in_place(monkeypatch, capsys):
    origin, target = MemoryAssetStore(), MemoryAssetStore()
    router = RoutingAssetStore({"a": origin, "b": target}, [{"default": "a"}])
    monkeypatch.setattr(serve, "_load_project_init", lambda *_: SimpleNamespace(store=router))
    asset_id = origin.create_asset("ana", "Sales").asset_id
    with pytest.raises(SystemExit) as exc:
        main(["store", "move", asset_id, "unknown"])
    assert exc.value.code == 1
    assert "Unknown store 'unknown'" in capsys.readouterr().err
    assert origin.get_asset(asset_id).title == "Sales"
    main(["store", "move", asset_id, "b"])
    assert origin.get_asset(asset_id) is None
    assert target.get_asset(asset_id).title == "Sales"


def test_migrate_rejects_two_sources_before_opening_the_destination(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "store",
                "migrate",
                "--to",
                "sqlite:///out.db",
                "--db-path",
                "a.db",
                "--json-folder",
                "b",
            ]
        )
    assert exc.value.code == 1
    assert "either --db-path or --json-folder" in capsys.readouterr().err
    assert not (tmp_path / "out.db").exists()
