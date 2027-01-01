"""Fixtures shared by the UI tests."""

import json
import pathlib
from urllib.parse import urlsplit

import panel as pn
import pytest

from .util import ModuleServer, serve_component, serve_module_app

_HERE = pathlib.Path(__file__).parent


def pytest_collection_modifyitems(items):
    """Ignore Bokeh's "reference already known" warning in every UI test.

    A browser event can carry a model the server already knows, which Bokeh
    reports with a warning and then applies. The suite turns warnings into
    errors, and in the server thread that error drops the whole message, so the
    click it carried never arrives.
    """
    ignore = pytest.mark.filterwarnings("ignore:reference already known")
    for item in items:
        if item.path.is_relative_to(_HERE):
            item.add_marker(ignore)


# panel-material-ui links its Roboto and Material Icons stylesheets (and any
# uncompiled module) from esm.sh, so every page would fetch them over the
# internet and wait_for_page would wait for them. Each worker fetches each
# esm.sh URL once and serves later pages from memory; the URLs are versioned.
_CDN = "https://esm.sh/**"
_CDN_RESPONSES = {}


def _from_cache(route):
    url = route.request.url
    cached = _CDN_RESPONSES.get(url)
    if cached is None:
        try:
            response = route.fetch()
        except Exception:
            # Fail the request instead of leaving the page waiting on it.
            route.abort()
            return
        # The body comes decoded, so the encoding and length headers no longer apply.
        headers = {
            name: value
            for name, value in response.headers.items()
            if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        cached = {"status": response.status, "headers": headers, "body": response.body()}
        if response.ok:
            _CDN_RESPONSES[url] = cached
    route.fulfill(**cached)


# The maps' basemaps load a MapLibre style and vector tiles from CARTO, so a
# test would wait on the internet, and each tile that arrives redraws the map,
# in software on a CI machine without a GPU, while the test clicks around it.
# Tests get a plain background instead, with no tiles to fetch.
_BASEMAPS = "https://basemaps.cartocdn.com/**"
_BASEMAP_STYLE = json.dumps(
    {
        "version": 8,
        "sources": {},
        "layers": [
            {"id": "background", "type": "background", "paint": {"background-color": "#f2f2f0"}}
        ],
    }
)


def _plain_basemap(route):
    if urlsplit(route.request.url).path.endswith("/style.json"):
        route.fulfill(status=200, content_type="application/json", body=_BASEMAP_STYLE)
    else:
        route.abort()


@pytest.fixture
def new_cached_context(new_context):
    """Serve esm.sh from the worker's cache and stub the CARTO basemaps in contexts pytest-playwright closes at teardown."""

    def create(**kwargs):
        context = new_context(**kwargs)
        context.route(_CDN, _from_cache)
        context.route(_BASEMAPS, _plain_basemap)
        return context

    return create


@pytest.fixture
def context(new_cached_context):
    return new_cached_context()


@pytest.fixture
def mount_component(page):
    """Build one component per Panel session, with matching browser and Material themes."""

    def mount(factory, *, width, height, dark=False):
        page.set_viewport_size({"width": width, "height": height})
        page.emulate_media(color_scheme="dark" if dark else "light")
        serve_component(page, lambda: pn.ui.Page(main=[factory()], dark_theme=dark))

    return mount


@pytest.fixture(scope="module")
def _module_server():
    server = ModuleServer()
    with serve_module_app(server.create, subpaths=True) as server.base_url:
        yield server


@pytest.fixture
def shared_server(page, _module_server):
    """Opt a module into server reuse together with its xdist_group mark."""
    with _module_server.for_page(page):
        yield


@pytest.fixture
def ledger(monkeypatch):
    """Give every app in the test one usage ledger, returned for the test to read."""
    from panel_flowdash.ai import UsageLedger
    from panel_flowdash.app import FlowDashApp

    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    return ledger
