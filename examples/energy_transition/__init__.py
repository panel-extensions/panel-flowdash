"""Energy Transition Tracker: project configuration and dashboard seeding."""

import logging
import os
from pathlib import Path

import panel as pn

from panel_flowdash import DashboardModel, DashboardStore, register_port_type, resolve_identity
from panel_flowdash.agent.yaml_format import dashboard_from_yaml

pn.extension("tabulator", "vega")

log = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).parent
SEED_DIR = PROJECT_DIR / "_dashboards"

# One row per country and year. It feeds any DataFrame input; the snapshot and
# filter transforms keep the type, so the Country picker and the source can be
# told apart from derived tables such as rankings and totals.
register_port_type("CountryYears", subtype_of=["DataFrame"])


def seed_dashboards(store, owner, seed_dir=SEED_DIR):
    """Import the dashboards in *seed_dir* that *store* does not have yet.

    Each file is a dashboard in the YAML format; its file name is the dashboard
    id, so a dashboard already imported, and possibly edited since, is left alone.
    """
    imported = []
    for path in sorted(seed_dir.glob("*.yaml")):
        dashboard_id = path.stem
        if store.find_by_id_or_title(dashboard_id) is not None:
            continue
        data = dashboard_from_yaml(path.read_text(encoding="utf-8"))
        model = DashboardModel.from_dict({**data, "dashboard_id": dashboard_id, "user_id": owner})
        store.save_dashboard(model)
        imported.append(dashboard_id)
    return imported


store = DashboardStore(os.environ.get("ENERGY_DB") or PROJECT_DIR / "dashboards.db")
for dashboard_id in seed_dashboards(store, resolve_identity().user):
    log.info("Imported the example dashboard %r", dashboard_id)

# The account running the server is an analyst unless ENERGY_ANALYSTS lists
# other users (empty for nobody); only analysts may place the Country Table.
_analysts = os.environ.get("ENERGY_ANALYSTS")
_analysts = [resolve_identity().user] if _analysts is None else _analysts.split(",")
user_groups = {name.strip(): ["analysts"] for name in _analysts if name.strip()}

editor_options = {"inspect_outputs": True}
page_options = {"contextbar_variant": "temporary"}
