"""The shell's inspector slot: features hand it a view, the shell decides where it goes.

A feature calls :meth:`InspectorSlot.show` with content, a title and actions,
and never reads a width. The browser picks the placement from the room the
page has:

- ``column``: the page's region is at least ``column_from`` wide, so a column
  beside it still leaves the page usable. The page reflows beside it.
- ``overlay``: the window is at least ``compact_below`` wide but a column would
  squeeze the page. A panel over the page with a scrim; the page doesn't reflow.
- ``sheet``: a phone. A full-screen sheet with a back arrow, which the
  phone's Back also closes. From four actions on, those beyond two go into
  a menu; a third alone stays a button.
- ``docked``: asked for by the host (``docked=True``), e.g. the editor's node
  inspector on a phone: a sheet at the bottom that leaves the page above it usable.

The slot draws the header (caption, title, actions, close or back) and handles
focus, Escape and the scrim. The overlay and the sheet are modal dialogs, which
get the browser's close requests: Escape, and Back on Android.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

import panel as pn
import param
from panel.custom import Child

from panel_flowdash.ui.compiled import AssetSheet, CompiledJSComponent
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.tokens import BREAKPOINTS

if t.TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from panel.viewable import Viewable

#: The region a column needs to leave the page usable beside it, in px.
COLUMN_FROM = 1000

#: Below this window width the inspector is a full-screen sheet.
COMPACT_BELOW = BREAKPOINTS["sm"]

#: How many actions a phone's sheet shows as buttons; the rest go into a menu.
SHEET_ACTIONS = 2

PLACEMENTS = ("column", "overlay", "sheet", "docked")


@dataclass(frozen=True)
class InspectorAction:
    """A button in the inspector's header: an icon, its label and what it does."""

    icon: str
    label: str
    callback: Callable[[], t.Any]
    disabled: bool = False


def _button(action: InspectorAction) -> pn.ui.IconButton:
    button = pn.ui.IconButton(
        icon=action.icon,
        description=action.label,
        aria_label=action.label,
        size="small",
        margin=0,
        disabled=action.disabled,
    )
    button.on_click(lambda _event: action.callback())
    return button


def _dispatch(overflow: dict[str, InspectorAction], item: t.Any) -> None:
    action = overflow.get(item.get("id")) if isinstance(item, dict) else None
    if action is not None and not action.disabled:
        action.callback()


def _row(*objects: Viewable) -> pn.ui.Row:
    return pn.ui.Row(*objects, margin=0, sx={"alignItems": "center", "gap": "2px"})


class InspectorSlot(CompiledJSComponent):
    """One inspector, placed as a column, an overlay or a sheet by the width it has."""

    body = Child(doc="The view shown.")

    actions = Child(doc="The header's actions as buttons.")

    compact_actions = Child(doc="The header's actions on a phone: two buttons and a menu.")

    opened = param.Boolean(default=False, doc="Whether the inspector is showing.")

    title = param.String(default="", doc="The visible and accessible name of the inspector.")

    caption = param.String(default="", doc="A line above the title, e.g. what kind of view it is.")

    anchor = param.Selector(
        default="split",
        objects=["split", "edge", "dock", "page"],
        doc="""
        Where the inspector sits beside the page: ``split`` in the second pane of
        a split, ``edge`` at the window's right edge, below the app bar,
        ``dock`` next to a docked panel (e.g. Ask), as an overlay only, or
        ``page`` over a full page from the window's edge, as an overlay only.""",
    )

    beside = param.String(
        default="",
        doc="""
        The CSS class of a panel docked beside the page, such as Ask, whose
        width an ``edge`` anchored inspector leaves out of the page's region.""",
    )

    docked = param.Boolean(
        default=False,
        doc="""
        Show it as a sheet at the bottom of the window, without a scrim, so the
        page above it still takes taps.""",
    )

    headless = param.Boolean(
        default=False,
        doc="Leave out the header, for content that brings its own; the title still names it.",
    )

    sheet_height = param.String(default="55dvh", doc="The height of the docked sheet.")

    column_from = param.Integer(default=COLUMN_FROM, doc="The region a column needs, in px.")

    compact_below = param.Integer(default=COMPACT_BELOW, doc="The phone breakpoint, in px.")

    placement = param.Selector(
        default=None,
        objects=[None, *PLACEMENTS],
        doc="Where the browser placed the inspector the last time it opened or resized.",
    )

    _revision = param.Integer(default=0)

    _asset_stylesheets = (AssetSheet("inspector-slot"),)

    def __init__(self, **params):
        params.setdefault("margin", 0)
        super().__init__(
            body=pn.ui.Column(sizing_mode="stretch_both", min_width=0, margin=0),
            actions=_row(),
            compact_actions=_row(),
            **params,
        )
        self._on_close: Callable[[], t.Any] | None = None
        #: What close, Escape, the scrim and Back do; by default :meth:`close`.
        self.on_dismiss: Callable[[], t.Any] | None = None
        #: The split whose second pane holds a ``split`` anchored slot, resized from the keyboard.
        self.split = None

    @pn.io.hold()
    def show(
        self,
        content: Viewable,
        *,
        title: str = "Details",
        caption: str = "",
        actions: Sequence[InspectorAction] = (),
        on_close: Callable[[], t.Any] | None = None,
    ) -> None:
        """Show *content*, replacing what is shown; *on_close* runs when it leaves the slot."""
        previous, self._on_close = self._on_close, on_close
        if self.opened:
            self._revision += 1
        self.body.objects = [content]
        self.set_actions(actions)
        self.param.update(title=title, caption=caption, opened=True)
        if previous is not None:
            previous()

    def set_actions(self, actions: Sequence[InspectorAction]) -> None:
        """Replace the header's actions, e.g. when a pager reaches its last page."""
        actions = list(actions)
        self.actions.objects = [_button(a) for a in actions]
        shown, rest = actions[:SHEET_ACTIONS], actions[SHEET_ACTIONS:]
        if len(rest) == 1:
            shown, rest = actions, []
        compact: list[Viewable] = [_button(a) for a in shown]
        # The menu cannot show an entry as disabled, so a disabled action is
        # left out of it rather than offered and refused.
        overflow = {f"action-{i}": a for i, a in enumerate(rest) if not a.disabled}
        if overflow:
            menu = pn.ui.MenuButton(
                label="",
                icon="more_vert",
                icon_size="1.25rem",
                variant="text",
                color="default",
                size="small",
                margin=0,
                description="More actions",
                items=[
                    {"id": key, "label": a.label, "icon": a.icon} for key, a in overflow.items()
                ],
                sx={"minWidth": 0, "px": 1, "& .MuiButton-endIcon": {"display": "none"}},
                stylesheets=menu_stylesheets(),
            )
            menu.on_click(lambda item: _dispatch(overflow, item))
            compact.append(menu)
        self.compact_actions.objects = compact

    @pn.io.hold()
    def close(self) -> None:
        """Remove the view and close the inspector."""
        if not self.opened and not self.body.objects:
            return
        callback, self._on_close = self._on_close, None
        self.param.update(opened=False, title="", caption="")
        self.body.clear()
        self.actions.clear()
        self.compact_actions.clear()
        if callback is not None:
            callback()

    def _cleanup(self, root=None):
        super()._cleanup(root)
        # Navigating away or retiring a session removes the page without
        # necessarily loading a different asset into the editor.
        if not self._models and self.opened:
            (self.on_dismiss or self.close)()

    def _handle_msg(self, msg):
        if not self.opened:
            return
        if msg == "close":
            (self.on_dismiss or self.close)()
        elif isinstance(msg, int) and not isinstance(msg, bool) and self.split is not None:
            left = max(10, min(90, msg))
            self.split.sizes = (left, 100 - left)


__all__ = ["COLUMN_FROM", "COMPACT_BELOW", "InspectorAction", "InspectorSlot"]
