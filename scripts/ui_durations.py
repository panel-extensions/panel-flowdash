"""Build the per-test durations that ``--shard`` balances the UI suite with.

Each UI shard on CI uploads the setup + call + teardown time of its tests as a
``ui_durations_<OS>_<shard>`` artifact. One run's timings vary a lot with the
runner it lands on, so this takes the median of each test over several runs.

    # The median over the Linux shards of the last five CI runs that timed them,
    # on any branch, so a test added in a PR is timed from that PR's first run
    python scripts/ui_durations.py fetch --runs 5 -o tests/ui/durations.json

    # The median over runs already downloaded, one directory per run
    python scripts/ui_durations.py merge /tmp/run1 /tmp/run2 -o tests/ui/durations.json

``fetch`` needs the GitHub CLI, signed in or with ``GH_TOKEN`` set.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ARTIFACT_PREFIX = "ui_durations_"
DEFAULT_REPO = "panel-extensions/panel-flowdash"


def parse_durations(data: object) -> dict[str, float]:
    """Return the entries of a durations mapping whose times are finite, non-negative numbers.

    Anything that is not such a mapping yields nothing, so one malformed artifact
    cannot end up in the plan every shard partitions the suite with.
    """
    if not isinstance(data, dict):
        return {}
    return {
        str(nodeid): float(seconds)
        for nodeid, seconds in data.items()
        if isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and math.isfinite(seconds)
        and seconds >= 0
    }


def read_durations(path: Path) -> dict[str, float]:
    """Return the valid durations in the JSON file at *path*, or none if it can't be read."""
    try:
        return parse_durations(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def read_run(directory: Path, os_name: str, prefix: str = ARTIFACT_PREFIX) -> dict[str, float]:
    """Return the durations of one run, merged over the shards of *os_name* under *directory*."""
    merged: dict[str, float] = {}
    for path in sorted(directory.glob(f"{prefix}{os_name}_*/*.json")):
        merged.update(read_durations(path))
    return merged


def median_durations(runs: list[dict[str, float]]) -> dict[str, float]:
    """Return each test's median over the *runs* that timed it, sorted by node id."""
    samples: dict[str, list[float]] = {}
    for run in runs:
        for nodeid, seconds in run.items():
            samples.setdefault(nodeid, []).append(seconds)
    return {nodeid: round(statistics.median(samples[nodeid]), 2) for nodeid in sorted(samples)}


def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def fetch_runs(
    repo: str, branch: str, workflow: str, count: int, os_name: str, into: Path, prefix: str
):
    """Download the durations of the last *count* completed runs that uploaded them.

    Failed and cancelled runs count too: shards that finished still timed their
    tests, and the median absorbs a failed test's reruns.
    """
    branch_filter = ("--branch", branch) if branch else ()
    listed = _gh(
        "run", "list", "--repo", repo, *branch_filter, "--workflow", workflow,
        "--status", "completed", "--limit", str(count * 8), "--json", "databaseId",
    )  # fmt: skip
    runs = []
    for entry in json.loads(listed):
        if len(runs) == count:
            break
        target = into / str(entry["databaseId"])
        try:
            _gh(
                "run", "download", str(entry["databaseId"]), "--repo", repo,
                "--pattern", f"{prefix}{os_name}_*", "--dir", str(target),
            )  # fmt: skip
        except subprocess.CalledProcessError:
            # Runs that changed no code, or were cancelled early, uploaded nothing.
            continue
        if durations := read_run(target, os_name, prefix):
            runs.append(durations)
    return runs


def write(durations: dict[str, float], out: Path) -> None:
    """Write *durations* as the JSON file ``--durations-file`` reads."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(durations, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="Download and merge the artifacts of recent CI runs.")
    fetch.add_argument("--runs", type=int, default=5)
    fetch.add_argument("--repo", default=DEFAULT_REPO)
    fetch.add_argument("--branch", default="", help="Only runs on this branch (default: any).")
    fetch.add_argument("--workflow", default="ci.yml")
    merge = sub.add_parser("merge", help="Merge runs already downloaded, one directory per run.")
    merge.add_argument("directories", nargs="+", type=Path)
    for command in (fetch, merge):
        command.add_argument("--os", dest="os_name", default="Linux")
        command.add_argument(
            "--prefix", default=ARTIFACT_PREFIX, help="Artifact name before <OS>_<shard>."
        )
        command.add_argument(
            "--fallback",
            type=Path,
            help="A durations file whose times are kept for tests no run timed.",
        )
        command.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "fetch":
        with tempfile.TemporaryDirectory() as tmp:
            runs = fetch_runs(
                args.repo,
                args.branch,
                args.workflow,
                args.runs,
                args.os_name,
                Path(tmp),
                args.prefix,
            )
    else:
        runs = [
            durations
            for d in args.directories
            if (durations := read_run(d, args.os_name, args.prefix))
        ]
    if not runs:
        print(f"No {args.prefix}{args.os_name}_* artifacts found.", file=sys.stderr)  # noqa: T201
        return 1
    durations = median_durations(runs)
    if args.fallback and args.fallback.is_file():
        kept = read_durations(args.fallback)
        durations = dict(sorted({**kept, **durations}.items()))
    write(durations, args.output)
    print(f"Wrote {len(durations)} tests from {len(runs)} runs to {args.output}")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
