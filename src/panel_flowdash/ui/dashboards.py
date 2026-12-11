"""The Dashboards rail section: the dashboards the signed-in person may open.

``/dashboards`` is the asset page with only dashboards listed, and a dashboard
opens at ``/asset/<id>``.
"""

from __future__ import annotations

from panel_flowdash.sidebar import SidebarSection
from panel_flowdash.ui.chats import not_found_below

DASHBOARDS_SECTION_ID = "dashboards"
#: The asset page with only dashboards listed.
DASHBOARDS_ROUTE = "dashboards"
# First built-in asset section: right after Home and before Chats and Reports.
DASHBOARDS_ORDER = 0
DASHBOARD_ICON = "space_dashboard"


def dashboards_section() -> SidebarSection:
    """Build the built-in Dashboards section, listed before Chats and Reports."""
    return SidebarSection(
        id=DASHBOARDS_SECTION_ID,
        label="Dashboards",
        icon=DASHBOARD_ICON,
        order=DASHBOARDS_ORDER,
        route=DASHBOARDS_ROUTE,
        view=lambda ctx, subpath: ctx.app._dashboards_page(subpath),
        crumbs=not_found_below,
    )


__all__ = [
    "DASHBOARDS_ORDER",
    "DASHBOARDS_ROUTE",
    "DASHBOARDS_SECTION_ID",
    "DASHBOARD_ICON",
    "dashboards_section",
]
