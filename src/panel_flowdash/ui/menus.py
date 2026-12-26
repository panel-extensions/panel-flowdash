"""Builds FlowDash's dropdown menus so every menu has the same rows, icons and danger entry.

panel-material-ui renders a :class:`~panel.ui.MenuButton`'s menu
inside the button's own shadow root, so these conventions travel as a
stylesheet on each menu component rather than as page-wide CSS:

- every row is at least 36 px high, with its label in sentence case;
- icons are 20 px, in a 36 px column in the muted action colour, and rows
  without an icon line their label up with the rows that have one;
- groups are separated by a divider (a ``None`` item);
- a destructive entry goes last, after a divider, in the error colour
  (``danger_last=True`` on :func:`menu_stylesheets`);
- a keyboard shortcut sits at the right of its row in the muted caption style
  (:data:`SHORTCUT_CLASS`);
- no entry repeats a button shown next to the menu.

:mod:`panel_flowdash.ui.dialogs` holds the dialog half of these conventions.
"""

from __future__ import annotations

from panel_flowdash.ui.compiled import stylesheet

#: Width of the icon column, which iconless rows indent their label by.
MENU_ICON_COLUMN = 36

#: CSS class of a keyboard shortcut shown at the right of a menu row.
SHORTCUT_CLASS = "fd-menu-shortcut"


def menu_stylesheets(*, danger_last: bool = False) -> list[str]:
    """Return the stylesheets of the shared menu look, with a red last entry when *danger_last*."""
    sheets = [stylesheet("menus")]
    if danger_last:
        sheets.append(stylesheet("menu-danger"))
    return sheets


def with_danger_last(items: list) -> list:
    """Put a divider before the last of *items*, the destructive entry, unless one is there."""
    if len(items) > 1 and items[-2] is not None:
        return [*items[:-1], None, items[-1]]
    return list(items)
