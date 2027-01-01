"""Write tests/durations.json, which balances the CI unit test shards, from a CI run.

Download the Linux test-314 shards' durations and merge them:

    gh run download <run-id> -p 'unit_durations_Linux_test-314_*' -D /tmp/unit-durations
    python scripts/unit_durations.py /tmp/unit-durations

Only tests taking at least ``MIN_SECONDS`` are listed; the rest share the mean
of their durations as ``__default__``, which keeps the file small without
changing how the shards balance.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

MIN_SECONDS = 0.5
# tests/conftest.py ignores a __default__ of 0 and falls back to the median of
# the listed (slow) tests, so the shared default never rounds below this.
MIN_DEFAULT = 0.001
OUT = Path(__file__).parent.parent / "tests" / "durations.json"


def _load(path: Path) -> dict[str, float]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object of test durations")
    for nodeid, seconds in data.items():
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, int | float)
            or not math.isfinite(seconds)
            or seconds < 0
        ):
            raise ValueError(f"{path}: {nodeid!r} has an invalid duration {seconds!r}")
    return {nodeid: float(seconds) for nodeid, seconds in data.items()}


def merge(folder: Path, out: Path = OUT) -> int:
    """Merge the durations under *folder* into *out* and return how many tests it lists."""
    merged: dict[str, float] = {}
    for path in sorted(folder.glob("*/unit_durations.json")):
        merged.update(_load(path))
    if not merged:
        raise ValueError(f"No */unit_durations.json under {folder}")
    short = [seconds for seconds in merged.values() if seconds < MIN_SECONDS]
    default = round(sum(short) / len(short), 3) if short else 0.1
    durations = {"__default__": max(default, MIN_DEFAULT)}
    durations.update(
        sorted((nodeid, seconds) for nodeid, seconds in merged.items() if seconds >= MIN_SECONDS)
    )
    out.write_text(json.dumps(durations, indent=2) + "\n", encoding="utf-8")
    return len(durations) - 1


def main(argv: list[str] | None = None) -> None:
    """Merge the shard durations in the folder given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="the folder gh run download wrote the shards to")
    args = parser.parse_args(argv)
    try:
        listed = merge(args.folder)
    except ValueError as error:
        sys.exit(str(error))
    print(f"{listed} tests listed in {OUT}")  # noqa: T201


if __name__ == "__main__":
    main()
