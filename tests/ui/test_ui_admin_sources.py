"""Playwright UI tests for connecting a data source at /admin/sources with a fake source kind."""

from __future__ import annotations

import datetime as dt
import getpass
import logging
import time

import pytest
from panel.io import document as panel_document
from panel.io.state import state
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore, freshness
from panel_flowdash.app import FlowDashApp
from panel_flowdash.freshness import record_refresh
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.secret_store import KEY_ENV, fernet_key, is_secret
from panel_flowdash.sources import ConnectedSource, SourceRequest

from ..fake_sources import PASSWORD, FakeRegistry
from .util import serve_component

pytest.importorskip("playwright")
pytest.importorskip("cryptography")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    return FakeRegistry(used=["Sales overview"])


def _serve(page, tmp_path, registry, suffix="/admin/data_sources", write_project=True):
    if write_project:
        (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store = MemoryAssetStore()

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=store,
            notifications=False,
            include_builtin_components=False,
            source_registry=registry,
        )

    serve_component(
        page, {"/": factory, "/admin": factory, "/admin/[^/]+": factory}, suffix=suffix
    )


def test_admin_tests_connects_edits_and_disconnects_a_source(page, tmp_path, registry, caplog):
    caplog.set_level(logging.DEBUG)
    _serve(page, tmp_path, registry)
    content = page.locator(".flowdash-admin-content")
    expect(content).to_contain_text("No sources are connected yet")

    page.locator(".flowdash-sources-connect").click()
    dialog = page.locator(".flowdash-sources-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Snowflake (needs the snowflake-connector-python package)")
    save = page.locator(".flowdash-sources-save button")
    dialog.get_by_label("Name").fill("sales")
    dialog.get_by_label("Host").fill("db.example.com")
    dialog.get_by_role("textbox", name="Password").fill("wrong-password")
    expect(save).to_be_disabled()

    expect(page.locator(".flowdash-sources-test button")).to_be_enabled()
    page.locator(".flowdash-sources-test").click()
    expect(dialog.locator(".flowdash-sources-result")).to_contain_text("The password is wrong.")
    expect(save).to_be_disabled()

    dialog.get_by_role("textbox", name="Password").fill(PASSWORD)
    page.locator(".flowdash-sources-test").click()
    expect(dialog.locator(".flowdash-sources-result")).to_contain_text(
        "Found 2 tables: orders, customers."
    )
    expect(save).to_be_enabled()
    save.click()
    expect(dialog).to_be_hidden()

    row = page.locator(".flowdash-admin-row-sales")
    expect(row).to_contain_text("warehouse://db.example.com")
    expect(row).to_contain_text("Connected")
    expect(row).to_contain_text("orders, customers")
    expect(row).to_contain_text(getpass.getuser())
    assert is_secret(registry.stored["sales"]["values"]["password"])
    assert PASSWORD not in page.content()
    assert PASSWORD not in caplog.text

    row.locator(".fd-table-button-edit").click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Host")).to_have_value("db.example.com")
    expect(dialog.get_by_role("textbox", name="Password")).to_have_value("")
    expect(dialog).to_contain_text("leave empty to keep it")
    dialog.get_by_label("Host").fill("db2.example.com")
    page.locator(".flowdash-sources-test").click()
    # The stored password only ever goes to the server it was entered for.
    expect(dialog.locator(".flowdash-sources-result")).to_contain_text(
        "Host changed: enter Password again."
    )
    dialog.get_by_role("textbox", name="Password").fill(PASSWORD)
    page.locator(".flowdash-sources-test").click()
    expect(dialog.locator(".flowdash-sources-result")).to_contain_text(
        "Connected to db2.example.com."
    )
    save.click()
    expect(row).to_contain_text("warehouse://db2.example.com")

    row.locator(".fd-table-button-disconnect").click()
    expect(page.locator(".flowdash-sources-used-by")).to_contain_text("Sales overview")
    page.locator(".flowdash-sources-remove").click()
    expect(content).to_contain_text("No sources are connected yet")
    wait_until(lambda: registry.disconnected == [("sales", getpass.getuser())], page)

    audit = (tmp_path / ".flowdash" / "audit.jsonl").read_text()
    for action in ("tested", "connected", "updated", "disconnected"):
        assert f'"action": "{action}"' in audit
    assert PASSWORD not in audit


def test_a_connection_result_shows_when_the_click_is_slow_to_flush(
    page, tmp_path, registry, monkeypatch
):
    # Bokeh handles the click in a locked callback on a worker thread. Holding
    # it between taking its held changes and releasing the hold lets the test
    # task's own changes join that hold, as happens on a loaded CI machine.
    # Only Panel releases before holoviz/panel#9282 (1.12.0rc0) let the change
    # join the hold, so on newer Panel this checks the flow, not the race.
    take = getattr(panel_document, "_take_held_events", None)
    if take is None or not hasattr(state, "_on_loop_thread"):
        pytest.skip("Panel no longer flushes held changes this way")

    def slow_take(doc, *args, **kwargs):
        events = take(doc, *args, **kwargs)
        if not state._on_loop_thread:
            time.sleep(0.3)
        return events

    monkeypatch.setattr(panel_document, "_take_held_events", slow_take)
    _serve(page, tmp_path, registry)
    page.locator(".flowdash-sources-connect").click()
    dialog = page.locator(".flowdash-sources-dialog")
    dialog.get_by_label("Name").fill("sales")
    dialog.get_by_label("Host").fill("db.example.com")
    result = dialog.locator(".flowdash-sources-result")
    # Enabled once the server has the name and host, which it is slow to confirm here.
    test = page.locator(".flowdash-sources-test button")

    dialog.get_by_role("textbox", name="Password").fill("wrong-password")
    expect(test).to_be_enabled()
    test.click()
    expect(result).to_have_text("The password is wrong.")

    dialog.get_by_role("textbox", name="Password").fill(PASSWORD)
    expect(test).to_be_enabled()
    test.click()
    expect(result).to_have_text("Connected to db.example.com. Found 2 tables: orders, customers.")
    expect(page.locator(".flowdash-sources-save button")).to_be_enabled()


def test_without_a_registry_there_is_no_sources_section(page, tmp_path):
    _serve(page, tmp_path, None, suffix="/admin/general")
    nav = page.locator(".flowdash-admin-nav")
    expect(nav).to_be_visible()
    expect(nav.get_by_role("button", name="Sources")).to_have_count(0)


class RefreshingRegistry(FakeRegistry):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.refreshed = []

    def refresh(self, name, person=None):
        self.refreshed.append((name, person))


def test_admin_sees_how_fresh_a_source_is_and_refreshes_it_now(page, tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    registry = RefreshingRegistry()
    registry.connect(SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}))
    freshness.clear_refreshes()
    record_refresh("sales", at=dt.datetime.now(dt.UTC) - dt.timedelta(days=2))
    try:
        (tmp_path / PROJECT_FILE).write_text(
            f"general:\n  admins: [{getpass.getuser()}]\n"
            "freshness:\n  sales:\n    stale_after: 6h\n"
        )
        _serve(page, tmp_path, registry, write_project=False)
        row = page.locator(".flowdash-admin-row-sales")
        expect(row).to_contain_text("2 days ago")
        expect(row).to_contain_text("Stale")
        row.locator(".fd-table-button-refresh").click()
        expect(row).to_contain_text("just now")
        expect(row).not_to_contain_text("Stale")
        wait_until(lambda: registry.refreshed == [("sales", getpass.getuser())], page)
        audit = (tmp_path / ".flowdash" / "audit.jsonl").read_text()
        assert '"action": "refreshed"' in audit
    finally:
        freshness.clear_refreshes()


def test_a_source_defined_in_code_is_listed_as_a_locked_row(page, tmp_path, registry):
    registry.defined = [
        ConnectedSource(
            "luad",
            "file",
            tables=("genes", "samples"),
            location="data/luad.parquet",
            defined_in="code",
        )
    ]
    _serve(page, tmp_path, registry)
    row = page.locator(".flowdash-admin-row-luad")
    expect(row).to_contain_text("data/luad.parquet")
    expect(row).to_contain_text("genes, samples")
    expect(row).to_contain_text("Defined in code")
    expect(row.locator(".fd-table-button-disconnect")).to_have_count(0)
    lock = row.locator(".fd-table-button-locked")
    expect(lock).to_be_disabled()
    lock.locator("xpath=..").hover()
    expect(page.get_by_role("tooltip")).to_contain_text(
        "luad is defined in code, so it is changed there and cannot be edited or disconnected here."
    )
    expect(row.locator(".fd-table-button-check")).to_be_enabled()

    header = page.get_by_role("columnheader", name="Added by")
    expect(header).to_be_visible()
    clipped = header.evaluate(
        "el => [...el.querySelectorAll('*')].concat([el])"
        ".some(e => e.scrollWidth > e.clientWidth + 1)"
    )
    assert not clipped
