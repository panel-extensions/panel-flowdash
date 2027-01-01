"""Write tests/durations.json, which balances the CI unit test shards, from a CI run.

Download the Linux test-314 shards' durations and merge them:

    gh run download <run-id> -p 'unit_durations_Linux_test-314_*' -D /tmp/unit-durations
    python scripts/unit_durations.py /tmp/unit-durations

Only tests taking at least ``MIN_SECONDS`` are listed; the rest share the mean
of their durations as ``__default__``, which keeps the file small without
changing how the shards balance.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MIN_SECONDS = 0.5
OUT = Path(__file__).parent.parent / "tests" / "durations.json"


def main(folder: str) -> None:
    """Merge the durations under *folder* into tests/durations.json."""
    merged: dict[str, float] = {}
    for path in sorted(Path(folder).glob("*/unit_durations.json")):
        merged.update(json.loads(path.read_text(encoding="utf-8")))
    if not merged:
        sys.exit(f"No */unit_durations.json under {folder}")
    short = [seconds for seconds in merged.values() if seconds < MIN_SECONDS]
    durations = {"__default__": round(sum(short) / len(short), 3) if short else 0.1}
    durations.update(
        sorted((nodeid, seconds) for nodeid, seconds in merged.items() if seconds >= MIN_SECONDS)
    )
    OUT.write_text(json.dumps(durations, indent=2) + "\n", encoding="utf-8")
    print(f"{len(durations) - 1} of {len(merged)} tests listed in {OUT}")  # noqa: T201


if __name__ == "__main__":
    main(sys.argv[1])
