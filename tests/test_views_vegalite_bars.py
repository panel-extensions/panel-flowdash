"""How many bars a single-category bar chart draws, for measures that add up and those that don't."""

from __future__ import annotations

import copy
import math

import narwhals as nw
import pandas as pd
import panel as pn
import polars as pl
import pyarrow as pa
import pytest

import panel_flowdash as fd
from panel_flowdash import TOP_CATEGORIES, VegaLite, bars_drawn, chart_notes, drawn_chart
from panel_flowdash.queryable import Predicate
from panel_flowdash.selection import Selection
from panel_flowdash.views import chart_design
from panel_flowdash.views.chart_design import CAP_PREFIX, OTHER, top_categories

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
    channel = "x" if spec["encoding"]["x"].get("type") in ("nominal", "ordinal") else "y"
    # A folded category is drawn from a derived field titled by the column.
    category = {**spec["encoding"][channel], "title": field}
    tooltip = [{key: category[key] for key in ("field", "type", "title")}]
    chart = {**spec, "data": {"values": records(rows)}, "width": 600, "height": 400}
    chart["encoding"] = {**chart["encoding"], "tooltip": tooltip}
    scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
    (marks,) = [
        g["items"]
        for g in scene["items"][0]["items"]
        if g["role"] == "mark" and g["marktype"] == "rect"
    ]
    marks = sorted(marks, key=lambda mark: mark[channel])
    return [mark["description"].split(f"{field}: ", 1)[-1].split(";")[0] for mark in marks]


def drawn_bars(spec, rows, field="state"):
    """The bars drawn after capping, which keeps every row in place for linked selections."""
    capped, kept = drawn_chart(spec, rows)
    assert len(kept) == len(rows)
    assert nw.from_native(kept)[field].to_list() == nw.from_native(rows)[field].to_list()
    return rendered(capped, kept, field)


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
        ({"op": "count", "order": "descending"}, "mean", False),
        ({"field": "rate", "op": "distinct", "order": "descending"}, "mean", False),
        ([f"S{i:02d}" for i in (21, 0, 7, 99)], "mean", False),
        ({"field": "rate", "op": "q1", "order": "descending"}, "mean", False),
    ],
    ids=[
        "-y",
        "y",
        "horizontal",
        "encoding",
        "max-of-mean",
        "min-of-median",
        "count",
        "distinct",
        "listed",
        "quartile",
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


def test_an_unsorted_non_additive_chart_keeps_the_first_names(frame):
    rows = frame(
        {
            "state": [f"S{i:02d}" for i in range(22)][::-1],
            "rate": [float((-1) ** i * i) for i in range(22)],
        }
    )
    spec, kept = top_categories(mean_bar(), rows)
    assert kept is rows
    # Vega-Lite sorts a nominal axis by name unless told otherwise.
    assert drawn_bars(mean_bar(), rows) == [f"S{i:02d}" for i in range(20)]
    assert spec["title"] == {"text": "2 more not shown", "fontWeight": "normal"}
    (note,) = chart_notes(mean_bar(), rows)
    assert note.startswith(
        f"'state' has 22 values, so the chart draws the first {TOP_CATEGORIES} in its sort "
        "order and says '2 more not shown'"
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


def mark_count(spec, rows):
    chart = {**spec, "data": {"values": records(rows)}, "width": 600, "height": 400}
    scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
    (marks,) = [
        g["items"]
        for g in scene["items"][0]["items"]
        if g["role"] == "mark" and g["marktype"] == "rect"
    ]
    return len(marks)


def test_a_dotted_category_name_keeps_its_bars(frame):
    rows = frame({"a.b": [f"S{i:02d}" for i in range(22)], "rate": [float(i) for i in range(22)]})
    spec = bar(
        {"field": "a\\.b", "type": "nominal", "sort": "-y"},
        {"field": "rate", "aggregate": "mean", "type": "quantitative"},
    )
    capped, kept = drawn_chart(spec, rows)
    assert mark_count(capped, kept) == bars_drawn(spec, rows) == TOP_CATEGORIES


def test_infinite_and_nan_values_count_as_missing(frame):
    # Records send infinities and NaN as null, which a mean leaves out.
    rows = frame(
        {"state": [f"S{i:02d}" for i in range(22)], "rate": [*map(float, range(21)), math.inf]}
    )
    spec = mean_bar(sort="-y")
    assert drawn_bars(spec, rows) == [f"S{i:02d}" for i in range(20, 0, -1)]
    assert bars_drawn(spec, rows) == TOP_CATEGORIES
    assert drawn_chart(spec, rows)[0]["title"]["text"] == "1 more not shown"
    assert "says '1 more not shown'" in chart_notes(spec, rows)[0]

    rows = frame(
        {
            "state": [*(f"S{i:02d}" for i in range(22)), "S21"],
            "rate": [*map(float, range(22)), math.nan],
        }
    )
    assert drawn_bars(spec, rows) == [f"S{i:02d}" for i in range(21, 1, -1)]


def test_integers_a_float_cannot_hold_are_capped_too(frame):
    rows = frame(
        {"state": [f"S{i:02d}" for i in range(22)], "rate": [2**54 + i for i in range(22)]}
    )
    assert bars_drawn(mean_bar(sort="-y"), rows) == TOP_CATEGORIES
    assert drawn_bars(mean_bar(sort="-y"), rows) == rendered(mean_bar(sort="-y"), rows)[:20]
    view = VegaLite(data=rows, spec=mean_bar())
    assert view._error == "" and isinstance(view._rendered, pn.ui.Vega)


def test_counting_bars_never_converts_to_pandas(monkeypatch):
    def refuse(self):
        raise AssertionError("converted to pandas")

    monkeypatch.setattr(nw.DataFrame, "to_pandas", refuse)
    for aggregate in ("median", "max"):
        assert bars_drawn(mean_bar(aggregate), states(pa.table)) == TOP_CATEGORIES
        assert len(chart_notes(mean_bar(aggregate), states(pa.table))) == 1
        drawn_chart(mean_bar(aggregate), states(pa.table))


@pytest.mark.parametrize("aggregate", ["mean", "median"])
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
    assert view._error == "" and isinstance(view._rendered, pn.ui.Vega)


@pytest.mark.parametrize("aggregate", ["mean", "median"])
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
    assert view._error == "" and isinstance(view._rendered, pn.ui.Vega)


def ranked(**changes):
    """S00 to S21 with rising rates and scores, and a quality column of "yes"."""
    data = {
        "state": [f"S{i:02d}" for i in range(22)],
        "rate": [float(i) for i in range(22)],
        "score": [float(i) for i in range(22)],
        "quality": ["yes"] * 22,
    }
    for column, (index, value) in changes.items():
        data[column] = [value if i == index else v for i, v in enumerate(data[column])]
    return data


VEGA_CASES = {
    # Vega's valid op skips empty strings, as Narwhals' count does not.
    "valid-empty-string": (
        ranked(quality=(21, "")),
        mean_bar("mean", sort={"field": "quality", "op": "valid", "order": "ascending"}),
    ),
    "valid-infinity": (
        ranked(rate=(21, math.inf)),
        bar(
            {"field": "state", "type": "nominal"}
            | {"sort": {"field": "rate", "op": "valid", "order": "ascending"}},
            {"field": "score", "aggregate": "mean", "type": "quantitative"},
        ),
    ),
    "mean-descending": (ranked(), mean_bar("mean", sort="-y")),
    "sum-of-a-mean": (
        ranked(),
        mean_bar("mean", sort={"field": "rate", "op": "sum", "order": "descending"}),
    ),
    "nulls-and-empty-names": (
        ranked(state=(3, None)) | {"state": [None, "", *ranked()["state"][2:]]},
        mean_bar("mean", sort="y"),
    ),
    "names-with-null": (ranked(state=(21, None)), mean_bar("median", sort="descending")),
}


@pytest.mark.parametrize(("data", "spec"), VEGA_CASES.values(), ids=VEGA_CASES)
def test_the_cut_keeps_the_bars_vega_lite_draws_first(frame, data, spec):
    rows = frame(data)
    plain = rendered(spec, rows)
    assert len(plain) > TOP_CATEGORIES
    assert drawn_bars(spec, rows) == plain[:TOP_CATEGORIES]
    assert bars_drawn(spec, rows) == TOP_CATEGORIES
    capped, _ = drawn_chart(spec, rows)
    assert capped["title"]["text"] == f"{len(plain) - TOP_CATEGORIES} more not shown"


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
        layers = [
            g["items"]
            for g in scene["items"][0]["items"]
            if g["role"] == "mark" and g["marktype"] == "rect"
        ]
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
        # A peer filter may keep bars the cut left out, so the cut stops applying.
        background, _ = self.masked(view, mask, "filterMask")
        assert background == ["S00", "S05", "S21"]

    def scene(self, view, filters=None, filter_mask=None):
        def rows(columns):
            return [
                dict(zip(columns, values, strict=True))
                for values in zip(*columns.values(), strict=True)
            ]

        datasets = {
            "__flowdash_filters": rows(filters or {"unit": [0], "active": [False]}),
            "__flowdash_brushes": [{"unit": 0, "active": False}],
            "__flowdash_shapes": [{"unit": 0, "mask": None, "filterMask": filter_mask}],
        }
        chart = {**view._pane.object, "width": 600, "height": 400}
        if view._pane.filters is not None:
            chart["datasets"] = datasets
        scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
        layers = [
            g["items"]
            for g in scene["items"][0]["items"]
            if g["role"] == "mark" and g["marktype"] == "rect"
        ]
        return [
            sorted(m["description"].split("state: ", 1)[1].split(";")[0] for m in layer)
            for layer in layers
        ]

    def test_a_peer_can_filter_to_a_left_out_bar(self, view):
        view.filter_selections = True
        peer = Selection((Predicate("state", "in", ["S00"]),), source="map")
        view.__flowdash_apply_selections__([peer])
        assert self.scene(view, view._pane.filters)[0] == ["S00"]
        view.__flowdash_apply_selections__([])
        assert len(self.scene(view, view._pane.filters)[0]) == TOP_CATEGORIES

    def test_a_peer_filter_recuts_a_truncated_chart(self):
        rows = states(pd.DataFrame, 23)
        view = VegaLite(data=rows, spec=mean_bar(sort="-y"), row_limit=22, filter_selections=True)
        assert view._pane.filters is None
        (bars,) = self.scene(view)
        assert len(bars) == TOP_CATEGORIES and "S22" not in bars
        assert view._pane.object["title"]["text"] == "2 more not shown"
        peer = Selection((Predicate("state", "in", ["S22"]),), source="map")
        view.__flowdash_apply_selections__([peer])
        assert self.scene(view) == [["S22"]]
        assert "title" not in view._pane.object
        view.__flowdash_apply_selections__([])
        assert self.scene(view) == [bars]
        assert view._pane.object["title"]["text"] == "2 more not shown"

    @pytest.mark.parametrize(("row", "bar"), [(5, "S05"), (20, "S20")])
    def test_a_projected_filter_ranks_only_the_rows_it_keeps(self, row, bar):
        duckdb = pytest.importorskip("duckdb")
        names = [None, *(f"S{i:02d}" for i in range(1, 21)), "S21"]
        rows = pd.DataFrame(
            {
                "state": names,
                "rate": [100.0 - i for i in range(22)],
                "px": [float(i) for i in range(22)],
                "py": [0.0] * 22,
            }
        )
        view = VegaLite(data=duckdb.from_df(rows), spec=mean_bar(), filter_selections=True)
        assert set(view._last_frame.columns) == {"state", "rate"}
        box = fd.Box(row - 0.5, -1, row + 0.5, 1)
        peer = Selection((Predicate("px", "within", box, y="py"),), source="map")
        view.__flowdash_apply_selections__([peer])
        (tag,) = [s for s in view._pane.shapes if s.get("op") == "mask"]
        assert tag["filter"] and tag["values"] == [i == row for i in range(22)]
        layers = self.scene(view, view._pane.filters, tag["values"])
        assert layers[0] == [bar]


def peer_rows(names):
    """*names* S-states and a null, with rates rising from 0."""
    states = [*(f"S{i:02d}" for i in range(names)), None]
    return {"state": states, "rate": [float(i) for i in range(len(states))]}


PEER_SPECS = {
    "mean": mean_bar("mean", sort="-y"),
    "max-sort": mean_bar("median", sort={"field": "rate", "op": "max", "order": "descending"}),
    "color-tooltip": mean_bar("mean", sort="-y")
    | {
        "encoding": {
            **mean_bar("mean", sort="-y")["encoding"],
            "color": {"field": "state", "type": "nominal"},
            "tooltip": [
                {"field": "state", "type": "nominal"},
                {"field": "rate", "aggregate": "mean", "type": "quantitative"},
            ],
        }
    },
}


class TestPeerFilters:
    """A peer filter decides which bars there are before the chart ranks them."""

    scene = TestLinkedSelections.scene

    @pytest.mark.parametrize("names", [21, 20])
    @pytest.mark.parametrize("spec", PEER_SPECS.values(), ids=PEER_SPECS)
    @pytest.mark.parametrize("keep", [["S02"], ["S00", "S02"], ["S00", None]])
    @pytest.mark.parametrize("how", ["predicate", "mask"])
    def test_a_filtered_bar_is_drawn_as_without_the_cap(self, frame, names, spec, keep, how):
        data = peer_rows(names)
        view = VegaLite(data=frame(data), spec=spec, filter_selections=True)
        assert len(self.scene(view, view._pane.filters)[0]) == TOP_CATEGORIES
        mask = [state in keep for state in data["state"]]
        if how == "predicate":
            peer = Selection((Predicate("state", "in", keep),), source="map")
            view.__flowdash_apply_selections__([peer])
            drawn = self.scene(view, view._pane.filters)[0]
        else:
            drawn = self.scene(view, filter_mask=mask)[0]
        kept = {
            key: [v for v, m in zip(values, mask, strict=True) if m]
            for key, values in data.items()
        }
        assert drawn == sorted(rendered(spec, pd.DataFrame(kept)), key=str)


def descriptions(spec, rows):
    """The descriptions of the bars Vega-Lite draws for *spec* as it stands, tooltip included."""
    chart = {**spec, "data": {"values": records(rows)}, "width": 600, "height": 400}
    scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
    (marks,) = [g["items"] for g in scene["items"][0]["items"] if g["role"] == "mark"]
    return sorted(mark["description"] for mark in marks)


class TestLiveCaption:
    """A linked chart counts the bars it leaves out after its peer filters."""

    def captions(self, view, filters=None, filter_mask=None):
        datasets = {
            "__flowdash_filters": [
                dict(zip(filters, values, strict=True))
                for values in zip(*filters.values(), strict=True)
            ]
            if filters
            else [{"unit": 0, "active": False}],
            "__flowdash_brushes": [{"unit": 0, "active": False}],
            "__flowdash_shapes": [{"unit": 0, "mask": None, "filterMask": filter_mask}],
        }
        chart = {**view._pane.object, "datasets": datasets, "width": 600, "height": 400}
        scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
        groups = scene["items"][0]["items"]
        texts = [g["items"] for g in groups if g["role"] == "mark" and g["marktype"] == "text"]
        return [item["text"] for items in texts for item in items]

    @pytest.mark.parametrize("title", [None, "Rates", {"text": "Rates", "subtitle": "Per state"}])
    def test_the_static_caption_becomes_a_counted_one(self, title):
        spec = mean_bar(sort="-y") | ({"title": title} if title else {})
        view = VegaLite(data=states(pd.DataFrame), spec=spec)
        assert view._pane.object.get("title") == title
        assert self.captions(view) == ["2 more not shown"]

    @pytest.mark.parametrize("how", ["predicate", "mask"])
    @pytest.mark.parametrize(("keep", "caption"), [(1, []), (21, ["1 more not shown"]), (20, [])])
    def test_a_peer_filter_recounts_the_bars_left_out(self, how, keep, caption):
        rows = states(pd.DataFrame)
        view = VegaLite(data=rows, spec=mean_bar(sort="-y"), filter_selections=True)
        kept = [f"S{i:02d}" for i in range(keep)]
        if how == "predicate":
            peer = Selection((Predicate("state", "in", kept),), source="map")
            view.__flowdash_apply_selections__([peer])
            assert self.captions(view, view._pane.filters) == caption
            view.__flowdash_apply_selections__([])
            assert self.captions(view, view._pane.filters) == ["2 more not shown"]
        else:
            mask = [name in kept for name in rows["state"]]
            assert self.captions(view, filter_mask=mask) == caption
            assert self.captions(view) == ["2 more not shown"]


def yearly_states(frame):
    """22 states with a rate a year, so a cap would apply to any non-additive aggregate."""
    names = ["CA", "CA", "NY", *(f"S{i:02d}" for i in range(22))]
    return frame(
        {
            "state": names,
            "rate": [1.0, 4.0, 5.0, *(float(i) for i in range(22))],
            "year": [2000, 2001, 2001, *([2001] * 22)],
        }
    )


def with_encoding(spec, **channels):
    return {**spec, "encoding": {**spec["encoding"], **channels}}


def stdev_rows(frame):
    """Two rows a state; S20 and S21 repeat a rate, so only they have a defined deviation."""
    names = [f"S{i:02d}" for i in range(22) for _ in range(2)]
    rates = [float(i + 1 + (k and i < 20)) for i in range(22) for k in range(2)]
    return frame({"state": names, "rate": rates})


CONDITION = {"condition": {"test": "true", "field": "state", "type": "nominal"}, "value": "gray"}
UNAGGREGATED = bar(
    {"field": "state", "type": "nominal"}, {"field": "rate", "type": "quantitative"}
)

UNSUPPORTED = {
    "layer-mean": (states, {"layer": [mean_bar(sort="-y")]}),
    "layer-sum": (states, {"layer": [mean_bar("sum", sort="-y")]}),
    "layer-shared-encoding": (
        states,
        {"encoding": mean_bar(sort="-y")["encoding"], "layer": [{"mark": "bar"}]},
    ),
    "condition-color-unaggregated": (states, with_encoding(UNAGGREGATED, color=CONDITION)),
    "condition-color-mean": (states, with_encoding(mean_bar(sort="-y"), color=CONDITION)),
    "raw-measure-tooltip-stdev": (
        stdev_rows,
        with_encoding(mean_bar("stdev"), tooltip={"field": "rate", "type": "quantitative"}),
    ),
    "raw-measure-tooltip-variance": (
        stdev_rows,
        with_encoding(mean_bar("variance"), tooltip=[{"field": "rate", "type": "quantitative"}]),
    ),
    "detail": (
        states,
        with_encoding(mean_bar(), detail={"field": "rate", "type": "quantitative"}),
    ),
    "row-facet": (states, with_encoding(mean_bar(), row={"field": "state", "type": "nominal"})),
    "facet": (
        states,
        {"facet": {"field": "state", "type": "nominal"}, "spec": mean_bar()},
    ),
    "quantitative-color": (
        states,
        with_encoding(
            mean_bar(), color={"field": "rate", "aggregate": "mean", "type": "quantitative"}
        ),
    ),
    "transform": (states, mean_bar() | {"transform": [{"filter": "datum.rate > 1"}]}),
    "params": (
        states,
        mean_bar() | {"params": [{"name": "pick", "select": {"type": "point"}}]},
    ),
    "null-sort": (states, mean_bar(sort=None)),
    "sort-by-color": (states, mean_bar(sort="-color")),
    "sort-without-op": (states, mean_bar(sort={"field": "rate", "order": "descending"})),
    "sort-by-category": (states, mean_bar(sort={"field": "state", "op": "valid"})),
    "reversed-scale": (states, mean_bar(sort="-y", scale={"reverse": True})),
    "scale-domain": (states, mean_bar(scale={"domain": ["S00", "S01"]})),
    "quartile": (states, mean_bar("q1")),
    "line": (states, mean_bar() | {"mark": "line"}),
    "unknown-key": (states, mean_bar() | {"resolve": {"scale": {"x": "independent"}}}),
    "argmax": (yearly_states, mean_bar({"argmax": "year"})),
    "argmin": (yearly_states, mean_bar({"argmin": "year"})),
    "object-sort-op": (states, mean_bar(sort={"op": {"argmax": "rate"}, "field": "rate"})),
    # Vega bootstraps a confidence interval anew for the cap and for the axis.
    "ci0-sort": (states, mean_bar(sort={"op": "ci0", "field": "rate"})),
    "ci1-sort": (states, mean_bar(sort={"op": "ci1", "field": "rate", "order": "descending"})),
}


def uncapped(monkeypatch):
    """Switch the cap off, leaving every chart as main draws it."""
    monkeypatch.setattr(chart_design, "capped_bars", lambda spec, frame: None)


def outcome(spec, rows):
    """What drawing *spec* over *rows* gives, or the error it raises, comparably."""
    try:
        drawn, kept = drawn_chart(spec, rows)
        return (
            drawn,
            sorted(map(str, records(kept))),
            chart_notes(spec, rows),
            bars_drawn(spec, rows),
        )
    except Exception as error:
        return type(error), str(error)


# Folding a sum into ``OTHER`` warns on pandas and fails on PyArrow, on main too.
@pytest.mark.filterwarnings("ignore:Found complex group-by")
@pytest.mark.parametrize(("data", "spec"), UNSUPPORTED.values(), ids=UNSUPPORTED)
def test_an_unsupported_chart_is_drawn_as_without_the_cap(frame, monkeypatch, data, spec):
    rows = data(frame)
    assert chart_design.capped_bars(spec, nw.from_native(rows)) is None
    drawn = outcome(spec, rows)
    assert CAP_PREFIX not in str(drawn)
    uncapped(monkeypatch)
    assert drawn == outcome(spec, rows)


VIEW_CASES = {
    name: UNSUPPORTED[name]
    for name in (
        "layer-sum",
        "condition-color-unaggregated",
        "raw-measure-tooltip-stdev",
        "detail",
    )
}


@pytest.mark.filterwarnings("ignore:Found complex group-by")
@pytest.mark.parametrize("row_limit", [22, 10000])
@pytest.mark.parametrize(("data", "spec"), VIEW_CASES.values(), ids=VIEW_CASES)
def test_an_unsupported_view_renders_as_without_the_cap(monkeypatch, row_limit, data, spec):
    rows = data(pd.DataFrame)
    rows = pd.concat([rows, pd.DataFrame({"state": ["S22"], "rate": [23.0]})], ignore_index=True)
    peer = Selection((Predicate("state", "in", ["S20", "S21", "S22"]),), source="map")

    def objects():
        view = VegaLite(data=rows, spec=spec, row_limit=row_limit, filter_selections=True)
        assert view._error == ""
        seen = [copy.deepcopy(view._pane.object)]
        for selections in ([peer], []):
            view.__flowdash_apply_selections__(selections)
            seen.append(copy.deepcopy(view._pane.object))
        return seen

    capped = objects()
    uncapped(monkeypatch)
    assert capped == objects()


@pytest.mark.parametrize("op", ["argmax", "argmin"])
def test_an_object_aggregate_draws_its_bars(frame, op):
    rows = frame(
        {"state": ["CA", "CA", "NY"], "rate": [1.0, 4.0, 5.0], "year": [2000, 2001, 2001]}
    )
    spec = mean_bar({op: "year"})
    drawn, kept = drawn_chart(spec, rows)
    assert "transform" not in drawn and "title" not in drawn
    assert records(kept) == records(rows)
    assert chart_notes(spec, rows) == []
    assert bars_drawn(spec, rows) is None
    chart = {**drawn, "data": {"values": records(rows)}}
    scene = vl.vegalite_to_scenegraph(chart)["scenegraph"]
    (marks,) = [
        g["items"]
        for g in scene["items"][0]["items"]
        if g["role"] == "mark" and g["marktype"] == "rect"
    ]
    values = {"argmax": ["4", "5"], "argmin": ["1", "5"]}[op]
    assert [m["description"].rsplit(": ", 1)[-1] for m in marks] == values


@pytest.mark.parametrize("title", ["Rates", {"text": "Rates"}])
def test_a_user_transform_with_the_cap_field_name_renders_untouched(title):
    """A transform naming a field like the cap's is the user's, and draws no caption."""
    rows = pd.DataFrame({"state": ["CA", "NY", "TX"], "rate": [0.0, 1.0, 2.0]})
    user = [{"calculate": "datum.rate + 1", "as": f"{CAP_PREFIX}_hidden_total"}]
    spec = mean_bar(sort="-y") | {"transform": user, "title": title}
    view = VegaLite(data=rows, spec=spec, filter_selections=True)
    peer = Selection((Predicate("state", "in", ["CA", "NY"]),), source="map")
    for selections in ([], [peer], []):
        view.__flowdash_apply_selections__(selections)
        assert view._error == ""
        drawn = view._pane.object
        assert drawn["title"] == title
        assert user[0] in drawn["transform"]
        marks = [layer["mark"] for layer in drawn.get("layer", [drawn])]
        assert all(mark["type"] == "bar" for mark in marks)
        assert "more not shown" not in str(drawn)
