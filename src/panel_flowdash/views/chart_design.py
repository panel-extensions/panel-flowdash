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

#: Vega-Lite aggregates whose bars do not add up to one ``OTHER`` bar, as Narwhals draws them.
_NON_ADDITIVE: dict[str, Callable[[str], nw.Expr]] = {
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
_UNCAST = ("valid", "distinct")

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


def _bars(
    spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]
) -> tuple[str, dict[str, t.Any], dict[str, t.Any]] | None:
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
    x, y = encoding.get("x"), encoding.get("y")
    for category, measure in ((x, y), (y, x)):
        field = _field(category)
        if not (
            isinstance(measure, dict) and measure.get("type") == "quantitative"
        ) or not _is_category(category, _series(frame, field)):
            continue
        aggregate = measure.get("aggregate")
        if aggregate not in (None, "sum", "count", *_NON_ADDITIVE) or (
            aggregate != "count" and _series(frame, _field(measure)) is None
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
        return field, category, measure
    return None


def _sorts_by_measure(sort: t.Any, measure: str) -> bool:
    return (isinstance(sort, str) and sort.lstrip("-") in ("x", "y")) or (
        isinstance(sort, dict) and sort.get("field") in (None, measure)
    )


def _ordered(sort: t.Any, totals: dict[t.Any, float], measure: str) -> list[t.Any]:
    names = list(totals)
    order = sort.get("order") if isinstance(sort, dict) else None
    if _sorts_by_measure(sort, measure):
        descending = (isinstance(sort, str) and sort.startswith("-")) or order == "descending"
        return sorted(names, key=lambda k: totals[k], reverse=descending)
    if isinstance(sort, list):
        listed = [name for name in dict.fromkeys(sort) if name in totals]
        return listed + sorted((name for name in names if name not in listed), key=str)
    if sort == "descending":
        return sorted(names, key=str, reverse=True)
    return sorted(names, key=str)


def _folds(measure: dict[str, t.Any]) -> bool:
    return measure.get("aggregate") not in _NON_ADDITIVE


def _keeps_sort_order(sort: t.Any, measure: str) -> bool:
    return isinstance(sort, list) or _sorts_by_measure(sort, measure)


def _total(value: t.Any) -> float:
    value = _unwrap_scalar(value)
    return 0.0 if value is None or value != value else float(value)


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


def _first_bars(
    spec: dict[str, t.Any],
    frame: nw.DataFrame[t.Any],
    bars: tuple[str, dict[str, t.Any], dict[str, t.Any]],
    limit: int,
) -> tuple[dict[str, t.Any], nw.DataFrame[t.Any]]:
    """
    Keep the first *limit* bars of a measure that does not add up.

    These are the first in a sort on the measure or an explicit order, otherwise those
    furthest from zero.
    """
    field, category, measure = bars
    aggregate = measure["aggregate"]
    measure_field = _field(measure)
    assert measure_field is not None
    present = frame.filter(~nw.col(field).is_null())
    if aggregate not in _UNCAST:
        present = present.with_columns(nw.col(measure_field).cast(nw.Float64))
    grouped = present.group_by(field).agg(_NON_ADDITIVE[aggregate](measure_field).alias("__total"))
    totals = {
        _unwrap_scalar(key): _total(value)
        for key, value in sorted(
            zip(grouped[field].to_list(), grouped["__total"].to_list(), strict=True),
            key=lambda pair: str(_unwrap_scalar(pair[0])),
        )
    }
    sort = category.get("sort")
    if _keeps_sort_order(sort, measure_field):
        kept = _ordered(sort, totals, measure_field)[:limit]
    else:
        kept = sorted(totals, key=lambda name: abs(totals[name]), reverse=True)[:limit]
    spec = copy.deepcopy(spec)
    _captioned(spec, _not_shown(len(totals) - len(kept)))
    column = nw.col(field)
    out = frame.filter(column.is_null() | column.cast(nw.String).is_in([str(k) for k in kept]))
    return spec, out


def top_categories(
    spec: dict[str, t.Any],
    rows: t.Any,
    limit: int = TOP_CATEGORIES,
) -> tuple[dict[str, t.Any], t.Any]:
    """
    Draw at most *limit* bars of a bar chart of one category and one measure.

    A sum or count keeps the ``limit - 1`` largest bars and folds the rest into one
    ``OTHER`` bar. A measure that does not add up, e.g. a mean, keeps the first *limit*
    bars and says under the title how many more are not shown. Any other chart, or one
    with few enough categories, comes back unchanged.
    """
    frame = _as_nw_frame(rows)
    if frame is None:
        return spec, rows
    was_nw = isinstance(rows, nw.DataFrame)
    bars = _bars(spec, frame)
    if bars is None:
        return spec, rows
    field, category, measure = bars
    series = frame[field]
    distinct = series.drop_nulls().n_unique()
    if distinct <= limit:
        return spec, rows
    if not _folds(measure):
        spec, out = _first_bars(spec, frame, bars, limit)
        return spec, out if was_nw else out.to_native()
    measure_field = _field(measure)
    if measure.get("aggregate") == "count":
        grouped = (
            frame.filter(~nw.col(field).is_null()).group_by(field).agg(nw.len().alias("__total"))
        )
    else:
        assert measure_field is not None
        grouped = (
            frame.filter(~nw.col(field).is_null())
            .with_columns(nw.col(measure_field).cast(nw.Float64).alias("__total"))
            .group_by(field)
            .agg(nw.col("__total").sum())
        )
    keys = [_unwrap_scalar(v) for v in grouped[field].to_list()]
    vals = [float(_unwrap_scalar(v) or 0.0) for v in grouped["__total"].to_list()]
    totals = dict(zip(keys, vals, strict=True))
    kept_list = sorted(keys, key=lambda k: totals[k], reverse=True)[: limit - 1]
    kept = set(kept_list)
    label = OTHER if OTHER not in kept else f"{OTHER} ({len(totals) - len(kept)})"

    col_expr = nw.col(field).cast(nw.String)
    kept_str = [str(k) for k in kept_list]
    replaced = (
        nw.when(nw.col(field).is_null() | col_expr.is_in(kept_str))
        .then(col_expr)
        .otherwise(nw.lit(label))
    )
    out = frame.with_columns(replaced.alias(field))
    if measure.get("aggregate") is None:
        assert measure_field is not None
        out = (
            out.filter(~nw.col(field).is_null())
            .with_columns(nw.col(measure_field).cast(nw.Float64))
            .group_by(field)
            .agg(nw.col(measure_field).sum())
        )

    order = [
        name
        for name in _ordered(category.get("sort"), totals, measure_field or "")
        if name in kept
    ]
    spec = copy.deepcopy(spec)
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
    _, reduced = top_categories(spec, frame)
    return int(reduced[bars[0]].drop_nulls().n_unique())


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
            elif name in ("x", "y") and mark == "bar" and count > TOP_CATEGORIES:
                if bars is not None and bars[0] == field and not _folds(bars[2]):
                    kept = (
                        f"first {TOP_CATEGORIES} in its sort order"
                        if _keeps_sort_order(bars[1].get("sort"), _field(bars[2]) or "")
                        else f"{TOP_CATEGORIES} furthest from zero"
                    )
                    notes.append(
                        f"{field!r} has {count} values, so the chart draws the {kept} and says "
                        f"'{_not_shown(count - TOP_CATEGORIES)}': its values don't add up to one "
                        f"'{OTHER}' bar. To show another cut, rank and limit to the bars you want "
                        "and say so in the title, or draw points (a dot plot)."
                    )
                elif bars is not None and bars[0] == field:
                    notes.append(
                        f"{field!r} has {count} values, so the chart draws the {TOP_CATEGORIES - 1} "
                        f"largest and one '{OTHER}' bar summing the other {count - TOP_CATEGORIES + 1}."
                    )
                else:
                    notes.append(
                        f"{field!r} has {count} values, more bars than can be read; rank and limit "
                        f"to at most {TOP_CATEGORIES}."
                    )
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
