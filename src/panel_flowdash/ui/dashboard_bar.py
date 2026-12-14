"""The bar above a dashboard: view actions in view mode, editing controls in edit mode."""

from __future__ import annotations

import asyncio
import base64
import logging
import threading
import time
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.asset_store import DASHBOARD_KIND
from panel_flowdash.ui.chips import chip, chip_sx
from panel_flowdash.ui.dialogs import cancel_button, dialog_actions, primary_button
from panel_flowdash.ui.health import DashboardHealth
from panel_flowdash.ui.health_popover import HealthPopover
from panel_flowdash.ui.lineage import lineage_pane, show as show_lineage
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.text import escape_markdown, markdown_pane
from panel_flowdash.ui.tokens import BAR_CONTAINER, BAR_CONTAINER_STYLE, BREAKPOINTS, bar_below
from panel_flowdash.util import close_dialog, confirm, open_dialog

if t.TYPE_CHECKING:
    from panel_flowdash.standalone_report import RelatedAsset

logger = logging.getLogger(__name__)

# Overflow menus show only an icon: MenuButton always renders a dropdown arrow.
_OVERFLOW_SX = {
    "minWidth": 0,
    "px": 1,
    "& .MuiButton-startIcon": {"m": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}


# Below these widths of the top bar its labelled actions show only their
# icons, so the actions, search, assistant and theme toggle fit one row: the
# view actions below MUI's lg breakpoint and the wider edit actions below xl.
# The labels stay in the DOM, so the buttons keep their accessible names.
COMPACT_BREAKPOINT = BREAKPOINTS["lg"]
#: The width in px below which the dashboard bar shows its edit actions as icons,
#: for a host button beside them: ``icon_only_below(EDIT_COMPACT_BREAKPOINT)``.
EDIT_COMPACT_BREAKPOINT = BREAKPOINTS["xl"]

# Material UI's sm breakpoint. On narrower screens, phones, the top bar only
# has room for the title, the health chip or save state, Save, the toolbar
# extras and the overflow menu, so the other actions move into that menu.
PHONE_BREAKPOINT = BREAKPOINTS["sm"]
HIDE_ON_PHONE = (
    f"@media (max-width: {PHONE_BREAKPOINT - 0.05}px) {{ :host {{ display: none !important; }} }}"
)

# For the buttons opening the phone's bottom sheets. CSS, so a phone never shows
# the wrong ones before the server knows the window's width.
SHOW_ON_PHONE = (
    f"@media (min-width: {PHONE_BREAKPOINT}px) {{ :host {{ display: none !important; }} }}"
)


def hide_on_phone(css_class: str) -> str:
    """Return a layout's stylesheet hiding its children with *css_class* on a phone.

    For the editor's side panels, which the phone's bottom sheets replace. CSS,
    so a phone never shows them before the server knows the window's width. The
    rule belongs to the layout holding them, not to their own shadow roots:
    WebKit can leave a host hidden by an ``@media`` ``:host`` rule after the
    window widens again, once the styles in its shadow root change.
    """
    return (
        f"@media (max-width: {PHONE_BREAKPOINT - 0.05}px) "
        f"{{ .{css_class} {{ display: none !important; }} }}"
    )


# On phones the buttons left on screen are 44 px touch targets, as are tabs.
PHONE_TOUCH_CSS = (
    f"@media (max-width: {PHONE_BREAKPOINT - 0.05}px) {{ "
    ".MuiButtonBase-root, .MuiTabs-root { min-width: 44px !important; min-height: 44px !important; } }"
)

_BREAKPOINT_ORDER = ("xs", "sm", "md", "lg", "xl")


def _below_breakpoint(breakpoint: str | None, limit: str) -> bool:
    return breakpoint is not None and (
        _BREAKPOINT_ORDER.index(breakpoint) < _BREAKPOINT_ORDER.index(limit)
    )


def breakpoint_for_width(width: int) -> str:
    """Return the Material UI breakpoint name for viewport *width* in pixels."""
    for name in ("xl", "lg", "md", "sm"):
        if width >= BREAKPOINTS[name]:
            return name
    return "xs"


# A button's label sets its line height. Without the label the icon keeps that
# line height, so an icon-only button is as tall as a labelled one.
LABEL_LINE_HEIGHT = "calc(0.8125rem * 1.75)"

# Icon-only controls without a tooltip of their own show their name like the
# MUI tooltips of the buttons beside them: beside the control with an arrow,
# after the same delay. Only a device that can hover shows them on hover, so a
# tap on a touch screen does not leave one open.
_TOOLTIP_CSS = """
  position: absolute;
  top: 50%;
  z-index: 1500;
  padding: 4px 8px;
  border-radius: var(--mui-shape-borderRadius, 4px);
  background: var(--mui-palette-Tooltip-bg, rgba(97, 97, 97, 0.92));
  color: var(--mui-palette-common-white, #fff);
  font-family: inherit;
  font-size: 0.6875rem;
  font-weight: 500;
  line-height: 1.4em;
  letter-spacing: normal;
  text-transform: none;
  white-space: nowrap;
  pointer-events: none;
  animation: fd-tooltip-in 150ms 500ms both;
"""
_TOOLTIP_ARROW_CSS = """
  content: "";
  position: absolute;
  top: 50%;
  z-index: 1500;
  width: 8px;
  height: 8px;
  background: var(--mui-palette-Tooltip-bg, rgba(97, 97, 97, 0.92));
  pointer-events: none;
  animation: fd-tooltip-in 150ms 500ms both;
"""
_TOOLTIP_PLACEMENTS = {
    "right": (
        "left: calc(100% + 14px); transform: translateY(-50%);",
        "left: calc(100% + 10px); transform: translateY(-50%) rotate(45deg);",
    ),
    "left": (
        "right: calc(100% + 14px); transform: translateY(-50%);",
        "right: calc(100% + 10px); transform: translateY(-50%) rotate(45deg);",
    ),
}
TOOLTIP_KEYFRAMES = "@keyframes fd-tooltip-in { from { opacity: 0; } to { opacity: 1; } }"


def tooltip_css(selector: str, content: str, placement: str = "right") -> str:
    """Return CSS showing *content* as a tooltip beside *selector* while it is hovered or focused.

    *selector* is completed with the hover or focus state by the caller's
    ``{state}`` placeholder, e.g. ``".pa-toggle{state}"``. *placement* is
    ``"right"`` or ``"left"``.
    """
    box, arrow = _TOOLTIP_PLACEMENTS[placement]

    def rules(state):
        target = selector.format(state=state)
        return (
            f"{target}::after {{ content: {content}; {_TOOLTIP_CSS} {box} }}"
            f"{target}::before {{ {_TOOLTIP_ARROW_CSS} {arrow} }}"
        )

    return f"@media (hover: hover) {{ {rules(':hover')} }} {rules(':focus-visible')}"


def icon_only_below(width: int, disabled_tooltip: str | None = None) -> str:
    """Return a stylesheet showing only the icons of a button or toggle group below *width*.

    *width* is the top bar's, the ``fd-bar`` container's: the app's header, or
    the dashboard bar's own row. A host header that shows such a control must
    declare the container, e.g. with ``styles=dict(BAR_CONTAINER_STYLE)`` (see
    :mod:`panel_flowdash.ui`); without it the control never drops its label.
    The options of a toggle group show their
    names as tooltips; a button that is disabled, where its own tooltip
    cannot show, shows *disabled_tooltip*.
    """
    disabled = (
        tooltip_css(":host({state}) .MuiButton-root.Mui-disabled", f'"{disabled_tooltip}"')
        if disabled_tooltip
        else ""
    )
    return f"""
{TOOLTIP_KEYFRAMES}
@container {BAR_CONTAINER} (max-width: {width - 0.05}px) {{
  .MuiButton-root, .MuiToggleButton-root {{ font-size: 0 !important; min-width: 0 !important; }}
  .MuiButton-startIcon {{ margin: 0 !important; }}
  .MuiButton-root .material-icons, .MuiToggleButton-root .material-icons {{
    font-size: 1.25rem !important;
    height: {LABEL_LINE_HEIGHT} !important;
    line-height: {LABEL_LINE_HEIGHT} !important;
  }}
  {tooltip_css(".MuiToggleButton-root{state}", "attr(aria-label)")}
  {disabled}
}}
"""


ICON_ONLY_WHEN_COMPACT = icon_only_below(COMPACT_BREAKPOINT)

# Material UI opens a button's tooltip beside it, over the next action in the
# row, and the tooltip takes the pointer: it would swallow a click on that action.
PASSIVE_TOOLTIP_CSS = ".MuiTooltip-popper { pointer-events: none !important; }"

# Done keeps its label longer than the view actions: its eye icon alone does not say
# it ends editing. Below this width the title and save state need the room.
DONE_COMPACT_BREAKPOINT = BREAKPOINTS["md"]

# Below this window width Settings leaves the edit actions for the overflow
# menu, so the title keeps its room. The menu's entries follow Page.breakpoint,
# so these rules do too.
SETTINGS_MENU_BREAKPOINT = BREAKPOINTS["md"]
_SETTINGS_IN_MENU = f"@media (max-width: {SETTINGS_MENU_BREAKPOINT - 0.05}px) {{ :host {{ display: none !important; }} }}"

# Below this window width Full screen and Comments leave the view actions for
# the overflow menu, so the title and its info button keep their room.
VIEW_MENU_BREAKPOINT = BREAKPOINTS["md"]
HIDE_BELOW_VIEW_MENU = f"@media (max-width: {VIEW_MENU_BREAKPOINT - 0.05}px) {{ :host {{ display: none !important; }} }}"


def _icon_only(tooltip: str) -> str:
    """Return a stylesheet showing only a button's icon at any width, its label as the tooltip when disabled."""
    return _follow_window(icon_only_below(100_000, disabled_tooltip=tooltip), True)


_DONE_ICON_ONLY = icon_only_below(DONE_COMPACT_BREAKPOINT)

# Icon buttons are as tall as the text buttons beside them.
_ICON_BUTTON_SX = {"p": f"calc(({LABEL_LINE_HEIGHT} + 12px - 20px) / 2)"}
_ICON_ONLY_WHEN_NARROW = icon_only_below(EDIT_COMPACT_BREAKPOINT)
_COMPACT_STYLESHEETS = (ICON_ONLY_WHEN_COMPACT, _ICON_ONLY_WHEN_NARROW)

# The toggle groups are as tall as the outlined buttons beside them.
_TOGGLE_SX = {
    "& .MuiToggleButton-root": {"textTransform": "none", "px": 1.5, "py": "6px"},
    # Icon-only segments need less padding, which leaves the title room beside the Explore segment.
    f"@container {BAR_CONTAINER} (max-width: {BREAKPOINTS['md'] - 0.05}px)": {
        "& .MuiToggleButton-root": {"px": 1}
    },
}


def _ask_sx(compact_below: int) -> dict:
    """Return the Ask toggle's sx, its label dropped below *compact_below*.

    pmui's Toggle renders at MUI's medium size; these are the small toggle
    groups' metrics beside it.
    """
    return {
        "textTransform": "none",
        "fontSize": "0.8125rem",
        "lineHeight": 1.75,
        "px": 1.5,
        "py": "6px",
        "gap": "8px",
        "whiteSpace": "nowrap",
        # As narrow as a toggle group's icon-only segments once its label is hidden.
        f"@container {BAR_CONTAINER} (max-width: {compact_below - 0.05}px)": {
            "gap": 0,
            "px": 1,
        },
    }


_ASK_SX = _ask_sx(COMPACT_BREAKPOINT)
_EDIT_ASK_SX = _ask_sx(EDIT_COMPACT_BREAKPOINT)

# Icon-only toggle beside the edit tabs, matching their height.
_SPLIT_SX = {
    "minWidth": 0,
    "px": 1,
    "py": _TOGGLE_SX["& .MuiToggleButton-root"]["py"],
    "lineHeight": 1.75,
    "& .material-icons": {
        "height": LABEL_LINE_HEIGHT,
        "lineHeight": LABEL_LINE_HEIGHT,
    },
}

_SAVE_STATE_SX = {
    "color": "text.secondary",
    "whiteSpace": "nowrap",
    # As a block (Typography's caption is an inline span), the caption takes
    # the 2 px padding, which drops it onto the bar's centre line that the
    # breadcrumb beside it shares.
    "display": "block",
    "pt": "2px",
}

_DIRTY_DOT_SX = {
    "display": "inline-flex",
    "alignItems": "center",
    "&::before": {
        "content": '""',
        "display": "inline-block",
        "width": "8px",
        "height": "8px",
        "borderRadius": "50%",
        "bgcolor": "warning.main",
        "mr": 1,
    },
}


# Below this width the save state gives its room in the top bar to the edit
# actions: only the dot of unsaved changes shows, its text stays for screen readers.
SAVE_STATE_TEXT_BREAKPOINT = BREAKPOINTS["md"]
_SAVE_STATE_DOT_ONLY = bar_below(
    "md",
    ".MuiTypography-root { font-size: 0 !important; } "
    ".MuiTypography-root::before { margin-right: 0 !important; }",
)

_BAR_QUERY = f"@container {BAR_CONTAINER} "


def _follow_window(style, window: bool):
    """Return a stylesheet or sx whose top bar container queries follow the window when *window*."""
    if not window:
        return style
    if isinstance(style, str):
        return style.replace(_BAR_QUERY, "@media ")
    return {
        key.replace(_BAR_QUERY, "@media "): _follow_window(value, window)
        if isinstance(value, dict)
        else value
        for key, value in style.items()
    }


_PERIODS = [
    ("Off", 0),
    ("Every minute", 60),
    ("Every 5 min", 300),
    ("Every 15 min", 900),
    ("Every hour", 3600),
]


def format_period(seconds: float) -> str:
    """Return a refresh period as "15 min", "1 hour" or "30 s"."""
    seconds = int(seconds)
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour{'' if hours == 1 else 's'}"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


# How edit mode shows the dashboard: its dataflow or its layout.
_EDIT_TABS = {
    ":material/account_tree: Dataflow": "wiring",
    ":material/grid_view: Layout": "dashboard",
}

# The views shown in place of the workspace on phones, picked in the overflow menu.
_SURFACES = ("explore", "report")


def _view(editor) -> str:
    """Return the phone menu's entry for what the editor shows: a surface, or "view"."""
    return editor.surface if editor.surface in _SURFACES else "view"


def _tab(editor) -> str:
    """Return the edit tab the editor shows: a surface, or its mode, Layout for the report."""
    return editor.surface if editor.surface in _SURFACES else editor.mode


class DashboardBar(Viewer):
    """One row of dashboard controls, with a view and an edit section.

    In view mode it shows the dashboard title, an info button opening the
    description, the health chip (whose popover holds the pipeline and any
    issues), a chip linking to the report or dashboard made from it (or that it
    was made from), and the view actions: Ask, Edit,
    Refresh (its tooltip says when the dashboard was last refreshed) with the
    auto-refresh period, the editor's ``toolbar_extra`` items, Full screen and
    an overflow menu (Create report or dashboard from this one, Related,
    Download, Settings). In edit mode it shows the title with
    the save state, the Dataflow/Layout/Split
    tabs (Dataflow/Layout for the report), Ask when the host has an assistant,
    and the edit actions: Settings, an overflow menu (Download, Import file,
    Clear canvas), Discard, Save and Done.

    ``layout`` arranges these parts. With ``"compact"`` they form one line:
    the description sits behind an info button, and Refresh's tooltip says
    when the dashboard was last refreshed. When a host offers its header
    (``placement="header"``, FlowDashApp's top bar), the bar then renders
    nothing itself: the host places :attr:`lead` after its breadcrumb, which
    stands in for the title, and :attr:`actions` at its end (see
    :attr:`in_header`). With ``"full"`` the bar is always its own row, with a
    large title over a line holding the description, the health chip and
    when the dashboard was last refreshed.

    Each part of a section comes from one method returning a list of
    viewables, so a feature adds an item by extending that method:
    :meth:`_view_meta`, :meth:`_view_actions`, :meth:`_edit_status`,
    :meth:`_edit_actions`, and :meth:`_menu_items` for the menu entries
    (dispatched by :meth:`_on_overflow`). Call :meth:`sync` after changing
    anything they read. On phones the menu also stands in for the actions
    the top bar hides (:meth:`_phone_items`).
    """

    editor = param.Parameter(doc="The FlowDash editor the bar controls.")

    breakpoint: str | None = param.Selector(  # type: ignore[assignment]
        default=None,
        objects=list(_BREAKPOINT_ORDER),
        allow_None=True,
        doc="Current Material UI viewport breakpoint, synced from Page.breakpoint.",
    )

    on_mode = param.Callable(
        default=None,
        doc="""
        Called with "edit" or "view" when the user asks to switch modes. When
        unset the bar switches the editor's `editable` itself, asking first
        when leaving edit mode with unsaved changes.""",
    )

    on_create_report = param.Callable(
        default=None,
        doc="""
        Called with no arguments when the user asks to create a report from
        the open dashboard. Offered first in the dashboard's overflow menu
        when this is set and ``may_copy`` allows it.""",
    )

    on_create_dashboard = param.Callable(
        default=None,
        doc="""
        Called with no arguments when the user asks to create a dashboard from
        the open report. Offered first in the report's overflow menu when this
        is set and ``may_copy`` allows it.""",
    )

    on_duplicate = param.Callable(
        default=None,
        doc="""
        Called with no arguments when the user duplicates the open dashboard
        or report from its overflow menu.""",
    )

    on_embedded_report = param.Callable(
        default=None,
        doc="""
        Called with no arguments when the user opens a legacy embedded report
        carried by the open dashboard (promotes it to a report asset for
        editors, or opens it read-only for viewers).""",
    )

    may_copy = param.Callable(
        default=None,
        doc="""
        Called with the open asset; creating a report/dashboard from it or
        duplicating it is offered only when this returns True. When unset,
        every asset may be copied.""",
    )

    related_assets = param.Callable(
        default=None,
        doc="""
        Called with the open dashboard or report; returns a sequence of
        :class:`~panel_flowdash.standalone_report.RelatedAsset` linked to it
        via ``source`` or ``copied_from``.""",
    )

    on_open_asset = param.Callable(
        default=None,
        doc="""
        Called with ``asset_id`` when the user follows a sibling chip or a
        Related entry in the overflow menu.""",
    )

    on_share = param.Callable(
        default=None,
        doc="""
        Called with no arguments when the user asks to share the dashboard
        from a phone's overflow menu, which offers it in edit mode while this
        is set. A host sets it while it shows a Share button, which it hides
        on phones with `HIDE_ON_PHONE`.""",
    )

    report_source = param.Callable(
        default=None,
        doc="""
        Legacy callback called with an opened report; returns the title of the
        dashboard it was made from, or None. Used when ``related_assets`` is unset.""",
    )

    on_open_source = param.Callable(
        default=None,
        doc="""
        Legacy callback called with no arguments when the user follows a
        report's link back to its source dashboard.""",
    )

    lineage = param.Callable(
        default=None,
        doc="""
        Called with the open dashboard or report; returns the escaped HTML
        of what it reads and what uses it (see
        `panel_flowdash.ui.lineage.asset_lineage_markup`), shown in the info
        popup under its description, or "" for none. The info button is
        offered on every stored asset when this is set.""",
    )

    layout = param.Selector(
        default="compact",
        objects=["compact", "full"],
        doc="""
        "compact" keeps the bar to one line and lets a host header take it,
        "full" shows it as its own row with the title over a meta line.""",
    )

    placement = param.Selector(
        default="row",
        objects=["row", "header"],
        doc="""
        Whether a host offers its header for the bar ("header"), which then
        takes :attr:`lead` and :attr:`actions` and shows the dashboard's title
        while the layout is "compact", or not ("row"). The header must declare
        the top bar container (`panel_flowdash.ui.BAR_CONTAINER_STYLE`), whose
        width the actions drop their labels at.""",
    )

    visible = param.Boolean(default=True, doc="Whether the bar is shown.")

    def __init__(self, **params):
        super().__init__(**params)
        editor = self.editor
        self._saved_at: str | None = None
        self._source_title: str | None = None
        self._related: list[RelatedAsset] = []
        # The asset `_related` was loaded for, and a count of loads, so the report
        # view and the breadcrumb can reuse it instead of scanning the store again.
        self._related_for: str | None = None
        self.related_generation = 0
        self._primary_sibling_id: str | None = None
        # An Edit click the server got while the asset on screen was still loading, see `_edit`.
        self._edit_when_ready = False
        # Set by a host FlowDashApp that drives `breakpoint` from `Page.breakpoint`.
        self._page_managed = False

        self.title = pmui.Typography(
            variant="subtitle1",
            margin=0,
            sx={
                "whiteSpace": "nowrap",
                "overflow": "hidden",
                "textOverflow": "ellipsis",
                "fontWeight": 500,
            },
        )
        self.save_state = pmui.Typography(
            variant="caption",
            sx=_SAVE_STATE_SX,
            margin=0,
            stylesheets=[_SAVE_STATE_DOT_ONLY],
        )
        self.info_button = pmui.IconButton(
            icon="info_outline",
            size="small",
            margin=0,
            color="default",
            description="About this dashboard",
            css_classes=["fd-description"],
            sx={"color": "text.secondary"},
            # On a phone the overflow menu opens the popup, so the title keeps its room.
            stylesheets=[HIDE_ON_PHONE],
        )
        self.info_button.on_click(self._on_info_click)
        self._about = pmui.Typography(
            variant="body2", margin=0, sx={"color": "text.secondary", "whiteSpace": "pre-wrap"}
        )
        self._lineage = lineage_pane(margin=(8, 0, 0, 0))
        self.info_popup = pmui.Popup(
            pn.Column(self._about, self._lineage, margin=0, sizing_mode="stretch_width"),
            anchor_origin={"horizontal": "left", "vertical": "bottom"},
            transform_origin={"horizontal": "left", "vertical": "top"},
            modal=False,
            label="About this dashboard",
            css_classes=["fd-description-popover"],
            sx={
                "& .MuiPopover-paper": {
                    "p": 2,
                    "mt": 1,
                    "maxWidth": "min(420px, calc(100vw - 32px))",
                    "borderRadius": "12px",
                },
            },
        )
        # The popup takes the button beside it as its trigger.
        self.info = pn.Row(
            self.info_button,
            self.info_popup,
            margin=0,
            align="center",
            styles={"width": "fit-content", "flex": "0 0 auto"},
        )
        self.description = pmui.Typography(
            variant="body2",
            margin=0,
            sx={"color": "text.secondary"},
            styles={"flex-basis": "100%"},
        )
        self.refresh_label = pmui.Typography(
            variant="caption", sx={"color": "text.secondary"}, margin=0
        )
        self.health = DashboardHealth(editor)
        self.health_popover = HealthPopover(editor=editor, health=self.health)
        self.health_chip = self.health_popover.chip
        base_sibling_sx = chip_sx("filter", selected=True)
        self.sibling_chip = chip(
            "",
            role="filter",
            selected=True,
            icon="description",
            visible=False,
            css_classes=["fd-sibling-chip"],
            sx={
                **base_sibling_sx,
                "maxWidth": "240px",
                "& .MuiChip-label": {
                    **base_sibling_sx["& .MuiChip-label"],
                    "overflow": "hidden",
                    "textOverflow": "ellipsis",
                    "whiteSpace": "nowrap",
                },
            },
            stylesheets=[HIDE_BELOW_VIEW_MENU],
        )
        self.sibling_chip.on_click(self._on_sibling_chip_click)
        self.refresh_text = ""
        self._refreshed_at: str | None = None

        # Refresh and the period menu sit flush, as one split button.
        self.refresh_button = pmui.Button(
            label="Refresh",
            icon="refresh",
            variant="outlined",
            size="small",
            margin=(0, 0, 0, 4),
            description="Refresh now",
            sx={"borderTopRightRadius": 0, "borderBottomRightRadius": 0},
            stylesheets=[PASSIVE_TOOLTIP_CSS, ICON_ONLY_WHEN_COMPACT, HIDE_ON_PHONE],
        )
        self.refresh_button.on_click(lambda _event: editor.trigger_refresh())
        self.refresh_period = pmui.MenuButton(
            label="Off",
            variant="outlined",
            size="small",
            description="Update automatically",
            margin=(0, 4, 0, 0),
            sx={
                "borderTopLeftRadius": 0,
                "borderBottomLeftRadius": 0,
                "ml": "-1px",
                "minWidth": 0,
                "whiteSpace": "nowrap",
                "color": "text.secondary",
            },
            stylesheets=[PASSIVE_TOOLTIP_CSS, HIDE_ON_PHONE, *menu_stylesheets()],
        )
        self.refresh_period.on_click(self._on_period_chosen)
        # The browser handles the click, as full screen needs the user's gesture.
        self.fullscreen_button = pmui.IconButton(
            icon="fullscreen",
            description="Full screen",
            size="small",
            margin=(0, 4),
            align="center",
            css_classes=[pmui.Fullscreen.TOGGLE_CLASS],
            sx=_ICON_BUTTON_SX,
            stylesheets=[PASSIVE_TOOLTIP_CSS, HIDE_BELOW_VIEW_MENU],
        )
        self._syncing = False
        self.ask_button = pmui.Toggle(
            label="Ask",
            icon="forum",
            icon_size="18px",
            value=editor.ask,
            margin=(0, 4),
            description="Ask about this dashboard",
            css_classes=["fd-ask-toggle"],
            sx=_ASK_SX,
            stylesheets=[PASSIVE_TOOLTIP_CSS, ICON_ONLY_WHEN_COMPACT, HIDE_ON_PHONE],
        )
        self.ask_button.param.watch(self._on_ask_toggled, "value")
        self.edit_button = pmui.Button(
            label="Edit",
            icon="edit",
            variant="outlined",
            size="small",
            margin=(0, 4),
            description="Edit",
            css_classes=["fd-edit-button"],
            stylesheets=[PASSIVE_TOOLTIP_CSS, ICON_ONLY_WHEN_COMPACT, HIDE_ON_PHONE],
        )
        self.edit_button.on_click(lambda _event: self._edit())

        self.mode_tabs = pmui.RadioButtonGroup(
            options=_EDIT_TABS,
            value=self._active_tab(),
            size="small",
            margin=(0, 4, 0, 4),
            sx=_TOGGLE_SX,
            stylesheets=[_ICON_ONLY_WHEN_NARROW, HIDE_ON_PHONE],
        )
        # No edit tab is active on Explore; keep value=None from coercing to "wiring" on render.
        self.mode_tabs._allows_none = True
        self.mode_tabs.param.watch(self._on_tab, "value")
        split_disabled = not editor._can_split
        self.split_button = pmui.Toggle(
            label="",
            icon="vertical_split",
            icon_size="18px",
            value=editor.split and not split_disabled,
            disabled=split_disabled,
            margin=(0, 12, 0, 0),
            description="Show the dataflow beside",
            aria_label="Show the dataflow beside",
            css_classes=["fd-split-toggle"],
            sx=_SPLIT_SX,
            stylesheets=[PASSIVE_TOOLTIP_CSS, HIDE_ON_PHONE],
        )
        self.split_button.param.watch(self._on_split_toggled, "value")
        editor.param.watch(self._sync_switchers, ["surface", "mode", "split", "read_only", "ask"])
        editor.param.watch(lambda *_events: self.sync(), ["assistant", "read_only"])
        # The overflow menu offers the views the switchers have no room for and,
        # on a phone in edit mode, opens or closes the assistant.
        editor.param.watch(lambda *_events: self.sync(), ["surface", "ask"])
        # An icon, so the edit actions keep to one row beside the switches and tabs.
        self.settings_button = pmui.IconButton(
            icon="tune",
            size="small",
            margin=(0, 4),
            color="primary",
            description="Settings",
            sx=_ICON_BUTTON_SX,
            stylesheets=[PASSIVE_TOOLTIP_CSS, HIDE_ON_PHONE, _SETTINGS_IN_MENU],
        )
        # Discard and Save are quiet icons and Done a text action, so the edit actions stay compact.
        self.discard_button = pmui.Button(
            label="Discard",
            icon="undo",
            variant="text",
            color="default",
            size="small",
            margin=(0, 2),
            description="Discard",
            sx={"color": "text.secondary"},
            stylesheets=[PASSIVE_TOOLTIP_CSS, _icon_only("Discard"), HIDE_ON_PHONE],
        )
        self.discard_button.on_click(lambda _event: self._confirm_discard())
        self.save_button = pmui.Button(
            label="Save",
            icon="save",
            variant="text",
            size="small",
            margin=(0, 2),
            description="Save",
            stylesheets=[PASSIVE_TOOLTIP_CSS, _icon_only("Save"), PHONE_TOUCH_CSS],
        )
        self.done_button = pmui.Button(
            label="Done",
            icon="check",
            variant="text",
            size="small",
            margin=(0, 4, 0, 2),
            description="Done",
            sx={"fontWeight": 600},
            stylesheets=[PASSIVE_TOOLTIP_CSS, _DONE_ICON_ONLY, HIDE_ON_PHONE],
        )
        self.done_button.on_click(lambda _event: self.request_mode("view"))

        self.overflow = pmui.MenuButton(
            icon="more_vert",
            label="",
            variant="text",
            size="small",
            color="default",
            description="More actions",
            margin=(0, 4),
            sx=_OVERFLOW_SX,
            css_classes=["fd-more-actions"],
            stylesheets=[PASSIVE_TOOLTIP_CSS, PHONE_TOUCH_CSS, *menu_stylesheets()],
        )
        self.overflow.on_click(self._on_overflow)
        self._divider = pmui.Divider(
            orientation="vertical",
            height=24,
            margin=(0, 8),
            align="center",
            stylesheets=[HIDE_ON_PHONE],
        )
        # The menu cannot start a browser download itself, so a hidden button
        # receives the file and saves it as soon as its data arrives.
        self.download_button = pmui.FileDownload(
            callback=editor._download_callback,
            filename="dashboard.json",
            auto=True,
            visible=False,
        )
        self.param.watch(lambda _event: self.sync(), "breakpoint")

        self._lead = pn.FlexBox(
            align_items="center",
            flex_wrap="nowrap",
            gap="8px",
            margin=0,
            sizing_mode=None,
            styles={"min-width": "0", "flex": "0 1 auto"},
            css_classes=["fd-dashboard-lead"],
        )
        # The full layout's line under the title, which wraps so the
        # description can take a line of its own.
        self._meta = pn.FlexBox(
            align_items="center", flex_wrap="wrap", gap="2px 12px", margin=0, sizing_mode=None
        )
        self._title_block = pn.Column(self.title, self._meta, margin=(0, 8, 0, 0), min_width=0)
        self._actions = pn.FlexBox(
            align_items="center",
            flex_wrap="wrap",
            margin=0,
            sizing_mode=None,
            styles={"width": "fit-content", "max-width": "100%"},
            css_classes=["fd-dashboard-actions"],
        )
        # A FlexBox rather than a Paper, so the actions wrap below the title on narrow screens.
        self._bar = pn.FlexBox(
            self._lead,
            self._actions,
            align_items="center",
            flex_wrap="wrap",
            justify_content="space-between",
            margin=0,
            sizing_mode="stretch_width",
            visible=param.bind(
                lambda visible, *_: visible and not self.in_header,
                self.param.visible,
                self.param.placement,
                self.param.layout,
            ),
            css_classes=["fd-dashboard-bar"],
            styles={
                "padding": "8px 16px",
                "gap": "8px 16px",
                "background": "var(--mui-palette-background-paper)",
                "border-bottom": "1px solid var(--mui-palette-divider)",
                # Its own row is the top bar its items adapt to, as the header is otherwise.
                **BAR_CONTAINER_STYLE,
            },
        )
        # The bar's items with top bar queries, with the stylesheets and sx (None:
        # set elsewhere) they have in a host header.
        self._bar_queries = {
            widget: (list(widget.stylesheets), sx)
            for widget, sx in [
                (self.save_state, None),
                (self.health_chip, None),
                (self.refresh_button, None),
                (self.ask_button, _ASK_SX),
                (self.edit_button, None),
                (self.mode_tabs, _TOGGLE_SX),
                (self.done_button, None),
            ]
        }
        self.param.watch(lambda *_events: self.sync(), ["layout", "placement", "on_share"])
        # In a host header the lead and actions hide with the bar, e.g. in full screen.
        self.param.watch(lambda _event: self._sync_lead(), "visible")
        editor.param.watch(self._on_dashboard_changed, "dashboard")
        editor.param.watch(self._on_saved, "saved")
        # The overflow menu offers Comments while the host does.
        editor.param.watch(lambda _event: self.sync(), "on_comments")
        editor.param.watch(lambda _event: self._sync_overflow(), "asset_kinds")
        self.param.watch(lambda _event: self.refresh_related(), "related_assets")
        editor.settings.param.watch(self._sync_view_meta, ["description", "refresh_period"])
        self.health.param.watch(self._sync_view_meta, ["tiles"])

    @property
    def on_standalone_report(self):
        """Legacy alias for :attr:`on_create_report`."""
        return self.on_create_report

    @on_standalone_report.setter
    def on_standalone_report(self, callback):
        self.on_create_report = callback

    @property
    def may_make_standalone_report(self):
        """Legacy alias for :attr:`may_copy`."""
        return self.may_copy

    @may_make_standalone_report.setter
    def may_make_standalone_report(self, callback):
        self.may_copy = callback

    @property
    def in_header(self) -> bool:
        """Whether a host header shows the lead and actions in place of the bar's own row."""
        return self.placement == "header" and self.layout == "compact"

    @property
    def lead(self):
        """The title's companions: the info button and health chip, or the save state."""
        return self._lead

    @property
    def actions(self):
        """The actions of the current mode."""
        return self._actions

    # ------------------------------------------------------------------
    # Sections, the extension points
    # ------------------------------------------------------------------

    def _view_meta(self) -> list:
        """Items with the title in view mode.

        The description, the health chip and, in the full layout, when the
        dashboard was last refreshed.
        """
        full = self.layout == "full"
        items = []
        if self.editor._has_code_drafts() and not self.editor.read_only:
            # Held while viewing, until the code panel runs or discards them.
            items.append(self.save_state)
        if full and self._about.object:
            items.append(self.description)
        if self._offers_info():
            items.append(self.info)
        if self.health.tiles:
            items.append(self.health_popover.__panel__())
        if self.sibling_chip.visible:
            items.append(self.sibling_chip)
        if full and self.refresh_label.object:
            items.append(self.refresh_label)
        return items

    def _offers_info(self) -> bool:
        """Whether view mode offers the info popup, behind its button or a phone's menu entry."""
        return (bool(self._about.object) and self.layout != "full") or self._offers_lineage()

    def _offers_lineage(self) -> bool:
        return self.lineage is not None and self.editor.shown_asset is not None

    async def _on_info_click(self, _event) -> None:
        await self.toggle_info()

    @property
    def is_phone(self) -> bool:
        """Whether the viewport is below the phone (sm) breakpoint."""
        return _below_breakpoint(self.breakpoint, "sm")

    @property
    def _is_settings_narrow(self) -> bool:
        return _below_breakpoint(self.breakpoint, "md")

    @property
    def _is_view_narrow(self) -> bool:
        return _below_breakpoint(self.breakpoint, "md")

    async def toggle_info(self) -> None:
        """Open the info popup, with the asset's lineage worked out again, or close it.

        The lineage is worked out off the event loop, since it may read
        every stored asset.
        """
        if self.info_popup.open:
            self.info_popup.open = False
            return
        # On a phone its button is hidden, so it opens under the top bar.
        self.info_popup.anchor_position = _PHONE_INFO_AT if self.is_phone else None
        markup = ""
        dashboard = self.editor.shown_asset
        if self._offers_lineage():
            try:
                markup = await asyncio.to_thread(self.lineage, dashboard) or ""
            except Exception:
                logger.exception("Could not show the lineage of the dashboard")
        if getattr(self.editor.shown_asset, "asset_id", None) != getattr(
            dashboard, "asset_id", None
        ):
            return
        show_lineage(self._lineage, markup)
        self.info_popup.open = True

    def _view_actions(self) -> list:
        """Actions on the right in view mode: Ask and Edit first.

        The order mirrors edit mode, where the tabs and Ask come first, then
        the actions (``toolbar_extra`` such as Share) and the overflow menu.
        """
        editor = self.editor
        actions = [self.ask_button]
        if not editor.read_only:
            actions.append(self.edit_button)
        actions += [
            self.refresh_button,
            self.refresh_period,
            *editor.toolbar_extra,
            self.fullscreen_button,
        ]
        if self._overflow_items():
            actions.append(self.overflow)
        return actions

    def _edit_status(self) -> list:
        """Items on the line under the title in edit mode."""
        items = [self.save_state]
        if self.sibling_chip.visible:
            items.append(self.sibling_chip)
        return items

    def _edit_actions(self) -> list:
        """Actions on the right in edit mode: the tabs, split and Ask first."""
        ask = [self.ask_button] if self.editor.assistant else []
        return [
            self.mode_tabs,
            self.split_button,
            *ask,
            self.settings_button,
            *self.editor.toolbar_extra,
            self.overflow,
            self._divider,
            self.discard_button,
            self.save_button,
            self.done_button,
        ]

    def _overflow_items(self) -> list[dict]:
        """Entries of the overflow menu for the current mode.

        Each entry has an ``action`` key that :meth:`_on_overflow` dispatches on.
        A destructive entry goes last and is shown in the error colour.
        """
        phone = []
        if self.is_phone:
            phone = self._phone_items()
        else:
            if self._is_settings_narrow and self.editor.editable and not self.editor.read_only:
                phone.append(_SETTINGS)
            if self._is_view_narrow and not self.editor.editable:
                phone += [*self._comments_items(), _PHONE_FULLSCREEN]
        items = self._menu_items()
        return [*phone, None, *items] if phone and items else phone or items

    def _phone_items(self) -> list[dict]:
        """Entries for the actions the top bar hides on phones, first in the overflow menu."""
        editor = self.editor
        if editor.editable:
            current = _tab(editor)
            items = [
                {"label": label, "icon": icon, "action": f"tab:{tab}"}
                for tab, label, icon in _PHONE_TABS
                if tab != current
                and not (editor.shows_report and tab == "dashboard")
                and not (not editor.shows_report and tab == "report")
            ]
            if editor.assistant:
                # The drawer stays closed on the Explore view even while Ask is on.
                shown = editor.ask and editor.surface != "explore"
                items.append(_PHONE_CLOSE_ASSISTANT if shown else _PHONE_ASSISTANT)
            if not editor.read_only:
                items.append(_SETTINGS)
            if self.on_share is not None:
                items.append(_PHONE_SHARE)
            if editor.dirty:
                items.append(_PHONE_DISCARD)
            return [*items, _PHONE_DONE]
        current = _view(editor)
        items = [
            {"label": label, "icon": icon, "action": f"mode:{mode}"}
            for mode, label, icon in _PHONE_MODES
            if mode != current
            # The menu has no disabled entries, so Edit leaves it while the desktop button is disabled.
            and not (mode == "edit" and (editor.read_only or editor.loading_view))
            and not (mode == "view" and editor.shows_report)
            and not (mode == "report" and not editor.shows_report)
        ]
        about = [_PHONE_ABOUT] if self._offers_info() else []
        return [*items, _PHONE_REFRESH, *self._comments_items(), _PHONE_FULLSCREEN, *about]

    def _comments_items(self) -> list[dict]:
        """Return the Comments entry when the host offers comments on the open asset."""
        return [_COMMENTS] if self.editor.on_comments is not None else []

    def _can_copy(self, asset) -> bool:
        return asset is not None and (self.may_copy is None or bool(self.may_copy(asset)))

    def _related_menu_items(self) -> list[dict]:
        """Entries navigating to related dashboards and reports linked by source/copied_from."""
        editor = self.editor
        if self._related and self.on_open_asset is not None:
            return [
                {
                    "label": rel.label,
                    "icon": rel.icon,
                    "action": f"open_sibling:{rel.asset_id}",
                }
                for rel in self._related
            ]
        if self._source_title and self.on_open_source is not None and editor.is_report:
            return [
                {
                    "label": f"Dashboard: {self._source_title}",
                    "icon": "dashboard",
                    "action": "open_source",
                }
            ]
        return []

    def _menu_items(self) -> list[dict]:
        """Entries of the overflow menu on every screen."""
        editor = self.editor
        dashboard = editor.dashboard
        top: list[dict] = []
        if dashboard is not None:
            can_copy = self._can_copy(dashboard)
            kind_enabled = dashboard.kind in editor.asset_kinds
            if editor.is_report:
                if self.on_create_dashboard is not None and can_copy:
                    top.append(_CREATE_DASHBOARD)
                if self.on_duplicate is not None and can_copy and kind_enabled:
                    top.append(_DUPLICATE_REPORT)
            elif dashboard.kind == DASHBOARD_KIND:
                if self.on_create_report is not None and can_copy:
                    top.append(_CREATE_REPORT)
                if dashboard.report is not None:
                    if editor.surface == "report":
                        top.append(_BACK_TO_DASHBOARD)
                    elif self.on_embedded_report is not None:
                        top.append(_EMBEDDED_REPORT)
                if self.on_duplicate is not None and can_copy and kind_enabled:
                    top.append(_DUPLICATE_DASHBOARD)

        related = self._related_menu_items()
        rest: list[dict] = []
        if not editor.editable:
            if not editor.read_only:
                rest = [_DOWNLOAD, _DOWNLOAD_YAML, _SETTINGS]
        else:
            rest = [_DOWNLOAD, _DOWNLOAD_YAML, _IMPORT]
            if editor._tile_items:
                rest += [None, _CLEAR]

        # pmui.MenuButton renders dividers (None) only and has no non-interactive
        # section headers, so related links are separated by a divider here while
        # the breadcrumb menu groups them under "Related".
        sections = [section for section in (top, related, rest) if section]
        items: list[dict] = []
        for idx, section in enumerate(sections):
            if idx:
                items.append(None)
            items.extend(section)
        return items

    def _on_overflow(self, item):
        action = item.get("action") if isinstance(item, dict) else None
        if action is None:
            return
        kind, _, value = action.partition(":")
        if kind == "mode":
            self._choose_view(value)
        elif kind == "tab":
            self._choose_tab(value)
        elif kind == "assistant":
            self._show_assistant(value == "open")
        elif kind == "open_sibling" and self.on_open_asset is not None:
            self.on_open_asset(value)
        elif action == "refresh":
            self.editor.trigger_refresh()
        elif action == "share" and self.on_share is not None:
            self.on_share()
        elif action == "about":
            param.parameterized.async_executor(self.toggle_info)
        elif action == "fullscreen":
            self.editor.fullscreen = True
        elif action == "comments":
            self.editor.open_comments()
        elif action == "discard":
            self._confirm_discard()
        elif action == "done":
            self.request_mode("view")
        elif action == "download":
            self.download()
        elif action == "download_yaml":
            self.download("yaml")
        elif action == "import":
            self.open_import()
        elif action == "clear":
            self.editor._clear_dialog.open = True
        elif action == "settings":
            self.editor._settings_view.show("general")
        elif (
            action in ("create_report", "standalone_report") and self.on_create_report is not None
        ):
            self.on_create_report()
        elif action == "create_dashboard" and self.on_create_dashboard is not None:
            self.on_create_dashboard()
        elif action == "duplicate" and self.on_duplicate is not None:
            self.on_duplicate()
        elif action == "embedded_report" and self.on_embedded_report is not None:
            self.on_embedded_report()
        elif action == "back_to_dashboard":
            self.editor.surface = "workspace"
        elif action == "open_source" and self.on_open_source is not None:
            self.on_open_source()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _sync_queries(self, editing: bool):
        """Drop the label of Ask where the actions of the mode do theirs.

        In a host header the bar's items follow the header, the ``fd-bar``
        container. In the bar's own row they follow the window, as the
        overflow menu and the controls bar do: the row is narrower than the
        window by the rail beside it, and would switch later than they do.
        """
        compact = _ICON_ONLY_WHEN_NARROW if editing else ICON_ONLY_WHEN_COMPACT
        window = not self.in_header
        for widget, (stylesheets, sx) in self._bar_queries.items():
            if widget is self.ask_button:
                stylesheets = [*(s for s in stylesheets if s not in _COMPACT_STYLESHEETS), compact]
                sx = _EDIT_ASK_SX if editing else _ASK_SX
            stylesheets = [_follow_window(s, window) for s in stylesheets]
            if widget.stylesheets != stylesheets:
                widget.stylesheets = stylesheets
            if sx is not None:
                sx = _follow_window(sx, window)
                if widget.sx != sx:
                    widget.sx = sx

    @pn.io.hold()
    def sync(self):
        """Reflect the editor's mode, dashboard and save state in the bar."""
        editor = self.editor
        editing = editor.editable
        # While an asset loads in view mode, the one it shows loading.
        dashboard = editor.shown_asset
        self._sync_queries(editing)
        self.title.object = (
            escape_markdown(dashboard.title) if dashboard is not None else "Untitled dashboard"
        )
        state, dirty = self._save_state_text()
        self.save_state.param.update(
            object=state,
            sx={**_SAVE_STATE_SX, **(_DIRTY_DOT_SX if dirty else {})},
        )
        self._update_view_meta()
        self._sync_sibling_chip()
        self.health_popover.sync()
        self._sync_lead()
        # The hidden download button rides along with the actions, which are always rendered.
        actions = [
            *(self._edit_actions() if editing else self._view_actions()),
            self.download_button,
        ]
        if list(self._actions) != actions:
            self._actions[:] = actions
        self._sync_overflow()
        self.edit_button.disabled = editor.loading_view
        self.save_button.disabled = editor.read_only or not (
            editor.dirty or editor._has_unsent_edits()
        )
        self.discard_button.disabled = not editor.dirty
        self.settings_button.disabled = editor.read_only
        self._sync_switchers()

    def sync_loading(self):
        """Keep Edit disabled while the asset on screen is still loading or rendering its first view.

        Once it is ready, an Edit click deferred by `_edit` enters edit mode.
        """
        loading = self.editor.loading_view
        if self.edit_button.disabled != loading:
            self.edit_button.disabled = loading
            self._sync_overflow()
        if self._edit_when_ready and not loading:
            self._edit_when_ready = False
            # On the next tick, as the load that just finished may still be on the stack.
            doc = pn.state.curdoc
            if doc is not None and doc.session_context is not None:
                doc.add_next_tick_callback(self._edit)
            else:
                self._edit()

    def cancel_edit_when_ready(self):
        """Forget an Edit click deferred by `_edit`, as the asset it was meant for is not shown after all."""
        self._edit_when_ready = False

    def _sync_overflow(self):
        items = self._overflow_items()
        self.overflow.param.update(
            items=items,
            # Leaves out PHONE_TOUCH_CSS and PASSIVE_TOOLTIP_CSS as before: a 44 px
            # button here truncates a phone's title.
            stylesheets=menu_stylesheets(danger_last=bool(items) and items[-1] is _CLEAR),
        )

    def _active_tab(self) -> str | None:
        """Return the active edit tab: Layout for a report surface, else editor.mode."""
        editor = self.editor
        if editor.surface == "report":
            return "dashboard"
        return editor.mode if editor.surface == "workspace" else None

    def _sync_switchers(self, *_events):
        """Show the open tab in the tabs and whether Ask is open."""
        editor = self.editor
        tab = self._active_tab()
        # Showing the editor's state is not a choice of the person's.
        self._syncing = True
        try:
            if self.mode_tabs.value != tab:
                self.mode_tabs.value = tab
            disabled = not editor._can_split
            split_value = editor.split and not disabled
            if self.split_button.value != split_value or self.split_button.disabled != disabled:
                self.split_button.param.update(value=split_value, disabled=disabled)
            if self.ask_button.value != editor.ask:
                self.ask_button.value = editor.ask
        finally:
            self._syncing = False

    def _load_related(self):
        """Query related siblings for the open asset and cache them on the bar."""
        asset = self.editor.dashboard
        if asset is not None and self.related_assets is not None:
            self._related = list(self.related_assets(asset) or ())
        else:
            self._related = []
        self._related_for = asset.asset_id if asset is not None else None
        self.related_generation += 1

    def cached_related(self, asset_id: str) -> tuple[RelatedAsset, ...] | None:
        """Return the siblings last loaded for *asset_id*, or None if another asset's are cached."""
        if self.related_assets is None or asset_id != self._related_for:
            return None
        return tuple(self._related)

    def refresh_related(self):
        """Re-fetch related siblings and update the sibling chip and overflow menu."""
        self._load_related()
        self._sync_sibling_chip()
        self._sync_lead()
        self._sync_overflow()

    def _sync_sibling_chip(self):
        """Update the top-bar sibling link chip from the cached related siblings."""
        editor = self.editor
        if self._related and self.on_open_asset is not None:
            primary = self._related[0]
            self._primary_sibling_id = primary.asset_id
            self.sibling_chip.param.update(
                label=primary.label,
                icon=primary.icon,
                visible=True,
            )
        elif self._source_title and self.on_open_source is not None and editor.is_report:
            self._primary_sibling_id = None
            self.sibling_chip.param.update(
                label=f"Dashboard: {self._source_title}",
                icon="dashboard",
                visible=True,
            )
        else:
            self._primary_sibling_id = None
            self.sibling_chip.visible = False

    def _on_sibling_chip_click(self, _event):
        if self._primary_sibling_id and self.on_open_asset is not None:
            self.on_open_asset(self._primary_sibling_id)
        elif self.on_open_source is not None:
            self.on_open_source()

    def _sync_lead(self):
        row = not self.in_header
        editing = self.editor.editable
        full = self.layout == "full"
        sub = self._edit_status() if editing else self._view_meta()
        self.title.variant = "h5" if full and not editing else "subtitle1"
        if full:
            # The title over a wrapping meta line, the way a page heading reads.
            if list(self._meta) != sub:
                self._meta[:] = sub
            lead, head = [], self._title_block
        else:
            lead, head = ([self.title, *sub] if row else sub), self._lead
        if list(self._lead) != lead:
            self._lead[:] = lead
        # In header placement the host renders the lead and actions, and a
        # model must not be rendered in two places. Hidden there, the actions
        # still carry the download button.
        parts = [head, self._actions] if row else []
        if list(self._bar) != parts:
            self._bar[:] = parts
        shown = row or self.visible
        self._lead.visible = shown
        self._actions.visible = shown

    def _save_state_text(self) -> tuple[str, bool]:
        editor = self.editor
        if editor.read_only:
            return ("Read-only" if editor.dashboard is not None else ""), False
        if editor.dirty:
            return "Unsaved changes", True
        if editor._has_code_drafts():
            return "Edits not run", True
        if self._saved_at is not None:
            return f"Saved {self._saved_at}", False
        if editor.dashboard is not None:
            return "All changes saved", False
        return "", False

    def _update_view_meta(self):
        settings = self.editor.shown_settings
        period = settings.refresh_period
        text = f"Refreshed {self._refreshed_at}" if self._refreshed_at else ""
        if text and period:
            text += f", auto-refresh every {format_period(period)}"
        self.refresh_text = text
        self.refresh_label.object = text
        self.refresh_button.description = f"Refresh now. {text}." if text else "Refresh now"
        description = settings.description.strip()
        self.description.object = self._about.object = escape_markdown(description)
        if not description and not self._offers_lineage():
            self.info_popup.open = False
        label = format_period(period) if period else "Off"
        self.refresh_period.param.update(
            label=label,
            # The name includes the visible label.
            description=f"Update automatically: {label}",
            items=[
                {
                    "label": label,
                    "icon": "radio_button_checked"
                    if seconds == period
                    else "radio_button_unchecked",
                    "period": seconds,
                }
                for label, seconds in _PERIODS
            ],
        )

    def _sync_view_meta(self, *_events):
        if self.editor.editable:
            return
        self._update_view_meta()
        self._sync_lead()
        # A phone's menu offers the info popup while there is a description.
        self._sync_overflow()

    def stamp_refresh(self):
        """Record that the dashboard was refreshed now."""
        self._refreshed_at = time.strftime("%H:%M")
        with pn.io.hold():
            self._update_view_meta()
            if not self.editor.editable:
                self._sync_lead()

    def _on_period_chosen(self, item):
        """Set the auto-refresh period for this session, without marking the dashboard changed."""
        if not isinstance(item, dict) or "period" not in item:
            return
        editor = self.editor
        editor._loading_settings = True
        try:
            editor.settings.refresh_period = item["period"]
        finally:
            editor._loading_settings = False

    def _on_dashboard_changed(self, _event):
        self._saved_at = None
        editor = self.editor
        self._source_title = (
            self.report_source(editor.dashboard)
            if editor.is_report and self.related_assets is None and self.report_source is not None
            else None
        )
        self._load_related()
        self.sync()

    def _on_saved(self, _event):
        self._saved_at = time.strftime("%H:%M")
        self.sync()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    # Ask opens the drawer or the feed and moves the panels beside it in one message.
    @pn.io.hold()
    def _on_ask_toggled(self, event):
        if not self._syncing and self.editor.ask != event.new:
            self.editor.ask = event.new

    @pn.io.hold()
    def _on_split_toggled(self, event):
        if not self._syncing and self.editor.split != event.new:
            self.editor.split = event.new

    def _show_assistant(self, show: bool):
        """Open or close the host's assistant, first leaving the Explore view, which keeps it closed."""
        editor = self.editor
        if show and editor.surface == "explore":
            editor.surface = "workspace"
        editor.ask = show

    def enter_edit(self):
        """Edit the output on screen: the report's blocks, or the dashboard."""
        editor = self.editor
        if editor.loading_view:
            # The browser sent the click before it got Edit disabled, so it
            # takes effect once the asset is ready, see `sync_loading`.
            self._edit_when_ready = True
            return
        if editor.surface == "explore":
            editor.surface = "workspace"
        self.request_mode("edit")

    def _edit(self):
        self.enter_edit()

    def _choose_view(self, view: str):
        """Show a view picked in the phone menu: Ask's feed, the report, the dashboard, or edit it."""
        if view == "edit":
            self._edit()
        elif view in _SURFACES:
            self.editor.surface = view
        else:
            self.editor.surface = "workspace"

    def _on_tab(self, event):
        if not self._syncing and event.new is not None:
            self._choose_tab(event.new)

    def _choose_tab(self, tab: str):
        """Show an edit tab, or a surface picked in the phone menu."""
        editor = self.editor
        if tab in _SURFACES:
            editor.surface = tab
            return
        if tab == "dashboard" and editor.is_report:
            editor.surface = "report"
            return
        with param.parameterized.batch_call_watchers(editor):
            editor.mode = tab
            editor.surface = "workspace"

    def request_mode(self, mode: str):
        """Switch to *mode* ("edit" or "view") through `on_mode`, or directly."""
        if self.on_mode is not None:
            self.on_mode(mode)
        elif mode == "edit":
            self.editor.editable = True
        elif self.editor.dirty:
            self._confirm_leave()
        else:
            self.editor.editable = False
        self.sync()

    def _confirm_leave(self):
        """Ask what to do with unsaved changes before returning to view mode."""
        keep = cancel_button("Keep editing")
        discard = pmui.Button(label="Leave without saving", color="error", variant="text")
        save = primary_button("Save and leave")
        answered = threading.Lock()

        def answer_with(handler):
            def answer(_event):
                if answered.acquire(blocking=False):
                    close_dialog()
                    handler()

            return answer

        def save_and_view():
            if self.editor._on_save_clicked():
                self.editor.editable = False

        def discard_and_view():
            self.discard()
            self.editor.editable = False

        keep.on_click(answer_with(lambda: None))
        discard.on_click(answer_with(discard_and_view))
        save.on_click(answer_with(save_and_view))
        open_dialog(
            "Save changes before leaving?",
            markdown_pane("Save your changes before returning to the dashboard?"),
            actions=dialog_actions(save, keep, extra=[discard]),
        )

    def _confirm_discard(self):
        confirm(
            "Discard unsaved changes?",
            "Your changes since the last save are lost and the saved dashboard is reloaded.",
            on_confirm=lambda _event: self.discard(),
            confirm_label="Discard changes",
            destructive=True,
        )

    def discard(self):
        """Throw away unsaved changes, reloading the saved dashboard."""
        editor = self.editor
        model = editor.dashboard
        if editor.store is not None and model is not None:
            # Never shows a newer stored version to someone no longer allowed to view it.
            model = editor._load_stored_dashboard() or model
        if model is None:
            editor.clear()
        else:
            editor.load_model(model)
        editor.dirty = False

    def download(self, extension: str = "json"):
        """Send the canvas to the browser as a dashboard file, JSON or YAML."""
        self.editor._download_format = extension
        button = self.download_button
        # Resending identical data would not change the property, so no download would start.
        button.data = None
        button._transfer()

    def open_import(self):
        """Ask for a dashboard file to replace the canvas with."""
        chooser = pmui.FileInput(
            label="Choose a file",
            accept=".json,.yaml,.yml",
            icon="upload_file",
            variant="outlined",
        )

        def _on_file(event):
            if not event.new:
                return
            close_dialog()
            content = event.new
            if isinstance(content, str):
                content = base64.b64decode(content.split(",", 1)[-1])
            self.editor._on_files_dropped(
                [{"name": chooser.filename or "dashboard.json", "content": content.decode()}]
            )

        chooser.param.watch(_on_file, "value")
        open_dialog(
            "Import a file",
            pn.Column(
                markdown_pane(
                    "Choose a downloaded dashboard file. You can also drop one onto the canvas."
                ),
                chooser,
                sizing_mode="stretch_width",
            ),
            width="small",
        )

    def __panel__(self):
        """Render the bar."""
        return self._bar


_DOWNLOAD = {"label": "Download as file", "icon": "download", "action": "download"}
_DOWNLOAD_YAML = {"label": "Download as YAML", "icon": "data_object", "action": "download_yaml"}
_IMPORT = {"label": "Import a file", "icon": "upload_file", "action": "import"}
_SETTINGS = {"label": "Settings", "icon": "tune", "action": "settings"}
_CREATE_REPORT = {
    "label": "Create report from this dashboard",
    "icon": "note_add",
    "action": "create_report",
}
_CREATE_DASHBOARD = {
    "label": "Create dashboard from this report",
    "icon": "dashboard_customize",
    "action": "create_dashboard",
}
_DUPLICATE_DASHBOARD = {
    "label": "Duplicate dashboard",
    "icon": "content_copy",
    "action": "duplicate",
}
_DUPLICATE_REPORT = {
    "label": "Duplicate report",
    "icon": "content_copy",
    "action": "duplicate",
}
_EMBEDDED_REPORT = {
    "label": "Report",
    "icon": "description",
    "action": "embedded_report",
}
_BACK_TO_DASHBOARD = {
    "label": "Back to dashboard",
    "icon": "dashboard",
    "action": "back_to_dashboard",
}
# The entries standing in for the top bar's actions on phones.
_PHONE_MODES = [
    ("explore", "Ask", "forum"),
    ("report", "Report", "description"),
    ("view", "Dashboard", "dashboard"),
    ("edit", "Edit", "edit"),
]
_PHONE_TABS = [
    ("explore", "Ask", "forum"),
    ("report", "Report", "description"),
    ("wiring", "Dataflow", "account_tree"),
    ("dashboard", "Layout", "dashboard"),
]
_PHONE_REFRESH = {"label": "Refresh now", "icon": "refresh", "action": "refresh"}
_PHONE_FULLSCREEN = {"label": "Full screen", "icon": "fullscreen", "action": "fullscreen"}
_PHONE_SHARE = {"label": "Share", "icon": "share", "action": "share"}
_PHONE_ABOUT = {"label": "About this dashboard", "icon": "info_outline", "action": "about"}
# Where the info popup opens on a phone, (top, left) in px: under the top bar,
# at the page's gutter. 64 is the app bar's height, so change it with the header.
_PHONE_INFO_AT = (64, 16)
_COMMENTS = {"label": "Comments", "icon": "chat_bubble_outline", "action": "comments"}
_PHONE_ASSISTANT = {"label": "Assistant", "icon": "smart_toy", "action": "assistant:open"}
_PHONE_CLOSE_ASSISTANT = {
    "label": "Close assistant",
    "icon": "smart_toy",
    "action": "assistant:close",
}
_PHONE_DISCARD = {"label": "Discard changes", "icon": "undo", "action": "discard"}
_PHONE_DONE = {"label": "Done editing", "icon": "visibility", "action": "done"}
_CLEAR = {
    "label": "Clear canvas",
    "icon": "delete_sweep",
    "action": "clear",
}


# The chip's style is the bar's button style; laid out as a flex row like the
# button, its dot and text sit on one line inside one rounded background.
_CHIP_CSS = ".MuiTypography-root { display: inline-flex; align-items: center; } p { margin: 0; }"


def fullscreen_toolbar(health_chip: pmui.Button) -> list:
    """Return the items shown over a dashboard in full screen: its health and an exit button.

    The chip follows the text and style of the bar's *health_chip*. The
    dashboard's title is not shown; it names the toolbar for screen readers.
    """
    chip = pmui.Typography(
        health_chip.param.label,
        variant="caption",
        # As far from the edge as from the top and bottom, so the pills nest.
        margin=(0, 4, 0, 2),
        align="center",
        sx=health_chip.param.sx,
        stylesheets=[_CHIP_CSS],
    )
    exit_button = pmui.IconButton(
        icon="fullscreen_exit",
        description="Exit full screen",
        size="small",
        margin=0,
        align="center",
        css_classes=[pmui.Fullscreen.EXIT_CLASS],
    )
    return [chip, exit_button]
