"""Compare served FlowDash routes in two compiled checkouts on the same runner."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import re
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

PAIRS = 3
FIRST = {
    "Browse": ".flowdash-dashboard-card",
    "Fleet Overview": ".vega-embed svg.marks",
    "Fleet Layout": ".vega-embed svg.marks",
    "Saved Chat": ".flowdash-explore",
    "Climate": ".vega-embed svg.marks",
    "Climate report": ".fd-report-text",
}


def _start(tree, pipe, project, directory):
    # Spawn before importing either FlowDash or the example's top-level Sources package.
    os.chdir(tree)
    sys.path[:0] = [str(tree / "src"), str(Path(__file__).parent)]
    from route_worker import run

    run(pipe, project, directory)


@contextmanager
def worker(tree, project):
    """Keep a project's caches warm across sessions, then stop its server on exit."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    with parent, child, TemporaryDirectory() as tmp:
        proc = ctx.Process(target=_start, args=(tree.resolve(), child, project, Path(tmp)))
        proc.start()
        child.close()
        try:
            yield parent
        finally:
            proc.terminate()
            proc.join(timeout=10)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=5)


def browser_sample(browser, cache, url, name, timeout=None):
    """Wait for the route's actual content, then read both timestamps from Chromium."""
    with browser.new_context(viewport={"width": 1440, "height": 1050}) as context:
        if timeout is not None:
            context.set_default_timeout(timeout)
        # Playwright reads "https://**" as a URL and only matches paths ending in "/".
        context.route(re.compile(r"^https://"), cache)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error.stack or str(error)))
        try:
            return _sample(page, url, name)
        except Exception as error:
            if errors:
                error.add_note("Page errors:\n" + "\n".join(errors))
            raise


def _sample(page, url, name):
    script = Path(__file__).with_name("observe_route.js").read_text()
    page.add_init_script(script.replace("FIRST_SELECTOR", json.dumps(FIRST[name])))
    page.goto(url)
    page.locator(FIRST[name]).first.wait_for()
    charts = page.locator(".vega-embed svg.marks")
    if name.startswith("Fleet"):
        charts.nth(1).wait_for()
        # Wait for the table itself, not its rows: Panel's Tabulator can drop a
        # columns change that arrives while the table is building and stay empty.
        page.locator(".tabulator").filter(visible=True).first.wait_for()
        if name == "Fleet Layout":
            layout = page.get_by_role("button", name="Layout", exact=True)
            layout.and_(page.locator("[aria-pressed=true]")).first.wait_for()
    if name.startswith("Climate"):
        charts.nth(2).wait_for()
    if name.startswith("Fleet") or name == "Climate":
        page.locator(".bk-panel-models-deckgl-DeckGLPlot canvas").first.wait_for()
    page.wait_for_function("window.routeSettled()")
    return page.evaluate("""() => ({'first ms': window.firstSeen,
        'settled ms': Math.max(window.changed, window.firstSeen)})""")


def paired(names, measure):
    """Discard one warm-up, alternate which checkout goes first, keep each pair together."""
    results = {name: [] for name in names}
    for i in range(-1, PAIRS):
        for j, name in enumerate(names):
            order = ("base", "head") if (i + j) % 2 == 0 else ("head", "base")
            pair = {side: measure(side, name) for side in order}
            if i >= 0:
                results[name].append(pair)
                print(f"{name} {i + 1}: {pair}", flush=True)
    return results


def _project_samples(pipes, browser, cache):
    paths = {side: pipe.recv() for side, pipe in pipes.items()}

    def request(side, name):
        pipes[side].send(name)
        return pipes[side].recv()

    results = paired(paths["base"], request)
    # The same workers now serve the examples on loopback instead of mocking sessions.
    ports = {side: request(side, None) for side in pipes}

    def load(side, name):
        url = f"http://127.0.0.1:{ports[side]}{paths[side][name]}"
        return browser_sample(browser, cache, url, name)

    for name, samples in paired(paths["base"], load).items():
        for pair, sample in zip(results[name], samples, strict=True):
            for side in pipes:
                pair[side].update(sample[side])
    return results


def compare(trees):
    """Run one project at a time so only two FlowDash processes share the runner."""
    from bench_helpers import cache_external_resources
    from playwright.sync_api import sync_playwright

    cache = cache_external_resources()
    results = {}
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for project in ("wind_energy", "climate"):
            with ExitStack() as stack:
                pipes = {
                    side: stack.enter_context(worker(tree, project))
                    for side, tree in trees.items()
                }
                results.update(_project_samples(pipes, browser, cache))
    return results


def _regressed(metric, base, head):
    if metric.endswith(" ms"):
        return head - base > max(5, base * 0.15)
    if metric == "models":
        return head - base > max(2, base * 0.02)
    if metric.endswith(" bytes"):
        return head - base > max(1024, base * 0.02)
    raise ValueError(f"Unknown metric: {metric!r}")


def summary(results, acknowledged=False):
    """Report medians but gate on the differences within each pair."""
    failures = []
    rows = []
    for name, pairs in results.items():
        for metric in pairs[0]["base"]:
            values = [(pair["base"][metric], pair["head"][metric]) for pair in pairs]
            base, head = map(median, zip(*values, strict=True))
            votes = sum(_regressed(metric, a, b) for a, b in values)
            if votes == len(pairs):
                failures.append(f"{name}: {metric}")
            fmt = ",.1f" if metric.endswith(" ms") else ","
            delta = f"{(head - base) / base:+.1%}" if base else "n/a"
            rows.append(
                f"| {name} | {metric} | {base:{fmt}} | {head:{fmt}} | {delta} | {votes}/{len(pairs)} |"
            )
    verdict = "No regressions"
    if failures:
        verdict = "Accepted by `benchmark-ok`" if acknowledged else "Regressions"
        verdict += ": " + ", ".join(failures)
    return "\n".join(
        [
            "## Paired route benchmarks",
            "",
            verdict,
            "",
            "Medians. A regression must exceed the limit in every pair: +15% and 5 ms for times, "
            "+2% and 2 models or 1 KiB for counts.",
            "",
            "| Route | Metric | Base | Head | Change | Over limit |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
            *rows,
            "",
        ]
    ), bool(failures) and not acknowledged


def main():
    """Write the summary and raw pairs even when a regression fails the job."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--acknowledge", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    results = compare({"base": args.base.resolve(), "head": args.head.resolve()})
    if args.output:
        args.output.write_text(json.dumps(results, indent=2) + "\n")
    report, failed = summary(results, args.acknowledge)
    print(report)
    if args.markdown:
        args.markdown.write_text(report)
    return int(failed and not args.report_only)


if __name__ == "__main__":
    os.environ["PYTHONHASHSEED"] = "0"
    sys.exit(main())
