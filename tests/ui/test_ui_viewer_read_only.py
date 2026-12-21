"""UI tests that a viewer of a shared dashboard cannot reach edit mode from the browser."""

from urllib.parse import urlparse

import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, MemoryAssetStore
from panel_flowdash.auth import Permission, resolve_identity
from tests._helpers.ui.shell import _overflow, _serve_app

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _shared_with_viewer():
    """A dashboard of someone else's that the test's user may only view."""
    store = MemoryAssetStore()
    model = store.create_asset("someone-else", "Plant")
    model.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
    store.save_asset(model)
    store.set_permission(
        model.asset_id, Permission.from_spec(allow_users=[resolve_identity().user])
    )
    return store, model.asset_id


def test_viewer_stays_in_view_mode_when_history_moves_to_edit(page):
    store, dash = _shared_with_viewer()
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps)
    page.get_by_text("note tile").wait_for()
    expect(page.get_by_role("button", name="Edit")).to_have_count(0)

    # A history entry for edit mode on the same page, as a hand-edited URL or a
    # crafted link leaves; Forward then asks the server for edit mode.
    page.evaluate("history.pushState(null, '', location.pathname + '?edit=true')")
    page.go_back()
    page.go_forward()

    wait_until(lambda: "edit=true" not in urlparse(page.url).query, page, timeout=10000)
    assert not apps[0]._editor.editable
    expect(page.get_by_role("button", name="Done")).to_have_count(0)
    page.get_by_text("note tile").wait_for()


def test_viewer_menu_offers_no_download_import_or_clear(page):
    store, dash = _shared_with_viewer()
    _serve_app(page, store, f"/asset/{dash}")
    page.get_by_text("note tile").wait_for()

    _overflow(page).click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    for label in ("Download as file", "Download as YAML", "Import", "Clear canvas"):
        expect(menu.get_by_role("menuitem", name=label)).to_have_count(0)
