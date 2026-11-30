"""The signed-in person's chats: the Chats rail section and the page listing them.

A chat is a :class:`~panel_flowdash.dashboard_store.DashboardModel` of kind
``"chat"``, private to its owner and kept out of every dashboard listing. It
opens at its dashboard route, on the Explore view.
"""

from __future__ import annotations

import typing as t

import panel as pn
import panel_material_ui as pmui
from panel.viewable import Viewer

from panel_flowdash.dashboard_store import CHAT_KIND, DashboardModel
from panel_flowdash.sidebar import SidebarAction, SidebarContext, SidebarItem, SidebarSection
from panel_flowdash.ui.launcher import relative_time

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

CHATS_SECTION_ID = "chats"
#: The page listing the signed-in person's chats, with rename and delete.
CHATS_ROUTE = "chats"
# The built-in Dashboards section has order 0; Home is always first.
CHATS_ORDER = -1

_CHAT_ACTIONS = (
    {"label": "Rename", "icon": "drive_file_rename_outline", "action": "rename"},
    {"label": "Delete", "icon": "delete", "action": "delete", "color": "error"},
)


def own_chats(app: FlowDashApp) -> list[DashboardModel]:
    """Return the chats of the session's identity, most recently updated first."""
    chats = app.store.list_accessible(
        app._identity, default_allow=app._default_allow(), kind=CHAT_KIND
    )
    return [c for c in chats if c.owner in app._identity.user_names]


def chat_items(ctx: SidebarContext) -> list[SidebarItem]:
    """List the session's chats as rail items, newest first, with when each last changed."""
    from panel_flowdash.app import DASH_ROUTE_PREFIX

    return [
        SidebarItem(
            title=chat.title,
            url=f"{DASH_ROUTE_PREFIX}{chat.dashboard_id}",
            subtitle=relative_time(chat.updated_at),
            icon="chat_bubble_outline",
        )
        for chat in own_chats(ctx.app)
    ]


def chats_section() -> SidebarSection:
    """Build the built-in Chats section, listed when `FlowDashApp.chats` is on."""
    return SidebarSection(
        id=CHATS_SECTION_ID,
        label="Chats",
        icon="forum",
        order=CHATS_ORDER,
        items=chat_items,
        new_action=SidebarAction("All chats", f"/{CHATS_ROUTE}", icon="list"),
        route=CHATS_ROUTE,
        view=lambda ctx, _path: ctx.app._chats_page(),
    )


class ChatList(Viewer):
    """The Chats page: the session's chats, newest first, each with Rename and Delete."""

    def __init__(self, app: FlowDashApp, **params):
        super().__init__(**params)
        self._app = app
        self._chats: list[DashboardModel] = []
        self._list = pmui.MenuList(
            items=[],
            dense=False,
            highlight=False,
            sizing_mode="stretch_width",
            css_classes=["flowdash-chat-list"],
            on_click=self._on_open,
        )
        self._list.on_action("rename", self._on_rename)
        self._list.on_action("delete", self._on_delete)
        self._empty = pmui.Typography(
            "No chats yet.", variant="body2", sx={"color": "text.secondary"}, visible=False
        )
        self._layout = pn.Column(
            pmui.Typography("Chats", variant="h5", margin=(16, 16, 8, 16)),
            self._empty,
            self._list,
            sizing_mode="stretch_width",
            max_width=800,
            css_classes=["flowdash-chats-page"],
        )
        self.refresh()

    def __panel__(self):  # noqa: D105
        return self._layout

    @property
    def chats(self) -> list[DashboardModel]:
        """The chats listed, in order."""
        return list(self._chats)

    def refresh(self):
        """List the session's chats again."""
        self._chats = own_chats(self._app)
        self._list.items = [
            {
                "label": chat.title,
                "secondary": relative_time(chat.updated_at),
                "icon": "chat_bubble_outline",
                "actions": [dict(action) for action in _CHAT_ACTIONS],
            }
            for chat in self._chats
        ]
        self._empty.visible = not self._chats

    def _chat_at(self, item: dict) -> DashboardModel | None:
        index = next((i for i, entry in enumerate(self._list.items) if entry is item), None)
        if index is None or index >= len(self._chats):
            return None
        return self._chats[index]

    def _on_open(self, item: dict):
        from panel_flowdash.app import DASH_ROUTE_PREFIX

        chat = self._chat_at(item)
        if chat is not None:
            self._app._navigate_to(f"{DASH_ROUTE_PREFIX}{chat.dashboard_id}")

    def _on_rename(self, item: dict):
        chat = self._chat_at(item)
        if chat is not None:
            self._app._open_rename_dialog(chat.dashboard_id, chat.title)

    def _on_delete(self, item: dict):
        chat = self._chat_at(item)
        if chat is not None:
            self._app._open_delete_dialog(chat.dashboard_id, chat.title)
