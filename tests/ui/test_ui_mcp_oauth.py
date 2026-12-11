"""Playwright UI test for a user's own OAuth connection on the MCP integrations page."""

from __future__ import annotations

import datetime as dt
import json

import pytest
from panel.tests.util import wait_until

from panel_flowdash.admin import MCPSettings
from panel_flowdash.auth import Identity
from panel_flowdash.mcp import MCP_CHECKS
from panel_flowdash.oauth import oauth_manager_for
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.secret_store import KEY_ENV, encrypt_secret, fernet_key

from .util import serve_component

pytest.importorskip("playwright")
pytest.importorskip("cryptography")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_a_user_sees_their_connection_and_disconnects_it(page, tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    MCP_CHECKS.clear()
    (tmp_path / PROJECT_FILE).write_text(
        "general:\n  admins: [someone_else]\n"
        "mcp:\n  servers:\n    pages:\n      transport: http\n"
        "      url: https://pages.acme.example/mcp\n"
        "      description: Collaborative team pages\n"
        "      auth: oauth\n"
    )
    manager = oauth_manager_for(tmp_path)
    record = {
        "resource": "https://pages.acme.example/mcp",
        "scopes": ["pages:read"],
        "authorized_at": dt.datetime.now(dt.UTC).isoformat(),
        "status": "active",
        "metadata": {},
        "secret": encrypt_secret(json.dumps({"tokens": {"access_token": "at_test"}})),
    }
    manager.store.put("conn", "pages", "alice", record)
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
    expect(card).to_contain_text("Connected")
    expect(card.locator(".flowdash-mcp-oauth-connect")).to_have_count(0)
    # A user who isn't an admin gets no admin controls and never sees the server's URL.
    expect(card.locator(".flowdash-mcp-edit")).to_have_count(0)
    expect(card.locator(".flowdash-mcp-test")).to_have_count(0)
    assert "pages.acme.example/mcp" not in page.content()

    card.locator(".flowdash-mcp-oauth-disconnect").click()
    wait_until(lambda: manager.connection_info("pages", "alice") is None, page)
    expect(card).to_contain_text("Not connected")
    expect(card.locator(".flowdash-mcp-oauth-connect")).to_be_visible()
