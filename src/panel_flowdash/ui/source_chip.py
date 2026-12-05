"""A data source's chip in the Ask composer, with a popover to pick which of its tables to ask about."""

from __future__ import annotations

import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.home import DataChip

#: From this many tables on, the popover has a search box.
SEARCH_FROM = 9

# The chip ends in a drop-down arrow, as it opens a list.
_CHIP_SX = {
    "&::after": {
        "content": '"arrow_drop_down"',
        "fontFamily": '"Material Icons"',
        "fontSize": "18px",
        "lineHeight": 1,
        "marginRight": "4px",
        "marginLeft": "-4px",
    },
}

_POPUP_SX = {
    "& .MuiPopover-paper": {
        "p": 1,
        "mt": 0.5,
        "width": "min(380px, calc(100vw - 48px))",
        "maxHeight": "min(460px, calc(100vh - 32px))",
        "display": "flex",
        "flexDirection": "column",
        "gap": 0.5,
        "borderRadius": "12px",
    },
}

_MENU_SX = {
    "py": 0,
    "& .MuiListItemIcon-root": {"minWidth": "32px"},
    "& .MuiListItemText-root": {
        "display": "flex",
        "alignItems": "baseline",
        "gap": 1,
        "my": 0,
    },
    "& .MuiListItemText-primary": {"overflow": "hidden", "textOverflow": "ellipsis"},
    "& .MuiListItemText-secondary": {"whiteSpace": "nowrap", "flexShrink": 0},
}


def tables(count: int) -> str:
    """Return *count* tables in words, e.g. ``"1 table"``."""
    return f"{count} table" if count == 1 else f"{count} tables"


def source_label(group: str, picked: int, total: int) -> str:
    """Return what a source's chip reads with *picked* of its *total* tables picked."""
    if picked == total:
        return f"{group} · {tables(total)}"
    return f"{group} · {picked} of {tables(total)}"


class SourceChip(Viewer):
    """One chip for a data source's tables, opening a checkbox list of them.

    The chip reads the source and how many of its tables are picked, e.g.
    ``"luad · 3 of 11 tables"``. The popover lists the tables with their
    detail, and their description on hover, under an "All tables" box, with
    a search once there are many. Each change is handed to *on_change* as the
    ids of the source's tables now picked.
    """

    group = param.String(doc="The source, e.g. its name.")

    chips = param.List(default=[], item_type=DataChip, doc="The source's tables.")

    picked = param.List(default=[], item_type=str, doc="The ids of the tables picked.")

    narrowed = param.Boolean(
        default=False, doc="Whether the question is narrowed to some of the data, not all of it."
    )

    query = param.String(default="", doc="What the table list is filtered by.")

    def __init__(self, on_change: t.Callable[[list[str]], None] | None = None, **params):
        super().__init__(**params)
        self._on_change = on_change
        self.chip = pmui.Chip(
            label="",
            size="small",
            margin=0,
            sx=_CHIP_SX,
            css_classes=["flowdash-home-source"],
        )
        self.chip.param.watch(self._toggle_popup, "clicks")
        self.search = pmui.TextInput(
            placeholder="Search tables",
            size="small",
            sizing_mode="stretch_width",
            margin=(4, 4, 4, 4),
            visible=len(self.chips) >= SEARCH_FROM,
            css_classes=["flowdash-home-source-search"],
        )
        self.search.param.watch(self._on_search, "value_input")
        self.menu = pmui.MenuList(
            items=[],
            dense=True,
            highlight=False,
            sizing_mode="stretch_width",
            margin=0,
            sx=_MENU_SX,
            styles={"overflow-y": "auto", "min-height": "0"},
            css_classes=["flowdash-home-source-tables"],
            on_click=self._on_item,
        )
        self.popup = pmui.Popup(
            self.search,
            self.menu,
            anchor_origin={"horizontal": "left", "vertical": "bottom"},
            transform_origin={"horizontal": "left", "vertical": "top"},
            modal=False,
            label=f"Tables in {self.group}",
            sx=_POPUP_SX,
            css_classes=["flowdash-home-source-popover"],
        )
        self._view = pn.Row(
            self.chip,
            self.popup,
            margin=0,
            align="center",
            styles={"width": "fit-content", "flex": "0 0 auto"},
        )
        self._sync()

    def __panel__(self):  # noqa: D105
        return self._view

    def _toggle_popup(self, _event=None):
        self.popup.open = not self.popup.open

    def _on_search(self, event):
        self.query = event.new or ""

    def _shown(self) -> list[DataChip]:
        query = self.query.strip().lower()
        if not query:
            return list(self.chips)
        return [
            chip
            for chip in self.chips
            if query in chip.label.lower() or query in (chip.description or "").lower()
        ]

    @param.depends("chips", "picked", "narrowed", "query", watch=True)
    def _sync(self):
        picked = set(self.picked)
        ids = [chip.id for chip in self.chips]
        count = sum(cid in picked for cid in ids)
        lit = self.narrowed and count > 0
        everything = (
            "check_box"
            if count == len(ids)
            else "indeterminate_check_box"
            if count
            else "check_box_outline_blank"
        )
        items: list = [
            {"label": "All tables", "icon": everything, "color": "primary", "all": True},
            None,
        ]
        items += [
            {
                "label": chip.label,
                "secondary": chip.detail,
                "tooltip": chip.description,
                "icon": "check_box" if chip.id in picked else "check_box_outline_blank",
                "color": "primary",
                "chip": chip.id,
            }
            for chip in self._shown()
        ]
        with pn.io.hold():
            self.chip.param.update(
                label=source_label(self.group, count, len(ids)),
                icon="check" if lit else "storage",
                variant="filled" if lit else "outlined",
                color="primary" if lit else "default",
            )
            self.menu.items = items
            self.search.visible = len(ids) >= SEARCH_FROM

    def _on_item(self, item):
        if not isinstance(item, dict):
            return
        ids = [chip.id for chip in self.chips]
        if item.get("all"):
            picked = [] if set(ids) <= set(self.picked) else ids
        elif (cid := item.get("chip")) in ids:
            current = set(self.picked)
            current ^= {cid}
            picked = [i for i in ids if i in current]
        else:
            return
        self.picked = picked
        if self._on_change is not None:
            self._on_change(picked)
