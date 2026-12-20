"""Tests for who gets admin rights from where, and for admin saves checked on the server."""

import getpass
import logging
import socket
from types import SimpleNamespace

import panel as pn
import pytest
from bokeh.document import Document
from bokeh.server.contexts import _RequestProxy
from bokeh.util.token import generate_jwt_token
from panel.io.state import set_curdoc, state

from panel_flowdash import project as project_module
from panel_flowdash.admin import ADMIN_ROUTE, AdminPage, access
from panel_flowdash.admin.access import (
    admin_entry,
    admin_name,
    admin_names,
    client_address,
    entry_matches,
    is_admin,
    is_loopback,
    namespaced_entry,
    session_is_local,
    shared_password_sign_in,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.ui.states import EmptyState

ME = getpass.getuser()
REMOTE = "203.0.113.5"


@pytest.fixture
def sections(monkeypatch):
    """Give each test its own copy of the section registry, with the built-in sections."""
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    return project_module._SECTIONS


@pytest.fixture
def token(monkeypatch):
    """Give the test a fresh admin token, as a server start does."""
    monkeypatch.delenv(access.TOKEN_ENV, raising=False)
    access.reset_admin_token()
    yield access.admin_token()
    access.reset_admin_token()


def _request(peer: str | None, headers=None, family=socket.AF_INET):
    context = SimpleNamespace(
        address=(peer, 50000) if peer else "/tmp/flowdash.sock",
        # Windows has no socket.AF_UNIX; any family but INET and INET6 has no IP.
        address_family=family if peer else getattr(socket, "AF_UNIX", -1),
    )
    return SimpleNamespace(
        arguments={},
        cookies={},
        headers=dict(headers or {}),
        connection=SimpleNamespace(context=context),
        protocol="http",
        host="127.0.0.1:5006",
        path="/",
        uri="/",
    )


def _doc(peer: str | None, headers=None, payload_headers=None):
    doc = Document()
    request = _request(peer, headers)
    if payload_headers is not None:
        # As Bokeh builds it for a session: headers from the session token's payload.
        request = _RequestProxy(request, arguments={}, cookies={}, headers=payload_headers)
    session_context = SimpleNamespace(id="session", request=request, server_context=None)
    doc._session_context = lambda: session_context
    return doc


def _app(tmp_path, text=None, doc=None, **params):
    if text is not None:
        (tmp_path / PROJECT_FILE).write_text(text)
    params.setdefault("auth_config", AuthConfig())
    params.setdefault("notifications", False)
    build = lambda: FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=params.pop("store", MemoryAssetStore()),
        include_builtin_components=False,
        **params,
    )
    if doc is None:
        return build()
    with set_curdoc(doc):
        return build()


def _signed_in(monkeypatch, name, groups=()):
    identity = Identity(user=name, oauth_user=name, groups=frozenset(groups))
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: identity)


class TestClientAddress:
    def test_the_socket_peer_is_the_client(self):
        assert client_address(_request("127.0.0.1")) == "127.0.0.1"
        assert client_address(_request(REMOTE)) == REMOTE
        assert client_address(_request("::1", family=socket.AF_INET6)) == "::1"

    def test_forwarding_headers_from_an_untrusted_peer_make_the_client_unknown(self):
        # A reverse proxy on the same machine must not make its visitors local.
        for header in ("X-Forwarded-For", "x-real-ip", "Forwarded"):
            assert client_address(_request("127.0.0.1", {header: REMOTE})) is None
        # Nor can a client name itself local.
        assert client_address(_request(REMOTE, {"X-Forwarded-For": "127.0.0.1"})) is None

    def test_a_trusted_proxy_forwards_the_client(self):
        proxy = ["127.0.0.1"]
        assert client_address(_request("127.0.0.1", {"X-Forwarded-For": REMOTE}), proxy) == REMOTE
        # The proxy appends the address it saw; what the client sent before it is ignored.
        spoofed = _request("127.0.0.1", {"X-Forwarded-For": f"127.0.0.1, {REMOTE}"})
        assert client_address(spoofed, proxy) == REMOTE
        local = _request("127.0.0.1", {"X-Forwarded-For": "127.0.0.1"})
        assert client_address(local, proxy) == "127.0.0.1"
        assert client_address(_request("127.0.0.1"), proxy) is None
        garbled = _request("127.0.0.1", {"X-Forwarded-For": "not-an-ip"})
        assert client_address(garbled, proxy) is None

    def test_forwarding_headers_of_any_proxy_count(self):
        for header in ("Via", "X-Forwarded-Host", "x-forwarded-proto", "CF-Connecting-IP"):
            assert client_address(_request("127.0.0.1", {header: "x"})) is None
            assert client_address(_request("127.0.0.1", {header: "x"}), ["::2"]) is None
        assert client_address(_request("127.0.0.1", {"True-Client-Ip": REMOTE})) is None

    def test_headers_come_from_the_request_not_the_session_token(self):
        # The token's payload is written by the client unless sessions are signed.
        forged = _RequestProxy(
            _request("127.0.0.1", {"X-Forwarded-For": REMOTE}), headers={}, cookies={}
        )
        assert client_address(forged) is None
        trusted = _RequestProxy(
            _request("127.0.0.1", {"X-Forwarded-For": REMOTE}),
            headers={"X-Forwarded-For": "127.0.0.1"},
            cookies={},
        )
        assert client_address(trusted, ["127.0.0.1"]) == REMOTE
        direct = _RequestProxy(_request("127.0.0.1"), headers={"Via": "x"}, cookies={})
        assert client_address(direct) == "127.0.0.1"

    def test_a_unix_socket_or_a_request_without_a_socket_has_no_client(self):
        assert client_address(_request(None)) is None
        assert client_address(SimpleNamespace(headers={})) is None

    def test_loopback_addresses(self):
        for address in ("127.0.0.1", "127.8.0.1", "::1", "::ffff:127.0.0.1"):
            assert is_loopback(address)
        for address in (REMOTE, "10.0.0.1", "0.0.0.0", "", None, "localhost"):
            assert not is_loopback(address)

    def test_a_session_is_local_by_its_client(self):
        assert session_is_local(None)
        assert session_is_local(Document())
        assert session_is_local(_doc("127.0.0.1"))
        assert not session_is_local(_doc(REMOTE))
        assert not session_is_local(_doc("127.0.0.1", {"X-Forwarded-For": REMOTE}))
        assert session_is_local(_doc("127.0.0.1", {"X-Forwarded-For": "::1"}), ["127.0.0.1"])


class TestWithoutSignInAdminIsLocal:
    def test_a_session_from_another_machine_is_not_admin_even_after_the_claim(
        self, tmp_path, sections, token
    ):
        local = _app(tmp_path, doc=_doc("127.0.0.1"))
        local._token_exchange.token = token
        assert local._is_admin and local._still_admin()
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {"admins": [f"local:{ME}"]}

        # Every visitor without sign-in is the server's account, so only where they are counts.
        remote = _app(tmp_path, doc=_doc(REMOTE))
        assert remote._identity.user == ME
        assert not remote._is_admin and not remote._still_admin()
        assert "admin" not in [item["key"] for item in remote._shell.rail_items()]
        view = remote._admin_view(f"{ADMIN_ROUTE}/general")
        assert isinstance(view, EmptyState) and "server's machine" in view.title
        assert not isinstance(remote._admin_view(f"{ADMIN_ROUTE}/setup"), AdminPage)

    def test_the_link_from_another_machine_is_refused_and_stays_unused(
        self, tmp_path, sections, token
    ):
        remote = _app(tmp_path, doc=_doc(REMOTE))
        remote._token_exchange.token = token
        assert not remote._is_admin
        assert not (tmp_path / PROJECT_FILE).exists()
        assert access.check_token(token)

        local = _app(tmp_path, doc=_doc("::1"))
        local._token_exchange.token = token
        assert local._is_admin

    def test_a_proxied_session_is_not_local_unless_the_proxy_is_trusted(self, tmp_path, sections):
        text = f"general:\n  admins: [local:{ME}]\n"
        proxied = _doc("127.0.0.1", {"X-Forwarded-For": "127.0.0.1"})
        assert not _app(tmp_path, text, doc=proxied)._is_admin
        assert _app(tmp_path, text, doc=proxied, trusted_proxies=["127.0.0.1"])._is_admin
        outside = _doc("127.0.0.1", {"X-Forwarded-For": REMOTE})
        assert not _app(tmp_path, text, doc=outside, trusted_proxies=["127.0.0.1"])._is_admin

    def test_admin_groups_without_sign_in_are_local_too(self, tmp_path, sections):
        config = AuthConfig(
            user_groups={ME: frozenset({"admins"})}, admin_groups=frozenset({"admins"})
        )
        assert _app(tmp_path, doc=_doc("127.0.0.1"), auth_config=config)._is_admin
        remote = _app(tmp_path, doc=_doc(REMOTE), auth_config=config)
        assert not remote._is_admin
        # Nor do the admin groups give it rights over other people's dashboards.
        theirs = remote.store.create_asset("ana", "Theirs")
        assert not remote._can_administer_dashboard(theirs.asset_id)
        assert not remote._can_edit_dashboard(theirs.asset_id)
        mine = remote.store.create_asset(ME, "Mine")
        assert remote._can_administer_dashboard(mine.asset_id)

    def test_a_forged_session_token_does_not_make_a_proxied_session_local(
        self, tmp_path, sections
    ):
        text = f"general:\n  admins: [local:{ME}]\n"
        forged = _doc("127.0.0.1", {"X-Forwarded-For": REMOTE}, payload_headers={})
        assert not _app(tmp_path, text, doc=forged)._is_admin
        direct = _doc("127.0.0.1", payload_headers={"X-Forwarded-For": REMOTE})
        assert _app(tmp_path, text, doc=direct)._is_admin

    def test_a_shared_basic_auth_password_is_not_sign_in(self, tmp_path, sections, monkeypatch):
        _signed_in(monkeypatch, "alice")
        text = "general:\n  admins: [auth:alice]\n"
        users = tmp_path / "users.json"
        users.write_text('{"alice": "pw"}')
        try:
            # As `panel serve --basic-auth` and a project's code set it, for every session.
            pn.config.basic_auth = "shared-password"
            assert shared_password_sign_in()
            assert not _app(tmp_path, text, doc=_doc(REMOTE))._is_admin
            assert _app(tmp_path, text, doc=_doc("127.0.0.1"))._is_admin
            pn.config.basic_auth = str(users)
            assert not shared_password_sign_in()
            assert _app(tmp_path, text, doc=_doc(REMOTE))._is_admin
            pn.config.basic_auth = {"alice": "pw"}
            assert not shared_password_sign_in()
            # Panel reads a file as JSON and uses anything but a mapping as the password.
            for content in ('"sharedpw"', '["alice", "bob"]', "{not json", ""):
                users.write_text(content)
                pn.config.basic_auth = str(users)
                assert shared_password_sign_in(), content
            users.write_text('{"alice": "pw", "bob": "pw2"}')
            assert not shared_password_sign_in()
        finally:
            pn.config.basic_auth = None
        assert not shared_password_sign_in()
        monkeypatch.setenv("PANEL_BASIC_AUTH", "shared-password")
        assert shared_password_sign_in()
        monkeypatch.delenv("PANEL_BASIC_AUTH")
        monkeypatch.setitem(state._server_config, type("App", (), {})(), {"basic_auth": "pw"})
        assert shared_password_sign_in()

    def test_a_signed_in_admin_may_be_anywhere(self, tmp_path, sections, monkeypatch):
        _signed_in(monkeypatch, "alice")
        text = "general:\n  admins: [auth:alice]\n"
        assert _app(tmp_path, text, doc=_doc(REMOTE))._is_admin
        _signed_in(monkeypatch, "ops", groups={"admins"})
        config = AuthConfig(admin_groups=frozenset({"admins"}))
        assert _app(tmp_path, doc=_doc(REMOTE), auth_config=config)._is_admin


class TestNamespacedAdmins:
    def test_entries_name_a_local_account_or_a_signed_in_user(self):
        local = Identity(user=ME, system_user=ME)
        alice = Identity(user="alice", oauth_user="alice")
        assert admin_entry(local) == f"local:{ME}"
        assert admin_entry(alice) == "auth:alice"
        assert admin_entry(Identity(user="anonymous")) is None
        assert entry_matches(f"local:{ME}", local) and not entry_matches(f"auth:{ME}", local)
        assert entry_matches("auth:alice", alice) and not entry_matches("local:alice", alice)
        assert admin_name("local:x") == admin_name("auth:x") == admin_name("x") == "x"
        assert namespaced_entry(" bo ", signed_in=False) == "local:bo"
        assert namespaced_entry("bo", signed_in=True) == "auth:bo"
        assert namespaced_entry("local:bo", signed_in=True) == "local:bo"
        assert namespaced_entry(" Auth: Bo ", signed_in=False) == "auth:Bo"

    def test_prefixes_are_read_in_any_case_and_names_trimmed(self):
        local = Identity(user=ME, system_user=ME)
        assert entry_matches(f" LOCAL:{ME} ", local) and entry_matches(f" {ME} ", local)
        assert entry_matches("Auth: alice", Identity(user="alice", oauth_user="alice"))
        assert admin_names(["local:a", "b", "AUTH:c", "auth:"], signed_in=False) == {"a", "b"}
        assert admin_names(["local:a", "b", "AUTH:c", "auth:"], signed_in=True) == {"c"}

    def test_an_old_plain_entry_is_a_local_account(self):
        assert is_admin(Identity(user=ME, system_user=ME), (), [ME])
        # Sign-in turned on later: a signed-in user of that name is not the local account.
        assert not is_admin(Identity(user=ME, oauth_user=ME), (), [ME, f"local:{ME}"])

    def test_turning_on_sign_in_does_not_make_the_local_admin_s_namesake_admin(
        self, tmp_path, sections, monkeypatch
    ):
        text = f"general:\n  admins: [{ME}, local:bo]\n"
        assert _app(tmp_path, text)._is_admin
        _signed_in(monkeypatch, ME)
        assert not _app(tmp_path)._is_admin
        _signed_in(monkeypatch, "bo")
        assert not _app(tmp_path)._is_admin

    def test_a_signed_in_admin_adds_signed_in_users(self, tmp_path, sections, monkeypatch):
        _signed_in(monkeypatch, "alice")
        app = _app(tmp_path, "general:\n  admins: [auth:alice]\n")
        form = app._admin_view(f"{ADMIN_ROUTE}/general").view("general")
        chosen = form._widgets["admins"]
        add = chosen._flowdash_parts[0]
        add.value = "bob"
        add.param.trigger("enter_pressed")
        assert chosen.value == ["auth:alice", "auth:bob"]

    def test_people_and_known_names_show_names_without_the_prefix(self, tmp_path, sections):
        app = _app(tmp_path, f"general:\n  admins: [local:{ME}, auth:alice]\n")
        people = app._admin_view(f"{ADMIN_ROUTE}/permissions").view("permissions").people()
        # Without sign-in only the local entries make someone admin here.
        assert people[ME]["role"] == "Admin"
        assert "alice" not in people
        assert not any(":" in name for name in people)
        dashboards = app._admin_view(f"{ADMIN_ROUTE}/assets").view("assets")
        assert {ME, "alice"} <= set(dashboards._known_people())


class TestSavesAreChecked:
    def _removed(self, tmp_path):
        (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [local:someone-else]\n")

    def test_settings_forms_refuse_once_the_admin_was_removed(self, tmp_path, sections):
        app = _app(tmp_path, f"general:\n  admins: [local:{ME}]\n")
        page = app._admin_view(f"{ADMIN_ROUTE}/general")
        general = page.view("general")
        general._widgets["tile_titles"].value = True
        theme = page.view("theme")
        theme._widgets["primary_color"].value = "#ff0000"
        permissions = page.view("permissions")
        permissions._widgets["default_allow"].value = False
        self._removed(tmp_path)
        for name, form in (("general", general), ("theme", theme), ("permissions", permissions)):
            assert not page.save(name), name
            assert "no longer an admin" in form._alert.object
            assert form.dirty
        assert load_project(tmp_path / PROJECT_FILE).data == {
            "general": {"admins": ["local:someone-else"]}
        }

    def test_ai_writes_and_tests_refuse_once_the_admin_was_removed(
        self, tmp_path, sections, monkeypatch
    ):
        app = _app(
            tmp_path, f"general:\n  admins: [local:{ME}]\nai:\n  models:\n    - id: openai:a\n"
        )
        ai = app._admin_view(f"{ADMIN_ROUTE}/ai").view("ai")
        self._removed(tmp_path)
        assert not ai.set_default("openai:a")
        assert "no longer an admin" in ai._alert.object
        ai.open_key_dialog("openai")
        ai._env_name.value = "OPENAI_API_KEY"
        ai._use_env.value = True
        assert not ai.save_key()

        async def never(*_args, **_kwargs):
            raise AssertionError("A provider was asked.")

        monkeypatch.setattr("panel_flowdash.admin.ai.check_key", never)
        import asyncio

        assert not asyncio.run(ai.test("openai")).ok
        assert "ai" not in load_project(tmp_path / PROJECT_FILE).data

    def test_a_saved_form_still_saves_for_an_admin(self, tmp_path, sections):
        app = _app(tmp_path, f"general:\n  admins: [local:{ME}]\n")
        page = app._admin_view(f"{ADMIN_ROUTE}/general")
        page.view("general")._widgets["tile_titles"].value = True
        assert page.save("general")
        assert load_project(tmp_path / PROJECT_FILE).get("general")["tile_titles"] is True


class TestTheTokenIsNeverLogged:
    def _listen(self, caplog, *loggers):
        caplog.set_level(logging.DEBUG)
        for logger in loggers:
            logger.setLevel(logging.DEBUG)
            logger.addHandler(caplog.handler)

    def test_the_token_the_page_sends_is_not_in_the_debug_log(
        self, tmp_path, sections, token, caplog
    ):
        app = _app(tmp_path)
        exchange = app._token_exchange
        # Panel's logger does not propagate, so listen to it directly.
        panel_logger = exchange._logger
        self._listen(caplog, panel_logger, logging.getLogger("panel_flowdash"))
        try:
            # What the page sends with the token from its URL fragment.
            exchange._process_events({"token": token})
        finally:
            panel_logger.removeHandler(caplog.handler)
            logging.getLogger("panel_flowdash").removeHandler(caplog.handler)
        assert app._is_admin
        assert exchange.token == ""
        assert "received events" in caplog.text
        assert token not in caplog.text

    def test_named_admin_keeps_session_after_failed_write(
        self, tmp_path, sections, token, monkeypatch
    ):
        def fail(*args):
            raise OSError("read-only")

        monkeypatch.setattr("panel_flowdash.admin.sections.add_admin", fail)
        app = _app(tmp_path)
        app._claim_admin(token)
        assert app._still_admin()

    def test_a_failing_claim_does_not_log_the_token(
        self, tmp_path, sections, token, caplog, monkeypatch
    ):
        def fail(*_args, **_kwargs):
            raise RuntimeError("could not claim")

        monkeypatch.setattr("panel_flowdash.app.claim_admin", fail)
        app = _app(tmp_path)
        exchange = app._token_exchange
        panel_logger = exchange._logger
        self._listen(caplog, panel_logger, logging.getLogger("panel"))
        try:
            exchange._process_events({"token": token})
        finally:
            panel_logger.removeHandler(caplog.handler)
            logging.getLogger("panel").removeHandler(caplog.handler)
        assert not app._is_admin
        assert "Could not use the admin link" in caplog.text
        assert token not in caplog.text


class TestDownloadYaml:
    def test_download_asks_first_and_is_recorded(self, tmp_path, sections):
        store = MemoryAssetStore()
        theirs = store.create_asset("ana", "Theirs")
        app = _app(tmp_path, f"general:\n  admins: [local:{ME}]\n", store=store)
        view = app._admin_view(f"{ADMIN_ROUTE}/assets").view("assets")
        sent = []
        app._downloader.transfer = lambda **_kw: sent.append(app._downloader.filename)
        view.select(theirs.asset_id)
        view.ask("download")
        assert view._dialog.open and view._confirm.label == "Download"
        assert "admin log" in view._dialog_text.object
        view.cancel()
        assert sent == [] and app._usage_ledger().admin_log() == []
        view.ask("download")
        assert view.confirm()
        assert len(sent) == 1 and not view._dialog.open
        (entry,) = app._usage_ledger().admin_log()
        assert entry["user"] == ME and entry["action"] == "downloaded"
        assert [d["title"] for d in entry["assets"]] == ["Theirs"]

    def test_download_refuses_once_the_admin_was_removed(self, tmp_path, sections):
        store = MemoryAssetStore()
        theirs = store.create_asset("ana", "Theirs")
        app = _app(tmp_path, f"general:\n  admins: [local:{ME}]\n", store=store)
        view = app._admin_view(f"{ADMIN_ROUTE}/assets").view("assets")
        app._downloader.transfer = lambda **_kw: pytest.fail("downloaded")
        view.ask("download", [theirs.asset_id])
        (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [local:someone-else]\n")
        assert not view.confirm()
        assert view._dialog.open and "Only admins" in view._dialog_alert.object
        assert app._usage_ledger().admin_log() == []


class TestRealServer:
    """Sessions opened against a real Bokeh server, by page and by websocket."""

    @pytest.fixture
    async def served(self):
        seen = []

        def app():
            seen.append(session_is_local(pn.state.curdoc))
            return pn.pane.Markdown("x")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        # The tokens below are forged unsigned, which a server that signs its
        # sessions (BOKEH_SIGN_SESSIONS) turns away before the app runs.
        server = pn.serve(
            {"app": app},
            port=port,
            address="127.0.0.1",
            show=False,
            start=False,
            sign_sessions=False,
        )
        server.start()
        yield port, seen
        server.stop()

    async def _open_ws(self, port, payload_headers, headers):
        from tornado.httpclient import HTTPRequest
        from tornado.websocket import websocket_connect

        token = generate_jwt_token(
            "forged-session-id", signed=False, extra_payload={"headers": payload_headers}
        )
        request = HTTPRequest(
            f"ws://127.0.0.1:{port}/app/ws",
            headers={"Origin": f"http://127.0.0.1:{port}", **headers},
        )
        conn = await websocket_connect(request, subprotocols=["bokeh", token])
        await conn.read_message()
        conn.close()

    async def test_a_websocket_with_a_forged_token_behind_a_proxy_is_not_local(self, served):
        import asyncio

        port, seen = served
        await self._open_ws(port, {}, {"X-Forwarded-For": REMOTE})
        for _ in range(50):
            if seen:
                break
            await asyncio.sleep(0.1)
        assert seen == [False]

    async def test_a_direct_local_websocket_is_local(self, served):
        import asyncio

        port, seen = served
        await self._open_ws(port, {"X-Forwarded-For": REMOTE}, {})
        for _ in range(50):
            if seen:
                break
            await asyncio.sleep(0.1)
        assert seen == [True]


def test_panel_serve_basic_auth_with_a_password_is_a_shared_password(tmp_path, monkeypatch):
    import argparse

    from panel.command.serve import Serve as PanelServe

    app = tmp_path / "app.py"
    app.write_text("")
    parser = argparse.ArgumentParser()
    command = PanelServe(parser)
    args = parser.parse_args([str(app), "--basic-auth", "sharedpw", "--cookie-secret", "s"])
    monkeypatch.delenv("PANEL_BASIC_AUTH", raising=False)
    # Panel refuses a cookie secret given both as an argument and in the environment.
    monkeypatch.delenv("PANEL_COOKIE_SECRET", raising=False)
    try:
        kwargs = command.customize_kwargs(args, {})
        assert "auth_provider" in kwargs
        assert shared_password_sign_in()
    finally:
        pn.config.basic_auth = None
        pn.config.cookie_secret = None
    assert not shared_password_sign_in()


def test_the_admin_token_claims_once_across_the_servers_workers(monkeypatch, tmp_path):
    monkeypatch.setattr(access.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv(access.TOKEN_ENV, "scripted-token")
    access.reset_admin_token()
    try:
        assert access.consume_token("scripted-token")
        # Another worker forked from the same server has its own, unused, state.
        monkeypatch.setattr(access, "_USED", False)
        assert not access.check_token("scripted-token")
        assert not access.consume_token("scripted-token")
        # A restart claims afresh.
        access.reset_admin_token()
        assert access.consume_token("scripted-token")
    finally:
        access.reset_admin_token()


def test_workers_that_import_flowdash_after_the_fork_claim_the_token_once(monkeypatch, tmp_path):
    import tornado.process

    monkeypatch.setattr(access.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv(access.TOKEN_ENV, "scripted-token")
    monkeypatch.setattr(tornado.process, "task_id", lambda: 0)
    access.reset_admin_token()
    try:
        assert access.consume_token("scripted-token")
        # The next worker imported the module itself, so its start differs.
        access.reset_admin_token()
        monkeypatch.setattr(tornado.process, "task_id", lambda: 1)
        assert not access.consume_token("scripted-token")
        # A restarted server is a new parent.
        monkeypatch.setattr(access.os, "getppid", lambda: -1)
        assert access.consume_token("scripted-token")
    finally:
        access.reset_admin_token()
