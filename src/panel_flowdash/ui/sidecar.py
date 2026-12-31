"""Whether the editor's sidecar is open or folded to its strip, decided in one place.

The sidecar (:class:`~panel_flowdash.ui.inspector.Inspector`) shares the
window's width with the palette, the canvas or the tile grid and the
assistant's drawer. Three things decide whether
it is open:

- The person's choice, made with its fold and unfold buttons. It is kept
  across tabs, and a new selection never overrides it; the folded strip then
  shows a dot for the selection.
- The assistant's drawer. In a window narrower than :data:`SHARED_SLOT_BELOW`
  the two share one slot: opening the drawer folds the sidecar, and opening
  the sidecar closes the drawer.
- The space budget. At the default width the sidecar folds where the content
  would get less than its minimum. A width chosen by dragging takes priority.
"""

from __future__ import annotations

import panel as pn
import param

# Below this window width the assistant's drawer and the sidecar share one slot.
SHARED_SLOT_BELOW = 1600

SIDECAR_WIDTH = 360
FOLDED_WIDTH = 44
SIDECAR_MIN_WIDTH = FOLDED_WIDTH
BOTTOM_HEIGHT = 400
CANVAS_STRIP = 24

# The least room the open sidecar leaves the canvas or the tile grid, and the
# canvas and the grid side by side in the Split tab, before a manual resize.
CONTENT_MIN_WIDTH = 240
SPLIT_MIN_WIDTH = 980


class SidecarFold(param.Parameterized):
    """The one owner of the sidecar's ``collapsed`` state, see the module docstring."""

    user_open = param.Boolean(
        default=True, doc="Whether the person last opened rather than folded it."
    )

    drawer_open = param.Boolean(default=False, doc="Whether the assistant's drawer is open.")

    drawer_width = param.Integer(
        default=0,
        doc="The width the open drawer takes from the page; 0 while it overlays the page.",
    )

    on_close_drawer = param.Callable(
        default=None,
        allow_None=True,
        doc="Closes the assistant's drawer, to free the shared slot.",
    )

    def __init__(self, editor, **params):
        super().__init__(**params)
        self.editor = editor
        # Which of the two opened last, when they share a slot: "sidecar" or "drawer".
        self._latest = "sidecar"
        # Opened by the person although the budget had no room for it.
        self._override = False
        self._setting = False

    # ------------------------------------------------------------------
    # Inputs
    # ------------------------------------------------------------------

    @pn.io.hold()
    def user_toggle(self, open_: bool):
        """Record the person opening or folding the sidecar, and apply it."""
        self.user_open = open_
        if open_:
            self._latest = "sidecar"
            # On a phone the drawer covers the page and the sidecar is a sheet over it.
            if not self._phone():
                self._override = True
                if self.drawer_open and self._shares_slot() and self.on_close_drawer is not None:
                    self.on_close_drawer()
        self.sync()

    def left_phone(self):
        """Open the column again after the phone layout, whose sheet the person may have closed.

        Beside an open drawer in a window where they share a slot, the drawer keeps it.
        """
        self.user_open = True
        if self.drawer_open:
            self._latest = "drawer"
        self.sync()

    def drawer_changed(self, open_: bool, width: int = 0):
        """Record the assistant's drawer opening or closing; *width* is what it takes from the page."""
        if open_ and not self.drawer_open:
            self._latest = "drawer"
            self._override = False
        self.param.update(drawer_open=open_, drawer_width=width if open_ else 0)
        self.sync()

    def selection_made(self):
        """Open the sidecar the budget folded, as the person selected something to see in it."""
        if self.user_open and not self._override and not self.fits():
            self._override = True
            self.sync()

    def window_resized(self):
        self._override = False
        if self.drawer_open and self._shares_slot():
            # Narrowed until the two share one slot: the drawer, the person's latest
            # request beside an open sidecar, keeps it.
            self._latest = "drawer"
        self.sync()

    def on_collapsed(self, collapsed: bool):
        """Follow the sidecar folded or opened by anyone but this owner, e.g. a test or a phone sheet."""
        if self._setting:
            return
        if collapsed != self.folded():
            self.user_toggle(not collapsed)

    # ------------------------------------------------------------------
    # The decision
    # ------------------------------------------------------------------

    def _window(self) -> int | None:
        return self.editor._split_view.storage.window_width

    def _dock(self) -> tuple[bool, int]:
        """Return whether the inspector docks at the bottom, and its sidecar width.

        Before the inspector is built these come from the saved preferences it
        will be built with.
        """
        editor = self.editor
        inspector = editor._inspector_obj
        if inspector is not None:
            return inspector.bottom, inspector.width
        if not hasattr(editor, "_split_view"):
            return False, SIDECAR_WIDTH
        preferences = editor._split_view.preferences
        return (
            preferences.code_dock == "bottom" and not self._phone(),
            preferences.sidecar_width,
        )

    def _shares_slot(self) -> bool:
        width = self._window()
        bottom, _ = self._dock()
        # Before the browser reports its width the two share a slot, the narrower case.
        return not bottom and (width is None or width < SHARED_SLOT_BELOW)

    def room(self) -> int | None:
        """Return the width left to the canvas or the grid beside the open sidecar, or None if unknown."""
        width = self._window()
        if width is None:
            return None
        editor = self.editor
        bottom, sidecar_width = self._dock()
        taken = 0 if bottom else sidecar_width
        drawer = editor._palette_drawer_obj
        if drawer is not None and drawer.panel.visible:
            taken += drawer.panel.width or 0
        if self.drawer_open:
            taken += self.drawer_width
        return width - taken

    def fits(self) -> bool:
        room = self.room()
        if room is None:
            return True
        minimum = SPLIT_MIN_WIDTH if self.editor._is_split else CONTENT_MIN_WIDTH
        return room >= minimum

    def _phone(self) -> bool:
        return self.editor._phone

    def folded(self) -> bool:
        """Whether the sidecar is folded, from the person's choice, the drawer and the budget.

        On a phone it is a bottom sheet over the page, which the person or the
        drawer opening over it closes.
        """
        if not self.user_open:
            return True
        if self._phone():
            return self.drawer_open and self._latest == "drawer"
        drawer_first = self.drawer_open and self._latest == "drawer"
        if drawer_first and self._shares_slot():
            return True
        # A drag (including a restored width) can deliberately leave only a strip
        # of canvas. The browser caps it to the room beside the palette.
        bottom, sidecar_width = self._dock()
        inspector = self.editor._inspector_obj
        if (
            bottom
            or sidecar_width != SIDECAR_WIDTH
            or (inspector is not None and inspector.handle.size is not None)
        ):
            return False
        return (drawer_first or not self._override) and not self.fits()

    def sync(self):
        """Fold or open the sidecar as :meth:`folded` decides."""
        inspector = self.editor._inspector_obj
        if inspector is None or not inspector.visible:
            return
        collapsed = self.folded()
        if inspector.collapsed == collapsed:
            return
        self._setting = True
        try:
            inspector.collapsed = collapsed
        finally:
            self._setting = False
