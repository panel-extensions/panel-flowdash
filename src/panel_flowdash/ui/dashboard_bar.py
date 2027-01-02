"""The bar above a dashboard: view actions in view mode, editing controls in edit mode."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.asset_store import DASHBOARD_KIND
from panel_flowdash.ui.chips import chip, chip_sx
from panel_flowdash.ui.compiled import sheet_params, stylesheet
from panel_flowdash.ui.dashboard_actions import DashboardActions, _tab, _view
from panel_flowdash.ui.health import DashboardHealth
from panel_flowdash.ui.health_popover import HealthPopover
from panel_flowdash.ui.lineage import lineage_pane, show as show_lineage
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.text import escape_markdown, text_typography
from panel_flowdash.ui.tokens import BAR_CONTAINER, BAR_CONTAINER_STYLE, BREAKPOINTS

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
#: for a host button beside them: ``icon_only_params(EDIT_COMPACT_BREAKPOINT)``
#: (or ``icon_only_below`` for just the rules, without the bar's tooltips).
EDIT_COMPACT_BREAKPOINT = BREAKPOINTS["xl"]

# Material UI's sm breakpoint. On narrower screens, phones, the top bar only
# has room for the title, the health chip or save state, Save, the toolbar
# extras and the overflow menu, so the other actions move into that menu.
PHONE_BREAKPOINT = BREAKPOINTS["sm"]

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


def _css_string(text: str) -> str:
    """Quote *text* as a CSS string that cannot end the declaration or the style element."""
    escaped = "".join(f"\\{ord(c):x} " if c in '\\"<>\n\r\f' or ord(c) < 0x20 else c for c in text)
    return f'"{escaped}"'


def icon_only_below(width: int, disabled_tooltip: str | None = None) -> str:
    """Return a stylesheet showing only the icons of a button or toggle group below *width*.

    *width* is the top bar's, the ``fd-bar`` container's: the app's header, or
    the dashboard bar's own row. A host header that shows such a control must
    declare the container, e.g. with ``styles=dict(BAR_CONTAINER_STYLE)`` (see
    :mod:`panel_flowdash.ui`); without it the control never drops its label.
    The options of a toggle group show their
    names as tooltips; a button that is disabled, where its own tooltip
    cannot show, shows *disabled_tooltip*. The tooltips are drawn by the bar's
    tooltip sheet, which :func:`icon_only_params` attaches with these rules.
    """
    disabled = (
        f'.MuiButton-root.Mui-disabled {{ --fd-tip: {_css_string(disabled_tooltip)}; --fd-arrow: ""; }}'
        if disabled_tooltip
        else ""
    )
    return f"""
@container {BAR_CONTAINER} (max-width: {width - 0.05}px) {{
  .MuiButton-root, .MuiToggleButton-root {{ font-size: 0 !important; min-width: 0 !important; }}
  .MuiButton-startIcon {{ margin: 0 !important; }}
  .MuiButton-root .material-icons, .MuiToggleButton-root .material-icons {{
    font-size: 1.25rem !important;
    height: {LABEL_LINE_HEIGHT} !important;
    line-height: {LABEL_LINE_HEIGHT} !important;
  }}
  .MuiToggleButton-root {{ --fd-tip: attr(aria-label); --fd-arrow: ""; }}
  {disabled}
}}
"""


ICON_ONLY_WHEN_COMPACT = icon_only_below(COMPACT_BREAKPOINT)


def icon_only_params(
    width: int, disabled_tooltip: str | None = None, *, css_classes=(), stylesheets=()
) -> dict[str, list[str]]:
    """Return the ``css_classes`` and ``stylesheets`` of a host control shown as its icon below *width*.

    They add :func:`icon_only_below`'s rules and the bar's tooltip sheet, the
    one FlowDash's own bar controls share, to *css_classes* and *stylesheets*.
    Create the control in the session that shows it, as the sheet is resolved
    for that session.
    """
    rules = icon_only_below(width, disabled_tooltip)
    return sheet_params("bar-tooltips", css_classes=css_classes, stylesheets=[*stylesheets, rules])


# Below this window width Settings leaves the edit actions for the overflow
# menu, so the title keeps its room. The menu's entries follow Page.breakpoint,
# so these rules do too.
SETTINGS_MENU_BREAKPOINT = BREAKPOINTS["md"]

# Below this window width Full screen and Comments leave the view actions for
# the overflow menu, so the title and its info button keep their room.
VIEW_MENU_BREAKPOINT = BREAKPOINTS["md"]

# Icon buttons are as tall as the text buttons beside them.
_ICON_BUTTON_SX = {"p": f"calc(({LABEL_LINE_HEIGHT} + 12px - 20px) / 2)"}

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

_BAR_QUERY = f"@container {BAR_CONTAINER} "


def _follow_window(style, window: bool):
    """Make the sx container queries follow the window when the bar has its own row."""
    if not window:
        return style
    return {
        key.replace(_BAR_QUERY, "@media "): _follow_window(value, window)
        if isinstance(value, dict)
        else value
        for key, value in style.items()
    }


# How edit mode shows the dashboard: its dataflow or its layout.
_EDIT_TABS = {
    ":material/account_tree: Dataflow": "wiring",
    ":material/grid_view: Layout": "dashboard",
}


def _parked_class(obj) -> str:
    return f"fd-parkable-{id(obj):x}"


class DashboardBar(DashboardActions, Viewer):
    """One row of dashboard controls, with a view and an edit section.

    In view mode it shows the dashboard title, an info button opening the
    description, the health chip (whose popover holds the pipeline and any
    issues), a chip linking to the report or dashboard made from it (or that it
    was made from), and the view actions: Ask, Edit,
    Refresh (its tooltip says when the dashboard was last refreshed) with the
    auto-refresh period, both only when the dashboard's ``refresh_enabled``
    setting is on, the editor's ``toolbar_extra`` items, Full screen and
    an overflow menu (Create report or dashboard from this one, Related,
    Download, Settings). In edit mode it shows the title with
    the save state, the Dataflow/Layout/Split
    tabs (Dataflow/Layout for the report), Ask when the host has an assistant,
    and the edit actions: Settings, an overflow menu (Refresh now, Download,
    Import file, Clear canvas), Discard, Save and Done.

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
        is set. A host that provides a Share button should hide it on phones.""",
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
        # Inside `hold`, how deep, and whether a sync was asked for.
        self._hold_depth = 0
        self._sync_held = False
        # Set by a host FlowDashApp that drives `breakpoint` from `Page.breakpoint`.
        self._page_managed = False

        self.title = pn.ui.Typography(
            variant="subtitle1",
            margin=0,
            sx={
                "whiteSpace": "nowrap",
                "overflow": "hidden",
                "textOverflow": "ellipsis",
                "fontWeight": 500,
            },
        )
        actions = stylesheet("bar-actions")

        self.save_state = pn.ui.Typography(
            variant="caption",
            sx=_SAVE_STATE_SX,
            margin=0,
            css_classes=["fd-save-state"],
            stylesheets=[actions],
        )
        self.info_button = pn.ui.IconButton(
            icon="info_outline",
            size="small",
            margin=0,
            color="default",
            description="About this dashboard",
            css_classes=["fd-description", "fd-hide-phone"],
            sx={"color": "text.secondary"},
            # On a phone the overflow menu opens the popup, so the title keeps its room.
            stylesheets=[actions],
        )
        self.info_button.on_click(self._on_info_click)
        self._about = pn.ui.Typography(
            variant="body2", margin=0, sx={"color": "text.secondary", "whiteSpace": "pre-wrap"}
        )
        self._lineage = lineage_pane(margin=(8, 0, 0, 0))
        # Filled the first time it opens, so a closed popup renders no content.
        self.info_popup = pn.ui.Popup(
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
        self.description = pn.ui.Typography(
            variant="body2",
            margin=0,
            sx={"color": "text.secondary"},
            styles={"flex-basis": "100%"},
        )
        self.refresh_label = pn.ui.Typography(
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
            css_classes=["fd-sibling-chip", "fd-in-menu"],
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
            stylesheets=[actions],
        )

        # Keep the two refresh controls together, with space on either side.
        self.refresh_button = pn.ui.Button(
            label="Refresh",
            icon="refresh",
            variant="text",
            size="small",
            margin=(0, 0, 0, 12),
            description="Refresh now",
            css_classes=["fd-passive", "fd-view-action", "fd-hide-phone"],
            stylesheets=[actions],
        )
        self.refresh_period = pn.ui.MenuButton(
            label="Off",
            icon="schedule",
            variant="text",
            size="small",
            description="Update automatically: Off",
            margin=(0, 12, 0, 0),
            css_classes=["fd-passive", "fd-hide-phone", "fd-auto-refresh"],
            stylesheets=list(dict.fromkeys([actions, *menu_stylesheets()])),
        )
        # The browser handles the click, as full screen needs the user's gesture.
        self.fullscreen_button = pn.ui.IconButton(
            icon="fullscreen",
            description="Full screen",
            size="small",
            margin=(0, 4, 0, 12),
            align="center",
            css_classes=[
                pn.ui.Fullscreen.TOGGLE_CLASS,
                "fd-passive",
                "fd-in-menu",
                "fd-view-utility",
            ],
            stylesheets=[actions],
        )
        self._syncing = False
        self.ask_button = pn.ui.Toggle(
            label="Ask",
            icon="forum",
            icon_size="18px",
            value=editor.ask,
            margin=(0, 4),
            description="Ask about this dashboard",
            sx=_ASK_SX,
            **sheet_params(
                "bar-actions",
                "bar-tooltips",
                css_classes=["fd-ask-toggle", "fd-passive", "fd-hide-phone", "fd-view-action"],
            ),
        )
        self.edit_button = pn.ui.Button(
            label="Edit",
            icon="edit",
            variant="text",
            size="small",
            margin=(0, 4),
            description="Edit",
            css_classes=["fd-edit-button", "fd-passive", "fd-view-action", "fd-hide-phone"],
            stylesheets=[actions],
        )

        self.mode_tabs = pn.ui.RadioButtonGroup(
            options=_EDIT_TABS,
            value=self._active_tab(),
            size="small",
            margin=(0, 4, 0, 4),
            sx=_TOGGLE_SX,
            **sheet_params(
                "bar-actions", "bar-tooltips", css_classes=["fd-edit-action", "fd-hide-phone"]
            ),
        )
        # No edit tab is active on Explore; keep value=None from coercing to "wiring" on render.
        self.mode_tabs._allows_none = True
        split_disabled = not editor._can_split
        self.split_button = pn.ui.Toggle(
            label="",
            icon="vertical_split",
            icon_size="18px",
            value=editor.split and not split_disabled,
            disabled=split_disabled,
            margin=(0, 12, 0, 0),
            description="Show the dataflow beside",
            aria_label="Show the dataflow beside",
            sx=_SPLIT_SX,
            css_classes=["fd-split-toggle", "fd-passive", "fd-hide-phone"],
            stylesheets=[actions],
        )
        editor.param.watch(self._sync_switchers, ["surface", "mode", "split", "read_only", "ask"])
        editor.param.watch(lambda *_events: self.sync(), ["assistant", "read_only"])
        # The overflow menu offers the views the switchers have no room for and,
        # on a phone in edit mode, opens or closes the assistant.
        editor.param.watch(lambda *_events: self.sync(), ["surface", "ask"])
        # An icon, so the edit actions keep to one row beside the switches and tabs.
        self.settings_button = pn.ui.IconButton(
            icon="tune",
            size="small",
            margin=(0, 4),
            color="primary",
            description="Settings",
            sx=_ICON_BUTTON_SX,
            css_classes=["fd-passive", "fd-in-menu"],
            stylesheets=[actions],
        )
        # Discard and Save are quiet icons and Done a text action, so the edit actions stay compact.
        self.discard_button = pn.ui.Button(
            label="Discard",
            icon="undo",
            variant="text",
            color="default",
            size="small",
            margin=(0, 2),
            description="Discard",
            sx={"color": "text.secondary"},
            **sheet_params(
                "bar-actions",
                "bar-tooltips",
                css_classes=["fd-passive", "fd-discard", "fd-hide-phone"],
            ),
        )
        self.save_button = pn.ui.Button(
            label="Save",
            icon="save",
            variant="text",
            size="small",
            margin=(0, 2),
            description="Save",
            **sheet_params(
                "bar-actions", "bar-tooltips", "phone-touch", css_classes=["fd-passive", "fd-save"]
            ),
        )
        self.done_button = pn.ui.Button(
            label="Done",
            icon="check",
            variant="text",
            size="small",
            margin=(0, 4, 0, 2),
            description="Done",
            sx={"fontWeight": 600},
            css_classes=["fd-passive", "fd-done", "fd-hide-phone"],
            stylesheets=[actions],
        )

        self.overflow = pn.ui.MenuButton(
            icon="more_vert",
            label="",
            variant="text",
            size="small",
            color="default",
            description="More actions",
            margin=(0, 4),
            sx=_OVERFLOW_SX,
            css_classes=["fd-more-actions"],
            stylesheets=menu_stylesheets(),
        )
        self._divider = pn.ui.Divider(
            orientation="vertical",
            height=24,
            margin=(0, 8),
            align="center",
            css_classes=["fd-hide-phone"],
            stylesheets=[actions],
        )
        # The menu cannot start a browser download itself, so a hidden button
        # receives the file and saves it as soon as its data arrives.
        self.download_button = pn.ui.FileDownload(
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
        self._bar_queries = (
            self.save_state,
            self.health_chip,
            self.refresh_button,
            self.ask_button,
            self.edit_button,
            self.mode_tabs,
            self.done_button,
        )
        # Items only one mode shows. Leaving that mode keeps them mounted but
        # hidden, so switching back only shows them again instead of
        # building their components anew.
        health = self.health_popover.__panel__()
        self._mode_lead = (self.description, self.info, health, self.refresh_label)
        self._lead_order = [
            self.title,
            self.save_state,
            self.description,
            self.info,
            health,
            self.sibling_chip,
            self.refresh_label,
        ]
        # In the order both modes show them; the host's extra actions go after Settings.
        self._mode_actions = (
            self.mode_tabs,
            self.split_button,
            self.ask_button,
            self.edit_button,
            self.refresh_button,
            self.refresh_period,
            self.settings_button,
            self.fullscreen_button,
            self.overflow,
            self._divider,
            self.discard_button,
            self.save_button,
            self.done_button,
        )
        for obj in (*self._mode_lead, *self._mode_actions):
            obj.css_classes = [*obj.css_classes, _parked_class(obj)]
        # Per box, the items kept hidden and the stylesheet hiding them.
        self._parked: dict[int, tuple[list, str | None]] = {}
        self.param.watch(lambda *_events: self.sync(), ["layout", "placement"])
        # Sharing is only an entry of a phone's overflow menu.
        self.param.watch(lambda _event: self._sync_overflow(), "on_share")
        # In a host header the lead and actions hide with the bar, e.g. in full screen.
        self.param.watch(lambda _event: self._sync_lead(), "visible")
        # The overflow menu offers Comments while the host does.
        editor.param.watch(lambda _event: self.sync(), "on_comments")
        editor.param.watch(lambda _event: self._sync_overflow(), "asset_kinds")
        self._init_actions()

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
        if not self.info_popup.objects:
            self.info_popup.objects = [
                pn.ui.Column(self._about, self._lineage, margin=0, sizing_mode="stretch_width")
            ]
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
        if editor._offers_refresh():
            actions += [self.refresh_button, self.refresh_period]
        actions += [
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
                and not (editor.assistant and tab == "explore")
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
        refresh = [_REFRESH] if editor._offers_refresh() else []
        return [*items, *refresh, *self._comments_items(), _PHONE_FULLSCREEN, *about]

    def _comments_items(self) -> list[dict]:
        """Return the Comments entry when the host offers comments on the open asset."""
        return [_COMMENTS] if self.editor.on_comments is not None else []

    def _can_copy(self, asset) -> bool:
        return asset is not None and (self.may_copy is None or bool(self.may_copy(asset)))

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
        elif not editor.read_only:
            # Edit mode's only refresh, as viewers' Refresh button may be turned off.
            rest = [_REFRESH, None, _DOWNLOAD, _DOWNLOAD_YAML, _IMPORT]
            if (
                dashboard is not None
                and editor._auto_edit_view
                and not self.is_phone
                and dashboard.asset_id in editor._split_view.preferences.edit_views
            ):
                rest.append(
                    {"label": "Reset edit view", "icon": "restart_alt", "action": "reset_view"}
                )
            if editor._tile_items:
                rest += [None, _CLEAR]

        # pn.ui.MenuButton renders dividers (None) only and has no non-interactive
        # section headers, so related links are separated by a divider here while
        # the breadcrumb menu groups them under "Related".
        sections = [section for section in (top, related, rest) if section]
        items: list[dict] = []
        for idx, section in enumerate(sections):
            if idx:
                items.append(None)
            items.extend(section)
        return items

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
        window = not self.in_header
        for widget in self._bar_queries:
            classes = [c for c in widget.css_classes if c != "fd-window"]
            if widget is self.ask_button:
                classes = [c for c in classes if c not in ("fd-edit-action", "fd-view-action")]
                classes.append("fd-edit-action" if editing else "fd-view-action")
            if window:
                classes.append("fd-window")
            if widget.css_classes != classes:
                widget.css_classes = classes
        for widget, sx in (
            (self.ask_button, _EDIT_ASK_SX if editing else _ASK_SX),
            (self.mode_tabs, _TOGGLE_SX),
        ):
            sx = _follow_window(sx, window)
            if widget.sx != sx:
                widget.sx = sx

    @contextmanager
    def hold(self):
        """Sync the bar once as the block ends, if anything inside asked for a sync."""
        self._hold_depth += 1
        try:
            yield
        finally:
            self._hold_depth -= 1
            if not self._hold_depth and self._sync_held:
                self._sync_held = False
                self.sync()

    @pn.io.hold()
    def sync(self):
        """Reflect the editor's mode, dashboard and save state in the bar."""
        if self._hold_depth:
            self._sync_held = True
            return
        editor = self.editor
        if editor._loading_toolbar:
            return
        editing = editor.editable
        # While an asset loads in view mode, the one it shows loading.
        dashboard = editor.shown_asset
        self._sync_queries(editing)
        self.title.object = (
            escape_markdown(dashboard.title) if dashboard is not None else "Untitled dashboard"
        )
        state, dirty = self._save_state_text()
        self.save_state.param.update(
            object=escape_markdown(state),
            sx={**_SAVE_STATE_SX, **(_DIRTY_DOT_SX if dirty else {})},
        )
        self._update_view_meta()
        self._sync_sibling_chip()
        self.health_popover.sync()
        if editing and self.info_popup.open:
            # Its button is hidden in edit mode, so it could not be closed.
            self.info_popup.open = False
        self._sync_lead()
        # The hidden download button rides along with the actions, which are always
        # rendered; a viewer, who may not download, gets none.
        actions = [*(self._edit_actions() if editing else self._view_actions())]
        if not editor.read_only:
            actions.append(self.download_button)
        extras_at = self._mode_actions.index(self.settings_button) + 1
        order = [
            *self._mode_actions[:extras_at],
            *editor.toolbar_extra,
            *self._mode_actions[extras_at:],
            self.download_button,
        ]
        self._place(self._actions, actions, self._mode_actions, order)
        self._sync_overflow()
        self.edit_button.disabled = editor.loading_view
        self.sync_save_button()
        self.discard_button.disabled = not editor.dirty
        self.settings_button.disabled = editor.read_only
        self._sync_switchers()

    def _sync_overflow(self):
        items = self._overflow_items()
        sheets = menu_stylesheets(danger_last=bool(items) and items[-1] is _CLEAR)
        classes = [c for c in self.overflow.css_classes if c != "fd-view-utility"]
        if not self.editor.editable:
            # The bar-actions rules may arrive through the shared shell bundle
            # in edit mode too, so the view-mode look is keyed on the class.
            classes.append("fd-view-utility")
            actions = stylesheet("bar-actions")
            if actions not in sheets:
                sheets.append(actions)
        self.overflow.param.update(items=items, stylesheets=sheets, css_classes=classes)

    def _active_tab(self) -> str | None:
        """Return the active edit tab: Layout for a report surface, else editor.mode."""
        editor = self.editor
        if editor.surface == "report":
            return "dashboard"
        return editor.mode if editor.surface == "canvas" else None

    def _sync_switchers(self, *_events):
        """Show the open tab in the tabs and whether Ask is open."""
        editor = self.editor
        tab = self._active_tab()
        # Showing the editor's state is not a choice of the person's.
        self._syncing = True
        try:
            # The tabs and Split show in edit mode only; entering it syncs them.
            if editor.editable:
                if self.mode_tabs.value != tab:
                    self.mode_tabs.value = tab
                disabled = not editor._can_split
                split_value = editor.split and not disabled
                if (
                    self.split_button.value != split_value
                    or self.split_button.disabled != disabled
                ):
                    self.split_button.param.update(value=split_value, disabled=disabled)
            kind = "report" if editor.is_report else "dashboard"
            self.ask_button.description = f"Ask about this {kind}"
            if self.ask_button.value != editor.ask:
                self.ask_button.value = editor.ask
        finally:
            self._syncing = False

    def _sync_lead(self):
        if self.editor._loading_toolbar:
            return
        row = not self.in_header
        editing = self.editor.editable
        full = self.layout == "full"
        sub = self._edit_status() if editing else self._view_meta()
        self.title.variant = "h5" if full and not editing else "subtitle1"
        if full:
            # The title over a wrapping meta line, the way a page heading reads.
            self._place(self._meta, sub, self._mode_lead, self._lead_order)
            self._place(self._lead, [], (), self._lead_order)
            head = self._title_block
        else:
            lead, head = ([self.title, *sub] if row else sub), self._lead
            self._place(self._lead, lead, self._mode_lead, self._lead_order)
            self._place(self._meta, [], (), self._lead_order)
        # In header placement the host renders the lead and actions, and a
        # model must not be rendered in two places. Hidden there, the actions
        # still carry the download button.
        parts = [head, self._actions] if row else []
        if list(self._bar) != parts:
            self._bar[:] = parts
        shown = row or self.visible
        self._lead.visible = shown
        self._actions.visible = shown

    def _place(self, box, shown: list, parkable: tuple, order: list):
        """Show *shown* in *box*, keeping the *parkable* items it already shows rendered but hidden.

        The items keep the place *order* gives them, which every mode's list
        follows, so switching modes only changes which are hidden. Only items
        already rendered are kept, so a session that never enters a mode never
        builds its items. One stylesheet on *box* hides them, as toggling each
        item's visibility would lay the bar out again once per item in the browser.
        """
        kept = [
            obj
            for obj in box
            if obj._models and any(obj is p for p in parkable) and not any(obj is s for s in shown)
        ]

        def rank(obj):
            return next((i for i, o in enumerate(order) if o is obj), len(order))

        objects = sorted([*shown, *kept], key=rank)
        if list(box) != objects:
            box[:] = objects
        _, old_sheet = self._parked.get(id(box), ([], None))
        hidden = ", ".join(f".{_parked_class(obj)}" for obj in kept)
        sheet = hidden + " { display: none !important; }" if hidden else None
        self._parked[id(box)] = (kept, sheet)
        if sheet != old_sheet:
            others = [s for s in box.stylesheets if s != old_sheet]
            box.stylesheets = [*others, sheet] if sheet else others

    def shown(self, box) -> list:
        """Return the items of *box* the current mode shows, without those kept hidden for the other mode."""
        kept, _ = self._parked.get(id(box), ([], None))
        return [obj for obj in box if not any(obj is k for k in kept)]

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
_REFRESH = {"label": "Refresh now", "icon": "refresh", "action": "refresh"}
_PHONE_FULLSCREEN = {"label": "Full screen", "icon": "fullscreen", "action": "fullscreen"}
_PHONE_SHARE = {"label": "Share", "icon": "share", "action": "share"}
_PHONE_ABOUT = {"label": "About this dashboard", "icon": "info_outline", "action": "about"}
# Where the info popup opens on a phone, (top, left) in px: under the top bar,
# at the page's gutter. 64 is the app bar's height, so change it with the header.
_PHONE_INFO_AT = (64, 16)
_COMMENTS = {"label": "Comments", "icon": "chat_bubble_outline", "action": "comments"}
_PHONE_ASSISTANT = {"label": "Ask", "icon": "forum", "action": "assistant:open"}
_PHONE_CLOSE_ASSISTANT = {
    "label": "Close Ask",
    "icon": "forum",
    "action": "assistant:close",
}
_PHONE_DISCARD = {"label": "Discard changes", "icon": "undo", "action": "discard"}
_PHONE_DONE = {"label": "Done editing", "icon": "visibility", "action": "done"}
_CLEAR = {
    "label": "Clear canvas",
    "icon": "delete_sweep",
    "action": "clear",
}


def fullscreen_toolbar(health_chip: pn.ui.Button) -> list:
    """Return the items shown over a dashboard in full screen: its health and an exit button.

    The chip follows the text and style of the bar's *health_chip*. The
    dashboard's title is not shown; it names the toolbar for screen readers.
    """
    chip = text_typography(
        health_chip.param.label,
        variant="caption",
        # As far from the edge as from the top and bottom, so the pills nest.
        margin=(0, 4, 0, 2),
        align="center",
        sx=health_chip.param.sx,
        css_classes=["fd-fullscreen-chip"],
        stylesheets=[stylesheet("bar-actions")],
    )
    exit_button = pn.ui.IconButton(
        icon="fullscreen_exit",
        description="Exit full screen",
        size="small",
        margin=0,
        align="center",
        css_classes=[pn.ui.Fullscreen.EXIT_CLASS],
    )
    return [chip, exit_button]
