"""The asset page: a header, a toolbar and the cards or rows, rendered as one component.

Browse, Chats and Reports are this page, configured per route. The assets
travel once as a list of dicts. Searching, the kind chips, the owner filter,
sorting and the grid/list toggle run in the browser, and Python hears only
what the person does to an asset: open it, pick a card menu item or pick an
item of New.
"""

from __future__ import annotations

import pathlib
import typing as t
from collections.abc import Callable

import param

from .chips import chip_sx
from .compiled import DIST_PATH, CompiledComponent

#: The action a card's click sends, which its menu leaves out.
OPEN = "Open"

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
    """The cards or rows of *items*, the assets a person may open, under a header and a toolbar.

    The header holds the `title`, how many assets there are and New. The
    toolbar is search, the kind chips (`show_kinds`), the owner filter where
    it can change what is listed, sort and the grid/list toggle; it hides
    when there are no assets, and the `empty` state shows instead.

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
    - ``answers``, a chat's answer count, for the list's Answers column;
    - ``menu``, the card menu: ``{"label", "icon", "action", "color"}`` items
      and None for a divider. Opening is not on it: the card opens.

    Cards show the kind badge only when the page mixes kinds, and the owner
    row only when cards differ in owner or sharing.
    """

    items = param.List(default=[], doc="The assets, one dict each, in the store's order.")

    title = param.String(default="Browse", doc="The page's title in its header.")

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

    new_label = param.String(default="New", doc="The label of the header's New button.")

    new_primary = param.String(
        default="",
        doc="""
        The ``new`` key of the item New makes when clicked, with the other
        items on its arrow; empty for a New that opens the whole menu.""",
    )

    columns = param.List(
        default=["kind", "owner", "edited", "sharing"],
        doc="The list's columns after the name: kind, answers, owner, edited and sharing.",
    )

    empty = param.Dict(
        default={}, doc="What the page shows without assets: ``{'icon', 'title', 'text'}``."
    )

    thumb_height = param.Integer(default=140, doc="The height of a card's thumbnail in pixels.")

    _bundle = DIST_PATH / "AppComponents.bundle.js"

    _esm = pathlib.Path(__file__).with_name("asset_browser.jsx")

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._action_callbacks: list[Callable[[str, str], t.Any]] = []
        self._new_callbacks: list[Callable[[str], t.Any]] = []

    def on_action(self, callback: Callable[[str, str], t.Any]):
        """Call ``callback(asset_id, action)`` when a card is opened or a menu item picked.

        Opening a card is the action ``"Open"``.
        """
        self._action_callbacks.append(callback)

    def on_new(self, callback: Callable[[str], t.Any]):
        """Call ``callback(new)`` with the ``new`` key of the New menu item picked."""
        self._new_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind in ("action", "open"):
            asset_id = str(msg.get("id", ""))
            action = OPEN if kind == "open" else str(msg.get("action", ""))
            for callback in list(self._action_callbacks):
                callback(asset_id, action)
        elif kind == "new":
            new = str(msg.get("new", ""))
            for callback in list(self._new_callbacks):
                callback(new)
