"""Resident columns and selection overlays for DeckGL's DatashaderLayer."""

from __future__ import annotations

import base64
import gc
import math
import os
import threading
import weakref
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache, reduce
from operator import and_
from pathlib import Path
from types import MappingProxyType

import narwhals as nw
import numpy as np
import pandas as pd
import panel as pn

from panel_flowdash.geometry import Box, Circle, simplify_lasso
from panel_flowdash.projection import Projection
from panel_flowdash.queryable import (
    NarwhalsQueryable,
    Predicate,
    _unwrap_scalar,
    queryable_frame,
    shared_key,
)
from panel_flowdash.selection import Selection, from_geometry
from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.tile import VIEW_HEADING_CLASS, VIEW_HEADING_STYLESHEET
from panel_flowdash.ui.tokens import TYPE, m, px
from panel_flowdash.value_text import is_finite_number

try:
    import datashader_rs as ds
    from datashader_rs.server import AggregateRequest

    # panel.ui.DeckGL does not expose layer modules or binary channels.
    from panel_deckgl import DeckGL
except ModuleNotFoundError as exc:
    if exc.name not in ("datashader_rs", "panel_deckgl"):
        raise
    raise ImportError("Install panel-flowdash[points] to use DatashaderLayer.") from None

# Leave room for the rest of the document in Panel's initial WebSocket message.
_CLIENT_BYTES = 16 << 20
_COLUMN_BYTES = 4 << 30
# Server aggregates hold up to this many cells (pixels x categories), at most this many a side.
_AGGREGATE_CELLS = 16_777_216
_AGGREGATE_SIDE = 16384
# datashader-js's default max_server_pixels.
_LAYER_PIXELS = 4_000_000


def _column_budget():
    """Return the column cap, which the host may raise, e.g. for a month of AIS positions."""
    value = os.environ.get("FLOWDASH_DATASHADER_MAX_BYTES", "")
    if not value.strip():
        return _COLUMN_BYTES
    try:
        parsed = float(value)
    except ValueError:
        parsed = math.nan
    if not math.isfinite(parsed) or parsed < 1:
        raise ValueError("FLOWDASH_DATASHADER_MAX_BYTES must be a positive number of bytes.")
    return int(parsed)


_COLORS = (
    "#38bdf8",
    "#fb923c",
    "#4ade80",
    "#e879f9",
    "#facc15",
    "#f87171",
    "#2dd4bf",
    "#a78bfa",
    "#f472b6",
    "#a3e635",
    "#818cf8",
    "#fcd34d",
)


def _pixel_cap(ncats):
    return _AGGREGATE_CELLS // max(1, ncats)


def _capped_size(w, h, ncats):
    """Return the largest aggregate size inside the budget with roughly the aspect of w x h.

    The layer stretches the frame over the viewport, so an over-budget view, e.g. a
    maximised categorical map at devicePixelRatio 2, draws softer instead of blank.
    """
    if w <= 0 or h <= 0:
        raise ValueError("Point aggregate needs a positive width and height.")
    cap = _pixel_cap(ncats)
    scale = min(1.0, math.sqrt(cap / (w * h)), _AGGREGATE_SIDE / w, _AGGREGATE_SIDE / h)
    if scale == 1.0:
        return w, h
    cw, ch = max(1, int(w * scale)), max(1, int(h * scale))
    while cw * ch > cap:
        if cw >= ch:
            cw -= 1
        else:
            ch -= 1
    return cw, ch


def _module_url(source: bytes) -> str:
    return "data:text/javascript;base64," + base64.b64encode(source).decode("ascii")


@lru_cache(maxsize=1)
def _layer_module(bundle: str) -> str:
    # Only the host chooses executable code, never a saved dashboard or a layer spec.
    if not bundle:
        raise ValueError(
            "Set FLOWDASH_DATASHADER_BUNDLE to datashader-js's datashader-deckgl-wasm.min.mjs."
        )
    try:
        source = Path(bundle).read_bytes()
    except OSError:
        raise ValueError("FLOWDASH_DATASHADER_BUNDLE could not be read.") from None
    url = _module_url(source)
    adapter = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
    return _module_url(adapter.replace("datashader-js/deckgl", url).encode())


def _mercator(lon, lat, chunk=1 << 22):
    """Project in float64 a chunk at a time, keeping float32 inputs float32 without a full float64 copy.

    NumPy releases the GIL in its ufuncs, so the chunks run on a thread each.
    """
    radius = 6378137.0
    dtype = np.result_type(lon, lat, np.float32)
    x, y = np.empty(len(lon), dtype), np.empty(len(lat), dtype)

    def project(start):
        rows = slice(start, start + chunk)
        x[rows] = np.radians(lon[rows], dtype=np.float64) * radius
        clipped = np.clip(lat[rows].astype(np.float64), -85.051129, 85.051129)
        y[rows] = np.log(np.tan(np.radians(90 + clipped) / 2)) * radius

    starts = range(0, len(lon), chunk)
    if len(starts) > 1:
        with ThreadPoolExecutor(min(len(starts), os.cpu_count() or 1)) as pool:
            list(pool.map(project, starts))
    else:
        for start in starts:
            project(start)
    return x, y


def _coordinate_dtype(*dtypes):
    """Return float32 only when every coordinate is float32: the spatial index needs one dtype."""
    return np.float32 if all(d == np.float32 for d in dtypes) else np.float64


def _category_codes(series, categories=None):
    """Return sorted labels and int32 codes, -1 where missing, as `pd.Categorical` would.

    An Enum, or a column whose *categories* are given, keeps that order instead. Arrow
    encodes strings without a Python object per row, which matters at 100M+ points.
    """
    if categories is None and isinstance(series.dtype, nw.Enum):
        categories = series.dtype.categories
    try:
        import pyarrow as pa
        import pyarrow.compute as pc

        native = series.to_arrow()
    except (ImportError, NotImplementedError):
        values = pd.Categorical(series.to_numpy())
        if categories is not None:
            declared = [c for c in categories if c in values.categories]
            rest = [c for c in values.categories if c not in set(declared)]
            values = values.reorder_categories(declared + rest)
        return values.categories, values.codes.astype(np.int32)
    if not pa.types.is_dictionary(native.type):
        native = pc.dictionary_encode(native)
    chunks = (
        native.unify_dictionaries().chunks if isinstance(native, pa.ChunkedArray) else [native]
    )
    if not chunks:
        return pd.Index([]), np.empty(0, np.int32)
    indices = np.concatenate(
        [c.indices.cast(pa.int32()).fill_null(-1).to_numpy(zero_copy_only=False) for c in chunks]
    )
    dictionary = pd.Index(chunks[0].dictionary.to_pylist())
    used = np.flatnonzero(np.bincount(indices[indices >= 0], minlength=len(dictionary)))
    # Arrow keeps a float NaN, or a null in the dictionary itself, as a value: both are missing.
    used = used[~pd.isna(dictionary[used])]
    if categories is None:
        order = used[dictionary[used].argsort()]
    else:
        rank = pd.Index(list(categories)).get_indexer(dictionary[used])
        order = used[np.argsort(np.where(rank < 0, len(categories), rank), kind="stable")]
    # The extra last entry maps the -1 of a missing value to -1.
    remap = np.full(len(dictionary) + 1, -1, np.int32)
    remap[order] = np.arange(len(order), dtype=np.int32)
    return dictionary[order], np.ascontiguousarray(remap[indices])


def _cartesian_state(x, y):
    valid = np.isfinite(x) & np.isfinite(y)
    if not valid.any():
        return {"target": [0, 0, 0], "zoom": 0}
    x, y = x[valid], y[valid]
    span = max(np.ptp(x) / 400, np.ptp(y) / 240)
    return {
        "target": [float(x.min() + x.max()) / 2, float(y.min() + y.max()) / 2, 0],
        "zoom": -math.log2(span) if span else 0,
    }


def _finite_pair(values):
    if (
        not isinstance(values, (list, tuple))
        or len(values) != 2
        or not all(map(is_finite_number, values))
    ):
        raise ValueError("Expected two finite coordinates.")
    return tuple(values)


def _range_tests(p):
    lo, hi = p.values
    if lo is not None:
        yield {
            "where": p.field,
            "op": "ge" if p.closed in ("both", "left") else "gt",
            "args": [lo],
        }
    if hi is not None:
        yield {
            "where": p.field,
            "op": "le" if p.closed in ("both", "right") else "lt",
            "args": [hi],
        }


class PointColumns:
    """The resident columns, index and aggregation service of one point source.

    They are read-only once built, so every session and map showing the same data shares
    one copy; selections live in each map's `PointData`. The spatial index is in source
    units so a lasso means the same thing in SQL.
    """

    def __init__(self, frame, position, layer, *, schema_columns=None, categories=None):
        if missing := set(position) - set(frame.columns):
            raise ValueError(f"Missing point coordinates: {', '.join(sorted(missing))}.")
        self.schema_columns = frozenset(
            frame.columns if schema_columns is None else schema_columns
        )
        schema = NarwhalsQueryable(frame).schema()
        # Predicates only need the schema, inferred from the values above; an empty slice
        # doesn't keep the rows alive.
        self.queryable = NarwhalsQueryable(frame.head(0))
        self.queryable._schema_cache = schema
        self.position = position
        self.cartesian = layer.get("coordinates") == "cartesian"
        self.key = layer.get("key")
        self.category = layer.get("category")
        self.length = len(frame)
        self.columns = {}
        self.labels = {}
        temporal = set()
        self.categories = ()
        dtypes = frame.schema
        coordinate_dtype = _coordinate_dtype(
            *(np.float32 if dtypes[f] == nw.Float32 else np.float64 for f in position)
        )
        for name in frame.columns:
            kind = schema[name].kind
            if name == self.category or (
                name not in position and kind not in ("integer", "number", "date", "datetime")
            ):
                self.labels[name], col = _category_codes(frame[name], (categories or {}).get(name))
                self.columns[name] = col
                continue
            col = frame[name].to_numpy()
            if name in position:
                # Float32 sources stay float32: the index and the aggregation accept both.
                col = np.ascontiguousarray(col, dtype=coordinate_dtype)
            elif kind in ("date", "datetime"):
                temporal.add(name)
                if col.dtype.kind != "M":
                    col = pd.to_datetime(col).to_numpy()
                col = col.astype("datetime64[ns]", copy=False).view(np.int64)
            elif col.dtype.kind not in "iuf":
                self.labels[name], col = _category_codes(frame[name])
            self.columns[name] = np.ascontiguousarray(col)
        self.temporal = frozenset(temporal)
        lon, lat = (self.columns[f] for f in position)
        # The resident columns replace the collected frame, which would double the memory.
        # This view of one of them only gives the view's summary its row count.
        self.frame = nw.from_native(pd.DataFrame({position[0]: lon}, copy=False), eager_only=True)
        self.index = ds.SpatialIndex(lon, lat)
        self.attributes = {"x": lon, "y": lat}
        categories = {}
        if self.category and len(frame):
            self.categories = tuple(self.labels[self.category].tolist())
            if not 1 <= len(self.categories) <= len(_COLORS):
                raise ValueError(f"DatashaderLayer needs 1 to {len(_COLORS)} distinct categories.")
            codes = self.columns[self.category]
            self.attributes["cat"] = codes
            categories["cat"] = pd.Categorical.from_codes(codes, categories=self.categories)
        # The browser layer reads float64 coordinates.
        size = sum(col.nbytes for col in self.attributes.values()) + 4 * len(frame) * sum(
            col.dtype == np.float32 for col in (lon, lat)
        )
        mode = layer.get("mode", "auto")
        if mode == "resident" and size > _CLIENT_BYTES:
            raise ValueError("Points exceed the browser memory cap. Use auto or server mode.")
        self.server = mode == "server" or size > _CLIENT_BYTES
        self.service = None
        if not self.server:
            self.attributes.update(x=lon.astype(np.float64), y=lat.astype(np.float64))
        else:
            coords = (lon, lat) if self.cartesian else _mercator(lon, lat)
            self.service = ds.AggregationService(*coords, categories)
        for col in (*self.columns.values(), *self.attributes.values()):
            col.flags.writeable = False
        self.columns = MappingProxyType(self.columns)
        self.labels = MappingProxyType(self.labels)
        self.attributes = MappingProxyType(self.attributes)
        self._frozen = True

    def __setattr__(self, name, value):
        if getattr(self, "_frozen", False):
            raise AttributeError("Point columns are shared between maps and read-only.")
        super().__setattr__(name, value)

    def _select(self, predicates):
        tests = []
        bounds = {}
        for p in predicates:
            if p.field in self.temporal:
                values = tuple(pd.Timestamp(v).value if v is not None else None for v in p.values)
                p = replace(p, values=values)
                tests.append({"where": p.field, "op": "gt", "args": [pd.NaT.value]})
            if p.op == "within":
                if p.fields != self.position:
                    raise ValueError("The lasso must use the map's coordinate fields.")
                shape = p.values[0]
                if isinstance(shape, Box):
                    tests.append({"box": [shape.x0, shape.x1, shape.y0, shape.y1]})
                elif isinstance(shape, Circle):
                    tests.append({"radius": [shape.x, shape.y, shape.radius]})
                elif hasattr(ds.AggregationService, "select_predicates"):
                    # Releases with predicate support can match SQL ST_Contains on edges.
                    words = self.index.select_polygon(shape.rings, strict=True)
                    tests.append({"rows": ds.Selection.from_words(self.length, words)})
                else:
                    tests.append({"polygon": shape.rings})
            elif p.op == "range":
                if p.field in self.labels:
                    raise ValueError("Point ranges need numeric columns.")
                if (
                    p.field in self.position
                    and p.field not in bounds
                    and p.closed == "both"
                    and None not in p.values
                ):
                    bounds[p.field] = p
                else:
                    tests.extend(_range_tests(p))
            elif p.op in ("lt", "le", "gt", "ge") and p.field not in self.labels:
                tests.append({"where": p.field, "op": p.op, "args": list(p.values)})
            elif p.op in ("in", "eq"):
                members = p.values
                if p.field in self.labels:
                    members = [
                        i for i in self.labels[p.field].get_indexer(members).tolist() if i >= 0
                    ]
                if self.columns[p.field].dtype.kind == "f":
                    # Core's membership operation only accepts integer members.
                    tests.append(
                        {
                            "or": [
                                {"where": p.field, "op": "between", "args": [v, v]}
                                for v in members
                            ]
                        }
                    )
                else:
                    tests.append({"where": p.field, "op": "in", "args": list(members)})
            else:
                raise ValueError(f"Point highlights do not support {p.op!r}.")
        if len(bounds) == 2:
            x, y = self.position
            tests.append({"box": [*bounds[x].values, *bounds[y].values]})
        elif bounds:
            tests.extend(_range_tests(next(iter(bounds.values()))))
        return ds.query({"and": tests}, dict(self.columns), index=self.index)

    def click(self, lon, lat, zoom, source):
        """Return None for malformed clicks, distinct from a click that clears the selection."""
        if not all(map(is_finite_number, (lon, lat, zoom))) or not -50 <= zoom <= 50:
            return None
        x, y = self.position
        if self.key:
            rows = self.index.nearest(lon, lat, 1)
            if not len(rows):
                return Selection(source=source)
            (value,) = self.key_values(rows[:1])
            if value is None or (isinstance(value, float) and not math.isfinite(value)):
                return Selection(source=source)
            return Selection((Predicate(self.key, "in", (value,)),), source)
        if self.cartesian:
            dx = dy = 0.5 / 2**zoom
        else:
            dx = 180 / (512 * 2**zoom)
            dy = dx * math.cos(math.radians(lat))
        return from_geometry(
            {
                "type": "tap",
                "bin": {"x0": lon - dx, "x1": lon + dx, "y0": lat - dy, "y1": lat + dy},
            },
            x,
            y,
            source=source,
        )

    def key_values(self, rows):
        """Return the key column's values in *rows* from the resident columns."""
        codes = self.columns[self.key][np.asarray(rows, dtype=np.int64)]
        if self.key in self.labels:
            labels = self.labels[self.key]
            return [None if code < 0 else _unwrap_scalar(labels[code]) for code in codes]
        if self.key in self.temporal:
            codes = codes.view("datetime64[ns]")
        return [_unwrap_scalar(value) for value in codes]

    def geometry(self, msg, source):
        x, y = self.position
        g = msg.get("geometry")
        if not isinstance(g, dict) or g.get("type") not in ("box", "polygon"):
            return Selection(source=source)
        try:
            if g["type"] == "box":
                return Selection(
                    (
                        Predicate(x, "range", sorted(_finite_pair(g["x_range"]))),
                        Predicate(y, "range", sorted(_finite_pair(g["y_range"]))),
                    ),
                    source,
                )
            west, south, east, north = msg["bounds"]
            shape = simplify_lasso(
                g["polygon"],
                _finite_pair((west, east)),
                _finite_pair((south, north)),
                *_finite_pair(msg["size"]),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return Selection(source=source)
        if shape is None:
            return Selection(source=source)
        return Selection((Predicate(x, "within", (shape,), y=y),), source)


class PointData:
    """One map's selections over shared, read-only `PointColumns`.

    Given a frame rather than *points*, it builds columns of its own. Attributes it
    doesn't have are read from the columns.
    """

    def __init__(self, *args, points=None, **kwargs):
        self.points = PointColumns(*args, **kwargs) if points is None else points
        self.cache = {}
        self.mask = None

    def __getattr__(self, name):
        if name == "points":
            raise AttributeError(name)
        return getattr(self.points, name)

    def __setattr__(self, name, value):
        # Setting one here would hide the shared value from this map only.
        points = self.__dict__.get("points")
        if points is not None and name in vars(points):
            raise AttributeError(f"{name!r} belongs to the shared point columns.")
        super().__setattr__(name, value)

    def highlight(self, selections):
        """Re-evaluate only changed brushes, evicting cleared or superseded masks."""
        cache, errors = {}, {}
        for selection in selections:
            if not selection.predicates or selection.unsupported or selection.index is not None:
                continue
            if selection in self.cache:
                cache[selection] = self.cache[selection]
                continue
            missing = set(selection.fields) - self.columns.keys()
            if missing:
                for field in missing:
                    errors[field] = (
                        f"Include {field!r} in selectionFields to highlight it."
                        if field in self.schema_columns
                        else f"its data has no column {field!r}"
                    )
                continue
            prepared, skipped = self.queryable._prepare_predicates(selection.predicates)
            if skipped:
                errors.update({e.column: e.reason for e in skipped})
                continue
            try:
                cache[selection] = self._select([p for p, _ in prepared])
            except (TypeError, ValueError, OverflowError) as exc:
                errors[selection.fields[0]] = str(exc)
        if self.cache.keys() != cache.keys():
            self.cache = cache
            self.mask = reduce(and_, cache.values()) if cache else None
        return errors

    def aggregate(self, request, overlay):
        """Answer the layer's viewport request, never a client-supplied data query."""
        if overlay and self.mask is None:
            raise ValueError("No active selection for overlay.")
        w, h = _capped_size(int(request["width"]), int(request["height"]), len(self.categories))
        req = AggregateRequest(
            x_range=_finite_pair(request["x_range"]),
            y_range=_finite_pair(request["y_range"]),
            width=w,
            height=h,
            id=int(request["id"]),
            reduction="count_cat" if self.categories else "count",
            column="cat" if self.categories else None,
            summary="predominance" if self.categories else None,
        )
        if not overlay or hasattr(self.service, "handle_overlay"):
            return self.service.handle(req, mask=self.mask if overlay else None)
        # datashader-rs 0.1.0 accepts core Selection directly in the reductions,
        # but AggregationService.handle(mask=...) still expects a dense bool array.
        xy = self.service.x, self.service.y
        canvas = req.x_range, req.y_range, w, h
        if self.categories:
            counts = ds.points_count_cat(
                *xy,
                *self.service.category_codes("cat"),
                *canvas,
                parallel=True,
                selection=self.mask,
            )
        else:
            counts = ds.points_aggregate(*xy, *canvas, "count", parallel=True, selection=self.mask)
        return self.service.encode(counts, req)


class _PointStore:
    """The `PointColumns` of declared shared data, one per key, alive while a map uses them.

    Together they stay within the column budget; a map whose data doesn't fit while
    others are open is refused rather than evicting theirs.
    """

    def __init__(self):
        # Reentrant: a closed map's columns can be collected, and their finalizer call
        # `_release`, during any allocation made while this thread holds the lock.
        self._lock = threading.RLock()
        self._live = weakref.WeakValueDictionary()
        self._building = {}
        self.reserved = 0

    def _reserve(self, nbytes, budget):
        for attempt in range(2):
            with self._lock:
                if self.reserved + nbytes <= budget:
                    self.reserved += nbytes
                    return
            if not attempt:
                # Maps closed with their session may still await the cycle collector.
                gc.collect()
        raise ValueError(
            "Point columns of the maps already open fill the memory cap. Close some, "
            "filter the source or project fewer columns."
        )

    def _release(self, nbytes):
        with self._lock:
            self.reserved -= nbytes

    def get(self, key, build, budget):
        """Return the live columns for *key*, or those `build(reserve)` makes, once per key.

        *build* calls `reserve(nbytes)` with the bytes it will hold before building them.
        Maps waiting on another session's build get its exception too, even one specific
        to that session; the next map to open builds again.
        """
        with self._lock:
            points = self._live.get(key)
            if points is not None:
                return points
            future = self._building.get(key)
            owner = future is None
            if owner:
                future = self._building[key] = Future()
        if not owner:
            return future.result()
        held = 0

        def reserve(nbytes):
            nonlocal held
            if nbytes > held:
                self._reserve(nbytes - held, budget)
                held = nbytes

        try:
            points = build(reserve)
        except BaseException as exc:
            self._release(held)
            with self._lock:
                del self._building[key]
            future.set_exception(exc)
            raise
        weakref.finalize(points, self._release, held)
        with self._lock:
            self._live[key] = points
            del self._building[key]
        future.set_result(points)
        return points


_store = _PointStore()


def _share_key(view, columns, position, layer, schema, enums):
    """Return what identifies the columns a map would build, or None when not shared."""
    declared = shared_key(view.data)
    if declared is None:
        return None
    # Equal values of different types, e.g. 1 and True, are kept apart.
    filters = frozenset((p, tuple(map(type, p.values))) for p in view._effective_predicates())
    key = (
        declared,
        filters,
        tuple(columns),
        tuple(position),
        tuple((k, layer.get(k)) for k in ("mode", "coordinates", "key", "category")),
        tuple((name, meta.dtype, meta.kind) for name, meta in schema.items()),
        tuple(sorted((name, tuple(values)) for name, values in enums.items())),
    )
    try:
        hash(key)
    except TypeError:
        return None
    return key


class _PointPane(DeckGL):
    """Use the deck.gl runtime FlowDash already loaded for ordinary maps."""

    def _get_properties(self, doc):
        props = super()._get_properties(doc)
        source = Path(__file__).with_name("_points_pane.js").read_text(encoding="utf-8")
        props.update(esm=source, bundle=None, css_bundle=None, importmap={})
        return props


# Keep panel-deckgl's typed binary sources instead of Panel's auto-generated model.
_PointPane._data_model = DeckGL._data_model


class PointMap:
    """One channel and one column cache for the lifetime of a map pane."""

    @staticmethod
    def reader(view, spec, queryable, schema):
        from panel_flowdash.views.base import ChartView
        from panel_flowdash.views.deckgl import deckgl_fields, position_columns

        layer = spec["layers"][0]
        fields = deckgl_fields(spec)
        position = position_columns(spec)
        meta = schema.get(position[0])
        projection = meta.attrs.get("projection") if meta else None
        projected = isinstance(projection, Projection) and projection.position == position
        if projected:
            if "key" in layer and layer["key"] != projection.key:
                raise ValueError(f"Use the projection's row key {projection.key!r} or omit key.")
            layer = dict(layer, coordinates="cartesian", key=projection.key)
            fields.add(projection.key)
            if "selectionFields" not in layer:
                # Charts may be added after this map. The projection is already bounded.
                fields.update(c for c, m in schema.items() if m.kind != "other")
        elif view.editor is not None and "selectionFields" not in layer:
            for peer in view.editor._component_instances.values():
                if peer is not view and isinstance(peer, ChartView) and "selection" in peer.param:
                    fields.update(peer.spec_fields(peer.spec))
        for selection in view._linked_selections:
            fields.update(selection.fields)
        columns = [c for c in schema if c in fields]
        if not columns:
            raise ValueError("DatashaderLayer needs longitude and latitude columns.")
        # Category codes and 32-bit numbers, including float32 coordinates, need 4 bytes a row.
        # Coordinates stay float32 only when both are: the spatial index needs one dtype.
        float32_position = all(schema[c].dtype == "Float32" for c in position if c in schema)
        row_bytes = 0
        for name in columns:
            meta = schema[name]
            if name in position:
                narrow = float32_position
            else:
                narrow = meta.kind == "categorical" or meta.dtype in ("Float32", "Int32", "UInt32")
            row_bytes += 4 if narrow else 8
        budget = _column_budget()
        limit = budget // row_bytes
        over = ValueError(
            "Point columns exceed the memory cap. Filter the source or project fewer columns."
        )
        # Collecting a lazy Enum, e.g. a DuckDB ENUM, to Arrow loses its declared order.
        lazy = queryable.frame if isinstance(queryable, NarwhalsQueryable) else None
        declared = lazy.collect_schema() if isinstance(lazy, nw.LazyFrame) else {}
        enums = {c: d.categories for c, d in declared.items() if isinstance(d, nw.Enum)}

        def build(queryable, reserve):
            fetch = limit + 1
            if isinstance(queryable, NarwhalsQueryable) and queryable.is_lazy:
                # A LIMIT keeps DuckDB from reading in parallel: 4.3 rather than 0.5 seconds
                # for 153M rows. Counting first is cheap, then the whole result is read at once.
                rows = queryable.frame.select(nw.len()).collect().item()
                if rows > limit:
                    raise over
                reserve(rows * row_bytes)
                fetch = None
            frame = queryable_frame(queryable, columns=columns, limit=fetch)
            if len(frame) > limit or frame.estimated_size() > budget:
                raise over
            reserve(len(frame) * row_bytes)
            return PointColumns(
                frame, position, layer, schema_columns=set(schema), categories=enums
            )

        key = _share_key(view, columns, position, layer, schema, enums)

        def read(source):
            if key is None:
                points = build(source, lambda nbytes: None)
            else:
                points = _store.get(key, lambda reserve: build(source, reserve), budget)
            return points, position, layer, projection if projected else None

        return read

    def __init__(self, view, spec, result):
        from panel_flowdash.views.deckgl import BASEMAPS, WORLD_VIEW, WebGLGuard, fit_view_state

        module = _layer_module(os.environ.get("FLOWDASH_DATASHADER_BUNDLE", ""))
        points, position, layer, projection = result
        self.projected = projection is not None
        self.view = view
        self.data = PointData(points=points)
        self.ready = False
        # panel-material-ui's FlexBox sets each child's align-self from its own align,
        # so every control is centred here rather than through align_items.
        self.tool = pn.ui.RadioButtonGroup(
            options=["Pan", "Box", "Lasso"],
            value="Pan",
            size="small",
            align="center",
            margin=0,
            sx={"& .MuiToggleButton-root": {"py": px(2), "px": px(4)}},
        )
        self.tool.param.watch(self._tool, "value")
        clear = pn.ui.Button(label="Clear", size="small", variant="text", align="center", margin=0)
        clear.on_click(lambda _: self._publish(Selection(source=view.node_id())))
        controls = [self.tool, clear]
        for label, color in zip(self.data.categories, _COLORS, strict=False):
            chip = pn.ui.Chip(
                label=str(label),
                icon="circle",
                color="default",
                size="small",
                variant="outlined",
                align="center",
                margin=0,
                sx={
                    "& .MuiChip-icon": {
                        "color": color,
                        "fontSize": f"{TYPE['text-xs'].size} !important",
                        "ml": 1,
                    }
                },
            )
            chip.on_click(lambda _, label=label: self._legend(label))
            controls.append(chip)
        state = spec.get("initialViewState")
        if self.data.cartesian:
            spec = dict(
                spec,
                mapStyle=None,
                views=[
                    {
                        "@@type": "OrthographicView",
                        "flipY": False,
                        "controller": spec.get("controller", True),
                    }
                ],
            )
            state = _cartesian_state(*(self.data.columns[c] for c in position))
        elif not state:
            # The ordinary fit helper converts every coordinate to a Python scalar.
            step = max(1, self.data.length // 5000)
            sample = pd.DataFrame({c: self.data.columns[c][::step] for c in position})
            state = fit_view_state(spec, sample) or dict(WORLD_VIEW)
        rendered = {
            "@@type": "DatashaderLayer",
            "id": "points",
            "server": self.data.server,
            "coordinates": layer.get("coordinates", "lnglat"),
            "labels": [str(i) for i in range(len(self.data.categories))],
            "colors": list(_COLORS[: len(self.data.categories)]),
            "maxPixels": min(_LAYER_PIXELS, _pixel_cap(len(self.data.categories))),
        }
        if not self.data.server:
            rendered["data"] = {
                "length": self.data.length,
                "attributes": dict(self.data.attributes),
            }
        if view.editor is None:
            pn.extension("deckgl")
        self.pane = _PointPane(
            {
                **spec,
                "layers": [rendered],
                "mapStyle": spec.get("mapStyle", BASEMAPS["dark"]),
                "initialViewState": state,
            },
            layer_modules={"points": module},
            tooltips=False,
            css_classes=["fd-point-map"],
            margin=0,
            sizing_mode="stretch_both",
        )
        self.pane.on_layer_msg("points", self._message)
        self.pane.on_click(self._click)
        # As a view heading, the toolbar wraps before the notes floating in an untitled tile's corner.
        toolbar = pn.ui.FlexBox(
            *controls,
            gap="6px",
            align_items="center",
            margin=m(3),
            css_classes=[VIEW_HEADING_CLASS],
            stylesheets=[VIEW_HEADING_STYLESHEET],
        )
        header = [toolbar]
        if self.projected:
            header.append(text_typography(projection.note, variant="caption", margin=m(1, 3)))
        if not self.data.cartesian:
            header.append(WebGLGuard(margin=0))
        self.layout = pn.ui.Column(
            *header,
            self.pane,
            margin=0,
            sizing_mode="stretch_both",
        )

    def _publish(self, selection):
        if self.view._points is not self:
            return
        self.view.selection = selection
        # Standalone and unlinked maps do not get the dashboard callback.
        if self.view.editor is None or selection not in self.view._linked_selections:
            self.view._update_highlights()

    def _legend(self, value):
        self._publish(
            Selection((Predicate(self.data.category, "in", (value,)),), self.view.node_id())
        )

    def _click(self, event):
        coords = event.coordinate
        if self.tool.value != "Pan" or not isinstance(coords, (list, tuple)) or len(coords) < 2:
            return
        zoom = self.pane.view_state.get(
            "zoom", self.pane.object["initialViewState"].get("zoom", 0)
        )
        selection = self.data.click(*coords[:2], zoom, self.view.node_id())
        if selection is not None:
            self._publish(selection)

    def _tool(self, *_):
        tool = self.tool.value.lower() if self.tool.value != "Pan" else None
        self.pane.send_layer_msg("points", {"kind": "tool", "tool": tool})

    def _message(self, event):
        msg = event.msg
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            self.ready = True
            self._tool()
            self._send_overlay()
        elif kind == "geometry":
            selection = self.data.geometry(msg, self.view.node_id())
            if self.projected and not selection.empty:
                # Peers have the row key but usually not the projected coordinates.
                rows = self.data._select(selection.predicates).to_indices()
                values = self.data.key_values(rows)
                predicate = Predicate(self.data.key, "in", tuple(values))
                selection = Selection((predicate,), selection.source)
            self._publish(selection)
        elif kind == "aggregate" and self.data.server:
            if not isinstance(msg.get("token"), int):
                return
            reply = {"kind": "aggregate", "token": msg["token"]}
            try:
                if not isinstance(msg.get("overlay"), bool) or not isinstance(
                    msg.get("request"), dict
                ):
                    raise ValueError("Invalid aggregate request.")
                frame = self.data.aggregate(msg["request"], msg["overlay"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                event.reply({**reply, "error": str(exc)})
            else:
                event.reply(reply, [frame])

    def _send_overlay(self):
        mask = self.data.mask
        buffers = [mask.encode()] if mask is not None and not self.data.server else []
        self.pane.send_layer_msg(
            "points", {"kind": "highlight", "active": mask is not None}, buffers
        )

    def highlight(self, selections):
        own = self.view.selection
        if not own.empty and own not in selections:
            selections = (*selections, own)
        previous = frozenset(self.data.cache)
        errors = self.data.highlight(selections)
        if self.ready and previous != self.data.cache.keys():
            self._send_overlay()
        return errors
