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
from bokeh.models import BoxAnnotation, ColumnDataSource

from panel_flowdash.queryable import ColumnMeta, queryable_dataset
from panel_flowdash.selection import DEBOUNCE, EMPTY, SELECTION_TYPE, Selection, link_selection
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.value_text import is_finite_number
from panel_flowdash.views._resident import selection_callback
from panel_flowdash.views.base import ChartView, register_view, spec_param

GRID_ID = "Views/Grid"

GRID_KINDS = ("auto", "image", "quadmesh", "contourf", "line")
DEFAULT_MAX_CELLS = 250_000
#: The most cells a grid may be set to draw, as each is held in the server's memory.
MAX_GRID_CELLS = 4_000_000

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
            or not all(map(is_finite_number, clim))
            or clim[0] >= clim[1]
        ):
            raise ValueError("clim must be a [low, high] pair of finite numbers with low < high.")
    if "slices" in spec and spec["slices"] is not None and not isinstance(spec["slices"], dict):
        raise ValueError("slices must map dimension names to coordinate values.")
    for dim, value in (spec.get("slices") or {}).items():
        if isinstance(value, bool) or not (isinstance(value, str) or is_finite_number(value)):
            raise ValueError(f"slices[{dim!r}] must be a finite number or string, got {value!r}.")
    if "max_cells" in spec and spec["max_cells"] is not None:
        mc = spec["max_cells"]
        if not isinstance(mc, int) or isinstance(mc, bool) or not 1 <= mc <= MAX_GRID_CELLS:
            raise ValueError(
                f"max_cells must be a whole number from 1 to {MAX_GRID_CELLS:,}, got {mc!r}."
            )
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


def _stride_2d(nx: int, ny: int, max_cells: int) -> int:
    total = nx * ny
    if total <= max_cells or total == 0:
        return 1
    return max(1, math.ceil(math.sqrt(total / max_cells)))


def _coarsen_2d(da: t.Any, x: str, y: str, max_cells: int) -> t.Any:
    stride = _stride_2d(int(da.sizes.get(x, 1)), int(da.sizes.get(y, 1)), max_cells)
    if stride == 1:
        return da
    return da.isel({x: slice(None, None, stride), y: slice(None, None, stride)})


def _ordinal(n: int) -> str:
    suffixes = {1: "st", 2: "nd", 3: "rd"}  # codespell:ignore nd
    suffix = "th" if 10 <= n % 100 <= 20 else suffixes.get(n % 10, "th")
    return f"{n}{suffix}"


def skipped_note(stride: int, shown: int, total: int, *, line: bool = False) -> str | None:
    """Say in plain words which cells a strided draw shows, or None when it shows them all."""
    if stride <= 1:
        return None
    if line:
        return f"Showing every {_ordinal(stride)} point ({shown:,} of {total:,} points)"
    return f"Showing every {_ordinal(stride)} row and column ({shown:,} of {total:,} cells)"


def _as_date(value: t.Any) -> t.Any:
    if isinstance(value, np.ndarray) and value.ndim == 0:
        value = value[()]
    if isinstance(value, np.datetime64) and not np.isnat(value):
        import pandas as pd

        value = pd.Timestamp(value)
    # datetime, pandas Timestamp and cftime dates.
    return value if hasattr(value, "strftime") and hasattr(value, "hour") else None


def date_format(values: t.Any) -> str:
    """Return the shortest ``strftime`` format that tells *values* apart."""
    dates = [d for d in map(_as_date, np.asarray(values).ravel()) if d is not None]
    if any(d.second for d in dates):
        return "%Y-%m-%d %H:%M:%S"
    if any(d.hour or d.minute for d in dates):
        return "%Y-%m-%d %H:%M"
    return "%Y-%m-%d"


def format_coordinate(value: t.Any, units: t.Any = None, dates: str | None = None) -> str:
    """Format one coordinate value for a label: readable dates, numbers with their units.

    *dates* is the ``strftime`` format for dates, by default the shortest one for *value*.
    """
    if isinstance(value, np.ndarray) and value.ndim == 0:
        value = value[()]
    if isinstance(value, np.datetime64) and np.isnat(value):
        return "NaT"
    if (date := _as_date(value)) is not None:
        return date.strftime(dates or date_format([date]))
    if isinstance(value, np.timedelta64):
        import pandas as pd

        return str(pd.Timedelta(value))
    if isinstance(value, (np.floating, float)):
        text = f"{float(value):.6g}"
    elif isinstance(value, (np.integer, int)) and not isinstance(value, bool):
        text = str(int(value))
    elif isinstance(value, bytes):
        text = value.decode(errors="replace")
    else:
        text = str(value)
    if isinstance(units, str) and units.strip() and units.strip() not in ("1", "-"):
        text = f"{text} {units.strip()}"
    return text


_ISO_DATE = re.compile(
    r"\s*(-?\d{1,4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*"
)


def _as_cftime(target: str, like: t.Any) -> t.Any:
    """Parse an ISO date string into the cftime type of *like*, or return *target* unchanged."""
    match = _ISO_DATE.fullmatch(target)
    if match is None:
        return target
    fields = [int(f) for f in match.groups(default="0")]
    try:
        return type(like)(*fields, calendar=like.calendar)
    except (TypeError, ValueError):
        return target


def _nearest_index(index: t.Any, target: t.Any) -> int | None:
    """Return the position in *index* nearest to *target*, or None if they cannot be compared."""
    n = len(index)
    if n == 0:
        return None
    if isinstance(target, str) and hasattr(index[0], "calendar"):
        target = _as_cftime(target, index[0])
    try:
        loc = index.get_loc(target)
    except (KeyError, TypeError, ValueError):
        loc = None
    if isinstance(loc, (int, np.integer)):
        return int(loc)
    if isinstance(loc, slice):
        return int(range(n)[loc][0]) if len(range(n)[loc]) else None
    if isinstance(loc, np.ndarray) and loc.any():
        return int(np.flatnonzero(loc)[0])
    if index.is_unique:
        try:
            pos = int(index.get_indexer([target], method="nearest")[0])
            if pos >= 0:
                return pos
        except (TypeError, ValueError, NotImplementedError):
            pass
    values = np.asarray(index)
    try:
        if values.dtype.kind == "M":
            target = np.datetime64(target)
        distance = np.abs(values - target)
    except (TypeError, ValueError):
        return None
    if distance.dtype.kind == "f":
        valid = np.isfinite(distance)
    elif distance.dtype.kind == "m":
        valid = ~np.isnat(distance)
    else:
        valid = np.array([d is not None and d == d for d in distance], dtype=bool)
    if not valid.any():
        return None
    candidates = np.flatnonzero(valid)
    try:
        return int(candidates[np.argmin(distance[valid])])
    except (TypeError, ValueError):
        return None


def _resolve_axes(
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
    return da, var, x, y


def _start_index(da: t.Any, dim: str, value: t.Any) -> int:
    n = int(da.sizes[dim])
    if dim in da.indexes:
        pos = _nearest_index(da.indexes[dim], value)
        return 0 if pos is None else pos
    try:
        return min(max(int(value), -n), n - 1) % n
    except (TypeError, ValueError, OverflowError):
        return 0


class SliceState:
    """The dimensions a grid is sliced along, and where each slice sits."""

    def __init__(self, da: t.Any, dims: list[str], index: dict[str, int]) -> None:
        self.da = da
        self.dims = dims
        self.index = index
        self._formats: dict[str, str] = {}

    def size(self, dim: str) -> int:
        return int(self.da.sizes[dim])

    def value(self, dim: str, i: int | None = None) -> t.Any:
        i = self.index[dim] if i is None else i
        if dim in self.da.coords:
            return self.da.coords[dim].values[i]
        return i

    def label(self, dim: str, i: int | None = None) -> str:
        i = self.index[dim] if i is None else i
        if dim in self.da.coords:
            coord = self.da.coords[dim]
            if dim not in self._formats:
                self._formats[dim] = date_format(coord.values)
            return format_coordinate(coord.values[i], coord.attrs.get("units"), self._formats[dim])
        return f"index {i}"

    def position(self, dim: str) -> t.Any:
        """Where *dim* sits, as a value a later, differently filtered dataset can be matched to."""
        return self.value(dim) if dim in self.da.indexes else self.index[dim]

    def describe(self) -> str:
        return ", ".join(f"{dim} {self.label(dim)}" for dim in self.dims)


def _finite_range(values: t.Any) -> tuple[float, float] | None:
    arr = np.asarray(values)
    if arr.dtype.kind not in ("i", "u", "f", "b"):
        return None
    arr = arr.astype(float, copy=False)
    finite = arr[np.isfinite(arr)]
    if not finite.size:
        return None
    return float(finite.min()), float(finite.max())


#: The height of a row of dimension sliders, label included.
SLIDER_ROW_HEIGHT = 51

#: The height of the one-line caption below the grid, reserved like the slider row.
CAPTION_ROW_HEIGHT = 20

#: Steps per slider a shared color range is sampled from.
RANGE_STEPS = 8


def shared_range(
    da: t.Any, sliced: list[str], plotted: list[str], max_cells: int
) -> tuple[float, float] | None:
    """Return one value range for every slice of *da* along the *sliced* dimensions.

    A CF ``actual_range`` attribute is used as is. Otherwise the range comes
    from a strided sample of at most *max_cells* values spread over evenly
    spaced steps of the sliced dimensions (up to ``RANGE_STEPS`` per dimension
    and ``RANGE_STEPS ** 2`` in all), so a lazy dataset is never read whole.
    Values outside the sample's range, in steps the sample skipped, are drawn
    in the colormap's end colors.
    """
    bounds = da.attrs.get("actual_range")
    try:
        low, high = (float(b) for b in np.asarray(bounds).ravel())
    except (TypeError, ValueError):
        pass
    else:
        if math.isfinite(low) and math.isfinite(high) and low < high:
            return low, high
    # Shorter dimensions first, so what they leave of each budget goes to longer ones.
    combos = max(1, min(max_cells, RANGE_STEPS**2))
    picks = {}
    steps = 1
    order = sorted(sliced, key=lambda d: int(da.sizes[d]))
    for i, dim in enumerate(order):
        n = int(da.sizes[dim])
        count = min(n, RANGE_STEPS, max(1, int(combos ** (1 / (len(order) - i)))))
        picks[dim] = sorted({round(j * (n - 1) / max(count - 1, 1)) for j in range(count)})
        steps *= len(picks[dim])
        combos = max(1, combos // max(count, 1))
    budget = max(1, max_cells // steps)
    strides = {}
    order = sorted(plotted, key=lambda d: int(da.sizes[d]))
    for i, dim in enumerate(order):
        n = int(da.sizes[dim])
        target = max(1, int(budget ** (1 / (len(order) - i))))
        stride = max(1, math.ceil(n / target))
        strides[dim] = slice(None, None, stride)
        budget = max(1, budget // max(1, math.ceil(n / stride)))
    sample = da.isel({**picks, **strides})
    return _finite_range(sample.values)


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
        self._positions: dict[str, t.Any] = {}
        self._positions_key: tuple | None = None
        self._slices: SliceState | None = None
        self._skipped: str | None = None
        self._dmap: t.Any = None
        self._frame_stream: t.Any = None
        self._callbacks: weakref.WeakSet[t.Any] = weakref.WeakSet()
        super().__init__(**params)

    check_spec = staticmethod(check_grid)
    spec_fields = staticmethod(grid_fields)
    default_spec = staticmethod(grid_default)

    def _plan_view(self, spec, source, schema):
        def build(q, ds):
            if ds is None:
                raise ValueError(
                    "Views/Grid requires a gridded input (xarray Dataset, DataArray, or a Queryable "
                    "implementing to_dataset())."
                )
            self._last_dataset = ds
            self._last_spec = spec
            self._last_frame = None
            return self._build_grid_pane(spec, ds)

        return queryable_dataset, build

    def _build_grid_pane(self, spec: dict[str, t.Any], ds: t.Any) -> t.Any:
        try:
            import holoviews as hv
        except ImportError as exc:
            raise ImportError("Views/Grid requires holoviews (`pip install holoviews`).") from exc

        self._hv_obj = None
        self._slices = None
        self._skipped = None
        if "bokeh" not in hv.Store.renderers:
            hv.extension("bokeh", logo=False)
        hv.Store.set_current_backend("bokeh")
        self._masks.clear()
        self._mask_tags = []
        self._callbacks = weakref.WeakSet()
        da, var, x, y = _resolve_axes(ds, spec)
        if any(da.sizes[d] == 0 for d in da.dims):
            from panel_flowdash.ui.text import markdown_pane

            return markdown_pane("No gridded cells match the active filters.")

        kind = spec.get("kind", "auto")
        two_d = bool(y and y in da.dims and x and x in da.dims and kind != "line")
        if not two_d and not (x and x in da.dims):
            raise ValueError(f"Cannot plot variable {var!r} with dimensions {list(da.dims)}.")
        plotted = [x, y] if two_d else [x]
        key = (var, x, y, repr(sorted((spec.get("slices") or {}).items())))
        if key != self._positions_key:
            self._positions, self._positions_key = {}, key
        slices = spec.get("slices") or {}
        others = [str(d) for d in da.dims if str(d) not in plotted]
        index = {}
        for dim in others:
            if dim in self._positions:
                index[dim] = _start_index(da, dim, self._positions[dim])
            elif dim in slices:
                index[dim] = _start_index(da, dim, slices[dim])
            else:
                index[dim] = 0
        state = self._slices = SliceState(da, others, index)
        sliders = [d for d in others if state.size(d) > 1]

        max_cells = max(1, min(int(spec.get("max_cells") or DEFAULT_MAX_CELLS), MAX_GRID_CELLS))
        frame_spec = {
            "var": var,
            "x": x,
            "y": y if two_d else None,
            "kind": kind if two_d else "line",
            "cmap": spec.get("cmap") or "viridis",
            "colorbar": bool(spec.get("colorbar", True)),
            "title": spec.get("title") or str(da.attrs.get("long_name") or var),
            "max_cells": max_cells,
            "range": tuple(spec["clim"]) if spec.get("clim") is not None and two_d else None,
        }
        self._frame_spec = frame_spec
        element, kind, x_vals, y_vals, values = self._frame(state.da.isel(state.index))
        if sliders and frame_spec["range"] is None:
            # One range for every step, so colors and the line's axis compare across steps.
            ranges = [
                r
                for r in (shared_range(da, sliders, plotted, max_cells), _finite_range(values))
                if r is not None
            ]
            if ranges:
                frame_spec["range"] = (min(r[0] for r in ranges), max(r[1] for r in ranges))
        self._fields = {x, var} | ({y} if two_d else set())
        self._region = BoxAnnotation(
            fill_alpha=0, line_color="#3785db", line_width=2, visible=False
        )
        region = self._region
        args = {"x": x, "y": frame_spec["y"], "variable": var, "kind": kind}
        if kind == "contourf":
            # Contours contain polygons, not the original cell values.
            args.update(xs=np.asarray(x_vals), ys=y_vals, values=values.ravel())
        elif kind != "line":
            # The glyph holds bounds, not cell centers. Follow HoloViews' axis order.
            args.update(
                xs=element.dimension_values(0, expanded=False),
                ys=element.dimension_values(1, expanded=False),
            )
        callbacks = self._callbacks
        stepped = bool(sliders)

        def overlay(plot, _element):
            fig = plot.state
            if region in fig.center:
                return
            dim_color = fig.background_fill_color or "white"
            # Let the tile's theme background show through, so plot and footer are one surface.
            fig.background_fill_color = None
            fig.border_fill_color = None
            # Each mask's callback owns this figure's ranges and color mapper.
            mask = ColumnDataSource(
                data=dict(left=[], right=[], bottom=[], top=[], alpha=[]), tags=self._mask_tags
            )
            self._masks.add(mask)
            update = selection_callback(
                pn.state.curdoc,
                control=mask,
                source=plot.handles["source"],
                glyph=plot.handles["glyph"],
                xrange=fig.x_range,
                yrange=fig.y_range,
                mapper=plot.handles.get("color_mapper") if spec.get("clim") is None else None,
                **args,
            )
            callbacks.add(update)
            mask.js_on_change("tags", update)
            if stepped:
                # A new slice replaces the cell values the masks were computed from.
                plot.handles["source"].js_on_change("data", update)
            fig.quad(
                source=mask,
                left="left",
                right="right",
                bottom="bottom",
                top="top",
                fill_color=dim_color,
                fill_alpha="alpha",
                line_alpha=0,
            )
            fig.add_layout(region)
            fig.js_on_event(DocumentReady, update)

        self._overlay = overlay
        element = self._hv_obj = self._style(element)
        frames = {0: element}
        ref = weakref.ref(self)

        def frame(step: int = 0):
            if step not in frames and (view := ref()) is not None:
                frames.clear()
                frames[step] = view._style(view._frame(state.da.isel(state.index))[0])
                view._hv_obj = frames[step]
            return frames.get(step, element)

        stream = self._frame_stream = hv.streams.Stream.define("GridStep", step=0)()
        dmap = self._dmap = hv.DynamicMap(frame, streams=[stream])
        # Selections name their dimensions after the frame shown last, before any plot draws one.
        dmap[()]
        stream_type = hv.streams.BoundsXY if two_d else hv.streams.BoundsX
        if isinstance(self._stream, stream_type) and self._last_axes == (x, y):
            self._stream.source = dmap
        else:
            self._last_axes = (x, y)
            self._stream = stream_type(source=dmap)
            self._link = link_selection(
                self,
                self._stream,
                element=dmap,
                debounce=self.debounce,
                link=self._link,
                source=self.node_id,
            )
            self._stream.add_subscriber(self._draw_region)
        self._draw_region()
        plot = pn.ui.HoloViews(dmap, sizing_mode="stretch_both", margin=0)
        controls = [self._slider(state, dim) for dim in sliders]
        caption = self._caption(state, sliders)
        if not controls and not caption:
            return plot
        from panel_flowdash.ui.text import text_typography
        from panel_flowdash.ui.tokens import m

        footer = []
        if controls:
            footer.append(
                pn.ui.FlexBox(
                    *controls,
                    flex_wrap="wrap",
                    gap="0 16px",
                    sizing_mode="stretch_width",
                    # Reserve the row before the sliders mount: a plot already laid out
                    # at the full height keeps its axes there when the row appears.
                    min_height=SLIDER_ROW_HEIGHT,
                    margin=m(0, 3),
                    css_classes=["fd-grid-slices"],
                )
            )
        if caption:
            footer.append(
                text_typography(
                    caption,
                    variant="caption",
                    color="text.secondary",
                    sizing_mode="stretch_width",
                    min_height=CAPTION_ROW_HEIGHT,
                    margin=m(0, 3),
                    css_classes=["fd-grid-note"],
                )
            )
        footer[-1].margin = m(0, 3, b=3)
        return pn.ui.Column(plot, *footer, sizing_mode="stretch_both", margin=0)

    def _frame(self, da: t.Any) -> tuple[t.Any, str, t.Any, t.Any, t.Any]:
        import holoviews as hv

        fs = self._frame_spec
        x, y, var, kind = fs["x"], fs["y"], fs["var"], fs["kind"]
        y_vals = None
        if y is not None:
            total = int(da.sizes[x]) * int(da.sizes[y])
            stride = _stride_2d(int(da.sizes[x]), int(da.sizes[y]), fs["max_cells"])
            da = _coarsen_2d(da, x, y, fs["max_cells"])
            x_vals = da.coords[x].values if x in da.coords else list(range(da.sizes[x]))
            y_vals = da.coords[y].values if y in da.coords else list(range(da.sizes[y]))
            shown = int(da.sizes[x]) * int(da.sizes[y])
            if kind == "auto":
                kind = (
                    "image"
                    if _regular_spacing(x_vals) and _regular_spacing(y_vals)
                    else "quadmesh"
                )
            cls = hv.Image if kind == "image" else hv.QuadMesh
            values = da.transpose(y, x).values
            element = cls((x_vals, y_vals, values), kdims=[x, y], vdims=[var])
            if kind == "contourf":
                from holoviews.operation import contours

                element = contours(element, filled=True)
            element = element.opts(cmap=fs["cmap"], colorbar=fs["colorbar"])
        else:
            total = int(da.sizes[x])
            stride = 1
            if total > fs["max_cells"]:
                stride = max(1, math.ceil(total / fs["max_cells"]))
                da = da.isel({x: slice(None, None, stride)})
            x_vals = da.coords[x].values if x in da.coords else list(range(da.sizes[x]))
            shown = int(da.sizes[x])
            kind = "line"
            values = da.values
            element = hv.Curve((x_vals, values), kdims=[x], vdims=[var])
        self._skipped = skipped_note(stride, shown, total, line=y is None)
        if kind == "contourf":
            for update in list(self._callbacks):
                update.args = {**update.args, "values": values.ravel()}
        return element, kind, x_vals, y_vals, values

    def _style(self, element: t.Any) -> t.Any:
        fs = self._frame_spec
        if fs["range"] is not None:
            low, high = fs["range"]
            if fs["y"] is None:
                pad = (high - low) * 0.05 or 0.5
                element = element.opts(ylim=(low - pad, high + pad))
            else:
                element = element.opts(clim=(low, high))
        return element.opts(
            title=fs["title"],
            responsive=True,
            tools=["hover", "box_select"],
            hooks=[self._overlay],
        )

    def _slider(self, state: SliceState, dim: str) -> t.Any:
        labels: dict[str, int] = {}
        for i in range(state.size(dim)):
            label = state.label(dim, i)
            base, k = label, i + 1
            while label in labels:
                label = f"{base} ({k})"
                k += 1
            labels[label] = i
        slider = pn.ui.DiscreteSlider(
            label=dim,
            options=labels,
            value=state.index[dim],
            size="small",
            sizing_mode="stretch_width",
            min_width=180,
            styles={"flex": "1 1 180px"},
            margin=0,
        )
        ref = weakref.ref(self)

        def moved(event: param.parameterized.Event) -> None:
            if (view := ref()) is not None:
                view._step(state, dim, event.new)

        slider.param.watch(moved, "value_throttled")
        return slider

    def _step(self, state: SliceState, dim: str, i: t.Any) -> None:
        if state is not self._slices or i is None or state.index.get(dim) == i:
            return
        state.index[dim] = int(i)
        self._positions[dim] = state.position(dim)
        self._frame_stream.event(step=self._frame_stream.step + 1)
        # Drawn plots already fetched the frame; an undrawn view reads it for exports.
        self._dmap[()]

    def _caption(self, state: SliceState | None, sliders: list[str]) -> str:
        fixed = [f"{dim} {state.label(dim)}" for dim in state.dims if dim not in sliders]
        parts = [", ".join(fixed)] if fixed else []
        if self._skipped:
            parts.append(self._skipped)
        return ". ".join(parts)

    def shown_slice(self) -> str:
        """Name the slice the view draws, e.g. ``"time 2020-01-03, level 850 hPa"``."""
        return "" if self._slices is None else self._slices.describe()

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
        self._mask_tags = [
            p.to_dict() for p in predicates if self._fields.issuperset(p.fields)
        ] + [dict(p.to_dict(), filter=True) for p in filters if self._fields.issuperset(p.fields)]
        for mask in self._masks:
            mask.tags = self._mask_tags
        return {
            field: f"no displayed coordinate or variable {field!r}"
            for p in (*predicates, *filters)
            for field in p.fields
            if field not in self._fields
        }

    def _summary(self, spec: dict[str, t.Any], frame: t.Any) -> str:
        ds = self._last_dataset
        if ds is None:
            return "Grid view"
        var = spec.get("variable") or (next(iter(ds.data_vars), "") if ds.data_vars else "")
        dims = ", ".join(f"{k}={v}" for k, v in ds.sizes.items())
        text = f"Grid {var} ({dims})" if var else f"Grid ({dims})"
        if shown := self.shown_slice():
            text += f" at {shown}"
        if self._skipped:
            text += f"; {self._skipped[0].lower()}{self._skipped[1:]}"
        return text

    def __export__(self, ctx: t.Any) -> t.Any:
        """Export the gridded HoloViews plot as a static image via matplotlib."""
        if self._error:
            return ctx.failed()
        if self._hv_obj is None:
            return None
        from panel_flowdash.export.build import _ViewReader

        block = _ViewReader._holoviews(self._hv_obj, dpi=ctx.dpi)
        block.node = ctx.node
        notes = [f"At {shown}" if (shown := self.shown_slice()) else "", self._skipped or ""]
        caption = ". ".join(filter(None, notes))
        if caption and hasattr(block, "caption"):
            block.caption = f"{caption}."
        return block


__all__ = [
    "DEFAULT_MAX_CELLS",
    "GRID_CMAPS",
    "GRID_ID",
    "GRID_KINDS",
    "GRID_OPTIONS",
    "GRID_SETTINGS",
    "MAX_GRID_CELLS",
    "Grid",
    "check_grid",
    "grid_default",
    "grid_fields",
]
