# FlowDash Performance and Memory Benchmarks

Reproducible latency, memory and work-count benchmarks for `panel-flowdash`, run in CI on every PR that touches the code and nightly on main.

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
10. `agent_turn_fake_model`: One assistant turn of the default agent (`create_agent`) on a 12-node dashboard, whose scripted `FunctionModel` reads the dashboard and makes the five edits a model would for "chart the orders above 150 next to the KPIs". It records the model requests, tool calls and errors, the tools offered and the bytes of their schemas and of the instructions, and the prompt tokens of the whole turn, estimated at four bytes a token of everything sent to the model. Needs pydantic-ai (the `agent` extra).
11. `climate_example_session`: The climate example end to end, as `flowdash serve examples/climate` serves it: a session opens the City Climate dashboard, filters it to Berlin and opens its report.
12. `browser_dashboard_load`: The served climate dashboard loaded in headless Chromium until its three charts and the map have drawn, with the bytes the page's websocket received and sent. Needs Playwright and its Chromium (the `test-ui` environment).

The documents of scenarios that interact with a rendered dashboard are treated as sent to a connected browser, so Panel dispatches their changes as patches as it does in a live session.

## Usage

```bash
# Quick run (small datasets, in-process memory), as CI runs it on a PR
pixi run -e test-ui compile
PYTHONHASHSEED=0 pixi run -e test-ui python benchmarks/run_benchmarks.py --quick --repeats 3 --output quick.json

# Full run with subprocess-isolated Peak RSS, as CI runs it nightly
pixi run -e test-ui python benchmarks/run_benchmarks.py --output full.json

# Only some scenarios (substrings, comma separated), with cProfile hotspots
pixi run -e test-ui python benchmarks/run_benchmarks.py --quick --filter hydrate,agent --profile

# Compare two runs: a text table, plus the gate's Markdown summary and exit code
pixi run -e test-ui python benchmarks/run_benchmarks.py --compare base.json cand.json --markdown summary.md --fail-on-regression
```

The `test-ui` environment has every optional dependency; in another environment the agent and browser scenarios are skipped with the reason.

## Metrics

Timings and memory:

- `median_ms`, `p95_ms`, `min_ms`, `iqr_ms`: Wall-clock execution latency across timed repeats (excluding 1 warm-up run).
- `run_peak_rss_mb`, `run_peak_growth_mb`: The peak RSS reached during one measured run, and how far it rose above the RSS just before the run. On Linux the kernel's `VmHWM` is reset before the run (`/proc/self/clear_refs`), so the peak is exact. On macOS and Windows the process high-water mark can't be reset: if the run raises it, that new mark is used, otherwise a thread samples the RSS every 2 ms, which can miss very short spikes. `run_peak_method` says which applied (`vmhwm`, `process_peak` or `sampled`).
- `peak_rss_mb`: The whole-process high-water mark (`ru_maxrss` on Linux and macOS, `PeakWorkingSetSize` on Windows). It includes imports, setup and the warm-up run, so it bounds the run's memory from above but can't show a regression smaller than the setup peak. In full mode each case measures memory in its own subprocess; with `--no-isolate-memory` (the default with `--quick`) it only grows from case to case, so the table prints `-`.
- `rss_delta_mb`, `retained_rss_mb`: RSS after the run, and after its cleanup and `gc.collect()`, relative to the RSS before it.
- `py_peak_mb`, `py_retained_kb`: Python heap peak and net retained KiB after `gc.collect()` via `tracemalloc`.

Counters (`counters` in the JSON), counted over the run whose RSS is measured by `bench_counters.CounterProbe`:

- `bokeh_patches`, `ws_patch_bytes`: The `PATCH-DOC` messages a Bokeh server sends the browser for the run's document changes, one per change, and their bytes on the websocket (content, metadata and binary buffers). Only changes after a client connects count, and the models the client already has are sent as references, as in a live session.
- `param_watchers`: Param watcher calls.
- `node_executions`: Evaluations of the output methods of dashboard nodes, and calls of function components' bodies when their nodes are placed.
- `queries`: Reads of `Queryable` data (`to_frame`, `distinct_values`, `column_span`, `apply_filters`) plus the SQL statements of the SQLite asset store, also reported apart as `queryable_reads` and `store_statements`.
- `bokeh_models_created`, `parameterized_created`: Bokeh models and Param objects constructed.

Each scenario also reports its own metrics (`metrics`), such as the Bokeh models and JSON bytes of the documents it builds, the agent's tokens and the browser's websocket bytes. The deterministic ones it lists in `gated` are compared like counters.

If the platform doesn't give the RSS or the peak, the run stops with a `MemoryReadError` rather than reporting zeros. `--compare` refuses runs with a different workload (`--quick` or seed), and shows `n/a` for a measurement a run doesn't have.

## Reading the CI results

`.github/workflows/benchmarks.yml` runs the quick suite on every PR touching `src/`, `benchmarks/` or the climate example and on every push to main, and both suites nightly on main. Each run fetches the latest results of the same suite from main, uploaded as the `benchmarks-quick-main` or `benchmarks-full-main` workflow artifact, and writes the comparison to the job summary: the regressions, then every scenario's median, Python heap peak and counters as `main → PR (change)`.

A PR fails when:

- a counter, or a gated scenario metric, rises more than 10% (and by more than 2; the agent's `tool_errors` fails on any rise), or
- a median time rises more than 40% beyond the noise, the larger spread of the two runs' repeats (slowest minus fastest, at least 5 ms), or the Python heap peak rises more than 40% beyond 1 MB.

Counters count work rather than time it, so they are the same on every machine and from run to run (within a patch or a model, where a scenario awaits the event loop) and gate strictly. Timings vary between shared runners and are only compared leniently. How much a run grows the RSS (`run_peak_growth_mb`) and the browser's load time are known to be noisy: they're reported, marked ⚠️ when more than 40% beyond the limit (10 MB of noise for the RSS), but never fail. The other RSS readings only appear in the local `--compare` table. Scenarios that one of the runs skipped or doesn't have are listed as not compared.

When a regression is intended, say a feature that sends more patches, add the `benchmark-ok` label to the PR and re-run the failed job. The comparison reads the PR's labels when it runs, reports the regressions as acknowledged and passes. Adding or removing labels doesn't start a run by itself. Once the PR merges, the push to main uploads the new baseline.

## Updating baselines

Baselines update themselves: every run on main uploads its results as the next baseline, kept for 90 days, and the nightly run keeps one fresh even when nothing merges. To replace one by hand, for instance after a runner image change shifted the timings, run the workflow on main with *Run workflow* (`workflow_dispatch`), which runs both suites and uploads both baselines.

To compare locally against main, download a baseline with `gh run download <run-id> -n benchmarks-quick-main`, or run the suite on a checkout of main, then `--compare` it with your run. Counters from your machine match CI's only in the same environment: compare runs from one machine.

`tests/test_benchmarks.py` runs every scenario twice in quick mode and `tests/ui/test_ui_benchmarks.py` the browser one, so a refactor of the internals they use fails the tests rather than the next benchmark run.
