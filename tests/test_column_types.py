"""The type icons beside column names: reading a column's type from each backend's names."""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from panel_flowdash.queryable import ColumnMeta, NarwhalsQueryable
from panel_flowdash.ui.column_types import (
    COLUMN_TYPES,
    column_html,
    column_icon_html,
    column_label,
    column_type,
    icon_token,
    known_type,
    type_name,
)


@pytest.mark.parametrize(
    ("dtype", "expected"),
    [
        ("int64", "number"),
        ("Int64", "number"),
        ("uint8", "number"),
        ("float64", "number"),
        ("Float32", "number"),
        ("bool", "boolean"),
        ("boolean", "boolean"),
        ("string", "text"),
        ("object", "text"),
        ("category", "categorical"),
        ("datetime64[ns]", "datetime"),
        ("datetime64[ns, UTC]", "datetime"),
        ("timedelta64[ns]", "duration"),
        ("period[M]", "date"),
    ],
)
def test_pandas_dtypes(dtype, expected):
    assert column_type(pd.Series([], dtype=dtype).dtype) == expected


def test_pandas_series_of_objects_are_read_from_their_values():
    assert column_type(pd.Series(["a", None])) == "text"
    assert column_type(pd.Series([dt.date(2024, 1, 1)])) == "date"
    assert column_type(pd.Series([1.5, 2])) == "number"
    assert column_type(pd.Series([{"a": 1}])) == "unknown"
    assert column_type(pd.Series([1, 2])) == "number"


def test_numpy_dtypes():
    assert column_type(np.dtype("int32")) == "number"
    assert column_type(np.dtype("<U5")) == "text"
    assert column_type(np.dtype("datetime64[s]")) == "datetime"
    assert column_type(np.dtype("bool")) == "boolean"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Int64", "number"),
        ("UInt32", "number"),
        ("Float64", "number"),
        ("Decimal(precision=10, scale=2)", "number"),
        ("String", "text"),
        ("Utf8", "text"),
        ("Boolean", "boolean"),
        ("Categorical", "categorical"),
        ("Enum(categories=['a', 'b'])", "categorical"),
        ("Date", "date"),
        ("Datetime(time_unit='us', time_zone='UTC')", "datetime"),
        ("Duration(time_unit='us')", "duration"),
        ("Time", "time"),
        ("List(Int64)", "list"),
        ("Array(Int64, shape=(2,))", "list"),
        ("Struct({'a': Int64})", "struct"),
        ("Binary", "unknown"),
        ("Null", "unknown"),
    ],
)
def test_polars_and_narwhals_names(name, expected):
    assert column_type(name) == expected


def test_polars_and_narwhals_dtypes():
    pl = pytest.importorskip("polars")
    nw = pytest.importorskip("narwhals")
    assert column_type(pl.Int32) == "number"
    assert column_type(pl.Datetime("us")) == "datetime"
    assert column_type(pl.List(pl.String)) == "list"
    assert column_type(nw.String()) == "text"
    assert column_type(nw.Date()) == "date"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("BIGINT", "number"),
        ("HUGEINT", "number"),
        ("DOUBLE", "number"),
        ("DECIMAL(18,3)", "number"),
        ("VARCHAR", "text"),
        ("UUID", "text"),
        ("BOOLEAN", "boolean"),
        ("DATE", "date"),
        ("TIMESTAMP", "datetime"),
        ("TIMESTAMP WITH TIME ZONE", "datetime"),
        ("TIMESTAMP_NS", "datetime"),
        ("TIME", "time"),
        ("INTERVAL", "duration"),
        ("INTEGER[]", "list"),
        ("STRUCT(x INTEGER)", "struct"),
        ("MAP(VARCHAR, INTEGER)", "struct"),
        ("ENUM('a', 'b')", "categorical"),
        ("GEOMETRY", "geometry"),
        ("BLOB", "unknown"),
    ],
)
def test_duckdb_names(name, expected):
    assert column_type(name) == expected


def test_duckdb_schema_of_a_query():
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    rel = con.execute(
        "SELECT 1::BIGINT a, 'x' b, DATE '2020-01-01' c, TIMESTAMP '2020-01-01' d, [1] e"
    )
    types = [column_type(str(d[1])) for d in rel.description]
    assert types == ["number", "text", "date", "datetime", "list"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("INTEGER", "number"),
        ("REAL", "number"),
        ("NUMERIC", "number"),
        ("TEXT", "text"),
        ("VARCHAR(255)", "text"),
        ("NVARCHAR(10)", "text"),
        ("DATETIME", "datetime"),
        ("BLOB", "unknown"),
        ("", "unknown"),
    ],
)
def test_sqlite_names(name, expected):
    assert column_type(name) == expected


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "integer", "inclusiveMinimum": 0}, "number"),
        ({"type": "number"}, "number"),
        ({"type": "string"}, "text"),
        ({"type": "string", "enum": ["a", "b"]}, "categorical"),
        ({"type": "string", "format": "datetime"}, "datetime"),
        ({"type": "string", "format": "date-time"}, "datetime"),
        ({"type": "string", "format": "date"}, "date"),
        ({"type": "boolean"}, "boolean"),
        ({"type": ["null", "integer"]}, "number"),
        ({"type": "array"}, "list"),
        ({"type": "object"}, "struct"),
        ({}, "unknown"),
    ],
)
def test_lumen_json_schema(schema, expected):
    assert column_type(schema) == expected


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("integer", "number"),
        ("number", "number"),
        ("boolean", "boolean"),
        ("datetime", "datetime"),
        ("date", "date"),
        ("categorical", "categorical"),
        ("string", "text"),
        ("other", "unknown"),
    ],
)
def test_queryable_column_kinds(kind, expected):
    assert column_type(kind) == expected
    assert column_type(ColumnMeta(name="c", dtype="?", kind=kind)) == expected


def test_an_object_column_without_values_is_unknown():
    nw = pytest.importorskip("narwhals")
    assert column_type("Object") == "unknown"
    assert column_type(nw.Object()) == "unknown"
    assert column_type(ColumnMeta(name="c", dtype="Object", kind="other")) == "unknown"


def test_an_object_array_of_dates_is_read_from_its_values():
    assert column_type(np.array([dt.date(2024, 1, 1)], dtype=object)) == "date"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("uint256", "number"),
        ("float128", "number"),
        ("varchar2", "text"),
        ("longtext", "text"),
        ("string_view", "text"),
        ("timestamp_tz", "datetime"),
    ],
)
def test_sized_spellings(name, expected):
    assert column_type(name) == expected


@pytest.mark.parametrize("word", ["internal", "endpoint", "hint", "context", "stringify"])
def test_words_that_only_look_like_types_are_not_types(word):
    assert known_type(word) is None


def test_a_column_meta_of_kind_other_is_read_from_its_dtype():
    assert column_type(ColumnMeta(name="c", dtype="Duration(time_unit='us')", kind="other")) == (
        "duration"
    )


def test_a_queryable_schema():
    frame = pd.DataFrame(
        {
            "n": [1],
            "s": ["a"],
            "c": pd.Categorical(["a"]),
            "t": pd.to_datetime(["2024-01-01"]),
            "b": [True],
        }
    )
    schema = NarwhalsQueryable(frame).schema()
    assert {name: column_type(meta) for name, meta in schema.items()} == {
        "n": "number",
        "s": "text",
        "c": "categorical",
        "t": "datetime",
        "b": "boolean",
    }


def test_python_types():
    assert column_type(int) == "number"
    assert column_type(bool) == "boolean"
    assert column_type(str) == "text"
    assert column_type(dt.datetime) == "datetime"
    assert column_type(dt.date) == "date"


def test_what_does_not_name_a_type_is_unknown():
    assert column_type(None) == "unknown"
    assert column_type("table") == "unknown"
    assert known_type("table") is None
    assert known_type("other") == "unknown"
    assert known_type("integer") == "number"


def test_every_type_has_an_icon_and_a_name():
    for kind, (icon, name) in COLUMN_TYPES.items():
        assert icon and name
        assert type_name(kind) == name
        assert icon_token(kind) == f":material/{icon}@color=fdmuted:"


def test_labels_put_the_icon_before_the_name():
    assert column_label("year", "int64") == ":material/numbers@color=fdmuted: year"


def test_a_column_of_unknown_type_gets_no_icon():
    assert column_label("when", None) == "when"
    assert column_label("blob", "BLOB") == "blob"
    assert column_icon_html(None) == ""
    assert column_html("<b>", "object") == "&lt;b&gt;"


def test_html_names_the_type_and_escapes_the_column():
    icon = column_icon_html("DATE")
    assert 'aria-label="Date"' in icon and 'title="Date"' in icon
    assert ">calendar_today<" in icon
    assert column_html("<b>", "VARCHAR").endswith("&lt;b&gt;")


def test_a_type_name_reads_as_itself():
    for kind in COLUMN_TYPES:
        assert column_type(kind) == kind


def test_the_helpers_are_public():
    import panel_flowdash.ui as ui

    assert ui.column_label is column_label
    assert ui.column_icon_html is column_icon_html
    assert "COLUMN_ICON_CSS" in ui.__all__
