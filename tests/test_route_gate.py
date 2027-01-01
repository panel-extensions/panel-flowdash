"""The route gate compares adjacent samples, never independent distributions."""

import json
import shutil
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from benchmarks import route_gate


def test_worker_uses_the_requested_checkout(tmp_path):
    """The base can lack APIs imported by the head's full benchmark suite."""
    root = Path(route_gate.__file__).resolve().parents[1]
    package = tmp_path / "src/panel_flowdash"
    shutil.copytree(
        root / "src/panel_flowdash", package, ignore=shutil.ignore_patterns("__pycache__")
    )
    project = tmp_path / "examples/wind_energy"
    project.mkdir(parents=True)
    (project / "__init__.py").write_text("""
import json
import os
import sys
from pathlib import Path

import panel_flowdash

store = panel_flowdash.AssetStore(os.environ["WIND_ENERGY_DB"])
Path("imports.json").write_text(json.dumps({
    "package": panel_flowdash.__file__, "paths": sys.path, "suite": "run_benchmarks" in sys.modules,
}))
""")
    with route_gate.worker(tmp_path, "wind_energy") as pipe:
        assert "Browse" in pipe.recv()
    imports = json.loads((tmp_path / "imports.json").read_text())
    assert Path(imports["package"]).resolve().parent == package.resolve()
    sources = [Path(p) for p in imports["paths"] if Path(p) in (root / "src", tmp_path / "src")]
    assert sources[0] == tmp_path / "src"
    assert not imports["suite"]


def test_worker_kills_a_process_that_ignores_termination(monkeypatch, tmp_path):
    ctx = route_gate.multiprocessing.get_context("spawn")
    proc = Mock()
    proc.is_alive.return_value = True
    monkeypatch.setattr(ctx, "Process", Mock(return_value=proc))
    with route_gate.worker(tmp_path, "wind_energy"):
        pass
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert len(proc.join.call_args_list) == 2
    assert all(call.kwargs["timeout"] > 0 for call in proc.join.call_args_list)


def test_warmup_is_discarded_and_each_route_alternates():
    calls = []

    def measure(side, name):
        calls.append((side, name))
        return len(calls)

    results = route_gate.paired(["Browse", "Climate"], measure)
    assert [side for side, name in calls if name == "Browse"] == [
        "head",
        "base",
        "base",
        "head",
    ] * 2
    assert [side for side, name in calls if name == "Climate"] == [
        "base",
        "head",
        "head",
        "base",
    ] * 2
    assert results["Browse"] == [
        {"base": 5, "head": 6},
        {"base": 10, "head": 9},
        {"base": 13, "head": 14},
    ]


def samples(metric, base, head):
    return {
        "Browse": [
            {"base": {metric: a}, "head": {metric: b}} for a, b in zip(base, head, strict=True)
        ]
    }


@pytest.mark.parametrize(
    ("metric", "base", "limit"),
    [
        ("factory ms", 100, 115),
        ("first ms", 10, 15),
        ("settled ms", 1000, 1150),
        ("models", 500, 510),
        ("models", 40, 42),
        ("document bytes", 100000, 102000),
        ("patch bytes", 0, 1024),
    ],
)
def test_gate_requires_every_pair_to_exceed_both_limits(metric, base, limit):
    report, failed = route_gate.summary(samples(metric, [base] * 3, [limit + 1, limit, limit + 1]))
    assert not failed
    assert "2/3" in report
    report, failed = route_gate.summary(samples(metric, [base] * 3, [limit + 1] * 3))
    assert failed
    assert f"Regressions: Browse: {metric}" in report
    assert "3/3" in report


def test_unknown_counts_do_not_inherit_the_byte_threshold():
    with pytest.raises(ValueError, match="Unknown metric: 'patches'"):
        route_gate.summary(samples("patches", [1], [100]))


def test_a_large_median_change_does_not_replace_paired_comparisons():
    results = samples("route ms", [100, 200, 300], [400, 500, 320])
    report, failed = route_gate.summary(results)
    assert not failed
    assert "| 200.0 | 400.0 | +100.0% | 2/3 |" in report


@pytest.mark.parametrize(
    ("flags", "code"), [([], 1), (["--acknowledge"], 0), (["--report-only"], 0)]
)
def test_regressions_stay_visible_on_acknowledged_prs_and_main(monkeypatch, tmp_path, flags, code):
    results = samples("route ms", [100] * 3, [125] * 3)
    monkeypatch.setattr(route_gate, "compare", lambda trees: results)
    raw, summary = tmp_path / "routes.json", tmp_path / "summary.md"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "route_gate.py",
            "base",
            "head",
            "--output",
            str(raw),
            "--markdown",
            str(summary),
            *flags,
        ],
    )
    assert route_gate.main() == code
    assert json.loads(raw.read_text()) == results
    report = summary.read_text()
    assert "Browse: route ms" in report
    assert ("benchmark-ok" in report) == ("--acknowledge" in flags)
