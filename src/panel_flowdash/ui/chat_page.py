"""The chat page's chrome: the chat bar, the "In this chat" outline, find and the composer's scope chip.

A chat is read, not edited like a dashboard, so it has none of a dashboard's
chrome (Edit, Refresh, full screen). Its bar holds the
editable title, how many answers it has and when it was last asked, Make a
dashboard and an overflow menu; on a phone it is a back button, the title and
the menu. The outline lists the chat's answers to the right of the reading
column at desktop width and marks the one in view. Find and the turn rail help
move around a long chat, in the page and in Ask's drawer. The scope chip in the
composer is the one place to see and change the data the chat reads.
"""

from __future__ import annotations

import typing as t
from datetime import UTC, datetime

import panel as pn
import param
from panel.custom import Child
from panel.viewable import Viewable, Viewer
from panel_splitjs import HSplit

from panel_flowdash.home import DataChip
from panel_flowdash.ui.chips import chip_sx
from panel_flowdash.ui.compiled import AssetSheet, CompiledJSComponent, stylesheet
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.ui.tokens import BREAKPOINTS, WIDTH, px

#: The width of the chat page's reading column, in pixels.
READING_WIDTH = WIDTH["reading"]

#: Below this window width the outline is left out, as the column needs the room.
#: From here up the column keeps at least 850 px beside the rail (80) and the
#: outline with its margins (264), and its full width from about 1350.
OUTLINE_BREAKPOINT = BREAKPOINTS["lg"]


# A scope chip's look on a MenuButton: chip_sx's hover and icon rules target
# MUI Chip classes, so the Button's are spelled out here.
_SCOPE_CHIP_SX = chip_sx("scope", selected=True)
_SCOPE_SX = {
    **{k: v for k, v in _SCOPE_CHIP_SX.items() if not k.startswith("&")},
    "textTransform": "none",
    "py": 0,
    "px": px(4),
    "minWidth": 0,
    "& .MuiButton-startIcon": {"color": "text.secondary", "mr": px(2), "ml": f"-{px(2)}"},
    "& .MuiButton-startIcon > *": {"fontSize": "1.25rem"},
    "&:hover, &.Mui-focusVisible": _SCOPE_CHIP_SX["&.MuiChip-clickable:hover, &.Mui-focusVisible"],
}

_OVERFLOW_SX = {
    "minWidth": 0,
    "px": 1,
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}


def answers_meta(
    count: int, last: datetime | None, working: bool, now: datetime | None = None
) -> str:
    """Return the chat bar's note: ``"3 answers · today 10:45"``, or ``"working"`` while asking."""
    parts = []
    if count:
        parts.append(f"{count} answer{'s' * (count != 1)}")
    if working:
        parts.append("working")
    elif last is not None:
        now = now or datetime.now(UTC)
        local = last.astimezone()
        if local.date() == now.astimezone().date():
            parts.append(f"today {local:%H:%M}")
        else:
            parts.append(f"{local:%d %b} {local:%H:%M}".lstrip("0"))
    return " · ".join(parts)


class ChatBar(Viewer):
    """The bar above a chat: its title, answer count and time, Make a dashboard and a menu."""

    title = param.String(default="", doc="The chat's title.")

    meta = param.String(default="", doc="How many answers it has and when it was last asked.")

    privacy = param.String(
        default="",
        doc="Privacy indicator shown once in the chat header when private turns are present.",
    )

    editable = param.Boolean(default=True, doc="Whether the title may be changed.")

    def __init__(
        self,
        make: pn.ui.Button,
        on_rename: t.Callable[[str], t.Any] | None = None,
        on_menu: t.Callable[[dict], t.Any] | None = None,
        on_back: t.Callable[[], t.Any] | None = None,
        find: Viewable | None = None,
        **params,
    ):
        super().__init__(**params)
        self._on_rename = on_rename
        self._on_back = on_back
        self.make = make
        self.back = pn.ui.IconButton(
            icon="arrow_back",
            description="Back to chats",
            size="small",
            margin=(0, 4, 0, 0),
            stylesheets=[stylesheet("phone-only")],
            css_classes=["fd-chat-back"],
        )
        self.back.on_click(lambda _event: self._on_back and self._on_back())
        self.heading = pn.ui.Typography(
            "",
            variant="subtitle1",
            disable_math=True,
            margin=0,
            sx={
                "fontWeight": 500,
                "fontSize": "var(--fd-title-sm, 1rem)",
                "whiteSpace": "nowrap",
                "overflow": "hidden",
                "textOverflow": "ellipsis",
            },
            align="center",
            min_width=0,
            styles={"flex": "0 1 auto", "min-width": "0"},
            css_classes=["fd-chat-title"],
        )
        self.rename = pn.ui.IconButton(
            icon="edit",
            description="Rename the chat",
            size="small",
            margin=(0, 4),
            sx={
                "color": "text.secondary",
                "& .MuiSvgIcon-root, & .material-icons": {"fontSize": "1rem"},
            },
            stylesheets=[stylesheet("off-phone")],
            css_classes=["fd-chat-rename"],
        )
        self.rename.on_click(lambda _event: self.start_rename())
        self.field = pn.ui.TextInput(
            visible=False,
            size="small",
            margin=0,
            sizing_mode="stretch_width",
            max_width=520,
            css_classes=["fd-chat-title-field"],
        )
        self.field.param.watch(self._renamed, "enter_pressed")
        # Phone keyboards can swallow Enter mid-word, so the field has a visible confirm.
        self.save_title = pn.ui.IconButton(
            icon="check",
            description="Save the title",
            size="small",
            margin=(0, 4),
            visible=False,
            css_classes=["fd-chat-title-save"],
        )
        self.save_title.on_click(self._renamed)
        self.note = pn.ui.Typography(
            "",
            variant="caption",
            margin=(0, 8),
            align="center",
            sx={"color": "text.secondary", "whiteSpace": "nowrap"},
            stylesheets=[stylesheet("off-phone")],
            css_classes=["fd-chat-meta"],
        )
        self.privacy_badge = pn.ui.Chip(
            label="",
            icon="lock",
            size="small",
            variant="outlined",
            visible=False,
            margin=(0, 8, 0, 8),
            align="center",
            sx={
                "height": "22px",
                "fontSize": "var(--fd-text-sm, 0.75rem)",
                "color": "text.secondary",
                "borderColor": "divider",
                "& .MuiChip-icon": {"fontSize": "0.875rem", "color": "text.secondary"},
            },
            css_classes=["fd-chat-privacy"],
        )
        self.menu = pn.ui.MenuButton(
            label="",
            icon="more_vert",
            variant="text",
            color="default",
            size="small",
            margin=(0, 0, 0, 8),
            sx=_OVERFLOW_SX,
            description="More chat actions",
            css_classes=["fd-chat-menu"],
            stylesheets=menu_stylesheets(),
        )
        if on_menu is not None:
            self.menu.on_click(on_menu)
        make.stylesheets = [*make.stylesheets, stylesheet("off-phone")]
        self._layout = pn.ui.Row(
            self.back,
            self.heading,
            self.field,
            self.save_title,
            self.rename,
            self.note,
            self.privacy_badge,
            pn.ui.HSpacer(),
            *([find] if find is not None else []),
            self.make,
            self.menu,
            margin=0,
            align="center",
            min_width=0,
            styles={"padding": f"{px(4)} {px(5)} {px(4)} {px(6)}", "align-items": "center"},
            sizing_mode="stretch_width",
            css_classes=["fd-chat-bar"],
            stylesheets=[stylesheet("chat-bar")],
        )
        self._sync()

    @param.depends("title", "meta", "privacy", "editable", watch=True)
    def _sync(self):
        self.heading.object = escape_markdown(self.title)
        self.note.object = escape_markdown(self.meta)
        self.privacy_badge.param.update(
            label=self.privacy,
            visible=bool(self.privacy),
        )
        self.rename.visible = (
            self.editable and self._on_rename is not None and not self.field.visible
        )

    def start_rename(self):
        """Swap the title for a field to type the new one in; Enter or the check keeps it."""
        if not self.editable or self._on_rename is None:
            return
        self.field.value = self.title
        self.field.visible = True
        self.save_title.visible = True
        self.heading.visible = False
        self.rename.visible = False

    def _renamed(self, _event):
        title = (self.field.value_input or self.field.value or "").strip()
        self.field.visible = False
        self.save_title.visible = False
        self.heading.visible = True
        if title and title != self.title and self.editable and self._on_rename is not None:
            self._on_rename(title)
        self._sync()

    def __panel__(self):
        """Render it."""
        return self._layout


class ChatOutline(Viewer):
    """The chat's answers, listed to the right of the reading column, with the one in view marked."""

    folded = param.Boolean(default=False, doc="Give the inspector the outline's space.")

    items = param.List(default=[], doc="Dicts with a ``label``, an ``icon`` and a ``key``.")

    active = param.Integer(default=None, allow_None=True, doc="The index of the answer in view.")

    def __init__(self, on_pick: t.Callable[[dict], t.Any] | None = None, **params):
        super().__init__(**params)
        self._on_pick = on_pick
        self.list = pn.ui.MenuList(items=[], dense=True, margin=0, sizing_mode="stretch_width")
        self.list.param.watch(self._picked, "active")
        self._layout = pn.Column(
            pn.ui.Typography(
                "In this chat",
                variant="overline",
                margin=(0, 0, 4, 12),
                sx={"color": "text.secondary", "letterSpacing": "0.08em"},
            ),
            self.list,
            width=240,
            margin=(24, 16, 0, 8),
            visible=False,
            css_classes=["fd-chat-outline"],
            stylesheets=[stylesheet("hide-below-lg")],
        )
        self._syncing = False
        self._sync()

    @param.depends("items", "active", "folded", watch=True)
    def _sync(self):
        self._syncing = True
        try:
            items = [
                {"label": i["label"], "icon": i.get("icon") or "insights"} for i in self.items
            ]
            if self.list.items != items:
                self.list.items = items
            active = (
                (self.active,) if self.active is not None and self.active < len(items) else None
            )
            if self.list.active != active:
                self.list.active = active
        finally:
            self._syncing = False
        self._layout.visible = not self.folded and len(self.items) > 1

    def _picked(self, event):
        if self._syncing or event.new is None:
            return
        index = event.new[0] if isinstance(event.new, (list, tuple)) else event.new
        if not isinstance(index, int) or not 0 <= index < len(self.items):
            return
        self.active = index
        if self._on_pick is not None:
            self._on_pick(self.items[index])

    def __panel__(self):
        """Render it."""
        return self._layout


class ChatNavigator(CompiledJSComponent):
    """Find in the conversation, and the rail of its turns beside the feed.

    It sits in the chat's header as a search button that opens into a find
    field. Ctrl/Cmd+F opens it while focus is in the conversation, or anywhere
    when the feed is the main view; pressed again in the field it is the
    browser's own find. The rail shows a mark per turn once there are enough
    turns and room for it. Both read the feed from the page, so finding and
    stepping through hits never wait for the server; only requests paged out
    above the feed are counted and paged in by the server.
    """

    field = Child(doc="The find field.")

    toggle = Child(doc="The search button that opens the find field.")

    prev = Child(doc="Steps to the previous hit.")

    next = Child(doc="Steps to the next hit.")

    close = Child(doc="Closes the find field.")

    older = Child(
        doc="Pages in the latest earlier request that matches, when only later ones are shown."
    )

    main_view = param.Boolean(
        default=False,
        doc="Whether the feed is the page's main view, so Ctrl/Cmd+F finds in it from anywhere.",
    )

    earlier = param.Integer(
        default=0,
        bounds=(0, None),
        doc="How many earlier questions are paged out above the feed, so the rail counts them.",
    )

    older_hits = param.Integer(
        default=0,
        bounds=(0, None),
        doc="How many paged-out requests match the query in older_query.",
    )

    older_query = param.String(default="", doc="The query older_hits counts matches of.")

    _asset_stylesheets = (AssetSheet("chat-navigator"),)

    def __init__(
        self,
        on_jump: t.Callable[[str], t.Any] | None = None,
        on_find_older: t.Callable[[str], int] | None = None,
        on_show_older: t.Callable[[str], int | None] | None = None,
        **params,
    ):
        button = {"size": "small", "margin": 0}
        super().__init__(
            field=pn.ui.TextInput(
                placeholder="Find in chat",
                size="small",
                margin=0,
                sizing_mode="stretch_width",
                min_width=96,
                css_classes=["fd-find-field"],
            ),
            toggle=pn.ui.IconButton(icon="search", description="Find in chat (Ctrl+F)", **button),
            prev=pn.ui.IconButton(
                icon="keyboard_arrow_up", description="Previous match", **button
            ),
            next=pn.ui.IconButton(icon="keyboard_arrow_down", description="Next match", **button),
            close=pn.ui.IconButton(icon="close", description="Close find", **button),
            older=pn.ui.Button(
                label="Earlier",
                icon="expand_less",
                variant="text",
                description="Show the latest earlier request that matches",
                sx={"textTransform": "none", "whiteSpace": "nowrap"},
                **button,
            ),
            margin=(0, 4),
            align="center",
            css_classes=["fd-chat-find"],
            **params,
        )
        self._on_jump = on_jump
        self._on_find_older = on_find_older
        self._on_show_older = on_show_older

    def _handle_msg(self, msg):
        if not isinstance(msg, dict):
            return
        # The feed follows its latest entry until it is scrolled by hand or by
        # the server, so a jump to an earlier turn goes through the server.
        if isinstance(msg.get("jump"), str) and self._on_jump is not None:
            self._on_jump(msg["jump"])
        # Requests paged out above the feed are not on the page, so the
        # server counts their matches and pages in the latest one.
        query = msg.get("find_older")
        if isinstance(query, str) and self._on_find_older is not None:
            hits = self._on_find_older(query) if query.strip() else 0
            self.param.update(older_hits=hits, older_query=query)
        query = msg.get("show_older")
        if isinstance(query, str) and None not in (self._on_show_older, self._on_find_older):
            before = self.earlier
            ahead = self._on_show_older(query)
            self.param.update(older_hits=self._on_find_older(query), older_query=query)
            # How many questions came in, so the browser knows when they are all on the page.
            self._send_msg(
                {
                    "paged": query,
                    "id": msg.get("id"),
                    "added": max(0, before - self.earlier),
                    "ahead": ahead if isinstance(ahead, int) else 0,
                }
            )

    def scrolled(self, entry_ids: t.Iterable[str]):
        """Say the feed was scrolled to the entry rendered as *entry_ids*, e.g. from the outline.

        The turn rail and Alt+arrows then go on from that entry's turn, not
        from one a jump or find went to before.
        """
        self._send_msg({"scrolled": list(entry_ids)})


class ComposerAction(CompiledJSComponent):
    """Keep Enter on a host control from also submitting the composer's draft."""

    control = Child(doc="The host's control next to the scope chip.")


class ChatInspector(CompiledJSComponent):
    """One host view, in the split on desktop and a modal sheet on a narrow screen."""

    body = Child(doc="The slot for the current view.")

    opened = param.Boolean(default=False, doc="Whether the inspector is showing.")

    title = param.String(default="", doc="The visible and accessible name of the inspector.")

    _revision = param.Integer(default=0)

    _asset_stylesheets = (AssetSheet("chat-inspector"),)

    def __init__(self, row, close, **params):
        super().__init__(
            body=pn.ui.Column(sizing_mode="stretch_both", min_width=0, margin=0),
            sizing_mode="stretch_both",
            margin=0,
            **params,
        )
        self._close = close
        # Keep both children mounted even while closed. Moving the feed from a
        # row into a split would re-create the composer and reset the chat log.
        self.split = HSplit(
            row,
            self,
            sizes=(62, 38),
            min_size=(420, 300),
            sizing_mode="stretch_both",
            margin=0,
            css_classes=["fd-chat-split"],
            stylesheets=[stylesheet("split-gutter"), stylesheet("chat-split")],
        )

    def _cleanup(self, root=None):
        super()._cleanup(root)
        # Navigating away or retiring a session removes the page without
        # necessarily loading a different asset into the editor.
        if not self._models and self.opened:
            self._close()

    def _handle_msg(self, msg):
        if not self.opened:
            return
        if msg == "close":
            self._close()
        elif isinstance(msg, int) and not isinstance(msg, bool):
            left = max(10, min(90, msg))
            self.split.sizes = (left, 100 - left)


class ScopeChip(Viewer):
    """The chat's scope in its composer: the data it reads, and a menu to add or take some out."""

    scope = param.List(default=[], item_type=DataChip, doc="The data chips the chat is scoped to.")

    offered = param.List(default=[], item_type=DataChip, doc="The data chips that may be added.")

    highlighted = param.Boolean(
        default=False, doc="Whether the chip is pointed out, e.g. by a notice."
    )

    def __init__(self, on_change: t.Callable[[list[DataChip]], t.Any] | None = None, **params):
        super().__init__(**params)
        self._on_change = on_change
        self.button = pn.ui.MenuButton(
            label="",
            icon="dataset",
            variant="outlined",
            color="default",
            size="small",
            margin=0,
            css_classes=["fd-chat-scope"],
            stylesheets=menu_stylesheets(),
        )
        self.button.on_click(self._picked)
        self._sync()

    @param.depends("scope", "offered", "highlighted", watch=True)
    def _sync(self):
        scope = self.scope
        label = ", ".join(chip.label for chip in scope[:2]) or "All data"
        if len(scope) > 2:
            label += f" +{len(scope) - 2}"
        picked = {chip.id for chip in scope}
        items: list = [
            {
                "label": chip.label,
                "icon": "check_box" if chip.id in picked else "check_box_outline_blank",
                "chip": chip.id,
            }
            for chip in [*scope, *(c for c in self.offered if c.id not in picked)]
        ]
        if scope:
            items += [None, {"label": "All data", "icon": "select_all", "chip": None}]
        self.button.visible = bool(scope or self.offered)
        self.button.param.update(
            label=label,
            icon=scope[0].icon if len(scope) == 1 and scope[0].icon else "dataset",
            items=items,
            description=f"This chat reads: {label}. Change what it reads",
            disabled=not items,
            sx={
                **_SCOPE_SX,
                **(
                    {
                        "boxShadow": "0 0 0 2px var(--mui-palette-primary-main)",
                        "borderColor": "primary.main",
                    }
                    if self.highlighted
                    else {}
                ),
            },
        )

    def _picked(self, item):
        if not isinstance(item, dict) or "chip" not in item:
            return
        chip_id = item["chip"]
        if chip_id is None:
            scope: list[DataChip] = []
        elif any(c.id == chip_id for c in self.scope):
            scope = [c for c in self.scope if c.id != chip_id]
        else:
            chip = next((c for c in self.offered if c.id == chip_id), None)
            scope = [*self.scope, chip] if chip is not None else list(self.scope)
        self.highlighted = False
        if self._on_change is not None:
            self._on_change(scope)

    def __panel__(self):
        """Render it."""
        return self.button


__all__ = ["READING_WIDTH", "ChatBar", "ChatOutline", "ScopeChip", "answers_meta"]
