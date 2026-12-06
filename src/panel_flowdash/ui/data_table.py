"""One table of rows held as data: searched, sorted, paged and selected in the browser.

The rows travel once as a list of dicts. Typing in the search box, sorting
and paging run in the browser without a round trip, and Python hears only
about actions: a menu item, a button, a switch or tag edit, a row click and
the selection.
"""

from __future__ import annotations

import pathlib
import typing as t
from collections.abc import Callable

import param
from panel.custom import Child
from panel_material_ui.base import MaterialUIComponent

#: The cell kinds a column can have; see :class:`DataTable` for the value each one takes.
KINDS = (
    "text",
    "number",
    "date",
    "chip",
    "icons",
    "person",
    "status",
    "switch",
    "tags",
    "button",
    "link",
    "actions",
)

_HERE = pathlib.Path(__file__).parent


class DataTable(MaterialUIComponent):
    """A table of *rows* (dicts) with the given *columns*, rendered as one component.

    Each column is a dict with a ``key`` into the rows, a ``label``, a
    ``width`` (``"64px"`` or a share of what is left, ``"2fr"``), an optional
    ``align``, an optional ``hide_below`` width in px under which the table
    leaves the column out, and a ``kind``:

    - ``text``: a string, or ``{"text", "secondary", "mono", "code", "muted",
      "badges", "icon", "bar", "tone", "title"}`` for a second line, chips
      after the text, an icon before it, a bar ``{"share", "tone"}`` under it,
      a colour (``error``, ``warning``, ``success``, ``primary``) and a tooltip.
    - ``number`` and ``date``: a value, or ``{"value", "text", "secondary"}``
      that shows *text* and sorts by *value*.
    - ``chip``: a label, ``{"label", "tone", "title"}`` or a list of them; a
      tone is ``primary``, ``success``, ``warning``, ``error`` or ``outlined``.
      ``{"lock": text, "title": where}`` is the lock of a setting made in code
      and ``{"text": text}`` plain secondary text.
    - ``icons``: Material icon names or ``{"icon", "label", "title", "tone", "off"}``,
      each with an optional label such as a count after it.
    - ``person``: a name, or ``{"name", "color", "secondary"}``, with an avatar.
    - ``status``: ``{"tone", "text", "title"}``, a coloured dot and its text.
    - ``switch``: a bool or ``{"value", "disabled", "title"}``; toggling it
      calls the :meth:`on_edit` callbacks.
    - ``tags``: ``{"value", "options", "fixed", "disabled", "placeholder"}``,
      an editable list of tags after the *fixed* ones; also calls :meth:`on_edit`.
    - ``button``: ``{"icon", "action", "title", "color", "disabled"}``.
    - ``link``: like ``text`` with an ``action``; clicking either calls the
      :meth:`on_action` callbacks.
    - ``actions``: a list of menu items ``{"label", "icon", "action", "disabled"}``.

    A row's ``"_search"`` text is searched as well as its cells. Any cell
    may carry ``"sort"`` to sort by. Columns sort unless they say
    ``"sortable": False``, and are searched unless ``"searchable": False``.
    """

    rows = param.List(default=[], doc="The rows, one dict each, keyed by the column keys.")

    columns = param.List(default=[], doc="The columns, one dict each.")

    row_key = param.String(default="id", doc="The key of the rows' unique ids.")

    label_key = param.String(default="", doc="The key of the rows' names, used in labels.")

    search = param.String(default="", doc="What the rows are searched for.")

    searchable = param.Boolean(default=False, doc="Whether to show a search box.")

    search_placeholder = param.String(default="Search")

    sort = param.List(default=[], doc="The column key and direction, asc or desc, if sorted.")

    page = param.Integer(default=0, bounds=(0, None))

    page_size = param.Integer(default=None, allow_None=True, doc="Rows per page, or all rows.")

    selectable = param.Boolean(default=False, doc="Whether rows have a selection checkbox.")

    selection = param.List(default=[], doc="The ids of the selected rows.")

    clickable = param.Boolean(default=False, doc="Whether clicking a row calls on_click.")

    empty = param.String(default="Nothing here yet.", doc="What an empty table says.")

    row_class = param.String(
        default="fd-table-row",
        doc="The CSS class of each row; it also gets this class suffixed with its id.",
    )

    outlined = param.Boolean(default=True, doc="Whether the table sits in an outlined box.")

    toolbar = Child(doc="A component above the header.")

    footer = Child(doc="A component below the rows and pager.")

    _bundle = _HERE / "DataTable.bundle.js"

    _esm = "data_table.jsx"

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._action_callbacks: list[Callable[[str, str], t.Any]] = []
        self._click_callbacks: list[Callable[[str], t.Any]] = []
        self._edit_callbacks: list[Callable[[str, str, t.Any], t.Any]] = []

    def on_action(self, callback: Callable[[str, str], t.Any]):
        """Call ``callback(row_id, action)`` when a menu item, button or link is clicked."""
        self._action_callbacks.append(callback)

    def on_click(self, callback: Callable[[str], t.Any]):
        """Call ``callback(row_id)`` when a row is clicked; needs ``clickable``."""
        self._click_callbacks.append(callback)

    def on_edit(self, callback: Callable[[str, str, t.Any], t.Any]):
        """Call ``callback(row_id, key, value)`` when a switch or tags cell changes."""
        self._edit_callbacks.append(callback)

    def reset_edits(self):
        """Show the rows' own values again in the switch and tags cells.

        A cell shows an edit as soon as it is made; call this when an
        :meth:`on_edit` callback refuses one without changing the rows.
        """
        self._send_msg({"type": "reset"})

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        row = str(msg.get("row", ""))
        kind = msg.get("type")
        if kind == "action":
            for callback in list(self._action_callbacks):
                callback(row, str(msg.get("action", "")))
        elif kind == "click":
            for callback in list(self._click_callbacks):
                callback(row)
        elif kind == "edit":
            for callback in list(self._edit_callbacks):
                callback(row, str(msg.get("key", "")), msg.get("value"))
