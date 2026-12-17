"""Translate simple Vega-Lite aggregations into a grouped Narwhals query."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any

import narwhals as nw

from panel_flowdash.queryable import NarwhalsQueryable


@dataclass(frozen=True)
class Bins:
    axis: str
    group: str
    measure: str | None
    step: float | None = None
    anchor: float = 0
    last_index: int | None = None

    def collect(self, source: NarwhalsQueryable, selected: nw.Expr | None, limit: int):
        frame = source.frame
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
            index = ((nw.col(self.group) - self.anchor) / self.step).floor()
            if self.last_index is not None:
                index = index.clip(upper_bound=self.last_index)
            frame = frame.with_columns((index * self.step + self.anchor).alias(self.group))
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
        if span is None or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in span):
            return None
        step = options.get("step")
        if step is None:
            width = (float(span[1]) - float(span[0])) / max(1, options.get("maxbins", 10))
            scale = 10 ** math.floor(math.log10(width)) if width > 0 else 1
            step = next(m * scale for m in (1, 2, 5, 10) if m * scale >= width)
        if not isinstance(step, (float, int)) or not math.isfinite(step) or step <= 0:
            return None
        anchor = options.get("anchor", 0)
        # Unlike interior edges, Vega includes the upper extent in the final bin.
        last = math.ceil((float(span[1]) - anchor) / step) - 1 if span[0] != span[1] else None
        return Bins(axis, group, measure, step, anchor, last)
    return None
