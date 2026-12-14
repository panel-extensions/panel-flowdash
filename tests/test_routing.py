"""Tests for the app's routes: reading and writing the URL path, and serving them."""

import argparse
import re
import types

import panel as pn
import param
import pytest
import tornado.web
from panel.io.server import ComponentResourceHandler
from tornado.web import RedirectHandler

from panel_flowdash.routing import (
    claim_components_endpoints,
    navigate,
    relative_route,
    route_path,
    trailing_slash_redirect,
)


class FakeLocation(param.Parameterized):
    pathname = param.String(default="/")
    search = param.String(default="")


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
        claimed = [
            rule
            for rule in tornado_app.wildcard_router.rules
            if "(?P<subpath>components)" in rule.matcher.regex.pattern
        ]
        assert len(claimed) == 3
    finally:
        server.stop()


@pytest.mark.parametrize("prefix", ["", "/fd"])
def test_the_trailing_slash_redirect_keeps_the_prefix_and_query(prefix):
    pattern, handler, kwargs = trailing_slash_redirect(prefix)
    assert re.fullmatch(pattern, "/asset/abc/").group(1) == "asset/abc"
    assert re.fullmatch(pattern, "/") is None
    assert kwargs["url"].format("asset/abc") == f"{prefix}/asset/abc"
    assert issubclass(handler, tornado.web.RedirectHandler)


def test_the_served_app_takes_every_subpath_and_trailing_slashes_redirect():
    prefix = "/fd"
    server = pn.serve(
        {"/": lambda: pn.pane.Markdown("x")},
        subpaths=True,
        port=0,
        start=False,
        show=False,
        prefix=prefix,
        extra_patterns=[trailing_slash_redirect(prefix)],
    )
    tornado_app = server._tornado

    def handler(path):
        rules = tornado_app.wildcard_router.rules
        return next(rule.target for rule in rules if rule.matcher.regex.match(path))

    try:
        assert handler(f"{prefix}/asset/abc/") is RedirectHandler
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
