"""Backend-neutral lazy push-down protocol and Narwhals adapter.

:class:`Queryable` defines the small immutable interface that tabular and
gridded data sources implement so FlowDash's global filter bar, view nodes,
and data ports can inspect schemas, look up distinct values, and push down
filters without knowing the backing engine (pandas, Polars, PyArrow, DuckDB,
Ibis, xarray, or a SQL pipeline).

:class:`NarwhalsQueryable` adapts any Narwhals-compatible eager or lazy frame,
filtering natively in Narwhals. Additional adapters (such as xarray) can hook
into :func:`as_queryable` via :func:`register_queryable_adapter`.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import sys
import threading
import typing as t
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from decimal import Context, Decimal, Inexact, InvalidOperation
from functools import wraps
from numbers import Integral, Real
from zoneinfo import ZoneInfo

import narwhals as nw

from panel_flowdash.geometry import (
    Box,
    Circle,
    Polygon,
    Shape,
    shape_from_dict,
    within_expr,
    within_mask,
    within_sql,
)

if t.TYPE_CHECKING:
    import pandas as pd

    from panel_flowdash.queryable_xarray import XarrayQueryable

PredicateOp = t.Literal[
    "eq",
    "ne",
    "lt",
    "le",
    "gt",
    "ge",
    "in",
    "not_in",
    "range",
    "is_null",
    "is_not_null",
    "contains",
    "within",
]

RangeClosed = t.Literal["both", "left", "right", "neither"]

ColumnKind = t.Literal[
    "integer",
    "number",
    "boolean",
    "datetime",
    "date",
    "categorical",
    "string",
    "other",
]

ColumnRole = t.Literal["column", "dimension", "coordinate", "variable"]

_UNARY_OPS = frozenset({"eq", "ne", "lt", "le", "gt", "ge", "contains"})
_NULLARY_OPS = frozenset({"is_null", "is_not_null"})
_SET_OPS = frozenset({"in", "not_in"})
_VALID_OPS = _UNARY_OPS | _NULLARY_OPS | _SET_OPS | frozenset({"range", "within"})
_VALID_CLOSED = frozenset({"both", "left", "right", "neither"})
_NEAREST_OPS = frozenset({"eq", "in"})
_OP_SYMBOLS = {
    "eq": "==",
    "ne": "!=",
    "lt": "<",
    "le": "<=",
    "gt": ">",
    "ge": ">=",
}


# A DuckDB relation and all its projections share one connection, even across
# sessions. The worker and synchronous callers must take the same lock.
_connection_locks = weakref.WeakValueDictionary()
_registry_lock = threading.Lock()


def _duckdb_lock(q):
    if not isinstance(q, NarwhalsQueryable) or not q.frame.implementation.is_duckdb():
        return nullcontext()
    # Older DuckDB versions don't expose the connection. Serialize those together.
    key = id(getattr(q.to_native(), "_con", None))
    with _registry_lock:
        return _connection_locks.setdefault(key, threading.RLock())


def _serialized(method):
    @wraps(method)
    def locked(q, *args, **kwargs):
        with _duckdb_lock(q):
            return method(q, *args, **kwargs)

    return locked


# ---------------------------------------------------------------------------
# Scalar / temporal helpers (no mandatory pandas import)
# ---------------------------------------------------------------------------


def _is_na(value: t.Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    # Avoid importing pandas just to check NaT; pd.NaT has __class__.__name__ == "NaTType".
    cls_name = type(value).__name__
    if cls_name in ("NaTType", "NAType"):
        return True
    return False


def vectorisable(dtype: t.Any) -> bool:
    """Whether column reductions handle *dtype* on every backend: integers, float32 or float64.

    Other numeric dtypes, e.g. half floats or decimals, take the per-value path.
    """
    return dtype.is_integer() or dtype in (nw.Float32, nw.Float64)


def _unwrap_scalar(value: t.Any) -> t.Any:
    """Unbox a scalar, retaining Timestamp when datetime would lose nanoseconds."""
    if _is_na(value):
        return None
    if type(value).__name__ == "datetime64":
        import pandas as pd

        ts = pd.Timestamp(value)
        if pd.isna(ts):
            return None
        value = ts
    if isinstance(value, dt.datetime) and getattr(value, "nanosecond", 0):
        return value
    if hasattr(value, "to_pydatetime") and callable(value.to_pydatetime):
        try:
            return value.to_pydatetime(warn=False)
        except TypeError:
            return value.to_pydatetime()
    if hasattr(value, "as_py") and callable(value.as_py):
        return value.as_py()
    item = getattr(value, "item", None)
    if callable(item) and getattr(value, "ndim", None) == 0:
        unwrapped = item()
        return None if _is_na(unwrapped) else unwrapped
    return value


def _temporal_kind(value: t.Any) -> str | None:
    if isinstance(value, dt.datetime):
        return "datetime"
    cls_name = type(value).__name__
    if cls_name in ("Timestamp", "datetime64"):
        return "datetime"
    if isinstance(value, dt.date):
        return "date"
    return None


def _as_datetime(value: t.Any) -> t.Any:
    """Return a numpy or pandas datetime as a Python datetime; NaT as None."""
    return _unwrap_scalar(value)


def _parse_datetime(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    if re.search(r"[.,]\d{7}", value):
        import pandas as pd

        return pd.Timestamp(value.replace(",", ".", 1))
    return parsed


def _parse_temporal(value: t.Any, kind: str | None) -> t.Any:
    if kind == "datetime" and isinstance(value, str):
        return _parse_datetime(value)
    if kind == "date" and isinstance(value, str):
        return dt.date.fromisoformat(value)
    return value


def _short(value: t.Any) -> str:
    if _temporal_kind(value) == "datetime":
        py = _as_datetime(value)
        if py is None:
            return "NaT"
        if isinstance(py, dt.datetime):
            if py.hour == 0 and py.minute == 0 and py.second == 0 and py.microsecond == 0:
                return py.strftime("%Y-%m-%d")
            return py.strftime("%Y-%m-%d %H:%M:%S")
        return py.isoformat()
    return str(value)


def _is_number(value: t.Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


_FIXED_OFFSET_RE = re.compile(
    r"^(?:UTC)?([+-])(\d{2})(?::?(\d{2}))?(?::?(\d{2}))?$",
    re.IGNORECASE,
)


def _zone(name: str) -> dt.tzinfo:
    stripped = name.strip()
    if stripped.upper() in ("UTC", "Z"):
        return dt.UTC
    if (match := _FIXED_OFFSET_RE.match(stripped)) is not None:
        sign = 1 if match.group(1) == "+" else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        seconds = int(match.group(4) or 0)
        if minutes < 60 and seconds < 60:
            return dt.timezone(sign * dt.timedelta(hours=hours, minutes=minutes, seconds=seconds))
    return ZoneInfo(name)


def _comparable_pandas(value: t.Any, column: pd.Series) -> t.Any:
    """Return *value* aligned to a pandas datetime column's dtype/timezone."""
    import pandas as pd

    if value is None or not pd.api.types.is_datetime64_any_dtype(column.dtype):
        return value
    if (isinstance(value, dt.date) or type(value).__name__ == "datetime64") and not pd.isna(value):
        stamp = pd.Timestamp(value)
        zone = getattr(column.dtype, "tz", None)
        if zone is not None:
            stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp
            stamp = stamp.tz_convert(zone)
        elif stamp.tzinfo is not None:
            stamp = stamp.tz_convert("UTC").tz_localize(None)
        return stamp
    return value


# ---------------------------------------------------------------------------
# Protocol and data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ColumnMeta:
    """Metadata describing one column, coordinate, or variable of a :class:`Queryable`."""

    name: str
    dtype: str
    label: str | None = None
    kind: ColumnKind | None = None
    units: str | None = None
    role: ColumnRole = "column"
    nullable: bool = True
    attrs: Mapping[str, t.Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UnappliedFilter:
    """A predicate that a :class:`Queryable` could not apply, and why."""

    column: str
    reason: str


@dataclass(frozen=True)
class Predicate:
    """Backend-neutral filter predicate on columns or coordinates.

    ``op`` names the comparison:

    - ``"in"`` / ``"not_in"``: membership against ``values``.
    - ``"range"``: interval ``(start, end)`` where either bound may be ``None``;
      ``closed`` is ``"both"``, ``"left"``, ``"right"``, or ``"neither"``.
    - ``"eq"`` / ``"ne"`` / ``"lt"`` / ``"le"`` / ``"gt"`` / ``"ge"``:
      comparison against a single value (stored as a 1-tuple in ``values``;
      a bare scalar is accepted and wrapped).
    - ``"within"``: ``(field, y)`` inside a Box, Circle or Polygon.
    - ``"contains"``: literal substring match against a single string.
    - ``"is_null"`` / ``"is_not_null"``: null checks (``values`` is ``()``).

    ``nearest=True`` (only valid for ``"eq"`` and ``"in"``) asks gridded
    backends to select the nearest coordinate value.
    """

    field: str
    op: PredicateOp
    values: tuple[t.Any, ...] = ()
    closed: RangeClosed = "both"
    nearest: bool = False
    y: str | None = None

    def __post_init__(self) -> None:
        """Normalize ``values`` to a tuple and validate the predicate."""
        if self.op not in _VALID_OPS:
            allowed = ", ".join(repr(op) for op in sorted(_VALID_OPS))
            raise ValueError(f"Unsupported predicate op {self.op!r}; expected one of {allowed}.")
        if self.closed not in _VALID_CLOSED:
            raise ValueError(
                f"A range is closed on 'both', 'left', 'right' or 'neither', not {self.closed!r}."
            )
        if self.nearest and self.op not in _NEAREST_OPS:
            raise ValueError(f"nearest=True is only supported for 'eq' and 'in', not {self.op!r}.")

        raw = self.values
        if self.op == "within":
            if not isinstance(self.y, str) or not self.y:
                raise ValueError("A within predicate needs a second field y.")
            vals = tuple(raw) if isinstance(raw, (tuple, list)) else (raw,)
            if len(vals) != 1 or not isinstance(vals[0], Shape):
                raise ValueError("A within predicate needs one Box, Circle or Polygon.")
            object.__setattr__(self, "values", vals)
        elif self.y is not None:
            raise ValueError("Only within predicates accept a second field y.")
        elif self.op in _NULLARY_OPS:
            vals = (
                tuple(raw)
                if isinstance(raw, (tuple, list))
                else ((raw,) if raw is not None else ())
            )
            if vals:
                raise ValueError(f"Predicate op {self.op!r} takes no values, got {vals!r}.")
            object.__setattr__(self, "values", ())
        elif self.op in _UNARY_OPS:
            if isinstance(raw, tuple):
                if len(raw) != 1:
                    raise ValueError(
                        f"Predicate op {self.op!r} takes a single value, got {raw!r}."
                    )
                object.__setattr__(self, "values", raw)
            else:
                object.__setattr__(self, "values", (raw,))
        elif self.op == "range":
            if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
                raise ValueError(f"A range predicate takes (start, end), got {raw!r}.")
            vals = tuple(raw)
            if len(vals) != 2:
                raise ValueError(f"A range predicate takes (start, end), got {vals!r}.")
            object.__setattr__(self, "values", vals)
        else:
            if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
                raise ValueError(
                    f"Predicate op {self.op!r} takes an iterable of values, got {raw!r}."
                )
            object.__setattr__(self, "values", tuple(raw))

    @property
    def fields(self) -> tuple[str, ...]:
        return (self.field,) if self.y is None else (self.field, self.y)

    @property
    def column(self) -> str:
        """Alias for :attr:`field`, matching tabular column terminology."""
        return self.field

    @property
    def value(self) -> t.Any:
        """Single scalar value for unary ops, ``None`` for null checks, else ``values``."""
        if self.op in _UNARY_OPS:
            return self.values[0]
        if self.op in _NULLARY_OPS:
            return None
        return self.values

    def mask(self, frame: pd.DataFrame) -> pd.Series:
        """Return a boolean pandas Series indicating which rows of *frame* match.

        Bounds and values are made comparable with the column: on a datetime
        column dates become midnights, and naive datetimes, which charts
        report in UTC, are converted to the column's timezone. A range on an
        unordered categorical column raises ``ValueError``.
        """
        import pandas as pd

        column = frame[self.field]
        if self.op == "within":
            coords = [frame[f].to_numpy(dtype=float, na_value=float("nan")) for f in self.fields]
            return pd.Series(within_mask(self.values[0], *coords), index=frame.index)
        if self.op == "in":
            if not self.values:
                return pd.Series(False, index=frame.index)
            has_null = any(v is None for v in self.values)
            non_null = [_comparable_pandas(v, column) for v in self.values if v is not None]
            if not non_null:
                return column.isna()
            mask = column.isin(non_null)
            return (mask | column.isna()) if has_null else (mask & column.notna())
        if self.op == "not_in":
            if not self.values:
                return pd.Series(True, index=frame.index)
            non_null = [_comparable_pandas(v, column) for v in self.values if v is not None]
            if not non_null:
                return column.notna()
            return (~column.isin(non_null)) & column.notna()
        if self.op == "is_null":
            return column.isna()
        if self.op == "is_not_null":
            return column.notna()
        if self.op == "contains":
            return column.astype("string").str.contains(str(self.values[0]), regex=False, na=False)
        if self.op in ("eq", "ne", "lt", "le", "gt", "ge"):
            target = _comparable_pandas(self.values[0], column)
            if self.op == "eq":
                return column.isna() if target is None else column == target
            if self.op == "ne":
                return column.notna() if target is None else ((column != target) & column.notna())
            if isinstance(column.dtype, pd.CategoricalDtype) and not column.dtype.ordered:
                raise ValueError(
                    f"The column {self.field!r} holds unordered categories, so it cannot be ordered."
                )
            if self.op == "lt":
                return column < target
            if self.op == "le":
                return column <= target
            if self.op == "gt":
                return column > target
            return column >= target
        # range
        if isinstance(column.dtype, pd.CategoricalDtype) and not column.dtype.ordered:
            raise ValueError(
                f"The column {self.field!r} holds unordered categories, so it has no range to "
                "select; select its values instead."
            )
        start, end = (_comparable_pandas(v, column) for v in self.values)
        keep = pd.Series(True, index=frame.index)
        if start is not None:
            keep &= (column > start) if self.closed in ("right", "neither") else (column >= start)
        if end is not None:
            keep &= (column < end) if self.closed in ("left", "neither") else (column <= end)
        return keep

    def to_dict(self) -> dict[str, t.Any]:
        """Return the predicate as a dict JSON can hold.

        Dates and datetimes are written in ISO format, and ``types`` names
        the kind of each value that was one, e.g. ``[None, "datetime"]``.
        """
        if self.op == "within":
            return {
                "field": self.field,
                "y": self.y,
                "op": self.op,
                "values": [self.values[0].to_dict()],
            }
        values, types = [], []
        for value in self.values:
            kind = _temporal_kind(value)
            types.append(kind)
            if kind is not None:
                value = _as_datetime(value)
                kind = None if value is None else kind
            types[-1] = kind
            values.append(_unwrap_scalar(value) if kind is None else value.isoformat())
        data: dict[str, t.Any] = {
            "field": self.field,
            "op": self.op,
            "values": values,
            "closed": self.closed,
        }
        if self.nearest:
            data["nearest"] = True
        if any(types):
            data["types"] = types
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, t.Any]) -> Predicate:
        """Return the predicate :meth:`to_dict` described."""
        raw_values = data.get("values") or ()
        if data["op"] == "within":
            raw_values = [shape_from_dict(v) for v in raw_values]
        types = data.get("types") or [None] * len(raw_values)
        values = tuple(
            _parse_temporal(value, kind) for value, kind in zip(raw_values, types, strict=True)
        )
        return cls(
            data["field"],
            data["op"],
            values,
            data.get("closed", "both"),
            bool(data.get("nearest", False)),
            data.get("y"),
        )

    def __str__(self) -> str:
        """Describe the predicate, e.g. ``category in [A, B]`` or ``10 <= price < 20``."""
        if self.op == "within":
            return f"({self.field}, {self.y}) within {type(self.values[0]).__name__}"
        suffix = " (nearest)" if self.nearest else ""
        if self.op == "in":
            return f"{self.field} in [{', '.join(map(_short, self.values))}]{suffix}"
        if self.op == "not_in":
            return f"{self.field} not in [{', '.join(map(_short, self.values))}]"
        if self.op == "is_null":
            return f"{self.field} is null"
        if self.op == "is_not_null":
            return f"{self.field} is not null"
        if self.op == "contains":
            return f"{self.field} contains {_short(self.values[0])}"
        if self.op in _OP_SYMBOLS:
            return f"{self.field} {_OP_SYMBOLS[self.op]} {_short(self.values[0])}{suffix}"
        start, end = (None if v is None else _short(v) for v in self.values)
        lower_op = "<" if self.closed in ("right", "neither") else "<="
        lower_single = ">" if self.closed in ("right", "neither") else ">="
        upper_op = "<" if self.closed in ("left", "neither") else "<="
        if start is None:
            return f"{self.field} {upper_op} {end}"
        if end is None:
            return f"{self.field} {lower_single} {start}"
        return f"{start} {lower_op} {self.field} {upper_op} {end}"


@t.runtime_checkable
class Queryable(t.Protocol):
    """Backend-neutral lazy push-down protocol for tabular and gridded data.

    Implementations must treat :meth:`apply_filters` as pure and immutable: it
    returns a new ``Queryable`` and never mutates ``self`` or any upstream
    source.

    Gridded implementations (such as an xarray adapter or a gridded Lumen
    pipeline) may also implement ``to_dataset() -> xr.Dataset | None``.
    The optional methods that let FlowDash push more work down to the source
    are described by :class:`LazyQueryable`.
    """

    def schema(self) -> dict[str, ColumnMeta]:
        """Return metadata for every column, keyed by name."""
        ...

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        """Return up to *limit* distinct non-null values of *col*."""
        ...

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[Queryable, list[UnappliedFilter]]:
        """Return ``(filtered, unapplied)`` without mutating ``self``."""
        ...

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[t.Any]:
        """Materialize rows as an eager Narwhals :class:`~narwhals.DataFrame`."""
        ...


GroupHow = t.Literal["sum", "mean", "min", "max", "count", "size"]


class LazyQueryable(Queryable, t.Protocol):
    """The optional methods a :class:`Queryable` may implement to push more work down.

    Each method is optional on its own: FlowDash looks each one up with
    :func:`lazy_method` and falls back to fetching rows through
    :meth:`~Queryable.to_frame` when it is missing. Methods returning a
    ``Queryable`` must not mutate ``self``, as for :meth:`~Queryable.apply_filters`.

    ``predicate_ops`` names the predicate ops the source supports; only sources
    listing ``"within"`` receive geometry predicates. ``column_span`` supplies
    the bounds of a range filter without enumerating distinct values.
    ``select`` projects to columns, and must not mean anything else (such as
    row selection), since :func:`queryable_frame` calls it before fetching
    rows. ``sorted`` and ``grouped`` back the sort and group steps of an edge
    transform, and ``sorted`` the *sort* of :func:`queryable_frame`.

    An implementation whose :meth:`~Queryable.apply_filters` takes predicates on
    columns beyond its :meth:`~Queryable.schema`, e.g. a query that filters the
    rows it aggregates on columns it does not return, may implement
    ``filterable_columns`` naming every column a filter on it may use, and
    ``filter_values`` returning the values a ``select`` filter on *column*
    offers, or the ``(min, max)`` a ``range`` filter spans. It follows the rule
    of a schema column: ``(min, max)`` for an integer, number, date or datetime
    column, distinct values for any other, because a range filter takes its
    bounds only from a pair. FlowDash's built-in views then offer those columns
    to global filters and hand their predicates to :meth:`~Queryable.apply_filters`.
    """

    def predicate_ops(self) -> set[str]:
        """Return the predicate ops :meth:`~Queryable.apply_filters` supports."""
        ...

    def column_span(self, col: str) -> tuple[t.Any, t.Any] | None:
        """Return ``(min, max)`` of a numeric or temporal *col*, or ``None``."""
        ...

    def select(self, columns: Sequence[str]) -> Queryable:
        """Return a ``Queryable`` limited to *columns*."""
        ...

    def sorted(self, order: Sequence[tuple[str, bool]]) -> Queryable:
        """Return a ``Queryable`` sorted by ``(column, descending)`` pairs, nulls last."""
        ...

    def grouped(self, by: str, column: str, how: GroupHow, top: int = 0) -> Queryable:
        """Return one row per non-null value of *by* with *column* reduced by *how*, largest first.

        The result has the columns *by* and *column*; ``size`` counts every row
        of a group, ``count`` its non-null values of *column*. A positive *top*
        keeps only that many rows. Breaking ties by *by* keeps the order stable
        between runs.
        """
        ...

    def filterable_columns(self) -> Sequence[str] | None:
        """Return every column a filter on this source may use."""
        ...

    def filter_values(self, column: str) -> list[t.Any] | tuple[t.Any, t.Any] | None:
        """Return the values or ``(min, max)`` a global filter on *column* offers."""
        ...


LazyMethod = t.Literal[
    "predicate_ops",
    "column_span",
    "select",
    "sorted",
    "grouped",
    "filterable_columns",
    "filter_values",
]
_LAZY_METHODS: frozenset[str] = frozenset(t.get_args(LazyMethod))


def lazy_method(q: Queryable, name: LazyMethod) -> Callable[..., t.Any] | None:
    """Return *q*'s implementation of the optional :class:`LazyQueryable` method *name*, or ``None``."""
    if name not in _LAZY_METHODS:
        raise ValueError(f"{name!r} is not a LazyQueryable method.")
    method = getattr(q, name, None)
    return method if callable(method) else None


# ---------------------------------------------------------------------------
# NarwhalsQueryable
# ---------------------------------------------------------------------------


def apply_predicates(q: Queryable, predicates: Sequence[Predicate]):
    """Keep geometry out of third-party backends unless they explicitly opt in."""
    ops = lazy_method(q, "predicate_ops")
    if any(p.op == "within" for p in predicates) and (ops is None or "within" not in ops()):
        skipped = [
            UnappliedFilter(p.field, "this source cannot test points within a shape")
            for p in predicates
            if p.op == "within"
        ]
        rest = [p for p in predicates if p.op != "within"]
        filtered, errors = q.apply_filters(rest) if rest else (q, [])
        return filtered, [*errors, *skipped]
    return q.apply_filters(predicates)


class _FilterMismatch(ValueError):
    """Raised internally when a predicate cannot be coerced to a column's type."""


_UNCOMPARABLE = "holds values the filter cannot be compared with"
_OUT_OF_RANGE = "number outside the column's finite range"
_FILTER_ERRORS = (TypeError, ValueError, OverflowError, nw.exceptions.NarwhalsError)
_INTEGER_BOUNDS = {
    f"Int{bits}": (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1) for bits in (8, 16, 32, 64, 128)
} | {f"UInt{bits}": (0, 2**bits - 1) for bits in (8, 16, 32, 64, 128)}


def _wrap_narwhals(obj: t.Any) -> nw.DataFrame[t.Any] | nw.LazyFrame[t.Any] | None:
    """Return *obj* as a Narwhals DataFrame/LazyFrame, or None if not a supported frame."""
    if isinstance(obj, (nw.DataFrame, nw.LazyFrame)):
        return obj
    if obj is None or isinstance(obj, (str, bytes, int, float, bool, list, tuple, dict, set)):
        return None
    try:
        wrapped = nw.from_native(obj, pass_through=True)
    except (TypeError, ValueError):
        return None
    if isinstance(wrapped, (nw.DataFrame, nw.LazyFrame)):
        return wrapped
    return None


def _is_unordered_categorical(
    nw_frame: nw.DataFrame[t.Any] | nw.LazyFrame[t.Any], col: str, dtype: nw.dtypes.DType
) -> bool:
    """Return whether *col* holds unordered categories (cannot be range-compared)."""
    if dtype == nw.Categorical:
        # In Narwhals 2.x, ordered pandas Categorical maps to nw.Enum, unordered to nw.Categorical.
        # Double-check pandas native dtype in case an implementation maps ordered differently.
        if isinstance(nw_frame, nw.DataFrame):
            native = nw_frame.to_native()
            if hasattr(native, "dtypes") and hasattr(native.dtypes, "__getitem__"):
                try:
                    native_dtype = native.dtypes[col]
                    if hasattr(native_dtype, "ordered"):
                        return not bool(native_dtype.ordered)
                except Exception:
                    pass
        return True
    return False


def _categorical_has_string_categories(
    nw_frame: nw.DataFrame[t.Any] | nw.LazyFrame[t.Any], col: str, dtype: nw.dtypes.DType
) -> bool:
    """Return whether a categorical/enum column holds string categories."""
    if isinstance(dtype, nw.Enum):
        cats = getattr(dtype, "categories", None)
        return cats is not None and len(cats) > 0 and isinstance(cats[0], str)
    if isinstance(nw_frame, nw.DataFrame):
        native = nw_frame.to_native()
        if hasattr(native, "dtypes") and hasattr(native.dtypes, "__getitem__"):
            try:
                native_dtype = native.dtypes[col]
                if hasattr(native_dtype, "categories"):
                    cats = native_dtype.categories
                    return len(cats) > 0 and isinstance(cats[0], str)
            except Exception:
                pass
        schema = getattr(native, "schema", None)
        if schema is not None and hasattr(schema, "field"):
            try:
                field_type = schema.field(col).type
                val_type = getattr(field_type, "value_type", None)
                if val_type is not None:
                    return str(val_type) in ("string", "large_string", "string_view")
            except Exception:
                pass
    return nw_frame.implementation.is_polars()


def _dtype_kind(
    nw_frame: nw.DataFrame[t.Any] | nw.LazyFrame[t.Any], col: str, dtype: nw.dtypes.DType
) -> ColumnKind:
    """Return the semantic :data:`ColumnKind` of Narwhals *dtype*."""
    if dtype == nw.Boolean:
        return "boolean"
    if dtype.is_integer():
        return "integer"
    if dtype.is_numeric():
        return "number"
    if isinstance(dtype, nw.Datetime) or dtype == nw.Datetime:
        return "datetime"
    if dtype == nw.Date:
        return "date"
    if isinstance(dtype, (nw.Categorical, nw.Enum)) or dtype in (nw.Categorical, nw.Enum):
        return "categorical"
    if dtype == nw.String:
        return "string"
    if dtype == nw.Object and isinstance(nw_frame, nw.DataFrame):
        non_null = nw_frame.select(col).drop_nulls().head(1)[col].to_list()
        if non_null:
            first = _unwrap_scalar(non_null[0])
            if isinstance(first, dt.datetime):
                return "datetime"
            if isinstance(first, dt.date):
                return "date"
            if isinstance(first, str):
                return "string"
            if isinstance(first, bool):
                return "boolean"
            if _is_number(first):
                return "integer" if isinstance(first, int) else "number"
    return "other"


def _to_number(value: t.Any) -> int | float | Decimal | None:
    # _unwrap_scalar treats a floating NaN as missing, but it must not select nulls.
    if isinstance(value, Real) and not isinstance(value, Integral):
        value = float(value)
    else:
        value = _unwrap_scalar(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise _FilterMismatch(f"holds numbers, and {value!r} is not one")
    if value is None or _is_number(value):
        return value
    if isinstance(value, (str, Decimal)):
        try:
            number = Decimal(value)
        except InvalidOperation:
            pass
        else:
            if number.is_finite():
                # Avoid expanding a short exponent string into an unbounded Python int.
                if number.adjusted() < 38 and number == number.to_integral_value():
                    return int(number)
                return number
    raise _FilterMismatch(f"holds numbers, and {value!r} is not one")


def _to_date(value: t.Any) -> dt.date | None:
    value = _unwrap_scalar(value)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            raise _FilterMismatch(f"holds dates, and {value!r} is not one") from None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    raise _FilterMismatch(f"holds dates, and {value!r} is not one")


def _datetime_value(value: t.Any) -> dt.datetime | None:
    value = _unwrap_scalar(value)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = _parse_datetime(value)
        except ValueError:
            raise _FilterMismatch(f"holds dates, and {value!r} is not one") from None
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        value = dt.datetime.combine(value, dt.time())
    if not isinstance(value, dt.datetime):
        raise _FilterMismatch(f"holds dates, and {value!r} is not one")
    return value


def _to_datetime(value: t.Any, time_zone: str | None) -> dt.datetime | None:
    value = _datetime_value(value)
    if value is None:
        return None
    if time_zone is not None:
        tz = _zone(time_zone)
        if value.tzinfo is None:
            return value.replace(tzinfo=dt.UTC).astimezone(tz)
        return value.astimezone(tz)
    if value.tzinfo is not None:
        return value.astimezone(dt.UTC).replace(tzinfo=None)
    return value


def _to_text(value: t.Any) -> str | None:
    value = _unwrap_scalar(value)
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value)


def _to_bool(value: t.Any) -> bool | None:
    value = _unwrap_scalar(value)
    if value is None or isinstance(value, bool):
        return value
    raise _FilterMismatch(f"holds booleans, and {value!r} is not one")


def coerce_values(predicate: Predicate, kind: ColumnKind) -> tuple[t.Any, ...]:
    """Parse filter values without rounding numeric strings or changing time zones.

    Return integers or Decimal for numeric text. Backends align datetimes
    with the target column's time zone. Raise ValueError on a mismatch.
    """
    return _coerce_values(predicate, kind, None, False, coerce_datetime=_datetime_value)


def _coerce_values(
    p: Predicate,
    kind: ColumnKind,
    dtype: t.Any,
    unordered_cat: bool,
    string_cat: bool = False,
    *,
    numeric_cat: bool = False,
    coerce_datetime: Callable[[t.Any], t.Any] | None = None,
) -> tuple[t.Any, ...]:
    """Coerce *p.values* to match the column's semantic kind and dtype."""
    if p.op in _NULLARY_OPS:
        return ()
    if p.op == "contains":
        if kind not in ("string", "categorical"):
            raise _FilterMismatch(f"holds {kind} values, which cannot be searched as text")
        val = _unwrap_scalar(p.values[0])
        if not isinstance(val, str):
            raise _FilterMismatch(f"contains expects a string, got {val!r}")
        return (val,)

    if p.op in ("lt", "le", "gt", "ge") and _unwrap_scalar(p.values[0]) is None:
        raise _FilterMismatch(f"{p.op!r} requires a non-null value")

    if kind == "categorical":
        if p.op in ("range", "lt", "le", "gt", "ge") and unordered_cat:
            raise _FilterMismatch("holds unordered categories, which have no range")
        if p.op in ("in", "not_in", "eq", "ne") and string_cat:
            return tuple(_to_text(v) for v in p.values)
        if numeric_cat:
            return tuple(_to_number(v) for v in p.values)
        return tuple(_unwrap_scalar(v) for v in p.values)

    if kind in ("integer", "number"):
        numbers = tuple(_to_number(v) for v in p.values)
        if dtype in (nw.Float32, nw.Float64):
            numbers = tuple(float(v) if isinstance(v, Decimal) else v for v in numbers)
            if any(isinstance(v, float) and not math.isfinite(v) for v in numbers):
                raise _FilterMismatch(_OUT_OF_RANGE)
        elif isinstance(dtype, nw.Decimal):
            # Bind at the column's scale, rejecting any loss of precision before execution.
            context = Context(prec=dtype.precision, traps=[InvalidOperation, Inexact])
            unit = Decimal(1).scaleb(-dtype.scale)
            try:
                numbers = tuple(
                    None if v is None else context.quantize(Decimal(str(v)), unit) for v in numbers
                )
            except (InvalidOperation, Inexact):
                raise _FilterMismatch(_OUT_OF_RANGE) from None
        return numbers

    if kind == "date":
        return tuple(_to_date(v) for v in p.values)

    if kind == "datetime":
        if coerce_datetime is not None:
            return tuple(coerce_datetime(v) for v in p.values)
        tz = getattr(dtype, "time_zone", None)
        return tuple(_to_datetime(v, tz) for v in p.values)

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


def _integer_predicate(p: Predicate, dtype: nw.dtypes.DType) -> Predicate:
    """Use integer literals so backends neither truncate fractions nor round IDs to floats."""
    lo, hi = _INTEGER_BOUNDS[str(dtype)]
    if any(v is not None and not lo <= v <= hi for v in p.values):
        raise _FilterMismatch(_OUT_OF_RANGE)
    if all(v is None or isinstance(v, int) for v in p.values):
        return p
    if p.op == "range":
        start, end = p.values
        lower = math.ceil if p.closed in ("left", "both") else math.floor
        upper = math.floor if p.closed in ("right", "both") else math.ceil
        values = (None if start is None else lower(start), None if end is None else upper(end))
    elif p.op in ("lt", "le", "gt", "ge"):
        bound = math.floor if p.op in ("gt", "le") else math.ceil
        values = (bound(p.value),)
    else:
        # A fractional value can never equal an integer, even in a membership list.
        values = tuple(None if v is None else int(v) for v in p.values if v is None or int(v) == v)
        if not values:
            return Predicate(p.field, "is_not_null" if p.op in ("ne", "not_in") else "in")
    return replace(p, values=values)


def _predicate_expr(
    p: Predicate, kind: ColumnKind, implementation: nw.Implementation
) -> nw.Expr | None:
    """Build a Narwhals filter expression for a coerced predicate, or None for a no-op."""
    col = nw.col(p.field)
    values = p.values
    if kind == "datetime" and any(getattr(v, "nanosecond", 0) for v in values):
        # Several backends lower datetime literals to microseconds. DuckDB
        # accepts TIMESTAMP_NS literals but has no Narwhals dt.timestamp.
        if implementation.is_duckdb():
            if any(v is not None and v.tzinfo is not None for v in values):
                raise _FilterMismatch("DuckDB cannot compare timezone-aware nanoseconds")
            values = tuple(
                nw.lit(v.isoformat()).cast(nw.Datetime("ns")) if v is not None else None
                for v in values
            )
        elif not implementation.is_pandas():
            import pandas as pd

            col = col.dt.timestamp("ns")
            values = tuple(pd.Timestamp(v).value if v is not None else None for v in values)
    if p.op == "is_null":
        return col.is_null()
    if p.op == "is_not_null":
        return ~col.is_null()
    if p.op in ("in", "not_in"):
        if not values:
            return None if p.op == "not_in" else col.is_null() & (~col.is_null())
        non_null = [v for v in values if v is not None]
        if not non_null:
            return col.is_null() if p.op == "in" else ~col.is_null()
        if isinstance(non_null[0], nw.Expr):
            matches = nw.any_horizontal([col == v for v in non_null], ignore_nulls=False)
        else:
            matches = col.is_in(non_null)
        matches = matches.fill_null(False)
        if p.op == "not_in":
            return (~matches) & (~col.is_null())
        return (matches | col.is_null()) if len(non_null) < len(values) else matches
    if p.op == "contains":
        target_col = col.cast(nw.String) if kind == "categorical" else col
        return target_col.str.contains(values[0], literal=True).fill_null(False)
    if p.op == "eq":
        return col.is_null() if values[0] is None else (col == values[0])
    if p.op == "ne":
        return (~col.is_null()) if values[0] is None else ((col != values[0]) & (~col.is_null()))
    if p.op == "lt":
        return col < values[0]
    if p.op == "le":
        return col <= values[0]
    if p.op == "gt":
        return col > values[0]
    if p.op == "ge":
        return col >= values[0]
    # range
    start, end = values
    parts: list[nw.Expr] = []
    if start is not None:
        parts.append((col > start) if p.closed in ("right", "neither") else (col >= start))
    if end is not None:
        parts.append((col < end) if p.closed in ("left", "neither") else (col <= end))
    if not parts:
        return None
    expr = parts[0]
    for part in parts[1:]:
        expr = expr & part
    return expr


class NarwhalsQueryable:
    """Immutable :class:`Queryable` adapter over any Narwhals-compatible frame.

    Accepts pandas DataFrames, Polars DataFrames and LazyFrames, PyArrow Tables,
    DuckDB Relations, Ibis Tables, cuDF DataFrames, or already-wrapped
    :class:`narwhals.DataFrame` / :class:`narwhals.LazyFrame` objects.
    """

    def __init__(self, frame: t.Any) -> None:
        nw_frame = _wrap_narwhals(frame)
        if nw_frame is None:
            raise TypeError(
                f"NarwhalsQueryable expects a Narwhals-compatible frame, got {type(frame).__name__}."
            )
        self._frame: nw.DataFrame[t.Any] | nw.LazyFrame[t.Any] = nw_frame
        self._schema_cache: dict[str, ColumnMeta] | None = None

    @property
    def frame(self) -> nw.DataFrame[t.Any] | nw.LazyFrame[t.Any]:
        """The underlying Narwhals DataFrame or LazyFrame."""
        return self._frame

    @property
    def is_lazy(self) -> bool:
        """Whether the wrapped frame is lazy (Polars LazyFrame, DuckDB, Ibis, ...)."""
        return isinstance(self._frame, nw.LazyFrame)

    def to_native(self) -> t.Any:
        """Return the underlying native frame without collecting a lazy plan."""
        return self._frame.to_native()

    def schema(self) -> dict[str, ColumnMeta]:
        """Return column metadata via ``collect_schema()`` without materializing lazy frames."""
        if self._schema_cache is None:
            nw_schema = self._frame.collect_schema()
            self._schema_cache = {
                str(name): ColumnMeta(
                    name=str(name),
                    dtype=str(dtype),
                    kind=_dtype_kind(self._frame, name, dtype),
                )
                for name, dtype in nw_schema.items()
            }
        return dict(self._schema_cache)

    @_serialized
    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        """Return up to *limit* distinct non-null values of *col*."""
        nw_schema = self._frame.collect_schema()
        if col not in nw_schema:
            raise KeyError(f"Unknown column {col!r}.")
        if limit <= 0:
            return []
        dtype = nw_schema[col]
        sub = self._frame.select(col).drop_nulls()
        if dtype.is_float():
            sub = sub.filter(~nw.col(col).is_nan())
        sub = sub.unique().head(limit)
        if isinstance(sub, nw.LazyFrame):
            sub = sub.collect()
        values = list(
            dict.fromkeys(
                v for raw in sub[col].to_list() if (v := _unwrap_scalar(raw)) is not None
            )
        )
        try:
            return sorted(values)
        except TypeError:
            return sorted(values, key=str)

    @_serialized
    def column_span(self, col: str) -> tuple[t.Any, t.Any] | None:
        """Return ``(min, max)`` for a numeric or temporal column, or ``None``."""
        meta = self.schema().get(col)
        if meta is None or meta.kind not in ("integer", "number", "datetime", "date"):
            return None
        try:
            agg = self._frame.select(
                nw.col(col).min().alias("__lo"),
                nw.col(col).max().alias("__hi"),
            )
            if isinstance(agg, nw.LazyFrame):
                agg = agg.collect()
        except Exception:
            return None
        if len(agg) == 0:
            return None
        lo = _unwrap_scalar(agg["__lo"][0])
        hi = _unwrap_scalar(agg["__hi"][0])
        if lo is None or hi is None:
            return None
        return lo, hi

    def predicate_ops(self) -> set[str]:
        ops = set(_VALID_OPS)
        if self.is_lazy and self.frame.implementation not in (
            nw.Implementation.DUCKDB,
            nw.Implementation.POLARS,
        ):
            ops.remove("within")
        return ops

    def _prepare_predicates(
        self, predicates: Sequence[Predicate]
    ) -> tuple[list[tuple[Predicate, nw.Expr | None]], list[UnappliedFilter]]:
        nw_schema = self._frame.collect_schema()
        meta_map = self.schema()
        current = self._frame
        unapplied: list[UnappliedFilter] = []
        prepared: list[tuple[Predicate, nw.Expr | None]] = []
        for p in predicates:
            if p.nearest:
                unapplied.append(
                    UnappliedFilter(
                        p.column,
                        "nearest matching is only supported on gridded coordinates",
                    )
                )
                continue
            missing = next((f for f in p.fields if f not in nw_schema), None)
            if missing is not None:
                unapplied.append(UnappliedFilter(missing, f"no column {missing!r}"))
                continue
            if p.op == "within":
                invalid = next(
                    (f for f in p.fields if meta_map[f].kind not in ("number", "integer")), None
                )
                if invalid is not None:
                    unapplied.append(UnappliedFilter(invalid, f"{invalid!r} is not numeric"))
                elif "within" not in self.predicate_ops():
                    unapplied.append(
                        UnappliedFilter(p.field, "this source cannot test points within a shape")
                    )
                else:
                    # Resident charts need only the validated geometry, not a row mask.
                    prepared.append((p, None))
                continue
            dtype = nw_schema[p.column]
            meta = meta_map[p.column]
            kind: ColumnKind = meta.kind or "other"
            unordered_cat = _is_unordered_categorical(current, p.column, dtype)
            string_cat = (
                _categorical_has_string_categories(current, p.column, dtype)
                if kind == "categorical"
                else False
            )
            try:
                coerced = _coerce_values(p, kind, dtype, unordered_cat, string_cat=string_cat)
                p = replace(p, values=coerced)
                if dtype.is_integer():
                    p = _integer_predicate(p, dtype)
                expr = _predicate_expr(p, kind, current.implementation)
                if expr is not None:
                    prepared.append((p, expr))
            except _FilterMismatch as exc:
                unapplied.append(UnappliedFilter(p.column, str(exc)))
            except _FILTER_ERRORS:
                unapplied.append(UnappliedFilter(p.column, _UNCOMPARABLE))
        return prepared, unapplied

    @_serialized
    def _duckdb_scalar(self, expression: str):
        # Inspect the relation's connection without scanning rows or registering
        # a view (relation.query leaves one behind in DuckDB 1.x).
        probe = self.to_native().limit(0).aggregate("count(*)")
        return probe.project(expression).fetchall()[0][0]

    def _match_frame(self, prepared, *, filtering=False):
        """Build the same match flag for filtering rows and aggregating selected bins."""
        frame = self.frame
        names = set(self.schema())
        tests = []
        for p, expr in prepared:
            if expr is not None:
                tests.append(expr)
                continue
            shape = p.values[0]
            if self.is_lazy and not frame.implementation.is_duckdb():
                tests.append(within_expr(shape, *map(nw.col, p.fields)))
                continue
            flag = "__within"
            while flag in names:
                flag += "_"
            names.add(flag)
            if self.is_lazy:
                rel = frame.to_native()
                spatial = isinstance(shape, Polygon) and self._duckdb_scalar(
                    "(SELECT loaded FROM duckdb_extensions() WHERE extension_name = 'spatial')"
                )
                columns = ['"' + f.replace('"', '""') + '"' for f in p.fields]
                sql = within_sql(shape, *columns, spatial=spatial, flag=not filtering)
                frame = nw.from_native(rel.project(f'*, ({sql}) AS "{flag}"'))
            else:
                mask = within_mask(shape, *(frame[f].to_numpy() for f in p.fields))
                series = nw.new_series(flag, mask, backend=frame.implementation)
                frame = frame.with_columns(series)
            tests.append(nw.col(flag))
        return frame, nw.all_horizontal(tests, ignore_nulls=False) if tests else None

    @_serialized
    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[NarwhalsQueryable, list[UnappliedFilter]]:
        """Filter natively in Narwhals and return ``(new_queryable, unapplied)``."""
        if not predicates:
            return self, []
        prepared, unapplied = self._prepare_predicates(predicates)
        if not prepared:
            return self, unapplied
        if any(p.op == "within" for p, _ in prepared):
            frame, selected = self._match_frame(prepared, filtering=True)
            return NarwhalsQueryable(frame.filter(selected).select(list(self.schema()))), unapplied
        current = self._frame
        # Combine expressions so eager backends slice once instead of allocating per predicate.
        if len(prepared) > 1:
            combined = prepared[0][1]
            for _, expr in prepared[1:]:
                combined = combined & expr
            try:
                return NarwhalsQueryable(current.filter(combined)), unapplied
            except _FILTER_ERRORS:
                pass
        applied_any = False
        for p, expr in prepared:
            try:
                current = current.filter(expr)
                applied_any = True
            except _FILTER_ERRORS:
                unapplied.append(UnappliedFilter(p.column, _UNCOMPARABLE))
        if not applied_any:
            return self, unapplied
        return NarwhalsQueryable(current), unapplied

    @_serialized
    def select(self, columns: Sequence[str]) -> NarwhalsQueryable:
        """Return a new :class:`NarwhalsQueryable` projected to *columns* without collecting."""
        nw_schema = self._frame.collect_schema()
        keep = list(dict.fromkeys(str(c) for c in columns if str(c) in nw_schema))
        if not keep or keep == list(nw_schema):
            return self
        return NarwhalsQueryable(self._frame.select(keep))

    @_serialized
    def sorted(self, order: Sequence[tuple[str, bool]]) -> NarwhalsQueryable:
        """Return a new :class:`NarwhalsQueryable` sorted by ``(column, descending)`` pairs, nulls last."""
        nw_schema = self._frame.collect_schema()
        order = [(str(c), bool(d)) for c, d in order if str(c) in nw_schema]
        if not order:
            return self
        return NarwhalsQueryable(
            self._frame.sort(
                [c for c, _ in order], descending=[d for _, d in order], nulls_last=True
            )
        )

    @_serialized
    def grouped(self, by: str, column: str, how: GroupHow, top: int = 0) -> NarwhalsQueryable:
        """Return *column* reduced by *how* per non-null value of *by*, largest first, without collecting."""
        if top < 0:
            raise ValueError(f"top must be non-negative, got {top!r}.")
        nw_schema = self._frame.collect_schema()
        missing = next((c for c in (by, column) if c not in nw_schema), None)
        if missing is not None:
            raise KeyError(missing)
        if how == "size":
            reduced = nw.len()
        elif how in ("sum", "mean", "min", "max", "count"):
            reduced = getattr(nw.col(column), how)()
        else:
            raise ValueError(
                f"Unsupported grouping {how!r}; expected one of {t.get_args(GroupHow)}."
            )
        frame = (
            self._frame.group_by(by, drop_null_keys=True)
            .agg(reduced.alias(column))
            .sort([column, by], descending=[True, False], nulls_last=True)
        )
        if top > 0:
            frame = frame.head(top)
        return NarwhalsQueryable(frame)

    @_serialized
    def to_frame(
        self,
        *,
        limit: int | None = None,
        columns: Sequence[str] | None = None,
    ) -> nw.DataFrame[t.Any]:
        """Materialize as an eager Narwhals DataFrame, pushing *columns* and *limit* before collecting."""
        if limit is not None and limit < 0:
            raise ValueError(f"limit must be non-negative, got {limit!r}.")
        frame = self._frame
        if columns is not None:
            nw_schema = frame.collect_schema()
            keep = list(dict.fromkeys(str(c) for c in columns if str(c) in nw_schema))
            if keep and keep != list(nw_schema):
                frame = frame.select(keep)
        if limit is not None:
            frame = frame.head(limit)
        if isinstance(frame, nw.LazyFrame):
            return frame.collect()
        return frame

    def to_dataset(self) -> None:
        """Tabular frames have no gridded dataset representation."""
        return None


# ---------------------------------------------------------------------------
# Adapter registry and helpers
# ---------------------------------------------------------------------------

_ADAPTERS: list[Callable[[t.Any], Queryable | None]] = []
_SCALAR_NON_QUERYABLE_TYPES = (str, bytes, bytearray, int, float, bool, complex)
_QUERYABLE_MEMBERS = ("schema", "distinct_values", "apply_filters", "to_frame")


def _is_scalar(obj: t.Any) -> bool:
    return obj is None or type(obj) in _SCALAR_NON_QUERYABLE_TYPES


def _implements_queryable(obj: t.Any) -> bool:
    # Protocol.__instancecheck__ walks the MRO via inspect.getattr_static on every miss,
    # whereas issubclass() hits ABCMeta's cache and respects Queryable.register().
    if _is_scalar(obj):
        return False
    cls = type(obj)
    if cls is NarwhalsQueryable:
        return True
    if issubclass(cls, Queryable):
        return True
    try:
        inst_dict = object.__getattribute__(obj, "__dict__")
        has_member = not inst_dict.keys().isdisjoint(_QUERYABLE_MEMBERS)
    except (AttributeError, TypeError):
        return False
    return isinstance(obj, Queryable) if has_member else False


def register_queryable_adapter(adapter: Callable[[t.Any], Queryable | None]) -> None:
    """Register a factory ``adapter(obj) -> Queryable | None`` tried by :func:`as_queryable`."""
    if adapter not in _ADAPTERS:
        _ADAPTERS.append(adapter)


def try_as_queryable(obj: t.Any) -> Queryable | None:
    """Return *obj* as a :class:`Queryable` if supported, otherwise ``None``."""
    if _is_scalar(obj):
        return None
    if _implements_queryable(obj):
        return obj
    for adapter in _ADAPTERS:
        adapted = adapter(obj)
        if adapted is not None:
            return adapted
    if _wrap_narwhals(obj) is not None:
        return NarwhalsQueryable(obj)
    return None


def is_queryable(obj: t.Any) -> bool:
    """Return whether *obj* is a :class:`Queryable` or can be adapted to one."""
    if _is_scalar(obj):
        return False
    if (
        _implements_queryable(obj)
        or _is_pandas_dataframe(obj)
        or isinstance(obj, (nw.DataFrame, nw.LazyFrame))
    ):
        return True
    for adapter in _ADAPTERS:
        if adapter(obj) is not None:
            return True
    return _wrap_narwhals(obj) is not None


def as_queryable(obj: t.Any) -> Queryable:
    """Return *obj* unchanged if it is a :class:`Queryable`, else wrap it.

    Raises
    ------
    TypeError
        If *obj* is neither a :class:`Queryable` nor a supported frame/dataset.
    """
    adapted = try_as_queryable(obj)
    if adapted is not None:
        return adapted
    raise TypeError(f"Cannot adapt {type(obj).__name__} to a Queryable.")


def queryable_dataset(obj: t.Any) -> t.Any | None:
    """Return ``obj.to_dataset()`` when *obj* provides one, otherwise ``None``."""
    method = getattr(obj, "to_dataset", None)
    return method() if callable(method) else None


def queryable_span(q: Queryable, col: str) -> tuple[t.Any, t.Any] | None:
    """Return ``(min, max)`` for *col* on *q*, using ``column_span`` if available."""
    method = lazy_method(q, "column_span")
    if method is not None:
        return method(col)
    meta = q.schema().get(col)
    if meta is None or (
        meta.kind is not None and meta.kind not in ("integer", "number", "datetime", "date")
    ):
        return None
    try:
        values = [v for v in (_unwrap_scalar(x) for x in q.distinct_values(col)) if v is not None]
    except Exception:
        return None
    if not values:
        return None
    try:
        return min(values), max(values)
    except TypeError:
        return None


def _to_frame_accepts_columns(q: Queryable) -> bool:
    import inspect

    try:
        sig = inspect.signature(q.to_frame)
    except (TypeError, ValueError):
        return False
    return "columns" in sig.parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def queryable_frame(
    q: Queryable,
    *,
    columns: Sequence[str] | None = None,
    limit: int | None = None,
    sort: Sequence[tuple[str, bool]] | None = None,
    schema: Mapping[str, t.Any] | None = None,
) -> nw.DataFrame[t.Any]:
    """Materialize *q* as an eager Narwhals DataFrame, pushing *columns*, *sort* and *limit* down when supported.

    *sort* is a sequence of ``(column, descending)`` pairs applied before *limit* when *q* has a
    ``sorted`` method; queryables without one ignore it. *schema* is ``q.schema()`` when the
    caller already has it, so it is not asked again.
    """
    sorter = lazy_method(q, "sorted")
    if sort and sorter is not None:
        q = sorter(sort)
    keep: list[str] | None = None
    if columns is not None:
        schema = q.schema() if schema is None else schema
        keep = list(dict.fromkeys(str(c) for c in columns if str(c) in schema))
        if not keep:
            keep = None
    if keep is not None:
        selector = lazy_method(q, "select")
        if selector is not None:
            q = selector(keep)
            df = q.to_frame(limit=limit)
        elif _to_frame_accepts_columns(q):
            df = q.to_frame(limit=limit, columns=keep)  # type: ignore[call-arg]
        else:
            df = q.to_frame(limit=limit)
        present = [c for c in keep if c in df.columns]
        if present and present != list(df.columns):
            df = df.select(present)
        return df
    return q.to_frame(limit=limit)


_AGGREGATIONS = ("first", "last", "sum", "mean", "median", "min", "max", "count", "nunique")


def _narwhals_agg_expr(col: str, agg: str) -> nw.Expr:
    expr = nw.col(col)
    if agg == "sum":
        return expr.sum()
    if agg == "mean":
        return expr.mean()
    if agg == "median":
        return expr.median()
    if agg == "min":
        return expr.min()
    if agg == "max":
        return expr.max()
    if agg == "count":
        return expr.count()
    if agg == "nunique":
        return expr.n_unique()
    raise ValueError(
        f"Unsupported aggregation {agg!r}; expected one of {', '.join(_AGGREGATIONS)}."
    )


@_serialized
def queryable_aggregate(
    q: Queryable,
    column: str | None = None,
    agg: str = "first",
) -> t.Any:
    """Compute a single scalar from *q* on *column* using *agg*, pushing down lazily when possible."""
    if agg not in _AGGREGATIONS:
        raise ValueError(
            f"Unsupported aggregation {agg!r}; expected one of {', '.join(_AGGREGATIONS)}."
        )
    schema = q.schema()
    if not schema:
        return None
    if column:
        if column not in schema:
            return None
        target = column
    else:
        target = next(
            (name for name, meta in schema.items() if meta.kind in ("integer", "number")),
            next(iter(schema)),
        )

    if agg == "first":
        df = queryable_frame(q, columns=[target], limit=1)
        if len(df) == 0:
            return None
        return _unwrap_scalar(df[target][0])

    if isinstance(q, NarwhalsQueryable) and q.frame.implementation.is_duckdb() and agg == "last":
        projected = q.frame.select(nw.col(target).alias("__value")).to_native()
        return _unwrap_scalar(projected.aggregate("last(__value)").fetchall()[0][0])

    if isinstance(q, NarwhalsQueryable) and agg != "last":
        try:
            sub = q.frame.select(_narwhals_agg_expr(target, agg).alias("__v"))
            if isinstance(sub, nw.LazyFrame):
                sub = sub.collect()
            if len(sub) == 0:
                return None
            return _unwrap_scalar(sub["__v"][0])
        except Exception:
            if q.frame.implementation.is_duckdb():
                # An interrupted aggregate must never retry as a full table scan.
                raise

    if isinstance(q, NarwhalsQueryable) and agg == "last" and isinstance(q.frame, nw.DataFrame):
        if len(q.frame) == 0:
            return None
        return _unwrap_scalar(q.frame.select(target).tail(1)[target][0])

    df = queryable_frame(q, columns=[target])
    if len(df) == 0:
        return None
    if agg == "last":
        return _unwrap_scalar(df.tail(1)[target][0])
    try:
        res = df.select(_narwhals_agg_expr(target, agg).alias("__v"))
    except Exception:
        return None
    return _unwrap_scalar(res["__v"][0]) if len(res) else None


# ---------------------------------------------------------------------------
# Port delivery (backwards-compatible pandas conversion at consumer boundaries)
# ---------------------------------------------------------------------------

_PANDAS_ANNOTATIONS = frozenset(
    {"pd.dataframe", "pandas.dataframe", "pandas.core.frame.dataframe"}
)
_PANDAS_PORT_TYPES = _PANDAS_ANNOTATIONS | frozenset({"dataframe", "dataframelike"})
_QUERYABLE_PORT_TYPES = frozenset(
    {"queryable", "panel_flowdash.queryable", "panel_flowdash.queryable.queryable"}
)
_NW_DF_PORT_TYPES = frozenset({"nw.dataframe", "narwhals.dataframe"})
_NW_LF_PORT_TYPES = frozenset({"nw.lazyframe", "narwhals.lazyframe"})
_DATASET_PORT_TYPES = frozenset(
    {"dataset", "xr.dataset", "xarray.dataset", "xarray.core.dataset.dataset"}
)


def _is_xarray_dataset_type(cls: t.Any) -> bool:
    return (
        isinstance(cls, type)
        and cls.__name__ == "Dataset"
        and (cls.__module__ == "xarray" or cls.__module__.startswith("xarray."))
    )


def _class_has_xarray_dataset(class_: t.Any) -> bool:
    classes = class_ if isinstance(class_, tuple) else (class_,)
    return any(_is_xarray_dataset_type(c) for c in classes)


def _is_pandas_dataframe_type(cls: t.Any) -> bool:
    return (
        isinstance(cls, type)
        and cls.__name__ == "DataFrame"
        and (cls.__module__ == "pandas" or cls.__module__.startswith("pandas."))
    )


def _is_pandas_dataframe(value: t.Any) -> bool:
    return _is_pandas_dataframe_type(type(value))


def _owner_requires_pandas(parameter: t.Any) -> bool:
    """Whether *parameter* is the ``value`` a Panel table widget (a ``BaseTable``) shows."""
    owner = getattr(parameter, "owner", None)
    if not isinstance(owner, type) or getattr(parameter, "name", None) != "value":
        return False
    return any(
        c.__name__ == "BaseTable" and c.__module__.startswith("panel.widgets")
        for c in owner.__mro__
    )


def _class_matches(class_: t.Any, target: type) -> bool:
    if isinstance(class_, tuple):
        return any(c is target for c in class_)
    return class_ is target


def _class_has_pandas(class_: t.Any) -> bool:
    classes = class_ if isinstance(class_, tuple) else (class_,)
    return any(_is_pandas_dataframe_type(c) for c in classes)


def _annotation_wants_pandas(annotation: t.Any) -> bool:
    if annotation is None:
        return False
    if _is_pandas_dataframe_type(annotation):
        return True
    if isinstance(annotation, str):
        cleaned = annotation.strip().lower()
        return cleaned in _PANDAS_ANNOTATIONS or cleaned.startswith("pd.dataframe |")
    return False


def is_table(value: t.Any) -> bool:
    """Return whether *value* is an in-memory table.

    That is a pandas DataFrame or an eager frame Narwhals wraps, such as a
    Polars or PyArrow table. A lazy frame or a :class:`Queryable` is not one:
    reading it may run a query.
    """
    return _is_pandas_dataframe(value) or isinstance(_wrap_narwhals(value), nw.DataFrame)


def pandas_table(value: t.Any) -> pd.DataFrame:
    """Return the in-memory table *value* (see :func:`is_table`) as a pandas DataFrame.

    A pandas DataFrame, including a subclass such as a GeoDataFrame, is
    returned as it is.
    """
    if _is_pandas_dataframe(value):
        return value
    frame = _wrap_narwhals(value)
    if not isinstance(frame, nw.DataFrame):
        raise TypeError(f"{type(value).__name__} is not an in-memory table.")
    import pandas as pd

    native = frame.to_native()
    return native if isinstance(native, pd.DataFrame) else frame.to_pandas()


def to_pandas_frame(value: t.Any) -> pd.DataFrame:
    """Return *value* as a pandas DataFrame (zero-copy no-op if already pandas-backed)."""
    if _is_pandas_dataframe(value):
        return value
    if _implements_queryable(value):
        return value.to_frame().to_pandas()
    if isinstance(value, nw.DataFrame):
        return value.to_pandas()
    if isinstance(value, nw.LazyFrame):
        return value.collect().to_pandas()
    return as_queryable(value).to_frame().to_pandas()


DeliveryKind = t.Literal["pandas", "queryable", "nw_frame", "nw_lazy", "dataset"]

_PORT_TYPE_KINDS: dict[str, DeliveryKind] = {
    **dict.fromkeys(_PANDAS_PORT_TYPES, "pandas"),
    **dict.fromkeys(_QUERYABLE_PORT_TYPES, "queryable"),
    **dict.fromkeys(_NW_DF_PORT_TYPES, "nw_frame"),
    **dict.fromkeys(_NW_LF_PORT_TYPES, "nw_lazy"),
    **dict.fromkeys(_DATASET_PORT_TYPES, "dataset"),
}


def _declared_class(parameter: t.Any) -> t.Any:
    """Return the ``class_`` of a ``param.ClassSelector`` *parameter*, None for any other."""
    if type(parameter).__name__ != "ClassSelector":
        return None
    return getattr(parameter, "class_", None)


def delivery_kind(
    parameter: t.Any = None,
    port_type: str | None = None,
    annotation: t.Any = None,
) -> DeliveryKind | None:
    """Return what an input port declaring *parameter*, *port_type* and *annotation* receives.

    - ``param.DataFrame``, ``param.DataFrameLike`` (e.g. ``pn.widgets.Tabulator``),
      ``ClassSelector(class_=pd.DataFrame)``, and inputs typed or annotated as
      ``pd.DataFrame``: ``"pandas"``.
    - Inputs declaring ``Queryable``, ``nw.DataFrame``, ``nw.LazyFrame`` or an
      xarray Dataset: ``"queryable"``, ``"nw_frame"``, ``"nw_lazy"`` or ``"dataset"``.
    - Anything else, including an untyped ``param.Parameter`` and a
      ``ClassSelector`` of another class: None, the value as it is.
    """
    pname = type(parameter).__name__ if parameter is not None else ""
    if pname in ("DataFrame", "DataFrameLike") or _owner_requires_pandas(parameter):
        return "pandas"
    if (class_ := _declared_class(parameter)) is not None:
        if _class_matches(class_, Queryable):
            return "queryable"
        if _class_matches(class_, nw.DataFrame):
            return "nw_frame"
        if _class_matches(class_, nw.LazyFrame):
            return "nw_lazy"
        if _class_has_pandas(class_):
            return "pandas"
        return "dataset" if _class_has_xarray_dataset(class_) else None
    if port_type is not None and (kind := _PORT_TYPE_KINDS.get(port_type.strip().lower())):
        return kind
    return "pandas" if _annotation_wants_pandas(annotation) else None


def _deliver(value: t.Any, kind: DeliveryKind | None, class_: t.Any) -> t.Any:
    if kind is None or value is None or not is_queryable(value):
        return value
    if class_ is not None and isinstance(value, class_):
        return value
    if kind == "pandas":
        return to_pandas_frame(value)
    q = as_queryable(value)
    if kind == "queryable":
        return q
    if kind == "nw_frame":
        return q.to_frame()
    if kind == "nw_lazy":
        if isinstance(q, NarwhalsQueryable):
            return q.frame if q.is_lazy else q.frame.lazy()
        return q.to_frame().lazy()
    dataset = queryable_dataset(q)
    return value if dataset is None else dataset


def accepts_queryable_delivery(
    parameter: t.Any = None,
    port_type: str | None = None,
) -> bool:
    """Whether an input port can receive a :class:`Queryable` or Narwhals frame via delivery."""
    pname = type(parameter).__name__
    if (
        parameter is None
        or pname == "Parameter"
        or (pname == "ClassSelector" and getattr(parameter, "class_", None) is None)
    ):
        return True
    return delivery_kind(parameter, port_type) is not None


def deliver_for_port(
    value: t.Any,
    parameter: t.Any = None,
    port_type: str | None = None,
    annotation: t.Any = None,
) -> t.Any:
    """Adapt a :class:`Queryable` or frame *value* to what a consumer's input port declares.

    See :func:`delivery_kind`; a value already of a ``ClassSelector``'s class is kept.
    """
    return _deliver(
        value, delivery_kind(parameter, port_type, annotation), _declared_class(parameter)
    )


# Per component class, the delivery kind and declared ClassSelector class of each
# (input name, port type). The parameter itself is not kept: its owner is usually
# the key class, which would keep the class alive.
_PORT_DELIVERY: weakref.WeakKeyDictionary[
    type, dict[tuple[str, str | None], tuple[DeliveryKind | None, t.Any]]
] = weakref.WeakKeyDictionary()


def _port_delivery(instance: t.Any, name: str, spec: t.Any) -> tuple[DeliveryKind | None, t.Any]:
    """Return the delivery kind of input *name* of *instance* and its declared class."""
    port = next((p for p in spec.inputs if p.name == name), None) if spec is not None else None
    port_type = port.type if port is not None else None
    cls = type(instance)
    ports = _PORT_DELIVERY.setdefault(cls, {})
    if (found := ports.get((name, port_type))) is not None:
        return found
    params = cls.param if hasattr(cls, "param") else {}
    parameter = (params[name] if name in params else None) or (
        port.parameter if port is not None else None
    )
    annotation = getattr(cls, "__annotations__", {}).get(name)
    ports[(name, port_type)] = found = (
        delivery_kind(parameter, port_type, annotation),
        _declared_class(parameter),
    )
    return found


def _port_adapts_queryable(
    instance: t.Any,
    name: str,
    spec: t.Any = None,
) -> bool:
    """Return whether :func:`deliver_inputs` adapts a :class:`Queryable` for *name*."""
    return instance is not None and _port_delivery(instance, name, spec)[0] is not None


def deliver_inputs(
    instance: t.Any,
    values: Mapping[str, t.Any],
    spec: t.Any = None,
) -> dict[str, t.Any]:
    """Adapt every queryable value in *values* for the matching parameter on *instance*."""
    return {
        name: _deliver(value, *_port_delivery(instance, name, spec))
        for name, value in values.items()
    }


# id(data) -> (weak reference to data, key). The reference guards against a new object
# reusing the id of a collected one, which would otherwise inherit its key.
_shared_keys: dict[int, tuple[weakref.ref, t.Hashable]] = {}
# Reentrant: `_forget_shared` runs when the collector frees declared data, which can
# happen during any allocation made while this thread holds the lock.
_shared_lock = threading.RLock()


def _forget_shared(ident: int, ref: weakref.ref) -> None:
    with _shared_lock:
        if _shared_keys.get(ident, (None,))[0] is ref:
            del _shared_keys[ident]


def share_data(data: t.Any, key: t.Hashable) -> t.Any:
    """Declare that *data* holds the same rows for everyone who receives it, and return it.

    Views that keep large resident copies, such as a DatashaderLayer map, then share one
    copy between every session and view whose data was declared with an equal *key*,
    instead of loading one per session. The key must change whenever the rows may:
    include the data's version (e.g. file modification times), and for data scoped to a
    user or group, that user or group, or don't declare it at all. FlowDash adds what it
    applies itself, such as global filters and the columns a view reads, and the file
    that calls `share_data`, so equal keys declared by different components or projects
    served from one process stay apart. Keys must still be unique among the declarations
    a file makes.

    *data* is the frame, relation or Queryable a component outputs, e.g. a DuckDB
    relation; the declaration lasts as long as that object.
    """
    hash(key)
    key = (sys._getframe(1).f_code.co_filename, key)
    ident = id(data)
    try:
        ref = weakref.ref(data, lambda r, ident=ident: _forget_shared(ident, r))
    except TypeError:
        raise TypeError(f"{type(data).__name__} cannot be declared shared.") from None
    with _shared_lock:
        _shared_keys[ident] = (ref, key)
    return data


def shared_key(data: t.Any) -> t.Hashable | None:
    """Return the key *data* was declared with by :func:`share_data`, or None.

    The key is qualified by the file that declared it, as ``(filename, key)``.
    """
    candidates = [data]
    if isinstance(data, NarwhalsQueryable):
        candidates.append(data.to_native())
    for obj in candidates:
        with _shared_lock:
            ref, key = _shared_keys.get(id(obj), (None, None))
        if ref is not None and ref() is obj:
            return key
    return None


def _xarray_adapter(obj: t.Any) -> Queryable | None:
    # queryable_xarray imports this module, so it is loaded only once xarray is.
    if "xarray" not in sys.modules:
        return None
    from panel_flowdash.queryable_xarray import _xarray_adapter as adapt

    return adapt(obj)


register_queryable_adapter(_xarray_adapter)


def __getattr__(name: str) -> t.Any:
    if name == "XarrayQueryable":
        from panel_flowdash.queryable_xarray import XarrayQueryable

        globals()[name] = XarrayQueryable
        return XarrayQueryable
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"XarrayQueryable"})


__all__ = [
    "Box",
    "Circle",
    "ColumnKind",
    "ColumnMeta",
    "ColumnRole",
    "GroupHow",
    "LazyMethod",
    "LazyQueryable",
    "NarwhalsQueryable",
    "Polygon",
    "Predicate",
    "PredicateOp",
    "Queryable",
    "RangeClosed",
    "UnappliedFilter",
    "XarrayQueryable",
    "accepts_queryable_delivery",
    "as_queryable",
    "coerce_values",
    "deliver_for_port",
    "deliver_inputs",
    "delivery_kind",
    "is_queryable",
    "is_table",
    "lazy_method",
    "pandas_table",
    "queryable_aggregate",
    "queryable_dataset",
    "queryable_frame",
    "queryable_span",
    "register_queryable_adapter",
    "share_data",
    "shared_key",
    "to_pandas_frame",
    "try_as_queryable",
]
