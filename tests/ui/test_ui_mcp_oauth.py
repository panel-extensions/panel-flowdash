"""Playwright UI tests for per-user OAuth 2.1 MCP controls and Kilo Pages preset in MCPSettings."""

from __future__ import annotations

import datetime as dt
import getpass
import json

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.admin import MCPSettings
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import Identity
from panel_flowdash.mcp import KILO_PAGES_READ_ONLY_TOOLS, MCP_CHECKS
from panel_flowdash.oauth import oauth_manager_for
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.secret_store import KEY_ENV, encrypt_secret, fernet_key

from .util import serve_component

pytest.importorskip("playwright")
pytest.importorskip("cryptography")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _seed_conn(
    manager, *, days_left: float = 25.0, status: str = "active", user_id: str = "alice"
) -> None:
    now = dt.datetime.now(dt.UTC)
    record = {
        "resource": "https://pages.acme.example/mcp",
        "scopes": ["pages:read", "pages:write", "offline_access"],
        "principal": "alice@acme.example",
        "display_name": "Alice Analyst",
        "authorized_at": (now - dt.timedelta(days=5)).isoformat(),
        "grant_expires_at": (now + dt.timedelta(days=days_left)).isoformat(),
        "status": status,
        "generation": 1,
        "metadata": {},
        "secret": encrypt_secret(json.dumps({"tokens": {"access_token": "at_test"}})),
    }
    manager.store.put("conn", "pages", user_id, record)


def test_admin_adds_kilo_pages_preset_with_configurable_origin(page, tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    MCP_CHECKS.clear()

    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store = MemoryAssetStore()

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=store,
            notifications=False,
            include_builtin_components=False,
        )

    routes = {
        "/": factory,
        "/admin": factory,
        "/admin/[^/]+": factory,
    }
    serve_component(page, routes, suffix="/admin/mcp")

    page.locator(".flowdash-mcp-add").click()
    drawer = page.locator(".flowdash-admin-mcp-drawer")
    expect(drawer).to_be_visible()

    drawer.get_by_label("Kilo Pages origin").fill("https://pages.acme.example")
    drawer.locator(".flowdash-mcp-preset-kilo").click()
    drawer.locator(".flowdash-mcp-save").click()

    def saved_pages():
        mcp = load_project(tmp_path / PROJECT_FILE).get("mcp") or {}
        return (mcp.get("servers") or {}).get("pages")

    wait_until(lambda: saved_pages() is not None, page)
    saved = saved_pages()
    assert saved["url"] == "https://pages.acme.example/mcp"
    assert saved["preset"] == "kilo_pages"
    assert saved["auth"]["type"] == "oauth"
    assert set(saved["auto_approve"]) == set(KILO_PAGES_READ_ONLY_TOOLS)

    card = page.locator(".flowdash-mcp-card-pages")
    expect(card).to_be_visible()
    expect(card).to_contain_text("OAuth")
    expect(card).to_contain_text("Not connected")
    expect(card.locator(".flowdash-mcp-oauth-connect")).to_be_visible()


def test_non_admin_per_user_oauth_status_warning_and_disconnect(page, tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    MCP_CHECKS.clear()

    (tmp_path / PROJECT_FILE).write_text(
        "general:\n  admins: [someone_else]\n"
        "mcp:\n"
        "  servers:\n"
        "    pages:\n"
        "      transport: http\n"
        "      preset: kilo_pages\n"
        "      url: https://pages.acme.example/mcp\n"
        "      description: Collaborative team pages\n"
        "      auth: oauth\n"
    )
    manager = oauth_manager_for(tmp_path)
    _seed_conn(manager, days_left=5.0)
    alice = Identity(user="alice", oauth_user="alice")

    def factory():
        return MCPSettings(
            load_project(tmp_path / PROJECT_FILE),
            editable=False,
            oauth_manager=manager,
            identity=alice,
        )

    serve_component(page, factory)
    card = page.locator(".flowdash-mcp-card-pages")
    expect(card).to_be_visible()
    expect(card).to_contain_text("Expiring soon")
    expect(card).to_contain_text("Connected as Alice Analyst (alice@acme.example)")
    expect(card).to_contain_text("expires in 5 days")
    expect(card.locator(".flowdash-mcp-oauth-reconnect")).to_be_visible()
    expect(card.locator(".flowdash-mcp-oauth-disconnect")).to_be_visible()
    # Non-admin does NOT see admin controls or internal URL.
    expect(card.locator(".flowdash-mcp-edit")).to_have_count(0)
    expect(card.locator(".flowdash-mcp-test")).to_have_count(0)
    assert "pages.acme.example/mcp" not in page.content()

    # Clicking Disconnect removes Alice's connection and shows Connect button.
    card.locator(".flowdash-mcp-oauth-disconnect").click()
    wait_until(lambda: manager.connection_info("pages", "alice") is None, page)
    expect(card).to_contain_text("Not connected")
    expect(card.locator(".flowdash-mcp-oauth-connect")).to_be_visible()
