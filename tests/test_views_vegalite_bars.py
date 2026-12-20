"""How many bars a single-category bar chart draws, for measures that add up and those that don't."""

from __future__ import annotations

import narwhals as nw
import pandas as pd
import panel as pn
import polars as pl
import pyarrow as pa
import pytest

from panel_flowdash import TOP_CATEGORIES, VegaLite, bars_drawn, chart_notes, drawn_chart
from panel_flowdash.views.chart_design import OTHER, top_categories

vl = pytest.importorskip("vl_convert")

BACKENDS = {"pandas": pd.DataFrame, "polars": pl.DataFrame, "pyarrow": pa.table}


@pytest.fixture(params=list(BACKENDS))
def frame(request):
    return BACKENDS[request.param]


def states(frame, n=22):
    return frame({"state": [f"S{i:02d}" for i in range(n)], "rate": [float(i) for i in range(n)]})


def effects(frame):
    return frame(
        {
            "gene": [f"G{i:02d}" for i in range(25) for _ in range(2)],
            "effect": [-float(i) - offset for i in range(25) for offset in (0.0, 0.5)],
        }
    )


def bar(x, y, **extra):
    return {"mark": "bar", "encoding": {"x": x, "y": y}, **extra}


def mean_bar(aggregate="mean", **category):
    return bar(
        {"field": "state", "type": "nominal", **category},
        {"field": "rate", "aggregate": aggregate, "type": "quantitative"},
    )


def records(rows):
    return nw.from_native(rows, eager_only=True).rows(named=True)


def rendered(spec, rows, field="state"):
    """The categories Vega-Lite draws a bar for, in axis order."""
    channel = "x" if spec["encoding"]["x"].get("field") == field else "y"
    chart = {**spec, "data": {"values": records(rows)}, "width": 600, "height": 400}
    chart["encoding"] = {**chart["encoding"], "tooltip": [{"field": field, "type": "nominal"}]}
    scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
    (marks,) = [g["items"] for g in scene["items"][0]["items"] if g["role"] == "mark"]
    marks = sorted(marks, key=lambda mark: mark[channel])
    # Vega-Lite leaves fields starting with "__" out of the description.
    return [mark["description"].split(f"{field}: ", 1)[-1].split(";")[0] for mark in marks]


def drawn_bars(spec, rows, field="state"):
    """The bars drawn after capping, which keeps every row in place for linked selections."""
    capped, kept = drawn_chart(spec, rows)
    assert len(kept) == len(rows)
    assert nw.from_native(kept)[field].to_list() == nw.from_native(rows)[field].to_list()
    return rendered(capped, kept, field)


def folded_bars(spec, rows):
    capped, kept = drawn_chart(spec, rows)
    return rendered(capped, kept)


@pytest.mark.parametrize("aggregate", ["mean", "median", "min", "max", "stdev", "variance"])
def test_bars_that_do_not_add_up_keep_the_first_and_say_how_many_are_left_out(frame, aggregate):
    rows = effects(frame)
    spec = bar(
        {"field": "gene", "type": "nominal", "sort": "y"},
        {"field": "effect", "type": "quantitative", "aggregate": aggregate},
        title="Gene effect",
    )
    capped, _ = drawn_chart(spec, rows)
    assert capped["title"] == {"text": "Gene effect", "subtitle": "5 more not shown"}
    assert capped["encoding"]["x"]["sort"] == "y"
    assert drawn_bars(spec, rows, "gene") == rendered(spec, rows, "gene")[:TOP_CATEGORIES]
    assert bars_drawn(spec, rows) == TOP_CATEGORIES
    assert spec["title"] == "Gene effect"


@pytest.mark.parametrize("aggregate", ["average", "valid", "distinct"])
def test_every_non_additive_aggregate_is_capped(frame, aggregate):
    spec = mean_bar(aggregate)
    assert bars_drawn(spec, states(frame)) == TOP_CATEGORIES
    assert len(drawn_bars(spec, states(frame))) == TOP_CATEGORIES
    (note,) = chart_notes(spec, states(frame))
    assert "2 more not shown" in note


def outlier_rates(frame):
    """S00's mean is the lowest, but its maximum is the highest; S21 has the most rows."""
    names = ["S00", "S00", *(f"S{i:02d}" for i in range(1, 22)), "S21", "S21"]
    rates = [-1000.0, 1000.0, *(float(i + 1) for i in range(1, 22)), 1.0, 1.0]
    return frame({"state": names, "rate": rates})


@pytest.mark.parametrize(
    ("sort", "aggregate", "horizontal"),
    [
        ("-y", "mean", False),
        ("y", "mean", False),
        ("-x", "mean", True),
        ({"encoding": "y", "order": "descending"}, "mean", False),
        ({"field": "rate", "op": "max", "order": "descending"}, "mean", False),
        ({"field": "rate", "op": "min"}, "median", False),
        ({"field": "rate", "order": "descending"}, "max", False),
        ({"op": "count", "order": "descending"}, "mean", False),
        ({"field": "rate", "op": "distinct", "order": "descending"}, "mean", False),
        ([f"S{i:02d}" for i in (21, 0, 7, 99)], "mean", False),
    ],
    ids=[
        "-y",
        "y",
        "horizontal",
        "encoding",
        "max-of-mean",
        "min-of-median",
        "default-op",
        "count",
        "distinct",
        "listed",
    ],
)
def test_a_non_additive_chart_keeps_the_bars_its_sort_puts_first(
    frame, sort, aggregate, horizontal
):
    rows = outlier_rates(frame)
    spec = mean_bar(aggregate, sort=sort)
    if horizontal:
        spec["encoding"] = {"y": spec["encoding"]["x"], "x": spec["encoding"]["y"]}
    plain = rendered(spec, rows)
    assert drawn_bars(spec, rows) == plain[:TOP_CATEGORIES]
    capped, _ = drawn_chart(spec, rows)
    assert capped["title"]["text"] == f"{len(plain) - TOP_CATEGORIES} more not shown"
    (note,) = chart_notes(spec, rows)
    assert f"draws the first {TOP_CATEGORIES} in its sort order" in note


@pytest.mark.parametrize(
    "sort",
    [{"field": "rate", "op": "q1"}, {"field": "missing", "op": "max"}, {"encoding": "color"}],
)
def test_a_sort_that_cannot_be_reproduced_leaves_the_chart_whole(frame, sort):
    rows = states(frame)
    spec = mean_bar(sort=sort)
    assert top_categories(spec, rows) == (spec, rows)
    assert bars_drawn(spec, rows) == 22
    (note,) = chart_notes(spec, rows)
    assert "more bars than can be read" in note


def test_an_unsorted_non_additive_chart_keeps_the_bars_furthest_from_zero(frame):
    rows = frame(
        {
            "state": [f"S{i:02d}" for i in range(22)],
            "rate": [float((-1) ** i * i) for i in range(22)],
        }
    )
    spec, kept = top_categories(mean_bar(), rows)
    assert kept is rows
    assert drawn_bars(mean_bar(), rows) == [f"S{i:02d}" for i in range(2, 22)]
    assert spec["title"] == {"text": "2 more not shown", "fontWeight": "normal"}
    (note,) = chart_notes(mean_bar(), rows)
    assert note.startswith(
        f"'state' has 22 values, so the chart draws the {TOP_CATEGORIES} furthest from zero "
        "and says '2 more not shown'"
    )
    assert OTHER in note and "dot plot" in note


def test_a_null_category_counts_as_a_bar(frame):
    rows = frame(
        {
            "state": [*(f"S{i:02d}" for i in range(22)), None],
            "rate": [*map(float, range(22)), 30.0],
        }
    )
    spec = mean_bar(sort="-y")
    drawn = drawn_bars(spec, rows)
    assert drawn == rendered(spec, rows)[:TOP_CATEGORIES]
    assert drawn[0] == "null" and len(drawn) == bars_drawn(spec, rows) == TOP_CATEGORIES
    assert drawn_chart(spec, rows)[0]["title"]["text"] == "3 more not shown"
    assert "says '3 more not shown'" in chart_notes(spec, rows)[0]

    # Twenty names and a null are one bar too many.
    rows = frame({"state": [*(f"S{i:02d}" for i in range(20)), None], "rate": [1.0] * 21})
    assert bars_drawn(spec, rows) == len(drawn_bars(spec, rows)) == TOP_CATEGORIES


def test_bars_with_an_undefined_value_are_neither_drawn_nor_counted(frame):
    rows = frame(
        {
            "state": [*(f"S{i:02d}" for i in range(22)), "S00"],
            "rate": [None, *map(float, range(1, 22)), None],
        }
    )
    spec = mean_bar(sort="y")
    assert rendered(spec, rows)[0] == "S01"
    assert drawn_bars(spec, rows) == [f"S{i:02d}" for i in range(1, 21)]
    assert drawn_chart(spec, rows)[0]["title"]["text"] == "1 more not shown"
    assert bars_drawn(spec, rows) == TOP_CATEGORIES

    # The deviation of a single value is undefined, so no bar at all is drawn.
    single = mean_bar("stdev")
    assert top_categories(single, rows := states(frame)) == (single, rows)
    assert bars_drawn(single, states(frame)) == len(rendered(single, states(frame))) == 0
    assert chart_notes(single, states(frame)) == []


def test_the_caption_goes_under_an_existing_subtitle(frame):
    spec = mean_bar()
    spec["title"] = {"text": "Rate", "subtitle": "Per state", "anchor": "start"}
    capped, _ = top_categories(spec, states(frame))
    assert capped["title"] == {
        "text": "Rate",
        "subtitle": ["Per state", "2 more not shown"],
        "anchor": "start",
    }
    assert spec["title"]["subtitle"] == "Per state"


def test_the_caption_of_an_untitled_chart_keeps_the_title_style(frame):
    spec = mean_bar()
    spec["title"] = {"text": "", "anchor": "start", "color": "red"}
    capped, _ = top_categories(spec, states(frame))
    assert capped["title"] == {
        "text": "2 more not shown",
        "anchor": "start",
        "color": "red",
        "fontWeight": "normal",
    }


def test_a_few_non_additive_bars_come_back_unchanged(frame):
    rows = states(frame, TOP_CATEGORIES)
    spec = mean_bar()
    assert top_categories(spec, rows) == (spec, rows)
    assert chart_notes(spec, rows) == []


def test_a_sum_still_folds_the_rest_into_other(frame):
    spec = bar(
        {"field": "state", "type": "nominal", "sort": "-y"},
        {"field": "rate", "type": "quantitative"},
    )
    _, folded = top_categories(spec, states(frame))
    assert OTHER in set(nw.from_native(folded)["state"].to_list())
    assert len(folded) == TOP_CATEGORIES
    assert bars_drawn(spec, states(frame)) == TOP_CATEGORIES
    (note,) = chart_notes(spec, states(frame))
    assert f"'{OTHER}' bar summing the other 3" in note


@pytest.mark.parametrize("aggregate", ["sum", "count"])
def test_a_folded_null_category_counts_as_a_bar(frame, aggregate):
    rows = frame({"state": [*(f"S{i:02d}" for i in range(20)), None], "rate": [1.0] * 21})
    spec = mean_bar(aggregate)
    assert bars_drawn(spec, rows) == len(folded_bars(spec, rows)) == TOP_CATEGORIES
    (note,) = chart_notes(spec, rows)
    assert f"draws the {TOP_CATEGORIES - 2} largest" in note


@pytest.mark.parametrize("aggregate", ["mean", "sum", "count"])
def test_a_category_may_have_any_column_name(frame, aggregate):
    rows = frame(
        {"__total": [f"S{i:02d}" for i in range(22)], "rate": [float(i) for i in range(22)]}
    )
    spec = bar(
        {"field": "__total", "type": "nominal", "sort": "-y"},
        {"field": "rate", "aggregate": aggregate, "type": "quantitative"},
    )
    capped, kept = drawn_chart(spec, rows)
    assert len(rendered(capped, kept, "__total")) == bars_drawn(spec, rows) == TOP_CATEGORIES
    view = VegaLite(data=nw.from_native(rows).to_pandas(), spec=spec)
    assert view._error == "" and isinstance(view._rendered, pn.pane.Vega)


@pytest.mark.parametrize("aggregate", ["mean", "sum", None])
@pytest.mark.parametrize("sort", [None, "-y", ["S01", "S00"]])
def test_a_measure_that_is_not_numeric_leaves_the_chart_whole(frame, aggregate, sort):
    rows = frame(
        {"state": [f"S{i:02d}" for i in range(22)], "rate": [*map(str, range(21)), "N/A"]}
    )
    spec = mean_bar(aggregate, **({} if sort is None else {"sort": sort}))
    assert top_categories(spec, rows) == (spec, rows)
    assert bars_drawn(spec, rows) is None
    (note,) = chart_notes(spec, rows)
    assert "more bars than can be read" in note
    view = VegaLite(data=nw.from_native(rows).to_pandas(), spec=spec)
    assert view._error == "" and isinstance(view._rendered, pn.pane.Vega)


@pytest.mark.parametrize(
    "spec",
    [
        mean_bar("q1"),
        mean_bar()
        | {
            "encoding": {
                **mean_bar()["encoding"],
                "y": {"field": "missing", "aggregate": "mean", "type": "quantitative"},
            }
        },
        bar({"field": "state", "type": "nominal"}, {"field": "missing", "type": "quantitative"}),
        mean_bar()
        | {"params": [{"name": "pick", "select": {"type": "point", "fields": ["state"]}}]},
        mean_bar() | {"transform": [{"filter": "datum.rate > 1"}]},
        mean_bar() | {"mark": "line"},
    ],
    ids=["quartile", "missing-measure", "missing-sum", "selection", "transform", "line"],
)
def test_bars_neither_rule_covers_are_kept(frame, spec):
    rows = states(frame)
    assert top_categories(spec, rows)[1] is rows
    assert bars_drawn(spec, rows) is None


def test_the_quartile_note_asks_to_rank_and_limit(frame):
    (note,) = chart_notes(mean_bar("q1"), states(frame))
    assert "more bars than can be read" in note


class TestLinkedSelections:
    """Lasso masks index the rows the view sends, so capping must keep every row in place."""

    def masked(self, view, mask, key="mask"):
        datasets = {
            "__flowdash_filters": [{"unit": 0, "active": False}],
            "__flowdash_brushes": [{"unit": 0, "active": False}],
            "__flowdash_shapes": [{"unit": 0, "mask": None, "filterMask": None, key: mask}],
        }
        chart = {**view._pane.object, "datasets": datasets, "width": 600, "height": 400}
        scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
        layers = [g["items"] for g in scene["items"][0]["items"] if g["role"] == "mark"]
        return [
            sorted(m["description"].split("state: ", 1)[1].split(";")[0] for m in layer)
            for layer in layers
        ]

    @pytest.fixture
    def view(self):
        # Rising rates sorted by a descending mean leave out S00 and S01.
        return VegaLite(data=states(pd.DataFrame), spec=mean_bar(sort="-y"))

    def test_a_mask_on_a_left_out_row_highlights_nothing(self, view):
        rows = len(view._pane.object["data"]["values"])
        assert rows == 22
        mask = [i == 0 for i in range(rows)]
        background, foreground = self.masked(view, mask)
        assert len(background) == TOP_CATEGORIES and "S00" not in background
        assert foreground == []

    def test_a_mask_on_a_kept_row_highlights_that_bar(self, view):
        mask = [i == 5 for i in range(22)]
        _, foreground = self.masked(view, mask)
        assert foreground == ["S05"]

    def test_a_filter_mask_keeps_the_rows_it_selects(self, view):
        mask = [i in (0, 5, 21) for i in range(22)]
        background, _ = self.masked(view, mask, "filterMask")
        assert background == ["S05", "S21"]
