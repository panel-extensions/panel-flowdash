"""Shared Material components for a panel's header: PanelHeader, MetaLine and IconActions.

They render with MUI's own primitives and theme tokens, so they follow the
light and dark theme without stylesheets of their own. Callers pick a
``size``, ``tone`` or ``variant``; none of them takes a look of its own.
"""

from __future__ import annotations

import pathlib
import typing as t
from collections.abc import Callable, Iterable

import param
from panel.custom import Children

from .compiled import DIST_PATH, CompiledComponent

STATUSES = ("ok", "warning", "error", "running", "idle")

TONES = ("secondary", "primary")

_SHARED = {"material_parts": pathlib.Path(__file__).with_name("material_parts.jsx")}

_META_KEYS = frozenset({"text", "icon", "status", "chip", "mono", "tone", "newline"})

_ACTION_KEYS = frozenset({"name", "icon", "label", "danger", "disabled", "menu", "pin", "class"})

MetaItem = str | tuple[str, str] | dict[str, t.Any]


def meta_items(items: Iterable[MetaItem]) -> list[dict[str, t.Any]]:
    """Return *items* as the dicts a meta line draws.

    An item is a string, an ``(icon, text)`` pair or a dict with ``text`` and
    any of ``icon``, ``status`` (one of :data:`STATUSES`, drawn as a dot in
    its colour), ``chip``, ``mono``, ``tone`` and ``newline`` (the item starts
    a line of its own in a wrapping line). Empty strings are left out.
    """
    out = []
    for item in items:
        if isinstance(item, str):
            entry = {"text": item}
        elif isinstance(item, tuple):
            icon, text = item
            entry = {"icon": icon, "text": text}
        elif isinstance(item, dict):
            unknown = set(item) - _META_KEYS
            if unknown:
                raise ValueError(f"Unknown meta item keys {sorted(unknown)}")
            entry = dict(item)
        else:
            raise TypeError(
                f"A meta item is a string, an (icon, text) pair or a dict, not {item!r}"
            )
        if entry.get("status") not in (None, *STATUSES):
            raise ValueError(f"Unknown status {entry['status']!r}, expected one of {STATUSES}")
        if entry.get("tone") not in (None, *TONES):
            raise ValueError(f"Unknown tone {entry['tone']!r}, expected one of {TONES}")
        if entry.get("text") or entry.get("icon") or entry.get("status"):
            out.append(entry)
    return out


def action_items(actions: Iterable[dict[str, t.Any]]) -> list[dict[str, t.Any]]:
    """Check *actions*, the dicts IconActions and PanelHeader draw as buttons or menu entries.

    Each has a unique ``name``, an ``icon`` and a ``label`` (its tooltip and
    accessible name), and may set ``danger`` (drawn in the error colour and
    last in the menu), ``disabled``, ``menu`` (always in the overflow menu),
    ``pin`` (never folded into it, drawn after it) and ``class`` (CSS classes
    on its button).
    """
    out, names = [], set()
    for action in actions:
        unknown = set(action) - _ACTION_KEYS
        if unknown:
            raise ValueError(f"Unknown action keys {sorted(unknown)}")
        missing = {"name", "icon", "label"} - set(action)
        if missing - ({"icon"} if action.get("menu") else set()):
            raise ValueError(f"An action needs {sorted(missing)}: {action!r}")
        if not isinstance(action.get("name"), str) or not action["name"]:
            raise ValueError(f"An action's name is a non-empty string: {action!r}")
        if action["name"] in names:
            raise ValueError(f"Two actions are named {action['name']!r}")
        names.add(action["name"])
        out.append(dict(action))
    return out


class MetaItems(param.List):
    """A list of meta items, checked and normalised by :func:`meta_items` when assigned."""

    __slots__ = []

    def __set__(self, obj, val):
        super().__set__(obj, meta_items(val))


class Actions(param.List):
    """A list of actions, checked by :func:`action_items` when assigned."""

    __slots__ = []

    def __set__(self, obj, val):
        super().__set__(obj, action_items(val))


class _Actionable:
    """Calls back with the name of the action the person chose, from a component's ``actions``.

    ``actions`` is owned by Python: the browser draws it but cannot change it,
    so which actions :meth:`trigger` accepts is decided on the server.
    """

    actions: list[dict[str, t.Any]]

    def __init__(self, **params):
        super().__init__(**params)
        self._action_callbacks: list[Callable[[str], t.Any]] = []

    def on_action(self, callback: Callable[[str], t.Any]):
        """Call ``callback(name)`` when the person chooses the action *name*."""
        self._action_callbacks.append(callback)

    def trigger(self, name: str):
        """Act as if the person chose the action *name*, if it is offered and enabled."""
        action = next((a for a in self.actions if a["name"] == name), None)
        if action is None or action.get("disabled"):
            return
        for callback in list(self._action_callbacks):
            callback(name)

    def _process_property_change(self, props: dict[str, t.Any]) -> dict[str, t.Any]:
        props = super()._process_property_change(props)
        return {k: v for k, v in props.items() if k != "actions"}

    def _handle_msg(self, msg: t.Any):
        if (
            isinstance(msg, dict)
            and msg.get("type") == "action"
            and isinstance(msg.get("name"), str)
        ):
            self.trigger(msg["name"])


class MetaLine(CompiledComponent):
    """A line of secondary text: strings, ``(icon, text)`` pairs, chips and status dots, with separators.

    By default it keeps to one line, cut short with an ellipsis, and shows the
    full text as a tooltip; ``wrap=True`` lets it wrap instead. See :func:`meta_items` for
    the forms an item takes.
    """

    items = MetaItems(default=[], doc="The items, as strings, (icon, text) pairs or dicts.")

    tone = param.Selector(default="secondary", objects=list(TONES), doc="The colour of the text.")

    wrap = param.Boolean(default=False, doc="Whether the line wraps instead of being cut short.")

    size = param.Selector(default="sm", objects=["sm", "md"], doc="Caption or body text.")

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("meta_line.jsx")

    _esm_shared = _SHARED

    def __init__(self, items: Iterable[MetaItem] = (), **params):
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "stretch_width")
        super().__init__(items=items, **params)


class IconActions(_Actionable, CompiledComponent):
    """A row of icon buttons with tooltips, folding into a "More actions" menu when narrow.

    Below ``overflow_below`` px of width every action but the pinned ones
    moves into the menu. See :func:`action_items` for an action's keys.
    """

    actions = Actions(default=[], doc="The actions, as dicts.")

    size = param.Selector(default="sm", objects=["sm", "md"], doc="The button pitch: 28 or 36 px.")

    touch = param.Boolean(default=False, doc="Whether the buttons are 44 px touch targets.")

    overflow_below = param.Integer(
        default=0, bounds=(0, None), doc="Fold below this width in px; 0 never folds."
    )

    menu_label = param.String(default="More actions", doc="The overflow menu button's label.")

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("icon_actions.jsx")

    _esm_shared = _SHARED

    def __init__(self, actions: Iterable[dict] = (), **params):
        params.setdefault("margin", 0)
        super().__init__(actions=actions, **params)


class PanelHeader(_Actionable, CompiledComponent):
    """A panel's header: an icon or avatar, the title, a status dot, a meta line and trailing actions.

    ``size`` picks the scale (``sm`` an inspector's bar, ``md`` a drawer,
    ``lg`` a page) and ``variant="bar"`` insets it as a bar across a panel.
    ``layout="stacked"`` puts the subtitle and meta under the title and the
    ``message`` and ``extras`` on lines below; ``"inline"`` keeps them all on
    one line. With ``stack_below`` set, the header is inline when at least
    that wide and stacked below it. ``extras`` and ``trailing`` take Panel
    components: extras join the title's line or the lines below it,
    trailing ones sit before the actions.
    """

    title = param.String(default="", doc="The title.")

    subtitle = param.String(default="", doc="A short line beside or under the title.")

    description = param.String(
        default="", doc="Shown in an info button's tooltip after the subtitle."
    )

    icon = param.String(default="", doc="A Material icon name before the title.")

    avatar = param.Boolean(default=False, doc="Whether the icon sits on a tinted tile.")

    title_mono = param.Boolean(default=False, doc="Whether the title is set in a monospace font.")

    status = param.Selector(
        default=None, objects=[None, *STATUSES], doc="The status dot's state, or None."
    )

    status_label = param.String(default="", doc="The status dot's tooltip and accessible name.")

    message = param.String(default="", doc="A status message under the title, or in line.")

    message_tone = param.Selector(
        default="secondary",
        objects=["secondary", "info", "warning", "error"],
        doc="The message's colour.",
    )

    meta = MetaItems(default=[], doc="The items of a meta line under the title, see meta_items.")

    actions = Actions(default=[], doc="The trailing actions, see action_items.")

    menu_label = param.String(default="More actions", doc="The overflow menu button's label.")

    menu_classes = param.List(
        default=[], item_type=str, doc="CSS classes around the overflow menu button."
    )

    size = param.Selector(default="md", objects=["sm", "md", "lg"], doc="The header's scale.")

    variant = param.Selector(
        default="plain", objects=["plain", "bar"], doc="Plain, or inset as a panel's bar."
    )

    layout = param.Selector(
        default="stacked", objects=["stacked", "inline"], doc="Stacked or on one line."
    )

    stack_below = param.Integer(
        default=0, bounds=(0, None), doc="Stacked below this width in px; 0 follows layout."
    )

    overflow_below = param.Integer(
        default=0, bounds=(0, None), doc="Fold the actions below this width in px."
    )

    touch = param.Boolean(default=False, doc="Whether the action buttons are 44 px touch targets.")

    divider = param.Boolean(default=False, doc="Whether a divider runs under the header.")

    extras = Children(doc="Components on the title's line when inline, or on lines below it.")

    trailing = Children(doc="Components before the actions.")

    visible_extras = param.List(
        default=[], doc="Which extras are visible; kept in step with them."
    )

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("panel_header.jsx")

    _esm_shared = _SHARED

    def __init__(self, **params):
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "stretch_width")
        super().__init__(**params)
        self._extra_watchers: list = []
        self.param.watch(self._follow_extras, "extras")
        self._follow_extras()

    def _follow_extras(self, *_events):
        for obj, watcher in self._extra_watchers:
            obj.param.unwatch(watcher)
        self._extra_watchers = [
            (obj, obj.param.watch(self._sync_visible, "visible")) for obj in self.extras
        ]
        self._sync_visible()

    def _sync_visible(self, *_events):
        self.visible_extras = [obj.visible for obj in self.extras]


__all__ = ["IconActions", "MetaLine", "PanelHeader", "action_items", "meta_items"]
