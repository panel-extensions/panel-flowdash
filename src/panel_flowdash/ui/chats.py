"""The signed-in person's chats: the Chats rail destination and its page, Browse with only chats.

A chat is a :class:`~panel_flowdash.asset_store.AssetModel` of kind
``"chat"``, private to its owner and kept out of every dashboard listing. It
opens at its dashboard route, on the Explore view.
"""

from __future__ import annotations

import typing as t

from panel_flowdash.asset_store import CHAT_KIND, AssetModel
from panel_flowdash.sidebar import BreadcrumbSegment, SidebarSection

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

CHATS_SECTION_ID = "chats"
#: The page listing the signed-in person's chats: Browse with only chats.
CHATS_ROUTE = "chats"
# The built-in Dashboards section has order 0; Home is always first.
CHATS_ORDER = -1


def own_chats(app: FlowDashApp) -> list[AssetModel]:
    """Return the chats of the session's identity, most recently updated first."""
    return app.store.list_accessible(
        app._identity, default_allow=app._default_allow(), kind=CHAT_KIND
    )


def not_found_below(_ctx, subpath: str, _query: str) -> list[BreadcrumbSegment]:
    """Name a path below a list page that shows no item: the page says it was not found."""
    return [BreadcrumbSegment("Page not found")] if subpath else []


def chats_section() -> SidebarSection:
    """Build the built-in Chats section, listed when `FlowDashApp.chats` is on.

    Clicking it opens ``/chats``.
    """
    return SidebarSection(
        id=CHATS_SECTION_ID,
        label="Chats",
        icon="forum",
        order=CHATS_ORDER,
        route=CHATS_ROUTE,
        view=lambda ctx, subpath: ctx.app._chats_page(subpath),
        crumbs=not_found_below,
        visible=lambda ctx: ctx.app._chats_offered(),
    )
