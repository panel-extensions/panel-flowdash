"""UI tests for lineage: the "what breaks" list of the delete and rename dialogs."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.asset_store import REPORT_KIND, AssetModel

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note")
def note(config):
    return "note"


def _serve(page):
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.component_library import normalize_components

    store = MemoryAssetStore()

    def app():
        app = FlowDashApp(
            registry=normalize_components({"Test/note": note}), store=store, notifications=False
        )
        if not store.list_assets(app._user_id, kind=None):
            sales = store.create_asset(app._user_id, "Sales")
            sales.items = [AssetItem("orders", "Test/note", config={"source": "warehouse"})]
            store.save_asset(sales)
            store.save_asset(
                AssetModel(
                    "sales-report",
                    app._user_id,
                    "Quarterly <b>review</b>",
                    kind=REPORT_KIND,
                    source=sales.asset_id,
                )
            )
        return app

    serve_component(page, app)
    return store


def _action(page, title, action):
    page.get_by_role("button", name=f"More actions for {title}", exact=True).click()
    page.get_by_role("menuitem", name=action).last.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    return dialog


def test_deleting_a_dashboard_lists_what_was_made_from_it(page):
    store = _serve(page)

    dialog = _action(page, "Sales", "Delete")
    breaks = dialog.locator(".fd-what-breaks")
    expect(breaks).to_be_visible()
    expect(breaks).to_contain_text("Used by 1")
    expect(breaks.locator("li.use.report")).to_contain_text("Quarterly <b>review</b>")
    expect(breaks).to_contain_text("lose their link back to it")

    dialog.get_by_label("Type the name to confirm").fill("Sales")
    dialog.get_by_role("button", name="Delete dashboard").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    wait_until(lambda: [m.title for m in store._all_assets()] == ["Quarterly <b>review</b>"], page)


def test_renaming_says_what_follows_and_an_unused_asset_lists_nothing(page):
    _serve(page)

    dialog = _action(page, "Sales", "Rename")
    expect(dialog.locator(".fd-what-breaks")).to_contain_text("follow the new name")
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.get_by_role("dialog")).to_have_count(0)

    dialog = _action(page, "Quarterly <b>review</b>", "Delete")
    expect(dialog.get_by_text("Delete Quarterly <b>review</b>?")).to_be_visible()
    expect(dialog.locator(".fd-what-breaks")).to_have_count(0)
