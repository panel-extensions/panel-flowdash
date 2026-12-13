"""Tests for the app's routes: reading and writing the URL path, and serving them."""

import panel as pn
import param
import pytest
from panel.io.server import ComponentResourceHandler

from panel_flowdash.routing import (
    claim_components_endpoints,
    navigate,
    relative_route,
    route_path,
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
        assert handler(f"{prefix}/components/ws") is ComponentResourceHandler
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
