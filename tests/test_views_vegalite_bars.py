"""How many bars a single-category bar chart draws, for measures that add up and those that don't."""

from __future__ import annotations

import narwhals as nw
import pandas as pd
import polars as pl
import pytest

from panel_flowdash import TOP_CATEGORIES, bars_drawn, chart_notes, drawn_chart
from panel_flowdash.views.chart_design import OTHER, top_categories

BACKENDS = {"pandas": pd.DataFrame, "polars": pl.DataFrame}


@pytest.fixture(params=list(BACKENDS))
def frame(request):
    return BACKENDS[request.param]


def states(frame):
    return frame(
        {"state": [f"S{i:02d}" for i in range(22)], "rate": [float(i) for i in range(22)]}
    )


def effects(frame):
    return frame(
        {
            "gene": [f"G{i:02d}" for i in range(25) for _ in range(2)],
            "effect": [-float(i) - offset for i in range(25) for offset in (0.0, 0.5)],
        }
    )


def bar(x, y, **extra):
    return {"mark": "bar", "encoding": {"x": x, "y": y}, **extra}


def column(rows, name):
    return set(nw.from_native(rows, eager_only=True)[name].to_list())


def mean_bar(**category):
    return bar(
        {"field": "state", "type": "nominal", **category},
        {"field": "rate", "aggregate": "mean", "type": "quantitative"},
    )


@pytest.mark.parametrize("aggregate", ["mean", "median", "min", "max"])
def test_bars_that_do_not_add_up_keep_the_first_and_say_how_many_are_left_out(frame, aggregate):
    rows = effects(frame)
    spec = bar(
        {"field": "gene", "type": "nominal", "sort": "y"},
        {"field": "effect", "type": "quantitative", "aggregate": aggregate},
        title="Gene effect",
    )
    drawn_spec, drawn_rows = drawn_chart(spec, rows)
    assert isinstance(drawn_rows, type(rows))
    assert column(drawn_rows, "gene") == {f"G{i:02d}" for i in range(5, 25)}
    assert len(drawn_rows) == 2 * TOP_CATEGORIES
    assert drawn_spec["title"] == {"text": "Gene effect", "subtitle": "5 more not shown"}
    assert drawn_spec["encoding"]["x"]["sort"] == "y"
    assert bars_drawn(spec, rows) == TOP_CATEGORIES
    assert spec["title"] == "Gene effect"


@pytest.mark.parametrize("aggregate", ["average", "stdev", "variance", "valid", "distinct"])
def test_every_non_additive_aggregate_is_capped(frame, aggregate):
    spec = mean_bar()
    spec["encoding"]["y"]["aggregate"] = aggregate
    assert bars_drawn(spec, states(frame)) == TOP_CATEGORIES
    (note,) = chart_notes(spec, states(frame))
    assert "2 more not shown" in note


def test_a_non_additive_chart_keeps_the_bars_its_sort_puts_first(frame):
    rows = states(frame)
    _, kept = top_categories(mean_bar(sort="-y"), rows)
    assert column(kept, "state") == {f"S{i:02d}" for i in range(2, 22)}
    _, kept = top_categories(mean_bar(sort="y"), rows)
    assert column(kept, "state") == {f"S{i:02d}" for i in range(20)}
    listed = [f"S{i:02d}" for i in range(22)][::-1]
    _, kept = top_categories(mean_bar(sort=listed), rows)
    assert column(kept, "state") == set(listed[:TOP_CATEGORIES])
    (note,) = chart_notes(mean_bar(sort=listed), rows)
    assert f"draws the first {TOP_CATEGORIES} in its sort order" in note


def test_an_unsorted_non_additive_chart_keeps_the_bars_furthest_from_zero(frame):
    rows = frame(
        {
            "state": [f"S{i:02d}" for i in range(22)],
            "rate": [float((-1) ** i * i) for i in range(22)],
        }
    )
    spec, kept = top_categories(mean_bar(), rows)
    assert column(kept, "state") == {f"S{i:02d}" for i in range(2, 22)}
    assert spec["title"] == {"text": "2 more not shown", "fontWeight": "normal"}
    (note,) = chart_notes(mean_bar(), rows)
    assert note.startswith(
        f"'state' has 22 values, so the chart draws the {TOP_CATEGORIES} furthest from zero "
        "and says '2 more not shown'"
    )
    assert OTHER in note and "dot plot" in note


def test_null_categories_are_kept_with_the_first_bars(frame):
    rows = frame(
        {"state": [*(f"S{i:02d}" for i in range(22)), None], "rate": [*map(float, range(22)), 1.0]}
    )
    _, kept = top_categories(mean_bar(sort="-y"), rows)
    kept = nw.from_native(kept, eager_only=True)["state"]
    assert kept.null_count() == 1
    assert set(kept.drop_nulls().to_list()) == {f"S{i:02d}" for i in range(2, 22)}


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
    rows = states(frame).head(TOP_CATEGORIES)
    spec = mean_bar()
    assert top_categories(spec, rows) == (spec, rows)
    assert chart_notes(spec, rows) == []


def test_a_sum_still_folds_the_rest_into_other(frame):
    spec = bar(
        {"field": "state", "type": "nominal", "sort": "-y"},
        {"field": "rate", "type": "quantitative"},
    )
    _, folded = top_categories(spec, states(frame))
    assert OTHER in column(folded, "state") and len(folded) == TOP_CATEGORIES
    assert bars_drawn(spec, states(frame)) == TOP_CATEGORIES
    (note,) = chart_notes(spec, states(frame))
    assert f"'{OTHER}' bar summing the other 3" in note


@pytest.mark.parametrize(
    "spec",
    [
        mean_bar()
        | {
            "encoding": {
                **mean_bar()["encoding"],
                "y": {"field": "rate", "aggregate": "q1", "type": "quantitative"},
            }
        },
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
    spec = mean_bar()
    spec["encoding"]["y"]["aggregate"] = "q1"
    (note,) = chart_notes(spec, states(frame))
    assert "more bars than can be read" in note
