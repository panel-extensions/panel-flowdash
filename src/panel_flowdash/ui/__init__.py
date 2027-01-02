"""The editor's user interface.

The names below are public, for hosts that put their own components into
FlowDash's chrome; the ui submodules themselves are internal. The names
are imported on first use, since the submodules import the editor, which
imports them.
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from panel_flowdash.ui.chips import chip, style_chip
    from panel_flowdash.ui.code_field import register_formatter
    from panel_flowdash.ui.column_types import (
        COLUMN_ICON_CSS,
        column_html,
        column_icon_html,
        column_label,
        column_type,
    )
    from panel_flowdash.ui.dashboard_bar import (
        EDIT_COMPACT_BREAKPOINT,
        ICON_ONLY_WHEN_COMPACT,
        icon_only_below,
        icon_only_params,
    )
    from panel_flowdash.ui.data_table import DataTable
    from panel_flowdash.ui.inspector_slot import InspectorAction
    from panel_flowdash.ui.lineage import used_by_icons, what_breaks_markup, what_breaks_pane
    from panel_flowdash.ui.list_row import ListGroup, ListRow
    from panel_flowdash.ui.node_preview import (
        PREVIEW_KIND_KEY,
        PreviewCaller,
        preview_context,
        preview_kinds,
        preview_off_loop,
    )
    from panel_flowdash.ui.panel_header import IconActions, MetaLine, PanelHeader
    from panel_flowdash.ui.text import escape_markdown
    from panel_flowdash.ui.tile import VIEW_HEADING_CLASS, VIEW_HEADING_STYLESHEET
    from panel_flowdash.ui.tokens import (
        BAR_CONTAINER_STYLE,
        BREAKPOINTS,
        MUI_SPACING_UNIT,
        RADIUS,
        SPACE,
        TYPE,
        WIDTH,
        SpacingError,
        TypeStep,
        m,
        page_column,
        px,
        space,
    )

_NAMES = {
    "BAR_CONTAINER_STYLE": "tokens",
    "BREAKPOINTS": "tokens",
    "COLUMN_ICON_CSS": "column_types",
    "DataTable": "data_table",
    "EDIT_COMPACT_BREAKPOINT": "dashboard_bar",
    "ICON_ONLY_WHEN_COMPACT": "dashboard_bar",
    "IconActions": "panel_header",
    "InspectorAction": "inspector_slot",
    "ListGroup": "list_row",
    "ListRow": "list_row",
    "MUI_SPACING_UNIT": "tokens",
    "MetaLine": "panel_header",
    "PREVIEW_KIND_KEY": "node_preview",
    "RADIUS": "tokens",
    "SPACE": "tokens",
    "SpacingError": "tokens",
    "TYPE": "tokens",
    "TypeStep": "tokens",
    "VIEW_HEADING_CLASS": "tile",
    "VIEW_HEADING_STYLESHEET": "tile",
    "WIDTH": "tokens",
    "PanelHeader": "panel_header",
    "PreviewCaller": "node_preview",
    "chip": "chips",
    "column_html": "column_types",
    "column_icon_html": "column_types",
    "column_label": "column_types",
    "column_type": "column_types",
    "escape_markdown": "text",
    "icon_only_below": "dashboard_bar",
    "icon_only_params": "dashboard_bar",
    "m": "tokens",
    "page_column": "tokens",
    "preview_context": "node_preview",
    "preview_kinds": "node_preview",
    "preview_off_loop": "node_preview",
    "px": "tokens",
    "register_formatter": "code_field",
    "space": "tokens",
    "style_chip": "chips",
    "used_by_icons": "lineage",
    "what_breaks_markup": "lineage",
    "what_breaks_pane": "lineage",
}


def __getattr__(name: str) -> object:
    module = _NAMES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.{module}"), name)


def __dir__() -> list[str]:
    return sorted({*globals(), *_NAMES})


__all__ = [
    "BAR_CONTAINER_STYLE",
    "BREAKPOINTS",
    "COLUMN_ICON_CSS",
    "EDIT_COMPACT_BREAKPOINT",
    "ICON_ONLY_WHEN_COMPACT",
    "MUI_SPACING_UNIT",
    "PREVIEW_KIND_KEY",
    "RADIUS",
    "SPACE",
    "TYPE",
    "VIEW_HEADING_CLASS",
    "VIEW_HEADING_STYLESHEET",
    "WIDTH",
    "DataTable",
    "IconActions",
    "InspectorAction",
    "ListGroup",
    "ListRow",
    "MetaLine",
    "PanelHeader",
    "PreviewCaller",
    "SpacingError",
    "TypeStep",
    "chip",
    "column_html",
    "column_icon_html",
    "column_label",
    "column_type",
    "escape_markdown",
    "icon_only_below",
    "icon_only_params",
    "m",
    "page_column",
    "preview_context",
    "preview_kinds",
    "preview_off_loop",
    "px",
    "register_formatter",
    "space",
    "style_chip",
    "used_by_icons",
    "what_breaks_markup",
    "what_breaks_pane",
]
