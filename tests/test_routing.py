"""Tests for the app's routes: reading and writing the URL path, and serving them."""

import argparse
import types

import panel as pn
import param
import pytest
from bokeh.document import Document
from panel.io.document import set_curdoc
from panel.io.location import Location
from panel.io.server import ComponentResourceHandler

from panel_flowdash import routing
from panel_flowdash.routing import (
    _TrailingSlashRedirect,
    claim_components_endpoints,
    navigate,
    relative_route,
    route_path,
    route_url,
    trailing_slash_redirect,
    url_prefix,
)


class FakeLocation(param.Parameterized):
    pathname = param.String(default="/")
    search = param.String(default="")
    href = param.String(default="")


@pytest.fixture
def location():
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        yield pn.state._location
    finally:
        pn.state._location = previous


@pytest.mark.parametrize(
    ("pathname", "route"), [("", "/"), ("/", "/"), ("/asset/abc/", "/asset/abc")]
)
def test_outside_a_session_the_route_is_the_pathname(location, pathname, route):
    location.pathname = pathname
    assert route_path() == route
    assert relative_route(location, pathname) == route


def test_outside_a_session_navigate_writes_the_pathname_and_search(location):
    navigate("asset/abc/", "?edit=true")
    assert (location.pathname, location.search) == ("/asset/abc", "?edit=true")
    navigate("/")
    assert (location.pathname, location.search) == ("/", "")


@pytest.fixture
def served_under(monkeypatch):
    """Serve the current document under a server prefix and a proxy's root path."""
    monkeypatch.setattr(pn.state.param._base_url, "readonly", False)
    monkeypatch.setattr(pn.state.param._base_url, "constant", False)
    doc = Document()

    def serve(prefix, root="/"):
        monkeypatch.setattr(pn.state, "_base_url", root)
        monkeypatch.setitem(pn.state._base_urls, doc, f"{prefix}/")

    with set_curdoc(doc):
        yield serve


@pytest.mark.parametrize(
    ("prefix", "root", "expected"),
    [("", "/", ""), ("/w/x", "/", "/w/x"), ("/w/x", "/proxy", "/proxy/w/x")],
)
def test_the_url_prefix_joins_the_server_prefix_and_proxy_root(
    served_under, prefix, root, expected
):
    served_under(prefix, root)
    assert url_prefix() == expected


@pytest.mark.parametrize(
    ("route", "search", "url"),
    [
        ("/", "", "/w/x"),
        ("", "", "/w/x"),
        ("asset/abc/", "", "/w/x/asset/abc"),
        ("/asset/abc", "?edit=true", "/w/x/asset/abc?edit=true"),
        ("/reports/view?id=q1", "edit=true", "/w/x/reports/view?id=q1&edit=true"),
    ],
)
def test_a_route_url_is_under_the_prefix(served_under, route, search, url):
    served_under("/w/x")
    assert route_url(route, search) == url


def test_a_route_url_on_the_server_root_is_the_route(served_under):
    served_under("")
    assert route_url("/") == "/"
    assert route_url("/admin") == "/admin"


def test_an_absolute_route_url_has_the_pages_scheme_and_host(location, served_under):
    served_under("/w/x")
    location.href = "https://example.com:8443/w/x/asset/a?b=1"
    assert (
        route_url("/asset/abc", location=location, absolute=True)
        == "https://example.com:8443/w/x/asset/abc"
    )


def test_in_a_session_the_prefix_is_stripped_and_added_back(monkeypatch, served_under):
    served_under("/srv")
    location = Location(pathname="/w/x/asset/abc", search="?edit=true")
    location._loaded_pathname = "/w/x/asset/abc"
    location._depth = 2
    monkeypatch.setattr(routing, "_served", lambda location: True)

    assert route_path(location) == "/asset/abc"
    # Until the route is synced the root is not known yet, and the server prefix is used.
    assert route_url("/admin", location=location) == "/srv/admin"
    location._path_route = object()
    assert route_url("/admin", location=location) == "/w/x/admin"
    assert route_url(route_path(location), "edit=true", location=location) == (
        "/w/x/asset/abc?edit=true"
    )
    assert route_url("/", location=location) == "/w/x"


@pytest.mark.parametrize("prefix", ["", "/fd"])
def test_the_components_page_keeps_its_endpoints(prefix):
    server = pn.serve(
        {"/": lambda: pn.pane.Markdown("x")},
        subpaths=True,
        port=0,
        start=False,
        show=False,
        prefix=prefix,
    )
    tornado_app = server._tornado

    def handler(path):
        rules = tornado_app.wildcard_router.rules
        return next(rule.target for rule in rules if rule.matcher.regex.match(path))

    try:
        if handler(f"{prefix}/components/ws") is not ComponentResourceHandler:
            pytest.skip("Panel serves /components/ws with the app, the claim is not needed")
        claim_components_endpoints(tornado_app)
        claim_components_endpoints(tornado_app)

        assert handler(f"{prefix}/components/ws").__name__ == "WSHandler"
        assert handler(f"{prefix}/components/metadata").__name__ == "MetadataHandler"
        assert handler(f"{prefix}/components/autoload.js").__name__ == "AutoloadJsHandler"
        resource = f"{prefix}/components/panel_flowdash/Mod/_stylesheets/a.css"
        assert handler(resource) is ComponentResourceHandler
        assert handler(f"{prefix}/asset/abc/ws").__name__ == "WSHandler"
        assert handler(f"{prefix}/components/") is _TrailingSlashRedirect
        claimed = [
            rule
            for rule in tornado_app.wildcard_router.rules
            if "(?P<subpath>components)" in rule.matcher.regex.pattern
        ]
        assert len(claimed) == 3
    finally:
        server.stop()


@pytest.mark.parametrize("prefix", ["", "/fd"])
def test_the_trailing_slash_redirect_stays_on_the_site(prefix):
    import http.client
    import socket
    import time
    from urllib.parse import urljoin

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = pn.serve(
        {"/": lambda: pn.pane.Markdown("x")},
        subpaths=True,
        port=port,
        threaded=True,
        show=False,
        prefix=prefix,
        extra_patterns=[trailing_slash_redirect()],
    )

    def get(path):
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        conn = http.client.HTTPConnection("127.0.0.1", port)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            return response.status, response.getheader("Location")
        finally:
            conn.close()

    try:
        assert get(f"{prefix}/asset/abc/?x=1") == (302, f"{prefix}/asset/abc?x=1")
        for hostile in (
            "//evil.example.com/",
            "/%2F%2Fevil.example.com/",
            "/%5Cevil.example.com/",
        ):
            status, location = get(f"{prefix}{hostile}")
            if status == 404:
                continue
            target = urljoin("http://127.0.0.1/", location)
            assert target.startswith("http://127.0.0.1/")
            assert not location.startswith(("//", "/\\"))
        for hostile in ("//evil.example.com/", "/\\evil.example.com/"):
            status, location = get(hostile)
            assert status == 404 or not location.startswith(("//", "/\\"))
    finally:
        server.stop()


def test_the_served_app_takes_every_subpath_and_trailing_slashes_redirect():
    prefix = "/fd"
    server = pn.serve(
        {"/": lambda: pn.pane.Markdown("x")},
        subpaths=True,
        port=0,
        start=False,
        show=False,
        prefix=prefix,
        extra_patterns=[trailing_slash_redirect()],
    )
    tornado_app = server._tornado

    def handler(path):
        rules = tornado_app.wildcard_router.rules
        return next(rule.target for rule in rules if rule.matcher.regex.match(path))

    try:
        assert handler(f"{prefix}/asset/abc/") is _TrailingSlashRedirect
        assert handler(f"{prefix}/asset/abc").__name__ == "DocHandler"
        assert handler(f"{prefix}/").__name__ == "DocHandler"
    finally:
        server.stop()


def test_flowdash_serve_serves_every_subpath_and_claims_the_components_endpoints(monkeypatch):
    from panel.command.serve import Serve as PanelServe

    from panel_flowdash.command import serve as serve_module
    from panel_flowdash.command.serve import Serve

    seen = {}
    monkeypatch.setattr(
        PanelServe,
        "customize_applications",
        lambda self, args, applications: seen.update(subpaths=args.subpaths) or applications,
    )
    server = types.SimpleNamespace(_tornado=object())
    monkeypatch.setattr(PanelServe, "customize_server", lambda self, server: server)
    monkeypatch.setattr(
        serve_module, "claim_components_endpoints", seen.setdefault("claimed", []).append
    )

    serve = Serve(argparse.ArgumentParser())
    serve._apps = {"/": object()}
    serve.customize_applications(types.SimpleNamespace(subpaths=None), {})
    serve.customize_server(server)

    assert seen["subpaths"] == []
    assert seen["claimed"] == [server._tornado]
