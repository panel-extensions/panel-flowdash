"""Shared Material list rows: ListRow, one row, and ListGroup, a list of rows with dividers and a frame.

They draw with MUI's own primitives and theme tokens, reusing the meta line
and icon actions of :mod:`panel_flowdash.ui.panel_header`, so a row follows
the light and dark theme without a stylesheet of its own. Callers pick a
``size``, ``density`` and ``frame``; none of them takes a look of its own.
"""

from __future__ import annotations

import pathlib
import re
import typing as t
from collections.abc import Callable, Iterable

import param

from .compiled import DIST_PATH, CompiledComponent
from .panel_header import _SHARED, Actions, MetaItems, _Actionable, action_items, meta_items

AVATARS = ("none", "tinted", "solid")

DENSITIES = ("flush", "compact", "comfortable")

FRAMES = ("none", "outlined", "cards")

_COLOR = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?")

_ROW_KEYS = frozenset(
    {
        "name", "title", "icon", "initial", "avatar", "color", "meta", "description", "detail",
        "actions", "clickable", "label", "muted", "wrap", "meta_wrap", "class",
    }
)  # fmt: skip


_TONE_STATUS = {"success": "ok", "warning": "warning", "error": "error", "info": "running"}


def chip_item(text: str, tone: str = "") -> dict[str, t.Any]:
    """Return a meta item drawing *text* as a chip, coloured by *tone*.

    *tone* is ``success``, ``warning``, ``error`` or ``info``; any other
    tone, such as ``outlined`` or an empty string, draws a plain chip.
    """
    item: dict[str, t.Any] = {"text": text, "chip": True}
    if tone in _TONE_STATUS:
        item["status"] = _TONE_STATUS[tone]
    return item


def _check_color(color: t.Any) -> str:
    if not isinstance(color, str) or (color and not _COLOR.fullmatch(color)):
        raise ValueError(f"A row's color is a hex colour like '#455a64', not {color!r}")
    return color


def row_items(rows: Iterable[dict[str, t.Any]]) -> list[dict[str, t.Any]]:
    """Check *rows*, the dicts a :class:`ListGroup` draws, and normalise their meta and actions.

    Each has a unique ``name`` and a ``title``, and may set ``icon`` (a
    Material icon name) or ``initial`` (a letter or two), ``avatar`` (one of
    :data:`AVATARS`: a bare icon, a tinted tile or a tile in ``color``),
    ``color`` (a hex colour), ``meta`` and ``detail`` (meta items, see
    :func:`~panel_flowdash.ui.panel_header.meta_items`; the meta line stays
    on one line, the detail wraps), ``description`` (text that wraps),
    ``actions`` (see :func:`~panel_flowdash.ui.panel_header.action_items`),
    ``clickable``, ``label`` (the accessible name when clickable, the title
    by default), ``muted``, ``wrap`` (the title wraps instead of being cut short),
    ``meta_wrap`` (the meta line wraps instead of being cut short) and
    ``class`` (CSS classes on the row's button, or its body when not clickable).
    """
    out, names = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError(f"A row is a dict, not {type(row).__name__}")
        unknown = set(row) - _ROW_KEYS
        if unknown:
            raise ValueError(f"Unknown row keys {sorted(unknown)}")
        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"A row's name is a non-empty string: {row!r}")
        if name in names:
            raise ValueError(f"Two rows are named {name!r}")
        names.add(name)
        if row.get("avatar", "none") not in AVATARS:
            raise ValueError(f"Unknown avatar {row['avatar']!r}, expected one of {AVATARS}")
        entry = {"title": "", **row}
        _check_color(entry.get("color", ""))
        for key in ("meta", "detail"):
            if key in entry:
                entry[key] = meta_items(entry[key])
        if "actions" in entry:
            entry["actions"] = action_items(entry["actions"])
        out.append(entry)
    return out


class _HexColor(param.String):
    """A hex colour such as ``#455a64``, or empty; checked before it is set."""

    __slots__ = []

    def __set__(self, obj, val):
        super().__set__(obj, _check_color(val))


class Rows(param.List):
    """A list of rows, checked and normalised by :func:`row_items` when assigned."""

    __slots__ = []

    def __set__(self, obj, val):
        super().__set__(obj, row_items(val))


class _Clickable:
    """Calls back when the person activates a row.

    The browser draws the rows but can't change them, so what is clickable
    and which actions are offered is decided on the server.
    """

    _owned: tuple[str, ...] = ()

    def __init__(self, **params):
        super().__init__(**params)
        self._click_callbacks: list[Callable[..., t.Any]] = []

    def _process_property_change(self, props: dict[str, t.Any]) -> dict[str, t.Any]:
        props = super()._process_property_change(props)
        return {k: v for k, v in props.items() if k not in self._owned}


class ListRow(_Clickable, _Actionable, CompiledComponent):
    """One row of a list: an icon or avatar, a title, a meta line, a description, and trailing actions.

    With a callback from :meth:`on_click` the row is one button, named by its
    ``label`` or title and described by its secondary lines, and its actions
    stay separate buttons after it. See :func:`row_items` for what each
    parameter draws.
    """

    title = param.String(default="", doc="The title, on one line.")

    icon = param.String(default="", doc="A Material icon name before the title.")

    initial = param.String(
        default="", doc="A letter or two drawn on the avatar instead of an icon."
    )

    avatar = param.Selector(
        default="none", objects=list(AVATARS), doc="A bare icon, a tinted tile or a tile in color."
    )

    color = _HexColor(default="", doc="The solid avatar's hex colour.")

    meta = MetaItems(default=[], doc="A meta line under the title, see meta_items.")

    description = param.String(default="", doc="Secondary text under the meta line; it wraps.")

    detail = MetaItems(default=[], doc="A wrapping meta line under the description.")

    actions = Actions(default=[], doc="The trailing actions, see action_items.")

    label = param.String(default="", doc="The accessible name when clickable; the title if empty.")

    clickable = param.Boolean(default=False, doc="Whether the row is a button; set by on_click.")

    muted = param.Boolean(default=False, doc="Whether the title and icon are secondary text.")

    wrap = param.Boolean(default=False, doc="Whether the title wraps instead of being cut short.")

    meta_wrap = param.Boolean(
        default=False, doc="Whether the meta line wraps instead of being cut short."
    )

    size = param.Selector(
        default="md", objects=["sm", "md"], doc="The icon and avatar scale: 18/32 or 24/40 px."
    )

    density = param.Selector(
        default="comfortable",
        objects=list(DENSITIES),
        doc="The row's vertical padding: 0, 4 or 12 px.",
    )

    inset = param.Boolean(default=True, doc="Whether the row is inset 16 px from its sides.")

    _owned = (
        "title", "icon", "initial", "avatar", "color", "meta", "description", "detail",
        "actions", "label", "clickable", "muted", "wrap", "meta_wrap",
    )  # fmt: skip

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("list_row.jsx")

    _esm_shared = _SHARED

    def __init__(self, **params):
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "stretch_width")
        super().__init__(**params)

    def on_click(self, callback: Callable[[], t.Any]):
        """Make the row a button that calls ``callback()`` when activated."""
        self._click_callbacks.append(callback)
        self.clickable = True

    def click(self):
        """Act as if the person activated the row, if it is clickable."""
        if not self.clickable:
            return
        for callback in list(self._click_callbacks):
            callback()

    def _handle_msg(self, msg: t.Any):
        if isinstance(msg, dict) and msg.get("type") == "click":
            self.click()
        else:
            super()._handle_msg(msg)


class ListGroup(_Clickable, CompiledComponent):
    """Rows drawn as one list, with dividers between them and an optional outlined frame.

    With ``frame="cards"`` each row is an outlined card instead, in a grid
    of columns at least 260 px wide.

    The rows are dicts (see :func:`row_items`), so a long list is one model.
    A row with ``clickable`` calls the :meth:`on_click` callbacks with its
    name; its actions call the :meth:`on_action` callbacks with its name and
    the action's. Rows without an icon line their text up with the rows that
    have one.
    """

    items = Rows(default=[], doc="The rows, as dicts.")

    frame = param.Selector(
        default="none",
        objects=list(FRAMES),
        doc="No frame, an outlined box around the rows, or each row on a card in a grid.",
    )

    dividers = param.Boolean(default=True, doc="Whether a divider runs between rows.")

    size = param.Selector(default="md", objects=["sm", "md"], doc="The rows' icon scale.")

    density = param.Selector(
        default="comfortable", objects=list(DENSITIES), doc="The rows' vertical padding."
    )

    inset = param.Boolean(
        default=None,
        allow_None=True,
        doc="Whether rows are inset from the sides; if None, when framed.",
    )

    _owned = ("items",)

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("list_group.jsx")

    _esm_shared = _SHARED

    def __init__(self, items: Iterable[dict] = (), **params):
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "stretch_width")
        super().__init__(items=items, **params)
        self._action_callbacks: list[Callable[[str, str], t.Any]] = []

    def on_click(self, callback: Callable[[str], t.Any]):
        """Call ``callback(name)`` when the person activates the clickable row *name*."""
        self._click_callbacks.append(callback)

    def on_action(self, callback: Callable[[str, str], t.Any]):
        """Call ``callback(row, action)`` when the person chooses *action* on row *row*."""
        self._action_callbacks.append(callback)

    def _row(self, name: t.Any) -> dict[str, t.Any] | None:
        return next((row for row in self.items if row["name"] == name), None)

    def click(self, name: str):
        """Act as if the person activated row *name*, if it is clickable."""
        row = self._row(name)
        if row is None or not row.get("clickable"):
            return
        for callback in list(self._click_callbacks):
            callback(name)

    def trigger(self, row: str, name: str):
        """Act as if the person chose action *name* on row *row*, if it is offered and enabled."""
        entry = self._row(row)
        action = next((a for a in (entry or {}).get("actions", ()) if a["name"] == name), None)
        if action is None or action.get("disabled"):
            return
        for callback in list(self._action_callbacks):
            callback(row, name)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict) or not isinstance(msg.get("row"), str):
            return
        if msg.get("type") == "click":
            self.click(msg["row"])
        elif msg.get("type") == "action" and isinstance(msg.get("name"), str):
            self.trigger(msg["row"], msg["name"])


__all__ = ["ListGroup", "ListRow", "chip_item", "row_items"]
