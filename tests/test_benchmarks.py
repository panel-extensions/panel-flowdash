"""Smoke tests for the in-repo FlowDash performance and memory benchmark suite."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

_BENCH_PATH = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "run_benchmarks.py"
_MODULE_NAME = "fd_run_benchmarks"

# Every case reports these, and the scenarios that build a Bokeh Document report its size.
_COMMON_METRICS = {
    "store_list_200": {"n_accessible", "n_launcher_cards", "n_palette_items"},
    "app_shell_cold_session": {"bokeh_models", "doc_json_bytes"},
    "hydrate_medium_dashboard": {"n_nodes", "n_grid_tiles", "bokeh_models", "doc_json_bytes"},
    "hydrate_large_dashboard": {"n_nodes", "n_grid_tiles", "bokeh_models", "doc_json_bytes"},
    "global_filter_propagate": {"categorical_filter_ms", "range_filter_ms", "bokeh_models"},
    "editor_mode_and_surface_switch": {"mode_switches_ms", "surface_switches_ms", "bokeh_models"},
    "editor_node_selection": {"n_selected", "per_selection_ms", "bokeh_models"},
    "authoring_ops_and_history": {"after_nodes", "history_versions"},
    "report_render_20_blocks": {"n_blocks", "view_bokeh_models", "bokeh_models"},
}


@pytest.fixture(scope="module")
def bench():
    saved_path = list(sys.path)
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _BENCH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves the module's annotations through sys.modules.
    sys.modules[_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(_MODULE_NAME, None)
        sys.path[:] = saved_path


def test_every_case_has_a_metrics_expectation(bench):
    assert {c.name for c in bench.build_benchmark_cases()} == set(_COMMON_METRICS)


@pytest.mark.parametrize("name", sorted(_COMMON_METRICS))
def test_benchmark_case_runs(bench, name):
    case = next(c for c in bench.build_benchmark_cases() if c.name == name)
    ctx = case.setup(True)
    try:
        res, metrics = case.run(ctx)
        case.cleanup_iter(ctx, res)
    finally:
        case.teardown(ctx)

    missing = _COMMON_METRICS[name] - set(metrics)
    assert not missing, f"{name} no longer reports {sorted(missing)}"
    if "bokeh_models" in metrics:
        assert metrics["bokeh_models"] > 0
    if name == "authoring_ops_and_history":
        assert metrics["history_versions"] > 0
        assert metrics["after_nodes"] > metrics["base_nodes"]
    if name == "store_list_200":
        assert metrics["n_accessible"] == metrics["n_launcher_cards"]


def test_benchmark_suite_quick_and_compare(bench, tmp_path):
    base_json = tmp_path / "base.json"
    cand_json = tmp_path / "cand.json"

    rc = bench.main(
        [
            "--quick",
            "--repeats",
            "1",
            "--no-isolate-memory",
            "--filter",
            "store_list_200",
            "--output",
            str(base_json),
        ]
    )
    assert rc == 0
    payload = json.loads(base_json.read_text(encoding="utf-8"))
    assert len(payload["benchmarks"]) == 1
    entry = payload["benchmarks"][0]
    assert entry["name"] == "store_list_200"
    assert entry["median_ms"] > 0
    assert entry["peak_rss_mb"] > 0
    assert entry["run_peak_rss_mb"] > 0
    assert entry["run_peak_rss_mb"] <= entry["peak_rss_mb"] + 1
    assert entry["run_peak_method"] in {"vmhwm", "process_peak", "sampled"}
    assert "py_peak_mb" in entry

    cand_json.write_text(json.dumps(payload), encoding="utf-8")
    report = bench.compare_reports(base_json, cand_json)
    assert "store_list_200" in report
    assert "1.00x" in report
