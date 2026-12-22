"""Choose and prune the per-instance Litestream replicas under $LITESTREAM_REPLICA_URL.

    python replica.py candidates gs://bucket/replicas  # the replicas to restore from, newest first
    python replica.py prune gs://bucket/replicas       # drop old ones, see KEEP

Every instance replicates to a directory of its own, ``<base>/<start time>-<random>/``:
Litestream 0.5 keeps no generations, so two instances writing one replica (an old revision
still serving open tabs while a new one starts) interleave their transaction ids and corrupt
it. An instance restores from the replica of the instance that started last, or the one
before it if that fails. Works with ``gs://`` (through the metadata server's token, as on
Cloud Run) and ``file://`` URLs.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

# Replicas kept besides the newest, and how long any replica written to recently is kept.
KEEP = 3
RECENT = 7 * 24 * 3600


def _token() -> str:
    request = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)["access_token"]


def _gcs(method: str, url: str):
    request = urllib.request.Request(
        url, method=method, headers={"Authorization": f"Bearer {_token()}"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
    return json.loads(body) if body else None


def replicas(base: str) -> dict[str, tuple[float, list[str]]]:
    """Return each replica directory's name, last write (epoch seconds) and objects or files."""
    url = urllib.parse.urlsplit(base)
    found: dict[str, tuple[float, list[str]]] = {}

    def add(name: str, updated: float, item: str) -> None:
        latest, items = found.get(name, (0.0, []))
        found[name] = (max(latest, updated), [*items, item])

    if url.scheme == "file":
        root = Path(url.path)
        for path in root.glob("*/**/*") if root.is_dir() else ():
            if path.is_file():
                add(path.relative_to(root).parts[0], path.stat().st_mtime, str(path))
    elif url.scheme == "gs":
        prefix = url.path.strip("/") + "/"
        token = ""
        while True:
            query = urllib.parse.urlencode(
                {
                    "prefix": prefix,
                    "fields": "items(name,updated),nextPageToken",
                    "pageToken": token,
                }
            )
            page = _gcs(
                "GET", f"https://storage.googleapis.com/storage/v1/b/{url.netloc}/o?{query}"
            )
            for item in page.get("items", []):
                rest = item["name"][len(prefix) :]
                if "/" in rest:
                    stamp = dt.datetime.fromisoformat(item["updated"]).timestamp()
                    add(rest.split("/", 1)[0], stamp, item["name"])
            token = page.get("nextPageToken", "")
            if not token:
                break
    else:
        raise SystemExit(f"replica.py: unsupported replica URL {base}")
    return found


def candidates(base: str) -> list[str]:
    """Return the replicas under *base*, the newest instance's first."""
    return [f"{base.rstrip('/')}/{name}" for name in sorted(replicas(base), reverse=True)]


def prune(base: str) -> None:
    """Delete the replicas beyond the KEEP newest that nobody wrote to within RECENT."""
    found = replicas(base)
    ranked = sorted(found, reverse=True)
    now = time.time()
    url = urllib.parse.urlsplit(base)
    for name in ranked[KEEP + 1 :]:
        updated, items = found[name]
        if now - updated < RECENT:
            continue
        if url.scheme == "file":
            shutil.rmtree(Path(url.path) / name, ignore_errors=True)
        else:
            for item in items:
                quoted = urllib.parse.quote(item, safe="")
                _gcs(
                    "DELETE",
                    f"https://storage.googleapis.com/storage/v1/b/{url.netloc}/o/{quoted}",
                )
        print(f"pruned replica {name}", file=sys.stderr)  # noqa: T201


if __name__ == "__main__":
    command, base = sys.argv[1], sys.argv[2]
    if command == "candidates":
        print("\n".join(candidates(base)))  # noqa: T201
    elif command == "prune":
        prune(base)
    else:
        raise SystemExit(f"replica.py: unknown command {command}")
