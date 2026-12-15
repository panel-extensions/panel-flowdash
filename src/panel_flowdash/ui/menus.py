"""Builds FlowDash's dropdown menus so every menu has the same rows, icons and danger entry.

panel-material-ui renders a :class:`~panel_material_ui.MenuButton`'s menu
inside the button's own shadow root, so these conventions travel as a
stylesheet on each menu component rather than as page-wide CSS:

- every row is at least 36 px high, with its label in sentence case;
- icons are 20 px, in a 36 px column in the muted action colour, and rows
  without an icon line their label up with the rows that have one;
- groups are separated by a divider (a ``None`` item);
- a destructive entry goes last, after a divider, in the error colour
  (:data:`DANGER_LAST_CSS`, or ``danger_last=True`` on :func:`menu_button`);
- a keyboard shortcut sits at the right of its row in the muted caption style
  (:data:`SHORTCUT_CLASS`);
- no entry repeats a button shown next to the menu.

:mod:`panel_flowdash.ui.dialogs` holds the dialog half of these conventions.
"""

from __future__ import annotations

import panel_material_ui as pmui

#: Width of the icon column, which iconless rows indent their label by.
MENU_ICON_COLUMN = 36

#: CSS class of a keyboard shortcut shown at the right of a menu row.
SHORTCUT_CLASS = "fd-menu-shortcut"

#: The shared look of a menu's rows; add it to the stylesheets of the component the menu renders in.
MENU_CSS = f"""
.MuiMenu-list .MuiMenuItem-root {{
  min-height: 36px;
}}
.MuiMenu-list .MuiMenuItem-root > .MuiIcon-root:first-child,
.MuiMenu-list .MuiMenuItem-root > .MuiSvgIcon-root:first-child {{
  font-size: 1.25rem !important;
  width: 20px;
  height: 20px;
  padding-right: 0 !important;
  margin-right: {MENU_ICON_COLUMN - 20}px;
  flex-shrink: 0;
  color: var(--mui-palette-action-active);
}}
.MuiMenu-list .MuiListItemIcon-root {{
  min-width: {MENU_ICON_COLUMN}px;
}}
.MuiMenu-list .MuiListItemIcon-root > .MuiIcon-root,
.MuiMenu-list .MuiListItemIcon-root > .MuiSvgIcon-root {{
  font-size: 1.25rem !important;
}}
.MuiMenu-list:has(.MuiMenuItem-root > .MuiIcon-root:first-child, .MuiMenuItem-root > .MuiSvgIcon-root:first-child)
  .MuiMenuItem-root:not(:has(> .MuiIcon-root:first-child, > .MuiSvgIcon-root:first-child))::before {{
  content: "";
  width: {MENU_ICON_COLUMN}px;
  flex-shrink: 0;
}}
.MuiMenu-list .{SHORTCUT_CLASS} {{
  margin-left: auto;
  padding-left: 24px;
  color: var(--mui-palette-text-secondary);
  font-size: 0.75rem;
}}
"""

#: Shows a menu's last entry, its destructive one, in the error colour. It assumes the
#: entries are buttons, not links: pmui renders an item with an ``href`` as ``<a>``,
#: which ``last-of-type`` would count separately.
DANGER_LAST_CSS = """
.MuiMenu-list .MuiMenuItem-root:last-of-type,
.MuiMenu-list .MuiMenuItem-root:last-of-type > .MuiIcon-root:first-child,
.MuiMenu-list .MuiMenuItem-root:last-of-type > .MuiSvgIcon-root:first-child,
.MuiMenu-list .MuiMenuItem-root:last-of-type > .MuiListItemIcon-root {
  color: var(--mui-palette-error-main);
}
"""


def menu_stylesheets(*, danger_last: bool = False) -> list[str]:
    """Return the stylesheets of the shared menu look, with a red last entry when *danger_last*."""
    return [MENU_CSS, DANGER_LAST_CSS] if danger_last else [MENU_CSS]


def with_danger_last(items: list) -> list:
    """Put a divider before the last of *items*, the destructive entry, unless one is there."""
    if len(items) > 1 and items[-2] is not None:
        return [*items[:-1], None, items[-1]]
    return list(items)


def menu_button(*, danger_last: bool = False, **params) -> pmui.MenuButton:
    """Make a :class:`panel_material_ui.MenuButton` whose menu follows the shared conventions.

    Not used by the existing menus, which share :func:`menu_stylesheets`; it is the
    way for new menus (such as move and copy) to adopt the conventions.
    """
    params["stylesheets"] = [
        *menu_stylesheets(danger_last=danger_last),
        *params.get("stylesheets", []),
    ]
    return pmui.MenuButton(**params)
