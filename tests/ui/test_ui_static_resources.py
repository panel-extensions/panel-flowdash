"""UI tests that a dashboard's route loads extension resources from the server root."""

from urllib.parse import urlparse

import panel as pn
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.component_library import normalize_components
from tests._helpers.agent import scripted
from tests._helpers.ui.header import _store
from tests._helpers.ui.view_header import COMPONENTS

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TITLE = "Resources"


def _serve(page, suffix):
    store, dash = _store(TITLE)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            agent=Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()]),
        )

    responses = []
    page.on("response", lambda response: responses.append(response))
    serve_component(page, {"/": factory, "/asset/[^/]+": factory}, suffix=suffix.format(dash=dash))
    return dash, responses


def _extension_requests(responses):
    found = [r for r in responses if "/static/extensions/" in r.url]
    assert found
    for response in found:
        path = urlparse(response.url).path
        assert path.startswith("/static/extensions/"), f"{path} is not under the server root"
        assert response.status < 400, f"{response.status} {path}"
    return found


def test_browse_loads_chart_libraries_only_when_opening_the_chart(page, monkeypatch):
    """A chart added by in-app navigation loads its libraries on the original page."""

    def chart(self):
        return pn.ui.Vega(
            {
                "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
                "data": {"values": [{"value": 1}]},
                "mark": "bar",
                "encoding": {"y": {"field": "value", "type": "quantitative"}},
            }
        )

    monkeypatch.setattr(COMPONENTS["Test/chart"], "__panel__", chart)
    _, responses = _serve(page, "/?view=browse")
    card = page.get_by_text(TITLE, exact=True).first
    expect(card).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    assert (
        page.evaluate("[typeof vegaEmbed, typeof deck, typeof Tabulator, typeof ace]")
        == ["undefined"] * 4
    )
    card.click()
    expect(page.locator(".vega-embed svg.marks").first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _extension_requests(responses)


def test_a_dashboard_route_loads_its_resources_from_the_root(page):
    _, responses = _serve(page, "/asset/{dash}")
    expect(page.locator(".flowdash-tile").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    _extension_requests(responses)


def test_opening_a_dashboard_from_home_loads_its_resources_from_the_root(page):
    dash, responses = _serve(page, "/")
    page.get_by_text(TITLE, exact=True).first.click()
    wait_until(lambda: page.evaluate("location.pathname") == f"/asset/{dash}", page, timeout=10000)
    expect(page.locator(".flowdash-tile").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    # Home already loads the tiles' code, so the dashboard may request none of
    # its own after the route changed; any it does must come from the root too.
    assert _extension_requests(responses)
