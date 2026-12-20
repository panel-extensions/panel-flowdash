"""The benchmark that loads the served climate dashboard in Chromium."""

import importlib.util
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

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
