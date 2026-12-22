"""Import and update a saved web table from the source inspector."""

import pytest
from panel.tests.util import wait_until

expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import FlowDash
from panel_flowdash.ai import UsageLedger
from panel_flowdash.web_tables import COMPONENT, CONTEXT_KEY, WebTables
from panel_flowdash.web_tables.fetch import Fetcher
from tests._helpers.web_tables import CSV, DATA, PAGE, recorded

from .util import serve_component

pytestmark = pytest.mark.ui


def test_select_a_download_and_confirm_its_refresh(monkeypatch, page):
    monkeypatch.setattr(Fetcher, "fetch", recorded)
    web = WebTables(lambda: {"provider": "url"}, UsageLedger())
    editor = FlowDash(mode="wiring", notifications=False, context={CONTEXT_KEY: web})
    node = editor.add_component(COMPONENT, position=(0, 0))
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, editor)
    card = page.locator(f".react-flow__node[data-id='{node}']")
    expect(card).to_be_visible(timeout=15000)
    card.click()
    page.get_by_label("URL or search terms").fill(PAGE)
    page.get_by_role("button", name="Find tables").click()
    page.get_by_role("combobox", name="Table", exact=True).click()
    page.get_by_role("option", name="Station names").click()
    expect(page.get_by_text("Riverbank", exact=True)).to_be_visible()
    expect(page.get_by_text("1 row omitted", exact=False)).to_be_visible()
    page.get_by_role("button", name="Use table").click()
    source = editor._component_instances[node]
    wait_until(lambda: source.snapshot and source.snapshot["url"] == CSV, page)
    body = (DATA / "stations.csv").read_bytes() + b"Inlet,7\n"
    monkeypatch.setattr(Fetcher, "fetch", lambda self, url: (url, "csv", body))
    page.get_by_role("button", name="Refresh from the web").click()
    expect(page.get_by_text("Rows added: 1. Removed: 0.", exact=False)).to_be_visible()
    expect(page.get_by_text("Station names (7 rows", exact=False)).to_be_visible()
    assert len(source.table) == 6
    page.get_by_role("button", name="Replace snapshot").click()
    wait_until(lambda: len(source.table) == 7, page)
