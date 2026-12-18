"""Playwright UI tests for exporting and importing a project at /admin/transfer."""

from __future__ import annotations

import getpass
import io
import zipfile
from pathlib import Path

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import AssetItem
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.project_archive import export_project, read_archive

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui

ME = getpass.getuser()


def _dashboard(store, title, **config):
    model = store.create_asset("ana", title)
    model.items = [AssetItem(instance_id="n1", component_id="T/table", config=config)]
    store.save_asset(model)
    return model


def _serve(page, directory, store, text=""):
    directory.mkdir(exist_ok=True)
    (directory / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n" + text)

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=directory,
            store=store,
            notifications=False,
            include_builtin_components=False,
        )

    serve_component(
        page, {"/": factory, "/admin": factory, "/admin/[^/]+": factory}, suffix="/admin/transfer"
    )


def test_export_downloads_an_archive_without_secrets(page, tmp_path):
    store = MemoryAssetStore()
    _dashboard(store, "Fleet")
    _serve(
        page,
        tmp_path / "dev",
        store,
        "ai:\n  providers:\n    openrouter:\n"
        "      api_key: {encrypted: gAAAAsecretvalue, key_id: k1}\n",
    )
    content = page.locator(".flowdash-admin-content")
    expect(content).to_contain_text("Export and import")
    with page.expect_download() as info:
        page.locator(".flowdash-export-project button").click()
    download = info.value
    assert download.suggested_filename.endswith("-project.zip")
    data = Path(download.path()).read_bytes()
    archive = read_archive(data)
    assert [a["title"] for a in archive.manifest["assets"]] == ["Fleet"]
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert not any(b"gAAAAsecretvalue" in zf.read(n) for n in zf.namelist())


def test_import_shows_the_dry_run_then_imports(page, tmp_path):
    dev_store = MemoryAssetStore()
    _dashboard(dev_store, "Fleet", note="dev")
    _dashboard(dev_store, "Sales")
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / PROJECT_FILE).write_text("theme:\n  title: Dev Fleet\n")
    data = export_project(
        load_project(tmp_path / "dev" / PROJECT_FILE), dev_store, exported_by="<b>Analyst</b>"
    )

    store = MemoryAssetStore()
    _dashboard(store, "Fleet", note="prod")
    _serve(page, tmp_path / "prod", store)
    page.locator(".flowdash-import-archive input[type=file]").set_input_files(
        {"name": "dev-project.zip", "mimeType": "application/zip", "buffer": data}
    )
    table = page.locator(".flowdash-import-plan")
    expect(table).to_contain_text("Sales")
    expect(page.get_by_text("by <b>Analyst</b> on")).to_be_visible()
    expect(table).to_contain_text("Conflict")
    expect(table).to_contain_text("Added")
    expect(page.locator(".flowdash-admin-content")).to_contain_text("Nothing changes until")
    expect(page.locator(".flowdash-import-access")).to_contain_text("Include access settings")
    assert sorted(m.title for m in store.all_assets(None)) == ["Fleet"]

    page.locator(".flowdash-import-policy").get_by_text("Keep both").click()
    expect(table).to_contain_text("Keep both")
    apply = page.locator(".flowdash-import-apply button")
    expect(apply).to_contain_text("Import 3 items")
    apply.click()
    wait_until(
        lambda: sorted(m.title for m in store.all_assets(None)) == ["Fleet", "Fleet (2)", "Sales"],
        page,
    )
    wait_until(
        lambda: (
            load_project(tmp_path / "prod" / PROJECT_FILE).raw("theme") == {"title": "Dev Fleet"}
        ),
        page,
    )
    expect(table.get_by_role("row", name="Sales Dashboard Unchanged No change")).to_be_visible()
