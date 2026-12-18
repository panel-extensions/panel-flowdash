"""Optional xarray adapter for the :class:`~panel_flowdash.queryable.Queryable` protocol.

:class:`XarrayQueryable` adapts standalone :class:`xarray.Dataset` and
:class:`xarray.DataArray` objects so FlowDash's global filter bar, data ports,
and views can inspect schemas, read coordinate distinct values, push down
coordinate selections, and flatten subsets into Narwhals frames without
requiring Lumen or eagerly loading lazy/dask-backed data variables.

``xarray`` remains strictly optional: importing this module never imports
``xarray``.
"""

from __future__ import annotations

import datetime as dt
import math
import operator
import sys
import types
import typing as t
from collections.abc import Sequence

import narwhals as nw
import numpy as np

from panel_flowdash.geometry import within_mask
from panel_flowdash.queryable import (
    _VALID_OPS,
    ColumnKind,
    ColumnMeta,
    Predicate,
    Queryable,
    UnappliedFilter,
    _FilterMismatch,
    _is_na,
    _is_number,
    _to_bool,
    _to_date,
    _to_datetime,
    _to_number,
    _to_text,
    _unwrap_scalar,
)

if t.TYPE_CHECKING:
    import xarray as xr

DEFAULT_MAX_WHERE_CELLS = 100_000


def _import_xarray() -> t.Any:
    """Import and return :mod:`xarray`, raising an informative ImportError if absent."""
    try:
        import xarray as xr
    except ImportError as exc:
        raise ImportError(
            "xarray is required for XarrayQueryable. Install it with `pip install xarray`."
        ) from exc
    return xr


def _is_in_memory(arr: t.Any) -> bool:
    """Return whether an xarray DataArray/Variable is already materialized in memory."""
    if getattr(arr, "chunks", None) is not None:
        return False
    return bool(getattr(arr, "_in_memory", True))


def _has_non_dask_lazy_var(ds: xr.Dataset) -> bool:
    """Return whether *ds* holds a lazy backend variable that ``where()`` would load."""
    return any(
        getattr(v, "chunks", None) is None and not bool(getattr(v, "_in_memory", True))
        for v in ds.data_vars.values()
    )


def _attr_str(attrs: t.Mapping[t.Any, t.Any], key: str) -> str | None:
    value = attrs.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _is_cftime(value: t.Any) -> bool:
    return (
        hasattr(value, "calendar")
        and hasattr(value, "year")
        and hasattr(value, "month")
        and hasattr(value, "day")
    )


def _dtype_kind_char(dtype: t.Any) -> str | None:
    """Return the single-character NumPy dtype kind, or None for pandas extension dtypes."""
    try:
        return np.dtype(dtype).kind
    except TypeError:
        return None


def _is_dtype_nullable(dtype: t.Any) -> bool:
    """Return whether *dtype* can hold nulls (True for pandas extension dtypes)."""
    kind = _dtype_kind_char(dtype)
    if kind is None:
        return True
    return kind not in ("i", "u", "b")


def _tz_name(tz: t.Any) -> str:
    """Return a timezone name accepted by :func:`~panel_flowdash.queryable._to_datetime`."""
    return str(getattr(tz, "key", None) or getattr(tz, "zone", None) or tz)


def _materialize_array(arr_obj: t.Any) -> np.ndarray[t.Any, t.Any]:
    """Return an in-memory NumPy array for *arr_obj*, preserving tz-aware timestamps."""
    if getattr(arr_obj.dtype, "tz", None) is not None:
        import pandas as pd

        raw = np.asarray(arr_obj.data, dtype=object)
        flat = [
            None if pd.isna(v) else (v.to_pydatetime() if hasattr(v, "to_pydatetime") else v)
            for v in raw.flat
        ]
        return np.array(flat, dtype=object).reshape(arr_obj.shape)
    return np.asarray(arr_obj.values)


def _decode_bytes(values: np.ndarray[t.Any, t.Any]) -> np.ndarray[t.Any, t.Any]:
    """Decode fixed-length byte-string (``|S``) arrays to Unicode strings."""
    if values.dtype.kind == "S":
        return np.char.decode(values, "utf-8", errors="replace")
    return values


def _masked_values(arr_obj: t.Any, cell_mask: t.Any | None) -> np.ndarray[t.Any, t.Any]:
    """Return materialized values of *arr_obj*, dropping cells excluded by *cell_mask*."""
    arr = _materialize_array(arr_obj)
    if cell_mask is None:
        return arr
    if not cell_mask.dims:
        if not bool(cell_mask.values):
            return arr.ravel()[:0]
        return arr
    if set(cell_mask.dims) <= set(arr_obj.dims):
        xr = _import_xarray()
        ones = xr.DataArray(np.ones(arr_obj.shape, dtype=bool), dims=arr_obj.dims)
        raw_mask = xr.DataArray(np.asarray(cell_mask.values, dtype=bool), dims=cell_mask.dims)
        aligned = (ones & raw_mask).transpose(*arr_obj.dims)
        flat_mask = np.asarray(aligned.values, dtype=bool).ravel()
        return arr.ravel()[flat_mask]
    return arr


def _dtype_only_kind(dtype: t.Any) -> ColumnKind:
    """Map a numpy/pandas dtype to :data:`ColumnKind` without inspecting array values."""
    cls_name = type(dtype).__name__
    if cls_name == "CategoricalDtype":
        return "categorical"
    if cls_name == "DatetimeTZDtype":
        return "datetime"
    if cls_name == "StringDtype":
        return "string"
    if cls_name == "BooleanDtype":
        return "boolean"
    if cls_name in (
        "Int8Dtype",
        "Int16Dtype",
        "Int32Dtype",
        "Int64Dtype",
        "UInt8Dtype",
        "UInt16Dtype",
        "UInt32Dtype",
        "UInt64Dtype",
    ):
        return "integer"
    if cls_name in ("Float32Dtype", "Float64Dtype"):
        return "number"
    try:
        np_dtype = np.dtype(dtype)
    except TypeError:
        return "other"
    if np.issubdtype(np_dtype, np.bool_):
        return "boolean"
    if np.issubdtype(np_dtype, np.integer):
        return "integer"
    if np.issubdtype(np_dtype, np.floating):
        return "number"
    if np.issubdtype(np_dtype, np.datetime64):
        return "datetime"
    if np_dtype.kind in ("U", "S", "T"):
        return "string"
    return "other"


def _coord_dtype_kind(coord: t.Any) -> ColumnKind:
    """Determine :data:`ColumnKind` for a coordinate, peeking object values only if in memory."""
    kind = _dtype_only_kind(coord.dtype)
    if kind != "other":
        return kind
    if _dtype_kind_char(coord.dtype) == "O" and _is_in_memory(coord) and coord.size > 0:
        for raw in np.asarray(coord.values).flat:
            if _is_na(raw):
                continue
            if _is_cftime(raw):
                return "datetime"
            val = _unwrap_scalar(raw)
            if val is None:
                continue
            if isinstance(val, dt.datetime):
                return "datetime"
            if isinstance(val, dt.date):
                return "date"
            if isinstance(val, str):
                return "string"
            if isinstance(val, bool):
                return "boolean"
            if _is_number(val):
                return "integer" if isinstance(val, int) else "number"
            break
    return "other"


def _is_null_array(values: np.ndarray[t.Any, t.Any]) -> np.ndarray[t.Any, np.dtype[np.bool_]]:
    """Return a boolean array marking null/NaN/NaT entries in *values*."""
    kind = values.dtype.kind
    if kind in ("i", "u", "b"):
        return np.zeros(values.shape, dtype=bool)
    if kind in ("f", "c"):
        return np.isnan(values)
    if kind in ("M", "m"):
        return np.isnat(values)
    if kind in ("U", "S"):
        return np.zeros(values.shape, dtype=bool)
    # Object / StringDType / pandas extension array
    import pandas as pd

    return np.asarray(pd.isna(values), dtype=bool)


def _to_np_datetime(value: t.Any) -> t.Any:
    """Convert a scalar to ``np.datetime64`` for comparison against datetime64 arrays."""
    converted = _to_datetime(value, None)
    if converted is None:
        return None
    return np.datetime64(converted)


def _coerce_for_xarray(
    p: Predicate,
    kind: ColumnKind,
    dtype: t.Any,
    *,
    sample_obj: t.Any = None,
) -> tuple[t.Any, ...]:
    """Coerce *p.values* to match an xarray coordinate or variable's semantic kind and dtype."""
    if p.op in ("is_null", "is_not_null"):
        return ()
    if p.op == "contains":
        if kind not in ("string", "categorical"):
            raise _FilterMismatch(f"holds {kind} values, which cannot be searched as text")
        val = _unwrap_scalar(p.values[0])
        if not isinstance(val, str):
            raise _FilterMismatch(f"contains expects a string, got {val!r}")
        return (val,)

    if kind == "categorical":
        ordered = bool(getattr(dtype, "ordered", False))
        if p.op in ("range", "lt", "le", "gt", "ge") and not ordered:
            raise _FilterMismatch("holds unordered categories, which have no range")
        cats = getattr(dtype, "categories", None)
        cat_kind: ColumnKind = "other"
        if cats is not None:
            cat_kind = _dtype_only_kind(cats.dtype)
            if (
                cat_kind == "other"
                and _dtype_kind_char(cats.dtype) == "O"
                and len(cats) > 0
                and isinstance(_unwrap_scalar(cats[0]), str)
            ):
                cat_kind = "string"
        if p.op in ("in", "not_in", "eq", "ne") and cat_kind == "string":
            return tuple(_to_text(v) for v in p.values)
        if cat_kind in ("integer", "number"):
            return tuple(_to_number(v) for v in p.values)
        return tuple(_unwrap_scalar(v) for v in p.values)

    if kind in ("integer", "number"):
        return tuple(_to_number(v) for v in p.values)

    if kind == "date":
        return tuple(_to_date(v) for v in p.values)

    if kind == "datetime":
        if sample_obj is not None and _is_cftime(sample_obj):
            out: list[t.Any] = []
            for v in p.values:
                if _is_na(v):
                    out.append(None)
                elif _is_cftime(v):
                    out.append(v)
                else:
                    py_dt = _to_datetime(v, None)
                    if py_dt is None:
                        out.append(None)
                        continue
                    out.append(
                        type(sample_obj)(
                            py_dt.year,
                            py_dt.month,
                            py_dt.day,
                            py_dt.hour,
                            py_dt.minute,
                            py_dt.second,
                            py_dt.microsecond,
                        )
                    )
            return tuple(out)
        if (tz := getattr(dtype, "tz", None)) is not None:
            tz_str = _tz_name(tz)
            return tuple(_to_datetime(v, tz_str) for v in p.values)
        return tuple(_to_np_datetime(v) for v in p.values)

    if kind == "boolean":
        if p.op in ("range", "lt", "le", "gt", "ge"):
            raise _FilterMismatch("holds booleans, which have no range")
        return tuple(_to_bool(v) for v in p.values)

    if kind == "string":
        if p.op in ("range", "lt", "le", "gt", "ge"):
            unwrapped = tuple(_unwrap_scalar(v) for v in p.values)
            if not all(v is None or isinstance(v, str) for v in unwrapped):
                raise _FilterMismatch(
                    "holds text, which a range of numbers or dates cannot compare"
                )
            return unwrapped
        return tuple(_to_text(v) for v in p.values)

    return tuple(_unwrap_scalar(v) for v in p.values)


def _compare_masked(
    values: np.ndarray[t.Any, t.Any],
    not_null: np.ndarray[t.Any, np.dtype[np.bool_]],
    has_nulls: bool,
    op_fn: t.Callable[[t.Any, t.Any], t.Any],
    target: t.Any,
) -> np.ndarray[t.Any, np.dtype[np.bool_]]:
    """Evaluate an ordering comparison safely, skipping null elements on object arrays."""
    if values.dtype.kind == "O" and has_nulls:
        out = np.zeros(values.shape, dtype=bool)
        if bool(not_null.any()):
            out[not_null] = np.asarray(op_fn(values[not_null], target), dtype=bool)
        return out
    return np.asarray(op_fn(values, target), dtype=bool) & not_null


def _evaluate_mask(
    values: np.ndarray[t.Any, t.Any],
    p: Predicate,
    coerced: tuple[t.Any, ...],
) -> np.ndarray[t.Any, np.dtype[np.bool_]] | None:
    """Evaluate *p* against an in-memory numpy array *values*, returning a bool mask or None (no-op)."""
    values = _decode_bytes(values)
    nulls = _is_null_array(values)
    not_null = ~nulls

    if p.op == "is_null":
        return nulls
    if p.op == "is_not_null":
        return not_null
    if p.op == "in":
        if not coerced:
            return np.zeros(values.shape, dtype=bool)
        has_null = any(v is None for v in coerced)
        non_null = [v for v in coerced if v is not None]
        if not non_null:
            return nulls
        if values.dtype.kind == "O":
            target_set = set(non_null)
            flat = np.array(
                [
                    not bool(n) and (v in target_set)
                    for v, n in zip(values.flat, nulls.flat, strict=True)
                ],
                dtype=bool,
            )
            matched = flat.reshape(values.shape)
        else:
            matched = np.isin(values, non_null) & not_null
        return (matched | nulls) if has_null else matched
    if p.op == "not_in":
        if not coerced:
            return None
        non_null = [v for v in coerced if v is not None]
        if not non_null:
            return not_null
        if values.dtype.kind == "O":
            target_set = set(non_null)
            flat = np.array(
                [
                    not bool(n) and (v not in target_set)
                    for v, n in zip(values.flat, nulls.flat, strict=True)
                ],
                dtype=bool,
            )
            return flat.reshape(values.shape)
        return (~np.isin(values, non_null)) & not_null
    if p.op == "contains":
        import pandas as pd

        needle = coerced[0]
        series = pd.Series(values.ravel()).astype("string")
        matched = series.str.contains(needle, regex=False, na=False).to_numpy(dtype=bool)
        return matched.reshape(values.shape)
    if p.op == "eq":
        target = coerced[0]
        if target is None:
            return nulls
        return (values == target) & not_null
    if p.op == "ne":
        target = coerced[0]
        if target is None:
            return not_null
        return (values != target) & not_null
    if p.op in ("lt", "le", "gt", "ge"):
        target = coerced[0]
        if target is None:
            return np.zeros(values.shape, dtype=bool)
        has_nulls = bool(nulls.any())
        op_fn = {
            "lt": operator.lt,
            "le": operator.le,
            "gt": operator.gt,
            "ge": operator.ge,
        }[p.op]
        return _compare_masked(values, not_null, has_nulls, op_fn, target)

    # range
    start, end = coerced
    if start is None and end is None:
        return None
    has_nulls = bool(nulls.any())
    keep = not_null.copy()
    if start is not None:
        op_lo = operator.gt if p.closed in ("right", "neither") else operator.ge
        keep &= _compare_masked(values, not_null, has_nulls, op_lo, start)
    if end is not None:
        op_hi = operator.lt if p.closed in ("left", "neither") else operator.le
        keep &= _compare_masked(values, not_null, has_nulls, op_hi, end)
    return keep


def _positions_to_indexer(
    positions: np.ndarray[t.Any, np.dtype[np.intp]],
) -> slice | np.ndarray[t.Any, np.dtype[np.intp]]:
    """Return a contiguous ``slice`` when *positions* is a dense run, else *positions*."""
    n = len(positions)
    if n == 0:
        return slice(0, 0)
    start = int(positions[0])
    stop = int(positions[-1]) + 1
    if stop - start == n and (n == 1 or bool(np.all(np.diff(positions) == 1))):
        return slice(start, stop)
    return positions


def _sorted_unique_scalars(values: np.ndarray[t.Any, t.Any], limit: int) -> list[t.Any]:
    """Return up to *limit* sorted, unwrapped, distinct non-null Python scalars."""
    if values.size == 0 or limit <= 0:
        return []
    flat = _decode_bytes(values).ravel()
    nulls = _is_null_array(flat)
    valid = flat[~nulls]
    if valid.size == 0:
        return []
    try:
        uniq = np.unique(valid)
        unwrapped = [u for u in (_unwrap_scalar(v) for v in uniq[:limit]) if u is not None]
    except TypeError:
        seen: dict[t.Any, None] = {}
        for raw in valid:
            val = _unwrap_scalar(raw)
            if val is not None and val not in seen:
                seen[val] = None
                if len(seen) >= limit:
                    break
        unwrapped = list(seen)
    try:
        return sorted(unwrapped)
    except TypeError:
        return sorted(unwrapped, key=str)


def _as_dataset(data: t.Any) -> xr.Dataset:
    """Return an ``xr.Dataset`` from a Dataset or DataArray without loading lazy data."""
    xr = _import_xarray()
    if isinstance(data, xr.Dataset):
        return data
    if isinstance(data, xr.DataArray):
        if data.name is not None:
            name = str(data.name)
        else:
            taken = set(map(str, data.dims)) | set(map(str, data.coords))
            name = "value"
            if name in taken:
                idx = 0
                while f"value_{idx}" in taken:
                    idx += 1
                name = f"value_{idx}"
        return data.to_dataset(name=name)
    raise TypeError(
        f"XarrayQueryable expects an xarray Dataset or DataArray, got {type(data).__name__}."
    )


def _first_non_null_sample(arr: t.Any) -> t.Any:
    if not _is_in_memory(arr) or arr.size == 0:
        return None
    for raw in np.asarray(arr.values).flat:
        if not _is_na(raw):
            return raw
    return None


def _slice_mask(mask: t.Any, indexer: dict[str, t.Any], *, use_sel: bool = False) -> t.Any:
    """Apply a dimension selection to *_cell_mask* for dims present in the mask."""
    if mask is None:
        return None
    sub = {k: v for k, v in indexer.items() if k in mask.dims}
    if not sub:
        return mask
    return mask.sel(sub) if use_sel else mask.isel(sub)


def _prefix_slice_for_limit(
    ds: xr.Dataset,
    dim_order: list[str],
    limit: int,
    cell_mask: t.Any | None,
) -> tuple[xr.Dataset, t.Any | None]:
    """Slice outer dimensions of *ds* so flattening materializes as little as needed for *limit*."""
    if limit == 0:
        if dim_order:
            first = dim_order[0]
            return ds.isel({first: slice(0, 0)}), _slice_mask(cell_mask, {first: slice(0, 0)})
        return ds, cell_mask

    sizes = [ds.sizes[d] for d in dim_order]
    total = math.prod(sizes) if sizes else 0
    if total == 0 or (cell_mask is None and total <= limit):
        return ds, cell_mask

    if cell_mask is None:
        # Pure rectangular Cartesian product in C-order: slice outer dims tightly.
        indexers: dict[str, slice] = {}
        remaining_stride = total
        for dim, size in zip(dim_order, sizes, strict=True):
            remaining_stride //= size
            if remaining_stride >= limit:
                indexers[dim] = slice(0, 1)
            else:
                needed = min(size, math.ceil(limit / max(remaining_stride, 1)))
                if needed < size:
                    indexers[dim] = slice(0, needed)
                break
        if indexers:
            return ds.isel(indexers), None
        return ds, None

    # With a non-rectangular cell mask, count matching cells along the outermost
    # dimension to skip trailing outer slices before materializing lazy data vars.
    outer = dim_order[0]
    outer_size = ds.sizes[outer]
    if outer in cell_mask.dims:
        other_mask_dims = [d for d in cell_mask.dims if d != outer]
        # Scale by any dataset dims absent from cell_mask (broadcast factors).
        unmasked_factor = math.prod(ds.sizes[d] for d in dim_order[1:] if d not in cell_mask.dims)
        per_step = np.asarray(
            cell_mask.sum(dim=other_mask_dims).values if other_mask_dims else cell_mask.values,
            dtype=np.int64,
        ) * max(unmasked_factor, 1)
        cumulative = np.cumsum(per_step)
        if cumulative[-1] == 0:
            idx = {outer: slice(0, 0)}
            return ds.isel(idx), _slice_mask(cell_mask, idx)
        hits = np.flatnonzero(cumulative >= limit)
        if len(hits) > 0:
            needed = int(hits[0]) + 1
            if needed < outer_size:
                idx = {outer: slice(0, needed)}
                return ds.isel(idx), _slice_mask(cell_mask, idx)
    else:
        # Mask does not vary along the outermost dim; every outer step has the same count.
        unmasked_factor = math.prod(ds.sizes[d] for d in dim_order[1:] if d not in cell_mask.dims)
        per_step_count = int(cell_mask.sum().values) * max(unmasked_factor, 1)
        if per_step_count == 0:
            idx = {outer: slice(0, 0)}
            return ds.isel(idx), _slice_mask(cell_mask, idx)
        needed = min(outer_size, math.ceil(limit / per_step_count))
        if needed < outer_size:
            idx = {outer: slice(0, needed)}
            return ds.isel(idx), _slice_mask(cell_mask, idx)
    return ds, cell_mask


class XarrayQueryable:
    """Immutable :class:`~panel_flowdash.queryable.Queryable` adapter over xarray data.

    Wraps an :class:`xarray.Dataset` or :class:`xarray.DataArray`. Coordinate
    inspection (:meth:`schema`, :meth:`distinct_values`, :meth:`column_span`)
    and dimension-coordinate filtering (:meth:`apply_filters`) operate on
    coordinates only and never load data variables. Lazy/dask-backed datasets
    stay lazy through :meth:`apply_filters` and :meth:`to_dataset`.
    """

    def __init__(
        self,
        data: xr.Dataset | xr.DataArray,
        *,
        max_where_cells: int = DEFAULT_MAX_WHERE_CELLS,
        _cell_mask: t.Any | None = None,
    ) -> None:
        self._dataset: xr.Dataset = _as_dataset(data)
        self._max_where_cells: int = max_where_cells
        self._cell_mask: t.Any | None = _cell_mask
        self._schema_cache: dict[str, ColumnMeta] | None = None

    @property
    def is_lazy(self) -> bool:
        """Whether any data variable in the wrapped dataset is lazy/not in memory."""
        return any(not _is_in_memory(v) for v in self._dataset.data_vars.values())

    def schema(self) -> dict[str, ColumnMeta]:
        """Return metadata for dimensions, coordinates, and data variables without loading data."""
        if self._schema_cache is None:
            ds = self._dataset
            out: dict[str, ColumnMeta] = {}
            for dim in ds.sizes:
                name = str(dim)
                if dim in ds.coords:
                    var = ds.coords[dim]
                    out[name] = ColumnMeta(
                        name=name,
                        dtype=str(var.dtype),
                        label=_attr_str(var.attrs, "long_name"),
                        kind=_coord_dtype_kind(var),
                        units=_attr_str(var.attrs, "units"),
                        role="dimension",
                        nullable=_is_dtype_nullable(var.dtype),
                        attrs=types.MappingProxyType(dict(var.attrs)),
                    )
                else:
                    out[name] = ColumnMeta(
                        name=name,
                        dtype="int64",
                        kind="integer",
                        role="dimension",
                        nullable=False,
                    )
            for coord_name, var in ds.coords.items():
                name = str(coord_name)
                if name in out:
                    continue
                out[name] = ColumnMeta(
                    name=name,
                    dtype=str(var.dtype),
                    label=_attr_str(var.attrs, "long_name"),
                    kind=_coord_dtype_kind(var),
                    units=_attr_str(var.attrs, "units"),
                    role="coordinate",
                    nullable=_is_dtype_nullable(var.dtype),
                    attrs=types.MappingProxyType(dict(var.attrs)),
                )
            for var_name, var in ds.data_vars.items():
                name = str(var_name)
                if name in out:
                    continue
                out[name] = ColumnMeta(
                    name=name,
                    dtype=str(var.dtype),
                    label=_attr_str(var.attrs, "long_name"),
                    kind=_dtype_only_kind(var.dtype),
                    units=_attr_str(var.attrs, "units"),
                    role="variable",
                    nullable=_is_dtype_nullable(var.dtype),
                    attrs=types.MappingProxyType(dict(var.attrs)),
                )
            self._schema_cache = out
        return dict(self._schema_cache)

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        """Return up to *limit* distinct non-null values of *col* without loading data vars."""
        meta_map = self.schema()
        if col not in meta_map:
            raise KeyError(f"Unknown column {col!r}.")
        if limit <= 0:
            return []
        ds = self._dataset
        if col in ds.sizes and col not in ds.coords:
            return list(range(min(ds.sizes[col], limit)))
        if col in ds.coords:
            coord = ds.coords[col]
            if not _is_in_memory(coord) and coord.size > self._max_where_cells:
                return []
            arr = _masked_values(coord, self._cell_mask)
            pd_index = ds.indexes.get(col)
            mask_applies = self._cell_mask is not None and (
                not self._cell_mask.dims or set(self._cell_mask.dims) <= set(coord.dims)
            )
            if (
                coord.ndim == 1
                and not mask_applies
                and pd_index is not None
                and type(pd_index).__name__ != "MultiIndex"
                and getattr(pd_index, "is_unique", False)
            ):
                # Fast path for large unique 1D dimension indexes.
                decoded = _decode_bytes(arr)
                nulls = _is_null_array(decoded)
                valid = decoded[~nulls][:limit]
                values = [u for u in (_unwrap_scalar(v) for v in valid) if u is not None]
                try:
                    return sorted(values)
                except TypeError:
                    return sorted(values, key=str)
            return _sorted_unique_scalars(arr, limit)
        # Data variable: only read if already in memory and within the cheap threshold.
        var = ds.data_vars[col]
        if not _is_in_memory(var) or var.size > self._max_where_cells:
            return []
        return _sorted_unique_scalars(_masked_values(var, self._cell_mask), limit)

    def column_span(self, col: str) -> tuple[t.Any, t.Any] | None:
        """Return ``(min, max)`` for a numeric or temporal coordinate (or cheap in-memory var)."""
        meta = self.schema().get(col)
        if meta is None or meta.kind not in ("integer", "number", "datetime", "date"):
            return None
        ds = self._dataset
        if col in ds.sizes and col not in ds.coords:
            size = ds.sizes[col]
            return (0, size - 1) if size > 0 else None
        if col in ds.coords:
            arr_obj = ds.coords[col]
            if not _is_in_memory(arr_obj) and arr_obj.size > self._max_where_cells:
                return None
        elif col in ds.data_vars:
            arr_obj = ds.data_vars[col]
            if not _is_in_memory(arr_obj) or arr_obj.size > self._max_where_cells:
                return None
        else:
            return None
        if arr_obj.size == 0:
            return None
        raw = _masked_values(arr_obj, self._cell_mask).ravel()
        valid = raw[~_is_null_array(raw)]
        if valid.size == 0:
            return None
        try:
            lo = _unwrap_scalar(valid.min())
            hi = _unwrap_scalar(valid.max())
        except TypeError:
            unwrapped = [u for u in (_unwrap_scalar(v) for v in valid) if u is not None]
            if not unwrapped:
                return None
            lo, hi = min(unwrapped), max(unwrapped)
        if lo is None or hi is None:
            return None
        return lo, hi

    def predicate_ops(self) -> set[str]:
        return set(_VALID_OPS)

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[XarrayQueryable, list[UnappliedFilter]]:
        """Apply *predicates* immutably, pushing coordinate filters to ``sel``/``isel``."""
        if not predicates:
            return self, []

        meta_map = self.schema()
        current_ds = self._dataset
        cell_mask = self._cell_mask
        applied_any = False
        unapplied: list[UnappliedFilter] = []

        for p in predicates:
            if p.column not in meta_map:
                unapplied.append(UnappliedFilter(p.column, f"no column {p.column!r}"))
                continue

            meta = meta_map[p.column]
            kind: ColumnKind = meta.kind or "other"

            try:
                new_ds, new_mask, did_apply = self._apply_one(current_ds, cell_mask, p, meta, kind)
            except _FilterMismatch as exc:
                unapplied.append(UnappliedFilter(p.column, str(exc)))
                continue
            except (TypeError, ValueError):
                unapplied.append(
                    UnappliedFilter(
                        p.column,
                        "holds values the filter's cannot be compared with",
                    )
                )
                continue

            if did_apply:
                current_ds = new_ds
                cell_mask = new_mask
                applied_any = True

        if not applied_any:
            return self, unapplied
        return (
            XarrayQueryable(
                current_ds,
                max_where_cells=self._max_where_cells,
                _cell_mask=cell_mask,
            ),
            unapplied,
        )

    def _apply_one(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        p: Predicate,
        meta: ColumnMeta,
        kind: ColumnKind,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        col = p.column
        if p.op == "within":
            return self._apply_within(ds, cell_mask, p)
        # 1. Bare dimension (no coordinate variable)
        if col in ds.sizes and col not in ds.coords:
            return self._apply_bare_dim(ds, cell_mask, p, col)

        # 2. 1D dimension coordinate
        if col in ds.sizes and col in ds.coords and ds.coords[col].dims == (col,):
            return self._apply_dim_coord(ds, cell_mask, p, col, kind)

        # A mask on a coordinate or data variable can also slice bare dimensions.
        # Give them their original positions before isel/where renumbers them.
        if col in ds and (
            bare := {d: ds.get_index(d) for d in ds[col].dims if d not in ds.coords}
        ):
            ds = ds.assign_coords(bare)

        # 3. Non-index coordinate
        if col in ds.coords:
            if p.nearest:
                raise _FilterMismatch(
                    "nearest matching is only supported on dimension coordinates"
                )
            return self._apply_non_index_coord(ds, cell_mask, p, col, kind)

        # 4. Data variable
        if col in ds.data_vars:
            if p.nearest:
                raise _FilterMismatch(
                    "nearest matching is only supported on dimension coordinates"
                )
            return self._apply_data_var(ds, cell_mask, p, col, kind)

        raise _FilterMismatch(f"no column {col!r}")

    def _apply_within(self, ds, cell_mask, p):
        xr = _import_xarray()
        shape = p.values[0]
        left, bottom, right, top = shape.bounds
        indexers = {}
        for field, lo, hi in zip(p.fields, (left, bottom), (right, top), strict=True):
            if field not in ds.coords and field not in ds.sizes:
                raise _FilterMismatch(f"within requires a coordinate, not {field!r}")
            coord = ds[field]
            if coord.ndim not in (1, 2) or _dtype_only_kind(coord.dtype) not in (
                "integer",
                "number",
            ):
                raise _FilterMismatch(f"{field!r} is not a numeric grid coordinate")
            if not _is_in_memory(coord) and coord.size > self._max_where_cells:
                raise _FilterMismatch(f"loading {field!r} exceeds the coordinate filter limit")
            # Crop before broadcasting independent axes into a two-dimensional grid.
            values = coord.values
            inside = (values >= lo) & (values <= hi)
            for i, dim in enumerate(coord.dims):
                keep = inside if coord.ndim == 1 else inside.any(axis=1 - i)
                indexers[dim] = keep & indexers[dim] if dim in indexers else keep
        crop = {dim: _positions_to_indexer(np.flatnonzero(keep)) for dim, keep in indexers.items()}
        if len(crop) > 2:
            raise _FilterMismatch("within requires coordinates on the same grid")
        if math.prod(np.count_nonzero(keep) for keep in indexers.values()) > self._max_where_cells:
            raise _FilterMismatch("region exceeds the in-memory filter limit")
        # Later brushes must see the original positions, not indices into the crop.
        bare = {d: ds.get_index(d)[idx] for d, idx in crop.items() if d not in ds.coords}
        subset = ds.isel(crop).assign_coords(bare)
        x, y = xr.broadcast(*(subset[f] for f in p.fields))
        mask = within_mask(shape, x.values, y.values)
        return self._apply_where_mask(subset, _slice_mask(cell_mask, crop), x, mask)

    def _apply_bare_dim(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        p: Predicate,
        dim: str,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        size = ds.sizes[dim]
        coerced = _coerce_for_xarray(p, "integer", np.dtype("int64"))
        if p.nearest and p.op == "eq" and coerced[0] is None:
            raise _FilterMismatch("nearest matching requires a non-null value")
        if p.op == "not_in" and not coerced:
            return ds, cell_mask, False
        if p.op == "range" and coerced[0] is None and coerced[1] is None:
            return ds, cell_mask, False
        if size == 0:
            return ds, cell_mask, True
        positions = np.arange(size, dtype=np.int64)
        ds = ds.assign_coords({dim: positions})
        if p.nearest:
            targets = [v for v in coerced if v is not None]
            if not targets:
                idx: t.Any = slice(0, 0)
            else:
                nearest_pos = [int(np.argmin(np.abs(positions - t_val))) for t_val in targets]
                unique_pos = np.array(list(dict.fromkeys(nearest_pos)), dtype=np.intp)
                idx = _positions_to_indexer(unique_pos)
            return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

        mask = _evaluate_mask(positions, p, coerced)
        if mask is None:
            return ds, cell_mask, False
        idx = _positions_to_indexer(np.flatnonzero(mask))
        return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

    def _apply_dim_coord(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        p: Predicate,
        dim: str,
        kind: ColumnKind,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        coord = ds.coords[dim]
        sample = _first_non_null_sample(coord) if _dtype_kind_char(coord.dtype) == "O" else None
        coerced = _coerce_for_xarray(p, kind, coord.dtype, sample_obj=sample)

        if p.nearest:
            if kind not in ("integer", "number", "datetime", "date"):
                raise _FilterMismatch(
                    f"nearest matching requires a numeric or temporal coordinate, not {kind}"
                )
            if p.op == "eq" and coerced[0] is None:
                raise _FilterMismatch("nearest matching requires a non-null value")
        if p.op == "not_in" and not coerced:
            return ds, cell_mask, False
        if p.op == "range" and coerced[0] is None and coerced[1] is None:
            return ds, cell_mask, False

        if ds.sizes[dim] == 0:
            return ds, cell_mask, True

        pd_index = ds.indexes.get(dim)
        has_index = pd_index is not None
        is_asc = bool(getattr(pd_index, "is_monotonic_increasing", False))
        is_desc = bool(getattr(pd_index, "is_monotonic_decreasing", False))
        is_monotonic = is_asc or is_desc

        # Nearest selection (eq / in only)
        if p.nearest:
            if p.op == "eq":
                targets = [coerced[0]]
            else:
                targets = [v for v in coerced if v is not None]
                if not targets:
                    idx: t.Any = slice(0, 0)
                    return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

            if has_index and is_monotonic and getattr(pd_index, "is_unique", False):
                selected = ds.sel({dim: targets}, method="nearest")
                if len(targets) > 1 and selected.sizes[dim] > 1:
                    _, unique_idx = np.unique(selected.coords[dim].values, return_index=True)
                    keep = np.sort(unique_idx)
                    selected = selected.isel({dim: keep})
                if cell_mask is not None and dim in cell_mask.dims:
                    cell_mask = cell_mask.sel({dim: selected.coords[dim]})
                return selected, cell_mask, True

            # Fallback for non-monotonic or non-unique numeric/datetime 1D dimension coords
            vals = _materialize_array(coord)
            valid_pos = np.flatnonzero(~_is_null_array(vals))
            if len(valid_pos) == 0:
                idx = slice(0, 0)
                return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True
            valid_vals = vals[valid_pos]
            picked = [int(valid_pos[int(np.argmin(np.abs(valid_vals - tv)))]) for tv in targets]
            idx = _positions_to_indexer(np.array(list(dict.fromkeys(picked)), dtype=np.intp))
            return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

        # Monotonic range / inequality push-down via ds.sel(dim=slice(...))
        if (
            has_index
            and is_monotonic
            and _dtype_kind_char(coord.dtype) != "S"
            and p.op in ("range", "lt", "le", "gt", "ge")
        ):
            if p.op == "range":
                start, end = coerced
                closed = p.closed
                if start is None and end is None:
                    return ds, cell_mask, False
            else:
                target = coerced[0]
                if target is None:
                    idx = slice(0, 0)
                    return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True
                if p.op == "lt":
                    start, end, closed = None, target, "neither"
                elif p.op == "le":
                    start, end, closed = None, target, "both"
                elif p.op == "gt":
                    start, end, closed = target, None, "neither"
                else:
                    start, end, closed = target, None, "both"

            slice_obj = slice(start, end) if is_asc else slice(end, start)
            selected = ds.sel({dim: slice_obj})
            new_mask = _slice_mask(cell_mask, {dim: slice_obj}, use_sel=True)

            # Trim open endpoints if present while keeping contiguous slicing when possible.
            if selected.sizes[dim] > 0 and closed != "both":
                sub_vals = _materialize_array(selected.coords[dim])
                keep = np.ones(len(sub_vals), dtype=bool)
                if start is not None and closed in ("right", "neither"):
                    keep &= sub_vals != start
                if end is not None and closed in ("left", "neither"):
                    keep &= sub_vals != end
                if not bool(keep.all()):
                    trim = _positions_to_indexer(np.flatnonzero(keep))
                    selected = selected.isel({dim: trim})
                    new_mask = _slice_mask(new_mask, {dim: trim})
            return selected, new_mask, True

        # Exact equality via ds.sel when unique and present in index
        if (
            p.op == "eq"
            and coerced[0] is not None
            and pd_index is not None
            and getattr(pd_index, "is_unique", False)
        ):
            target = coerced[0]
            try:
                present = target in pd_index
            except TypeError:
                present = False
            if present:
                selected = ds.sel({dim: [target]})
                new_mask = _slice_mask(cell_mask, {dim: [target]}, use_sel=True)
                return selected, new_mask, True

        # General 1D coordinate mask -> contiguous slice or positional isel (never loads data vars)
        vals = _materialize_array(coord)
        mask = _evaluate_mask(vals, p, coerced)
        if mask is None:
            return ds, cell_mask, False
        idx = _positions_to_indexer(np.flatnonzero(mask))
        return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

    def _apply_non_index_coord(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        p: Predicate,
        col: str,
        kind: ColumnKind,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        coord = ds.coords[col]
        if not _is_in_memory(coord):
            raise _FilterMismatch(
                f"filtering on lazy coordinate {col!r} would require loading the array"
            )
        if coord.size > self._max_where_cells:
            raise _FilterMismatch(
                f"coordinate {col!r} has {coord.size:,} cells, exceeding the in-memory filter limit"
            )
        sample = _first_non_null_sample(coord) if _dtype_kind_char(coord.dtype) == "O" else None
        coerced = _coerce_for_xarray(p, kind, coord.dtype, sample_obj=sample)

        vals = _materialize_array(coord)
        mask = _evaluate_mask(vals, p, coerced)
        if mask is None:
            return ds, cell_mask, False

        # 0D scalar coordinate
        if coord.ndim == 0:
            return self._apply_scalar_mask(ds, cell_mask, bool(mask))

        # 1D non-index coordinate along a single dimension -> isel keeps dtypes and stays lazy
        if coord.ndim == 1:
            dim = str(coord.dims[0])
            idx = _positions_to_indexer(np.flatnonzero(mask))
            return ds.isel({dim: idx}), _slice_mask(cell_mask, {dim: idx}), True

        # Multi-dimensional non-index coordinate -> where(..., drop=True)
        return self._apply_where_mask(ds, cell_mask, coord, mask)

    def _apply_data_var(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        p: Predicate,
        col: str,
        kind: ColumnKind,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        var = ds.data_vars[col]
        if not _is_in_memory(var):
            raise _FilterMismatch(
                f"filtering on lazy data variable {col!r} would require loading the array"
            )
        if var.size > self._max_where_cells:
            raise _FilterMismatch(
                f"data variable {col!r} has {var.size:,} cells, exceeding the in-memory filter limit"
            )
        sample = _first_non_null_sample(var) if _dtype_kind_char(var.dtype) == "O" else None
        effective_kind = _coord_dtype_kind(var) if kind == "other" else kind
        coerced = _coerce_for_xarray(p, effective_kind, var.dtype, sample_obj=sample)
        vals = _materialize_array(var)
        mask = _evaluate_mask(vals, p, coerced)
        if mask is None:
            return ds, cell_mask, False

        if var.ndim == 0:
            return self._apply_scalar_mask(ds, cell_mask, bool(mask))

        return self._apply_where_mask(ds, cell_mask, var, mask)

    def _apply_scalar_mask(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        matched: bool,
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        xr = _import_xarray()
        if matched:
            return ds, cell_mask, True
        if ds.dims:
            first = str(next(iter(ds.dims)))
            return ds.isel({first: slice(0, 0)}), None, True
        return ds, xr.DataArray(False), True

    def _apply_where_mask(
        self,
        ds: xr.Dataset,
        cell_mask: t.Any | None,
        template: xr.DataArray,
        mask: np.ndarray[t.Any, np.dtype[np.bool_]],
    ) -> tuple[xr.Dataset, t.Any | None, bool]:
        xr = _import_xarray()
        mask_da = xr.DataArray(
            mask,
            dims=template.dims,
            coords={d: template.coords[d] for d in template.dims if d in template.coords},
        )
        if (
            cell_mask is not None
            and math.prod({**cell_mask.sizes, **mask_da.sizes}.values()) > self._max_where_cells
        ):
            raise _FilterMismatch(
                f"filtering on {template.name!r} exceeds the in-memory filter limit"
            )
        effective_mask = (cell_mask & mask_da) if cell_mask is not None else mask_da

        # All-False mask: empty selection via isel without loading any data variables.
        if not bool(effective_mask.any()):
            empty_idx = {str(d): slice(0, 0) for d in effective_mask.dims}
            return ds.isel(empty_idx), None, True

        # If the mask is rectangular across its dims, isel prunes without loading
        # lazy backend arrays or promoting integer dtypes to float.
        keep_by_dim: dict[str, t.Any] = {}
        for d in effective_mask.dims:
            other_dims = [od for od in effective_mask.dims if od != d]
            dim_keep = (
                np.asarray(effective_mask.any(dim=other_dims).values, dtype=bool)
                if other_dims
                else np.asarray(effective_mask.values, dtype=bool)
            )
            keep_by_dim[str(d)] = _positions_to_indexer(np.flatnonzero(dim_keep))
        cropped_mask = effective_mask.isel(keep_by_dim)
        if bool(cropped_mask.all()):
            return ds.isel(keep_by_dim), None, True

        # Non-rectangular mask needs ds.where(..., drop=True). Dask-backed vars
        # stay lazy through where(), but non-dask lazy BackendArrays would load eagerly.
        if _has_non_dask_lazy_var(ds):
            raise _FilterMismatch(
                f"filtering on {template.name!r} would require loading lazy data variables"
            )
        for v in ds.data_vars.values():
            sizes = {**v.sizes, **cropped_mask.sizes}
            if _is_in_memory(v) and math.prod(sizes.values()) > self._max_where_cells:
                raise _FilterMismatch(
                    f"filtering on {template.name!r} exceeds the in-memory filter limit"
                )

        filtered = ds.where(effective_mask, drop=True)

        # If any dimension became empty, no cell mask is needed.
        if any(size == 0 for size in filtered.sizes.values()):
            return filtered, None, True

        pruned_mask = effective_mask.where(effective_mask, drop=True).fillna(False).astype(bool)
        if bool(pruned_mask.all()):
            pruned_mask = None
        return filtered, pruned_mask, True

    def select(self, columns: Sequence[str]) -> XarrayQueryable:
        """Return a new :class:`XarrayQueryable` keeping only data variables named in *columns*."""
        wanted = {str(c) for c in columns}
        if not wanted:
            return self
        keep_vars = [name for name in self._dataset.data_vars if str(name) in wanted]
        if not keep_vars or len(keep_vars) == len(self._dataset.data_vars):
            return self
        # Dropping a variable that is the only one spanning a dimension would collapse that
        # dimension in the frame, changing its row count and so any aggregate over it.
        spanned = {dim for name in keep_vars for dim in self._dataset[name].dims}
        if spanned != set(self._dataset.dims):
            return self
        subset = self._dataset[keep_vars]
        return XarrayQueryable(
            subset,
            max_where_cells=self._max_where_cells,
            _cell_mask=self._cell_mask,
        )

    def to_dataset(self) -> xr.Dataset:
        """Return the selected :class:`xarray.Dataset` (lazy/dask arrays stay lazy)."""
        return self._dataset

    def to_frame(
        self,
        *,
        limit: int | None = None,
        columns: Sequence[str] | None = None,
    ) -> nw.DataFrame[t.Any]:
        """Flatten the selected dataset into an eager Narwhals :class:`~narwhals.DataFrame`.

        When *columns* is given, drops unrequested data variables before
        flattening. When *limit* is given, slices outer dimensions before
        flattening so lazy datasets materialize only the minimal prefix needed
        to satisfy *limit*.
        """
        import pandas as pd

        if limit is not None and limit < 0:
            raise ValueError(f"limit must be non-negative, got {limit!r}.")

        if columns is not None:
            projected = self.select(columns)
            if projected is not self:
                df = projected.to_frame(limit=limit)
                keep = [str(c) for c in columns if str(c) in df.columns]
                return df.select(keep) if keep and keep != list(df.columns) else df

        ds = self._dataset
        cell_mask = self._cell_mask

        # 0D dataset (no dimensions)
        if not ds.dims:
            if limit == 0 or (cell_mask is not None and not bool(cell_mask.values)):
                empty_0d: dict[str, pd.Series[t.Any]] = {}
                for k, v in ds.coords.items():
                    empty_0d[str(k)] = pd.Series([], dtype=v.dtype)
                for k, v in ds.data_vars.items():
                    empty_0d[str(k)] = pd.Series([], dtype=v.dtype)
                out = nw.from_native(pd.DataFrame(empty_0d))
            else:
                data: dict[str, list[t.Any]] = {}
                for k, v in ds.coords.items():
                    data[str(k)] = [_unwrap_scalar(v.values)]
                for k, v in ds.data_vars.items():
                    data[str(k)] = [_unwrap_scalar(v.values)]
                out = nw.from_native(pd.DataFrame(data))
            if columns is not None:
                keep = [str(c) for c in columns if str(c) in out.columns]
                if keep and keep != list(out.columns):
                    out = out.select(keep)
            return out

        dim_order = [str(d) for d in ds.dims]

        # Avoid touching lazy backends or dask graphs when the output is empty.
        if limit == 0 or any(ds.sizes[d] == 0 for d in dim_order):
            empty_cols: dict[str, pd.Series[t.Any]] = {}
            for d in dim_order:
                dtype = ds.coords[d].dtype if d in ds.coords else np.dtype("int64")
                empty_cols[d] = pd.Series([], dtype=dtype)
            for name, var in ds.data_vars.items():
                empty_cols[str(name)] = pd.Series([], dtype=var.dtype)
            for name, coord in ds.coords.items():
                key = str(name)
                if key not in empty_cols:
                    empty_cols[key] = pd.Series([], dtype=coord.dtype)
            out = nw.from_native(pd.DataFrame(empty_cols))
            if columns is not None:
                keep = [str(c) for c in columns if str(c) in out.columns]
                if keep and keep != list(out.columns):
                    out = out.select(keep)
            return out

        sliced_ds = ds
        sliced_mask = cell_mask
        if limit is not None:
            sliced_ds, sliced_mask = _prefix_slice_for_limit(ds, dim_order, limit, cell_mask)

        pdf = sliced_ds.to_dataframe(dim_order=dim_order).reset_index()

        if sliced_mask is not None and len(pdf) > 0:
            xr = _import_xarray()
            full = xr.DataArray(
                np.ones(tuple(sliced_ds.sizes[d] for d in dim_order), dtype=bool),
                dims=dim_order,
            )
            raw_mask = xr.DataArray(
                np.asarray(sliced_mask.values, dtype=bool),
                dims=sliced_mask.dims,
            )
            aligned = (full & raw_mask).transpose(*dim_order)
            flat_mask = np.asarray(aligned.values, dtype=bool).ravel()
            pdf = pdf.loc[flat_mask].reset_index(drop=True)

        if limit is not None and len(pdf) > limit:
            pdf = pdf.iloc[:limit].reset_index(drop=True)

        out = nw.from_native(pdf)
        if columns is not None:
            keep = [str(c) for c in columns if str(c) in out.columns]
            if keep and keep != list(out.columns):
                out = out.select(keep)
        return out


def _xarray_adapter(obj: t.Any) -> Queryable | None:
    """Adapt an xarray Dataset or DataArray without importing xarray unless already loaded."""
    if "xarray" not in sys.modules:
        return None
    import xarray as xr

    if isinstance(obj, (xr.Dataset, xr.DataArray)):
        return XarrayQueryable(obj)
    return None


__all__ = [
    "DEFAULT_MAX_WHERE_CELLS",
    "XarrayQueryable",
]
