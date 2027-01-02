"""Lazy optional view wrappers for decoupled Panel extensions.

Standalone Panel extensions (such as ``panel-perspective``,
``panel-graphic-walker``, ``panel-vizzu`` and ``panel-vtk``) stay completely
decoupled from ``panel-flowdash``. Optional curated node wrappers live here and
activate lazily only when the underlying package is importable in the
environment.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
import typing as t
from collections.abc import Callable
from dataclasses import dataclass

if t.TYPE_CHECKING:
    from panel.viewable import Viewer


@dataclass(frozen=True)
class OptionalViewSpec:
    """Declaration of an optional extension view activated when *package* is importable."""

    component_id: str
    package: str
    factory: Callable[[], type[Viewer]]


logger = logging.getLogger("panel_flowdash")

_OPTIONAL_VIEWS: list[OptionalViewSpec] = []

#: Perspective view keys a saved spec may set; anything else (styles, CSS classes, sizing) is refused.
PERSPECTIVE_KEYS = frozenset(
    {
        "plugin",
        "plugin_config",
        "columns",
        "group_by",
        "split_by",
        "sort",
        "filters",
        "aggregates",
        "expressions",
        "theme",
        "title",
        "editable",
        "selectable",
    }
)


def register_optional_view(
    component_id: str,
    package: str,
    factory: Callable[[], type[Viewer]],
) -> None:
    """Register an optional view wrapper activated only when *package* can be imported."""
    if any(spec.component_id == component_id for spec in _OPTIONAL_VIEWS):
        return
    spec = OptionalViewSpec(component_id, package, factory)
    _OPTIONAL_VIEWS.append(spec)
    _activate_late(spec)


def _activate_late(spec: OptionalViewSpec) -> None:
    """Add *spec*'s view to the built-in registries when FlowDash has already built them."""
    widgets = sys.modules.get("panel_flowdash.widgets")
    builtins = getattr(widgets, "BUILTIN_COMPONENTS", None)
    if builtins is None or not _is_available(spec.package):
        return
    try:
        view = spec.factory()
    except Exception:
        logger.warning("Optional view %r failed to load", spec.component_id, exc_info=True)
        return
    builtins.setdefault(spec.component_id, view)
    views = sys.modules.get("panel_flowdash.views")
    getattr(views, "VIEW_COMPONENTS", {}).setdefault(spec.component_id, view)


def _is_available(package: str) -> bool:
    try:
        return importlib.util.find_spec(package) is not None
    except (ImportError, ValueError):
        return False


def optional_extension_views() -> dict[str, type[Viewer]]:
    """Return optional extension view components whose backing packages are installed."""
    views: dict[str, type[Viewer]] = {}
    for spec in _OPTIONAL_VIEWS:
        if not _is_available(spec.package):
            continue
        try:
            views[spec.component_id] = spec.factory()
        except Exception:
            logger.warning("Optional view %r failed to load", spec.component_id, exc_info=True)
    return views


#: Perspective keys a Save view records; the rest of PERSPECTIVE_KEYS only come from a written spec.
_PERSPECTIVE_STATE = (
    "plugin",
    "plugin_config",
    "columns",
    "group_by",
    "split_by",
    "sort",
    "filters",
    "aggregates",
    "expressions",
)

#: GraphicWalker view keys a saved spec may set.
GRAPHIC_WALKER_KEYS = frozenset({"charts", "theme_key", "tab"})

#: The keys of one saved GraphicWalker chart, as its ``exportCode`` returns it.
GRAPHIC_WALKER_CHART_KEYS = frozenset({"visId", "name", "encodings", "config", "layout"})


def _interactive_placeholder(ctx: t.Any, kind: str) -> t.Any:
    from panel_flowdash.export.build import INTERACTIVE_TEXT
    from panel_flowdash.export.document import Placeholder

    return Placeholder(INTERACTIVE_TEXT.format(kind=kind), node=ctx.node)


def _build_perspective_view() -> type[Viewer]:
    from panel_flowdash.views._explorer import ExplorerView
    from panel_flowdash.views.base import register_view, spec_param

    pp = importlib.import_module("panel_perspective")
    perspective_cls = pp.Perspective

    @register_view(
        title="Perspective",
        icon="pivot_table_chart",
        description=(
            "Interactive Perspective pivot and grid view over any Narwhals frame or Queryable "
            "(up to the row limit, all columns), activated when panel-perspective is installed."
        ),
        summary="Interactive pivot grid; only if the user asks for it.",
        default_size={"height": 420},
        min_size={"height": 220},
    )
    class PerspectiveView(ExplorerView):
        """Optional Perspective table/pivot view."""

        spec = spec_param("Optional Perspective plugin and column configuration.")
        allowed_keys = PERSPECTIVE_KEYS
        spec_name = "Perspective"
        _empty = "No Perspective view yet"

        def _theme(self, dark: bool) -> str:
            return "pro-dark" if dark else "pro"

        def _make_pane(self, spec: dict[str, t.Any], frame: t.Any, dark: bool) -> t.Any:
            kwargs = {k: v for k, v in spec.items() if k in PERSPECTIVE_KEYS}
            kwargs.setdefault("theme", self._theme(dark))
            # Perspective adds the pandas index as a column; only the data's own are shown.
            kwargs.setdefault("columns", [str(c) for c in frame.columns])
            return perspective_cls(frame, sizing_mode="stretch_both", **kwargs)

        def _apply_theme(self, pane: t.Any, dark: bool) -> None:
            if "theme" not in (self._last_spec or {}):
                pane.theme = self._theme(dark)

        async def _pane_state(self) -> dict[str, t.Any]:
            pane = self._pane
            return {
                key: value
                for key in _PERSPECTIVE_STATE
                if (value := getattr(pane, key, None)) not in (None, [], {})
            }

        def __export__(self, ctx: t.Any) -> t.Any:
            """Export the rows the grid holds as a table; a pivot or chart is interactive only."""
            if self._error:
                return ctx.failed()
            if self._last_frame is None:
                return None
            spec = self._last_spec or {}
            pivoted = spec.get("group_by") or spec.get("split_by")
            if pivoted or spec.get("plugin", "datagrid") not in ("datagrid", "hypergrid"):
                return _interactive_placeholder(ctx, "A Perspective pivot or chart")
            frame = self._last_frame
            columns = [c for c in spec.get("columns") or [] if c in frame.columns]
            if columns:
                frame = frame.select(columns)
            return ctx.table(frame, caption=self.truncation_note or "")

    return PerspectiveView


def _build_graphic_walker_view() -> type[Viewer]:
    from panel_flowdash.views._explorer import ExplorerView, _json_safe
    from panel_flowdash.views.base import register_view, spec_param

    gw = importlib.import_module("panel_gwalker")
    walker_cls = gw.GraphicWalker

    def _client_only(pane: t.Any) -> None:
        # The walker computes in the browser. Its server-side "compute" path runs
        # payloads the browser sends through pygwalker and DuckDB, so none are taken.
        handle = pane._handle_msg

        def handle_msg(msg: t.Any) -> None:
            if isinstance(msg, dict) and msg.get("action") == "export":
                handle(msg)

        pane._handle_msg = handle_msg

    @register_view(
        title="GraphicWalker",
        icon="insights",
        description=(
            "Drag-and-drop chart explorer (Graphic Walker) over any Narwhals frame or "
            "Queryable, up to the row limit, activated when panel-graphic-walker is installed."
        ),
        summary="Drag-and-drop chart explorer; only if the user asks for it.",
        default_size={"height": 560},
        min_size={"height": 320},
    )
    class GraphicWalkerView(ExplorerView):
        """Optional Graphic Walker chart explorer; editors save the charts they build."""

        spec = spec_param("Optional saved Graphic Walker charts.")
        allowed_keys = GRAPHIC_WALKER_KEYS
        spec_name = "GraphicWalker"
        _empty = "No GraphicWalker view yet"

        @classmethod
        def check_spec(cls, spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
            spec = super().check_spec(spec, columns)
            charts = spec.get("charts")
            if charts is not None:
                if not isinstance(charts, list) or not all(isinstance(c, dict) for c in charts):
                    raise ValueError("The GraphicWalker spec's charts must be a list of charts.")
                for chart in charts:
                    unknown = sorted(set(chart) - GRAPHIC_WALKER_CHART_KEYS)
                    if unknown:
                        raise ValueError(
                            f"A GraphicWalker chart may not set {', '.join(unknown)}; allowed "
                            f"keys are {', '.join(sorted(GRAPHIC_WALKER_CHART_KEYS))}."
                        )
            theme_key = spec.get("theme_key")
            if theme_key is not None and theme_key not in ("g2", "streamlit", "vega"):
                raise ValueError("The GraphicWalker theme_key must be g2, streamlit or vega.")
            tab = spec.get("tab")
            if tab is not None and tab not in ("data", "vis"):
                raise ValueError("The GraphicWalker tab must be data or vis.")
            return spec

        def _make_pane(self, spec: dict[str, t.Any], frame: t.Any, dark: bool) -> t.Any:
            kwargs: dict[str, t.Any] = {
                "appearance": "dark" if dark else "light",
                "kernel_computation": False,
                "renderer": "explorer",
            }
            if spec.get("charts"):
                # Only a list reaches the pane: a string spec is read as a URL or file path.
                kwargs["spec"] = list(spec["charts"])
            for key in ("theme_key", "tab"):
                if key in spec:
                    kwargs[key] = spec[key]
            pane = walker_cls(frame, sizing_mode="stretch_both", **kwargs)
            _client_only(pane)
            return pane

        def _apply_theme(self, pane: t.Any, dark: bool) -> None:
            pane.appearance = "dark" if dark else "light"

        async def _pane_state(self) -> dict[str, t.Any]:
            exported = await self._pane.export_chart(mode="spec", scope="all")
            charts = exported if isinstance(exported, list) else [exported]
            charts = [
                {k: v for k, v in chart.items() if k in GRAPHIC_WALKER_CHART_KEYS}
                for chart in charts
                if isinstance(chart, dict)
            ]
            return {"charts": _json_safe(charts, "The GraphicWalker charts")}

        def __export__(self, ctx: t.Any) -> t.Any:
            """Leave the explorer out of an export: its charts are drawn in the browser."""
            if self._error:
                return ctx.failed()
            if self._rendered is None:
                return None
            return _interactive_placeholder(ctx, "A GraphicWalker chart explorer")

    return GraphicWalkerView


register_optional_view("Views/Perspective", "panel_perspective", _build_perspective_view)
register_optional_view("Views/GraphicWalker", "panel_gwalker", _build_graphic_walker_view)

__all__ = [
    "GRAPHIC_WALKER_KEYS",
    "PERSPECTIVE_KEYS",
    "OptionalViewSpec",
    "optional_extension_views",
    "register_optional_view",
]
