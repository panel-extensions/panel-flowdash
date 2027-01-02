"""Lazy optional view wrappers for decoupled Panel extensions.

Standalone Panel extensions (such as ``panel-perspective``,
``panel-graphic-walker``, ``panel-vizzu`` and ``panel-vtk``) stay completely
decoupled from ``panel-flowdash``. Optional curated node wrappers live here and
activate lazily only when the underlying package is importable in the
environment. ``Views/Perspective`` falls back on Panel's own Perspective pane
when ``panel-perspective`` is not installed.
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
    #: Replaces the import check on *package* when the view has another backend.
    available: Callable[[], bool] | None = None

    def is_available(self) -> bool:
        return self.available() if self.available is not None else _is_available(self.package)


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

#: Perspective keys whose effect is computed in the browser, so an export can't show it as a table.
_BROWSER_ONLY = ("group_by", "split_by", "filters", "sort", "expressions")

#: GraphicWalker view keys a saved spec may set.
GRAPHIC_WALKER_KEYS = frozenset({"charts", "theme_key", "tab"})

#: The keys of one saved GraphicWalker chart, as its ``exportCode`` returns it.
GRAPHIC_WALKER_CHART_KEYS = frozenset({"visId", "name", "encodings", "config", "layout"})


def register_optional_view(
    component_id: str,
    package: str,
    factory: Callable[[], type[Viewer]],
    available: Callable[[], bool] | None = None,
) -> None:
    """Register an optional view wrapper activated only when *package* can be imported.

    Pass *available* to decide activation some other way, for a view that falls
    back on a component outside *package*.
    """
    if any(spec.component_id == component_id for spec in _OPTIONAL_VIEWS):
        return
    spec = OptionalViewSpec(component_id, package, factory, available)
    _OPTIONAL_VIEWS.append(spec)
    _activate_late(spec)


def _activate_late(spec: OptionalViewSpec) -> None:
    """Add *spec*'s view to the built-in registries when FlowDash has already built them."""
    widgets = sys.modules.get("panel_flowdash.widgets")
    builtins = getattr(widgets, "BUILTIN_COMPONENTS", None)
    if builtins is None or not spec.is_available():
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
        if not spec.is_available():
            continue
        try:
            views[spec.component_id] = spec.factory()
        except Exception:
            logger.warning("Optional view %r failed to load", spec.component_id, exc_info=True)
    return views


def _interactive_placeholder(ctx: t.Any, kind: str) -> t.Any:
    from panel_flowdash.export.build import INTERACTIVE_TEXT
    from panel_flowdash.export.document import Placeholder

    return Placeholder(INTERACTIVE_TEXT.format(kind=kind), node=ctx.node)


def _perspective_class() -> type | None:
    """Return panel-perspective's pane if it imports, else Panel's own, else None."""
    try:
        return importlib.import_module("panel_perspective").Perspective
    except ImportError:
        pass
    import panel.ui

    return getattr(panel.ui, "Perspective", None)


def _build_perspective_view() -> type[Viewer]:
    from panel_flowdash.views._explorer import ExplorerView
    from panel_flowdash.views.base import register_view, spec_param

    perspective_cls = _perspective_class()
    if perspective_cls is None:
        raise ImportError("Neither panel-perspective nor Panel provides a Perspective pane.")

    @register_view(
        title="Perspective",
        icon="pivot_table_chart",
        description=(
            "Interactive Perspective pivot and grid view over any Narwhals frame or Queryable "
            "(up to the row limit, all columns)."
        ),
        summary="Interactive pivot grid; only if the user asks for it.",
        tags=["on-request"],
        default_size={"height": 420},
        min_size={"height": 220},
    )
    class PerspectiveView(ExplorerView):
        """Optional Perspective table/pivot view."""

        spec = spec_param("Optional Perspective plugin and column configuration.")
        allowed_keys = PERSPECTIVE_KEYS
        spec_name = "Perspective"
        state_keys = frozenset(_PERSPECTIVE_STATE)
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
            """Export the rows the grid holds as a table; anything Perspective computes is interactive only."""
            if self._error:
                return ctx.failed()
            if self._last_frame is None:
                return None
            spec = self._last_spec or {}
            # Perspective pivots, filters, sorts and computes expressions in the
            # browser; a static table of the rows would not match what it shows.
            if any(spec.get(key) for key in _BROWSER_ONLY) or spec.get(
                "plugin", "datagrid"
            ) not in ("datagrid", "hypergrid"):
                return _interactive_placeholder(ctx, "A Perspective pivot or chart")
            frame = self._last_frame
            columns = [c for c in dict.fromkeys(spec.get("columns") or []) if c in frame.columns]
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
        # The walker draws and computes in the browser and never writes its
        # properties back, so no property change from the browser is taken: a
        # string ``spec`` would make the pane read a server file or fetch a URL.
        # Of the messages, only the reply to an export this pane asked for is
        # taken; "compute" would run browser payloads through pygwalker and DuckDB.
        handle = pane._handle_msg
        process_params = pane._process_param_change

        def handle_msg(msg: t.Any) -> None:
            if (
                isinstance(msg, dict)
                and msg.get("action") == "export"
                and msg.get("id") in pane._exports
                and "data" in msg
            ):
                handle(msg)

        def process_param_change(params: dict[str, t.Any]) -> dict[str, t.Any]:
            if "spec" in params and not isinstance(params["spec"], (list, dict)):
                params = {k: v for k, v in params.items() if k != "spec"}
            if params.get("kernel_computation"):
                params = {**params, "kernel_computation": False}
            return process_params(params)

        pane._handle_msg = handle_msg
        pane._process_property_change = lambda props: {}
        pane._process_param_change = process_param_change

    @register_view(
        title="GraphicWalker",
        icon="insights",
        description=(
            "Drag-and-drop chart explorer (Graphic Walker) over any Narwhals frame or "
            "Queryable, up to the row limit, activated when panel-graphic-walker is installed."
        ),
        summary="Drag-and-drop chart explorer; only if the user asks for it.",
        tags=["on-request"],
        default_size={"height": 560},
        min_size={"height": 320},
    )
    class GraphicWalkerView(ExplorerView):
        """Optional Graphic Walker chart explorer; editors save the charts they build."""

        spec = spec_param("Optional saved Graphic Walker charts.")
        allowed_keys = GRAPHIC_WALKER_KEYS
        spec_name = "GraphicWalker"
        state_keys = frozenset({"charts"})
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
            if "theme_key" in spec and spec["theme_key"] not in ("g2", "streamlit", "vega"):
                raise ValueError("The GraphicWalker theme_key must be g2, streamlit or vega.")
            if "tab" in spec and spec["tab"] not in ("data", "vis"):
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


register_optional_view(
    "Views/Perspective",
    "panel_perspective",
    _build_perspective_view,
    available=lambda: _perspective_class() is not None,
)
register_optional_view("Views/GraphicWalker", "panel_gwalker", _build_graphic_walker_view)

__all__ = [
    "GRAPHIC_WALKER_CHART_KEYS",
    "GRAPHIC_WALKER_KEYS",
    "PERSPECTIVE_KEYS",
    "OptionalViewSpec",
    "optional_extension_views",
    "register_optional_view",
]
