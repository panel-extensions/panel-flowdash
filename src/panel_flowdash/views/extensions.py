"""Lazy optional view wrappers for decoupled Panel extensions.

Standalone Panel extensions (such as ``panel-perspective``, ``panel-vizzu``,
and ``panel-vtk``) stay completely decoupled from ``panel-flowdash``. Optional
curated node wrappers live here and activate lazily only when the underlying
package is importable in the environment.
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
    except (ImportError, ModuleNotFoundError, ValueError):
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


def _build_perspective_view() -> type[Viewer]:
    import panel as pn

    from panel_flowdash.queryable import Queryable
    from panel_flowdash.views.base import SpecView, register_view, spec_param

    pp = importlib.import_module("panel_perspective")
    perspective_cls = getattr(pp, "Perspective", None) or pn.pane.Perspective

    @register_view(
        title="Perspective",
        icon="pivot_table_chart",
        description=(
            "Interactive Perspective pivot and grid view over any Narwhals frame or Queryable "
            "(up to the row limit, all columns), activated when panel-perspective is installed."
        ),
        default_size={"height": 420},
        min_size={"height": 220},
    )
    class PerspectiveView(SpecView):
        """Optional Perspective table/pivot view."""

        spec = spec_param("Optional Perspective plugin and column configuration.")
        requires_spec = False
        _empty = "No Perspective view yet"

        @staticmethod
        def check_spec(spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
            unknown = sorted(set(spec) - PERSPECTIVE_KEYS)
            if unknown:
                raise ValueError(
                    f"The Perspective spec may not set {', '.join(unknown)}; "
                    f"allowed keys are {', '.join(sorted(PERSPECTIVE_KEYS))}."
                )
            return dict(spec)

        def _build_pane(self, spec: dict[str, t.Any], frame: t.Any, queryable: Queryable) -> t.Any:
            kwargs = {k: v for k, v in spec.items() if k in PERSPECTIVE_KEYS}
            return perspective_cls(frame.to_pandas(), sizing_mode="stretch_both", **kwargs)

    return PerspectiveView


register_optional_view("Views/Perspective", "panel_perspective", _build_perspective_view)

__all__ = [
    "OptionalViewSpec",
    "optional_extension_views",
    "register_optional_view",
]
