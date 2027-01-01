"""Exercise the browser benchmarks against the served examples in Chromium."""

import importlib.util
import json
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import pytest

from benchmarks import bench_helpers, route_gate
from tests._helpers.ui.wind_energy import EXAMPLE_LOAD_TIMEOUT

pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.ui

_BENCH_PATH = pathlib.Path(__file__).resolve().parents[2] / "benchmarks" / "run_benchmarks.py"


@pytest.fixture
def bench():
    saved_path = list(sys.path)
    spec = importlib.util.spec_from_file_location("fd_run_benchmarks_ui", _BENCH_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["fd_run_benchmarks_ui"] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop("fd_run_benchmarks_ui", None)
        sys.path[:] = saved_path


def test_static_route_waits_for_bokeh_documents(page):
    page.set_content("<div>Ready</div>")
    script = _BENCH_PATH.with_name("observe_route.js").read_text()
    page.evaluate(script.replace("FIRST_SELECTOR", "'div'"))
    page.wait_for_function("window.firstSeen")
    assert page.evaluate("window.changed") == 0
    page.evaluate("window.Bokeh = {}")
    assert not page.evaluate("window.routeSettled()")
    page.evaluate("window.Bokeh.documents = [{is_idle: true}]")
    page.wait_for_function("window.routeSettled()")


_PLAIN_BASEMAP = json.dumps(
    {
        "version": 8,
        "sources": {},
        "layers": [{"id": "background", "type": "background"}],
    }
)


def _without_basemap_tiles(cache):
    # The cache fetches each CARTO tile live, one at a time, on the first load,
    # which on a slow macOS runner delays the charts past the load budget.
    def handle(route):
        url = urlsplit(route.request.url)
        if not (url.hostname or "").endswith("basemaps.cartocdn.com"):
            cache(route)
        elif url.path.endswith("/style.json"):
            route.fulfill(status=200, content_type="application/json", body=_PLAIN_BASEMAP)
        else:
            route.abort()

    return handle


@pytest.mark.parametrize("project", ["wind_energy", "climate"])
def test_routes_send_content_and_settle_in_chromium(browser, project):
    cache = _without_basemap_tiles(bench_helpers.cache_external_resources())
    with route_gate.worker(_BENCH_PATH.parents[1], project) as pipe:
        paths = pipe.recv()
        for name in paths:
            pipe.send(name)
            metrics = pipe.recv()
            assert metrics["models"] > 0
            assert metrics["document bytes"] > 0
            assert metrics["patch bytes"] > 0
        pipe.send(None)
        port = pipe.recv()
        for name, path in paths.items():
            url = f"http://127.0.0.1:{port}{path}"
            times = route_gate.browser_sample(browser, cache, url, name, EXAMPLE_LOAD_TIMEOUT)
            assert 0 < times["first ms"] <= times["settled ms"]


def _load_twice(bench):
    case = next(c for c in bench.build_benchmark_cases() if c.name == "browser_dashboard_load")
    ctx = case.setup(True)
    runs = []
    try:
        for _ in range(2):
            page, metrics = case.run(ctx)
            assert page.locator(".vega-embed svg.marks").count() == 3
            case.cleanup_iter(ctx, page)
            runs.append(metrics)
    finally:
        case.teardown(ctx)
    return runs


def test_browser_load_draws_the_dashboard_and_counts_its_websocket_bytes(bench):
    # The case starts its own sync Playwright, which refuses to run on a thread
    # where pytest-playwright's has started, as it has once a UI test ran on this worker.
    with ThreadPoolExecutor(1) as pool:
        first, second = runs = pool.submit(_load_twice, bench).result()
    for metrics in runs:
        assert 0 < metrics["charts_ms"] <= metrics["first_render_ms"]
        assert metrics["ws_received_bytes"] > 100_000
        assert metrics["ws_sent_bytes"] > 0
    # The document a new session receives doesn't depend on the run.
    assert abs(second["ws_received_bytes"] - first["ws_received_bytes"]) < (
        0.02 * first["ws_received_bytes"]
    )
    assert abs(second["ws_sent_bytes"] - first["ws_sent_bytes"]) < 0.02 * first["ws_sent_bytes"]
