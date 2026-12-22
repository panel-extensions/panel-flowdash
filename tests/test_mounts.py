"""Several FlowDash apps in one process, each on its own mount: sign-in, page rules and MCP OAuth."""

from __future__ import annotations

import contextlib
import json
import socket
import time
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import panel as pn
import pytest

pytest.importorskip("sqlalchemy")

from bokeh.document import Document
from panel.auth import OAuthProvider
from panel.io.state import set_curdoc
from panel.util import base64url_encode
from tornado.httputil import HTTPHeaders, HTTPServerRequest, RequestStartLine
from tornado.web import create_signed_value

from panel_flowdash import MemoryAssetStore, RequestIdentityResolver, users
from panel_flowdash.app import ACCESS_DENIED_ROUTE, FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.oauth_routes import OAuthRouteContext
from panel_flowdash.project import PROJECT_FILE, Project
from panel_flowdash.registry import PanelAppMetadata, RegistryEntry
from panel_flowdash.routing import url_prefix
from panel_flowdash.users import MEMBER, NO_ACCESS_ROUTE, gate_for, mount_gate, request_gate


@pytest.fixture(autouse=True)
def fresh_callback(monkeypatch):
    monkeypatch.setattr(pn.config, "authorize_callback", None)


@pytest.fixture
def oauth(monkeypatch):
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    users._REFUSED.clear()
    yield
    users._REFUSED.clear()


def _info(email):
    return {"email": email, "email_verified": True}


def _project(path, text="users:\n  access: invited\n"):
    path.mkdir(parents=True, exist_ok=True)
    (path / PROJECT_FILE).write_text(text)
    return Project(str(path / PROJECT_FILE))


def _invite(project, email):
    users.directory_for(project, create=True).invite([email], MEMBER)


def _page(app_id, **rules):
    section, name = app_id.split("/")
    return RegistryEntry(
        app_id=app_id,
        section=section,
        name=name,
        page_path=f"/{app_id}",
        module_name=app_id.replace("/", "."),
        metadata=PanelAppMetadata(page=True, **rules),
    )


@contextlib.contextmanager
def _session(user, user_info):
    state = type(pn.state)
    with (
        patch.object(state, "user", PropertyMock(return_value=user)),
        patch.object(state, "user_info", PropertyMock(return_value=user_info)),
        patch("panel_flowdash.auth._system_user", return_value=None),
    ):
        yield


@pytest.fixture
def two_apps(oauth, tmp_path):
    a, b = _project(tmp_path / "a"), _project(tmp_path / "b")
    _invite(a, "ann@example.com")
    _invite(b, "bob@example.com")

    def build(prefix="", **params):
        routes = {
            **FlowDashApp.build_routes(
                registry={}, project=a, mount="/a", url_prefix=prefix, **params
            ),
            **FlowDashApp.build_routes(
                registry={}, project=b, mount="/b", url_prefix=prefix, **params
            ),
        }
        assert list(routes) == ["/a", "/b"]
        return routes

    return a, b, build


@pytest.mark.parametrize("prefix", ["", "/x"])
def test_each_app_admits_the_people_invited_to_it(two_apps, prefix):
    a, b, build = two_apps
    build(prefix)
    authorize = pn.config.authorize_callback
    assert authorize(_info("ann@example.com"), f"{prefix}/a/dashboards") is True
    assert authorize(_info("ann@example.com"), f"{prefix}/b/dashboards") == (
        f"{prefix}/b{NO_ACCESS_ROUTE}"
    )
    assert authorize(_info("bob@example.com"), f"{prefix}/b") is True
    assert authorize(_info("bob@example.com"), f"{prefix}/a/") == f"{prefix}/a{NO_ACCESS_ROUTE}"
    # Each invite was used up in its own app only.
    assert users.directory_for(a).person("ann@example.com") is not None
    assert users.directory_for(b).person("ann@example.com") is None
    # A path no app is served on is the host's to decide.
    assert authorize(_info("eve@example.com"), f"{prefix}/c") is True
    assert authorize(_info("eve@example.com"), f"{prefix}/ab") is True


def test_building_an_apps_routes_again_keeps_both_working(two_apps):
    a, _, build = two_apps
    build()
    FlowDashApp.build_routes(registry={}, project=a, mount="/a")
    authorize = pn.config.authorize_callback
    assert not mount_gate("/a").conflict and not mount_gate("/b").conflict
    assert authorize(_info("ann@example.com"), "/a/") is True
    assert authorize(_info("bob@example.com"), "/b/") is True
    assert authorize(_info("ann@example.com"), "/b/") == f"/b{NO_ACCESS_ROUTE}"


def test_the_longest_mount_decides(oauth, tmp_path):
    outer, inner = _project(tmp_path / "outer"), _project(tmp_path / "inner")
    _invite(outer, "ann@example.com")
    _invite(inner, "bob@example.com")
    FlowDashApp.build_routes(registry={}, project=outer)
    FlowDashApp.build_routes(registry={}, project=inner, mount="/w/inner")
    authorize = pn.config.authorize_callback
    assert authorize(_info("bob@example.com"), "/w/inner/admin") is True
    assert authorize(_info("ann@example.com"), "/w/inner") == f"/w/inner{NO_ACCESS_ROUTE}"
    assert authorize(_info("ann@example.com"), "/w/innerest") is True
    assert authorize(_info("bob@example.com"), "/") == NO_ACCESS_ROUTE


def test_two_apps_on_one_mount_refuse_everyone_there(two_apps, tmp_path):
    _, _, build = two_apps
    build()
    gate = mount_gate("/a")
    other = _project(tmp_path / "other")
    _invite(other, "ann@example.com")
    FlowDashApp.build_routes(registry={}, project=other, mount="/a")
    assert gate.conflict and mount_gate("/a").conflict
    authorize = pn.config.authorize_callback
    assert authorize(_info("ann@example.com"), "/a/") == f"/a{NO_ACCESS_ROUTE}"
    assert authorize(_info("bob@example.com"), "/b/") is True


def test_the_hosts_own_callback_runs_after_the_apps_gate(two_apps):
    seen = []
    pn.config.authorize_callback = lambda info, path: seen.append(path) or path != "/b/no"
    _, _, build = two_apps
    build()
    authorize = pn.config.authorize_callback
    assert authorize(_info("bob@example.com"), "/b/no") is False
    assert authorize(_info("ann@example.com"), "/b/") == f"/b{NO_ACCESS_ROUTE}"
    assert authorize(_info("eve@example.com"), "/c") is True
    assert seen == ["/b/no", "/c"]
    assert request_gate("/a/oauth/start") == (mount_gate("/a"), authorize._flowdash_inner)


@pytest.mark.parametrize(
    "mount",
    ["a", "/a/", "//a", "/a/../b", "/.", "/a b", "/ä", "/static", "/logout/a", "/login", "/ws"],
)
def test_a_mount_is_a_clean_path(tmp_path, mount):
    with pytest.raises(ValueError, match="mount"):
        FlowDashApp.build_routes(registry={}, project_dir=tmp_path, mount=mount)


@pytest.mark.parametrize("prefix", ["", "/x"])
def test_the_no_access_page_signs_out_on_the_servers_prefix(two_apps, prefix):
    routes = two_apps[2](prefix)
    request = SimpleNamespace(path=f"{prefix}/b{NO_ACCESS_ROUTE}", app_path="", arguments={})
    context = SimpleNamespace(request=request, server_context=None)
    with (
        patch.object(Document, "session_context", context),
        set_curdoc(Document()),
        _session("ann", _info("ann@example.com")),
    ):
        page = routes["/b"]()
    hrefs = {button.label: button.href for button in page.select(pn.ui.Button)}
    # Panel serves /logout once, on the server's prefix, not under each app's mount.
    assert hrefs["Sign out"] == hrefs["Use another account"] == f"{prefix}/logout"
    assert pn.config.authorize_callback(_info("ann@example.com"), f"{prefix}/logout") is True


def test_each_app_applies_its_own_page_rules(tmp_path):
    analysts = {"allow_groups": ["analysts"]}
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    FlowDashApp.build_routes(
        registry={"Sec/report": _page("Sec/report", **analysts)},
        project_dir=tmp_path / "a",
        mount="/a",
        url_prefix="/x",
    )
    FlowDashApp.build_routes(
        registry={"Sec/other": _page("Sec/other", **analysts)},
        project_dir=tmp_path / "b",
        mount="/b",
        url_prefix="/x",
    )
    authorize = pn.config.authorize_callback
    with _session("alice", {"groups": ["eng"]}):
        assert (
            authorize({}, "/x/a/Sec/report") == f"/x/a{ACCESS_DENIED_ROUTE}?page=%2FSec%2Freport"
        )
        assert authorize({}, "/x/b/Sec/report") is True
        assert authorize({}, "/x/a/Sec/other") is True
        assert authorize({}, "/x/b/Sec/other") == f"/x/b{ACCESS_DENIED_ROUTE}?page=%2FSec%2Fother"
    with _session("alice", {"groups": ["analysts"]}):
        assert authorize({}, "/x/a/Sec/report") is True


def test_each_session_gets_its_own_apps_gate_and_url_prefix(two_apps, monkeypatch):
    _, _, build = two_apps
    routes = build(store=MemoryAssetStore(), notifications=False)
    first, second = Document(), Document()
    with set_curdoc(first):
        app_a = routes["/a"]()
        # Panel's resources stay on the server's prefix.
        assert pn.state.base_url == "/"
    with set_curdoc(second):
        app_b = routes["/b"]()
    gate_a, gate_b = mount_gate("/a"), mount_gate("/b")
    assert gate_a is not gate_b
    assert gate_for(first) is gate_a and gate_for(second) is gate_b
    assert url_prefix(first) == "/a" and url_prefix(second) == "/b"
    # No session and two apps: no gate is the right one.
    assert gate_for() is None
    with set_curdoc(second):
        assert gate_for() is gate_b
        # The app keeps its own gate whatever session code runs in.
        assert app_a._session_gate() is gate_a
        monkeypatch.setattr(gate_a, "groups_for", lambda *a, **k: frozenset({"from-a"}))
        monkeypatch.setattr(gate_b, "groups_for", lambda *a, **k: frozenset({"from-b"}))
        monkeypatch.setattr("panel_flowdash.app.regroup", lambda identity, config, groups: groups)
        app_a._identity = Identity(
            user="ann@example.com", oauth_user="ann@example.com", user_info=_info("ann")
        )
        assert app_a._fresh_identity(AuthConfig()) == {"from-a"}
    assert app_b._session_gate() is gate_b


def test_a_session_outside_its_mount_is_refused(two_apps):
    _, _, build = two_apps
    routes = build()
    doc = Document()
    request = SimpleNamespace(path="/x/a/", app_path="/a/")
    with (
        patch.object(Document, "session_context", SimpleNamespace(request=request)),
        set_curdoc(doc),
        pytest.raises(RuntimeError, match="url_prefix"),
    ):
        routes["/a"]()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_each_app_serves_its_own_mcp_oauth_routes(tmp_path):
    from bokeh.server.tornado import BokehTornado
    from tornado.httpclient import AsyncHTTPClient, HTTPRequest
    from tornado.httpserver import HTTPServer

    for name in ("a", "b"):
        _project(tmp_path / name, "delivery:\n  base_url: https://dash.example.com\n")
    patterns = {
        mount: FlowDashApp.oauth_patterns(
            tmp_path / mount.strip("/"),
            mount=mount,
            url_prefix="/x",
            client_name=f"App {mount}",
        )
        for mount in ("/a", "/b")
    }
    contexts = {mount: found[0][2]["oauth_ctx"] for mount, found in patterns.items()}
    assert [p[0] for p in patterns["/a"]][1] == "/a/oauth/start"
    assert contexts["/a"].url_prefix == "/x/a" and contexts["/b"].url_prefix == "/x/b"
    assert contexts["/a"].get_manager() is not contexts["/b"].get_manager()
    for name in ("a", "b"):
        assert (tmp_path / name / ".flowdash" / "oauth.db").is_file()

    port = _free_port()
    server = HTTPServer(
        BokehTornado({}, prefix="/x", extra_patterns=[*patterns["/a"], *patterns["/b"]])
    )
    server.listen(port, address="127.0.0.1")
    try:
        for name in ("a", "b"):
            response = await AsyncHTTPClient().fetch(
                HTTPRequest(f"http://127.0.0.1:{port}/x/{name}/oauth/client.json"),
                raise_error=False,
            )
            metadata = json.loads(response.body)
            assert metadata["client_name"] == f"App /{name}"
            assert metadata["client_id"] == f"https://dash.example.com/x/{name}/oauth/client.json"
            assert metadata["redirect_uris"] == [
                f"https://dash.example.com/x/{name}/oauth/callback"
            ]
        missing = await AsyncHTTPClient().fetch(
            HTTPRequest(f"http://127.0.0.1:{port}/x/oauth/client.json"), raise_error=False
        )
        assert missing.code == 404
    finally:
        server.stop()


SECRET = "mounts-cookie-secret"


def _github_login(user):
    info = {
        "login": user,
        "email": f"{user}@example.org",
        "email_verified": True,
        "exp": int(time.time()) + 3600,
    }
    values = {"user": user, "id_token": base64url_encode(json.dumps(info))}
    cookie = "; ".join(
        f"{k}={create_signed_value(SECRET, k, v).decode()}" for k, v in values.items()
    )
    return cookie, info


def _request(path, cookie):
    return HTTPServerRequest(
        start_line=RequestStartLine("GET", path, "HTTP/1.1"),
        headers=HTTPHeaders({"Host": "dash.example.com", "Cookie": cookie}),
    )


@pytest.fixture
def github_apps(tmp_path, monkeypatch):
    """Apps on /x/a and /x/b; alice is a member of A and bob of B, signed in with GitHub."""
    monkeypatch.setenv("PANEL_COOKIE_SECRET", SECRET)
    monkeypatch.setattr(pn.state, "encryption", None)
    monkeypatch.setattr(pn.config, "oauth_provider", "github")
    users._REFUSED.clear()
    for name, user in (("a", "alice"), ("b", "bob")):
        project = _project(tmp_path / name)
        _invite(project, f"{user}@example.org")
        FlowDashApp.build_routes(registry={}, project=project, mount=f"/{name}", url_prefix="/x")
        # Opening the app uses up the invite.
        assert pn.config.authorize_callback(_github_login(user)[1], f"/x/{name}/") is True
    yield
    users._REFUSED.clear()


@pytest.mark.parametrize("mount, member", [("/a", "alice"), ("/b", "bob"), ("/c", None)])
def test_mcp_oauth_routes_sign_in_through_their_own_apps_gate(
    github_apps, monkeypatch, mount, member
):
    from panel_flowdash import oauth_routes

    monkeypatch.setattr(oauth_routes, "is_loopback", lambda addr: False)
    ctx = OAuthRouteContext(
        get_manager=lambda: None, get_servers=dict, mount=mount, url_prefix=f"/x{mount}"
    )
    for user in ("alice", "bob"):
        handler = SimpleNamespace(
            request=_request(f"/x{mount}/oauth/start", _github_login(user)[0])
        )
        identity = oauth_routes._resolve_request_identity(handler, ctx)[0]
        # Routes on a mount with no app refuse everyone.
        assert (None if identity is None else identity.user) == (user if user == member else None)


def test_a_request_identity_resolver_answers_for_its_own_apps_mount(github_apps):
    resolver = RequestIdentityResolver(mount_gate("/b"), get_auth_config=AuthConfig)
    cookie, info = _github_login("bob")
    identity = Identity(user="bob", oauth_user="bob", user_info=info)

    class Session:
        def __init__(self, path):
            self.request = _request(path, cookie)
            self.document = Document()
            self.destroyed = False

    assert not resolver.bind_session(Session("/x/a/"), identity)
    # Bound sessions are held weakly: keep this one open.
    session = Session("/x/b/")
    assert resolver.bind_session(session, identity)

    def resolve(path, prefix="/x"):
        handler = SimpleNamespace(
            request=_request(path, cookie),
            application=SimpleNamespace(auth_provider=OAuthProvider(), prefix=prefix),
            settings={"cookie_secret": pn.config.cookie_secret},
        )
        found = resolver.resolve(handler)
        return None if found is None else found.user

    assert resolve("/x/b/file") == "bob"
    assert resolve("/x/a/file") is None
    # The server's prefix, not the app's, is the one Tornado was given.
    assert resolve("/x/b/file", prefix="/x/b") is None
