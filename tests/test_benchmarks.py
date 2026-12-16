"""Smoke tests for the in-repo FlowDash performance and memory benchmark suite."""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import json
import pathlib
import sys

import panel as pn
import pytest
from bokeh.core.json_encoder import serialize_json
from bokeh.document import Document

_BENCH_PATH = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "run_benchmarks.py"
_MODULE_NAME = "fd_run_benchmarks"

# Every case reports these, and the scenarios that build a Bokeh Document report its size.
_COMMON_METRICS = {
    "store_list_200": {"n_accessible", "n_launcher_cards", "n_palette_items"},
    "app_shell_cold_session": {"n_accessible", "n_launcher_cards", "bokeh_models"},
    "hydrate_medium_dashboard": {"n_vega_plots", "n_tabulators", "n_grid_tiles", "bokeh_models"},
    "hydrate_large_dashboard": {"n_vega_plots", "n_tabulators", "n_grid_tiles", "bokeh_models"},
    "global_filter_propagate": {"categorical_filter_ms", "filtered_pandas_rows", "bokeh_models"},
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


@pytest.fixture
def event_loop_set():
    """Disposing a Document makes Panel read the current loop, which Python 3.12 warns about if unset."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield
    asyncio.set_event_loop(None)
    loop.close()


@pytest.fixture
def unrelated_view(event_loop_set):
    """A view of another session, which disposing the benchmark's documents must keep."""
    doc = Document()
    root = pn.pane.Markdown("unrelated").get_root(doc)
    doc.add_root(root)
    yield root.ref["id"]
    pn.io.document._cleanup_doc(doc)


def test_every_case_has_a_metrics_expectation(bench):
    assert {c.name for c in bench.build_benchmark_cases()} == set(_COMMON_METRICS)


def _check_case_metrics(bench, name, metrics, res):
    missing = _COMMON_METRICS[name] - set(metrics)
    assert not missing, f"{name} no longer reports {sorted(missing)}"
    if "bokeh_models" in metrics:
        assert metrics["bokeh_models"] > 0
    if name in ("store_list_200", "app_shell_cold_session"):
        assert metrics["n_accessible"] > 0
        assert metrics["n_launcher_cards"] == metrics["n_accessible"]
    if name == "app_shell_cold_session":
        _app, doc, _root = res
        assert "Sales Ops" in serialize_json(doc.to_json())
    if name.startswith("hydrate_"):
        assert metrics["n_tile_grids"] == 1
        assert metrics["n_grid_tiles"] >= metrics["n_layout_tiles"]
        assert metrics["n_vega_plots"] > 0
        assert metrics["n_tabulators"] > 0
    if name == "hydrate_medium_dashboard":
        assert (metrics["n_vega_plots"], metrics["n_tabulators"]) == (2, 1)
    if name == "global_filter_propagate":
        assert metrics["n_tile_grids"] == 1
        assert metrics["n_vega_plots"] > 0 and metrics["n_tabulators"] > 0
        assert 0 < metrics["filtered_pandas_rows"] < metrics["n_rows"]
        assert metrics["filtered_queryable_rows"] == metrics["filtered_pandas_rows"]
    if name == "authoring_ops_and_history":
        assert metrics["history_versions"] > metrics["history_versions_before"]
        assert metrics["after_nodes"] == metrics["base_nodes"] + 2


@pytest.mark.parametrize("name", sorted(_COMMON_METRICS))
def test_benchmark_case_runs_twice_and_releases_its_documents(bench, name, unrelated_view):
    case = next(c for c in bench.build_benchmark_cases() if c.name == name)
    views_before = set(pn.state._views)
    assert unrelated_view in views_before
    ctx = case.setup(True)
    views_after_setup = set(pn.state._views)
    runs = []
    try:
        for _ in range(2):
            case.prepare(ctx)
            res, metrics = case.run(ctx)
            _check_case_metrics(bench, name, metrics, res)
            if name == "global_filter_propagate":
                assert bench._filtered_rows(ctx["editor"])["pandas_rows"] < metrics["n_rows"]
            if name == "editor_mode_and_surface_switch":
                assert not ctx["editor"].split
            case.cleanup_iter(ctx, res)
            del res
            gc.collect()
            runs.append(metrics)
            assert set(pn.state._views) == views_after_setup
            if name == "editor_mode_and_surface_switch":
                state = {k: getattr(ctx["editor"], k) for k in bench._VIEW_STATE}
                assert state == bench._VIEW_STATE
            if name == "global_filter_propagate":
                rows = bench._filtered_rows(ctx["editor"])
                assert rows == {
                    "pandas_rows": metrics["n_rows"],
                    "queryable_rows": metrics["n_rows"],
                }
    finally:
        case.teardown(ctx)
    assert set(pn.state._views) == views_before

    if name == "authoring_ops_and_history":
        first, second = runs
        assert first["history_versions_before"] == second["history_versions_before"] == 0
        assert first["history_versions"] == second["history_versions"]
        assert first["base_nodes"] == second["base_nodes"]


def test_authoring_full_fixture_has_40_nodes(bench):
    ctx = bench._setup_authoring_ops(False)
    try:
        assert len(ctx["base_model"].items) == 40
    finally:
        ctx["tmp"].cleanup()


def test_benchmark_suite_quick_run_and_compare_cli(bench, tmp_path, capsys):
    base_json = tmp_path / "base.json"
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
    # The process peak no longer includes the run peak tracker's own reading, so this can fail.
    assert entry["run_peak_rss_mb"] <= entry["peak_rss_mb"] + 0.5
    assert entry["run_peak_method"] in {"vmhwm", "process_peak", "sampled"}
    assert "py_peak_mb" in entry

    # A candidate twice as fast, isolated, and missing its Python peak.
    cand = json.loads(json.dumps(payload))
    cand_entry = cand["benchmarks"][0]
    cand_entry["median_ms"] = entry["median_ms"] / 2
    cand_entry["memory_isolated"] = True
    del cand_entry["py_peak_mb"]
    cand_json = tmp_path / "cand.json"
    cand_json.write_text(json.dumps(cand), encoding="utf-8")
    capsys.readouterr()
    assert bench.main(["--compare", str(base_json), str(cand_json)]) == 0
    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if line.startswith("store_list_200"))
    assert "-50.0%" in row
    assert "2.00x" in out
    # The baseline ran in-process, so its process peak isn't the case's.
    assert f"n/a/{cand_entry['peak_rss_mb']:.1f}" in row
    assert f"{entry['py_peak_mb']:.1f}/n/a" in row

    full = json.loads(json.dumps(payload))
    full["meta"]["quick"] = False
    full_json = tmp_path / "full.json"
    full_json.write_text(json.dumps(full), encoding="utf-8")
    assert bench.main(["--compare", str(base_json), str(full_json)]) == 2
    captured = capsys.readouterr()
    assert "quick=True vs False" in captured.err
    assert "Geometric mean" not in captured.out


def test_an_unavailable_rss_raises_rather_than_reading_zero(bench, monkeypatch):
    monkeypatch.setattr(bench.sys, "platform", "sunos5")
    with pytest.raises(bench.MemoryReadError):
        bench.read_rss_mb()


def test_an_unreadable_vmhwm_after_the_run_raises(bench, monkeypatch):
    readings = iter([100.0, None])
    monkeypatch.setattr(bench, "_reset_linux_hwm", lambda: True)
    monkeypatch.setattr(bench, "_read_linux_hwm_mb", lambda: next(readings))
    with pytest.raises(bench.MemoryReadError), bench.RunPeakTracker():
        pass


def test_a_failed_sample_raises_on_exit(bench, monkeypatch):
    monkeypatch.setattr(bench, "_reset_linux_hwm", lambda: False)
    monkeypatch.setattr(bench, "read_peak_rss_mb", lambda: 100.0)
    readings = iter([50.0])

    def read_rss():
        try:
            return next(readings)
        except StopIteration:
            raise bench.MemoryReadError("gone") from None

    monkeypatch.setattr(bench, "read_rss_mb", read_rss)
    with pytest.raises(bench.MemoryReadError), bench.RunPeakTracker(interval=0.001):
        bench.time.sleep(0.05)
