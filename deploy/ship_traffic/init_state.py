"""Create the deployment's SQLite databases before Litestream starts replicating them.

    python init_state.py /app/ship_traffic

Run by entrypoint.sh after the restore, with ``SHIP_TRAFFIC_DB`` and ``FLOWDASH_DATABASE_URL``
pointing into the state directory. The four dashboards are seeded into a new ``assets.db``
(a restored one is left as it is), owned by ``$SHIPS_SEED_OWNER`` if set: with sign-in on, a
person only edits and asks about the dashboards they own, and the project's ``__init__.py``
would otherwise seed them for the container's system user, who never signs in. Opening
FlowDash's stores creates the tables of ``flowdash.db``. Both are switched to WAL mode, which
Litestream needs.

A restored database that fails SQLite's integrity check is moved aside (``<name>.bad-<time>``,
with its WAL) and seeded again, so a damaged replica costs the state instead of keeping the
service from starting.
"""

import os
import sqlite3
import sys
import time
from pathlib import Path

from panel_flowdash import AssetModel, AssetStore
from panel_flowdash.agent import dashboard_from_yaml
from panel_flowdash.command.serve import _load_project_init
from panel_flowdash.database import database_config, stores


def _intact(path: Path) -> bool:
    try:
        with sqlite3.connect(path) as con:
            return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def set_aside_damaged(paths: list[Path]) -> None:
    """Move every database among *paths* that fails the integrity check aside."""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    for path in paths:
        if not path.exists() or _intact(path):
            continue
        for suffix in ("", "-wal", "-shm"):
            part = path.with_name(path.name + suffix)
            if part.exists():
                part.rename(part.with_name(f"{path.name}.bad-{stamp}{suffix}"))
        print(  # noqa: T201
            f"init_state: {path} failed the integrity check; moved aside, seeding a new one",
            file=sys.stderr,
        )


def main(project: Path) -> None:
    """Seed and create the databases of the project in *project*."""
    url = os.environ["FLOWDASH_DATABASE_URL"]
    databases = [Path(os.environ["SHIP_TRAFFIC_DB"]), Path(url.removeprefix("sqlite:///"))]
    set_aside_damaged(databases)
    sys.path.insert(0, str(project))
    os.chdir(project)
    if owner := os.environ.get("SHIPS_SEED_OWNER"):
        store = AssetStore(os.environ["SHIP_TRAFFIC_DB"])
        for seed in sorted((project / "_dashboards").glob("*.yaml")):
            if store.find_by_id_or_title(seed.stem) is None:
                data = dashboard_from_yaml(seed.read_text(encoding="utf-8"))
                store.save_asset(
                    AssetModel.from_dict({**data, "asset_id": seed.stem, "user_id": owner})
                )
        store.close()
    # The project's own seeding, for the dashboards still missing.
    _load_project_init(project, None).store.close()
    stores(database_config(None, None))
    for path in databases:
        with sqlite3.connect(path) as con:
            con.execute("PRAGMA journal_mode=WAL")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
