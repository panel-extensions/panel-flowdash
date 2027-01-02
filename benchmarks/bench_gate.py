"""Compare a benchmark run with a baseline and decide whether it regressed.

Counters (see ``bench_counters``) and the deterministic metrics a case lists
in ``gated`` count work, so they gate strictly: a rise of more than
``COUNTER_LIMIT`` fails. Timings and the Python heap peak move with the
runner, so they gate leniently: the median must rise by more than
``TIMING_LIMIT`` beyond the noise of both runs, the larger spread of their
repeats (slowest minus fastest), and never by less than an absolute floor. Metrics a
case marks ``noisy`` and the RSS growth of a run are reported, marked when
beyond their limit, but never gate.

Runs record how they counted patches (``meta.patch_counting``, see
``bench_counters.PATCH_COUNTING``). When the baseline counted them another
way, as a run on main from before the current method does, the patch counters
are shown but not gated; the next run on main is a baseline for them again.

A shared CI runner can be uniformly slower than the one that measured main:
every case of a run then takes 30-60% longer. So when the candidate's typical
case is slower than main's, each timing is compared with main's scaled by that
factor (see :func:`runner_factor`), which leaves the gate to catch the cases that
slowed down more than the rest. The factor is capped at ``RUNNER_MAX_FACTOR``, so
a slowdown shared by every case still fails beyond that cap times the timing
limit (1.75 x 1.4 = 2.45x).
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

COUNTER_COLUMNS = (
    ("bokeh_patches", "Patches"),
    ("ws_patch_bytes", "Patch bytes"),
    ("param_watchers", "Watchers"),
    ("node_executions", "Node runs"),
    ("queries", "Queries"),
    ("bokeh_models_created", "Models new"),
    ("parameterized_created", "Params new"),
)
GATED_COUNTERS = tuple(key for key, _ in COUNTER_COLUMNS)
PATCH_COUNTERS = frozenset({"bokeh_patches", "ws_patch_bytes"})

COUNTER_LIMIT = 0.10
# A counter may rise by this much regardless of its size, so 1 -> 2 patches isn't +100%.
COUNTER_SLACK = 2
# Counters where any rise is a regression: one failed tool call is a broken tool.
EXACT_COUNTERS = frozenset({"tool_errors"})
TIMING_LIMIT = 0.40
TIMING_FLOOR_MS = 5.0
# Fewer comparable timings than this and the runner's speed isn't estimated.
RUNNER_MIN_CASES = 4
# Observed runner spread is 1.27-1.66x; a larger median is a regression shared by every case.
RUNNER_MAX_FACTOR = 1.75
MEMORY_LIMIT = 0.40
MEMORY_FLOOR_MB = 1.0
# How much a run grows the process RSS moves with the allocator and the
# runner, so it is reported against a wider floor and never fails.
RSS_FLOOR_MB = 10.0

REGRESSED, IMPROVED, OK, NOISY, NEW, MISSING, RECOUNTED = (
    "regressed",
    "improved",
    "ok",
    "noisy",
    "new",
    "missing",
    "recounted",
)


@dataclass
class Check:
    """How one metric of one scenario compares with the baseline."""

    scenario: str
    metric: str
    kind: str  # "counter", "timing" or "memory"
    base: float | None
    cand: float | None
    status: str
    limit: str = ""

    @property
    def change(self) -> float | None:
        if self.base in (None, 0) or self.cand is None:
            return None
        return (self.cand - self.base) / self.base


def short_count(value: t.Any) -> str:
    """Format a count compactly: 1234 -> 1,234 and 2_345_678 -> 2.35M."""
    if value is None:
        return "-"
    value = float(value)
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    return f"{value:,.0f}"


def _counter_check(scenario: str, metric: str, base: t.Any, cand: t.Any) -> Check:
    exact = metric in EXACT_COUNTERS
    limit = "any rise" if exact else f"+{COUNTER_LIMIT:.0%}"
    if base is None:
        return Check(scenario, metric, "counter", None, cand, NEW, limit)
    if cand is None:
        return Check(scenario, metric, "counter", base, None, MISSING, limit)
    base, cand = float(base), float(cand)
    if exact:
        rose = cand > base
    else:
        rose = cand > base * (1 + COUNTER_LIMIT) and cand - base > COUNTER_SLACK
    if rose:
        status = REGRESSED
    elif cand < base * (1 - COUNTER_LIMIT) and base - cand > COUNTER_SLACK:
        status = IMPROVED
    else:
        status = OK
    return Check(scenario, metric, "counter", base, cand, status, limit)


def _lenient_check(
    scenario: str,
    metric: str,
    kind: str,
    base: t.Any,
    cand: t.Any,
    *,
    ratio: float,
    noise: float,
    noisy: bool,
) -> Check:
    limit = f"+{ratio:.0%} beyond {noise:,.1f}"
    if base is None or cand is None:
        return Check(scenario, metric, kind, base, cand, NEW if base is None else MISSING, limit)
    base, cand = float(base), float(cand)
    if cand - noise > base * (1 + ratio):
        status = NOISY if noisy else REGRESSED
    elif cand + noise < base / (1 + ratio):
        status = IMPROVED
    else:
        status = OK
    return Check(scenario, metric, kind, base, cand, status, limit)


def _spread(entry: dict[str, t.Any]) -> float:
    """Return how far a run's repeats spread, slowest minus fastest."""
    if "max_ms" in entry and "min_ms" in entry:
        return float(entry["max_ms"]) - float(entry["min_ms"])
    return float(entry.get("iqr_ms") or 0.0)


def _compared(
    base_data: dict[str, t.Any], cand_data: dict[str, t.Any]
) -> t.Iterator[tuple[dict[str, t.Any], dict[str, t.Any]]]:
    """Yield the baseline and candidate entries of each scenario both runs measured."""
    base_map = {b["name"]: b for b in base_data.get("benchmarks", [])}
    for c in cand_data.get("benchmarks", []):
        b = base_map.get(c["name"])
        if b is not None and not c.get("skipped") and not b.get("skipped"):
            yield b, c


def raw_runner_ratio(base_data: dict[str, t.Any], cand_data: dict[str, t.Any]) -> float:
    """Return the median over the cases of the candidate's time over main's, or 1 if too few."""
    ratios = sorted(
        float(c["median_ms"]) / float(b["median_ms"])
        for b, c in _compared(base_data, cand_data)
        if b.get("median_ms") and c.get("median_ms") and "median_ms" not in (c.get("noisy") or ())
    )
    if len(ratios) < RUNNER_MIN_CASES:
        return 1.0
    mid = len(ratios) // 2
    return ratios[mid] if len(ratios) % 2 else (ratios[mid - 1] + ratios[mid]) / 2


def runner_factor(base_data: dict[str, t.Any], cand_data: dict[str, t.Any]) -> float:
    """Return how much slower the candidate's runner is than the baseline's, at least 1.

    The median over the cases of the candidate's median time over main's, so
    one case that regressed doesn't move it. A faster runner isn't scaled down:
    a case bound by the browser or by sleeps barely speeds up with it, and would
    then read as a regression. It is capped at ``RUNNER_MAX_FACTOR`` so a change
    that slows every case alike can't be divided out.
    """
    median = raw_runner_ratio(base_data, cand_data)
    return min(RUNNER_MAX_FACTOR, max(1.0, median))


def _patch_counting(data: dict[str, t.Any]) -> str | None:
    return (data.get("meta") or {}).get("patch_counting")


def patches_recounted(base_data: dict[str, t.Any], cand_data: dict[str, t.Any]) -> bool:
    """Whether the two runs counted patches differently, so their patch counters can't be compared."""
    return _patch_counting(base_data) != _patch_counting(cand_data)


def evaluate(base_data: dict[str, t.Any], cand_data: dict[str, t.Any]) -> list[Check]:
    """Return the checks of every scenario both runs measured, in the candidate's order."""
    base_map = {b["name"]: b for b in base_data.get("benchmarks", [])}
    factor = runner_factor(base_data, cand_data)
    recounted = patches_recounted(base_data, cand_data)
    checks: list[Check] = []
    for c in cand_data.get("benchmarks", []):
        name = c["name"]
        b = base_map.get(name)
        if c.get("skipped") or (b is not None and b.get("skipped")):
            continue
        if b is None:
            checks.append(Check(name, "median_ms", "timing", None, c.get("median_ms"), NEW))
            continue
        noisy = set(c.get("noisy") or ())
        b_counts, c_counts = b.get("counters") or {}, c.get("counters") or {}
        for key in GATED_COUNTERS:
            if key in b_counts or key in c_counts:
                check = _counter_check(name, key, b_counts.get(key), c_counts.get(key))
                if recounted and key in PATCH_COUNTERS:
                    check.status = RECOUNTED
                    check.limit = "not gated, counted differently on main"
                checks.append(check)
        b_gated, c_gated = b.get("gated") or {}, c.get("gated") or {}
        for key in dict.fromkeys([*b_gated, *c_gated]):
            checks.append(_counter_check(name, key, b_gated.get(key), c_gated.get(key)))
        timing_noise = max(_spread(b), _spread(c), TIMING_FLOOR_MS)
        timing = _lenient_check(
            name,
            "median_ms",
            "timing",
            None if b.get("median_ms") is None else float(b["median_ms"]) * factor,
            c.get("median_ms"),
            ratio=TIMING_LIMIT,
            noise=timing_noise,
            noisy="median_ms" in noisy,
        )
        timing.base = b.get("median_ms")
        if factor > 1:
            timing.limit += f" on a {factor:.2f}x slower runner"
        checks.append(timing)
        if "py_peak_mb" in b or "py_peak_mb" in c:
            checks.append(
                _lenient_check(
                    name,
                    "py_peak_mb",
                    "memory",
                    b.get("py_peak_mb"),
                    c.get("py_peak_mb"),
                    ratio=MEMORY_LIMIT,
                    noise=MEMORY_FLOOR_MB,
                    noisy="py_peak_mb" in noisy,
                )
            )
        if "run_peak_growth_mb" in b or "run_peak_growth_mb" in c:
            checks.append(
                _lenient_check(
                    name,
                    "run_peak_growth_mb",
                    "memory",
                    b.get("run_peak_growth_mb"),
                    c.get("run_peak_growth_mb"),
                    ratio=MEMORY_LIMIT,
                    noise=RSS_FLOOR_MB,
                    noisy=True,
                )
            )
    return checks


def uncompared(base_data: dict[str, t.Any], cand_data: dict[str, t.Any]) -> list[str]:
    """Return a note for each scenario one of the runs skipped or doesn't have, and for recounted patches."""
    base_map = {b["name"]: b for b in base_data.get("benchmarks", [])}
    cand_map = {c["name"]: c for c in cand_data.get("benchmarks", [])}
    notes = []
    if patches_recounted(base_data, cand_data):
        notes.append(
            "Patches and patch bytes: main counted them "
            f"{_patch_counting(base_data) or 'after the run'}, this run "
            f"{_patch_counting(cand_data) or 'after the run'}, so they are shown but not gated"
        )
    for name in {**base_map, **cand_map}:
        b, c = base_map.get(name), cand_map.get(name)
        if c is None:
            notes.append(f"{name}: not in this run")
        elif c.get("skipped"):
            notes.append(f"{name}: skipped in this run ({c['skipped']})")
        elif b is not None and b.get("skipped"):
            notes.append(f"{name}: skipped on main ({b['skipped']})")
    return notes


def regressions(checks: list[Check]) -> list[Check]:
    """Return the checks that fail the run."""
    return [c for c in checks if c.status == REGRESSED]


def _fmt(value: float | None, kind: str) -> str:
    if value is None:
        return "n/a"
    if kind == "timing":
        return f"{value:,.1f}"
    if kind == "memory":
        return f"{value:,.2f}"
    return short_count(value)


def _pct(change: float | None) -> str:
    return "n/a" if change is None else f"{change:+.1%}"


_MARKS = {REGRESSED: "❌", IMPROVED: "✅", NOISY: "⚠️"}


def _cell(check: Check | None) -> str:
    if check is None:
        return "-"
    if check.base is None or check.cand is None or check.base == check.cand:
        return _fmt(check.cand if check.cand is not None else check.base, check.kind)
    mark = _MARKS.get(check.status, "")
    text = (
        f"{_fmt(check.base, check.kind)} → {_fmt(check.cand, check.kind)} ({_pct(check.change)})"
    )
    return f"{mark} {text}".strip()


def to_markdown(
    checks: list[Check],
    base_meta: dict[str, t.Any],
    cand_meta: dict[str, t.Any],
    *,
    acknowledged: bool = False,
    notes: t.Sequence[str] = (),
    runner: float = 1.0,
    raw_runner: float | None = None,
) -> str:
    """Render the checks as a job summary: the verdict, the regressions, then every scenario."""
    failed = regressions(checks)
    base_ref = base_meta.get("commit") or "baseline"
    workload = "quick" if cand_meta.get("quick") else "full"
    lines = ["## FlowDash benchmarks", ""]
    if failed:
        verdict = f"**{len(failed)} regression{'s' if len(failed) != 1 else ''}**"
        if acknowledged:
            verdict += ", acknowledged by the `benchmark-ok` label"
    else:
        verdict = "**No regressions**"
    lines.append(
        f"{verdict} against main `{str(base_ref)[:10]}` from {base_meta.get('timestamp', '?')} "
        f"({workload} suite, median of {cand_meta.get('repeats', '?')} repeats). Counters fail "
        f"above +{COUNTER_LIMIT:.0%}; timings and the Python heap peak above "
        f"+{TIMING_LIMIT:.0%} beyond noise."
    )
    if runner > 1:
        if raw_runner is not None and raw_runner > runner:
            lines[-1] += (
                f" The median case took {raw_runner:.2f}x main's time, more than a runner's "
                f"{runner:.2f}x, so timings are compared with main's scaled by {runner:.2f}x only."
            )
        else:
            lines[-1] += (
                f" This runner took {runner:.2f}x main's time on the median case, so timings are "
                "compared with main's scaled by that much."
            )
    if notes:
        lines += ["", "Not compared:"]
        lines += [f"- {note}" for note in notes]
    if failed:
        lines += [
            "",
            "| Scenario | Metric | main | PR | Change | Limit |",
            "| --- | --- | ---: | ---: | ---: | --- |",
        ]
        for c in failed:
            lines.append(
                f"| {c.scenario} | {c.metric} | {_fmt(c.base, c.kind)} | {_fmt(c.cand, c.kind)} "
                f"| {_pct(c.change)} | {c.limit} |"
            )
    noisy = [c for c in checks if c.status == NOISY]
    if noisy:
        lines += ["", "Known-noisy metrics beyond their limit, not gated:"]
        lines += [
            f"- {c.scenario} {c.metric}: {_fmt(c.base, c.kind)} → {_fmt(c.cand, c.kind)} "
            f"({_pct(c.change)})"
            for c in noisy
        ]

    by_scenario: dict[str, dict[str, Check]] = {}
    for c in checks:
        by_scenario.setdefault(c.scenario, {})[c.metric] = c
    columns = [
        ("median_ms", "Median ms"),
        ("py_peak_mb", "Py peak MB"),
        ("run_peak_growth_mb", "RSS growth MB"),
        *COUNTER_COLUMNS,
    ]
    lines += [
        "",
        "| Scenario | " + " | ".join(label for _, label in columns) + " |",
        "| --- |" + " ---: |" * len(columns),
    ]
    for scenario, metrics in by_scenario.items():
        cells = [_cell(metrics.get(key)) for key, _ in columns]
        lines.append(f"| {scenario} | " + " | ".join(cells) + " |")

    shown = {key for key, _ in columns}
    extra = [c for c in checks if c.metric not in shown]
    if extra:
        lines += [
            "",
            "<details><summary>Scenario metrics gated like counters</summary>",
            "",
            "| Scenario | Metric | main → PR |",
            "| --- | --- | ---: |",
        ]
        lines += [f"| {c.scenario} | {c.metric} | {_cell(c)} |" for c in extra]
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"
