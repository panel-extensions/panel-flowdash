"""fd's tables: panel-material-ui's Table with fd's class names.

The rows travel once as a list of dicts. Typing in the search box, sorting
and paging run in the browser without a round trip, and Python hears only
about actions: a menu item, a button, a switch or tag edit, a row click and
the selection. See :class:`panel.ui.Table` for the columns and cell
kinds.
"""

from __future__ import annotations

import typing as t

import panel as pn

from panel_flowdash.ui._material import KINDS

__all__ = ["KINDS", "DataTable"]


class DataTable(pn.ui.Table):
    """panel-material-ui's Table whose parts carry ``fd-`` classes.

    fd's CSS, its tests and Lumen's address the table's parts as
    ``fd-table-row``, ``fd-cell-<key>``, ``fd-table-menu`` and so on.
    """

    _constants: t.ClassVar[dict[str, t.Any]] = {**pn.ui.Table._constants, "class_prefix": "fd"}
