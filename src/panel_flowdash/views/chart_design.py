"""Narwhals-native chart design defaults and hooks for FlowDash's Vega-Lite view.

``drawn`` is applied each time a chart renders without mutating the stored
spec: tooltips, thousands-separated number formats, years and months, ISO date
columns typed quantitative, and at most ``TOP_CATEGORIES`` bars: a sum or count
folds the tail into an ``"Other"`` bar, a measure that does not add up (a mean,
median, min, max, ...) keeps the first bars with a caption saying how many are
left out.
``derived_title`` builds a title for a chart that has none, and ``chart_notes``
produces data-aware warnings for too many categories or mis-typed dates.

All frame operations run natively in Narwhals so pandas, Polars, PyArrow, and
DuckDB-materialized frames work without pandas conversion.
"""

from __future__ import annotations

import copy
import datetime as dt
import re
import typing as t
from collections.abc import Callable, Mapping

import narwhals as nw

from panel_flowdash.queryable import _unwrap_scalar

#: Maximum bars a single-category bar chart draws before bucketing the tail into ``OTHER``.
TOP_CATEGORIES = 20

#: Integer range treated as calendar years.
YEARS = (1800, 2100)

#: Label of the bucket summing tail categories.
OTHER = "Other"

#: Maximum distinct categorical colours before warning.
MAX_COLORS = 10

#: Default Vega number format (thousands separators, no scientific notation, no trailing zeros).
NUMBER_FORMAT = ",.2~f"

_DISCRETE_MARKS = ("bar", "rect", "boxplot", "tick")
_NO_TOOLTIP = ("text", "rule")

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MONTH_NAMES = {
    name.lower(): index
    for index, names in enumerate(
        zip(
            _MONTHS,
            [
                "January",
                "February",
                "March",
                "April",
                "May",
                "June",
                "July",
                "August",
                "September",
                "October",
                "November",
                "December",
            ],
            strict=True,
        )
    )
    for name in names
}
_MONTH_LABELS = f"{_MONTHS}[datum.value - 1]".replace("'", '"')

_UPPER = {
    "id",
    "mw",
    "gw",
    "kw",
    "mwh",
    "gwh",
    "kwh",
    "tw",
    "twh",
    "usd",
    "eur",
    "gbp",
    "co2",
    "gdp",
    "us",
    "uk",
    "eu",
}

_SEPARATORS = re.compile(r"[_\s]+")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?")

#: Vega-Lite aggregate ops as Narwhals draws them, for bar values and the sorts that rank them.
_OPS: dict[str, Callable[[str], nw.Expr]] = {
    "sum": lambda f: nw.col(f).sum(),
    "count": lambda f: nw.len(),
    "mean": lambda f: nw.col(f).mean(),
    "average": lambda f: nw.col(f).mean(),
    "median": lambda f: nw.col(f).median(),
    "min": lambda f: nw.col(f).min(),
    "max": lambda f: nw.col(f).max(),
    "stdev": lambda f: nw.col(f).std(),
    "variance": lambda f: nw.col(f).var(),
    "valid": lambda f: nw.col(f).count(),
    "distinct": lambda f: nw.col(f).n_unique(),
}
#: Aggregates whose bars do not add up to one ``OTHER`` bar.
_NON_ADDITIVE = frozenset(_OPS) - {"sum", "count"}
#: Ops Vega-Lite applies to values of any type; the others need numbers.
_ANY_VALUES = frozenset({"count", "valid", "distinct"})
#: The largest integer a float64 holds exactly.
_EXACT_FLOAT = 2**53

ChartDesignHook = Callable[
    [dict[str, t.Any], nw.DataFrame[t.Any]], tuple[dict[str, t.Any], nw.DataFrame[t.Any]]
]
_DESIGN_HOOKS: list[ChartDesignHook] = []


def register_chart_design_hook(hook: ChartDesignHook) -> None:
    """Register an additional ``hook(spec, frame) -> (spec, frame)`` run by :func:`drawn`."""
    if hook not in _DESIGN_HOOKS:
        _DESIGN_HOOKS.append(hook)


def unregister_chart_design_hook(hook: ChartDesignHook) -> None:
    """Remove a previously registered chart design hook."""
    if hook in _DESIGN_HOOKS:
        _DESIGN_HOOKS.remove(hook)


def vega_field(name: str) -> str:
    """Escape dots, brackets, and backslashes in *name* for a Vega-Lite field reference."""
    return re.sub(r"([.\[\]\\])", r"\\\1", name)


def field_column(field: str) -> str:
    """Unescape a Vega-Lite field reference back to its column name."""
    return re.sub(r"\\(.)", r"\1", field)


def _as_nw_frame(rows: t.Any) -> nw.DataFrame[t.Any] | None:
    if rows is None:
        return None
    if isinstance(rows, nw.DataFrame):
        return rows
    if isinstance(rows, nw.LazyFrame):
        return rows.collect()
    try:
        wrapped = nw.from_native(rows, pass_through=True)
    except (TypeError, ValueError):
        return None
    if isinstance(wrapped, nw.DataFrame):
        return wrapped
    if isinstance(wrapped, nw.LazyFrame):
        return wrapped.collect()
    return None


def _views(spec: dict[str, t.Any]) -> list[dict[str, t.Any]]:
    if any(key in spec for key in ("concat", "hconcat", "vconcat", "facet", "repeat")):
        return []
    views = [spec] if "mark" in spec else []
    views += [
        layer for layer in spec.get("layer") or [] if isinstance(layer, dict) and "mark" in layer
    ]
    return views


def _channels(spec: dict[str, t.Any]) -> list[dict[str, t.Any]]:
    channels = []
    for owner in [spec, *(layer for layer in spec.get("layer") or [] if isinstance(layer, dict))]:
        encoding = owner.get("encoding")
        for value in encoding.values() if isinstance(encoding, dict) else []:
            channels += [
                channel
                for channel in (value if isinstance(value, list) else [value])
                if isinstance(channel, dict)
            ]
    return channels


def _mark(view: dict[str, t.Any]) -> str | None:
    mark = view.get("mark")
    mark = mark.get("type") if isinstance(mark, dict) else mark
    return mark if isinstance(mark, str) else None


def _channel(view: dict[str, t.Any], name: str, spec: dict[str, t.Any]) -> dict[str, t.Any] | None:
    for encoding in (view.get("encoding"), spec.get("encoding") if view is not spec else None):
        if isinstance(encoding, dict) and isinstance(encoding.get(name), dict):
            return encoding[name]
    return None


def _field(channel: dict[str, t.Any] | None) -> str | None:
    if not isinstance(channel, dict) or not isinstance(channel.get("field"), str):
        return None
    return field_column(channel["field"])


def _series(frame: nw.DataFrame[t.Any] | None, field: str | None) -> nw.Series[t.Any] | None:
    if frame is None or field is None or field not in frame.columns:
        return None
    return frame[field]


def _is_numeric_series(col: nw.Series[t.Any] | None) -> bool:
    if col is None:
        return False
    dtype = col.dtype
    return bool(dtype.is_numeric() and dtype != nw.Boolean)


def _is_temporal_dtype(dtype: nw.dtypes.DType) -> bool:
    return bool(isinstance(dtype, nw.Datetime) or dtype == nw.Datetime or dtype == nw.Date)


def _year_name(name: str) -> bool:
    lowered = name.lower()
    return (
        lowered in ("year", "yr")
        or lowered.endswith(("_year", "_yr", " year"))
        or lowered.startswith("year_")
    )


def _to_nw_series(column: t.Any) -> nw.Series[t.Any] | None:
    if column is None:
        return None
    if isinstance(column, nw.Series):
        return column
    try:
        wrapped = nw.from_native(column, series_only=True, pass_through=True)
    except (TypeError, ValueError):
        return None
    return wrapped if isinstance(wrapped, nw.Series) else None


def is_year(name: str, column: t.Any) -> bool:
    """Return whether *column* named *name* holds whole-number years (e.g. ``p_year``)."""
    series = _to_nw_series(column)
    if not _year_name(name) or not _is_numeric_series(series):
        return False
    assert series is not None
    non_null = series.drop_nulls()
    if series.dtype.is_float():
        non_null = non_null.filter(~non_null.is_nan())
    if len(non_null) == 0:
        return True
    vals = [_unwrap_scalar(v) for v in non_null.to_list()]
    return all(v is not None and float(v).is_integer() and YEARS[0] <= v <= YEARS[1] for v in vals)


def _month_name(name: str) -> bool:
    lowered = name.lower()
    return lowered in ("month", "mon", "month_num", "month_number") or lowered.endswith("_month")


def is_month_number(name: str, column: t.Any) -> bool:
    """Return whether *column* named *name* holds integer months 1..12."""
    series = _to_nw_series(column)
    if not _month_name(name) or not _is_numeric_series(series):
        return False
    assert series is not None
    non_null = series.drop_nulls()
    if series.dtype.is_float():
        non_null = non_null.filter(~non_null.is_nan())
    if len(non_null) == 0:
        return False
    vals = [_unwrap_scalar(v) for v in non_null.to_list()]
    return all(v is not None and float(v).is_integer() and 1 <= v <= 12 for v in vals)


def is_month_text(column: t.Any) -> bool:
    """Return whether *column* holds month names (e.g. ``Jan`` or ``February``)."""
    series = _to_nw_series(column)
    if series is None or _is_numeric_series(series) or series.dtype == nw.Boolean:
        return False
    non_null = series.drop_nulls()
    if len(non_null) == 0:
        return False
    vals = [str(_unwrap_scalar(v)).strip().lower() for v in non_null.to_list()]
    return bool(vals) and all(v in _MONTH_NAMES for v in vals)


def is_date(column: t.Any) -> bool:
    """Return whether *column* holds dates/datetimes or ISO date strings."""
    series = _to_nw_series(column)
    if series is None:
        return False
    if _is_temporal_dtype(series.dtype):
        return True
    if _is_numeric_series(series) or series.dtype == nw.Boolean:
        return False
    non_null = series.drop_nulls().head(50)
    if len(non_null) == 0:
        return False
    vals = [_unwrap_scalar(v) for v in non_null.to_list()]
    if all(
        isinstance(v, (dt.date, dt.datetime)) or (hasattr(v, "year") and hasattr(v, "month"))
        for v in vals
    ):
        return True
    return all(bool(_ISO_DATE.fullmatch(str(v).strip())) for v in vals)


def _is_category(channel: dict[str, t.Any] | None, series: nw.Series[t.Any] | None) -> bool:
    if channel is None or channel.get("type") not in ("nominal", "ordinal") or series is None:
        return False
    return not (_is_numeric_series(series) or is_date(series))


def humanize(field: str) -> str:
    """Format a column name into readable title words (e.g. ``capacity_mw`` -> ``capacity MW``)."""
    words = [word for word in _SEPARATORS.split(field_column(field)) if word]
    return " ".join(word.upper() if word.lower() in _UPPER else word for word in words) or field


def _label(channel: dict[str, t.Any] | None) -> str | None:
    if not isinstance(channel, dict):
        return None
    title = channel.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    if channel.get("aggregate") == "count" and not channel.get("field"):
        return "count"
    field = _field(channel)
    return humanize(field) if field else None


def label_channels(spec: dict[str, t.Any], labels: Mapping[str, str]) -> None:
    """Title *spec*'s encoding channels without a title by their column's label in *labels*, in place.

    An aggregated channel reads like Vega-Lite's own title, e.g. "Sum of <label>".
    """
    if not labels:
        return
    for channel in _channels(spec):
        field = channel.get("field")
        if "title" in channel or not isinstance(field, str):
            continue
        label = labels.get(field_column(field))
        if label is None:
            continue
        aggregate = channel.get("aggregate")
        if isinstance(aggregate, str) and aggregate != "count":
            label = f"{_capitalized(aggregate)} of {label}"
        channel["title"] = label


def _capitalized(text: str) -> str:
    return text[:1].upper() + text[1:]


def derived_title(spec: dict[str, t.Any]) -> str | None:
    """Derive a concise title from *spec*'s encoded fields, or None if indeterminate."""
    views = _views(spec)
    if not views:
        return None
    view = views[0]
    x, y = _channel(view, "x", spec), _channel(view, "y", spec)
    color = _channel(view, "color", spec)
    if _mark(view) == "arc":
        measure, by = _label(_channel(view, "theta", spec)), _label(color)
    elif x is not None and x.get("bin") and y is not None and y.get("aggregate") == "count":
        return _capitalized(f"distribution of {_label(x)}") if _label(x) else None
    elif (
        _mark(view) in ("point", "circle", "square")
        and (x or {}).get("type") == "quantitative"
        and (y or {}).get("type") == "quantitative"
        and not (x or {}).get("aggregate")
        and not (y or {}).get("aggregate")
        and not _year_name(_field(x) or "")
    ):
        if _label(x) and _label(y):
            return _capitalized(f"{_label(y)} vs {_label(x)}")
        return None
    elif (
        (x or {}).get("type") == "quantitative"
        and not _year_name(_field(x) or "")
        and ((y or {}).get("type") != "quantitative" or _year_name(_field(y) or ""))
    ):
        measure, by = _label(x), _label(y)
    else:
        measure, by = _label(y), _label(x)
    if not measure:
        return None
    title = f"{measure} by {by}" if by and by != measure else measure
    split = _label(color) if _mark(view) != "arc" else None
    if split and split not in (measure, by):
        title += f" and {split}"
    return _capitalized(title)


def has_title(spec: dict[str, t.Any]) -> bool:
    """Return whether *spec* declares a non-empty title."""
    title = spec.get("title")
    if isinstance(title, dict):
        title = title.get("text")
    if isinstance(title, list):
        title = " ".join(str(part) for part in title)
    return isinstance(title, str) and bool(title.strip())


def _with_tooltip(view: dict[str, t.Any], spec: dict[str, t.Any]) -> None:
    mark = view.get("mark")
    name = _mark(view)
    if name is None or name in _NO_TOOLTIP or (isinstance(mark, dict) and "tooltip" in mark):
        return
    encoding = view.get("encoding") if isinstance(view.get("encoding"), dict) else {}
    shared = spec.get("encoding") if isinstance(spec.get("encoding"), dict) else {}
    if "tooltip" in encoding or "tooltip" in shared:
        return
    view["mark"] = (
        {**mark, "tooltip": True} if isinstance(mark, dict) else {"type": name, "tooltip": True}
    )


def _quantities(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> list[nw.Series[t.Any]]:
    columns = []
    for channel in _channels(spec) if _views(spec) else []:
        if channel.get("type") == "quantitative":
            series = _series(frame, _field(channel))
            if _is_numeric_series(series):
                assert series is not None
                columns.append(series)
    return columns


def _number_format(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> None:
    config = spec.get("config", {})
    if not isinstance(config, dict) or "numberFormat" in config:
        return
    for series in _quantities(spec, frame):
        non_null = series.drop_nulls()
        if series.dtype.is_float():
            non_null = non_null.filter(~non_null.is_nan())
        if len(non_null) == 0:
            continue
        hi = _unwrap_scalar(non_null.abs().max())
        if hi is not None and hi >= 1:
            spec["config"] = {**config, "numberFormat": NUMBER_FORMAT}
            return


def _formatted_year(channel: dict[str, t.Any]) -> None:
    if "axis" not in channel:
        channel["axis"] = {"format": "d"}
    elif isinstance(channel["axis"], dict) and "format" not in channel["axis"]:
        channel["axis"] = {**channel["axis"], "format": "d"}


def _years(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> None:
    years: dict[int, tuple[dict[str, t.Any], str, bool]] = {}
    for view in _views(spec):
        discrete = _mark(view) in _DISCRETE_MARKS
        for name in ("x", "y"):
            channel = _channel(view, name, spec)
            field = _field(channel)
            if (
                field is None
                or channel is None
                or channel.get("type") != "quantitative"
                or channel.get("timeUnit")
                or channel.get("aggregate")
                or channel.get("bin")
                or not is_year(field, _series(frame, field))
            ):
                continue
            seen = years.get(id(channel))
            years[id(channel)] = (channel, field, discrete or (seen is not None and seen[2]))
    if not years:
        return
    selects = bool(spec.get("params")) or any(view.get("params") for view in _views(spec))
    transforms = bool(spec.get("transform")) or any(view.get("transform") for view in _views(spec))
    readers: dict[str, list[dict[str, t.Any]]] = {}
    for channel in _channels(spec):
        if isinstance(channel.get("field"), str):
            readers.setdefault(field_column(channel["field"]), []).append(channel)
    by_field: dict[str, list[tuple[dict[str, t.Any], bool]]] = {}
    for channel, field, discrete in years.values():
        by_field.setdefault(field, []).append((channel, discrete))
    converted: set[str] = set()
    for field, channels in by_field.items():
        if selects or any("scale" in channel for channel, _ in channels):
            mode = "number"
        elif all(discrete for _, discrete in channels):
            mode = "ordinal"
        elif (
            not transforms
            and not any(discrete for _, discrete in channels)
            and all(id(other) in years for other in readers[field])
        ):
            mode = "temporal"
        else:
            mode = "number"
        for channel, _ in channels:
            if mode == "ordinal":
                channel["type"] = "ordinal"
            elif mode == "temporal":
                channel.update(type="temporal", timeUnit="year")
                converted.add(field)
            else:
                _formatted_year(channel)
    if converted:
        dates = [
            {
                "calculate": f"datetime(datum[{field!r}], 0, 1)".replace("'", '"'),
                "as": vega_field(field),
            }
            for field in sorted(converted)
        ]
        spec["transform"] = dates


def _months(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> None:
    selects = bool(spec.get("params")) or any(view.get("params") for view in _views(spec))
    for view in _views(spec):
        for name in ("x", "y", "color", "column", "row"):
            channel = _channel(view, name, spec)
            field = _field(channel)
            if (
                field is None
                or channel is None
                or channel.get("timeUnit")
                or channel.get("aggregate")
            ):
                continue
            series = _series(frame, field)
            if (
                channel.get("type") in ("quantitative", "ordinal")
                and is_month_number(field, series)
                and not (channel.get("type") == "quantitative" and (selects or "scale" in channel))
            ):
                channel["type"] = "ordinal"
                if name in ("x", "y") and "axis" not in channel:
                    channel["axis"] = {"labelExpr": _MONTH_LABELS}
                elif (
                    name in ("x", "y")
                    and isinstance(channel["axis"], dict)
                    and "labelExpr" not in channel["axis"]
                ):
                    channel["axis"] = {**channel["axis"], "labelExpr": _MONTH_LABELS}
            elif (
                channel.get("type") in ("nominal", "ordinal")
                and "sort" not in channel
                and is_month_text(series)
            ):
                assert series is not None
                present = list(
                    dict.fromkeys(str(_unwrap_scalar(v)) for v in series.drop_nulls().to_list())
                )
                channel["sort"] = sorted(
                    present, key=lambda value: _MONTH_NAMES[value.strip().lower()]
                )


def _dates(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> None:
    for view in _views(spec):
        for name in ("x", "y"):
            channel = _channel(view, name, spec)
            field = _field(channel)
            if (
                field is not None
                and channel is not None
                and channel.get("type") == "quantitative"
                and not channel.get("aggregate")
                and is_date(_series(frame, field))
            ):
                channel["type"] = "temporal"


class _Bars(t.NamedTuple):
    field: str
    category: dict[str, t.Any]
    measure: dict[str, t.Any]
    #: The channel the measure is on, ``"x"`` or ``"y"``.
    channel: str


def _is_number(series: nw.Series[t.Any] | None) -> bool:
    """Whether *series* holds numbers that convert to float64 exactly, as the bars need."""
    if series is None:
        return False
    dtype = series.dtype
    if dtype == nw.Boolean or dtype.is_float() or dtype == nw.Decimal:
        return True
    if dtype in (nw.Int8, nw.Int16, nw.Int32, nw.UInt8, nw.UInt16, nw.UInt32):
        return True
    if not dtype.is_integer():
        return False
    # A wider integer converts only while float64 holds it exactly; PyArrow refuses otherwise.
    bounds = [_unwrap_scalar(series.min()), _unwrap_scalar(series.max())]
    return all(value is None or abs(int(value)) <= _EXACT_FLOAT for value in bounds)


def _finite(field: str) -> nw.Expr:
    """*field* as float64, with infinities and NaN null, as the chart's records send them."""
    value = nw.col(field).cast(nw.Float64)
    return nw.when(value.is_finite()).then(value).alias(field)


def _bars(spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> _Bars | None:
    views = _views(spec)
    if (
        len(views) != 1
        or spec.get("params")
        or views[0].get("params")
        or spec.get("transform")
        or views[0].get("transform")
        or _mark(views[0]) != "bar"
    ):
        return None
    view = views[0]
    encoding = (
        {**(spec.get("encoding") or {}), **(view.get("encoding") or {})}
        if view is not spec
        else (view.get("encoding") or {})
    )
    for name, other in (("x", "y"), ("y", "x")):
        category, measure = encoding.get(name), encoding.get(other)
        field = _field(category)
        if not (
            isinstance(measure, dict) and measure.get("type") == "quantitative"
        ) or not _is_category(category, _series(frame, field)):
            continue
        aggregate = measure.get("aggregate")
        values = _series(frame, _field(measure))
        if aggregate not in (None, *_OPS) or (
            aggregate != "count"
            and (values is None or (aggregate not in _ANY_VALUES and not _is_number(values)))
        ):
            return None
        fields = {_field(ch) for ch in encoding.values() if isinstance(ch, dict)} - {None}
        if (
            not fields <= {field, _field(measure)}
            or category.get("bin")
            or category.get("timeUnit")
        ):
            return None
        assert field is not None and isinstance(category, dict)
        return _Bars(field, category, measure, other)
    return None


def _ordered(sort: t.Any, totals: dict[t.Any, float], measure: str) -> list[t.Any]:
    names = list(totals)
    order = sort.get("order") if isinstance(sort, dict) else None
    if (isinstance(sort, str) and sort.lstrip("-") in ("x", "y")) or (
        isinstance(sort, dict) and sort.get("field") in (None, measure)
    ):
        descending = (isinstance(sort, str) and sort.startswith("-")) or order == "descending"
        return sorted(names, key=lambda k: totals[k], reverse=descending)
    if isinstance(sort, list):
        listed = [name for name in dict.fromkeys(sort) if name in totals]
        return listed + sorted((name for name in names if name not in listed), key=str)
    if sort == "descending":
        return sorted(names, key=str, reverse=True)
    return sorted(names, key=str)


def _unused(columns: t.Iterable[str], *names: str) -> list[str]:
    taken = set(columns)
    out = []
    for name in names:
        while name in taken:
            name += "_"
        taken.add(name)
        out.append(name)
    return out


def _defined(value: t.Any) -> bool:
    value = _unwrap_scalar(value)
    return value is not None and value == value


class _Cut(t.NamedTuple):
    """The bars a measure that does not add up draws, and the first ones to keep."""

    drawn: int
    #: The categories to keep, or None when the chart's sort cannot be reproduced.
    kept: list[str | None] | None
    #: Whether *kept* follows the chart's sort, rather than the bars furthest from zero.
    ordered: bool


_UNSUPPORTED: t.Final = ("", None, False)


def _measure_sort(sort: t.Any, bars: _Bars) -> tuple[str, str | None, bool] | None:
    """
    Return ``(op, field, descending)`` when *sort* ranks the bars by an aggregate.

    None means the bars are ordered by name or as the data lists them, and
    ``_UNSUPPORTED`` that the ranking cannot be reproduced.
    """
    own = (bars.measure["aggregate"], _field(bars.measure))
    if sort is None or sort in ("ascending", "descending"):
        return None
    if isinstance(sort, str):
        sort = {"encoding": sort.removeprefix("-")} | (
            {"order": "descending"} if sort.startswith("-") else {}
        )
    if not isinstance(sort, dict):
        return _UNSUPPORTED
    descending = sort.get("order") == "descending"
    if "encoding" in sort:
        # Another channel ranks by its own scale, which the cut cannot reproduce.
        return (*own, descending) if sort["encoding"] == bars.channel else _UNSUPPORTED
    op, field = sort.get("op"), sort.get("field")
    if op == "count":
        return "count", None, descending
    if field is None or field == bars.field:
        return None
    # Vega-Lite ranks by the minimum when a sort names a field but no op.
    op = op or "min"
    return (op, field, descending) if op in _OPS else _UNSUPPORTED


def _cut(frame: nw.DataFrame[t.Any], bars: _Bars, limit: int) -> _Cut:
    """
    Find the bars a measure that does not add up draws, and the first *limit* of them.

    These are the first in the chart's sort when it ranks them by an aggregate or lists
    them, otherwise those furthest from zero. A group whose value is undefined (the mean
    of only nulls, the deviation of one value) draws no bar, so it is neither counted
    nor kept.
    """
    field, category, measure, _ = bars
    aggregate, measure_field = measure["aggregate"], _field(measure)
    assert measure_field is not None
    sort = category.get("sort")
    ranked = None if isinstance(sort, list) else _measure_sort(sort, bars)
    ops = {(aggregate, measure_field)}
    if ranked and ranked is not _UNSUPPORTED:
        if ranked[0] != "count" and (
            _series(frame, ranked[1]) is None
            or (ranked[0] not in _ANY_VALUES and not _is_number(_series(frame, ranked[1])))
        ):
            ranked = _UNSUPPORTED
        else:
            ops.add(ranked[:2])
    numeric = {f for op, f in ops if op not in _ANY_VALUES and f is not None}
    columns = list(dict.fromkeys([field, measure_field, *(f for _, f in ops if f is not None)]))
    frame = frame.select(columns).with_columns(*map(_finite, numeric))
    index, first, shown, rank = _unused(frame.columns, "__index", "__first", "__shown", "__rank")
    aggs = [nw.col(index).min().alias(first), _OPS[aggregate](measure_field).alias(shown)]
    if ranked and ranked is not _UNSUPPORTED:
        aggs.append(_OPS[ranked[0]](ranked[1] or measure_field).alias(rank))

    def grouped(frame: nw.DataFrame[t.Any]) -> list[tuple[t.Any, ...]]:
        out = frame.with_row_index(index).group_by(field).agg(*aggs).sort(first)
        rows = out.select(field, shown, *([rank] if len(aggs) == 3 else [])).iter_rows()
        return [row for row in rows if _defined(row[1])]

    groups = grouped(frame)
    if (
        len(groups) > limit
        and frame.implementation is nw.Implementation.PYARROW
        and "median" in {op for op, _ in ops}
    ):
        # PyArrow's median is approximate, Vega-Lite's is exact. Both are defined for
        # the same groups, so only a cut that ranks bars needs the exact values.
        groups = grouped(nw.from_native(frame.to_pandas(), eager_only=True))
    keys = [_unwrap_scalar(row[0]) for row in groups]
    keys = [key if _defined(key) else None for key in keys]
    ordered = isinstance(sort, list) or bool(ranked)
    if (
        ranked is _UNSUPPORTED
        or not all(key is None or isinstance(key, str) for key in keys)
        or (ranked and not all(_defined(row[2]) for row in groups))
    ):
        return _Cut(len(groups), None, ordered)
    pairs = list(zip(keys, groups, strict=True))
    if isinstance(sort, list):
        names = dict.fromkeys(name for name in sort if isinstance(name, str))
        listed = {name: i for i, name in enumerate(names)}
        # Python's sort is stable: unlisted bars stay in data order, as in Vega-Lite.
        pairs.sort(key=lambda pair: listed.get(pair[0], len(listed)))  # type: ignore[arg-type]
    elif ranked:
        pairs.sort(key=lambda pair: float(_unwrap_scalar(pair[1][2])), reverse=ranked[2])
    else:
        pairs.sort(key=lambda pair: abs(float(_unwrap_scalar(pair[1][1]))), reverse=True)
    return _Cut(len(groups), [key for key, _ in pairs[:limit]], ordered)


def _not_shown(count: int) -> str:
    return f"{count} more not shown"


def _captioned(spec: dict[str, t.Any], caption: str) -> None:
    """Put *caption* under the title of *spec*, or make it the title of a chart that has none."""
    title = spec.get("title")
    title = dict(title) if isinstance(title, dict) else {"text": title}
    if not has_title(spec):
        spec["title"] = {**title, "text": caption, "fontWeight": "normal"}
        return
    subtitle = title.get("subtitle")
    lines = (
        subtitle
        if isinstance(subtitle, list)
        else [subtitle]
        if isinstance(subtitle, str) and subtitle
        else []
    )
    title["subtitle"] = [*lines, caption] if lines else caption
    spec["title"] = title


def top_categories(
    spec: dict[str, t.Any],
    rows: t.Any,
    limit: int = TOP_CATEGORIES,
) -> tuple[dict[str, t.Any], t.Any]:
    """
    Draw at most *limit* bars of a bar chart of one category and one measure.

    A sum or count keeps the largest bars and folds the rest into one ``OTHER`` bar.
    A measure that does not add up, e.g. a mean, keeps the first *limit* bars with a
    Vega-Lite filter, so the rows keep the positions linked selections index, and says
    under the title how many more are not shown. A null category counts as a bar. Any
    other chart, one with few enough categories, or one whose sort cannot be
    reproduced, comes back unchanged.
    """
    frame = _as_nw_frame(rows)
    if frame is None:
        return spec, rows
    was_nw = isinstance(rows, nw.DataFrame)
    bars = _bars(spec, frame)
    if bars is None:
        return spec, rows
    field, category, measure, _ = bars
    series = frame[field]
    distinct = series.drop_nulls().n_unique()
    if distinct + (series.null_count() > 0) <= limit:
        return spec, rows
    if measure.get("aggregate") in _NON_ADDITIVE:
        cut = _cut(frame, bars, limit)
        if cut.kept is None or len(cut.kept) == cut.drawn:
            return spec, rows
        spec = copy.deepcopy(spec)
        spec["transform"] = [{"filter": {"field": vega_field(field), "oneOf": cut.kept}}]
        _captioned(spec, _not_shown(cut.drawn - len(cut.kept)))
        return spec, rows
    measure_field = _field(measure)
    (total,) = _unused(frame.columns, "__total")
    if measure.get("aggregate") == "count":
        grouped = frame.filter(~nw.col(field).is_null()).group_by(field).agg(nw.len().alias(total))
    else:
        assert measure_field is not None
        grouped = (
            frame.filter(~nw.col(field).is_null())
            .with_columns(_finite(measure_field).alias(total))
            .group_by(field)
            .agg(nw.col(total).sum())
        )
    keys = [_unwrap_scalar(v) for v in grouped[field].to_list()]
    vals = [float(_unwrap_scalar(v) or 0.0) for v in grouped[total].to_list()]
    totals = dict(zip(keys, vals, strict=True))
    kept_list = sorted(keys, key=lambda k: totals[k], reverse=True)[
        : limit - 1 - (series.null_count() > 0)
    ]
    kept = set(kept_list)
    label = OTHER if OTHER not in kept else f"{OTHER} ({len(totals) - len(kept)})"

    col_expr = nw.col(field).cast(nw.String)
    kept_str = [str(k) for k in kept_list]
    replaced = (
        nw.when(nw.col(field).is_null() | col_expr.is_in(kept_str))
        .then(col_expr)
        .otherwise(nw.lit(label))
    )
    # Relabel the rows rather than summing them here: linked selections send masks
    # that index the rows, so each one must stay in place.
    out = frame.with_columns(replaced.alias(field))

    order = [
        name
        for name in _ordered(category.get("sort"), totals, measure_field or "")
        if name in kept
    ]
    spec = copy.deepcopy(spec)
    if measure.get("aggregate") is None:
        # The rows of one bar now overlap, so Vega-Lite sums them, as the fold does.
        for view in _views(spec):
            channel = _channel(view, bars.channel, spec)
            if channel is not None:
                channel["aggregate"] = "sum"
    for view in _views(spec):
        for channel in [
            *(view.get("encoding") or {}).values(),
            *(spec.get("encoding") or {}).values(),
        ]:
            if (
                isinstance(channel, dict)
                and _field(channel) == field
                and channel.get("type") in ("nominal", "ordinal")
            ):
                channel["sort"] = [*order, label]
    return spec, out if was_nw else out.to_native()


def bars_drawn(spec: dict[str, t.Any], rows: t.Any) -> int | None:
    """Return how many bars a single-category bar chart draws, or None for other charts."""
    frame = _as_nw_frame(rows)
    if not isinstance(spec, dict) or frame is None or (bars := _bars(spec, frame)) is None:
        return None
    if bars.measure.get("aggregate") in _NON_ADDITIVE:
        cut = _cut(frame, bars, TOP_CATEGORIES)
        return cut.drawn if cut.kept is None else len(cut.kept)
    _, reduced = top_categories(spec, frame)
    column = reduced[bars.field]
    return int(column.drop_nulls().n_unique()) + (column.null_count() > 0)


def drawn(spec: dict[str, t.Any], rows: t.Any) -> tuple[dict[str, t.Any], t.Any]:
    """Return ``(spec, rows)`` with render-time design defaults applied without mutating *spec*."""
    if not isinstance(spec, dict):
        return spec, rows
    was_nw = isinstance(rows, nw.DataFrame)
    frame = _as_nw_frame(rows)
    if frame is not None:
        spec, frame = top_categories(spec, frame)
    spec = copy.deepcopy(spec)
    for view in _views(spec):
        _with_tooltip(view, spec)
    if frame is not None:
        _dates(spec, frame)
        _years(spec, frame)
        _months(spec, frame)
        _number_format(spec, frame)
        for hook in _DESIGN_HOOKS:
            spec, frame = hook(spec, frame)
        return spec, frame if was_nw else frame.to_native()
    return spec, rows


def _too_many_bars(field: str, count: int) -> str:
    return (
        f"{field!r} has {count} values, more bars than can be read; rank and limit "
        f"to at most {TOP_CATEGORIES}."
    )


def _bar_notes(frame: nw.DataFrame[t.Any], bars: _Bars, count: int) -> list[str]:
    """Say how ``top_categories`` limits the bars of *bars*, counting a null category as a bar."""
    field, _, measure, _ = bars
    series = frame[field]
    if count + (series.null_count() > 0) <= TOP_CATEGORIES:
        return []
    if measure.get("aggregate") in _NON_ADDITIVE:
        cut = _cut(frame, bars, TOP_CATEGORIES)
        if cut.drawn <= TOP_CATEGORIES:
            return []
        if cut.kept is None:
            return [_too_many_bars(field, cut.drawn)]
        kept = (
            f"first {TOP_CATEGORIES} in its sort order"
            if cut.ordered
            else f"{TOP_CATEGORIES} furthest from zero"
        )
        return [
            f"{field!r} has {cut.drawn} values, so the chart draws the {kept} and says "
            f"'{_not_shown(cut.drawn - TOP_CATEGORIES)}': its values don't add up to one "
            f"'{OTHER}' bar. To show another cut, rank and limit to the bars you want "
            "and say so in the title, or draw points (a dot plot)."
        ]
    if series.null_count() > 0:
        largest = TOP_CATEGORIES - 2
        return [
            f"{field!r} has {count + 1} values, one of them null, so the chart draws the "
            f"{largest} largest, one bar for null and one '{OTHER}' bar summing the other "
            f"{count - largest}."
        ]
    largest = TOP_CATEGORIES - 1
    return [
        f"{field!r} has {count} values, so the chart draws the {largest} largest and one "
        f"'{OTHER}' bar summing the other {count - largest}."
    ]


def chart_notes(spec: dict[str, t.Any], rows: t.Any) -> list[str]:
    """Return data-aware warnings about *spec* over *rows* (too many categories or mis-typed dates)."""
    frame = _as_nw_frame(rows)
    if not isinstance(spec, dict) or frame is None:
        return []
    notes = []
    bars = _bars(spec, frame)
    for view in _views(spec):
        mark = _mark(view)
        for name in ("x", "y", "color"):
            channel = _channel(view, name, spec)
            field = _field(channel)
            series = _series(frame, field)
            if series is None or channel is None or field is None:
                continue
            if (
                channel.get("type") == "quantitative"
                and not channel.get("aggregate")
                and is_date(series)
            ):
                notes.append(
                    f"{field!r} holds dates but {name} types it quantitative; type it temporal."
                )
            if not _is_category(channel, series):
                continue
            count = int(series.drop_nulls().n_unique())
            if name == "color" and count > MAX_COLORS:
                notes.append(
                    f"{field!r} has {count} values, too many colours to tell apart; colour only the "
                    f"few largest, e.g. rank them and group the rest as '{OTHER}', or drop the colour."
                )
            elif name in ("x", "y") and mark == "bar" and bars is not None and bars.field == field:
                notes.extend(_bar_notes(frame, bars, count))
            elif name in ("x", "y") and mark == "bar" and count > TOP_CATEGORIES:
                notes.append(_too_many_bars(field, count))
    return list(dict.fromkeys(notes))


__all__ = [
    "MAX_COLORS",
    "NUMBER_FORMAT",
    "OTHER",
    "TOP_CATEGORIES",
    "YEARS",
    "bars_drawn",
    "chart_notes",
    "derived_title",
    "drawn",
    "field_column",
    "has_title",
    "humanize",
    "is_date",
    "is_month_number",
    "is_month_text",
    "is_year",
    "register_chart_design_hook",
    "top_categories",
    "unregister_chart_design_hook",
    "vega_field",
]
