"""The top bar's breadcrumb, built on ``panel_material_ui.NestedBreadcrumbs``.

The shell computes the trail from FlowDash's route table and any section's
``crumbs()`` hook, each segment with its link and its siblings. This module
turns that trail into a ``NestedBreadcrumbs`` item tree (starting at the first
segment, the asset kind or top-level destination) and routes clicks back
through the app's server-side router.
"""

from __future__ import annotations

import typing as t
from collections.abc import Callable
from functools import partial

import panel as pn
import panel_material_ui as pmui
import param

from panel_flowdash.ui.menus import menu_stylesheets

from .tokens import BREAKPOINTS

# Menus longer than this open with a search field, matching NestedBreadcrumbs.
_SEARCH_ABOVE = 8

# Middle segments shorten to this many characters on the collapse ladder's first step.
_SHORT_CHARS = 8

# How long a trail the browser changed waits for the click that changed it, in ms.
_RECONCILE_AFTER_MS = 300

# On dashboard routes the dashboard lead sits right beside the trail, so the
# breadcrumb shrinks without growing past its text; on other routes it fills
# the free room so NestedBreadcrumbs' ResizeObserver sees siblings shrinking
# back and steps the collapse ladder back up.
_SHRINK = ":host { flex: 0 1 auto !important; min-width: 0 !important; }"
_STRETCH = ":host { flex: 1 1 0 !important; min-width: 0 !important; }"

_BREADCRUMB_SX: dict[str, t.Any] = {
    "fontSize": "var(--fd-text-lg, 0.875rem)",
    "lineHeight": 1.2,
    # 2 px of top padding moves the centred trail down 1 px, onto the app name's
    # baseline (see shell.HEADER_SX).
    "paddingTop": "2px",
    "& .MuiBreadcrumbs-ol": {"alignItems": "center"},
    "& .MuiBreadcrumbs-separator": {"color": "text.secondary", "mx": 0},
    "& .nb-segment": {
        "color": "text.secondary",
        "fontSize": "inherit",
        "px": 0.25,
        "py": 0.5,
        "borderRadius": 1,
        "textDecoration": "none",
        "&:hover": {
            "backgroundColor": "action.hover",
            "color": "text.primary",
            "textDecoration": "none",
        },
    },
    '& .nb-segment[aria-current="page"]': {
        "color": "text.primary",
        "fontWeight": 500,
    },
    "& .MuiIconButton-root": {"p": "2px", "ml": 0},
    # Keep icons in sibling menus (rendered in a popover outside the nav) while
    # keeping the top bar's segments compact.
    "& .nb-segment .MuiIcon-root": {"display": "none"},
    # In compact mode (phones and edit mode), show the back arrow right beside
    # the current segment (keeping aria-label="Up to <parent>" and its tooltip)
    # so the current title keeps its room on 390 px screens.
    '&[data-compact="true"] .nb-up .nb-label': {"display": "none !important"},
    '&[data-compact="true"] .MuiBreadcrumbs-li:first-of-type': {"minWidth": "auto"},
    '&[data-compact="true"] .MuiBreadcrumbs-separator': {"display": "none"},
    "& .nb-up .nb-segment": {"px": 0.25},
}


def build_items(
    root: dict[str, t.Any] | None, segments: t.Sequence[dict[str, t.Any]]
) -> tuple[list[dict[str, t.Any]], tuple[int, ...] | None]:
    """Build ``NestedBreadcrumbs`` ``(items, active)`` from *segments* (and optional *root*).

    When *root* is None or empty, *segments[0]* is placed at depth 0 so the
    trail starts at the asset kind or top-level destination and compact mode's
    back arrow goes up to the parent segment (e.g. Dashboards). If an app sets
    *root*, it is still prepended at depth 0 for backwards compatibility.
    Ancestors without a route carry ``fallback_path`` pointing to the nearest
    navigable ancestor so clicking them (or the back arrow on a phone) still
    moves up rather than doing nothing.
    """
    if not segments:
        return [], None

    root_path = (root.get("path") or "/") if root else "/"
    fallbacks: list[str] = []
    last_navigable = root_path
    for seg in segments:
        fallbacks.append(last_navigable)
        if seg.get("path"):
            last_navigable = seg["path"]

    child_items: list[dict[str, t.Any]] | None = None
    active_tail: list[int] = []

    for i in range(len(segments) - 1, -1, -1):
        seg = segments[i]
        is_ancestor = i < len(segments) - 1
        menu = seg.get("menu")
        rows = menu.get("items") if isinstance(menu, dict) else None

        if rows:
            level_items: list[dict[str, t.Any]] = []
            selected_idx: int | None = None
            for idx, row in enumerate(rows):
                entry: dict[str, t.Any] = {
                    "label": row["label"],
                    "path": row.get("path"),
                }
                if row.get("href"):
                    entry["href"] = row["href"]
                if row.get("icon"):
                    entry["icon"] = row["icon"]
                if row.get("meta"):
                    entry["secondary"] = row["meta"]
                if row.get("group"):
                    entry["group"] = row["group"]
                if row.get("current") and selected_idx is None:
                    selected_idx = idx
                    # Keep the live segment label (e.g. an unsaved title edit)
                    # rather than a stale saved title from the store listing.
                    entry["label"] = seg["label"]
                    if is_ancestor and not entry.get("path"):
                        entry["fallback_path"] = fallbacks[i]
                level_items.append(entry)

            if selected_idx is None:
                # Keep the segment's own label visible even if a custom hook or
                # section omitted the current route from its sibling list.
                own: dict[str, t.Any] = {"label": seg["label"]}
                if seg.get("path"):
                    own["path"] = seg["path"]
                elif is_ancestor:
                    own["fallback_path"] = fallbacks[i]
                if seg.get("href"):
                    own["href"] = seg["href"]
                if seg.get("icon"):
                    own["icon"] = seg["icon"]
                level_items.insert(0, own)
                selected_idx = 0

            if child_items:
                level_items[selected_idx]["items"] = child_items
            child_items = level_items
            active_tail.append(selected_idx)
        else:
            node: dict[str, t.Any] = {"label": seg["label"]}
            if seg.get("path"):
                node["path"] = seg["path"]
            elif is_ancestor:
                node["fallback_path"] = fallbacks[i]
            if seg.get("href"):
                node["href"] = seg["href"]
            if seg.get("icon"):
                node["icon"] = seg["icon"]
            if child_items:
                node["items"] = child_items
            child_items = [node]
            active_tail.append(0)

    if root:
        root_node: dict[str, t.Any] = {
            "label": root.get("label") or "Home",
            "path": root_path,
        }
        if root.get("href"):
            root_node["href"] = root["href"]
        if child_items:
            root_node["items"] = child_items
        return [root_node], (0, *reversed(active_tail))

    return child_items or [], tuple(reversed(active_tail))


class Breadcrumb(pn.viewable.Viewer):
    """The top bar's breadcrumb trail, backed by ``pmui.NestedBreadcrumbs``.

    Each segment is a dict with ``label``, ``path`` (the route its label opens,
    or None), ``href`` (the same route as a link, for a new tab), ``icon`` and
    ``menu``: None, or ``{"items"}`` where each item is
    ``{"label", "path", "href", "icon", "meta", "group", "current"}``.
    """

    segments = param.List(
        default=[],
        doc="The trail starting at the top-level destination, the current page last.",
    )

    root = param.Dict(
        default=None,
        allow_None=True,
        doc=(
            "Deprecated optional root prepended at depth 0. Left None by default "
            "so the trail starts at the first segment; still honoured when set."
        ),
    )

    compact = param.Boolean(
        default=False,
        doc="Whether the trail takes its compact form at any width, e.g. in edit mode.",
    )

    narrow_width = param.Integer(
        default=BREAKPOINTS["sm"],
        doc="The width (px) below which the trail takes its compact form.",
    )

    stretch = param.Boolean(
        default=False,
        doc="Whether the host stretches to fill free bar width so ResizeObserver tracks sibling shrinks.",
    )

    visible = param.Boolean(default=True, doc="Whether the breadcrumb is shown.")

    def __init__(self, **params):
        super().__init__(**params)
        self._navigate_callbacks: list[Callable[[str], t.Any]] = []
        self._expected_active: tuple[int, ...] | None = None
        self._syncing_widget = False
        # Bumped by every selection, click and route sync, so that a reconcile
        # scheduled before a newer one of them cannot put an old trail back.
        self._reconcile_epoch = 0
        self._widget = pmui.NestedBreadcrumbs(
            items=[],
            active=None,
            auto_descend=False,
            color="default",
            compact=self.compact,
            compact_below=self.narrow_width,
            current_opens_menu=True,
            intercept_links=True,
            max_label_chars=_SHORT_CHARS,
            menu_search_threshold=_SEARCH_ABOVE,
            overflow="collapse",
            margin=0,
            min_width=0,
            align="center",
            sx=_BREADCRUMB_SX,
            stylesheets=[_STRETCH if self.stretch else _SHRINK, *menu_stylesheets()],
            visible=False,
        )
        self._widget.on_click(self._on_click)
        self._widget.param.watch(self._on_widget_state, ["active", "path"])
        self.param.watch(self._sync_tree, ["segments", "root"])
        self.param.watch(self._sync_options, ["compact", "narrow_width", "visible", "stretch"])
        self._sync_tree()
        self._sync_options()

    def __panel__(self):
        """Return the underlying ``NestedBreadcrumbs`` widget."""
        return self._widget

    @property
    def widget(self) -> pmui.NestedBreadcrumbs:
        """The underlying ``pmui.NestedBreadcrumbs`` widget."""
        return self._widget

    @property
    def items(self) -> list[dict[str, t.Any]]:
        """The nested item tree passed to ``NestedBreadcrumbs``."""
        return self._widget.items

    @property
    def active(self) -> tuple[int, ...] | None:
        """The active index path in ``NestedBreadcrumbs``."""
        return self._widget.active

    def on_navigate(self, callback: Callable[[str], t.Any]):
        """Call ``callback(path)`` when the person follows a segment or a menu row."""
        self._navigate_callbacks.append(callback)

    def _sync_tree(self, *_events):
        items, active = build_items(self.root, self.segments)
        self._expected_active = active
        self._reconcile_epoch += 1
        visible = self.visible and bool(items)
        self._syncing_widget = True
        try:
            with pn.io.hold():
                self._widget.param.update(items=items, active=active, path=active, visible=visible)
        finally:
            self._syncing_widget = False

    def _sync_options(self, *_events):
        sheet = [_STRETCH if self.stretch else _SHRINK, *menu_stylesheets()]
        visible = self.visible and bool(self._widget.items)
        with pn.io.hold():
            updates: dict[str, t.Any] = {
                "compact": self.compact,
                "compact_below": self.narrow_width,
                "visible": visible,
            }
            if list(self._widget.stylesheets) != sheet:
                updates["stylesheets"] = sheet
            self._widget.param.update(**updates)

    def _on_click(self, item: t.Any):
        if isinstance(item, dict):
            path = item.get("path") or item.get("fallback_path")
            if isinstance(path, str) and path:
                for callback in list(self._navigate_callbacks):
                    callback(path)
        self._schedule_reconcile()

    def _on_widget_state(self, *_events):
        if self._syncing_widget:
            return
        # The click that changed them follows in a message of its own and may
        # navigate there, which sets the trail the widget already shows.
        # Putting back the old trail first would show it for a moment.
        self._schedule_reconcile(_RECONCILE_AFTER_MS)

    def _reconcile(self, epoch: int | None = None):
        if epoch is not None and epoch != self._reconcile_epoch:
            return
        expected = self._expected_active
        if self._widget.active != expected or self._widget.path != expected:
            self._syncing_widget = True
            try:
                self._widget.param.update(active=expected, path=expected)
            finally:
                self._syncing_widget = False

    def _schedule_reconcile(self, delay_ms: int = 0):
        # NestedBreadcrumbs updates active client-side before sending the click
        # and assigns widget.path after on_click returns, so reconcile once the
        # click finishes (holding back navigation on unsaved edits or clicking
        # a pathless segment must leave the real trail intact).
        self._reconcile_epoch += 1
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            self._reconcile()
        elif delay_ms:
            doc.add_timeout_callback(partial(self._reconcile, self._reconcile_epoch), delay_ms)
        else:
            doc.add_next_tick_callback(partial(self._reconcile, self._reconcile_epoch))
