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
    "agent_turn_fake_model": {"tool_calls", "tool_schema_bytes", "prompt_tokens"},
    "climate_example_session": {"city_filter_ms", "bokeh_models", "report_bokeh_models"},
    "browser_dashboard_load": {"first_render_ms", "ws_received_bytes", "ws_sent_bytes"},
}
# tests/ui/test_ui_benchmarks.py runs the browser case, which needs Chromium.
_IN_PROCESS = sorted(set(_COMMON_METRICS) - {"browser_dashboard_load"})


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
    if name == "agent_turn_fake_model":
        assert metrics["tool_calls"] == len(bench._AGENT_CALLS)
        assert metrics["tool_errors"] == 0, res.all_messages()
        assert metrics["model_requests"] == len(bench._AGENT_CALLS) + 1
        assert metrics["after_nodes"] == 14
        assert metrics["n_tools"] > 0 and metrics["instructions_bytes"] > 0
        sent_once = metrics["tool_schema_bytes"] + metrics["instructions_bytes"]
        assert metrics["prompt_tokens"] * 4 > sent_once * metrics["model_requests"]
    if name == "climate_example_session":
        assert metrics["n_vega_plots"] == 3
        assert metrics["report_bokeh_models"] > 0


@pytest.mark.parametrize("name", _IN_PROCESS)
@pytest.mark.benchmarks
def test_benchmark_case_runs_twice_and_releases_its_documents(bench, name, unrelated_view):
    case = next(c for c in bench.build_benchmark_cases() if c.name == name)
    if reason := case.unavailable():
        pytest.skip(reason)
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


@pytest.mark.benchmarks
def test_authoring_full_fixture_has_40_nodes(bench):
    ctx = bench._setup_authoring_ops(False)
    try:
        assert len(ctx["base_model"].items) == 40
    finally:
        ctx["tmp"].cleanup()


@pytest.mark.benchmarks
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
    # The process peak leaves out the run peak tracker's own reading, so the run peak can exceed it slightly.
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


def _counted_runs(bench, name):
    """Count two runs as the suite does: after the warm-up and timed repeats nothing counts.

    Runs that aren't counted still change a persistent document, so a run
    between the two counted ones checks that they leave nothing to the count.
    """
    case = next(c for c in bench.build_benchmark_cases() if c.name == name)
    reason = case.unavailable()
    if reason:
        pytest.skip(reason)
    ctx = case.setup(True)
    counts = []
    try:
        for uncounted in (2, 1):
            for _ in range(uncounted):
                case.prepare(ctx)
                res, _metrics = case.run(ctx)
                case.cleanup_iter(ctx, res)
                del res
            counts.append(bench._measure_counters(case, ctx)["counters"])
    finally:
        case.teardown(ctx)
    return counts


def test_counters_restore_what_they_wrap(bench):
    import param
    from bench_counters import WATCHER_ENTRY, CounterProbe
    from bokeh.document.callbacks import DocumentCallbackManager

    from panel_flowdash import editor

    originals = (
        DocumentCallbackManager.change_callbacks,
        getattr(param.parameterized.Parameters, WATCHER_ENTRY),
        editor._current,
        param.Parameterized.__init__,
    )
    with CounterProbe() as probe:
        assert DocumentCallbackManager.change_callbacks is not originals[0]
        pn.ui.Markdown("counted")
    counts = probe.collect()
    assert counts["parameterized_created"] > 0
    assert (
        DocumentCallbackManager.change_callbacks,
        getattr(param.parameterized.Parameters, WATCHER_ENTRY),
        editor._current,
        param.Parameterized.__init__,
    ) == originals


def test_counters_count_each_watcher_a_change_runs(bench):
    import param
    from bench_counters import CounterProbe

    class Source(param.Parameterized):
        value = param.Integer(default=0)

    source = Source()
    calls = []
    source.param.watch(lambda event: calls.append(event.new), "value")
    source.param.watch_values(lambda value: calls.append(value), "value")
    with CounterProbe() as probe:
        source.value = 1
        source.param.update(value=2)
    assert calls == [1, 1, 2, 2]
    assert probe.collect()["param_watchers"] == 4


def _assert_same_work(first, second):
    """Assert two counted runs did the same work, give or take the model or patch the gate allows."""
    from bench_gate import COUNTER_SLACK

    assert first.keys() == second.keys()
    for key, value in first.items():
        if key == "ws_patch_bytes":
            assert abs(second[key] - value) <= 0.01 * value, key
        else:
            assert abs(second[key] - value) <= COUNTER_SLACK, key


def test_counters_restore_what_they_wrap_when_the_block_raises(bench):
    from bench_counters import CounterProbe
    from bokeh.document.callbacks import DocumentCallbackManager

    from panel_flowdash import editor

    originals = (DocumentCallbackManager.change_callbacks, editor._current, editor.panel_call)
    with pytest.raises(RuntimeError, match="boom"), CounterProbe():
        raise RuntimeError("boom")
    assert (DocumentCallbackManager.change_callbacks, editor._current, editor.panel_call) == (
        originals
    )


def test_counters_restore_what_they_wrapped_when_wrapping_fails(bench, monkeypatch):
    from bench_counters import CounterProbe
    from bokeh.document.callbacks import DocumentCallbackManager

    from panel_flowdash import editor
    from panel_flowdash.asset_store import AssetStore

    originals = (DocumentCallbackManager.change_callbacks, editor._current, editor.panel_call)
    # The probe wraps the store after the Bokeh, param and editor entry points.
    monkeypatch.delattr(AssetStore, "_connection")
    with pytest.raises(KeyError, match="_connection"), CounterProbe():
        pass
    assert (DocumentCallbackManager.change_callbacks, editor._current, editor.panel_call) == (
        originals
    )


def test_a_connected_document_sends_the_models_its_client_has_as_references(bench, event_loop_set):
    from bench_counters import CounterProbe

    doc = Document()
    column = pn.ui.Column(*(pn.ui.Markdown(f"Paragraph {i} " * 20) for i in range(40)))
    with bench.set_curdoc(doc):
        doc.add_root(column.get_root(doc))
        bench.connect_client(doc)
        _, doc_bytes = bench.serialize_document(doc)
        with CounterProbe() as probe:
            column.objects = column.objects[1:]
    counts = probe.collect()
    assert counts["bokeh_patches"] == 1
    # The 39 paragraphs left travel as ids, not as their models.
    assert counts["ws_patch_bytes"] < doc_bytes / 10
    bench.dispose_doc(doc)


def test_measuring_a_connected_document_still_sends_its_new_models_in_full(bench, event_loop_set):
    from bench_counters import CounterProbe

    doc = Document()
    column = pn.ui.Column(pn.ui.Markdown("Intro"))
    with bench.set_curdoc(doc):
        doc.add_root(column.get_root(doc))
        bench.connect_client(doc)
        with CounterProbe() as probe:
            # Inside the hold the patch is delivered after the document is serialized.
            with pn.io.hold(doc):
                column.append(pn.ui.Markdown("Added paragraph " * 200))
                bench.serialize_document(doc)
    counts = probe.collect()
    assert counts["bokeh_patches"] == 1
    # The new paragraph's text travels with its model, not as a bare id.
    assert counts["ws_patch_bytes"] > len("Added paragraph " * 200)
    bench.dispose_doc(doc)


def test_a_model_added_and_then_changed_in_a_hold_sends_both_patches(bench, event_loop_set):
    from bench_counters import CounterProbe

    doc = Document()
    column = pn.ui.Column(pn.ui.Markdown("Intro"))
    with bench.set_curdoc(doc):
        doc.add_root(column.get_root(doc))
        bench.connect_client(doc)
        with CounterProbe() as probe:
            added = pn.ui.Markdown("first")
            column.append(added)
            with pn.io.hold(doc):
                added.object = "second"
    counts = probe.collect()
    assert counts["bokeh_patches"] == 2
    bench.dispose_doc(doc)


def test_a_child_removed_after_the_action_that_sent_it_counts_as_at_that_action(
    bench, event_loop_set
):
    from bench_counters import CounterProbe

    def actions():
        doc = Document()
        kept = pn.ui.Markdown("Kept")
        removed = pn.ui.Markdown("Removed paragraph " * 200)
        column = pn.ui.Column(kept, removed)
        with bench.set_curdoc(doc):
            doc.add_root(column.get_root(doc))
            bench.connect_client(doc)

        def reorder():
            with bench.set_curdoc(doc):
                column.objects = [removed, kept]

        def remove():
            with bench.set_curdoc(doc):
                column.objects = [kept]

        return doc, reorder, remove

    doc, reorder, remove = actions()
    separately = {}
    for action in (reorder, remove):
        with CounterProbe() as probe:
            action()
        for key, value in probe.collect().items():
            separately[key] = separately.get(key, 0) + value
    bench.dispose_doc(doc)

    doc, reorder, remove = actions()
    with CounterProbe() as probe:
        reorder()
        remove()
    together = probe.collect()
    bench.dispose_doc(doc)

    assert together["bokeh_patches"] == separately["bokeh_patches"] == 2
    assert together["ws_patch_bytes"] == separately["ws_patch_bytes"]
    # The client has the removed paragraph, so the reordering sends it by id.
    assert together["ws_patch_bytes"] < len("Removed paragraph " * 200)


@pytest.mark.benchmarks
def test_counters_of_a_hydrated_dashboard(bench, event_loop_set):
    first, second = _counted_runs(bench, "hydrate_medium_dashboard")
    assert second == first
    # The root goes to the client with the document it pulls, not as a patch.
    assert first["bokeh_patches"] == 0
    assert first["node_executions"] > 0
    assert first["queryable_reads"] > 0
    assert first["bokeh_models_created"] > 0
    assert first["param_watchers"] > 0


@pytest.mark.benchmarks
def test_counters_of_a_filtered_dashboard_count_its_patches(bench, event_loop_set):
    first, second = _counted_runs(bench, "global_filter_propagate")
    assert second == first
    assert first["bokeh_patches"] > 0
    assert first["ws_patch_bytes"] > first["bokeh_patches"]
    assert first["queries"] == first["queryable_reads"] > 0


@pytest.mark.benchmarks
def test_a_connected_document_sends_the_patches_of_a_mode_switch(bench, event_loop_set):
    # Without a client Panel drops held changes, and the switch would send nothing.
    first, second = _counted_runs(bench, "editor_mode_and_surface_switch")
    _assert_same_work(first, second)
    assert first["bokeh_patches"] > 0


@pytest.mark.parametrize(
    "name", ["editor_node_selection", "agent_turn_fake_model", "climate_example_session"]
)
@pytest.mark.benchmarks
def test_counters_of_a_connected_document_are_the_same_every_run(bench, event_loop_set, name):
    first, second = _counted_runs(bench, name)
    _assert_same_work(first, second)
    assert first["bokeh_patches"] > 0


@pytest.mark.benchmarks
def test_counters_of_a_report_send_the_models_editing_adds(bench, event_loop_set):
    first, second = _counted_runs(bench, "report_render_20_blocks")
    _assert_same_work(first, second)
    # Switching to edit mode adds hundreds of models, sent in full.
    assert first["ws_patch_bytes"] > 100_000


@pytest.mark.benchmarks
def test_counters_count_the_function_components_of_the_climate_example(bench, event_loop_set):
    first, _second = _counted_runs(bench, "climate_example_session")
    assert first["node_executions"] > 0


@pytest.mark.benchmarks
def test_counters_count_the_store_statements(bench, event_loop_set):
    _first, second = _counted_runs(bench, "store_list_200")
    assert second["store_statements"] > 0
    assert second["queries"] == second["store_statements"]


def _entry(name, median=100.0, spread=2.0, py_peak=10.0, **counters):
    return {
        "name": name,
        "median_ms": median,
        "min_ms": median - spread / 2,
        "max_ms": median + spread / 2,
        "p95_ms": median,
        "py_peak_mb": py_peak,
        "counters": {"bokeh_patches": 100, "param_watchers": 1000, **counters},
        "gated": {"bokeh_models": 500},
        "noisy": [],
    }


def _run(*entries, quick=True):
    return {"meta": {"quick": quick, "seed": 42, "repeats": 3}, "benchmarks": list(entries)}


def _statuses(checks):
    return {(c.scenario, c.metric): c.status for c in checks}


def test_gate_counters_fail_above_ten_percent(bench):
    from bench_gate import evaluate

    base = _run(_entry("a"), _entry("b"))
    cand = _run(_entry("a", bokeh_patches=109), _entry("b", bokeh_patches=111))
    statuses = _statuses(evaluate(base, cand))
    assert statuses[("a", "bokeh_patches")] == "ok"
    assert statuses[("b", "bokeh_patches")] == "regressed"
    assert statuses[("a", "param_watchers")] == "ok"
    assert statuses[("a", "bokeh_models")] == "ok"


def test_gate_a_small_counter_may_rise_by_two(bench):
    from bench_gate import evaluate

    statuses = _statuses(
        evaluate(_run(_entry("a", queries=4)), _run(_entry("a", queries=6, bokeh_patches=50)))
    )
    assert statuses[("a", "queries")] == "ok"
    assert statuses[("a", "bokeh_patches")] == "improved"


def test_gate_timings_fail_forty_percent_beyond_noise(bench):
    from bench_gate import evaluate

    base = _run(_entry("a"), _entry("b"), _entry("c", spread=30.0))
    cand = _run(_entry("a", median=144.0), _entry("b", median=146.0), _entry("c", median=160.0))
    statuses = _statuses(evaluate(base, cand))
    assert statuses[("a", "median_ms")] == "ok"
    assert statuses[("b", "median_ms")] == "regressed"
    # Within 40% of the baseline plus the 30 ms its repeats spread over.
    assert statuses[("c", "median_ms")] == "ok"


def test_gate_timings_allow_for_a_uniformly_slower_runner(bench):
    from bench_gate import evaluate, raw_runner_ratio, regressions, runner_factor, to_markdown

    # As on CI run 50683429905: every case 35-65% slower on a slower runner,
    # and one case that slowed down well beyond the rest.
    slowdowns = {"a": 1.66, "b": 1.55, "c": 1.6, "d": 1.35, "e": 1.5, "f": 3.0}
    base = _run(*(_entry(name, median=300.0) for name in slowdowns))
    cand = _run(*(_entry(name, median=300.0 * ratio) for name, ratio in slowdowns.items()))
    factor = runner_factor(base, cand)
    assert factor == pytest.approx(1.575)
    checks = evaluate(base, cand)
    assert [c.scenario for c in regressions(checks)] == ["f"]
    timing = _statuses(checks)
    assert all(timing[(name, "median_ms")] == "ok" for name in "abcde")
    assert f"{factor:.2f}x main's time" in to_markdown(checks, {}, {}, runner=factor)

    # A slowdown shared by every case is a regression, not a slow runner.
    # (the cap times the timing limit, 2.45x, is what a slow runner may add)
    for uniform in (3.0, 10.0):
        slow = _run(*(_entry(name, median=300.0 * uniform) for name in slowdowns))
        assert runner_factor(base, slow) == 1.75
        report = to_markdown(
            evaluate(base, slow),
            {},
            {},
            runner=1.75,
            raw_runner=raw_runner_ratio(base, slow),
        )
        assert f"median case took {uniform:.2f}x main's time" in report
        assert "scaled by 1.75x only" in report
        assert len(regressions(evaluate(base, slow))) == len(slowdowns)

    # A faster runner leaves the limits alone, and too few cases estimate no speed.
    assert runner_factor(cand, base) == 1.0
    assert runner_factor(_run(_entry("a")), _run(_entry("a", median=200.0))) == 1.0
    single = evaluate(_run(_entry("a")), _run(_entry("a", median=200.0)))
    assert _statuses(single)[("a", "median_ms")] == "regressed"


def test_gate_the_python_heap_peak_fails_forty_percent_beyond_a_megabyte(bench):
    from bench_gate import evaluate

    noisy = {**_entry("d", py_peak=10.0), "noisy": ["py_peak_mb"]}
    base = _run(_entry("a"), _entry("b"), _entry("c"), noisy)
    cand = _run(
        _entry("a", py_peak=14.9),
        _entry("b", py_peak=15.1),
        _entry("c", py_peak=6.0),
        {**_entry("d", py_peak=30.0), "noisy": ["py_peak_mb"]},
    )
    statuses = _statuses(evaluate(base, cand))
    assert statuses[("a", "py_peak_mb")] == "ok"
    assert statuses[("b", "py_peak_mb")] == "regressed"
    assert statuses[("c", "py_peak_mb")] == "improved"
    assert statuses[("d", "py_peak_mb")] == "noisy"


def test_gate_reports_the_rss_growth_of_a_run_but_never_fails_on_it(bench):
    from bench_gate import evaluate, regressions, to_markdown

    base = _run({**_entry("a"), "run_peak_growth_mb": 20.0})
    cand = _run({**_entry("a"), "run_peak_growth_mb": 60.0})
    checks = evaluate(base, cand)
    assert _statuses(checks)[("a", "run_peak_growth_mb")] == "noisy"
    assert regressions(checks) == []
    assert "- a run_peak_growth_mb: 20.00 → 60.00 (+200.0%)" in to_markdown(checks, {}, {})


def test_gate_any_tool_error_fails(bench):
    from bench_gate import evaluate

    base = _run({**_entry("agent"), "gated": {"tool_errors": 0, "tool_calls": 6}})
    cand = _run({**_entry("agent"), "gated": {"tool_errors": 1, "tool_calls": 8}})
    statuses = _statuses(evaluate(base, cand))
    assert statuses[("agent", "tool_errors")] == "regressed"
    assert statuses[("agent", "tool_calls")] == "ok"


def test_gate_noisy_metrics_and_new_or_skipped_scenarios_never_fail(bench):
    from bench_gate import evaluate, regressions

    noisy = {**_entry("browser"), "noisy": ["median_ms"]}
    cand_noisy = {**_entry("browser", median=500.0), "noisy": ["median_ms"]}
    base = _run(noisy, _entry("agent"))
    cand = _run(cand_noisy, {"name": "agent", "skipped": "no pydantic-ai"}, _entry("new"))
    checks = evaluate(base, cand)
    statuses = _statuses(checks)
    assert statuses[("browser", "median_ms")] == "noisy"
    assert statuses[("new", "median_ms")] == "new"
    assert not any(c.scenario == "agent" for c in checks)
    assert regressions(checks) == []


def test_gate_doesnt_compare_patches_counted_another_way(bench):
    from bench_counters import PATCH_COUNTING
    from bench_gate import RECOUNTED, evaluate, regressions, to_markdown, uncompared

    base = _run(_entry("a", bokeh_patches=100, ws_patch_bytes=1_000, param_watchers=1000))
    cand = _run(_entry("a", bokeh_patches=200, ws_patch_bytes=5_000, param_watchers=2000))
    cand["meta"]["patch_counting"] = PATCH_COUNTING
    checks = evaluate(base, cand)
    statuses = _statuses(checks)
    assert statuses[("a", "bokeh_patches")] == statuses[("a", "ws_patch_bytes")] == RECOUNTED
    assert [c.metric for c in regressions(checks)] == ["param_watchers"]
    notes = uncompared(base, cand)
    assert any("not gated" in note for note in notes)
    assert "not gated" in to_markdown(checks, base["meta"], cand["meta"], notes=notes)

    base["meta"]["patch_counting"] = PATCH_COUNTING
    checks = evaluate(base, cand)
    assert {c.metric for c in regressions(checks)} == {
        "bokeh_patches",
        "ws_patch_bytes",
        "param_watchers",
    }
    assert uncompared(base, cand) == []

    del cand["meta"]["patch_counting"]
    assert _statuses(evaluate(base, cand))[("a", "bokeh_patches")] == RECOUNTED
    assert any("not gated" in note for note in uncompared(base, cand))


def test_gate_summary_lists_the_scenarios_it_did_not_compare(bench, tmp_path):
    base, cand = tmp_path / "base.json", tmp_path / "cand.json"
    base.write_text(json.dumps(_run(_entry("a"), _entry("b"), _entry("c"))), encoding="utf-8")
    cand.write_text(
        json.dumps(_run(_entry("a"), {"name": "b", "skipped": "no pydantic-ai"})), encoding="utf-8"
    )
    summary = tmp_path / "summary.md"
    assert bench.main(["--compare", str(base), str(cand), "--markdown", str(summary)]) == 0
    text = summary.read_text(encoding="utf-8")
    assert "- b: skipped in this run (no pydantic-ai)" in text
    assert "- c: not in this run" in text


def test_gate_cli_writes_the_summary_and_fails_unless_acknowledged(bench, tmp_path):
    base, cand = tmp_path / "base.json", tmp_path / "cand.json"
    base.write_text(json.dumps(_run(_entry("a"))), encoding="utf-8")
    cand.write_text(json.dumps(_run(_entry("a", bokeh_patches=150))), encoding="utf-8")
    summary = tmp_path / "summary.md"
    args = ["--compare", str(base), str(cand), "--markdown", str(summary)]
    assert bench.main(args) == 0
    assert bench.main([*args, "--fail-on-regression"]) == 1
    text = summary.read_text(encoding="utf-8")
    assert "**1 regression**" in text
    assert "| a | bokeh_patches | 100 | 150 | +50.0% | +10% |" in text
    assert "❌ 100 → 150 (+50.0%)" in text
    assert bench.main([*args, "--fail-on-regression", "--acknowledge"]) == 0
    assert "acknowledged by the `benchmark-ok` label" in summary.read_text(encoding="utf-8")

    cand.write_text(json.dumps(_run(_entry("a"))), encoding="utf-8")
    assert bench.main([*args, "--fail-on-regression"]) == 0
    assert "**No regressions**" in summary.read_text(encoding="utf-8")
