"""The Reports rail section: the reports the signed-in person may open.

A standalone report is a :class:`~panel_flowdash.asset_store.AssetModel` of
kind ``"report"``, its own graph and report document with no tile grid. It
opens at its asset route on the report editor. ``/reports`` is Browse with
only reports listed.
"""

from __future__ import annotations

import typing as t

from panel_flowdash.asset_store import REPORT_KIND, AssetModel
from panel_flowdash.sidebar import SidebarSection
from panel_flowdash.ui.chats import not_found_below

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

REPORTS_SECTION_ID = "reports"
#: Browse with only reports listed.
REPORTS_ROUTE = "reports"
# After the built-in Dashboards section, which has order 0.
REPORTS_ORDER = 1
REPORT_ICON = "description"


def accessible_reports(app: FlowDashApp) -> list[AssetModel]:
    """Return the reports the session's identity may open, its own first, most recent first."""
    return app.store.list_accessible(
        app._identity, default_allow=app._default_allow(), kind=REPORT_KIND
    )


def reports_section() -> SidebarSection:
    """Build the built-in Reports section, listed with the built-in Dashboards section."""
    return SidebarSection(
        id=REPORTS_SECTION_ID,
        label="Reports",
        icon=REPORT_ICON,
        order=REPORTS_ORDER,
        route=REPORTS_ROUTE,
        view=lambda ctx, subpath: ctx.app._reports_page(subpath),
        crumbs=not_found_below,
    )


__all__ = ["REPORTS_ROUTE", "REPORTS_SECTION_ID", "accessible_reports", "reports_section"]
