"""Translate simple Vega-Lite aggregations into a grouped Narwhals query."""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import narwhals as nw

from panel_flowdash.queryable import NarwhalsQueryable, _unwrap_scalar

# Ops computed exactly as Vega's aggregate transform: sum, mean, median, min and
# max skip null and NaN (FlowDash ships infinities as null too) and are undefined
# without a valid value; count counts rows; distinct counts values, null included.
_OPS = ("mean", "median", "min", "max", "sum", "count", "distinct")
_MARKS = (
    "bar",
    "area",
    "arc",
    "line",
    "trail",
    "point",
    "circle",
    "square",
    "tick",
    "rect",
    "rule",
    "text",
)
# Channels whose field identifies a mark's position, and those a stacked mark
# sorts its segments by, so every group draws as its own mark in a fixed order.
# Vega-Lite drops theta and radius from Cartesian marks and x and y from arcs.
_POSITION = ("x", "y", "row", "column")
_POLAR_POSITION = ("theta", "radius", "row", "column")
# Marks drawn as one path through their points, which Vega sorts by x or y and
# then by row order.
_PATHS = ("line", "trail", "area")
_STACK_BY = ("color", "fill", "stroke", "opacity", "detail")
_STACKED = ("bar", "area", "arc")
_CHANNELS = (
    *_POSITION,
    "theta",
    "radius",
    *_STACK_BY,
    "fillOpacity",
    "strokeOpacity",
    "size",
    "shape",
    "tooltip",
    "text",
)
_TOP_LEVEL = {
    "$schema",
    "mark",
    "encoding",
    "title",
    "width",
    "height",
    "autosize",
    "config",
    "description",
    "name",
    "padding",
    "background",
}
_CHANNEL_KEYS = {
    "field",
    "type",
    "aggregate",
    "title",
    "axis",
    "legend",
    "scale",
    "format",
    "formatType",
    "sort",
    "header",
}
_SORTS = ("ascending", "descending")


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


def _key_dtype(source: NarwhalsQueryable, column: str, dtype) -> bool:
    # Vega groups by String(value). Floats (NaN and -0), datetimes (Date strings
    # drop milliseconds) and object columns (1 and "1") can group differently.
    if dtype == nw.Categorical:
        # Polars and DuckDB categories are strings; pandas ones can be anything.
        native = nw.to_native(source.frame)
        if hasattr(native, "iloc") and native[column].cat.categories.inferred_type not in (
            "string",
            "empty",
        ):
            return False
    return (
        dtype.is_integer()
        or dtype in (nw.String, nw.Categorical, nw.Boolean, nw.Date)
        or isinstance(dtype, nw.Enum)
    )


def _measure_dtype(dtype) -> bool:
    return (dtype.is_integer() or dtype.is_float()) and dtype != nw.Boolean


@dataclass(frozen=True)
class Aggregate:
    """A Vega-Lite view whose aggregates are computed by the source.

    The result has one row per group, with each aggregated channel's value under
    its own field name, so Vega-Lite's aggregate over the single row returns it
    unchanged. ``count`` and ``distinct`` become a ``sum`` of the precomputed value.
    """

    keys: tuple[str, ...]
    measures: tuple[tuple[str, str, str | None], ...]
    spec: dict[str, Any]
    numeric: tuple[str, ...]
    fields: tuple[tuple[str, str | None], ...]

    def collect(self, source: NarwhalsQueryable, limit: int):
        """Return ``(groups, extremes)``, or None where Vega would group rows differently."""
        needed = {*self.keys, *self.numeric, *(f for _, op, f in self.measures if op != "count")}
        frame = source.frame
        schema = frame.collect_schema()
        frame = frame.select(*(c for c in schema if c in needed))

        def valid(column):
            # Vega never receives non-finite floats, which FlowDash ships as null.
            if schema[column].is_float():
                return nw.when(nw.col(column).is_finite()).then(nw.col(column))
            return nw.col(column)

        prepared = {}
        for _, op, column in self.measures:
            if op in ("sum", "mean", "median"):
                # Vega adds doubles, where integer sums could overflow.
                prepared[column] = valid(column).cast(nw.Float64)
            elif op in ("min", "max"):
                prepared[column] = valid(column)
        extremes = {column: f"__fd_abs_{column}" for column in self.numeric}
        columns = [
            *(value.alias(column) for column, value in prepared.items()),
            # As floats, since the absolute value of a signed integer's minimum
            # overflows. FlowDash's number format counts infinities, like main's.
            *(
                nw.col(column).cast(nw.Float64).fill_nan(None).abs().alias(alias)
                for column, alias in extremes.items()
            ),
        ]
        if columns:
            frame = frame.with_columns(*columns)
        aggs = [nw.col(a).max().alias(a) for a in extremes.values()]
        for name, op, column in self.measures:
            if op == "count":
                aggs.append(nw.len().alias(name))
            elif op == "distinct":
                aggs.append(nw.col(column).n_unique().alias(name))
            elif op == "sum":
                aggs += [
                    nw.col(column).sum().alias(name),
                    nw.col(column).count().alias(f"__fd_valid_{name}"),
                ]
            else:
                aggs.append(getattr(nw.col(column), op)().alias(name))
        groups = frame.group_by(*self.keys).agg(*aggs).sort(*self.keys, nulls_last=True)
        groups = groups.head(limit + 1)
        if isinstance(groups, nw.LazyFrame):
            groups = groups.collect()
        for name, op, _ in self.measures:
            if op == "sum":
                valid = f"__fd_valid_{name}"
                groups = groups.with_columns(
                    nw.when(nw.col(valid) > 0).then(nw.col(name)).alias(name)
                ).drop(valid)
        if not self._distinct_keys(groups):
            return None
        found = {}
        for column, alias in extremes.items():
            values = [
                v
                for v in map(_unwrap_scalar, groups[alias].to_list())
                if v is not None and not math.isnan(v)
            ]
            found[column] = max(values) if values else None
        for column, field in self.fields:
            found[column] = found.get(field) if field else None
        return groups.drop(list(extremes.values())), found

    def _distinct_keys(self, groups) -> bool:
        # Vega's group key is String(value) for one field and joins several with "|".
        text = []
        for key in self.keys:
            column = groups[key]
            values = (
                [str(v).lower() for v in column.to_list()]
                if column.dtype == nw.Boolean
                else column.cast(nw.String).to_list()
            )
            text.append(
                [
                    "null" if null else str(v)
                    for v, null in zip(values, column.is_null().to_list(), strict=True)
                ]
            )
        keys = ["|".join(row) for row in zip(*text, strict=True)]
        return len(set(keys)) == len(keys)


def plan_aggregate(
    spec: dict[str, Any], source: NarwhalsQueryable, labels: dict[str, str] | None = None
) -> Aggregate | None:
    """Plan computing *spec*'s aggregates in *source*, or None unless they are certain to draw the same.

    *labels* gives the column labels FlowDash titles channels with, which the
    rewritten ``count`` and ``distinct`` channels would otherwise lose.
    """
    if spec.keys() - _TOP_LEVEL or not isinstance(spec.get("encoding"), dict):
        return None
    mark = spec.get("mark")
    mark_type = mark.get("type") if isinstance(mark, dict) else mark
    if mark_type not in _MARKS:
        return None
    if isinstance(mark, dict) and isinstance(mark.get("tooltip"), dict):
        return None
    config = spec.get("config", {})
    if not isinstance(config, dict) or {"fieldTitle", "countTitle"} & config.keys():
        return None
    schema = source.frame.collect_schema()
    if any(str(c).startswith("__fd_") for c in schema):
        return None
    labels = labels or {}
    keys: dict[str, set[str]] = {}
    measures: dict[str, tuple[str, str | None]] = {}
    # The op each source field is aggregated with: one per field, so no measure
    # overwrites a column another reads.
    ops: dict[str, str] = {}
    rewritten = copy.deepcopy(spec)
    count_fields: list[tuple[str, str | None]] = []
    numeric: set[str] = set()
    aggregated = []
    dropped = ("x", "y") if mark_type == "arc" else ("theta", "radius")
    for name, value in spec["encoding"].items():
        if name not in _CHANNELS or name in dropped:
            return None
        several = name == "tooltip" and isinstance(value, list)
        entries = value if several else [value]
        targets = rewritten["encoding"][name] if several else [rewritten["encoding"][name]]
        for channel, target in zip(entries, targets, strict=True):
            if not isinstance(channel, dict) or channel.keys() - _CHANNEL_KEYS - {
                "value",
                "datum",
            }:
                return None
            sort = channel.get("sort")
            if "sort" in channel and sort not in _SORTS and not isinstance(sort, list):
                return None
            field, op = channel.get("field"), channel.get("aggregate")
            if op is None:
                if field is None:
                    continue
                if (
                    not isinstance(field, str)
                    or field not in schema
                    or not _key_dtype(source, field, schema[field])
                ):
                    return None
                keys.setdefault(field, set()).add(name)
                continue
            if op not in _OPS:
                return None
            aggregated.append(name)
            if field is not None and (
                not isinstance(field, str) or field not in schema or re.search(r"[.\[\]\\]", field)
            ):
                return None
            if op in ("count", "distinct"):
                # The channel reads a precomputed field, whose name Vega-Lite
                # would show wherever the channel has no title of its own.
                if "title" in channel and not (
                    isinstance(channel["title"], str) and channel["title"]
                ):
                    return None
                if op == "count":
                    column = "__fd_count" if field is None else f"__fd_count_{field}"
                    title = labels.get(field, "Count of Records")
                else:
                    if field is None or not _key_dtype(source, field, schema[field]):
                        return None
                    if ops.setdefault(field, op) != op:
                        return None
                    column = f"__fd_distinct_{field}"
                    title = f"Distinct of {labels.get(field, field)}"
                target.pop("field", None)
                target.update(aggregate="sum", field=column)
                target.setdefault("title", title)
                measures[column] = (op, field)
                count_fields.append((column, field))
                if field is not None and _measure_dtype(schema[field]):
                    numeric.add(field)
                continue
            if field is None or not _measure_dtype(schema[field]):
                return None
            if ops.setdefault(field, op) != op:
                return None
            measures[field] = (op, field)
            numeric.add(field)
    if not keys or not measures or set(keys) & set(ops):
        return None
    # Each group must draw its own mark: at its own position, or as its own
    # segment of a stack sorted by the stack-by fields. Otherwise marks overlap
    # in row order, which the grouped rows do not keep.
    position = _POLAR_POSITION if mark_type == "arc" else _POSITION
    drawn_by = (
        position + _STACK_BY
        if mark_type in _STACKED and _stacks(spec["encoding"], aggregated, mark_type)
        else position
    )
    if any(channels.isdisjoint(drawn_by) for channels in keys.values()):
        return None
    # A path through points sharing an x (or y) visits them in row order.
    if mark_type in _PATHS and sum(not c.isdisjoint(("x", "y")) for c in keys.values()) > 1:
        return None
    if mark_type == "bar" and _top_categories_shape(spec):
        return None
    return Aggregate(
        keys=tuple(keys),
        measures=tuple((name, op, f) for name, (op, f) in measures.items()),
        spec=rewritten,
        numeric=tuple(sorted(numeric)),
        fields=tuple(count_fields),
    )


def _stacks(encoding, aggregated, mark_type) -> bool:
    """Whether Vega-Lite stacks the marks, sorting each stack by its stack-by fields."""
    stacked = ("theta",) if mark_type == "arc" else ("x", "y")
    measure = [c for c in stacked if c in aggregated]
    if len(measure) != 1:
        return False
    channel = encoding[measure[0]]
    scale = channel.get("scale")
    return channel.get("type", "quantitative") == "quantitative" and not (
        isinstance(scale, dict) and scale.get("type") not in (None, "linear")
    )


def _top_categories_shape(spec) -> bool:
    """Whether FlowDash may bucket the bars' smaller categories into "Other" from the rows."""
    encoding = spec["encoding"]
    fields = {c.get("field") for c in encoding.values() if isinstance(c, dict)} - {None}
    x, y = encoding.get("x", {}), encoding.get("y", {})
    return any(
        isinstance(m, dict)
        and m.get("aggregate") in ("sum", "count")
        and fields <= {k.get("field"), m.get("field")}
        for k, m in ((x, y), (y, x))
        if isinstance(k, dict)
    )
