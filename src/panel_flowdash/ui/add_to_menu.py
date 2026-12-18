"""Add to…: where an answer can go, picked from one popover component.

The targets travel once per opening as a list of dicts. Searching, the
groups, keyboard navigation and the popover's size run in the browser, and
Python hears only the pick.
"""

from __future__ import annotations

import pathlib
import typing as t
from dataclasses import dataclass

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.ui.compiled import DIST_PATH, CompiledComponent

# Recent dashboards and recent reports listed each until a search lists them all.
RECENT_SHOWN = 3


@dataclass(frozen=True)
class AddTarget:
    """Somewhere an answer can be added: a new or existing dashboard or report."""

    #: The asset's id, or None for a new one of ``kind``.
    asset_id: str | None
    kind: str
    title: str
    #: Who it belongs to or when it changed, shown under the title.
    detail: str = ""
    last_used: bool = False

    @property
    def new(self) -> bool:
        return self.asset_id is None

    @property
    def icon(self) -> str:
        return "article" if self.kind == REPORT_KIND else "space_dashboard"


class AddToPicker(CompiledComponent):
    """The list of Add to… with its search: a popup above the button, or a bottom sheet on a phone.

    Each item is a dict with ``title``, ``detail``, ``icon``, ``group`` (the
    heading it is listed under, in order of first appearance), ``new`` (left
    out while searching) and ``primary`` (drawn in the primary color).
    """

    items = param.List(default=[], doc="The targets, one dict each.")

    open = param.Boolean(default=False, doc="Whether the popup or the sheet is open.")

    phone = param.Boolean(default=False, doc="Whether it opens as a bottom sheet.")

    offer = param.Integer(
        default=0, doc="Counts the openings, so a pick names the one it was made in."
    )

    recent_shown = param.Integer(
        default=RECENT_SHOWN, doc="How many items of a group other than New show until a search."
    )

    _bundle = DIST_PATH / "AddToPicker.bundle.js"

    _esm = pathlib.Path(__file__).with_name("add_to_picker.jsx")

    def __init__(self, **params):
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._pick_callbacks: list[t.Callable[[int], t.Any]] = []

    def on_pick(self, callback: t.Callable[[int], t.Any]):
        """Call ``callback(index)`` with the index in :attr:`items` of the item picked."""
        self._pick_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict) or msg.get("type") != "pick":
            return
        index = msg.get("index")
        # A pick from an earlier opening would index another list.
        if msg.get("offer") != self.offer or not isinstance(index, int):
            return
        if not 0 <= index < len(self.items):
            return
        for callback in list(self._pick_callbacks):
            callback(index)


class AddToMenu(Viewer):
    """The targets of Add to…: New, recent dashboards and recent reports, and a search for the rest.

    On a wide window it is a popup opening upwards from the button, so it
    does not cover the card's title; on a phone a bottom sheet.
    """

    def __init__(self, on_pick: t.Callable[[AddTarget], None], **params):
        super().__init__(**params)
        self._on_pick = on_pick
        self._targets: list[AddTarget] = []
        self.picker = AddToPicker()
        self.picker.on_pick(self._picked)

    def __panel__(self):
        """Render the picker, closed until :meth:`offer`."""
        return self.picker

    @property
    def parts(self) -> list:
        """What goes beside the button opening it: the popup anchors to that button."""
        return [self.picker]

    def offer(
        self,
        targets: list[AddTarget],
        new_title: str,
        phone: bool = False,
        kinds: t.Sequence[str] = (DASHBOARD_KIND, REPORT_KIND),
    ):
        """Open with *targets*; a new dashboard or report, of the *kinds* offered, would be titled *new_title*."""
        new = [
            target
            for target in (
                AddTarget(None, DASHBOARD_KIND, "New dashboard", f"Named “{new_title}”"),
                AddTarget(
                    None, REPORT_KIND, "New report", "A document with this answer and its text"
                ),
            )
            if target.kind in kinds
        ]
        self._targets = [*new, *targets]
        items = [
            {
                "title": target.title,
                "detail": target.detail,
                "icon": target.icon,
                "group": _group(target),
                "new": target.new,
                "primary": target.last_used,
            }
            for target in self._targets
        ]
        with pn.io.hold():
            self.picker.param.update(
                items=items, phone=phone, offer=self.picker.offer + 1, open=True
            )

    def close(self):
        self.picker.open = False

    @property
    def shown(self) -> list[AddTarget]:
        """The targets of the last :meth:`offer`, New first."""
        return list(self._targets)

    def _picked(self, index: int):
        # The page can write the picker's items, so bound by what was offered.
        if index >= len(self._targets):
            return
        target = self._targets[index]
        self.close()
        self._on_pick(target)


def _group(target: AddTarget) -> str:
    if target.new:
        return "New"
    return "Recent reports" if target.kind == REPORT_KIND else "Recent dashboards"
