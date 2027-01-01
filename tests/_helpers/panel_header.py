"""Find a PanelHeader's actions in a view and press them as the person would."""

from __future__ import annotations

import panel as pn

from panel_flowdash.ui.panel_header import PanelHeader


def headers(viewable) -> list[PanelHeader]:
    """Return the PanelHeaders under *viewable*, a view or a list of views."""
    if isinstance(viewable, list):
        viewable = pn.ui.Column(*viewable)
    return list(viewable.select(PanelHeader))


class HeaderAction:
    """One action of a header, with its label as ``description`` like a button's."""

    def __init__(self, header: PanelHeader, action: dict):
        self.header, self.action = header, action
        self.description = action["label"]

    def press(self):
        self.header.trigger(self.action["name"])


def header_action(viewable, name: str) -> HeaderAction | None:
    """Return the action *name* of the first header under *viewable* that offers it."""
    for header in headers(viewable):
        for action in header.actions:
            if action["name"] == name:
                return HeaderAction(header, action)
    return None


def header_menu(viewable) -> list[dict]:
    """Return the overflow menu entries of the first header with one, as menu items."""
    for header in headers(viewable):
        items = [
            {"label": a["label"], "icon": a.get("icon"), "action": a["name"].removeprefix("menu:")}
            for a in header.actions
            if a.get("menu")
        ]
        if items:
            return items
    raise LookupError("No header with a menu")
