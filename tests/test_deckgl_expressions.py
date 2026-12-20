"""``check_deckgl`` accepts only column-reading ``@@=`` expressions and none in ``views``."""

import pytest

from panel_flowdash import check_deckgl
from panel_flowdash.views.deckgl import expression_names

COLUMNS = ["lon", "lat", "capacity", "name", "kind", "a", "b"]


def _spec(expression: str, layer: str = "ScatterplotLayer", **extra) -> dict:
    return {
        "layers": [
            {"@@type": layer, "getPosition": "@@=[lon, lat]", "getRadius": f"@@={expression}"}
        ],
        **extra,
    }


@pytest.mark.parametrize(
    "expression",
    [
        "capacity",
        "capacity * 10",
        "-capacity + 1.5e2",
        "(capacity + 1) / 2 % 3",
        "this.capacity",
        "this['capacity']",
        "capacity > 10 && kind == 'wind' || !a",
        "capacity >= 0.25 ? [38, 129, 184] : capacity < .4 ? [246, 157, 48] : [208, 55, 74]",
        'kind === "solar" ? 1 : null',
        "[a, b, 200]",
        "[]",
        "a.b",
        "capacity[0]",
        "-",
    ],
)
def test_column_expressions_are_allowed(expression):
    assert check_deckgl(_spec(expression), COLUMNS)


@pytest.mark.parametrize(
    "expression",
    [
        "properties.capacity",
        "properties['capacity'] * 2",
        "this.properties.capacity",
        "geometry.coordinates[0]",
        "geometry.coordinates[0][1]",
        "this.properties['capacity']",
    ],
)
def test_geojson_expressions_are_allowed(expression):
    spec = {"layers": [{"@@type": "GeoJsonLayer", "getFillColor": f"@@={expression}"}]}
    assert check_deckgl(spec, COLUMNS)


@pytest.mark.parametrize(
    "expression",
    [
        "`${name}`",
        "name?.(1)",
        "name/**/(1)",
        "name // comment",
        "name /* x */ + 1",
        "name\n(1)",
        "'abc'[a + b]",
        "[name][0]",
        "name[a]",
        "name['constr' + 'uctor']",
        "this[a]",
        "properties[a + b]",
        "(name)[0]",
        "a = 1",
        "a; b",
        "{a: 1}",
        "x => x",
        "new Date",
        "typeof a",
        "a in b",
        "a ?? b",
        "a | b",
        "'\\x3a'",
        "this",
        "a.",
        "a ? b",
        "",
        "++capacity",
        "--capacity",
        "capacity++",
        "a+++b",
        "a---b",
        "geometry.coordinates[0]['x']",
        "geometry.coordinates[0].x",
        "name.x['y']",
    ],
)
def test_other_javascript_is_rejected(expression):
    with pytest.raises(ValueError, match=r"does not allow|calls a function"):
        check_deckgl(_spec(expression), COLUMNS)


@pytest.mark.parametrize(
    "expression, message",
    [
        ("Math.abs(capacity)", "calls a function"),
        ("(capacity)(1)", "calls a function"),
        ("'x'(1)", "calls a function"),
        ("[a](1)", "calls a function"),
        ("a ? b : c(1)", "calls a function"),
        ("name.constructor", "constructor"),
        ("this['__proto__']", "__proto__"),
        ("a.__defineGetter__", "__defineGetter__"),
        ("window", "window"),
        ("globalThis.x", "globalThis"),
        ("'http://x'", "URLs"),
        ("this['a:b']", "URLs"),
    ],
)
def test_calls_internals_globals_and_urls_are_rejected(expression, message):
    with pytest.raises(ValueError, match=message):
        check_deckgl(_spec(expression), COLUMNS)


def test_spaced_signs_are_still_allowed():
    assert check_deckgl(_spec("a - -b + +capacity"), COLUMNS)


@pytest.mark.parametrize(
    "expression",
    [
        "!" * 2000 + "a",
        "-" * 2000 + "a",
        "(" * 1000 + "a" + ")" * 1000,
        "[" * 1000 + "a" + "]" * 1000,
        "a ? " * 1000 + "b" + " : a" * 1000,
        "a + " * 2000 + "b",
    ],
)
def test_deeply_nested_or_long_expressions_are_rejected(expression):
    with pytest.raises(ValueError, match="does not allow"):
        check_deckgl(_spec(expression), COLUMNS)


def test_unknown_columns_are_still_reported():
    with pytest.raises(ValueError, match="does not have"):
        check_deckgl(_spec("bogus * 2"), COLUMNS)


def test_views_take_no_expressions():
    view = {"@@type": "MapView", "controller": True}
    assert check_deckgl(_spec("capacity", views=[view]), COLUMNS)
    for bad in (
        {**view, "x": "@@=capacity"},
        {**view, "x": ["@@=1"]},
        {**view, "y": {"z": "@@=a"}},
    ):
        with pytest.raises(ValueError, match="not @@= expressions"):
            check_deckgl(_spec("capacity", views=[bad]), COLUMNS)


def test_expression_names():
    assert expression_names("this['a'] + b.c * 2") == ({"a", "b"}, set())
    assert expression_names("properties.a + properties['b'] + nope", feature=True) == (
        {"a", "b"},
        {"nope"},
    )
    assert expression_names("geometry.coordinates", feature=True) == (set(), set())
    assert expression_names("Math.abs(a)") == (set(), set())
    assert expression_names("Math.PI * a") == ({"a"}, {"Math"})
