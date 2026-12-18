"""Built-in Grid spec view for xarray / gridded :class:`Queryable` datasets via HoloViews/Bokeh.

Accepts any ``xr.Dataset``, ``xr.DataArray``, :class:`XarrayQueryable`, or
custom :class:`Queryable` implementing ``to_dataset()``. Global filters slice the grid;
linked selections mask a second layer over the full image, mesh or curve.
"""

from __future__ import annotations

import copy
import math
import re
import typing as t
import weakref
from collections.abc import Mapping

import numpy as np
import panel as pn
import param
from bokeh.events import DocumentReady
from bokeh.models import BoxAnnotation, ColumnDataSource, CustomJS

from panel_flowdash.queryable import ColumnMeta, Queryable, queryable_dataset
from panel_flowdash.selection import DEBOUNCE, EMPTY, SELECTION_TYPE, Selection, link_selection
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.views._resident import PREDICATE_TESTS
from panel_flowdash.views.base import ChartView, register_view, spec_param

GRID_ID = "Views/Grid"

_GRID_MASK = (
    PREDICATE_TESTS
    + """
// Cover each contiguous run of unselected cells once. All computations and
// the resulting quads stay local, including when a brush covers no cells.
const mask = {left: [], right: [], bottom: [], top: [], alpha: []}
const filters = tests.filter((_, i) => control.tags[i].filter)
const highlights = tests.filter((_, i) => !control.tags[i].filter)
let xmin = Infinity, xmax = -Infinity, ymin = Infinity, ymax = -Infinity
let low = Infinity, high = -Infinity
const edge = (a, i) => {
  if (a.length === 1) return a[0] + i - 0.5
  if (i === 0) return a[0] - (a[1] - a[0])/2
  if (i === a.length) return a[i-1] + (a[i-1] - a[i-2])/2
  return (a[i-1] + a[i])/2
}
if (tests.length) {
  const row = {}
  for (let j = 0; j < (ys?.length ?? 1); ++j) {
    if (ys) row[y] = ys[j]
    let start = 0, alpha = 0
    for (let i = 0; i <= xs.length; ++i) {
      row[x] = xs[i]
      row[variable] = values[j*xs.length+i]
      const keep = i < xs.length && filters.every(test => test(row))
      if (filters.length && keep) {
        xmin = Math.min(xmin, i)
        xmax = Math.max(xmax, i)
        ymin = Math.min(ymin, j)
        ymax = Math.max(ymax, j)
        if (Number.isFinite(row[variable])) {
          low = Math.min(low, row[variable])
          high = Math.max(high, row[variable])
        }
      }
      // Hide filtered cells completely, but only dim cells outside our own box.
      const next = i === xs.length ? 0 : !keep ? 1 : highlights.every(test => test(row)) ? 0 : 0.75
      if (next === alpha) continue
      if (alpha) {
        mask.alpha.push(alpha)
        mask.left.push(edge(xs, start))
        mask.right.push(edge(xs, i))
        mask.bottom.push(ys ? edge(ys, j) : -Infinity)
        mask.top.push(ys ? edge(ys, j+1) : Infinity)
      }
      start = i
      alpha = next
    }
  }
}
control.setv({data: mask}, {sync: false})
// Keep the full grid resident and restore the original axes when the last peer clears.
const fit = (range, a, b) => {
  if (!range._unfiltered) range._unfiltered = {start: range.start, end: range.end}
  if (xmin > xmax || !Number.isFinite(a) || !Number.isFinite(b)) {
    range.setv(range._unfiltered, {sync: false})
    delete range._unfiltered
    return
  }
  const pad = a === b ? 0.5 : 0
  range.setv({start: Math.min(a,b)-pad, end: Math.max(a,b)+pad}, {sync: false})
}
if (filters.length || control._filtered) {
  control._filtered = filters.length > 0
  fit(xrange, edge(xs, xmin), edge(xs, xmax+1))
  if (ys) fit(yrange, edge(ys, ymin), edge(ys, ymax+1))
  else fit(yrange, low, high)
  if (mapper) {
    if (!mapper._unfiltered) mapper._unfiltered = {low: mapper.low, high: mapper.high}
    mapper.setv(low < high ? {low, high} : mapper._unfiltered, {sync: false})
  }
}
"""
)


GRID_KINDS = ("auto", "image", "quadmesh", "contourf", "line")
DEFAULT_MAX_CELLS = 250_000

GRID_CMAPS = [
    "viridis",
    "plasma",
    "inferno",
    "magma",
    "cividis",
    "coolwarm",
    "RdBu_r",
    "Blues",
    "Greens",
    "Oranges",
    "terrain",
    "turbo",
]

GRID_OPTIONS = (
    "variable",
    "x",
    "y",
    "kind",
    "cmap",
    "colorbar",
    "clim",
    "title",
    "slices",
    "max_cells",
)

_SAFE_CMAP = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,40}$")


def grid_fields(spec: t.Any) -> set[str]:
    """Return the variable and coordinate names referenced by a grid *spec*."""
    if not isinstance(spec, dict):
        return set()
    fields: set[str] = set()
    for key in ("variable", "x", "y"):
        if isinstance(spec.get(key), str) and spec[key]:
            fields.add(spec[key])
    slices = spec.get("slices")
    if isinstance(slices, dict):
        fields.update(str(k) for k in slices)
    return fields


def check_grid(spec: dict[str, t.Any] | None, columns: list[str]) -> dict[str, t.Any]:
    """Validate a grid view *spec* against *columns*, returning a deep copy or raising ``ValueError``."""
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise ValueError("A grid spec must be a JSON object.")
    unknown = [k for k in spec if k not in GRID_OPTIONS]
    if unknown:
        raise ValueError(
            f"Unknown grid option(s) {', '.join(map(repr, unknown))}; "
            f"expected one of {', '.join(GRID_OPTIONS)}."
        )
    kind = spec.get("kind", "auto")
    if kind not in GRID_KINDS:
        raise ValueError(f"kind is {kind!r}; expected one of {', '.join(GRID_KINDS)}.")
    cmap = spec.get("cmap")
    if cmap is not None and (not isinstance(cmap, str) or not _SAFE_CMAP.fullmatch(cmap)):
        raise ValueError(f"cmap must be a colormap name, got {cmap!r}.")
    if "colorbar" in spec and not isinstance(spec["colorbar"], bool):
        raise ValueError(f"colorbar must be true or false, got {spec['colorbar']!r}.")
    if "title" in spec and spec["title"] is not None and not isinstance(spec["title"], str):
        raise ValueError(f"title must be a string, got {spec['title']!r}.")
    if "clim" in spec and spec["clim"] is not None:
        clim = spec["clim"]
        if (
            not isinstance(clim, (list, tuple))
            or len(clim) != 2
            or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                for v in clim
            )
            or clim[0] >= clim[1]
        ):
            raise ValueError("clim must be a [low, high] pair of finite numbers with low < high.")
    if "slices" in spec and spec["slices"] is not None and not isinstance(spec["slices"], dict):
        raise ValueError("slices must map dimension names to coordinate values.")
    for dim, value in (spec.get("slices") or {}).items():
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"slices[{dim!r}] must be a number or string, got {value!r}.")
    if "max_cells" in spec and spec["max_cells"] is not None:
        mc = spec["max_cells"]
        if not isinstance(mc, int) or isinstance(mc, bool) or mc < 1:
            raise ValueError(f"max_cells must be a positive integer, got {mc!r}.")
    for key in ("variable", "x", "y"):
        if key in spec and spec[key] is not None and not isinstance(spec[key], str):
            raise ValueError(f"{key} must be a column or coordinate name, got {spec[key]!r}.")
    if columns:
        missing = sorted(grid_fields(spec) - set(columns))
        if missing:
            raise ValueError(
                f"Grid spec references unknown field(s) {', '.join(map(repr, missing))}; "
                f"available fields are {', '.join(columns)}."
            )
    return copy.deepcopy(spec)


def grid_default(schema: Mapping[str, ColumnMeta] | None) -> dict[str, t.Any] | None:
    """Build a default grid spec from a gridded :class:`Queryable` schema."""
    if not schema:
        return None
    variables = [name for name, meta in schema.items() if meta.role == "variable"]
    dims = [name for name, meta in schema.items() if meta.role == "dimension"]
    if not variables:
        return None
    var = variables[0]
    spec: dict[str, t.Any] = {"variable": var, "kind": "auto"}
    if len(dims) >= 2:
        spec["x"] = dims[-1]
        spec["y"] = dims[-2]
    elif len(dims) == 1:
        spec["x"] = dims[0]
        spec["kind"] = "line"
    label = schema[var].label or var
    spec["title"] = label
    return spec


GRID_SETTINGS: list[SpecSetting] = [
    SpecSetting(
        "variable",
        label="Variable",
        widget="select",
        group="Grid",
        choices="columns",
        of="data",
        restrict=False,
    ),
    SpecSetting(
        "x",
        label="X axis",
        widget="select",
        group="Grid",
        choices="columns",
        of="data",
        restrict=False,
    ),
    SpecSetting(
        "y",
        label="Y axis",
        widget="select",
        group="Grid",
        choices="columns",
        of="data",
        restrict=False,
    ),
    SpecSetting(
        "kind",
        label="Plot type",
        widget="select",
        options={
            "Auto": "auto",
            "Image": "image",
            "QuadMesh": "quadmesh",
            "Filled contours": "contourf",
            "Line": "line",
        },
        default="auto",
        group="Grid",
    ),
    SpecSetting(
        "cmap",
        label="Colormap",
        widget="select",
        options={c: c for c in GRID_CMAPS},
        default="viridis",
        group="Style",
        restrict=False,
    ),
    SpecSetting(
        "colorbar",
        label="Colorbar",
        widget="switch",
        default=True,
        group="Style",
    ),
    SpecSetting("title", label="Title", group="Labels"),
]


def _regular_spacing(values: t.Any) -> bool:
    import numpy as np

    arr = np.asarray(values)
    if arr.ndim != 1 or len(arr) < 2:
        return True
    if arr.dtype.kind not in ("i", "u", "f"):
        return False
    diffs = np.diff(arr.astype(float))
    if not np.all(np.isfinite(diffs)) or np.any(diffs == 0):
        return False
    return bool(np.allclose(diffs, diffs[0], rtol=1e-2, atol=1e-6))


def _coarsen_2d(da: t.Any, x: str, y: str, max_cells: int) -> t.Any:
    nx = int(da.sizes.get(x, 1))
    ny = int(da.sizes.get(y, 1))
    total = nx * ny
    if total <= max_cells or total == 0:
        return da
    stride = max(1, math.ceil(math.sqrt(total / max_cells)))
    return da.isel({x: slice(None, None, stride), y: slice(None, None, stride)})


def _select_slice(
    ds: t.Any, spec: Mapping[str, t.Any]
) -> tuple[t.Any, str, str | None, str | None]:
    data_vars = list(ds.data_vars)
    if not data_vars:
        raise ValueError("The gridded dataset has no data variables to plot.")
    var = spec.get("variable") or str(data_vars[0])
    if var not in ds.data_vars:
        raise ValueError(
            f"The dataset has no variable {var!r}; its variables are {', '.join(map(str, data_vars))}."
        )
    da = ds[var]
    dims = [str(d) for d in da.dims]
    x = spec.get("x")
    y = spec.get("y")
    if not x and dims:
        x = dims[-1]
    if spec.get("kind") == "line":
        y = None
    elif not y and len(dims) >= 2:
        y = next((d for d in reversed(dims) if d != x), None)
    plotted = {d for d in (x, y) if d}
    slices = spec.get("slices") or {}
    for dim in dims:
        if dim in plotted:
            continue
        if dim in slices:
            da = (
                da.sel({dim: slices[dim]}, method="nearest")
                if dim in da.coords
                else da.isel({dim: int(slices[dim])})
            )
        elif da.sizes[dim] > 0:
            da = da.isel({dim: 0})
    return da, var, x, y


@register_view(
    title="Grid View",
    icon="grid_on",
    description=(
        "A gridded HoloViews/Bokeh view over xarray Datasets, DataArrays, or any Queryable "
        "providing to_dataset(), with lazy coordinate filter push-down, automatic striding, "
        "and box-selection output."
    ),
    summary="Image, mesh, contour or line view of gridded (xarray) data.",
    config=["debounce", "filter_selections"],
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
    default_size={"height": 400},
    min_size={"height": 220},
)
class Grid(ChartView):
    """Built-in gridded HoloViews/Bokeh view over xarray or :class:`Queryable` datasets."""

    spec = spec_param(
        """
        Grid view specification: `variable`, `x`, `y`, `kind` ('auto', 'image',
        'quadmesh', 'contourf', 'line'), `cmap`, `colorbar`, `clim`, `title`,
        `slices`, and `max_cells`. Empty spec plots the first variable.""",
        settings=GRID_SETTINGS,
    )

    debounce = param.Integer(
        default=DEBOUNCE,
        bounds=(0, None),
        label="Selection debounce (ms)",
        doc="Milliseconds to wait after a box selection before emitting it.",
    )

    selection = param.ClassSelector(
        class_=Selection,
        default=EMPTY,
        doc="Current box selection emitted from the gridded plot.",
    )

    requires_spec = False
    _empty = "No grid view yet"

    def __init__(self, **params: t.Any) -> None:
        self._link = None
        self._stream = None
        self._masks: weakref.WeakSet[ColumnDataSource] = weakref.WeakSet()
        self._mask_tags = []
        self._region = None
        self._hv_obj: t.Any = None
        self._last_dataset: t.Any = None
        super().__init__(**params)

    check_spec = staticmethod(check_grid)
    spec_fields = staticmethod(grid_fields)
    default_spec = staticmethod(grid_default)

    def _resolve_view(
        self,
        checked_spec: dict[str, t.Any],
        filtered_q: Queryable,
        schema: Mapping[str, ColumnMeta],
    ) -> t.Any:
        ds = queryable_dataset(filtered_q)
        if ds is None:
            raise ValueError(
                "Views/Grid requires a gridded input (xarray Dataset, DataArray, or a Queryable "
                "implementing to_dataset())."
            )
        self._last_dataset = ds
        self._last_spec = checked_spec
        self._last_frame = None
        return self._build_grid_pane(checked_spec, ds)

    def _build_grid_pane(self, spec: dict[str, t.Any], ds: t.Any) -> pn.pane.HoloViews:
        try:
            import holoviews as hv
        except ImportError as exc:
            raise ImportError("Views/Grid requires holoviews (`pip install holoviews`).") from exc

        self._hv_obj = None
        if "bokeh" not in hv.Store.renderers:
            hv.extension("bokeh", logo=False)
        hv.Store.set_current_backend("bokeh")
        self._masks.clear()
        self._mask_tags = []
        da, var, x, y = _select_slice(ds, spec)
        if any(da.sizes[d] == 0 for d in da.dims):
            from panel_flowdash.ui.text import markdown_pane

            return markdown_pane("No gridded cells match the active filters.")

        kind = spec.get("kind", "auto")
        cmap = spec.get("cmap") or "viridis"
        colorbar = bool(spec.get("colorbar", True))
        title = spec.get("title") or str(da.attrs.get("long_name") or var)
        max_cells = int(spec.get("max_cells") or DEFAULT_MAX_CELLS)

        y_vals = None
        if y and y in da.dims and x and x in da.dims and kind != "line":
            da = _coarsen_2d(da, x, y, max_cells)
            x_vals = da.coords[x].values if x in da.coords else list(range(da.sizes[x]))
            y_vals = da.coords[y].values if y in da.coords else list(range(da.sizes[y]))
            if kind == "auto":
                kind = (
                    "image"
                    if _regular_spacing(x_vals) and _regular_spacing(y_vals)
                    else "quadmesh"
                )
            opts: dict[str, t.Any] = {"cmap": cmap, "colorbar": colorbar}
            if spec.get("clim") is not None:
                opts["clim"] = tuple(spec["clim"])

            cls = hv.Image if kind == "image" else hv.QuadMesh
            values = da.transpose(y, x).values
            element = cls((x_vals, y_vals, values), kdims=[x, y], vdims=[var])
            if kind == "contourf":
                from holoviews.operation import contours

                element = contours(element, filled=True)
            element = element.opts(**opts)
            stream_type = hv.streams.BoundsXY
        elif x and x in da.dims:
            if da.sizes[x] > max_cells:
                stride = max(1, math.ceil(da.sizes[x] / max_cells))
                da = da.isel({x: slice(None, None, stride)})
            x_vals = da.coords[x].values if x in da.coords else list(range(da.sizes[x]))

            values = da.values
            element = hv.Curve((x_vals, values), kdims=[x], vdims=[var])
            stream_type = hv.streams.BoundsX
        else:
            raise ValueError(f"Cannot plot variable {var!r} with dimensions {list(da.dims)}.")

        self._fields = {x, var} | ({y} if y else set())
        self._region = BoxAnnotation(
            fill_alpha=0, line_color="#3785db", line_width=2, visible=False
        )
        region = self._region
        args = {
            "x": x,
            "y": y,
            "variable": var,
            "xs": np.asarray(x_vals),
            "ys": y_vals,
            "values": values.ravel(),
        }

        def overlay(plot, _element):
            fig = plot.state
            if region in fig.center:
                return
            # Each mask's callback owns this figure's ranges and color mapper.
            mask = ColumnDataSource(
                data=dict(left=[], right=[], bottom=[], top=[], alpha=[]), tags=self._mask_tags
            )
            self._masks.add(mask)
            update = CustomJS(
                args={
                    **args,
                    "control": mask,
                    "xrange": fig.x_range,
                    "yrange": fig.y_range,
                    "mapper": plot.handles.get("color_mapper")
                    if spec.get("clim") is None
                    else None,
                },
                code=_GRID_MASK,
            )
            mask.js_on_change("tags", update)
            fig.quad(
                source=mask,
                left="left",
                right="right",
                bottom="bottom",
                top="top",
                fill_color=fig.background_fill_color or "white",
                fill_alpha="alpha",
                line_alpha=0,
            )
            fig.add_layout(region)
            fig.js_on_event(DocumentReady, update)

        element = element.opts(
            title=title, responsive=True, tools=["hover", "box_select"], hooks=[overlay]
        )
        if isinstance(self._stream, stream_type) and self._last_axes == (x, y):
            self._stream.source = element
        else:
            self._last_axes = (x, y)
            self._stream = stream_type(source=element)
            self._link = link_selection(
                self,
                self._stream,
                element=element,
                debounce=self.debounce,
                link=self._link,
                source=self.node_id,
            )
            self._stream.add_subscriber(self._draw_region)
        self._draw_region()
        self._hv_obj = element
        return pn.pane.HoloViews(element, sizing_mode="stretch_both", margin=0)

    def _draw_region(self, **_):
        bounds = getattr(self._stream, "bounds", None)
        interval = getattr(self._stream, "boundsx", None)
        if bounds is not None:
            left, bottom, right, top = bounds
        elif interval is not None:
            left, right = interval
            top = bottom = None
        else:
            self._region.visible = False
            return
        self._region.update(left=left, right=right, bottom=bottom, top=top, visible=True)

    def _highlight(self, predicates, filters):
        if self._hv_obj is None:
            return {}
        self._mask_tags = [p.to_dict() for p in predicates if p.field in self._fields] + [
            dict(p.to_dict(), filter=True) for p in filters if p.field in self._fields
        ]
        for mask in self._masks:
            mask.tags = self._mask_tags
        return {
            p.field: f"no displayed coordinate or variable {p.field!r}"
            for p in (*predicates, *filters)
            if p.field not in self._fields
        }

    def _summary(self, spec: dict[str, t.Any], frame: t.Any) -> str:
        ds = self._last_dataset
        if ds is None:
            return "Grid view"
        var = spec.get("variable") or (next(iter(ds.data_vars), "") if ds.data_vars else "")
        dims = ", ".join(f"{k}={v}" for k, v in ds.sizes.items())
        return f"Grid {var} ({dims})" if var else f"Grid ({dims})"

    def __export__(self, ctx: t.Any) -> t.Any:
        """Export the gridded HoloViews plot as a static image via matplotlib."""
        if self._error:
            return ctx.failed()
        if self._hv_obj is None:
            return None
        from panel_flowdash.export.build import _ViewReader

        block = _ViewReader._holoviews(self._hv_obj)
        block.node = ctx.node
        return block


__all__ = [
    "DEFAULT_MAX_CELLS",
    "GRID_CMAPS",
    "GRID_ID",
    "GRID_KINDS",
    "GRID_OPTIONS",
    "GRID_SETTINGS",
    "Grid",
    "check_grid",
    "grid_default",
    "grid_fields",
]
