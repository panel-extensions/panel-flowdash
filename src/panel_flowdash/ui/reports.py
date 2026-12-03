"""The Reports rail section: the reports the signed-in person may open.

A standalone report is a :class:`~panel_flowdash.asset_store.AssetModel` of
kind ``"report"``, its own graph and report document with no tile grid. It
opens at its asset route on the report editor. ``/reports`` is Browse with
only reports listed.
"""

from __future__ import annotations

import typing as t

from panel_flowdash.asset_store import REPORT_KIND, AssetModel
from panel_flowdash.sidebar import SidebarAction, SidebarContext, SidebarItem, SidebarSection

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


def report_items(ctx: SidebarContext) -> list[SidebarItem]:
    """List the session's reports as rail items, by title."""
    from panel_flowdash.app import ASSET_ROUTE_PREFIX

    return [
        SidebarItem(
            title=report.title,
            url=f"{ASSET_ROUTE_PREFIX}{report.asset_id}",
            icon=REPORT_ICON,
        )
        for report in sorted(accessible_reports(ctx.app), key=lambda r: r.title.casefold())
    ]


def reports_section() -> SidebarSection:
    """Build the built-in Reports section, listed with the built-in Dashboards section."""
    return SidebarSection(
        id=REPORTS_SECTION_ID,
        label="Reports",
        icon=REPORT_ICON,
        order=REPORTS_ORDER,
        items=report_items,
        new_action=SidebarAction(
            "New report", lambda ctx: ctx.app._open_create_dialog(REPORT_KIND)
        ),
        route=REPORTS_ROUTE,
        view=lambda ctx, subpath: ctx.app._reports_page(subpath),
    )


__all__ = ["REPORTS_ROUTE", "REPORTS_SECTION_ID", "accessible_reports", "reports_section"]
