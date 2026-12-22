"""Which Vega-Lite aggregations can run against the source before rendering."""

import pandas as pd
import pytest

from panel_flowdash.queryable import NarwhalsQueryable
from panel_flowdash.views._bins import Bins, plan_bins


def test_histogram_counts_the_upper_extent_in_the_last_bin():
    source = NarwhalsQueryable(pd.DataFrame({"x": [-2, -1, 0, 1, 2]}))
    spec = {
        "mark": "bar",
        "encoding": {"x": {"field": "x", "bin": {"maxbins": 2}}, "y": {"aggregate": "count"}},
    }
    plan = plan_bins(spec, source)
    assert plan == Bins("x", "x", None, step=2, start=-2, last_index=1)
    assert plan.collect(source, (), 10).to_dict(as_series=False) == {
        "x": [-2, 0],
        "__end": [0, 2],
        "__total": [2, 3],
        "__selected": [2, 3],
    }


def test_horizontal_sum_respects_an_anchor_and_measure_sort():
    source = NarwhalsQueryable(pd.DataFrame({"hour": [0, 2, 4], "sales": [1, 2, 3]}))
    spec = {
        "mark": "bar",
        "encoding": {
            "y": {"field": "hour", "bin": {"step": 2, "anchor": 1}, "sort": "-x"},
            "x": {"field": "sales", "aggregate": "sum"},
        },
    }
    plan = plan_bins(spec, source)
    assert plan == Bins("y", "hour", "sales", step=2, start=1, last_index=1)
    encoding = plan.layers(spec)["encoding"]
    assert encoding["y"]["sort"] == {"field": "__total", "op": "sum", "order": "descending"}
    assert encoding["y"]["scale"]["domain"] == [1, 5]
    assert spec["encoding"]["y"]["sort"] == "-x"


@pytest.mark.parametrize(
    "group",
    [
        {"field": "missing"},
        {"field": "__total"},
        {"field": "x", "bin": {"step": 0}},
        {"field": "x", "bin": {"extent": [0, 1]}},
        {"field": "x", "timeUnit": "year"},
        {"field": "x", "sort": {"op": "mean", "field": "x"}},
    ],
)
def test_unrepresentable_groups_stay_client_side(group):
    source = NarwhalsQueryable(pd.DataFrame({"x": [0, 1], "__total": [1, 2]}))
    spec = {"mark": "bar", "encoding": {"x": group, "y": {"aggregate": "count"}}}
    assert plan_bins(spec, source) is None
