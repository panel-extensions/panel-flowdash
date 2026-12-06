"""fd's tables: panel-material-ui's DataTable with fd's class names.

The rows travel once as a list of dicts. Typing in the search box, sorting
and paging run in the browser without a round trip, and Python hears only
about actions: a menu item, a button, a switch or tag edit, a row click and
the selection. See :class:`panel_material_ui.DataTable` for the columns and
cell kinds.
"""

from __future__ import annotations

import typing as t

import panel_material_ui as pmui
from panel_material_ui.widgets.data_table import KINDS

__all__ = ["KINDS", "DataTable"]


class DataTable(pmui.DataTable):
    """panel-material-ui's DataTable whose parts carry ``fd-`` classes.

    fd's CSS, its tests and Lumen's address the table's parts as
    ``fd-table-row``, ``fd-cell-<key>``, ``fd-table-menu`` and so on.
    """

    _constants: t.ClassVar[dict[str, t.Any]] = {**pmui.DataTable._constants, "class_prefix": "fd"}
