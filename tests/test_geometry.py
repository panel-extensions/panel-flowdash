"""Selection shapes must select the same rows in memory and in a query."""

import sqlite3
from contextlib import closing

import narwhals as nw
import pandas as pd
import pytest

from panel_flowdash.geometry import (
    Box,
    Circle,
    Polygon,
    shape_from_dict,
    simplify_lasso,
    within_expr,
    within_mask,
    within_sql,
)


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        (Box(2, 2, 0, 0), [0, 1, 2, 3]),
        (Circle(1, 1, 1), [0, 1, 2]),
        (Polygon(((0, 0), (2, 0), (2, 2), (0, 2))), [0]),
        (Polygon((((0, 0), (3, 0), (0, 3)), ((3, 0), (6, 0), (6, 3)))), [0, 4]),
    ],
)
def test_boundaries_and_disjoint_rings(shape, expected):
    """Boxes and circles include their boundaries, polygon edges and vertices are outside."""
    assert shape_from_dict(shape.to_dict()) == shape
    points = pd.DataFrame({"x": [1, 0, 1, 2, 5, 9], "y": [1, 1, 0, 2, 1, 9]})
    points["id"] = points.index
    assert points.index[within_mask(shape, points.x, points.y)].tolist() == expected
    mask = within_expr(shape, nw.col("x"), nw.col("y"))
    assert nw.from_native(points).filter(mask)["id"].to_list() == expected
    with closing(sqlite3.connect(":memory:")) as db:
        points.to_sql("points", db, index=False)
        for flag in (False, True):
            predicate = within_sql(shape, "x", "y", flag=flag)
            rows = db.execute(f"SELECT id FROM points WHERE {predicate} ORDER BY id")
            assert [i for (i,) in rows] == expected


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"type": "Circle", "coordinates": [0, 0]}, "Malformed"),
        ({"type": "Circle", "coordinates": [0, 0], "radius": -1}, "negative"),
        ({"type": "Box", "coordinates": [[0, 0], [1, float("nan")]]}, "finite"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [0, 0]]]}, "distinct"),
    ],
)
def test_invalid_stored_shapes(data, message):
    with pytest.raises(ValueError, match=message):
        shape_from_dict(data)


def test_lasso_simplifies_in_pixels_on_reversed_axes():
    path = [(0, 0), (500, 0.1), (1000, 0), (1000, 10), (0, 10)]
    polygon = simplify_lasso(path, (1000, 0), (0, 10), width=100, height=50)
    assert polygon.rings == (((0, 0), (1000, 0), (1000, 10), (0, 10), (0, 0)),)
    assert simplify_lasso(path, (0, 1000), (0, 100_000), width=100, height=50) is None


def test_crossing_lasso_selects_both_lobes_but_not_the_crossing():
    polygon = simplify_lasso([(0, 0), (4, 4), (0, 4), (4, 0)])
    assert len(polygon.rings) == 2
    assert within_mask(polygon, [2, 2, 2], [1, 2, 3]).tolist() == [True, False, True]
