"""Create the deployment's SQLite databases before Litestream starts replicating them.

    python init_state.py /app/ship_traffic

Run by entrypoint.sh after the restore, with ``SHIP_TRAFFIC_DB`` and ``FLOWDASH_DATABASE_URL``
pointing into the state directory. The four dashboards are seeded into a new ``assets.db``
(a restored one is left as it is), owned by ``$SHIPS_SEED_OWNER`` if set: with sign-in on, a
person only edits and asks about the dashboards they own, and the project's ``__init__.py``
would otherwise seed them for the container's system user, who never signs in. Opening
FlowDash's stores creates the tables of ``flowdash.db``. Both are switched to WAL mode, which
Litestream needs.
"""

import os
import sqlite3
import sys
from pathlib import Path

from panel_flowdash import AssetModel, AssetStore
from panel_flowdash.agent import dashboard_from_yaml
from panel_flowdash.command.serve import _load_project_init
from panel_flowdash.database import database_config, stores


def main(project: Path) -> None:
    """Seed and create the databases of the project in *project*."""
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
    url = os.environ["FLOWDASH_DATABASE_URL"]
    for path in (os.environ["SHIP_TRAFFIC_DB"], url.removeprefix("sqlite:///")):
        with sqlite3.connect(path) as con:
            con.execute("PRAGMA journal_mode=WAL")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
