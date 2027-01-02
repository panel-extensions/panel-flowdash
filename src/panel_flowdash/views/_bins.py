"""Translate simple Vega-Lite aggregations into a grouped Narwhals query."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import narwhals as nw

from panel_flowdash.queryable import NarwhalsQueryable, _unwrap_scalar


@dataclass(frozen=True)
class Bins:
    axis: str
    group: str
    measure: str | None
    step: float | None = None
    start: float = 0
    last_index: int = 0

    def collect(self, source: NarwhalsQueryable, prepared, limit: int):
        frame, selected = source._match_frame(prepared or ())
        total = nw.len() if self.measure is None else nw.col(self.measure).sum()
        part = total
        if selected is not None:
            # Compute the selected contribution before binning: a brush can
            # cut through a bin, and eager group-bys need a concrete column.
            flag = "__match"
            while flag in source.schema():
                flag += "_"
            value = 1 if self.measure is None else nw.col(self.measure)
            contribution = nw.when(selected).then(value).otherwise(0)
            frame = frame.with_columns(contribution.alias(flag))
            part = nw.col(flag).sum()
        if self.step:
            column = nw.col(self.group).cast(nw.Float64)
            frame = frame.filter(column >= self.start)
            # Vega adds epsilon so decimal edges like 0.3 / 0.1 round into the next bin.
            index = (column - self.start) / self.step + 1e-14
            if hasattr(index, "floor"):
                index = index.floor()
            else:
                # Before Narwhals 2.9, DuckDB's // on floats is true division.
                rounded = index.round(0)
                index = nw.when(rounded > index).then(rounded - 1).otherwise(rounded)
            index = index.clip(upper_bound=self.last_index)
            frame = frame.with_columns((self.start + index * self.step).alias(self.group))
        bins = frame.group_by(self.group).agg(total.alias("__total"), part.alias("__selected"))
        if self.step:
            bins = bins.with_columns((nw.col(self.group) + self.step).alias("__end"))
        bins = bins.sort(self.group).head(limit + 1)
        return bins.collect() if isinstance(bins, nw.LazyFrame) else bins

    def layers(self, spec):
        spec = copy.deepcopy(spec)
        encoding = spec["encoding"]
        measure_axis = "y" if self.axis == "x" else "x"
        measure = encoding.pop(measure_axis)
        # Vega-Lite infers the type from the aggregate, but not from a field name.
        measure.pop("aggregate")
        measure.setdefault("type", "quantitative")
        measure.setdefault("title", self.measure or "Count")
        # Sorting by the opposite axis must use the same domain in both layers.
        group = encoding[self.axis]
        sort = group.get("sort")
        if sort in (measure_axis, f"-{measure_axis}"):
            order = "descending" if sort.startswith("-") else "ascending"
            group["sort"] = {"field": "__total", "op": "sum", "order": order}
        elif isinstance(sort, dict):
            group["sort"] = {**sort, "field": "__total", "op": "sum"}
        if self.step:
            group["bin"] = "binned"
            encoding[self.axis + "2"] = {"field": "__end"}
            # Vega's domain includes empty bins at either end of the range.
            scale = group.setdefault("scale", {})
            if isinstance(scale, dict):
                stop = self.start + (self.last_index + 1) * self.step
                scale.setdefault("domain", [self.start, stop])
        mark = spec.pop("mark")
        base = {
            "mark": mark,
            "encoding": {
                measure_axis: {**measure, "field": "__total"},
                "opacity": {
                    "condition": {"test": "datum.__selected === datum.__total", "value": 0},
                    "value": 0.25,
                },
            },
        }
        if params := spec.pop("params", None):
            base["params"] = params
        foreground = {"mark": mark, "encoding": {measure_axis: {**measure, "field": "__selected"}}}
        spec["layer"] = [base, foreground]
        return spec


def plan_bins(spec: dict[str, Any], source: NarwhalsQueryable) -> Bins | None:
    encoding = spec.get("encoding", {})
    if spec.get("transform") or "mark" not in spec or encoding.keys() - {"x", "y", "opacity"}:
        return None
    # A field or expression may depend on rows not present in the grouped result.
    opacity = encoding.get("opacity", {})
    condition = opacity.get("condition", {})
    if opacity.keys() - {"value", "condition"}:
        return None
    if condition and not (isinstance(condition, dict) and {"param", "value"} <= condition.keys()):
        return None
    for axis, other in (("x", "y"), ("y", "x")):
        key, value = encoding.get(axis, {}), encoding.get(other, {})
        group, op = key.get("field"), value.get("aggregate")
        if not group or op not in ("sum", "count") or "aggregate" in key or "timeUnit" in key:
            continue
        measure = value.get("field") if op == "sum" else None
        sort = key.get("sort")
        if isinstance(sort, dict) and (sort.get("op") != op or sort.get("field") != measure):
            return None
        if op == "sum" and (not measure or measure == group):
            return None
        if group in ("__total", "__selected", "__end") or group not in source.schema():
            return None
        if "bin" not in key or key["bin"] is False:
            return Bins(axis, group, measure)
        options = {} if key["bin"] is True else key["bin"]
        if not isinstance(options, dict) or options.keys() - {"step", "maxbins", "anchor"}:
            return None
        span = source.column_span(group)
        if span is None or not all(
            isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) and math.isfinite(v)
            for v in span
        ):
            return None
        low, high = map(float, span)
        step = options.get("step")
        if step is None:
            width = (high - low) / max(1, options.get("maxbins", 10))
            scale = 10 ** math.floor(math.log10(width)) if width > 0 else 1
            step = next(m * scale for m in (1, 2, 5, 10) if m * scale >= width)
        if not isinstance(step, (float, int)) or not math.isfinite(step) or step <= 0:
            return None
        start = step * math.floor(low / step)
        if start > low:  # e.g. 17 * 0.1 rounds above 1.7
            start -= step
        stop = step * math.ceil(high / step)
        # Vega includes the upper extent, then shifts both ends to align with the anchor.
        last = max(0, math.ceil((stop - start) / step) - 1)
        if (anchor := options.get("anchor")) is not None:
            start += anchor - (start + step * math.floor((anchor - start) / step))
        return Bins(axis, group, measure, step, start, last)
    return None


# The charts whose aggregates the source computes: unstacked bars with one
# discrete position and rects with two, averaging one numeric field. Each group
# is then one mark in its own band or cell, drawn in the order of its first row.
# Everything else keeps the raw rows, as do presentation options not named here.
_TOP_LEVEL = {
    "$schema",
    "mark",
    "encoding",
    "title",
    "width",
    "height",
    "autosize",
    "description",
    "padding",
    "background",
    "config",
}
_MARK = {"type", "tooltip", "color", "opacity", "cornerRadius", "cornerRadiusEnd"}
_CONFIG = {"axis", "axisX", "axisY", "axisBand", "legend", "title", "view", "background", "font"}
_KEY = {"field", "type", "title", "axis", "sort"}
_MEAN = {"field", "type", "aggregate", "title", "axis", "legend", "scale", "format"}
_SAFE_INTEGER = 2**53 - 1
# Source and browser means may differ by rounding, up to about this fraction of
# the mean; groups whose values cancel further keep the raw rows.
_RELATIVE_ERROR = 1e-9


@dataclass(frozen=True)
class Aggregate:
    """A bar or rect chart whose means the source computes, one row per group.

    Vega-Lite's mean over each group's single row returns the value unchanged, so
    the spec is drawn as written.
    """

    keys: tuple[str, ...]
    measure: str

    def collect(self, source: NarwhalsQueryable, limit: int):
        """Return ``(groups, extremes)``, or None where the browser could draw the rows differently."""
        column = self.measure
        frame = _numbered(source.frame.select(*self.keys, column))
        if frame is None:
            return None
        dtype = frame.collect_schema()[column]
        # FlowDash ships non-finite floats as null, and Vega's mean skips nulls.
        value = nw.col(column).cast(nw.Float64)
        if dtype.is_float():
            value = nw.when(nw.col(column).is_finite()).then(value)
        frame = frame.with_columns(
            value.alias("__fd_value"),
            value.abs().alias("__fd_magnitude"),
            # FlowDash's number format reads the rows' largest absolute value,
            # infinities included, as a float so an integer minimum can't overflow.
            nw.col(column).cast(nw.Float64).fill_nan(None).abs().alias("__fd_extreme"),
        )
        groups = (
            frame.group_by(*self.keys)
            .agg(
                nw.col("__fd_value").mean().alias(column),
                nw.col("__fd_magnitude").sum(),
                nw.col("__fd_extreme").max(),
                nw.col("__fd_row").min(),
            )
            .sort("__fd_row")
            .head(limit + 1)
        )
        if isinstance(groups, nw.LazyFrame):
            groups = groups.collect()
        if not (len(groups) and self._exact_keys(groups) and self._accurate(groups)):
            return None
        extremes = [
            v
            for v in map(_unwrap_scalar, groups["__fd_extreme"].to_list())
            if v is not None and not math.isnan(v)
        ]
        groups = groups.drop("__fd_magnitude", "__fd_extreme", "__fd_row")
        return groups, {column: max(extremes) if extremes else None}

    def _exact_keys(self, groups) -> bool:
        # Keys reach the browser as the same distinct values: no nulls, whose
        # string key Vega shares with "null", and integers JavaScript holds exactly.
        for key in self.keys:
            column = groups[key]
            if column.null_count():
                return False
            if column.dtype.is_integer():
                lo, hi = _unwrap_scalar(column.min()), _unwrap_scalar(column.max())
                if not -_SAFE_INTEGER <= lo <= hi <= _SAFE_INTEGER:
                    return False
        return True

    def _accurate(self, groups) -> bool:
        for mean, magnitude in zip(
            groups[self.measure].to_list(), groups["__fd_magnitude"].to_list(), strict=True
        ):
            mean, magnitude = _unwrap_scalar(mean), _unwrap_scalar(magnitude)
            if mean is None or magnitude is None or math.isnan(mean):
                continue
            # A sum loses about machine epsilon of the sum of its absolute values.
            if magnitude * 2**-52 > _RELATIVE_ERROR * abs(mean):
                return False
        return True


def _numbered(frame):
    """Return *frame* with its rows numbered, or None for sources without a row order.

    The groups keep the order of their first row, in which Vega draws them:
    adjacent marks share antialiased edge pixels. DuckDB keeps the raw rows.
    """
    if isinstance(frame, nw.DataFrame):
        return frame.with_row_index("__fd_row")
    native = nw.to_native(frame)
    if type(native).__module__.startswith("polars") and type(native).__name__ == "LazyFrame":
        return nw.from_native(native.with_row_index("__fd_row"))
    return None


def _options(value: Any) -> bool:
    """Whether *value* is a plain option: text, numbers and lists or objects of them."""
    if isinstance(value, dict):
        return "signal" not in value and "expr" not in value and all(map(_options, value.values()))
    if isinstance(value, list):
        return all(map(_options, value))
    return value is None or isinstance(value, (str, int, float, bool))


def _key(channel: Any, schema) -> str | None:
    if (
        not isinstance(channel, dict)
        or channel.keys() - _KEY
        or channel.get("type") not in ("ordinal", "nominal")
        or channel.get("sort", "ascending") not in ("ascending", "descending")
        or not _options(channel)
    ):
        return None
    field = channel.get("field")
    if not isinstance(field, str) or field not in schema:
        return None
    dtype = schema[field]
    return field if dtype == nw.String or (dtype.is_integer() and dtype != nw.Boolean) else None


def _mean(channel: Any, schema, allowed: set[str]) -> str | None:
    if (
        not isinstance(channel, dict)
        or channel.keys() - allowed
        or channel.get("aggregate") != "mean"
        or channel.get("type") != "quantitative"
        or not _options(channel)
    ):
        return None
    field = channel.get("field")
    if not isinstance(field, str) or field not in schema:
        return None
    dtype = schema[field]
    return field if (dtype.is_integer() or dtype.is_float()) and dtype != nw.Boolean else None


def plan_aggregate(spec: dict[str, Any], source: NarwhalsQueryable) -> Aggregate | None:
    """Plan averaging *spec*'s groups in *source*, or None unless the chart is on the allow-list."""
    if spec.keys() - _TOP_LEVEL or not isinstance(spec.get("encoding"), dict):
        return None
    mark = spec.get("mark")
    if isinstance(mark, dict):
        if mark.keys() - _MARK or not isinstance(mark.get("tooltip", False), bool):
            return None
        mark = mark.get("type")
    config = spec.get("config", {})
    if (
        mark not in ("bar", "rect")
        or not isinstance(config, dict)
        or config.keys() - _CONFIG
        or not all(_options(v) for k, v in spec.items() if k not in ("mark", "encoding"))
    ):
        return None
    encoding = spec["encoding"]
    if encoding.keys() - {"x", "y", "color", "tooltip"}:
        return None
    schema = source.frame.collect_schema()
    position = _MEAN - {"legend", "scale", "format"}
    if mark == "rect":
        keys = (_key(encoding.get("x"), schema), _key(encoding.get("y"), schema))
        measure = _mean(encoding.get("color"), schema, _MEAN - {"axis", "format"})
    else:
        x, y = encoding.get("x"), encoding.get("y")
        key, value = (x, y) if isinstance(y, dict) and "aggregate" in y else (y, x)
        keys = (_key(key, schema),)
        measure = _mean(value, schema, position)
        if (
            "color" in encoding
            and _mean(encoding["color"], schema, _MEAN - {"axis", "format"}) != measure
        ):
            return None
    if None in keys or measure is None or len(set(keys)) < len(keys) or measure in keys:
        return None
    tooltip = encoding.get("tooltip", [])
    for channel in tooltip if isinstance(tooltip, list) else [tooltip]:
        if _key(channel, schema) not in keys and (
            _mean(channel, schema, _MEAN - {"axis", "legend", "scale"}) != measure
        ):
            return None
    return Aggregate(keys=keys, measure=measure)
