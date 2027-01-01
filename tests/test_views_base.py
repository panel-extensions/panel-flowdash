"""Data and diagnostics shared by spec views."""

import narwhals as nw
import pandas as pd
import polars as pl
import pyarrow as pa
import pytest

from panel_flowdash.config_check import CheckDiagnostic, CheckWarning
from panel_flowdash.queryable import ColumnMeta
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.views.base import (
    check_view_spec,
    frame_to_columns,
    frame_to_records,
    schema_to_columns,
)


def test_frame_to_records_formats_times_and_replaces_non_json_values():
    frame = nw.from_native(
        pd.DataFrame(
            {
                "when": pd.to_datetime(["2025-01-02T03:04:05.123456Z", None]),
                "value": [float("inf"), float("nan")],
                "count": [1, 0],
            }
        )
    )
    assert frame_to_records(frame) == [
        {"when": "2025-01-02T03:04:05.123+00:00", "value": None, "count": 1},
        {"when": None, "value": None, "count": 0},
    ]
    assert frame_to_records(frame.head(0)) == []


@pytest.mark.parametrize("convert", [lambda df: df, pl.from_pandas, pa.Table.from_pandas])
def test_column_sources_keep_iso_times_and_nullable_values(convert):
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(["2024-01-02T03:04:05.123456", "2024-01-03T03:04:05.123456"]),
            "label": pd.Series(["foo", None], dtype="string"),
            "value": pd.Series([1.5, None], dtype="Float64"),
            "count": pd.Series([2, None], dtype="Int64"),
            "active": pd.Series([True, None], dtype="boolean"),
        }
    )
    columns = frame_to_columns(nw.from_native(convert(frame)))
    assert list(columns["time"]) == ["2024-01-02T03:04:05.123", "2024-01-03T03:04:05.123"]
    for key, value in [("label", "foo"), ("value", 1.5), ("count", 2), ("active", True)]:
        assert list(columns[key]) == [value, None]


def test_schema_uses_keys_in_source_order_not_labels():
    schema = {"z": ColumnMeta("z", "str", label="Name"), "a": ColumnMeta("a", "int")}
    assert schema_to_columns(schema) == ["z", "a"]


def test_invalid_setting_is_reported_even_before_data_arrives():
    setting = SpecSetting("mark", widget="select", options=["line", "bar"])
    message = check_view_spec({"spec": {"mark": "pie"}}, {}, settings=[setting])
    assert 'mark is "pie"' in message


@pytest.mark.parametrize("requires_spec", [True, False])
def test_only_optional_specs_check_defaults_against_the_schema(requires_spec):
    inputs = {"data": pd.DataFrame({"b": [1], "a": [2]})}

    def check(spec, columns):
        assert spec == {} and columns == ["b", "a"]
        raise ValueError("Missing default field")

    result = check_view_spec({}, inputs, check=check, requires_spec=requires_spec)
    if requires_spec:
        assert result is None
    else:
        assert isinstance(result, CheckDiagnostic)
        assert result == "Missing default field" and result.field == "spec"


def test_spec_warnings_are_non_blocking():
    result = check_view_spec(
        {"spec": {"mark": "line"}},
        {"data": pd.DataFrame({"x": [1]})},
        warnings=lambda spec: [f"No order for {spec['mark']}"],
    )
    assert result == ["No order for line"]
    assert isinstance(result[0], CheckWarning)
