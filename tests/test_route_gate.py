"""The route gate compares adjacent samples, never independent distributions."""

import json
import sys

import pytest

from benchmarks import route_gate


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
