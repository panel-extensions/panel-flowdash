"""Hide the page being left and show that the next one is loading, starting in the browser."""

from __future__ import annotations

import typing as t

import param

from panel_flowdash.sidebar import SECTION_NAV_CLASS
from panel_flowdash.ui.compiled import CompiledJSComponent

# What starts a navigation when activated: in-app links (the breadcrumb's
# segments and menus, links in content), the rail's destinations and the items
# of its menus, the rows of the narrow-screen drawer, and the asset and page
# cards of Browse and the asset pages. `navigates` in navigation_progress.js tells
# destinations from the menu and group openers among them.
NAVIGATION_TARGETS = ", ".join(
    (
        "a[href]",
        ".pmui-rail-item",
        "[role=menuitem]",
        ".MuiListItemButton-root",
        ".flowdash-dashboard-card > [role=button]",
        ".flowdash-page-card",
    )
)

# The class of the drawer's list, whose rows are destinations.
NAV_LIST_CLASS = "flowdash-nav-list"


class NavigationProgress(CompiledJSComponent):
    """Hides the page being left and shows the next one loading, from the click on.

    The browser starts it at once when a click, a key or the browser's back
    and forward lead somewhere else in the app, counts each start in
    ``requests`` and reports it to *on_request*. The server confirms each start
    once it has handled the event behind it, in ``acknowledged``, and names the navigation whose page it builds
    in ``loading_page``, so it ends when the latest page has shown, or at once when an
    event did not navigate after all. Retry asks to load that navigation's page again.

    A navigation within a section keeps that section's own navigation, marked
    with :data:`~panel_flowdash.sidebar.SECTION_NAV_CLASS`, in view: only the
    page beside it is hidden and shows loading.
    """

    requests = param.Integer(default=0, doc="Navigations started in the browser.")

    acknowledged = param.Integer(default=0, doc="The last of ``requests`` the server handled.")

    loading_page = param.Integer(
        default=0, doc="The navigation whose page the server is building, 0 when none."
    )

    loading_path = param.String(
        default="",
        doc="""
        The path of the page of ``loading_page``. While it is in the section
        shown, that section's navigation stays in view.""",
    )

    targets = param.String(
        default=NAVIGATION_TARGETS,
        constant=True,
        doc="""
        CSS selector of the elements whose click navigates.""",
    )

    idle_paths = param.List(
        default=[],
        item_type=str,
        doc="""
        Paths of the selected rail and drawer destinations: clicking one while
        the URL is exactly that path, without a query, opens nothing.""",
    )

    spinner_delay = param.Integer(
        default=300,
        doc="""
        Milliseconds before a spinner shows, so quick navigations don't flash it.""",
    )

    slow_after = param.Integer(
        default=15000,
        doc="""
        Milliseconds before saying the server is slow and offering a retry.""",
    )

    _constants: t.ClassVar[dict] = {
        "NAV_LIST_CLASS": NAV_LIST_CLASS,
        "SECTION_NAV_CLASS": SECTION_NAV_CLASS,
    }

    def __init__(
        self,
        on_retry: t.Callable[[int], object] | None = None,
        on_request: t.Callable[[int], object] | None = None,
        **params,
    ):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)
        self._on_retry = on_retry
        self._on_request = on_request

    def _handle_msg(self, msg) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "retry":
            callback, number = self._on_retry, msg.get("navigation")
        elif kind == "request":
            callback, number = self._on_request, msg.get("request")
        else:
            return
        if (
            callback is not None
            and isinstance(number, int)
            and not isinstance(number, bool)
            and number > 0
        ):
            callback(number)
