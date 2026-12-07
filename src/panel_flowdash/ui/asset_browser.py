"""Browse's cards and rows, with their toolbar, rendered as one component.

The assets travel once as a list of dicts. Searching, the kind chips, the
owner filter, sorting and the grid/list toggle run in the browser, and
Python hears only what the person does to an asset: open it, pick a card
menu item or pick an item of New.
"""

from __future__ import annotations

import pathlib
import typing as t
from collections.abc import Callable

import param

from .chips import chip_sx
from .compiled import CompiledComponent

_HERE = pathlib.Path(__file__).parent


# Every kind chip has the check and only the selected one shows it; the
# others pad their label by the check's room (8 + 18 - 2 px) plus the 12 px
# label padding, split evenly, so selecting a chip shifts no chip in the row.
_KIND_CHIP_OFF = chip_sx("filter", selected=False)
_KIND_CHIP_SX = {
    "on": chip_sx("filter", selected=True),
    "off": {
        **_KIND_CHIP_OFF,
        "& .MuiChip-icon": {**_KIND_CHIP_OFF["& .MuiChip-icon"], "display": "none"},
        "& .MuiChip-label": {"px": "24px"},
    },
}


class AssetBrowser(CompiledComponent):
    """The cards or rows of *items*, the assets a person may open, and the toolbar over them.

    Each item is a dict with:

    - ``id``, ``title``, ``kind``, ``kind_label`` and ``kind_icon``;
    - ``owner``, ``owner_label`` (``"You"`` for the person's own),
      ``initials`` and ``owned``;
    - ``meta``, the line under the title, ``updated``, a timestamp in
      milliseconds or None to sort by, and ``updated_text``;
    - ``sharing``, ``{"icon", "text", "title"}``;
    - ``thumb``, what the card draws: ``{"type": "tiles", "tiles": [{"left",
      "top", "width", "height", "icon", "control"}]}`` in percent of the
      thumbnail, ``{"type": "page", "title", "blocks": [{"kind": "heading" |
      "text" | "icon", "icon"}]}`` or ``{"type": "chat", "question", "icon",
      "summary"}`` (no icon when the chat has no answers yet);
    - ``menu``, the card menu: ``{"label", "icon", "action", "color"}`` items
      and None for a divider.
    """

    items = param.List(default=[], doc="The assets, one dict each, in the store's order.")

    kinds = param.List(
        default=[], doc="The kind chips, ``{'key', 'label', 'count'}`` each; none hides them."
    )

    show_kinds = param.Boolean(default=True, doc="Whether the kind chips are shown.")

    chip_sx = param.Dict(
        default=_KIND_CHIP_SX,
        doc="Internal: the kind chips' ``sx`` when selected (``on``) and not (``off``).",
    )

    kind = param.String(default="all", doc="The key of the selected kind chip.")

    owner = param.String(default="all", doc="Whose assets are shown: all, owned or shared.")

    owner_labels = param.Dict(default={}, doc="The owner filter's labels by key, in order.")

    search = param.String(default="", doc="Only assets whose title contains this are shown.")

    sort = param.String(default="edited", doc="edited or name.")

    sort_labels = param.Dict(default={}, doc="The sort menu's labels by key, in order.")

    view_mode = param.String(default="grid", doc="grid or list.")

    new_items = param.List(
        default=[], doc="The New menu: ``{'label', 'icon', 'new'}`` items and None for a divider."
    )

    show_cards = param.Boolean(
        default=True, doc="Whether the cards are shown under the toolbar, or the toolbar alone."
    )

    thumb_height = param.Integer(default=148, doc="The height of a card's thumbnail in pixels.")

    _bundle = _HERE / "AssetBrowser.bundle.js"

    _esm = "asset_browser.jsx"

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._action_callbacks: list[Callable[[str, str], t.Any]] = []
        self._new_callbacks: list[Callable[[str], t.Any]] = []

    def on_action(self, callback: Callable[[str, str], t.Any]):
        """Call ``callback(asset_id, action)`` when a card is opened or a menu item picked.

        Opening a card is the action of its menu's first item.
        """
        self._action_callbacks.append(callback)

    def on_new(self, callback: Callable[[str], t.Any]):
        """Call ``callback(new)`` with the ``new`` key of the New menu item picked."""
        self._new_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "action":
            asset_id, action = str(msg.get("id", "")), str(msg.get("action", ""))
            for callback in list(self._action_callbacks):
                callback(asset_id, action)
        elif kind == "new":
            new = str(msg.get("new", ""))
            for callback in list(self._new_callbacks):
                callback(new)
