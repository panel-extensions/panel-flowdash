"""Smoke tests for the in-repo FlowDash performance and memory benchmark suite."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

_BENCH_PATH = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "run_benchmarks.py"


def _load_bench_module():
    spec = importlib.util.spec_from_file_location("fd_run_benchmarks", _BENCH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fd_run_benchmarks"] = module
    spec.loader.exec_module(module)
    return module


def test_benchmark_suite_quick_and_compare(tmp_path):
    bench = _load_bench_module()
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
    assert "py_peak_mb" in entry

    cand_json.write_text(json.dumps(payload), encoding="utf-8")
    report = bench.compare_reports(base_json, cand_json)
    assert "store_list_200" in report
    assert "1.00x" in report
