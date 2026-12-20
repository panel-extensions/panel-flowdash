import importlib.abc
import importlib.machinery
import sys

import panel as pn
import param
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import ASSET_ROUTE_PREFIX, DASH_ROUTE_PREFIX, FlowDashApp


class _Location(param.Parameterized):
    pathname = param.String(default="/")
    search = param.String(default="")


@pytest.fixture
def location():
    with set_curdoc(Document()):
        previous, pn.state._location = pn.state._location, _Location()
        try:
            yield pn.state.location
        finally:
            pn.state._location = previous


def test_both_routes_are_served(tmp_path):
    routes = FlowDashApp.build_routes(project_dir=tmp_path, store=MemoryAssetStore())
    app = routes["/"]()
    assert app._is_route(f"{ASSET_ROUTE_PREFIX}abc")
    assert app._is_route(f"{DASH_ROUTE_PREFIX}abc")
    assert not app._is_route(f"{ASSET_ROUTE_PREFIX}abc/extra")


class _StubPoints(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Stands in for the point map module so the test doesn't define its Bokeh models twice."""

    name = "panel_flowdash.views._points"

    def __init__(self, missing=False):
        self.missing = missing
        self.loaded = 0

    def find_spec(self, fullname, path, target=None):
        if fullname != self.name:
            return None
        if self.missing:
            raise ImportError("Install panel-flowdash[points] to use DatashaderLayer.")
        return importlib.machinery.ModuleSpec(fullname, self)

    def exec_module(self, module):
        self.loaded += 1


@pytest.mark.parametrize("missing", [False, True])
def test_routes_define_the_point_map_models_first(monkeypatch, tmp_path, missing):
    import panel_flowdash.views

    stub = _StubPoints(missing)
    monkeypatch.delitem(sys.modules, stub.name, raising=False)
    monkeypatch.delattr(panel_flowdash.views, "_points", raising=False)
    monkeypatch.setattr(sys, "meta_path", [stub, *sys.meta_path])
    routes = FlowDashApp.build_routes(project_dir=tmp_path, store=MemoryAssetStore())
    assert "/" in routes
    assert stub.loaded == (0 if missing else 1)
    assert (stub.name in sys.modules) is not missing


async def test_an_old_dash_link_opens_the_asset_at_its_new_route(tmp_path, location):
    store = MemoryAssetStore()
    app = FlowDashApp(project_dir=tmp_path, store=store)
    model = store.create_asset(app._user_id, "Fleet")
    location.pathname = f"/dash/{model.asset_id}"
    with pytest.warns(FutureWarning, match=r"/dash/<id> route.*0\.2\.0.*/asset/<id>"):
        await app._load_page_layout()
    assert location.pathname == f"/asset/{model.asset_id}"
    assert app._current_dashboard.asset_id == model.asset_id


async def test_the_sidebar_links_use_the_asset_route(tmp_path, location):
    store = MemoryAssetStore()
    app = FlowDashApp(project_dir=tmp_path, store=store)
    model = store.create_asset(app._user_id, "Fleet")
    paths = [
        item["path"] for item in app._get_dashboard_menu_items() if item["path"].startswith("/")
    ]
    assert paths == [f"/asset/{model.asset_id}"]


@pytest.mark.parametrize("section", ["dashboards", "assets"])
async def test_a_redirect_of_the_old_section_name_covers_both_routes(tmp_path, location, section):
    with pytest.warns(FutureWarning, match="admin section name 'dashboards'.*'assets'"):
        app = FlowDashApp(
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            admin_section_redirects={"dashboards": "/elsewhere"},
        )
    navigated = []
    app._navigate_url = lambda url, replace=False: navigated.append((url, replace))
    location.pathname = f"/admin/{section}"
    if section == "dashboards":
        with pytest.warns(FutureWarning, match="/admin/dashboards route.*/admin/assets"):
            await app._load_page_layout()
    else:
        await app._load_page_layout()
    assert navigated == [("/elsewhere", True)]
