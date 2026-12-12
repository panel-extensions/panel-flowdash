# FlowDash Performance and Memory Benchmarks

Reproducible latency, CPU profile, and peak memory benchmark suite for `panel-flowdash`.

## Scenarios

1. `store_list_200`: Listing, filtering, and indexing 200 stored assets (dashboards, reports, chats) in `AssetStore` plus `Launcher` and `CommandPaletteController` index refresh.
2. `app_shell_cold_session`: Constructing a headless `FlowDashApp` session routed to Home/Browse against a 200-asset store, building the Bokeh `Document` root with the launcher's cards, and serializing `doc.to_json()`.
3. `hydrate_medium_dashboard`: Hydrating a 12-node dashboard with 6 laid-out views (sources, global filter, transforms, Vega-Lite charts, Tabulator tables, KPIs) in view mode, building its Bokeh `Document`, and serializing JSON.
4. `hydrate_large_dashboard`: Hydrating a 54-node multi-fanout DAG dashboard with 22 laid-out views in view mode, building its Bokeh `Document`, and serializing JSON.
5. `global_filter_propagate`: Propagating a categorical and a date range global filter across a multi-view dashboard mounted in view mode on a live Bokeh `Document`, to both pandas and `NarwhalsQueryable` inputs.
6. `editor_mode_and_surface_switch`: Toggling `view` and `edit` modes, switching between Layout, Dataflow and Dataflow beside (`split`), and switching `workspace` / `report` / `explore` surfaces on an attached `Document`.
7. `editor_node_selection`: Selecting 10 distinct nodes sequentially in edit mode (measuring inspector and `SpecEditor` / code panel rebuild cost and memory retention).
8. `authoring_ops_and_history`: Executing `LiveDashboardOps` (`add_node`, `connect`, `set_config`, `place_tile`) with uncoalesced history snapshots and YAML model diffing on a 40-node dashboard, opened in a fresh store and app session before every run.
9. `report_render_20_blocks`: Hydrating and rendering a 20-block report (live `{{...}}` Markdown templates plus KPI, chart, and table blocks) in view and edit modes.

## Usage

```bash
# Quick smoke run (small datasets, 2 repeats, in-process memory)
pixi run -e test-314 python benchmarks/run_benchmarks.py --quick

# Full baseline with subprocess-isolated Peak RSS and JSON output
pixi run -e test-314 python benchmarks/run_benchmarks.py --repeats 5 --output baseline.json

# Profile specific benchmarks with cProfile hotspots
pixi run -e test-314 python benchmarks/run_benchmarks.py --filter hydrate --profile

# Compare two JSON runs (latency + Peak RSS + Python heap peak)
pixi run -e test-314 python benchmarks/run_benchmarks.py --compare baseline.json candidate.json
```

## Metrics Recorded

- `median_ms`, `p95_ms`, `min_ms`, `iqr_ms`: Wall-clock execution latency across timed repeats (excluding 1 warm-up run).
- `run_peak_rss_mb`, `run_peak_growth_mb`: The peak RSS reached during one measured run, and how far it rose above the RSS just before the run. These attribute memory to the operation. On Linux the kernel's `VmHWM` is reset before the run (`/proc/self/clear_refs`), so the peak is exact. On macOS and Windows the process high-water mark can't be reset: if the run raises it, that new mark is used, otherwise a thread samples the RSS every 2 ms, which can miss very short spikes. `run_peak_method` says which applied (`vmhwm`, `process_peak` or `sampled`).
- `peak_rss_mb`: The whole-process high-water mark (`ru_maxrss` on Linux and macOS, `PeakWorkingSetSize` on Windows). It includes imports, setup and the warm-up run, so it bounds the run's memory from above but can't show a regression smaller than the setup peak. In full mode each case measures memory in its own subprocess; with `--no-isolate-memory` (the default with `--quick`) it only grows from case to case, so the table prints `-`.
- `rss_delta_mb`, `retained_rss_mb`: RSS after the run, and after its cleanup and `gc.collect()`, relative to the RSS before it. Scenarios that need a fresh fixture per run prepare it before the first reading, never between the run and the retention reading.
- `py_peak_mb`, `py_retained_kb`: Python heap peak and net retained KiB after `gc.collect()` via `tracemalloc`.
- Domain metrics: `bokeh_models` where a Bokeh `Document` is built and `doc_json_bytes` where the scenario serializes it; the Vega plots, Tabulators and grid tiles mounted in the dashboard documents; the rows reaching pandas and Queryable inputs under the global filter.

If the platform doesn't give the RSS or the peak, the run stops with a `MemoryReadError` rather than reporting zeros. `--compare` refuses runs with a different workload (`--quick` or seed), and shows `n/a` for a measurement a run doesn't have, including the process peak of a run that wasn't memory-isolated.

`tests/test_benchmarks.py` runs every scenario once in quick mode, so a refactor of the internals they use fails CI rather than the next benchmark run.
