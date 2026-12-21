"""Translate simple Vega-Lite aggregations into a grouped Narwhals query."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import narwhals as nw

from panel_flowdash.queryable import NarwhalsQueryable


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
