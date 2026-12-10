"""The top bar's breadcrumb: a trail of places whose labels navigate and whose menus switch.

The shell computes the trail, each segment with its link and its siblings,
and the component lays it out in the browser: the truncation ladder when the
bar runs out of room, the back-arrow ``parent / current`` form form on narrow screens and
in edit mode, the menus with their search and keyboard handling, and the
bottom sheet a phone opens instead of a menu. Python hears only where the
person asked to go.
"""

from __future__ import annotations

import typing as t
from collections.abc import Callable

import param

from .compiled import DIST_PATH, CompiledComponent
from .tokens import BREAKPOINTS


class Breadcrumb(CompiledComponent):
    """The breadcrumb trail after the app's logo and name, the current page last.

    Each segment is a dict with ``label``, ``path`` (the route its label
    opens, or None), ``href`` (the same route as a link, for a new tab),
    ``icon`` and ``menu``: None, or ``{"title", "items"}`` where each item is
    ``{"label", "path", "href", "icon", "meta", "group", "current"}``.
    """

    segments = param.List(default=[], doc="The trail after the root, the current page last.")

    root = param.Dict(
        default={"label": "Home", "path": "/", "href": "/", "icon": "home"},
        doc="The root the trail starts from: where the narrow form's back arrow goes from a section.",
    )

    compact = param.Boolean(
        default=False,
        doc="Whether the trail takes its narrow form at any width, e.g. in edit mode.",
    )

    narrow_width = param.Integer(
        default=BREAKPOINTS["sm"],
        doc="The width (px) below which the trail takes its narrow form.",
    )

    _bundle = DIST_PATH / "Breadcrumb.bundle.js"

    _esm = "breadcrumb.jsx"

    def __init__(self, **params):
        params.setdefault("margin", 0)
        params.setdefault("min_width", 0)
        params.setdefault("align", "center")
        super().__init__(**params)
        self._navigate_callbacks: list[Callable[[str], t.Any]] = []

    def on_navigate(self, callback: Callable[[str], t.Any]):
        """Call ``callback(path)`` when the person follows a segment or a menu row."""
        self._navigate_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict) or msg.get("type") != "navigate":
            return
        path = msg.get("path")
        if not isinstance(path, str) or not path:
            return
        for callback in list(self._navigate_callbacks):
            callback(path)
