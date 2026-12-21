"""Reproducible performance and memory benchmark suite for panel-flowdash.

Exercises core FlowDash workflows end to end with deterministic synthetic
data, including SQLite store listing, app shell cold session construction,
medium and large dashboard hydration plus Bokeh Document serialization, global
filter propagation (categorical and date range, pandas and NarwhalsQueryable),
editor mode and surface switching, sequential node selection across the
inspector and SpecEditor, authoring operations with history snapshots,
20-block report rendering in view and edit modes, one assistant turn with a
scripted model, the climate example end to end, and the climate dashboard
loading in headless Chromium.

Next to the timings and memory each case counts its work (Bokeh patches and
their websocket bytes, param watcher calls, node executions, queries and
objects created, see ``bench_counters``), which CI gates strictly against the
latest run on main (see ``bench_gate`` and README.md).

Usage:
    python benchmarks/run_benchmarks.py --output fd-baseline.json
    python benchmarks/run_benchmarks.py --quick
    python benchmarks/run_benchmarks.py --filter hydrate --profile
    python benchmarks/run_benchmarks.py --compare baseline.json candidate.json
    python benchmarks/run_benchmarks.py --compare base.json cand.json --markdown summary.md --fail-on-regression
"""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import ctypes
import ctypes.util
import datetime as dt
import gc
import io
import json
import math
import os
import pathlib
import pstats
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import typing as t
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass

try:
    import resource
except ImportError:  # Windows
    resource = None

# Ensure local checkout imports cleanly when invoked directly as a script.
_BENCH_DIR = pathlib.Path(__file__).resolve().parent
_REPO_ROOT = _BENCH_DIR.parent
_SRC_ROOT = _REPO_ROOT / "src"
if _SRC_ROOT.is_dir() and str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))
if str(_BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCH_DIR))
# pydantic-ai prints a banner on an agent's first run.
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

import bench_gate
import numpy as np
import pandas as pd
import panel as pn
import param
from bench_counters import CounterProbe
from bokeh.core.json_encoder import serialize_json
from bokeh.document import Document
from panel.io.document import _cleanup_doc
from panel.io.state import set_curdoc
from panel.viewable import Viewer

import panel_flowdash
from panel_flowdash import (
    FlowDash,
    NarwhalsQueryable,
    Queryable,
    SpecSetting,
    register,
)
from panel_flowdash.agent.live import LiveDashboardOps
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    REPORT_KIND,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import Project
from panel_flowdash.registry import RegistryEntry
from panel_flowdash.spec_settings import problems
from panel_flowdash.turns import AssetTurn
from panel_flowdash.ui.command_palette import CommandPaletteController
from panel_flowdash.ui.launcher import Launcher

# ---------------------------------------------------------------------------
# Process RSS & memory measurement helpers
# ---------------------------------------------------------------------------

if sys.platform == "darwin":

    class _TimeValueT(ctypes.Structure):
        _fields_ = [("seconds", ctypes.c_int32), ("microseconds", ctypes.c_int32)]

    class _MachTaskBasicInfo(ctypes.Structure):
        _fields_ = [
            ("virtual_size", ctypes.c_uint64),
            ("resident_size", ctypes.c_uint64),
            ("resident_size_max", ctypes.c_uint64),
            ("user_time", _TimeValueT),
            ("system_time", _TimeValueT),
            ("policy", ctypes.c_int32),
            ("suspend_count", ctypes.c_int32),
        ]

elif sys.platform == "win32":
    from ctypes import wintypes

    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    def _windows_memory_counters() -> _ProcessMemoryCounters | None:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        get_info = kernel32.K32GetProcessMemoryInfo
        get_info.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        get_info.restype = wintypes.BOOL
        if not get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return None
        return counters


_MIB = 1024.0 * 1024.0


class MemoryReadError(RuntimeError):
    """The platform didn't give the process's memory, so no memory metric can be trusted."""


def read_rss_mb() -> float:
    """Return current process resident set size (RSS) in MiB, raising MemoryReadError if unavailable."""
    if sys.platform == "darwin":
        libc_path = ctypes.util.find_library("c")
        if libc_path:
            try:
                libc = ctypes.CDLL(libc_path)
            except OSError:
                libc = None
            if libc is not None:
                info = _MachTaskBasicInfo()
                count = ctypes.c_uint32(ctypes.sizeof(info) // 4)
                task = libc.mach_task_self()
                kr = libc.task_info(task, 20, ctypes.byref(info), ctypes.byref(count))
                if kr == 0:
                    return float(info.resident_size) / _MIB
        try:
            out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True)
            return float(out.strip()) / 1024.0
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            raise MemoryReadError(f"Neither task_info nor ps gave the RSS: {exc}") from exc
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/statm", encoding="utf-8") as fh:
                resident_pages = int(fh.read().split()[1])
        except (OSError, IndexError, ValueError) as exc:
            raise MemoryReadError(f"Could not read the RSS from /proc/self/statm: {exc}") from exc
        return float(resident_pages * os.sysconf("SC_PAGE_SIZE")) / _MIB
    if sys.platform == "win32":
        counters = _windows_memory_counters()
        if counters is None:
            raise MemoryReadError("K32GetProcessMemoryInfo failed to give the working set")
        return float(counters.WorkingSetSize) / _MIB
    raise MemoryReadError(f"Reading the RSS isn't supported on {sys.platform}")


def read_peak_rss_mb() -> float:
    """Return the whole-process peak RSS in MiB since the process started, raising MemoryReadError if unavailable."""
    if sys.platform == "win32":
        counters = _windows_memory_counters()
        if counters is None:
            raise MemoryReadError("K32GetProcessMemoryInfo failed to give the peak working set")
        return float(counters.PeakWorkingSetSize) / _MIB
    if resource is None:
        raise MemoryReadError(f"Reading the peak RSS isn't supported on {sys.platform}")
    ru = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    # ru_maxrss is in bytes on macOS and KiB on Linux.
    divisor = _MIB if sys.platform == "darwin" else 1024.0
    return ru / divisor


def _reset_linux_hwm() -> bool:
    """Reset the kernel's ``VmHWM`` to the current RSS; False where that isn't possible."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        with open("/proc/self/clear_refs", "w", encoding="utf-8") as fh:
            fh.write("5")
    except OSError:
        return False
    return True


def _read_linux_hwm_mb() -> float | None:
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return float(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None


class RunPeakTracker:
    """Track the peak RSS reached while a block runs, excluding earlier setup and imports.

    The process high-water mark (``ru_maxrss``) can't be reset and usually
    comes from imports or setup. On Linux the kernel's ``VmHWM`` is reset
    before the run and read after it, which is exact. Elsewhere a thread samples
    the RSS every ``interval`` seconds; if the run pushes the process
    high-water mark up, that new mark is the exact run peak, otherwise the
    largest sample is used, which can miss spikes shorter than the interval.
    A failed read raises MemoryReadError on exit rather than giving a peak of 0.
    """

    def __init__(self, interval: float = 0.002):
        self.interval = interval
        self.method = "sampled"
        self.peak_mb = 0.0
        self._samples_max = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwm_before = 0.0
        self._error: MemoryReadError | None = None

    def _sample(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self._samples_max = max(self._samples_max, read_rss_mb())
            except MemoryReadError as exc:
                self._error = exc
                return

    def __enter__(self) -> RunPeakTracker:
        """Reset VmHWM, or start sampling the RSS."""
        if _reset_linux_hwm() and _read_linux_hwm_mb() is not None:
            self.method = "vmhwm"
            return self
        self._hwm_before = read_peak_rss_mb()
        self._samples_max = read_rss_mb()
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Read VmHWM, or stop sampling and settle on the run's peak."""
        if self.method == "vmhwm":
            peak = _read_linux_hwm_mb()
            if peak is None:
                raise MemoryReadError("VmHWM was readable before the run but not after it")
            self.peak_mb = peak
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        if self._error is not None:
            raise self._error
        self._samples_max = max(self._samples_max, read_rss_mb())
        hwm_after = read_peak_rss_mb()
        if hwm_after > self._hwm_before:
            self.method = "process_peak"
            self.peak_mb = hwm_after
        else:
            self.peak_mb = self._samples_max


# ---------------------------------------------------------------------------
# Headless Bokeh / Panel environment helpers
# ---------------------------------------------------------------------------


@contextmanager
def session_doc(doc: Document, pathname: str | None = None, search: str = ""):
    """Make *doc* the current document and, given a *pathname*, route its own location there.

    Under ``set_curdoc`` Panel gives each Document its own ``pn.state.location``,
    so the route has to be set there, before the app reads it.
    """
    with set_curdoc(doc):
        if pathname is not None:
            pn.state.location.param.update(pathname=pathname, search=search)
        yield doc


def _client_receives(_event: t.Any) -> None:
    """Stand in for the browser of a session the document was sent to."""


def connect_client(doc: Document) -> None:
    """Treat *doc* as sent to a connected client from now on, as a served session is.

    Panel drops the changes held on a document no client has received, since
    the client gets the whole document when it connects. Subscribing to its
    changes makes Panel dispatch them as patches instead, so interactions on
    a document cost what they cost in a live session and the counters see
    the patches a browser would receive.

    The client has also received every model the document holds, as a
    ``PULL-DOC-REPLY`` would send it, so the patches refer to those models by
    id rather than serializing them again.
    """
    doc.models.flush_synced()
    doc.on_change(_client_receives)


def _sync_client(ctx: dict[str, t.Any]) -> None:
    """Mark the models of the case's connected document as received by its client.

    A live session serializes every patch, and with it syncs each model it
    sends. The uncounted runs (warm-up, timed repeats, the heap pass) never
    serialize theirs, so the models they added would otherwise be sent in
    full by the next counted run, and its ``ws_patch_bytes`` would depend on
    how many runs came before it.
    """
    doc = ctx.get("doc")
    if isinstance(doc, Document) and doc.callbacks._change_callbacks:
        doc.models.flush_synced()


def serialize_document(doc: Document) -> tuple[int, int]:
    """Serialize *doc* via Bokeh's JSON encoder and return ``(model_count, byte_size)``."""
    # Document.to_json() flushes _new_models as if a client had pulled the
    # document. Restore them so a CounterProbe that serializes its buffered
    # patches afterwards still sends the models added since in full.
    pending = set(doc.models._new_models)
    try:
        payload = serialize_json(doc.to_json())
    finally:
        doc.models._new_models |= pending
    return len(doc.models), len(payload.encode("utf-8"))


def count_models(doc: Document) -> dict[str, int]:
    """Count the Vega plots, Tabulators and grid tiles mounted in *doc*."""
    counts = {"n_vega_plots": 0, "n_tabulators": 0, "n_tile_grids": 0, "n_grid_tiles": 0}
    for model in doc.models:
        name = type(model).__name__
        if name == "VegaPlot":
            counts["n_vega_plots"] += 1
        elif name == "DataTabulator":
            counts["n_tabulators"] += 1
        elif name.rstrip("0123456789") == "TileGrid":
            counts["n_tile_grids"] += 1
        elif name.rstrip("0123456789") == "Tile":
            counts["n_grid_tiles"] += 1
    return counts


def dispose_doc(doc: Document | None) -> None:
    """Destroy *doc* the way Panel does at session end, removing its views from ``pn.state``."""
    if doc is None:
        return
    pn.state._onload.pop(doc, None)
    pn.state._extensions_.pop(doc, None)
    _cleanup_doc(doc)


# ---------------------------------------------------------------------------
# Deterministic synthetic data & benchmark components
# ---------------------------------------------------------------------------

_REGIONS = ("North", "South", "East", "West", "Central")
_SEGMENTS = ("Enterprise", "SMB", "Consumer", "Public")
_STATUSES = ("Active", "Trial", "Churned")
_CATEGORIES = tuple(f"Cat-{i:02d}" for i in range(12))

_DATAFRAME_CACHE: dict[tuple[int, int], pd.DataFrame] = {}


def make_synthetic_dataframe(rows: int = 50_000, seed: int = 42) -> pd.DataFrame:
    """Build or return a deterministic synthetic tabular DataFrame."""
    key = (rows, seed)
    if key in _DATAFRAME_CACHE:
        return _DATAFRAME_CACHE[key]
    rng = np.random.default_rng(seed)
    order_id = np.arange(rows, dtype=np.int64)
    region = rng.choice(_REGIONS, size=rows)
    segment = rng.choice(_SEGMENTS, size=rows)
    status = rng.choice(_STATUSES, size=rows)
    category = rng.choice(_CATEGORIES, size=rows)
    years = rng.integers(2020, 2026, size=rows, dtype=np.int64)
    day_offsets = rng.integers(0, 1460, size=rows, dtype=np.int64)
    base_date = np.datetime64("2022-01-01", "ns")
    order_date = base_date + day_offsets.astype("timedelta64[D]")
    revenue = np.round(rng.lognormal(6.5, 0.85, size=rows), 2)
    cost = np.round(revenue * rng.uniform(0.35, 0.82, size=rows), 2)
    units = rng.integers(1, 45, size=rows, dtype=np.int64)
    df = pd.DataFrame(
        {
            "order_id": order_id,
            "region": region,
            "segment": segment,
            "status": status,
            "category": category,
            "year": years,
            "order_date": pd.to_datetime(order_date),
            "revenue": revenue,
            "cost": cost,
            "units": units,
        }
    )
    _DATAFRAME_CACHE[key] = df
    return df


_CHART_SPEC_SETTINGS = [
    SpecSetting(
        "mark",
        label="Mark",
        widget="radio",
        options={"Bar": "bar", "Line": "line", "Point": "point"},
        group="Chart",
    ),
    SpecSetting("encoding.x.field", label="X", widget="select", choices="columns", of="data"),
    SpecSetting("encoding.y.field", label="Y", widget="select", choices="columns", of="data"),
    SpecSetting(
        "encoding.x.type",
        label="X type",
        widget="select",
        options=["nominal", "ordinal", "quantitative", "temporal"],
    ),
    SpecSetting(
        "encoding.y.type",
        label="Y type",
        widget="select",
        options=["nominal", "ordinal", "quantitative", "temporal"],
    ),
    SpecSetting("title", label="Chart Title", group="Labels"),
    SpecSetting("width", label="Width", widget="integer", group="Size"),
]


def _check_chart_spec(config: dict, _inputs: dict) -> list[str]:
    """Validate spec dictionary against declared SpecSetting entries."""
    return problems(config.get("spec") or {}, _CHART_SPEC_SETTINGS)


_DEFAULT_CHART_SPEC: dict[str, t.Any] = {
    "mark": "bar",
    "encoding": {
        "x": {"field": "region", "type": "nominal"},
        "y": {"field": "revenue", "type": "quantitative"},
    },
    "title": "Revenue Breakdown",
}


def build_benchmark_registry(rows: int) -> dict[str, RegistryEntry]:
    """Construct an isolated component registry bound to a deterministic dataset."""

    @register(
        component=True,
        page=False,
        title="Dataset Source",
        icon="database",
        description="Provides the synthetic orders table.",
        tags=["source"],
        config=["dataset_key", "limit"],
        provides=[{"key": "data", "type": "DataFrame"}],
        default_size={"width": 320, "height": 140},
    )
    class DatasetSource(Viewer):
        """Synthetic tabular data source component."""

        dataset_key = param.String(default="orders", doc="Logical table key.")
        limit = param.Integer(default=rows, bounds=(1, 500_000), doc="Maximum rows published.")

        @param.output(param.DataFrame)
        @param.depends("dataset_key", "limit")
        def data(self):
            df = make_synthetic_dataframe(rows=rows)
            return df.iloc[: self.limit].copy()

        def __panel__(self):
            return pn.pane.Markdown(f"Source `{self.dataset_key}` ({self.limit:,} rows)")

    @register(
        component=True,
        page=False,
        title="Queryable Source",
        icon="table_view",
        description="Publishes a NarwhalsQueryable handle for push-down filtering.",
        tags=["source"],
        config=["dataset_key", "limit"],
        provides=[{"key": "queryable", "type": "Queryable"}],
        default_size={"width": 320, "height": 140},
    )
    class QueryableSource(Viewer):
        """Synthetic NarwhalsQueryable source component."""

        dataset_key = param.String(default="orders_q", doc="Logical queryable key.")
        limit = param.Integer(default=rows, bounds=(1, 500_000), doc="Row cap.")

        @param.output(param.ClassSelector(class_=Queryable))
        @param.depends("dataset_key", "limit")
        def queryable(self):
            df = make_synthetic_dataframe(rows=rows).iloc[: self.limit]
            return NarwhalsQueryable(df)

        def __panel__(self):
            return pn.pane.Markdown(f"Queryable `{self.dataset_key}`")

    @register(
        component=True,
        page=False,
        sidebar=True,
        title="Region Picker",
        icon="place",
        description="Select a region or all regions.",
        tags=["widget", "filter"],
        config=["initial_region"],
    )
    class RegionControl(Viewer):
        """Sidebar/top control selecting a categorical region value."""

        data = param.DataFrame(default=None, allow_None=True, doc="Upstream data for options.")
        initial_region = param.String(default="All", doc="Initial region selection.")
        region = param.Selector(
            default="All",
            objects=["All", *_REGIONS],
            metadata={"flowdash": {"output": True, "label": "Region"}},
        )

        def __init__(self, **params):
            super().__init__(**params)
            if self.initial_region in self.param.region.objects:
                self.region = self.initial_region

        @param.depends("data", watch=True)
        def _sync_options(self):
            if self.data is not None and "region" in self.data:
                opts = ["All", *sorted(map(str, self.data["region"].unique()))]
                self.param.region.objects = opts
                if self.region not in opts:
                    self.region = "All"

        def __panel__(self):
            return pn.ui.Select.from_param(
                self.param.region,
                label="Region",
                sizing_mode="stretch_width",
            )

    @register(
        component=True,
        page=False,
        title="Filter Transform",
        icon="filter_alt",
        description="Filters rows by region and minimum revenue.",
        tags=["transform", "filter"],
        requires=[
            {"key": "data", "type": "DataFrame", "label": "Data"},
            {"key": "region", "type": "str", "label": "Region", "required": False},
        ],
        provides=[
            {"key": "filtered", "type": "DataFrame"},
            {"key": "summary_total", "type": "float"},
            {"key": "row_count", "type": "int"},
        ],
        config=["field", "min_revenue"],
        default_size={"width": 320, "height": 120},
    )
    class FilterTransform(Viewer):
        """DataFrame filter transform publishing filtered rows and summary scalars."""

        data = param.DataFrame(default=None, allow_None=True)
        region = param.String(default="All", allow_None=True)
        field = param.String(default="revenue", doc="Numeric threshold column.")
        min_revenue = param.Number(default=0.0, bounds=(0.0, 1_000_000.0))

        def _filtered_df(self) -> pd.DataFrame | None:
            df = self.data
            if df is None:
                return None
            out = df
            if self.region and self.region != "All" and "region" in out.columns:
                out = out[out["region"] == self.region]
            if self.min_revenue and self.field in out.columns:
                out = out[out[self.field] >= self.min_revenue]
            return out

        @param.output(param.DataFrame)
        @param.depends("data", "region", "field", "min_revenue")
        def filtered(self):
            return self._filtered_df()

        @param.output(param.Number)
        @param.depends("data", "region", "field", "min_revenue")
        def summary_total(self):
            df = self._filtered_df()
            if df is None or df.empty:
                return 0.0
            return float(df["revenue"].sum())

        @param.output(param.Integer)
        @param.depends("data", "region", "field", "min_revenue")
        def row_count(self):
            df = self._filtered_df()
            return 0 if df is None else len(df)

        def __panel__(self):
            return pn.pane.Markdown(
                pn.bind(
                    lambda *_: f"Filtered rows: **{self.row_count():,}**",
                    self.param.data,
                    self.param.region,
                    self.param.field,
                    self.param.min_revenue,
                )
            )

    @register(
        component=True,
        page=False,
        title="Aggregate Transform",
        icon="functions",
        description="Groups rows and emits summary table and scalar metrics.",
        tags=["transform"],
        requires=[{"key": "data", "type": "DataFrame"}],
        provides=[
            {"key": "summary", "type": "DataFrame"},
            {"key": "headline", "type": "float"},
            {"key": "stats", "type": "any"},
        ],
        config=["group_col", "metric_col", "query_expr"],
        default_size={"width": 320, "height": 120},
    )
    class AggregateTransform(Viewer):
        """Aggregation transform with both DataFrame and dict/scalar outputs."""

        data = param.DataFrame(default=None, allow_None=True)
        group_col = param.String(default="region", doc="Grouping column.")
        metric_col = param.String(default="revenue", doc="Metric column.")
        query_expr = param.String(
            default="SELECT region, SUM(revenue) AS total FROM orders GROUP BY 1",
            metadata={"flowdash": {"widget": "code", "language": "sql"}},
        )

        def _summary_df(self) -> pd.DataFrame | None:
            df = self.data
            if df is None or df.empty:
                return None
            grp = self.group_col if self.group_col in df.columns else df.columns[0]
            met = self.metric_col if self.metric_col in df.columns else "revenue"
            return df.groupby(grp, observed=True)[met].agg(["sum", "mean", "count"]).reset_index()

        @param.output(param.DataFrame)
        @param.depends("data", "group_col", "metric_col")
        def summary(self):
            return self._summary_df()

        @param.output(param.Number)
        @param.depends("data", "group_col", "metric_col")
        def headline(self):
            df = self.data
            if df is None or df.empty or self.metric_col not in df.columns:
                return 0.0
            return float(df[self.metric_col].sum())

        @param.output(param.Dict)
        @param.depends("data", "group_col", "metric_col")
        def stats(self):
            s = self._summary_df()
            if s is None or s.empty:
                return {"top_region": "N/A", "total": 0.0, "groups": 0}
            idx = int(s["sum"].idxmax())
            return {
                "top_region": str(s.iloc[idx, 0]),
                "total": float(s["sum"].sum()),
                "groups": len(s),
            }

        def __panel__(self):
            return pn.pane.Markdown(f"Aggregate by `{self.group_col}`")

    @register(
        component=True,
        page=False,
        title="Vega Chart",
        icon="bar_chart",
        description="Vega-Lite chart backed by aggregated rows and curated spec.",
        tags=["view", "chart"],
        requires=[{"key": "data", "type": "DataFrame"}],
        config=["title", "spec"],
        check_config=_check_chart_spec,
        default_size={"width": 560, "height": 320},
        min_size={"width": 280, "height": 220},
    )
    class VegaChartView(Viewer):
        """Vega-Lite view with curated SpecSetting field for SpecEditor."""

        data = param.DataFrame(default=None, allow_None=True)
        title = param.String(default="Revenue Chart")
        spec = param.Dict(
            default=dict(_DEFAULT_CHART_SPEC),
            metadata={"flowdash": {"widget": "spec", "settings": _CHART_SPEC_SETTINGS}},
        )

        @param.depends("data", "spec", "title")
        def _vega_spec(self):
            df = self.data
            spec = dict(self.spec or _DEFAULT_CHART_SPEC)
            enc = dict(spec.get("encoding") or _DEFAULT_CHART_SPEC["encoding"])
            x_field = (enc.get("x") or {}).get("field", "region")
            y_field = (enc.get("y") or {}).get("field", "revenue")
            if df is None or df.empty:
                values: list[dict[str, t.Any]] = []
            elif x_field in df.columns and y_field in df.columns:
                grouped = df.groupby(x_field, observed=True)[y_field].sum().reset_index().head(25)
                values = grouped.to_dict(orient="records")
            else:
                values = []
            return {
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"values": values},
                "mark": spec.get("mark", "bar"),
                "encoding": enc,
                "width": "container",
                "height": 220,
            }

        def __panel__(self):
            return pn.Column(
                pn.ui.Typography(self.param.title, variant="subtitle2", margin=(6, 10, 0, 10)),
                pn.pane.Vega(
                    self._vega_spec,
                    sizing_mode="stretch_both",
                    margin=(0, 8, 8, 8),
                ),
                sizing_mode="stretch_both",
            )

    @register(
        component=True,
        page=False,
        title="Data Table",
        icon="table_chart",
        description="Paginated Tabulator view with dynamic column choices.",
        tags=["view", "table"],
        requires=[{"key": "data", "type": "DataFrame"}],
        config=["title", "columns", "page_size"],
        default_size={"width": 560, "height": 340},
        min_size={"width": 300, "height": 200},
    )
    class TabulatorView(Viewer):
        """Tabulator view with flowdash dynamic column choices metadata."""

        data = param.DataFrame(default=None, allow_None=True)
        title = param.String(default="Orders Table")
        columns = param.List(
            default=[],
            item_type=str,
            metadata={"flowdash": {"choices": "columns", "of": "data"}},
        )
        page_size = param.Integer(default=12, bounds=(5, 100))

        @param.depends("data", "columns")
        def _rows(self):
            df = self.data
            if df is None:
                return pd.DataFrame()
            if self.columns:
                cols = [c for c in self.columns if c in df.columns]
                if cols:
                    df = df[cols]
            return df.head(150)

        def __panel__(self):
            return pn.Column(
                pn.ui.Typography(self.param.title, variant="subtitle2", margin=(6, 10, 0, 10)),
                pn.widgets.Tabulator(
                    self._rows,
                    pagination="local",
                    page_size=self.param.page_size,
                    show_index=False,
                    disabled=True,
                    layout="fit_columns",
                    sizing_mode="stretch_both",
                    margin=(0, 8, 8, 8),
                ),
                sizing_mode="stretch_both",
            )

    @register(
        component=True,
        page=False,
        title="Queryable View",
        icon="analytics",
        description="Consumes a Queryable input directly via Narwhals push-down.",
        tags=["view", "kpi"],
        requires=[{"key": "queryable", "type": "Queryable"}],
        config=["label"],
        default_size={"width": 300, "height": 130},
        min_size={"width": 200, "height": 110},
    )
    class QueryableView(Viewer):
        """View accepting a Queryable directly without pandas conversion."""

        queryable = param.ClassSelector(class_=Queryable, default=None, allow_None=True)
        label = param.String(default="Push-down Rows")

        def _summary(self, q):
            if q is None:
                return ("0", "waiting for queryable")
            frame = q.to_frame(limit=None)
            return (f"{len(frame):,}", f"{len(frame.columns)} cols via Queryable")

        def __panel__(self):
            return pn.Column(
                pn.ui.Typography(
                    self.param.label,
                    variant="overline",
                    sx={"color": "text.secondary"},
                    margin=(6, 10, 0, 10),
                ),
                pn.ui.Typography(
                    pn.bind(lambda q: self._summary(q)[0], self.param.queryable),
                    variant="h4",
                    margin=(0, 10),
                ),
                pn.ui.Typography(
                    pn.bind(lambda q: self._summary(q)[1], self.param.queryable),
                    variant="caption",
                    margin=(0, 10),
                ),
                margin=0,
            )

    @register(
        component=True,
        page=False,
        title="KPI Card",
        icon="speed",
        description="Headline metric KPI card.",
        tags=["view", "kpi"],
        requires=[{"key": "data", "type": "DataFrame"}],
        config=["label", "metric"],
        default_size={"width": 280, "height": 130},
        min_size={"width": 200, "height": 110},
    )
    class KpiView(Viewer):
        """KPI tile computing a headline statistic from its input DataFrame."""

        data = param.DataFrame(default=None, allow_None=True)
        label = param.String(default="Total Revenue")
        metric = param.Selector(default="revenue_sum", objects=["revenue_sum", "row_count", "avg"])

        def _metric_text(self, df, metric):
            if df is None:
                return ("...", "waiting")
            if df.empty:
                return ("0", "0 rows")
            if metric == "row_count":
                return (
                    f"{len(df):,}",
                    f"{df['region'].nunique() if 'region' in df else 0} regions",
                )
            if metric == "avg":
                val = float(df["revenue"].mean()) if "revenue" in df else 0.0
                return (f"${val:,.1f}", f"across {len(df):,} orders")
            val = float(df["revenue"].sum()) if "revenue" in df else 0.0
            return (f"${val / 1e6:,.2f}M", f"{len(df):,} orders")

        def __panel__(self):
            return pn.Column(
                pn.ui.Typography(
                    self.param.label,
                    variant="overline",
                    sx={"color": "text.secondary"},
                    margin=(6, 10, 0, 10),
                ),
                pn.ui.Typography(
                    pn.bind(
                        lambda d, m: self._metric_text(d, m)[0], self.param.data, self.param.metric
                    ),
                    variant="h4",
                    sx={"fontWeight": 500},
                    margin=(0, 10),
                ),
                pn.ui.Typography(
                    pn.bind(
                        lambda d, m: self._metric_text(d, m)[1], self.param.data, self.param.metric
                    ),
                    variant="caption",
                    sx={"color": "text.secondary"},
                    margin=(0, 10),
                ),
                margin=0,
            )

    @register(
        component=True,
        page=False,
        title="Markdown Note",
        icon="notes",
        description="Rich markdown commentary tile.",
        tags=["view", "text"],
        requires=[{"key": "data", "type": "DataFrame", "required": False}],
        config=["title", "content"],
        default_size={"width": 420, "height": 180},
    )
    class MarkdownView(Viewer):
        """Narrative markdown card component."""

        data = param.DataFrame(default=None, allow_None=True)
        title = param.String(default="Notes")
        content = param.String(default="Summary commentary for executive review.")

        def __panel__(self):
            return pn.pane.Markdown(
                pn.bind(
                    lambda t_val, c_val: f"### {t_val}\n\n{c_val}",
                    self.param.title,
                    self.param.content,
                ),
                margin=(6, 10),
                sizing_mode="stretch_width",
            )

    return normalize_components(
        {
            "Bench/DatasetSource": DatasetSource,
            "Bench/QueryableSource": QueryableSource,
            "Bench/RegionControl": RegionControl,
            "Bench/FilterTransform": FilterTransform,
            "Bench/AggregateTransform": AggregateTransform,
            "Bench/VegaChartView": VegaChartView,
            "Bench/TabulatorView": TabulatorView,
            "Bench/QueryableView": QueryableView,
            "Bench/KpiView": KpiView,
            "Bench/MarkdownView": MarkdownView,
        }
    )


# ---------------------------------------------------------------------------
# Synthetic AssetModel / DAG builders
# ---------------------------------------------------------------------------


def build_asset_model(
    asset_id: str,
    title: str,
    *,
    n_sources: int,
    n_controls: int,
    n_transforms: int,
    n_kpis: int,
    n_charts: int,
    n_tables: int,
    n_notes: int,
    rows: int,
    kind: str = DASHBOARD_KIND,
    with_filters: bool = True,
    with_turns: int = 4,
    with_report_blocks: int = 0,
    seed: int = 42,
) -> AssetModel:
    """Create a deterministic connected DAG AssetModel of exact requested size."""
    rng = random.Random(seed)
    items: list[AssetItem] = []
    edges: list[AssetEdge] = []
    tile_layout: list[dict[str, t.Any]] = []
    responsive_layouts: dict[str, list[dict[str, t.Any]]] = {"sm": [], "md": []}

    sources: list[str] = []
    controls: list[str] = []
    filters: list[str] = []
    aggs: list[str] = []

    for i in range(n_sources):
        iid = f"src_{i}"
        sources.append(iid)
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/DatasetSource",
                config={"dataset_key": f"orders_{i}", "limit": rows},
                x=40,
                y=60 + i * 200,
            )
        )

    for i in range(n_controls):
        iid = f"ctrl_{i}"
        controls.append(iid)
        src = sources[i % max(len(sources), 1)]
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/RegionControl",
                config={"initial_region": "All"},
                x=260,
                y=60 + i * 180,
            )
        )
        if sources:
            edges.append(AssetEdge(source=src, source_port="data", target=iid, target_port="data"))

    for i in range(n_transforms):
        src = sources[i % max(len(sources), 1)]
        if i % 2 == 0:
            iid = f"flt_{i}"
            filters.append(iid)
            items.append(
                AssetItem(
                    instance_id=iid,
                    component_id="Bench/FilterTransform",
                    config={"field": "revenue", "min_revenue": float((i % 5) * 25)},
                    x=500,
                    y=60 + i * 140,
                )
            )
            if sources:
                edges.append(
                    AssetEdge(source=src, source_port="data", target=iid, target_port="data")
                )
            if controls and i < len(controls):
                edges.append(
                    AssetEdge(
                        source=controls[i], source_port="region", target=iid, target_port="region"
                    )
                )
        else:
            iid = f"agg_{i}"
            aggs.append(iid)
            upstream = filters[-1] if filters else src
            up_port = "filtered" if filters else "data"
            items.append(
                AssetItem(
                    instance_id=iid,
                    component_id="Bench/AggregateTransform",
                    config={"group_col": "region", "metric_col": "revenue"},
                    x=760,
                    y=60 + i * 140,
                )
            )
            if upstream:
                edges.append(
                    AssetEdge(
                        source=upstream,
                        source_port=up_port,
                        target=iid,
                        target_port="data",
                        transform=[{"op": "sort", "column": "revenue", "ascending": False}]
                        if i % 4 == 1
                        else [],
                    )
                )

    data_feed_pool: list[tuple[str, str]] = [
        *((f, "filtered") for f in filters),
        *((s, "data") for s in sources),
    ] or [("src_0", "data")]

    tile_idx = 0
    views_created: list[str] = []

    def _add_tile(iid: str, width: int, height: int | None = None) -> None:
        nonlocal tile_idx
        entry: dict[str, t.Any] = {"instance_id": iid, "width": width, "index": tile_idx}
        if height is not None:
            entry["height"] = height
        tile_layout.append(entry)
        responsive_layouts["sm"].append({"instance_id": iid, "width": 100, "index": tile_idx})
        responsive_layouts["md"].append(
            {"instance_id": iid, "width": min(100, width * 2), "index": tile_idx}
        )
        tile_idx += 1

    for i in range(n_kpis):
        iid = f"kpi_{i}"
        views_created.append(iid)
        up_id, up_port = data_feed_pool[i % len(data_feed_pool)]
        metric = ("revenue_sum", "row_count", "avg")[i % 3]
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/KpiView",
                config={"label": f"KPI {i + 1}", "metric": metric},
                x=1040,
                y=60 + i * 150,
            )
        )
        edges.append(AssetEdge(source=up_id, source_port=up_port, target=iid, target_port="data"))
        _add_tile(iid, 25)

    for i in range(n_charts):
        iid = f"chart_{i}"
        views_created.append(iid)
        up_id, up_port = data_feed_pool[i % len(data_feed_pool)]
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/VegaChartView",
                config={
                    "title": f"Revenue by Region {i + 1}",
                    "spec": {
                        "mark": "bar" if i % 2 == 0 else "line",
                        "encoding": {
                            "x": {
                                "field": "region" if i % 2 == 0 else "segment",
                                "type": "nominal",
                            },
                            "y": {"field": "revenue", "type": "quantitative"},
                        },
                        "title": f"Chart {i + 1}",
                    },
                },
                x=1040,
                y=60 + (n_kpis + i) * 180,
            )
        )
        edges.append(AssetEdge(source=up_id, source_port=up_port, target=iid, target_port="data"))
        _add_tile(iid, 50, 320)

    for i in range(n_tables):
        iid = f"table_{i}"
        views_created.append(iid)
        up_id, up_port = data_feed_pool[i % len(data_feed_pool)]
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/TabulatorView",
                config={
                    "title": f"Orders Table {i + 1}",
                    "columns": ["order_id", "region", "segment", "revenue", "units"],
                    "page_size": 12,
                },
                x=1040,
                y=60 + (n_kpis + n_charts + i) * 200,
            )
        )
        edges.append(AssetEdge(source=up_id, source_port=up_port, target=iid, target_port="data"))
        _add_tile(iid, 100, 320)

    for i in range(n_notes):
        iid = f"note_{i}"
        views_created.append(iid)
        items.append(
            AssetItem(
                instance_id=iid,
                component_id="Bench/MarkdownView",
                config={
                    "title": f"Section Note {i + 1}",
                    "content": "Automated summary block tracking segment performance.",
                },
                x=1040,
                y=60 + (n_kpis + n_charts + n_tables + i) * 160,
            )
        )
        _add_tile(iid, 50)

    turns = [
        AssetTurn(
            id=f"t{rng.randint(10000000, 99999999):x}",
            actor="user" if idx % 2 == 0 else "agent",
            at=f"2026-12-{1 + (idx % 10):02d}T10:00:00Z",
            summary=f"Added view step {idx + 1}.",
        )
        for idx in range(with_turns)
    ]
    if turns:
        for idx, item in enumerate(items):
            if idx % 3 == 0:
                item.origin = turns[idx % len(turns)].id

    filters_cfg: list[dict[str, t.Any]] = []
    if with_filters:
        filters_cfg = [
            {"column": "region", "widget": "select", "label": "Region"},
            {"column": "order_date", "widget": "range", "label": "Order Date"},
        ]

    report: dict[str, t.Any] | None = None
    if with_report_blocks > 0:
        blocks: list[dict[str, t.Any]] = []
        chart_ids = [f"chart_{i}" for i in range(n_charts)]
        table_ids = [f"table_{i}" for i in range(n_tables)]
        kpi_ids = [f"kpi_{i}" for i in range(n_kpis)]
        agg_ref = aggs[0] if aggs else (filters[0] if filters else "src_0")
        flt_ref = filters[0] if filters else "src_0"
        value_port = "headline" if aggs else ("summary_total" if filters else "data")
        table_port = "summary" if aggs else ("filtered" if filters else "data")

        # Interleave headings, rich template markdown, and node view blocks cleanly.
        idx_c = idx_t = idx_k = 0
        for b_idx in range(with_report_blocks):
            slot = b_idx % 5
            if slot == 0:
                blocks.append({"heading": f"Performance Section {b_idx // 5 + 1}", "level": 1})
            elif slot == 1:
                if aggs:
                    text = (
                        f"Headline revenue total is **{{{{ {agg_ref}.{value_port}:,.2f }}}}** "
                        f"with top region **{{{{ {agg_ref}.stats.top_region }}}}** across "
                        f"{{{{ {agg_ref}.stats.groups }}}} regions.\n\n"
                        f"{{{{#each {flt_ref}.{'filtered' if filters else 'data'} limit=3}}}}"
                        "- Region {{ .region }}: ${{ .revenue:,.0f }}\n"
                        "{{/each}}"
                    )
                else:
                    text = f"Row snapshot from {{{{ {agg_ref}.{table_port} }}}}."
                blocks.append({"text": text})
            elif slot == 2 and idx_k < len(kpi_ids):
                blocks.append({"node": kpi_ids[idx_k]})
                idx_k += 1
            elif slot == 3 and idx_c < len(chart_ids):
                blocks.append({"node": chart_ids[idx_c], "height": 300})
                idx_c += 1
            elif idx_t < len(table_ids):
                blocks.append({"node": table_ids[idx_t], "show": "table", "height": 280})
                idx_t += 1
            elif idx_c < len(chart_ids):
                blocks.append({"node": chart_ids[idx_c], "height": 300})
                idx_c += 1
            elif idx_k < len(kpi_ids):
                blocks.append({"node": kpi_ids[idx_k]})
                idx_k += 1
            else:
                blocks.append({"text": f"Observation block {b_idx + 1} for {agg_ref}."})
        report = {"title": f"{title} Report", "blocks": blocks}

    return AssetModel(
        asset_id=asset_id,
        user_id="bench",
        permission=Permission.from_spec(allow_edit_users=["bench", "anonymous", "alice"]),
        title=title,
        items=items,
        edges=edges,
        tile_layout=tile_layout,
        responsive_layouts=responsive_layouts,
        filters=filters_cfg,
        turns=turns,
        report=report,
        kind=kind,
        settings={"description": f"Synthetic benchmark asset: {title}"},
    )


def seed_asset_store(
    db_path: pathlib.Path,
    count: int = 200,
    rows: int = 50_000,
    seed: int = 42,
) -> AssetStore:
    """Populate a SQLite AssetStore with *count* dashboards, reports, and chats."""
    store = AssetStore(db_path)
    users = ("alice", "bob", "carol", "dave", "eve")
    groups = ("analysts", "execs", "eng")
    for idx in range(count):
        owner = users[idx % len(users)]
        mod = idx % 5
        kind = CHAT_KIND if mod == 4 else (REPORT_KIND if mod == 3 else DASHBOARD_KIND)
        asset_id = f"asset-{idx:04d}"
        title = f"{kind.capitalize()} {idx:03d} Sales Ops"
        model = build_asset_model(
            asset_id,
            title,
            n_sources=1,
            n_controls=1,
            n_transforms=2,
            n_kpis=2,
            n_charts=2,
            n_tables=1,
            n_notes=1,
            rows=rows,
            kind=kind,
            with_filters=(idx % 2 == 0),
            with_turns=4,
            with_report_blocks=8 if kind == REPORT_KIND else 0,
            seed=seed + idx,
        )
        model.user_id = owner
        if idx % 3 == 0:
            model.permission = Permission()
        elif idx % 3 == 1:
            model.permission = Permission.from_spec(
                allow_users=["alice", owner],
                allow_groups=[groups[idx % len(groups)]],
            )
        else:
            model.permission = Permission.from_spec(allow_users=[owner, "alice"])
        store.save_asset(model)
    return store


# ---------------------------------------------------------------------------
# Benchmark harness, stats, cProfile & isolated memory worker
# ---------------------------------------------------------------------------


@dataclass
class BenchmarkCase:
    """Definition of one FlowDash benchmark scenario."""

    name: str
    description: str
    setup: Callable[[bool], dict[str, t.Any]]
    run: Callable[[dict[str, t.Any]], tuple[t.Any, dict[str, t.Any]]]
    cleanup_iter: Callable[[dict[str, t.Any], t.Any], None] = lambda _ctx, _res: None
    # Runs before every run, outside the timing and memory readings.
    prepare: Callable[[dict[str, t.Any]], None] = lambda _ctx: None
    teardown: Callable[[dict[str, t.Any]], None] = lambda _ctx: None
    # Why the case can't run here (a missing optional dependency), or None.
    unavailable: Callable[[], str | None] = lambda: None
    # Deterministic entries of the case's own metrics, gated like the counters.
    gated: tuple[str, ...] = ("bokeh_models", "doc_json_bytes")
    # Timing and memory measurements too noisy to gate, e.g. a browser's.
    noisy: tuple[str, ...] = ()
    # Whether to measure the case's memory, and to count its work with CounterProbe.
    memory: bool = True
    counters: bool = True


def _percentile(sorted_vals: list[float], p: float) -> float:
    """Compute linear-interpolated *p* percentile (0-100) from sorted list."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (len(sorted_vals) - 1) * (p / 100.0)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _summarize_samples(samples: list[float]) -> dict[str, float]:
    """Return summary timing statistics (median, p95, min, iqr, mean, max)."""
    ordered = sorted(samples)
    q75 = _percentile(ordered, 75.0)
    q25 = _percentile(ordered, 25.0)
    return {
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(_percentile(ordered, 95.0), 3),
        "min_ms": round(ordered[0], 3),
        "iqr_ms": round(q75 - q25, 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "max_ms": round(ordered[-1], 3),
    }


def _measure_memory_pass(case: BenchmarkCase, ctx: dict[str, t.Any]) -> dict[str, t.Any]:
    """Measure OS RSS during one run first, then tracemalloc Python heap peak and retention."""
    case.prepare(ctx)
    gc.collect()
    rss_before_mb = read_rss_mb()
    # Resetting Linux's VmHWM also resets ru_maxrss, so read the process peak first.
    process_peak_before_mb = read_peak_rss_mb()
    _sync_client(ctx)
    probe = CounterProbe() if case.counters else None
    with RunPeakTracker() as tracker, probe or nullcontext():
        res_rss, _ = case.run(ctx)
    rss_after_mb = read_rss_mb()
    peak_rss_mb = max(process_peak_before_mb, read_peak_rss_mb())
    # Serializing the recorded patches allocates, so it waits for the readings.
    counters = probe.collect() if probe is not None else {}
    case.cleanup_iter(ctx, res_rss)
    del res_rss
    gc.collect()
    rss_post_mb = read_rss_mb()

    case.prepare(ctx)
    gc.collect()
    tracemalloc.start()
    try:
        res, _metrics = case.run(ctx)
        cur_bytes, peak_bytes = tracemalloc.get_traced_memory()
        case.cleanup_iter(ctx, res)
        del res
        gc.collect()
        retained_bytes, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return {
        "alloc_kb": round(cur_bytes / 1024.0, 2),
        "peak_kb": round(peak_bytes / 1024.0, 2),
        "py_peak_mb": round(peak_bytes / (1024.0 * 1024.0), 3),
        "py_retained_kb": round(retained_bytes / 1024.0, 2),
        "rss_before_mb": round(rss_before_mb, 3),
        "rss_after_mb": round(rss_after_mb, 3),
        "rss_delta_mb": round(rss_after_mb - rss_before_mb, 3),
        "retained_rss_mb": round(rss_post_mb - rss_before_mb, 3),
        "peak_rss_mb": round(peak_rss_mb, 3),
        "run_peak_rss_mb": round(tracker.peak_mb, 3),
        "run_peak_growth_mb": round(max(tracker.peak_mb - rss_before_mb, 0.0), 3),
        "run_peak_method": tracker.method,
        "counters": counters,
    }


def _measure_counters(case: BenchmarkCase, ctx: dict[str, t.Any]) -> dict[str, t.Any]:
    """Count one run's work, for a case whose memory isn't measured."""
    if not case.counters:
        return {}
    case.prepare(ctx)
    _sync_client(ctx)
    with CounterProbe() as probe:
        res, _ = case.run(ctx)
    counters = probe.collect()
    case.cleanup_iter(ctx, res)
    return {"counters": counters}


def _isolated_memory_subprocess(name: str, quick: bool) -> dict[str, t.Any]:
    """Spawn a clean subprocess to measure uncontaminated peak RSS and heap."""
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    src_str = str(_SRC_ROOT)
    if src_str not in existing_pp.split(os.pathsep):
        env["PYTHONPATH"] = f"{src_str}{os.pathsep}{existing_pp}" if existing_pp else src_str
    cmd = [
        sys.executable,
        str(pathlib.Path(__file__).resolve()),
        "--_memory-worker",
        name,
    ]
    if quick:
        cmd.append("--quick")
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Memory worker for {name} exited with {proc.returncode}:\n{proc.stderr}"
        )
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            data = json.loads(line)
            data["memory_isolated"] = True
            return data
    raise RuntimeError(
        f"Memory worker failed to emit JSON for {name}: {proc.stdout}\n{proc.stderr}"
    )


def _extract_profile(prof: cProfile.Profile, limit: int = 15) -> dict[str, list[dict[str, t.Any]]]:
    """Return top cumulative and self-time functions from a cProfile run."""
    stats = pstats.Stats(prof, stream=io.StringIO())
    rows = []
    for (filename, lineno, funcname), (cc, nc, tt, ct, _callers) in stats.stats.items():
        short_file = filename
        for marker in ("panel_flowdash/", "site-packages/", "src/"):
            if marker in filename:
                short_file = filename.split(marker, 1)[-1]
                if marker == "panel_flowdash/":
                    short_file = "panel_flowdash/" + short_file
                break
        rows.append(
            {
                "func": f"{short_file}:{lineno}({funcname})",
                "ncalls": nc,
                "prim_calls": cc,
                "self_ms": round(tt * 1000.0, 3),
                "cum_ms": round(ct * 1000.0, 3),
            }
        )
    top_cum = sorted(rows, key=lambda r: r["cum_ms"], reverse=True)[:limit]
    top_self = sorted(rows, key=lambda r: r["self_ms"], reverse=True)[:limit]
    return {"top_cum": top_cum, "top_self": top_self}


# ---------------------------------------------------------------------------
# Concrete benchmark definitions
# ---------------------------------------------------------------------------


_BROWSE_ROUTE = ("/", "?view=browse")
_ALICE = Identity(user="alice", groups=frozenset(["analysts"]))


def _setup_seeded_store(quick: bool) -> dict[str, t.Any]:
    """Create a temp SQLite store seeded with 200 (or 40 quick) dashboards, reports and chats."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    tmp_path = pathlib.Path(tmp.name)
    n_assets = 40 if quick else 200
    rows = 1500 if quick else 50_000
    return {
        "tmp": tmp,
        "tmp_path": tmp_path,
        "registry": build_benchmark_registry(rows),
        "store": seed_asset_store(tmp_path / "store.db", count=n_assets, rows=rows),
        "n_assets": n_assets,
        "rows": rows,
    }


def _new_app(ctx: dict[str, t.Any], store: AssetStore | None = None) -> FlowDashApp:
    """Construct a FlowDashApp on the context's registry and store; call it under ``session_doc``."""
    tmp_path: pathlib.Path = ctx["tmp_path"]
    project = Project(
        str(tmp_path / "flowdash.yaml"),
        context={"project_dir": tmp_path, "registry": ctx["registry"]},
    )
    return FlowDashApp(
        registry=ctx["registry"],
        project_dir=tmp_path,
        project=project,
        store=store if store is not None else ctx["store"],
        home="launcher",
        notifications=False,
    )


def _accessible_count(app: FlowDashApp, store: AssetStore, identity: Identity) -> int:
    default_allow = app._default_allow()
    return sum(
        len(store.list_accessible(identity, default_allow=default_allow, kind=kind))
        for kind in (DASHBOARD_KIND, REPORT_KIND, CHAT_KIND)
    )


def _setup_store_200(quick: bool) -> dict[str, t.Any]:
    """Seed the store and build one app session, its Launcher and command palette."""
    ctx = _setup_seeded_store(quick)
    doc = Document()
    with session_doc(doc, *_BROWSE_ROUTE):
        app = _new_app(ctx)
        # The Launcher and palette list assets as the session's identity, so
        # list_accessible must run as the same user for the numbers to agree.
        app._identity = _ALICE
        launcher = Launcher(app=app)
    ctx.update(identity=_ALICE, app=app, launcher=launcher, palette=app._command_palette, doc=doc)
    return ctx


def _run_store_list_200(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Measure SQLite asset listing, filtering, Launcher cards, and CommandPalette index."""
    store: AssetStore = ctx["store"]
    identity: Identity = ctx["identity"]
    launcher: Launcher = ctx["launcher"]
    palette: CommandPaletteController = ctx["palette"]

    default_allow = ctx["app"]._default_allow()

    t0 = time.perf_counter()
    dashboards = store.list_accessible(identity, default_allow=default_allow)
    reports = store.list_accessible(identity, default_allow=default_allow, kind=REPORT_KIND)
    chats = store.list_accessible(identity, default_allow=default_allow, kind=CHAT_KIND)
    _filtered = [m for m in dashboards if "sales" in m.title.lower()]
    t1 = time.perf_counter()

    with set_curdoc(ctx["doc"]):
        launcher.refresh()
        t2 = time.perf_counter()
        palette_items = palette.items() if palette is not None else []
        t3 = time.perf_counter()

    metrics = {
        "n_assets": ctx["n_assets"],
        "n_accessible": len(dashboards) + len(reports) + len(chats),
        "n_launcher_cards": len(launcher.assets),
        "n_palette_items": len(palette_items),
        "list_accessible_ms": round((t1 - t0) * 1000.0, 3),
        "launcher_refresh_ms": round((t2 - t1) * 1000.0, 3),
        "command_palette_ms": round((t3 - t2) * 1000.0, 3),
    }
    return (dashboards, reports, chats, palette_items), metrics


def _cleanup_tmp(ctx: dict[str, t.Any]) -> None:
    """Close the SQLite store, which Windows won't delete while it's open, and the temp dir."""
    store = ctx.get("store")
    if store is not None:
        store.close()
    ctx["tmp"].cleanup()


def _dispose_app(app: FlowDashApp | None, doc: Document | None) -> None:
    if app is not None:
        app._editor.dispose()
    dispose_doc(doc)


def _teardown_app_ctx(ctx: dict[str, t.Any]) -> None:
    """Dispose the app session, its document and the temporary directory."""
    _dispose_app(ctx.get("app"), ctx.get("doc"))
    _cleanup_tmp(ctx)


def _run_app_shell_cold(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Construct a FlowDashApp session on Home/Browse, build and serialize its Document."""
    doc = Document()
    with session_doc(doc, *_BROWSE_ROUTE):
        t0 = time.perf_counter()
        app = _new_app(ctx)
        t1 = time.perf_counter()
        app._identity = _ALICE
        asyncio.run(app._load_page_layout())
        t2 = time.perf_counter()
        root = app.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
        t3 = time.perf_counter()
        n_models, json_bytes = serialize_document(doc)
        t4 = time.perf_counter()
        launcher = app._launcher

    metrics = {
        "n_assets": ctx["n_assets"],
        "n_accessible": _accessible_count(app, ctx["store"], _ALICE),
        "n_launcher_cards": len(launcher.assets) if launcher is not None else 0,
        "app_init_ms": round((t1 - t0) * 1000.0, 3),
        "route_load_ms": round((t2 - t1) * 1000.0, 3),
        "bokeh_root_ms": round((t3 - t2) * 1000.0, 3),
        "doc_json_ms": round((t4 - t3) * 1000.0, 3),
        "bokeh_models": n_models,
        "doc_json_bytes": json_bytes,
    }
    return (app, doc, root), metrics


def _cleanup_app_cold(_ctx: dict[str, t.Any], res: t.Any) -> None:
    """Release cold-session FlowDashApp and Document."""
    if not res:
        return
    app, doc, _root = res
    _dispose_app(app, doc)


def _setup_hydrate(
    *,
    quick: bool,
    size: str,
) -> dict[str, t.Any]:
    """Prepare component registry and medium or large AssetModel."""
    rows = 1500 if quick else 50_000
    registry = build_benchmark_registry(rows)
    if size == "medium":
        model = build_asset_model(
            "med-dash",
            "Medium Operations Dashboard",
            n_sources=2,
            n_controls=2,
            n_transforms=2,
            n_kpis=2,
            n_charts=2,
            n_tables=1,
            n_notes=1,
            rows=rows,
            with_filters=True,
            with_turns=4,
        )
    else:
        # 54 nodes and 22 visible grid tiles in full mode; scaled in quick mode.
        if quick:
            model = build_asset_model(
                "large-dash",
                "Large Enterprise Dashboard",
                n_sources=2,
                n_controls=2,
                n_transforms=6,
                n_kpis=4,
                n_charts=3,
                n_tables=2,
                n_notes=2,
                rows=rows,
                with_filters=True,
                with_turns=6,
            )
        else:
            model = build_asset_model(
                "large-dash",
                "Large Enterprise Dashboard",
                n_sources=6,
                n_controls=6,
                n_transforms=20,
                n_kpis=8,
                n_charts=6,
                n_tables=4,
                n_notes=4,
                rows=rows,
                with_filters=True,
                with_turns=10,
            )
    return {"registry": registry, "model": model, "rows": rows}


def _view_editor(registry: dict[str, RegistryEntry], **params: t.Any) -> FlowDash:
    """Construct a FlowDash in view mode, so the tile grid with its views is what mounts."""
    return FlowDash(
        registry, include_builtin_components=True, notifications=False, editable=False, **params
    )


def _run_hydrate(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Hydrate a dashboard in view mode, build its Bokeh Document root, and serialize JSON."""
    doc = Document()
    model: AssetModel = ctx["model"]
    with set_curdoc(doc):
        editor = _view_editor(ctx["registry"], history=True)
        t0 = time.perf_counter()
        editor.load_model(model)
        t1 = time.perf_counter()
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
        t2 = time.perf_counter()
        n_models, json_bytes = serialize_document(doc)
        t3 = time.perf_counter()

    metrics = {
        "n_nodes": len(model.items),
        "n_edges": len(model.edges),
        "n_layout_tiles": len(model.tile_layout),
        **count_models(doc),
        "n_rows": ctx["rows"],
        "python_hydrate_ms": round((t1 - t0) * 1000.0, 3),
        "bokeh_root_ms": round((t2 - t1) * 1000.0, 3),
        "doc_json_ms": round((t3 - t2) * 1000.0, 3),
        "bokeh_models": n_models,
        "doc_json_bytes": json_bytes,
    }
    return (editor, doc, root), metrics


def _cleanup_editor_doc(_ctx: dict[str, t.Any], res: t.Any) -> None:
    """Dispose hydrated FlowDash editor and Document."""
    if not res:
        return
    editor, doc, _root = res
    editor.dispose()
    dispose_doc(doc)


def _setup_global_filter(quick: bool) -> dict[str, t.Any]:
    """Hydrate a 20-node/10-view dashboard in view mode with Queryable push-down on a Document."""
    rows = 1500 if quick else 50_000
    registry = build_benchmark_registry(rows)
    # 20 nodes: 2 sources (1 DatasetSource + 1 QueryableSource), 2 controls,
    # 6 transforms (3 Filter + 3 Aggregate), 10 views (1 QueryableView + 3 KPI + 3 Chart + 2 Table + 1 Markdown).
    model = build_asset_model(
        "filter-dash",
        "Global Filter Propagation",
        n_sources=1,
        n_controls=2,
        n_transforms=6,
        n_kpis=3,
        n_charts=3,
        n_tables=2,
        n_notes=1,
        rows=rows,
        with_filters=True,
        with_turns=4,
    )
    model.items.append(
        AssetItem(
            instance_id="qsrc_0",
            component_id="Bench/QueryableSource",
            config={"dataset_key": "orders_q", "limit": rows},
            x=40,
            y=300,
        )
    )
    model.items.append(
        AssetItem(
            instance_id="qview_0",
            component_id="Bench/QueryableView",
            config={"label": "Push-down Rows"},
            x=1040,
            y=500,
        )
    )
    model.edges.append(
        AssetEdge(
            source="qsrc_0", source_port="queryable", target="qview_0", target_port="queryable"
        )
    )
    model.tile_layout.append(
        {"instance_id": "qview_0", "width": 25, "index": len(model.tile_layout)}
    )

    doc = Document()
    with set_curdoc(doc):
        editor = _view_editor(registry)
        editor.load_model(model)
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
    return {"editor": editor, "doc": doc, "root": root, "rows": rows}


def _filtered_rows(editor: FlowDash) -> dict[str, int]:
    """Return the rows reaching the first filter transform (pandas) and the Queryable view."""
    instances = editor._component_instances
    flt, qview = instances["flt_0"], instances["qview_0"]
    return {
        "pandas_rows": 0 if flt.data is None else len(flt.data),
        "queryable_rows": 0 if qview.queryable is None else len(qview.queryable.to_frame()),
    }


def _run_global_filter(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Apply categorical and date-range global filters on live Document-attached dashboard."""
    editor: FlowDash = ctx["editor"]
    doc: Document = ctx["doc"]
    with set_curdoc(doc):
        t0 = time.perf_counter()
        editor.set_filter_value("region", ["North", "East"])
        t1 = time.perf_counter()
        editor.set_filter_value("order_date", ["2023-01-01", "2024-06-30"])
        t2 = time.perf_counter()
        n_models, json_bytes = serialize_document(doc)
        t3 = time.perf_counter()
    filtered = _filtered_rows(editor)
    metrics = {
        "n_nodes": len(editor._tile_items),
        **count_models(doc),
        "n_rows": ctx["rows"],
        "filtered_pandas_rows": filtered["pandas_rows"],
        "filtered_queryable_rows": filtered["queryable_rows"],
        "categorical_filter_ms": round((t1 - t0) * 1000.0, 3),
        "range_filter_ms": round((t2 - t1) * 1000.0, 3),
        "doc_json_ms": round((t3 - t2) * 1000.0, 3),
        "bokeh_models": n_models,
        "doc_json_bytes": json_bytes,
    }
    return None, metrics


def _cleanup_global_filter(ctx: dict[str, t.Any], _res: t.Any) -> None:
    """Reset filters back to unfiltered state before the next repeat."""
    editor: FlowDash = ctx["editor"]
    with set_curdoc(ctx["doc"]):
        editor.set_filter_value("region", None)
        editor.set_filter_value("order_date", None)


def _teardown_persistent_editor(ctx: dict[str, t.Any]) -> None:
    """Dispose persistent FlowDash editor and Document."""
    editor: FlowDash | None = ctx.get("editor")
    if editor is not None:
        editor.dispose()
    dispose_doc(ctx.get("doc"))


def _setup_20_node_editor(quick: bool) -> dict[str, t.Any]:
    """Hydrate a 20-node dashboard attached to a live Bokeh Document."""
    rows = 1500 if quick else 50_000
    registry = build_benchmark_registry(rows)
    model = build_asset_model(
        "mode-dash",
        "Editor Interaction Benchmark",
        n_sources=2,
        n_controls=2,
        n_transforms=6,
        n_kpis=3,
        n_charts=3,
        n_tables=2,
        n_notes=2,
        rows=rows,
        with_filters=True,
        with_turns=4,
        with_report_blocks=10,
    )
    doc = Document()
    with set_curdoc(doc):
        editor = FlowDash(registry, include_builtin_components=True, notifications=False)
        editor.load_model(model)
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
    return {"editor": editor, "doc": doc, "root": root, "rows": rows}


def _run_mode_and_surface_switch(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Toggle view/edit, Layout/Dataflow/Dataflow beside, and the surfaces on a live Document."""
    editor: FlowDash = ctx["editor"]
    doc: Document = ctx["doc"]
    with set_curdoc(doc):
        t0 = time.perf_counter()
        editor.editable = True
        t1 = time.perf_counter()
        editor.mode = "wiring"
        editor.param.update(mode="dashboard", split=True)
        editor.split = False
        t2 = time.perf_counter()
        editor.surface = "report"
        editor.surface = "explore"
        editor.surface = "workspace"
        t3 = time.perf_counter()
        editor.editable = False
        t4 = time.perf_counter()
    metrics = {
        "n_nodes": len(editor._tile_items),
        "view_to_edit_ms": round((t1 - t0) * 1000.0, 3),
        "mode_switches_ms": round((t2 - t1) * 1000.0, 3),
        "surface_switches_ms": round((t3 - t2) * 1000.0, 3),
        "edit_to_view_ms": round((t4 - t3) * 1000.0, 3),
        "bokeh_models": len(doc.models),
    }
    return None, metrics


_VIEW_STATE = {"editable": False, "mode": "dashboard", "split": False, "surface": "workspace"}


def _setup_mode_and_surface_switch(quick: bool) -> dict[str, t.Any]:
    """Hydrate the 20-node dashboard and put it in the view state each run starts from."""
    ctx = _setup_20_node_editor(quick)
    _cleanup_mode_surface(ctx, None)
    return ctx


def _cleanup_mode_surface(ctx: dict[str, t.Any], _res: t.Any) -> None:
    """Restore the starting view state."""
    editor: FlowDash = ctx["editor"]
    with set_curdoc(ctx["doc"]):
        editor.param.update(**_VIEW_STATE)


def _setup_node_selection(quick: bool) -> dict[str, t.Any]:
    """Prepare a 20-node dashboard in split edit mode with Inspector and CodePanel open."""
    ctx = _setup_20_node_editor(quick)
    editor: FlowDash = ctx["editor"]
    doc: Document = ctx["doc"]
    with set_curdoc(doc):
        editor.param.update(editable=True, mode="dashboard", split=True, surface="workspace")
        editor._inspector.fold(False)
        # Pick 10 diverse nodes across source, control, transform, chart spec, table, kpi, note.
        preferred = [
            "src_0",
            "ctrl_0",
            "flt_0",
            "agg_1",
            "chart_0",
            "table_0",
            "kpi_0",
            "chart_1",
            "table_1",
            "note_0",
        ]
        all_ids = [item["instance_id"] for item in editor._tile_items]
        targets = [iid for iid in preferred if iid in all_ids]
        for iid in all_ids:
            if len(targets) >= 10:
                break
            if iid not in targets:
                targets.append(iid)
        # Open code panel once on a SpecSetting chart so _follow_selection exercises SpecEditor too.
        if "chart_2" in all_ids:
            editor.open_code_panel("chart_2", focus=False)
        elif targets:
            editor.open_code_panel(targets[0], focus=False)
    ctx["targets"] = targets[:10]
    return ctx


def _run_node_selection(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Sequentially select 10 diverse nodes in edit mode, rebuilding Inspector and CodePanel."""
    editor: FlowDash = ctx["editor"]
    doc: Document = ctx["doc"]
    targets: list[str] = ctx["targets"]

    async def _run_all() -> None:
        with set_curdoc(doc):
            for iid in targets:
                editor._flow.selection = {"nodes": [iid], "edges": []}
                # Yield a tick so scheduled node_choices / completions resolve cleanly.
                await asyncio.sleep(0)

    t0 = time.perf_counter()
    asyncio.run(_run_all())
    t1 = time.perf_counter()
    metrics = {
        "n_selected": len(targets),
        "per_selection_ms": round(((t1 - t0) * 1000.0) / max(len(targets), 1), 3),
        "bokeh_models": len(doc.models),
    }
    return None, metrics


def _cleanup_node_selection(ctx: dict[str, t.Any], _res: t.Any) -> None:
    """Reset selection to last chart outside target loop so first target always triggers rebuild."""
    editor: FlowDash = ctx["editor"]
    with set_curdoc(ctx["doc"]):
        fallback = (
            "chart_2" if any(i["instance_id"] == "chart_2" for i in editor._tile_items) else None
        )
        editor._flow.selection = {"nodes": [fallback] if fallback else [], "edges": []}


def _setup_authoring_ops(quick: bool) -> dict[str, t.Any]:
    """Build the 40-node dashboard each run opens in a fresh store and FlowDashApp session."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    rows = 1500 if quick else 50_000
    base_model = build_asset_model(
        "authoring-dash",
        "40-Node Authoring Benchmark",
        n_sources=2 if quick else 4,
        n_controls=1 if quick else 2,
        n_transforms=6 if quick else 14,
        n_kpis=3 if quick else 8,
        n_charts=2 if quick else 6,
        n_tables=2 if quick else 4,
        n_notes=1 if quick else 2,
        rows=rows,
        with_filters=True,
        with_turns=4,
    )
    return {
        "tmp": tmp,
        "tmp_path": pathlib.Path(tmp.name),
        "registry": build_benchmark_registry(rows),
        "base_model": base_model,
        "rows": rows,
        "iter_counter": 0,
    }


def _prepare_authoring_ops(ctx: dict[str, t.Any]) -> None:
    """Open the pristine dashboard in a new store and app, so every run starts with no history."""
    ctx["iter_counter"] += 1
    base_model: AssetModel = ctx["base_model"]
    store = AssetStore(ctx["tmp_path"] / f"authoring-{ctx['iter_counter']}.db")
    store.save_asset(base_model)
    doc = Document()
    with session_doc(doc, f"/asset/{base_model.asset_id}", "?edit=true"):
        app = _new_app(ctx, store=store)
        # The session would otherwise be the OS user, who can't edit "bench"'s dashboard.
        app._identity = Identity(user="bench")
        # Disable burst coalescing so every op records a complete history snapshot + YAML diff.
        app._editor.history_coalesce = 0
        app._load_dashboard_sync(base_model.asset_id, edit=True)
        root = app.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
    ctx.update(store=store, app=app, doc=doc, root=root)


def _run_authoring_ops(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Run LiveDashboardOps mutations + full history YAML recording on a 40-node dashboard."""
    app: FlowDashApp = ctx["app"]
    doc: Document = ctx["doc"]
    flt_name, chart_name = "bench_flt", "bench_chart"
    ops = LiveDashboardOps(app)
    nodes_before = len(app._editor._tile_items)
    versions_before = len(app._editor.edit_history.versions)

    with set_curdoc(doc):
        t0 = time.perf_counter()
        ops.add_node("Bench/FilterTransform", {"min_revenue": 150.0}, name=flt_name)
        ops.add_node("Bench/VegaChartView", {"title": "Authoring Chart"}, name=chart_name)
        t1 = time.perf_counter()
        ops.connect("src_0.data", f"{flt_name}.data")
        ops.connect(f"{flt_name}.filtered", f"{chart_name}.data")
        t2 = time.perf_counter()
        ops.set_config(chart_name, {"title": "Updated Authoring Chart"})
        t3 = time.perf_counter()
        ops.place_tile(chart_name, width=50, height=340)
        app._editor._history.flush()
        t4 = time.perf_counter()

    versions = len(app._editor.edit_history.versions)
    metrics = {
        "base_nodes": nodes_before,
        "after_nodes": len(app._editor._tile_items),
        "history_versions_before": versions_before,
        "history_versions": versions,
        "add_node_ms": round((t1 - t0) * 1000.0, 3),
        "connect_ms": round((t2 - t1) * 1000.0, 3),
        "set_config_ms": round((t3 - t2) * 1000.0, 3),
        "place_tile_ms": round((t4 - t3) * 1000.0, 3),
    }
    return (flt_name, chart_name), metrics


def _cleanup_authoring_ops(ctx: dict[str, t.Any], _res: t.Any) -> None:
    """Dispose the run's app, document and store."""
    _dispose_app(ctx.pop("app", None), ctx.pop("doc", None))
    ctx.pop("root", None)
    store = ctx.pop("store", None)
    if store is not None:
        store.close()


def _teardown_authoring_ops(ctx: dict[str, t.Any]) -> None:
    _cleanup_authoring_ops(ctx, None)
    ctx["tmp"].cleanup()


def _setup_report_20_blocks(quick: bool) -> dict[str, t.Any]:
    """Create a 20-block report AssetModel with template refs, charts, tables, and KPIs."""
    rows = 1500 if quick else 50_000
    registry = build_benchmark_registry(rows)
    model = build_asset_model(
        "report-20",
        "Quarterly Executive Report",
        n_sources=2,
        n_controls=0,
        n_transforms=4,
        n_kpis=3,
        n_charts=4,
        n_tables=3,
        n_notes=0,
        rows=rows,
        kind=REPORT_KIND,
        with_filters=False,
        with_turns=4,
        with_report_blocks=20,
    )
    return {"registry": registry, "model": model, "rows": rows}


def _run_report_20_blocks(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Hydrate and render a 20-block report in both view and edit modes on a Document."""
    doc = Document()
    model: AssetModel = ctx["model"]
    with set_curdoc(doc):
        editor = FlowDash(ctx["registry"], include_builtin_components=True, notifications=False)
        t0 = time.perf_counter()
        editor.editable = False
        editor.load_model(model)
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
        connect_client(doc)
        t1 = time.perf_counter()
        view_models, view_bytes = serialize_document(doc)
        t2 = time.perf_counter()
        editor.editable = True
        t3 = time.perf_counter()
        edit_models, edit_bytes = serialize_document(doc)
        t4 = time.perf_counter()

    metrics = {
        "n_blocks": len((model.report or {}).get("blocks") or []),
        "n_nodes": len(model.items),
        "view_render_ms": round((t1 - t0) * 1000.0, 3),
        "edit_render_ms": round((t3 - t2) * 1000.0, 3),
        "doc_json_ms": round(((t2 - t1) + (t4 - t3)) * 1000.0, 3),
        "view_bokeh_models": view_models,
        "bokeh_models": edit_models,
        "view_doc_json_bytes": view_bytes,
        "doc_json_bytes": edit_bytes,
    }
    return (editor, doc, root), metrics


# ---------------------------------------------------------------------------
# Agent turn, climate example and browser load
# ---------------------------------------------------------------------------


_AGENT_PROMPT = "Chart the orders above 150 in revenue next to the KPIs."
# The tool calls a model would make for the prompt, one per request.
_AGENT_CALLS: tuple[tuple[str, dict[str, t.Any]], ...] = (
    ("get_dashboard", {}),
    (
        "add_node",
        {
            "component": "Bench/FilterTransform",
            "config": {"min_revenue": 150.0},
            "name": "big_orders",
        },
    ),
    (
        "add_node",
        {
            "component": "Bench/VegaChartView",
            "config": {"title": "Big orders"},
            "name": "big_chart",
        },
    ),
    ("connect", {"source": "src_0.data", "target": "big_orders.data"}),
    ("connect", {"source": "big_orders.filtered", "target": "big_chart.data"}),
    ("place_tile", {"name": "big_chart", "width": 50}),
)


def _agent_unavailable() -> str | None:
    try:
        import pydantic_ai  # noqa: F401
    except ImportError:
        return "pydantic-ai isn't installed (the agent extra)"
    return None


def _setup_agent_turn(quick: bool) -> dict[str, t.Any]:
    """Build the medium dashboard the agent edits, opened afresh before every run."""
    rows = 1500 if quick else 50_000
    model = build_asset_model(
        "agent-dash",
        "Agent Turn Benchmark",
        n_sources=2,
        n_controls=2,
        n_transforms=2,
        n_kpis=2,
        n_charts=2,
        n_tables=1,
        n_notes=1,
        rows=rows,
        with_filters=True,
        with_turns=4,
    )
    return {"registry": build_benchmark_registry(rows), "model": model, "rows": rows}


def _prepare_agent_turn(ctx: dict[str, t.Any]) -> None:
    """Open the dashboard in an editor on a connected document, so every turn starts from it."""
    from panel_flowdash import MemoryAssetStore
    from panel_flowdash.agent import DashboardOps

    model: AssetModel = ctx["model"]
    store = MemoryAssetStore()
    store.save_asset(model)
    doc = Document()
    with set_curdoc(doc):
        editor = FlowDash(
            ctx["registry"],
            include_builtin_components=True,
            notifications=False,
            store=store,
            user=model.user_id,
        )
        editor.load(model.asset_id)
        root = editor.__panel__().get_root(doc)
        doc.add_root(root)
    connect_client(doc)
    ctx.update(editor=editor, doc=doc, ops=DashboardOps(editor))


def _part_text(part: t.Any) -> str:
    """Return the text a message part puts in a model request."""
    if hasattr(part, "args_as_json_str"):
        return part.tool_name + part.args_as_json_str()
    if hasattr(part, "model_response") and not isinstance(getattr(part, "content", None), str):
        return part.model_response()
    content = getattr(part, "content", "")
    return content if isinstance(content, str) else json.dumps(content, default=str)


def _run_agent_turn(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Run one assistant turn whose fake model makes the dashboard tool calls of a real one."""
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        RetryPromptPart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
    )
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent.assistant import create_agent
    from panel_flowdash.agent.tools import FlowDashDeps

    requests: list[dict[str, int]] = []

    def respond(messages: list[t.Any], info: t.Any) -> t.Any:
        tools = json.dumps(
            [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_json_schema,
                }
                for tool in info.function_tools
            ],
            sort_keys=True,
        )
        history = sum(
            len(_part_text(part).encode("utf-8")) for message in messages for part in message.parts
        )
        requests.append(
            {
                "instructions": len((info.instructions or "").encode("utf-8")),
                "tools": len(tools.encode("utf-8")),
                "n_tools": len(info.function_tools),
                "history": history,
            }
        )
        done = sum(
            isinstance(part, (ToolReturnPart, RetryPromptPart))
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
        )
        if done < len(_AGENT_CALLS):
            name, args = _AGENT_CALLS[done]
            return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=f"call-{done}")])
        return ModelResponse(parts=[TextPart("Added a chart of the big orders beside the KPIs.")])

    agent = create_agent(FunctionModel(respond))
    deps = FlowDashDeps(ctx["ops"])
    deps.start_request(_AGENT_PROMPT)
    with set_curdoc(ctx["doc"]):
        try:
            t0 = time.perf_counter()
            result = asyncio.run(agent.run(_AGENT_PROMPT, deps=deps))
            t1 = time.perf_counter()
        finally:
            deps.end_request()
    parts = [part for message in result.all_messages() for part in message.parts]
    prompt_bytes = sum(r["instructions"] + r["tools"] + r["history"] for r in requests)
    metrics = {
        "model_requests": len(requests),
        "tool_calls": sum(isinstance(part, ToolCallPart) for part in parts),
        "tool_errors": sum(isinstance(part, RetryPromptPart) for part in parts),
        "n_tools": requests[0]["n_tools"],
        "tool_schema_bytes": requests[0]["tools"],
        "instructions_bytes": requests[0]["instructions"],
        # Estimated at four bytes a token: everything sent to the model over the turn.
        "prompt_tokens": prompt_bytes // 4,
        "after_nodes": len(ctx["editor"]._tile_items),
        "turn_ms": round((t1 - t0) * 1000.0, 3),
    }
    return result, metrics


def _cleanup_agent_turn(ctx: dict[str, t.Any], _res: t.Any) -> None:
    _teardown_persistent_editor(ctx)
    for key in ("editor", "doc", "ops"):
        ctx.pop(key, None)


_CLIMATE = _REPO_ROOT / "examples" / "climate"
_CLIMATE_MODULES = ("Sources.climate", "Sources")


def _setup_climate(quick: bool) -> dict[str, t.Any]:
    """Load the climate example's project into a fresh store, as ``flowdash serve`` does."""
    from panel_flowdash.command.serve import _load_project_init

    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    ctx: dict[str, t.Any] = {
        "tmp": tmp,
        "previous_db": os.environ.get("CLIMATE_DB"),
        # build_routes installs the app's sign-in gate as Panel's authorize callback.
        "previous_authorize": pn.config.authorize_callback,
    }
    try:
        os.environ["CLIMATE_DB"] = str(pathlib.Path(tmp.name) / "assets.db")
        # The app keeps its runtime state (.flowdash/) beside the project
        # file, so it serves a copy rather than the example in the repository.
        project_dir = pathlib.Path(tmp.name) / "climate"
        shutil.copytree(
            _CLIMATE, project_dir, ignore=shutil.ignore_patterns(".flowdash", "__pycache__")
        )
        ctx["project_dir"] = project_dir
        sys.path.insert(0, str(project_dir))
        project = _load_project_init(project_dir, None)
        ctx["store"] = project.store
        routes = FlowDashApp.build_routes(
            project_dir,
            project=project_dir / "flowdash.yaml",
            store=project.store,
            home_dashboard="city-climate",
            admin_link=False,
            notifications=False,
        )
        ctx["factory"] = routes["/"]
    except BaseException:
        _teardown_climate(ctx)
        raise
    return ctx


def _teardown_climate(ctx: dict[str, t.Any]) -> None:
    if ctx.get("store") is not None:
        ctx["store"].close()
    pn.config.authorize_callback = ctx["previous_authorize"]
    for name in _CLIMATE_MODULES:
        sys.modules.pop(name, None)
    project_dir = str(ctx.get("project_dir"))
    if project_dir in sys.path:
        sys.path.remove(project_dir)
    if ctx["previous_db"] is None:
        os.environ.pop("CLIMATE_DB", None)
    else:
        os.environ["CLIMATE_DB"] = ctx["previous_db"]
    ctx["tmp"].cleanup()


def _run_climate_session(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Open the climate dashboard in a session, filter it to one city and open its report."""
    doc = Document()
    with session_doc(doc, "/"):
        t0 = time.perf_counter()
        app = ctx["factory"]()
        asyncio.run(app._load_page_layout())
        root = app.__panel__().get_root(doc)
        doc.add_root(root)
        t1 = time.perf_counter()
    n_models, json_bytes = serialize_document(doc)
    t2 = time.perf_counter()
    connect_client(doc)
    editor = app._editor
    with set_curdoc(doc):
        t3 = time.perf_counter()
        editor.set_filter_value("city", ["Berlin"])
        t4 = time.perf_counter()
        editor.surface = "report"
        t5 = time.perf_counter()
    metrics = {
        "n_nodes": len(editor._tile_items),
        **count_models(doc),
        "open_ms": round((t1 - t0) * 1000.0, 3),
        "doc_json_ms": round((t2 - t1) * 1000.0, 3),
        "city_filter_ms": round((t4 - t3) * 1000.0, 3),
        "report_ms": round((t5 - t4) * 1000.0, 3),
        "bokeh_models": n_models,
        "doc_json_bytes": json_bytes,
        "report_bokeh_models": len(doc.models),
    }
    return (app, doc, root), metrics


def _browser_unavailable() -> str | None:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return "playwright isn't installed (the test-ui environment)"
    return None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _setup_browser_load(quick: bool) -> dict[str, t.Any]:
    """Serve the climate example and launch a headless Chromium to load it."""
    ctx = _setup_climate(quick)
    try:
        _start_browser_load(ctx)
    except BaseException:
        _teardown_browser_load(ctx)
        raise
    return ctx


def _start_browser_load(ctx: dict[str, t.Any]) -> None:
    from playwright.sync_api import sync_playwright

    port = _free_port()
    ctx["server"] = pn.serve(
        ctx["factory"],
        port=port,
        address="127.0.0.1",
        websocket_origin=[f"127.0.0.1:{port}"],
        threaded=True,
        show=False,
    )
    ctx["url"] = f"http://127.0.0.1:{port}/"
    deadline = time.monotonic() + 30
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            break
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)
    ctx["playwright"] = sync_playwright().start()
    ctx["browser"] = ctx["playwright"].chromium.launch()
    ctx["context"] = ctx["browser"].new_context(viewport={"width": 1440, "height": 1050})
    # The page loads fonts, styles and basemap tiles from public hosts; the
    # warm-up run fetches them and later runs are served from memory, so the
    # network isn't timed. The served app itself is plain http on loopback.
    cdn: dict[str, dict[str, t.Any]] = {}

    def from_cache(route: t.Any) -> None:
        url = route.request.url
        if url not in cdn:
            response = route.fetch()
            headers = {
                name: value
                for name, value in response.headers.items()
                if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
            }
            cdn[url] = {"status": response.status, "headers": headers, "body": response.body()}
        route.fulfill(**cdn[url])

    ctx["context"].route("https://**", from_cache)


def _teardown_browser_load(ctx: dict[str, t.Any]) -> None:
    closers = []
    if ctx.get("context") is not None:
        closers.append(ctx["context"].close)
    if ctx.get("browser") is not None:
        closers.append(ctx["browser"].close)
    if ctx.get("playwright") is not None:
        closers.append(ctx["playwright"].stop)
    if ctx.get("server") is not None:
        closers.append(ctx["server"].stop)
    _close_all([*closers, lambda: _teardown_climate(ctx)])


def _close_all(closers: list[Callable[[], t.Any]]) -> None:
    """Call every closer even when one raises, then raise the first error."""
    error: BaseException | None = None
    for close in closers:
        try:
            close()
        except BaseException as exc:
            error = error or exc
    if error is not None:
        raise error


def _run_browser_load(ctx: dict[str, t.Any]) -> tuple[t.Any, dict[str, t.Any]]:
    """Open a new page on the served dashboard and wait for its charts and map to draw."""
    traffic = {"received": 0, "sent": 0, "frames": 0}

    def size(payload: str | bytes) -> int:
        return len(payload.encode("utf-8") if isinstance(payload, str) else payload)

    def on_websocket(ws: t.Any) -> None:
        def received(payload: str | bytes) -> None:
            traffic["received"] += size(payload)
            traffic["frames"] += 1

        def sent(payload: str | bytes) -> None:
            traffic["sent"] += size(payload)

        ws.on("framereceived", received)
        ws.on("framesent", sent)

    page = ctx["context"].new_page()
    page.on("websocket", on_websocket)
    t0 = time.perf_counter()
    page.goto(ctx["url"])
    page.locator(".vega-embed svg.marks").nth(2).wait_for(state="visible", timeout=60_000)
    t1 = time.perf_counter()
    page.locator(".bk-panel-models-deckgl-DeckGLPlot canvas").first.wait_for(
        state="visible", timeout=60_000
    )
    t2 = time.perf_counter()
    metrics = {
        "charts_ms": round((t1 - t0) * 1000.0, 3),
        "first_render_ms": round((t2 - t0) * 1000.0, 3),
        "ws_received_bytes": traffic["received"],
        "ws_sent_bytes": traffic["sent"],
        "ws_frames_received": traffic["frames"],
    }
    return page, metrics


def _cleanup_browser_load(_ctx: dict[str, t.Any], page: t.Any) -> None:
    page.close()


def build_benchmark_cases() -> list[BenchmarkCase]:
    """Return ordered list of FlowDash benchmark cases."""
    return [
        BenchmarkCase(
            name="store_list_200",
            description="SQLite AssetStore listing/filtering + Launcher cards + CommandPalette index",
            setup=_setup_store_200,
            run=_run_store_list_200,
            teardown=_teardown_app_ctx,
        ),
        BenchmarkCase(
            name="app_shell_cold_session",
            description="FlowDashApp cold session init + Home/Browse route + Document serialize",
            setup=_setup_seeded_store,
            run=_run_app_shell_cold,
            cleanup_iter=_cleanup_app_cold,
            teardown=_cleanup_tmp,
        ),
        BenchmarkCase(
            name="hydrate_medium_dashboard",
            description="Hydrate 12-node / 6-view dashboard in view mode + Document build & JSON serialize",
            setup=lambda quick: _setup_hydrate(quick=quick, size="medium"),
            run=_run_hydrate,
            cleanup_iter=_cleanup_editor_doc,
        ),
        BenchmarkCase(
            name="hydrate_large_dashboard",
            description="Hydrate 54-node / 22-view dashboard in view mode + Document build & JSON serialize",
            setup=lambda quick: _setup_hydrate(quick=quick, size="large"),
            run=_run_hydrate,
            cleanup_iter=_cleanup_editor_doc,
        ),
        BenchmarkCase(
            name="global_filter_propagate",
            description="Categorical + date range global filter across 20-node / 10-view dashboard",
            setup=_setup_global_filter,
            run=_run_global_filter,
            cleanup_iter=_cleanup_global_filter,
            teardown=_teardown_persistent_editor,
        ),
        BenchmarkCase(
            name="editor_mode_and_surface_switch",
            description="Toggle view/edit, Layout/Dataflow/beside, workspace/report/explore on Document",
            setup=_setup_mode_and_surface_switch,
            run=_run_mode_and_surface_switch,
            cleanup_iter=_cleanup_mode_surface,
            teardown=_teardown_persistent_editor,
        ),
        BenchmarkCase(
            name="editor_node_selection",
            description="Select 10 diverse nodes sequentially in edit mode (Inspector + CodePanel/SpecEditor)",
            setup=_setup_node_selection,
            run=_run_node_selection,
            cleanup_iter=_cleanup_node_selection,
            teardown=_teardown_persistent_editor,
        ),
        BenchmarkCase(
            name="authoring_ops_and_history",
            description="LiveDashboardOps (add/connect/config/tile) + history YAML recording on 40 nodes",
            setup=_setup_authoring_ops,
            run=_run_authoring_ops,
            cleanup_iter=_cleanup_authoring_ops,
            prepare=_prepare_authoring_ops,
            teardown=_teardown_authoring_ops,
        ),
        BenchmarkCase(
            name="report_render_20_blocks",
            description="Hydrate & render 20-block report (templates + views) in view and edit modes",
            setup=_setup_report_20_blocks,
            run=_run_report_20_blocks,
            cleanup_iter=_cleanup_editor_doc,
        ),
        BenchmarkCase(
            name="agent_turn_fake_model",
            description="One assistant turn of 6 dashboard tool calls from a scripted fake model",
            setup=_setup_agent_turn,
            run=_run_agent_turn,
            cleanup_iter=_cleanup_agent_turn,
            prepare=_prepare_agent_turn,
            # Disposes the editor of a run that raised before its cleanup.
            teardown=lambda ctx: _cleanup_agent_turn(ctx, None),
            unavailable=_agent_unavailable,
            gated=(
                "model_requests",
                "tool_calls",
                "tool_errors",
                "n_tools",
                "tool_schema_bytes",
                "instructions_bytes",
                "prompt_tokens",
            ),
        ),
        BenchmarkCase(
            name="climate_example_session",
            description="Serve-like session of the climate example: open, filter to a city, report",
            setup=_setup_climate,
            run=_run_climate_session,
            cleanup_iter=_cleanup_app_cold,
            teardown=_teardown_climate,
            gated=("bokeh_models", "doc_json_bytes", "report_bokeh_models"),
        ),
        BenchmarkCase(
            name="browser_dashboard_load",
            description="Load the served climate dashboard in headless Chromium until it has drawn",
            setup=_setup_browser_load,
            run=_run_browser_load,
            cleanup_iter=_cleanup_browser_load,
            teardown=_teardown_browser_load,
            unavailable=_browser_unavailable,
            gated=("ws_received_bytes", "ws_sent_bytes"),
            noisy=("median_ms",),
            memory=False,
            counters=False,
        ),
    ]


# ---------------------------------------------------------------------------
# Runner, comparison formatter & CLI
# ---------------------------------------------------------------------------


def run_benchmark(
    case: BenchmarkCase,
    *,
    quick: bool,
    repeats: int,
    profile: bool,
    isolate_memory: bool,
) -> dict[str, t.Any]:
    """Execute warmup + timed repeats + memory pass (+ optional cProfile) for one case."""
    reason = case.unavailable()
    if reason:
        print(f"Skipping {case.name}: {reason}")
        return {"name": case.name, "description": case.description, "skipped": reason}
    ctx = case.setup(quick)
    samples: list[float] = []
    last_metrics: dict[str, t.Any] = {}
    prof_data: dict[str, list[dict[str, t.Any]]] | None = None

    try:
        # Excluded warmup iteration settles lazy caches before timing starts.
        case.prepare(ctx)
        warm_res, _ = case.run(ctx)
        case.cleanup_iter(ctx, warm_res)
        del warm_res

        for _ in range(repeats):
            case.prepare(ctx)
            t0 = time.perf_counter()
            res, last_metrics = case.run(ctx)
            t1 = time.perf_counter()
            samples.append((t1 - t0) * 1000.0)
            case.cleanup_iter(ctx, res)
            del res

        if not case.memory:
            mem = _measure_counters(case, ctx)
        elif isolate_memory:
            mem = _isolated_memory_subprocess(case.name, quick=quick)
        else:
            mem = _measure_memory_pass(case, ctx)
            mem["memory_isolated"] = False

        if profile:
            case.prepare(ctx)
            prof = cProfile.Profile()
            prof.enable()
            res_p, _ = case.run(ctx)
            prof.disable()
            case.cleanup_iter(ctx, res_p)
            del res_p
            prof_data = _extract_profile(prof)
    finally:
        case.teardown(ctx)

    summary = _summarize_samples(samples)
    entry: dict[str, t.Any] = {
        "name": case.name,
        "description": case.description,
        "repeats": repeats,
        "warmup": 1,
        **summary,
        "samples_ms": [round(s, 3) for s in samples],
        **mem,
        "metrics": last_metrics,
        "gated": {key: last_metrics[key] for key in case.gated if key in last_metrics},
        "noisy": list(case.noisy),
    }
    if prof_data is not None:
        entry["profile"] = prof_data
    return entry


def run_memory_worker(name: str, *, quick: bool) -> dict[str, t.Any]:
    """Run a single benchmark inside a clean subprocess and emit JSON memory metrics."""
    cases = {c.name: c for c in build_benchmark_cases()}
    if name not in cases:
        raise ValueError(f"Unknown benchmark {name!r}")
    case = cases[name]
    if not case.memory or case.unavailable():
        raise ValueError(f"Benchmark {name!r} has no memory pass here")
    ctx = case.setup(quick)
    try:
        case.prepare(ctx)
        warm_res, _ = case.run(ctx)
        case.cleanup_iter(ctx, warm_res)
        del warm_res
        return _measure_memory_pass(case, ctx)
    finally:
        case.teardown(ctx)


def format_run_table(results: list[dict[str, t.Any]]) -> str:
    """Format benchmark timing, memory, and Bokeh model metrics as an aligned text table."""
    header = (
        f"{'Benchmark':<30} {'Med(ms)':>8} {'P95(ms)':>8} {'IQR(ms)':>8} "
        f"{'PeakRSS':>8} {'RunPk+MB':>8} {'PyPkMB':>8} {'RetKB':>9} {'Models':>7} {'JSON KB':>9}"
    )
    sep = "-" * len(header)
    lines = [header, sep]
    for r in results:
        if r.get("skipped"):
            lines.append(f"{r['name']:<30} skipped: {r['skipped']}")
            continue
        m = r.get("metrics") or {}
        models = m.get("bokeh_models", "-")
        jbytes = m.get("doc_json_bytes")
        jkb = f"{jbytes / 1024.0:,.1f}" if isinstance(jbytes, (int, float)) else "-"
        # In-process, the process peak only grows from case to case.
        peak = f"{r.get('peak_rss_mb', 0.0):.1f}" if r.get("memory_isolated") else "-"

        def mem(key: str, fmt: str, entry: dict[str, t.Any] = r) -> str:
            return format(entry[key], fmt) if key in entry else "-"

        lines.append(
            f"{r['name']:<30} "
            f"{r['median_ms']:>8.1f} "
            f"{r['p95_ms']:>8.1f} "
            f"{r['iqr_ms']:>8.1f} "
            f"{peak:>8} "
            f"{mem('run_peak_growth_mb', '+.2f'):>8} "
            f"{mem('py_peak_mb', '.2f'):>8} "
            f"{mem('py_retained_kb', '.1f'):>9} "
            f"{models!s:>7} "
            f"{jkb:>9}"
        )
    counted = [r for r in results if r.get("counters")]
    if counted:
        keys = bench_gate.COUNTER_COLUMNS
        header = f"{'Counters':<30} " + " ".join(f"{label:>10}" for _, label in keys)
        lines += ["", header, "-" * len(header)]
        for r in counted:
            counts = r["counters"]
            lines.append(
                f"{r['name']:<30} "
                + " ".join(f"{bench_gate.short_count(counts.get(key)):>10}" for key, _ in keys)
            )
    return "\n".join(lines)


def format_profile_section(entry: dict[str, t.Any]) -> str:
    """Format cProfile top cumulative and self-time entries for one benchmark."""
    prof = entry.get("profile")
    if not prof:
        return ""
    lines = [f"\n=== cProfile: {entry['name']} ===", "Top cumulative (cum_ms):"]
    for row in prof["top_cum"]:
        lines.append(
            f"  {row['cum_ms']:>8.2f} ms (self {row['self_ms']:>7.2f} ms, {row['ncalls']:>6} calls)  {row['func']}"
        )
    lines.append("Top self (self_ms):")
    for row in prof["top_self"]:
        lines.append(
            f"  {row['self_ms']:>8.2f} ms (cum {row['cum_ms']:>8.2f} ms, {row['ncalls']:>6} calls)  {row['func']}"
        )
    return "\n".join(lines)


# Settings that change what a case measures; runs that differ in them can't be compared.
_WORKLOAD_KEYS = ("quick", "seed")


class IncompatibleRunsError(ValueError):
    """Two benchmark runs measured different workloads."""


def _pair(b: dict[str, t.Any], c: dict[str, t.Any], key: str, fmt: str) -> str:
    """Format ``key`` of both entries as ``base/cand``, with ``n/a`` for a missing measurement."""

    def one(entry: dict[str, t.Any]) -> str:
        value = entry.get(key)
        # In-process, the process peak only grows from case to case, so it isn't the case's.
        if value is None or (key == "peak_rss_mb" and not entry.get("memory_isolated")):
            return "n/a"
        return format(float(value), fmt)

    return f"{one(b)}/{one(c)}"


def compare_reports(baseline_path: pathlib.Path, candidate_path: pathlib.Path) -> str:
    """Compare baseline and candidate JSON benchmark outputs across timing and memory.

    Raises IncompatibleRunsError when the two runs used different workloads.
    """
    base_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    cand_data = json.loads(candidate_path.read_text(encoding="utf-8"))
    base_meta, cand_meta = base_data.get("meta") or {}, cand_data.get("meta") or {}
    mismatched = [
        f"{key}={base_meta.get(key)!r} vs {cand_meta.get(key)!r}"
        for key in _WORKLOAD_KEYS
        if base_meta.get(key) != cand_meta.get(key)
    ]
    if mismatched:
        raise IncompatibleRunsError(
            f"{baseline_path} and {candidate_path} ran different workloads: {', '.join(mismatched)}"
        )
    base_map = {b["name"]: b for b in base_data.get("benchmarks", [])}
    cand_map = {b["name"]: b for b in cand_data.get("benchmarks", [])}
    names = list(dict.fromkeys([*base_map.keys(), *cand_map.keys()]))

    header = (
        f"{'Benchmark':<30} {'BaseMed':>8} {'CandMed':>8} {'Delta%':>8} "
        f"{'BaseP95':>8} {'CandP95':>8} {'PkRSS(B/C)':>13} {'RunPk+(B/C)':>13} {'PyPk(B/C)':>13}"
    )
    sep = "-" * len(header)
    lines = [
        f"Baseline:  {baseline_path}",
        f"Candidate: {candidate_path}",
        sep,
        header,
        sep,
    ]
    speedups: list[float] = []
    for name in names:
        b = base_map.get(name)
        c = cand_map.get(name)
        if b is None or c is None:
            lines.append(f"{name:<30}  (missing in {'baseline' if b is None else 'candidate'})")
            continue
        if b.get("skipped") or c.get("skipped"):
            lines.append(f"{name:<30}  (skipped: {b.get('skipped') or c.get('skipped')})")
            continue
        b_med, c_med = float(b["median_ms"]), float(c["median_ms"])
        pct = f"{(c_med - b_med) / b_med * 100.0:>+7.1f}%" if b_med > 0 else f"{'n/a':>8}"
        if c_med > 0 and b_med > 0:
            speedups.append(b_med / c_med)
        lines.append(
            f"{name:<30} "
            f"{b_med:>8.1f} "
            f"{c_med:>8.1f} "
            f"{pct} "
            f"{float(b['p95_ms']):>8.1f} "
            f"{float(c['p95_ms']):>8.1f} "
            f"{_pair(b, c, 'peak_rss_mb', '.1f'):>13} "
            f"{_pair(b, c, 'run_peak_growth_mb', '+.1f'):>13} "
            f"{_pair(b, c, 'py_peak_mb', '.1f'):>13}"
        )
    lines.append(sep)
    if speedups:
        geo = math.exp(sum(math.log(s) for s in speedups) / len(speedups))
        lines.append(
            f"Geometric mean speedup (median_ms across {len(speedups)} cases): {geo:.2f}x"
        )
    return "\n".join(lines)


def gate_reports(
    baseline_path: pathlib.Path,
    candidate_path: pathlib.Path,
    *,
    markdown: pathlib.Path | None = None,
    fail: bool = False,
    acknowledged: bool = False,
) -> int:
    """Check the candidate against the baseline, write the summary and return the exit code.

    Returns 1 when a metric regressed and *fail* is set, unless the regressions
    are *acknowledged*.
    """
    base_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    cand_data = json.loads(candidate_path.read_text(encoding="utf-8"))
    checks = bench_gate.evaluate(base_data, cand_data)
    failed = bench_gate.regressions(checks)
    for check in failed:
        print(
            f"REGRESSION {check.scenario} {check.metric}: {check.base} -> {check.cand} "
            f"(limit {check.limit})"
        )
    if markdown is not None:
        summary = bench_gate.to_markdown(
            checks,
            base_data.get("meta") or {},
            cand_data.get("meta") or {},
            acknowledged=acknowledged,
            notes=bench_gate.uncompared(base_data, cand_data),
            runner=bench_gate.runner_factor(base_data, cand_data),
            raw_runner=bench_gate.raw_runner_ratio(base_data, cand_data),
        )
        markdown.parent.mkdir(parents=True, exist_ok=True)
        markdown.write_text(summary, encoding="utf-8")
    return 1 if failed and fail and not acknowledged else 0


def _commit() -> str | None:
    """Return the commit the run measured: CI's, or the checkout's."""
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip() or None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the benchmark suite."""
    parser = argparse.ArgumentParser(
        description="Run FlowDash performance and memory benchmarks or compare two JSON runs."
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run smaller datasets and fewer repeats for a fast smoke run.",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=None,
        help="Number of timed repeats after 1 warmup iteration (default: 7 full, 2 quick).",
    )
    parser.add_argument(
        "--filter",
        type=str,
        default=None,
        help="Only run benchmarks whose name contains this substring, or one of several separated by commas.",
    )
    parser.add_argument(
        "--profile",
        action="store_true",
        help="Collect and display top cProfile cumulative & self-time hotspots per benchmark.",
    )
    parser.add_argument(
        "--output",
        type=pathlib.Path,
        default=None,
        help="Write machine-readable JSON benchmark results to PATH.",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASELINE", "CANDIDATE"),
        type=pathlib.Path,
        default=None,
        help="Compare two JSON result files side by side and exit.",
    )
    parser.add_argument(
        "--markdown",
        type=pathlib.Path,
        default=None,
        help="With --compare, write a Markdown summary of the checks to PATH (e.g. a CI job summary).",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="With --compare, exit 1 when a counter, timing or memory check regressed.",
    )
    parser.add_argument(
        "--acknowledge",
        action="store_true",
        help="With --compare, report regressions as acknowledged and don't fail on them.",
    )
    iso_group = parser.add_mutually_exclusive_group()
    iso_group.add_argument(
        "--isolate-memory",
        dest="isolate_memory",
        action="store_true",
        default=None,
        help="Measure peak RSS in a fresh subprocess per benchmark (default in full mode).",
    )
    iso_group.add_argument(
        "--no-isolate-memory",
        dest="isolate_memory",
        action="store_false",
        help="Measure memory in-process without spawning per-benchmark subprocesses.",
    )
    parser.add_argument(
        "--_memory-worker",
        dest="memory_worker",
        type=str,
        default=None,
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running benchmarks, memory workers, or JSON comparisons."""
    args = _parse_args(argv)
    if args.memory_worker:
        data = run_memory_worker(args.memory_worker, quick=args.quick)
        print(json.dumps(data))
        return 0

    if args.compare:
        try:
            print(compare_reports(args.compare[0], args.compare[1]))
        except IncompatibleRunsError as exc:
            print(f"Can't compare: {exc}", file=sys.stderr)
            return 2
        return gate_reports(
            args.compare[0],
            args.compare[1],
            markdown=args.markdown,
            fail=args.fail_on_regression,
            acknowledged=args.acknowledge,
        )

    repeats = args.repeats if args.repeats is not None else (2 if args.quick else 7)
    if repeats < 1:
        raise ValueError(f"--repeats must be >= 1, got {repeats}")
    isolate_memory = (not args.quick) if args.isolate_memory is None else bool(args.isolate_memory)

    cases = build_benchmark_cases()
    if args.filter:
        needles = [n.strip().lower() for n in args.filter.split(",") if n.strip()]
        cases = [c for c in cases if any(n in c.name.lower() for n in needles)]
        if not cases:
            raise SystemExit(f"No benchmark matched filter {args.filter!r}.")

    print(
        f"Running {len(cases)} FlowDash benchmarks "
        f"(quick={args.quick}, repeats={repeats}, isolate_memory={isolate_memory}, "
        f"package={panel_flowdash.__file__})"
    )
    results: list[dict[str, t.Any]] = []
    for case in cases:
        res = run_benchmark(
            case,
            quick=args.quick,
            repeats=repeats,
            profile=args.profile,
            isolate_memory=isolate_memory,
        )
        results.append(res)

    print("")
    print(format_run_table(results))
    if args.profile:
        for entry in results:
            print(format_profile_section(entry))

    if args.output is not None:
        payload = {
            "meta": {
                "timestamp": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "commit": _commit(),
                "python": sys.version.split()[0],
                "platform": sys.platform,
                "package_file": str(panel_flowdash.__file__),
                "quick": args.quick,
                "repeats": repeats,
                "warmup": 1,
                "isolate_memory": isolate_memory,
                "seed": 42,
            },
            "benchmarks": results,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nWrote benchmark JSON to {args.output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
