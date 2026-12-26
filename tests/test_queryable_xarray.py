"""Tests for XarrayQueryable and its registration in panel_flowdash.queryable."""

from __future__ import annotations

import builtins
import datetime as dt
import subprocess
import sys

import narwhals as nw
import numpy as np
import pandas as pd
import pytest

from panel_flowdash.queryable import (
    Polygon,
    Predicate,
    Queryable,
    UnappliedFilter,
    XarrayQueryable,
    as_queryable,
    is_queryable,
    queryable_dataset,
    queryable_span,
    try_as_queryable,
)

xr = pytest.importorskip("xarray")

try:
    import dask.array as da

    HAS_DASK = True
except ImportError:
    HAS_DASK = False


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------


def _make_dataset() -> xr.Dataset:
    """Synthetic (time=3, lat=3, lon=4) grid with two vars and non-index coords."""
    times = np.array(["2024-01-01", "2024-01-02", "2024-01-03"], dtype="datetime64[ns]")
    lats = np.array([10.0, 20.0, 30.0])
    lons = np.array([0.0, 10.0, 20.0, 30.0])
    temp = np.arange(3 * 3 * 4, dtype=float).reshape(3, 3, 4) + 270.0
    precip = (np.arange(3 * 3 * 4, dtype=np.int64).reshape(3, 3, 4)) % 5
    band = np.array(["south", "mid", "north"])
    # Non-rectangular 2D coordinate: 'A' is an L-shape inside lat=[10, 20], lon=[0, 10]
    zone = np.array(
        [
            ["A", "A", "B", "B"],
            ["A", "B", "B", "B"],
            ["C", "C", "C", "C"],
        ]
    )
    return xr.Dataset(
        {
            "temp": (
                ("time", "lat", "lon"),
                temp,
                {"units": "K", "long_name": "Air Temperature"},
            ),
            "precip": (
                ("time", "lat", "lon"),
                precip,
                {"units": "mm", "long_name": "Precipitation"},
            ),
        },
        coords={
            "time": ("time", times, {"long_name": "Timestamp"}),
            "lat": ("lat", lats, {"units": "degrees_north", "long_name": "Latitude"}),
            "lon": ("lon", lons, {"units": "degrees_east", "long_name": "Longitude"}),
            "band": ("lat", band, {"long_name": "Latitude Band"}),
            "zone": (("lat", "lon"), zone, {"long_name": "Climate Zone"}),
            "crs": ("EPSG:4326"),
        },
    )


class _CountingBackendArray(xr.backends.BackendArray):
    """Lazy xarray backend array that records every read and its accessed shape."""

    def __init__(self, arr: np.ndarray):
        self._arr = arr
        self.shape = arr.shape
        self.dtype = arr.dtype
        self.reads: list[tuple[int, ...]] = []

    def __getitem__(self, key):
        from xarray.core import indexing

        return indexing.explicit_indexing_adapter(
            key, self.shape, indexing.IndexingSupport.BASIC, self._raw_getitem
        )

    def _raw_getitem(self, key):
        result = self._arr[key]
        self.reads.append(np.shape(result))
        return result


def _make_lazy_backend_dataset() -> tuple[
    xr.Dataset, _CountingBackendArray, _CountingBackendArray
]:
    """Build a Dataset backed by lazy BackendArrays (no dask required) to detect reads."""
    from xarray.core import indexing

    base = _make_dataset()
    temp_arr = _CountingBackendArray(np.asarray(base["temp"].values))
    precip_arr = _CountingBackendArray(np.asarray(base["precip"].values))
    ds = xr.Dataset(
        {
            "temp": xr.Variable(
                ("time", "lat", "lon"),
                indexing.LazilyIndexedArray(temp_arr),
                attrs=dict(base["temp"].attrs),
            ),
            "precip": xr.Variable(
                ("time", "lat", "lon"),
                indexing.LazilyIndexedArray(precip_arr),
                attrs=dict(base["precip"].attrs),
            ),
        },
        coords=base.coords,
    )
    return ds, temp_arr, precip_arr


# ---------------------------------------------------------------------------
# Optional import & adapter registration
# ---------------------------------------------------------------------------


def test_importing_queryable_does_not_import_xarray():
    code = (
        "import sys; "
        "import panel_flowdash.queryable as q; "
        "assert 'xarray' not in sys.modules; "
        "assert q.try_as_queryable({'a': 1}) is None; "
        "assert 'xarray' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_xarray_queryable_raises_import_error_when_xarray_missing(monkeypatch):
    real_import = builtins.__import__

    def _block_xarray(name, *args, **kwargs):
        if name == "xarray" or name.startswith("xarray."):
            raise ImportError("No module named 'xarray'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_xarray)
    with pytest.raises(ImportError, match="xarray is required"):
        XarrayQueryable(object())  # type: ignore[arg-type]


def test_registration_in_as_queryable_and_protocol_conformance():
    ds = _make_dataset()
    da_obj = ds["temp"]

    q_ds = as_queryable(ds)
    q_da = as_queryable(da_obj)

    assert isinstance(q_ds, XarrayQueryable)
    assert isinstance(q_ds, Queryable)
    assert isinstance(q_da, XarrayQueryable)
    assert isinstance(q_da, Queryable)
    assert is_queryable(ds)
    assert is_queryable(da_obj)
    assert try_as_queryable(ds) is not None
    assert as_queryable(q_ds) is q_ds
    assert isinstance(queryable_dataset(q_ds), xr.Dataset)

    with pytest.raises(TypeError, match="Dataset or DataArray"):
        XarrayQueryable({"not": "xarray"})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Schema, distinct_values, and column_span
# ---------------------------------------------------------------------------


def test_schema_lists_dims_coords_vars_with_attrs():
    ds = _make_dataset()
    q = XarrayQueryable(ds)
    schema = q.schema()

    assert list(schema) == ["time", "lat", "lon", "band", "zone", "crs", "temp", "precip"]

    assert schema["time"].role == "dimension"
    assert schema["time"].kind == "datetime"
    assert schema["time"].label == "Timestamp"

    assert schema["lat"].role == "dimension"
    assert schema["lat"].kind == "number"
    assert schema["lat"].units == "degrees_north"
    assert schema["lat"].label == "Latitude"

    assert schema["band"].role == "coordinate"
    assert schema["band"].kind == "string"
    assert schema["band"].label == "Latitude Band"

    assert schema["zone"].role == "coordinate"
    assert schema["zone"].kind == "string"

    assert schema["temp"].role == "variable"
    assert schema["temp"].kind == "number"
    assert schema["temp"].units == "K"
    assert schema["temp"].label == "Air Temperature"
    assert schema["temp"].attrs == {"units": "K", "long_name": "Air Temperature"}

    assert schema["precip"].role == "variable"
    assert schema["precip"].kind == "integer"
    assert schema["precip"].nullable is False

    # Mutating returned schema dict does not corrupt cache, and attrs are immutable.
    schema.pop("temp")
    assert "temp" in q.schema()
    with pytest.raises(TypeError):
        q.schema()["temp"].attrs["units"] = "C"  # type: ignore[index]


def test_distinct_values_and_column_span():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    assert q.distinct_values("lat") == [10.0, 20.0, 30.0]
    assert q.distinct_values("lat", limit=2) == [10.0, 20.0]
    assert q.distinct_values("lat", limit=0) == []
    assert q.distinct_values("time") == [
        dt.datetime(2024, 1, 1),
        dt.datetime(2024, 1, 2),
        dt.datetime(2024, 1, 3),
    ]
    assert q.distinct_values("band") == ["mid", "north", "south"]
    assert q.distinct_values("zone") == ["A", "B", "C"]
    assert q.distinct_values("precip") == [0, 1, 2, 3, 4]

    with pytest.raises(KeyError, match="missing"):
        q.distinct_values("missing")

    assert queryable_span(q, "lat") == (10.0, 30.0)
    assert queryable_span(q, "time") == (dt.datetime(2024, 1, 1), dt.datetime(2024, 1, 3))
    assert queryable_span(q, "band") is None
    assert queryable_span(q, "precip") == (0, 4)


@pytest.mark.parametrize("curvilinear", [False, True])
def test_within_masks_cell_centres_only_inside_bbox(curvilinear):
    values = np.arange(10000).reshape(100, 100)
    axis = np.arange(100)
    ds = xr.Dataset({"z": (("j", "i"), values)}, coords={"i": axis, "j": axis[::-1]})
    x, y = "i", "j"
    if curvilinear:
        ds = ds.assign_coords(
            lon=(("j", "i"), np.tile(axis, (100, 1))),
            lat=(("j", "i"), np.tile(axis[::-1, None], (1, 100))),
        )
        x, y = "lon", "lat"
    p = Predicate(x, "within", Polygon([(0, 0), (4, 0), (0, 4)]), y=y)
    q, skipped = XarrayQueryable(ds, max_where_cells=25).apply_filters([p])
    assert skipped == []
    result = q.to_dataset()
    assert result.sizes == {"j": 2, "i": 2}
    assert np.isnan(result.z.sel(i=2, j=2))
    assert sorted(q.to_frame()["z"].to_list()) == [9701, 9801, 9802]
    assert ds.z.size == 10000


def test_within_bare_dimensions_keep_original_positions_after_bbox_crop():
    ds = xr.Dataset({"z": (("j", "i"), np.arange(100).reshape(10, 10))})
    polygon = Polygon([(4, 4), (7, 4), (4, 7)])
    q, skipped = XarrayQueryable(ds).apply_filters([Predicate("i", "within", polygon, y="j")])
    assert not skipped
    assert q.to_dataset().z.values.tolist() == [[55]]
    q, skipped = q.apply_filters([Predicate("i", "eq", 5)])
    assert not skipped
    assert q.to_frame()["j"].to_list() == [5]


def test_within_checks_broadcast_size_before_allocating_mask(monkeypatch):
    def unexpected_mask(*args):
        pytest.fail("over-budget grid reached within_mask")

    monkeypatch.setattr("panel_flowdash.queryable_xarray.within_mask", unexpected_mask)
    ds = xr.Dataset({"z": (("j", "i"), np.zeros((10, 10)))})
    q = XarrayQueryable(ds, max_where_cells=25)
    predicate = Predicate("i", "within", Polygon([(0, 0), (9, 0), (0, 9)]), y="j")
    filtered, skipped = q.apply_filters([predicate])
    assert filtered is q
    assert "limit" in skipped[0].reason


@pytest.mark.parametrize("chained", [True, False])
@pytest.mark.parametrize(
    "first", [Predicate("y", "in", [1, 2]), Predicate("v", "ge", 20), Predicate("aux", "ge", 2)]
)
def test_bare_dimension_keeps_original_labels(chained, first):
    q = XarrayQueryable(xr.Dataset({"v": ("y", [10, 20, 30])}, coords={"aux": ("y", [1, 2, 3])}))
    predicates = [first, Predicate("y", "eq", 1)]
    if chained:
        q, unapplied = q.apply_filters([predicates.pop(0)])
        assert not unapplied
    filtered, unapplied = q.apply_filters(predicates)
    assert not unapplied
    frame = filtered.to_frame()
    assert frame["v"].to_list() == [20]
    assert frame["y"].to_list() == [1]


def test_where_limit_includes_broadcast_dimensions():
    ds = xr.Dataset({"mask": (("x", "y"), np.eye(10)), "v": ("t", np.arange(100))})
    q = XarrayQueryable(ds, max_where_cells=100)
    filtered, unapplied = q.apply_filters([Predicate("mask", "eq", 1)])
    assert filtered is q
    assert "limit" in unapplied[0].reason


def test_bare_dimension_without_coordinate():
    ds = xr.Dataset({"v": (("x", "y"), np.arange(6).reshape(2, 3))})
    q = as_queryable(ds)
    schema = q.schema()

    assert schema["x"].role == "dimension"
    assert schema["x"].kind == "integer"
    assert q.distinct_values("y") == [0, 1, 2]
    assert queryable_span(q, "y") == (0, 2)

    filtered, unapplied = q.apply_filters([Predicate("y", "range", (1, 2))])
    assert unapplied == []
    assert filtered.to_dataset().sizes == {"x": 2, "y": 2}
    assert filtered.to_frame().shape == (4, 3)

    near, unapplied = q.apply_filters([Predicate("y", "eq", 1.7, nearest=True)])
    assert unapplied == []
    assert near.to_dataset()["v"].values.tolist() == [[2], [5]]


# ---------------------------------------------------------------------------
# Dimension coordinate predicates (every PredicateOp + nearest + edge cases)
# ---------------------------------------------------------------------------


def test_dim_coord_equality_and_membership():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    # eq hit keeps dimension with length 1
    q_eq, unapplied = q.apply_filters([Predicate("lat", "eq", 20.0)])
    assert unapplied == []
    assert q_eq.to_dataset().sizes == {"time": 3, "lat": 1, "lon": 4}
    assert q_eq.to_dataset().coords["lat"].values.tolist() == [20.0]
    # Purity: original unchanged
    assert q.to_dataset().sizes["lat"] == 3

    # eq miss produces empty dimension (no KeyError)
    q_miss, unapplied = q.apply_filters([Predicate("lat", "eq", 99.0)])
    assert unapplied == []
    assert q_miss.to_dataset().sizes["lat"] == 0
    frame_miss = q_miss.to_frame()
    assert len(frame_miss) == 0
    assert set(frame_miss.columns) == {
        "time",
        "lat",
        "lon",
        "temp",
        "precip",
        "band",
        "zone",
        "crs",
    }

    # ne
    q_ne, unapplied = q.apply_filters([Predicate("lat", "ne", 20.0)])
    assert unapplied == []
    assert q_ne.to_dataset().coords["lat"].values.tolist() == [10.0, 30.0]

    # in (handles duplicates and missing values without duplicating rows or crashing)
    q_in, unapplied = q.apply_filters([Predicate("lon", "in", [20.0, 0.0, 20.0, 999.0])])
    assert unapplied == []
    assert q_in.to_dataset().coords["lon"].values.tolist() == [0.0, 20.0]

    # in empty
    q_empty, unapplied = q.apply_filters([Predicate("lon", "in", [])])
    assert unapplied == []
    assert q_empty.to_dataset().sizes["lon"] == 0

    # not_in
    q_notin, unapplied = q.apply_filters([Predicate("lon", "not_in", [10.0, 30.0])])
    assert unapplied == []
    assert q_notin.to_dataset().coords["lon"].values.tolist() == [0.0, 20.0]

    # not_in empty is a no-op
    q_noop, unapplied = q.apply_filters([Predicate("lon", "not_in", [])])
    assert unapplied == []
    assert q_noop is q


def test_dim_coord_ranges_and_comparisons():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    for closed, expected in [
        ("both", [10.0, 20.0, 30.0]),
        ("left", [10.0, 20.0]),
        ("right", [20.0, 30.0]),
        ("neither", [20.0]),
    ]:
        filtered, unapplied = q.apply_filters(
            [Predicate("lat", "range", (10.0, 30.0), closed=closed)]
        )
        assert unapplied == []
        assert filtered.to_dataset().coords["lat"].values.tolist() == expected

    # Half-open ranges
    q_lo, _ = q.apply_filters([Predicate("lon", "range", (15.0, None))])
    assert q_lo.to_dataset().coords["lon"].values.tolist() == [20.0, 30.0]
    q_hi, _ = q.apply_filters([Predicate("lon", "range", (None, 15.0))])
    assert q_hi.to_dataset().coords["lon"].values.tolist() == [0.0, 10.0]
    q_none, _ = q.apply_filters([Predicate("lon", "range", (None, None))])
    assert q_none is q

    # lt / le / gt / ge
    assert q.apply_filters([Predicate("lon", "lt", 20.0)])[0].to_dataset().lon.values.tolist() == [
        0.0,
        10.0,
    ]
    assert q.apply_filters([Predicate("lon", "le", 20.0)])[0].to_dataset().lon.values.tolist() == [
        0.0,
        10.0,
        20.0,
    ]
    assert q.apply_filters([Predicate("lon", "gt", 10.0)])[0].to_dataset().lon.values.tolist() == [
        20.0,
        30.0,
    ]
    assert q.apply_filters([Predicate("lon", "ge", 10.0)])[0].to_dataset().lon.values.tolist() == [
        10.0,
        20.0,
        30.0,
    ]


def test_dim_coord_nearest_selection():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    # Without nearest: 18.0 misses
    q_exact, unapplied = q.apply_filters([Predicate("lat", "eq", 18.0)])
    assert unapplied == []
    assert q_exact.to_dataset().sizes["lat"] == 0

    # With nearest: 18.0 snaps to 20.0
    q_near, unapplied = q.apply_filters([Predicate("lat", "eq", 18.0, nearest=True)])
    assert unapplied == []
    assert q_near.to_dataset().coords["lat"].values.tolist() == [20.0]

    # in + nearest deduplicates when two targets snap to the same point
    q_near_in, unapplied = q.apply_filters(
        [Predicate("lon", "in", [1.0, 2.0, 28.0], nearest=True)]
    )
    assert unapplied == []
    assert q_near_in.to_dataset().coords["lon"].values.tolist() == [0.0, 30.0]

    # Temporal nearest
    q_time, unapplied = q.apply_filters(
        [Predicate("time", "eq", dt.datetime(2024, 1, 2, 4, 0), nearest=True)]
    )
    assert unapplied == []
    assert q_time.distinct_values("time") == [dt.datetime(2024, 1, 2)]


def test_descending_and_non_monotonic_dim_coords():
    # Descending latitudes (common in ERA5/GFS grids)
    ds_desc = xr.Dataset(
        {"v": ("lat", [1, 2, 3, 4])},
        coords={"lat": [40.0, 30.0, 20.0, 10.0]},
    )
    q_desc = XarrayQueryable(ds_desc)

    sub, unapplied = q_desc.apply_filters([Predicate("lat", "range", (15.0, 35.0))])
    assert unapplied == []
    assert sub.to_dataset().lat.values.tolist() == [30.0, 20.0]

    sub_open, unapplied = q_desc.apply_filters(
        [Predicate("lat", "range", (10.0, 40.0), closed="neither")]
    )
    assert unapplied == []
    assert sub_open.to_dataset().lat.values.tolist() == [30.0, 20.0]

    sub_near, unapplied = q_desc.apply_filters([Predicate("lat", "eq", 28.0, nearest=True)])
    assert unapplied == []
    assert sub_near.to_dataset().lat.values.tolist() == [30.0]

    # Non-monotonic coordinate
    ds_unsorted = xr.Dataset(
        {"v": ("x", [1, 2, 3])},
        coords={"x": [30.0, 10.0, 20.0]},
    )
    q_unsorted = XarrayQueryable(ds_unsorted)
    sub_u, unapplied = q_unsorted.apply_filters([Predicate("x", "range", (15.0, 30.0))])
    assert unapplied == []
    assert sub_u.to_dataset().x.values.tolist() == [30.0, 20.0]

    sub_unear, unapplied = q_unsorted.apply_filters([Predicate("x", "eq", 12.0, nearest=True)])
    assert unapplied == []
    assert sub_unear.to_dataset().x.values.tolist() == [10.0]


def test_string_and_null_dim_coord_predicates():
    ds_str = xr.Dataset(
        {"v": ("station", [1, 2, 3])},
        coords={"station": ["north_sea", "south_bay", "north_bay"]},
    )
    q_str = XarrayQueryable(ds_str)
    sub, unapplied = q_str.apply_filters([Predicate("station", "contains", "north")])
    assert unapplied == []
    assert sub.to_dataset().station.values.tolist() == ["north_sea", "north_bay"]

    # Nearest on string coord is unapplied
    same, unapplied = q_str.apply_filters([Predicate("station", "eq", "north", nearest=True)])
    assert same is q_str
    assert len(unapplied) == 1
    assert unapplied[0].column == "station"

    # Null checks on coordinate with NaN
    ds_nan = xr.Dataset({"v": ("x", [1, 2, 3])}, coords={"x": [1.0, np.nan, 3.0]})
    q_nan = XarrayQueryable(ds_nan)
    assert q_nan.apply_filters([Predicate("x", "is_null")])[0].to_dataset().v.values.tolist() == [
        2
    ]
    assert q_nan.apply_filters([Predicate("x", "is_not_null")])[
        0
    ].to_dataset().v.values.tolist() == [1, 3]


def test_datetime_precision_and_timezone_alignment():
    for unit in ("ns", "us", "s", "D"):
        times = np.array(["2024-01-01", "2024-01-02", "2024-01-03"], dtype=f"datetime64[{unit}]")
        ds = xr.Dataset({"v": ("time", [10, 20, 30])}, coords={"time": times})
        q = XarrayQueryable(ds)

        f1, u1 = q.apply_filters([Predicate("time", "eq", dt.date(2024, 1, 2))])
        assert u1 == []
        assert f1.to_dataset().v.values.tolist() == [20]

        f2, u2 = q.apply_filters(
            [
                Predicate(
                    "time",
                    "range",
                    (dt.datetime(2024, 1, 2, tzinfo=dt.UTC), "2024-01-03"),
                )
            ]
        )
        assert u2 == []
        assert f2.to_dataset().v.values.tolist() == [20, 30]


# ---------------------------------------------------------------------------
# Non-index coordinates, data variables, and UnappliedFilter cases
# ---------------------------------------------------------------------------


def test_non_index_coords_1d_and_2d_and_scalar():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    # 1D non-index coord: uses isel along 'lat', preserves integer dtype of precip
    q_band, unapplied = q.apply_filters([Predicate("band", "in", ["south", "north"])])
    assert unapplied == []
    sub_ds = q_band.to_dataset()
    assert sub_ds.coords["lat"].values.tolist() == [10.0, 30.0]
    assert sub_ds["precip"].dtype == np.dtype("int64")

    # 2D non-index coord ('A' has 3 cells inside a 2x2 lat/lon bounding box)
    q_zone, unapplied = q.apply_filters([Predicate("zone", "eq", "A")])
    assert unapplied == []
    zone_ds = q_zone.to_dataset()
    assert zone_ds.sizes == {"time": 3, "lat": 2, "lon": 2}
    # Masked corner (lat=20, lon=10) is NaN in Dataset, and excluded in to_frame()
    assert np.isnan(zone_ds["temp"].sel(lat=20.0, lon=10.0).values).all()
    zone_df = q_zone.to_frame()
    assert len(zone_df) == 3 * 3  # 3 time steps x 3 matching (lat, lon) cells
    assert set(zone_df["zone"].to_list()) == {"A"}

    # Scalar 0D coordinate
    q_crs_ok, unapplied = q.apply_filters([Predicate("crs", "eq", "EPSG:4326")])
    assert unapplied == []
    assert q_crs_ok.to_dataset().sizes == ds.sizes

    q_crs_no, unapplied = q.apply_filters([Predicate("crs", "eq", "EPSG:3857")])
    assert unapplied == []
    assert len(q_crs_no.to_frame()) == 0


def test_eager_data_variable_where_and_chained_filters():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    # Cheap in-memory data variable filter uses where(..., drop=True)
    q_hot, unapplied = q.apply_filters([Predicate("temp", "ge", 300.0)])
    assert unapplied == []
    hot_df = q_hot.to_frame()
    assert len(hot_df) == 6  # values 300..305 out of 270..305
    assert min(hot_df["temp"].to_list()) == 300.0

    # Chained: 2D coord filter followed by data var is_null must not resurrect masked corners
    q_zone, _ = q.apply_filters([Predicate("zone", "eq", "A")])
    q_null, unapplied = q_zone.apply_filters([Predicate("temp", "is_null")])
    assert unapplied == []
    assert len(q_null.to_frame()) == 0

    # Oversized eager data variable returns UnappliedFilter instead of scanning
    q_capped = XarrayQueryable(ds, max_where_cells=10)
    same, unapplied = q_capped.apply_filters([Predicate("temp", "gt", 280.0)])
    assert same is q_capped
    assert len(unapplied) == 1
    assert unapplied[0].column == "temp"
    assert "limit" in unapplied[0].reason


def test_unapplied_filters_partial_application():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    filtered, unapplied = q.apply_filters(
        [
            Predicate("lat", "ge", 20.0),  # applied
            Predicate("nonexistent", "eq", 1),  # unknown column
            Predicate("lat", "eq", "not_a_number"),  # type mismatch
            Predicate("band", "eq", "mid", nearest=True),  # nearest on non-dim coord
            Predicate("temp", "eq", 280.0, nearest=True),  # nearest on data var
            Predicate("lat", "contains", "20"),  # contains on numeric
        ]
    )
    assert filtered.to_dataset().coords["lat"].values.tolist() == [20.0, 30.0]
    assert [u.column for u in unapplied] == ["nonexistent", "lat", "band", "temp", "lat"]
    assert all(isinstance(u, UnappliedFilter) and u.reason for u in unapplied)


# ---------------------------------------------------------------------------
# DataArray support and to_frame / to_dataset round trips
# ---------------------------------------------------------------------------


def test_dataarray_named_and_unnamed():
    ds = _make_dataset()
    da_named = ds["temp"]
    q_named = as_queryable(da_named)

    schema = q_named.schema()
    assert schema["temp"].role == "variable"
    assert schema["temp"].units == "K"
    assert schema["temp"].label == "Air Temperature"

    filtered, unapplied = q_named.apply_filters(
        [Predicate("lat", "eq", 20.0), Predicate("lon", "le", 10.0)]
    )
    assert unapplied == []
    assert isinstance(filtered.to_dataset(), xr.Dataset)
    assert filtered.to_dataset().sizes == {"time": 3, "lat": 1, "lon": 2}
    frame = filtered.to_frame()
    assert isinstance(frame, nw.DataFrame)
    assert len(frame) == 6
    assert "temp" in frame.columns

    # Unnamed DataArray gets 'value' (or avoids collision with existing coord 'value')
    da_unnamed = xr.DataArray(np.arange(4.0), dims=("x",), coords={"x": [0, 1, 2, 3]})
    q_unnamed = as_queryable(da_unnamed)
    assert "value" in q_unnamed.schema()
    assert q_unnamed.schema()["value"].role == "variable"

    da_collide = xr.DataArray(np.arange(4.0), dims=("value",), coords={"value": [0, 1, 2, 3]})
    q_collide = as_queryable(da_collide)
    assert "value_0" in q_collide.schema()
    assert q_collide.schema()["value_0"].role == "variable"


def test_to_frame_and_to_dataset_round_trips_and_limits():
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    full = q.to_frame()
    expected = ds.to_dataframe(dim_order=["time", "lat", "lon"]).reset_index()
    pd.testing.assert_frame_equal(full.to_pandas(), expected)

    # Limit smaller than one outer slice
    head5 = q.to_frame(limit=5)
    assert len(head5) == 5
    pd.testing.assert_frame_equal(head5.to_pandas(), expected.iloc[:5].reset_index(drop=True))

    # Limit spanning multiple outer slices
    head15 = q.to_frame(limit=15)
    assert len(head15) == 15
    pd.testing.assert_frame_equal(head15.to_pandas(), expected.iloc[:15].reset_index(drop=True))

    # Limit = 0 preserves schema
    empty = q.to_frame(limit=0)
    assert len(empty) == 0
    assert list(empty.columns) == list(expected.columns)

    # Limit > total rows
    over = q.to_frame(limit=500)
    assert len(over) == len(expected)

    with pytest.raises(ValueError, match="non-negative"):
        q.to_frame(limit=-1)

    # 0D Dataset
    ds_0d = xr.Dataset({"a": 3.5}, coords={"tag": "ok"})
    q_0d = XarrayQueryable(ds_0d)
    f_0d = q_0d.to_frame()
    assert len(f_0d) == 1
    assert f_0d["a"].to_list() == [3.5]
    assert len(q_0d.to_frame(limit=0)) == 0


# ---------------------------------------------------------------------------
# Lazy loading guarantees (BackendArray without dask + dask-backed tests)
# ---------------------------------------------------------------------------


def test_coordinate_only_work_never_loads_lazy_backend_data_vars():
    ds, temp_arr, precip_arr = _make_lazy_backend_dataset()
    q = XarrayQueryable(ds)
    assert q.is_lazy

    # Schema, distinct_values, and column_span on coordinates load nothing
    _ = q.schema()
    assert q.distinct_values("time") == [
        dt.datetime(2024, 1, 1),
        dt.datetime(2024, 1, 2),
        dt.datetime(2024, 1, 3),
    ]
    assert q.distinct_values("lat") == [10.0, 20.0, 30.0]
    assert q.distinct_values("band") == ["mid", "north", "south"]
    assert q.distinct_values("zone") == ["A", "B", "C"]
    assert queryable_span(q, "lat") == (10.0, 30.0)
    assert queryable_span(q, "time") == (dt.datetime(2024, 1, 1), dt.datetime(2024, 1, 3))
    # Data variable distinct_values/span do not force loading lazy arrays
    assert q.distinct_values("temp") == []
    assert queryable_span(q, "temp") is None

    # Dimension coord + 1D non-index coord + rectangular 2D coord filters load nothing
    filtered, unapplied = q.apply_filters(
        [
            Predicate("time", "ge", "2024-01-02"),
            Predicate("lat", "range", (10.0, 30.0)),
            Predicate("band", "in", ["south", "mid", "north"]),
            Predicate("zone", "eq", "C"),  # rectangular (lat=30, all lon) -> isel
        ]
    )
    assert unapplied == []
    assert filtered.is_lazy
    assert filtered.to_dataset().sizes == {"time": 2, "lat": 1, "lon": 4}

    # Non-rectangular 2D coord filter on non-dask lazy BackendArray returns UnappliedFilter
    # rather than triggering an eager read of the data variables
    same_zone, unapplied_zone = q.apply_filters([Predicate("zone", "eq", "A")])
    assert same_zone is q
    assert len(unapplied_zone) == 1
    assert unapplied_zone[0].column == "zone"

    # Data variable filter on lazy variable returns UnappliedFilter without reading
    same, unapplied_var = q.apply_filters([Predicate("temp", "gt", 280.0)])
    assert same is q
    assert len(unapplied_var) == 1
    assert unapplied_var[0].column == "temp"

    # limit=0 loads nothing
    assert len(q.to_frame(limit=0)) == 0

    assert temp_arr.reads == []
    assert precip_arr.reads == []

    # to_frame(limit=3) only reads a (1, 1, 3) prefix, not the full (3, 3, 4) grid
    small = q.to_frame(limit=3)
    assert len(small) == 3
    assert all(shape == (1, 1, 3) for shape in temp_arr.reads)
    assert all(shape == (1, 1, 3) for shape in precip_arr.reads)


@pytest.mark.skipif(not HAS_DASK, reason="dask not installed")
def test_dask_backed_dataset_stays_lazy_and_prunes_chunks():
    computed_blocks: list[tuple[int, ...]] = []

    def _track(block: np.ndarray) -> np.ndarray:
        computed_blocks.append(block.shape)
        return block

    # 6 time steps chunked 1-per-chunk so we can verify chunk pruning on limit & sel
    n_time, n_lat, n_lon = 6, 3, 4
    raw_temp = np.arange(n_time * n_lat * n_lon, dtype=float).reshape(n_time, n_lat, n_lon)
    dask_temp = da.from_array(raw_temp, chunks=(1, n_lat, n_lon)).map_blocks(_track, dtype=float)
    times = pd.date_range("2024-01-01", periods=n_time, freq="D").to_numpy()
    zone = np.array(
        [
            ["A", "A", "B", "B"],
            ["A", "B", "B", "B"],
            ["C", "C", "C", "C"],
        ]
    )
    ds = xr.Dataset(
        {"temp": (("time", "lat", "lon"), dask_temp, {"units": "K", "long_name": "Temperature"})},
        coords={
            "time": times,
            "lat": [10.0, 20.0, 30.0],
            "lon": [0.0, 10.0, 20.0, 30.0],
            "zone": (("lat", "lon"), zone),
        },
    )
    # Clear meta-probe calls from map_blocks construction
    computed_blocks.clear()

    q = as_queryable(ds)
    assert isinstance(q, XarrayQueryable)
    assert q.is_lazy

    # Schema, distinct_values, column_span, and coord filters compute ZERO chunks
    assert q.schema()["temp"].units == "K"
    assert len(q.distinct_values("time")) == n_time
    assert q.distinct_values("lat") == [10.0, 20.0, 30.0]
    assert queryable_span(q, "lat") == (10.0, 30.0)
    assert queryable_span(q, "temp") is None

    filtered, unapplied = q.apply_filters(
        [
            Predicate("time", "range", ("2024-01-02", "2024-01-05")),
            Predicate("lat", "le", 20.0),
        ]
    )
    assert unapplied == []
    sel_ds = filtered.to_dataset()
    assert sel_ds["temp"].chunks is not None
    assert sel_ds.sizes == {"time": 4, "lat": 2, "lon": 4}
    assert computed_blocks == []

    # Filtering on a dask data variable returns UnappliedFilter without computing
    same, unapplied_var = q.apply_filters([Predicate("temp", "gt", 10.0)])
    assert same is q
    assert len(unapplied_var) == 1
    assert unapplied_var[0].column == "temp"
    assert computed_blocks == []

    # 2D in-memory non-index coord filter keeps dask data variable lazy
    zoned, unapplied_zone = q.apply_filters([Predicate("zone", "eq", "A")])
    assert unapplied_zone == []
    assert zoned.to_dataset()["temp"].chunks is not None
    assert computed_blocks == []

    # to_frame(limit=3) on the 6-chunk dataset computes only 1 time chunk
    head = q.to_frame(limit=3)
    assert len(head) == 3
    assert len(computed_blocks) == 1

    # to_frame(limit=5) on the 2D-masked dataset (3 matching cells per time step)
    # needs only 2 time steps (2 chunks) instead of all 6
    computed_blocks.clear()
    zoned_head = zoned.to_frame(limit=5)
    assert len(zoned_head) == 5
    assert set(zoned_head["zone"].to_list()) == {"A"}
    assert len(computed_blocks) == 2


@pytest.mark.skipif(not HAS_DASK, reason="dask not installed")
def test_dask_backed_dataarray_stays_lazy():
    arr = da.ones((4, 3), chunks=(2, 3))
    da_obj = xr.DataArray(
        arr,
        dims=("time", "lat"),
        coords={"time": [0, 1, 2, 3], "lat": [10.0, 20.0, 30.0]},
        name="wind",
        attrs={"units": "m/s", "long_name": "Wind Speed"},
    )
    q = as_queryable(da_obj)
    assert isinstance(q, XarrayQueryable)
    assert q.is_lazy
    filtered, unapplied = q.apply_filters([Predicate("time", "ge", 2)])
    assert unapplied == []
    assert filtered.to_dataset()["wind"].chunks is not None
    assert filtered.to_dataset().sizes == {"time": 2, "lat": 3}


# ---------------------------------------------------------------------------
# FlowDash data ports, port_types, Selection, and Global Filter Bar integration
# ---------------------------------------------------------------------------


def test_port_types_columns_and_delivery_for_xarray():
    import param

    from panel_flowdash.config_choices import columns_of
    from panel_flowdash.port_types import port_types_compatible
    from panel_flowdash.queryable import deliver_for_port
    from panel_flowdash.selection import Selection

    assert port_types_compatible("xarray.Dataset", "Queryable")
    assert port_types_compatible("xarray.Dataset", "DataFrame")
    assert port_types_compatible("xr.DataArray", "Dataset")
    assert port_types_compatible("xr.DataArray", "Queryable")
    assert port_types_compatible("xr.DataArray", "DataFrame")
    assert port_types_compatible("XarrayQueryable", "DataFrame")
    assert not port_types_compatible("DataFrame", "Dataset")
    assert not port_types_compatible("xarray.Dataset", "xarray.DataArray")

    ds = _make_dataset()
    cols = dict(columns_of(ds))
    assert set(cols) == {"time", "lat", "lon", "band", "zone", "crs", "temp", "precip"}
    assert cols["time"] == "datetime"
    assert cols["lat"] == "number"
    assert cols["band"] == "string"
    assert cols["precip"] == "integer"

    # deliver_for_port adapts xarray / XarrayQueryable to pandas, Queryable, Narwhals, or Dataset
    q = as_queryable(ds)
    assert isinstance(deliver_for_port(ds, parameter=param.DataFrame()), pd.DataFrame)
    assert isinstance(
        deliver_for_port(q, parameter=param.ClassSelector(class_=xr.Dataset)), xr.Dataset
    )
    assert isinstance(
        deliver_for_port(ds, parameter=param.ClassSelector(class_=Queryable)), XarrayQueryable
    )
    assert isinstance(
        deliver_for_port(ds, parameter=param.ClassSelector(class_=nw.DataFrame)), nw.DataFrame
    )
    # Unrelated ClassSelector returns value unchanged
    assert deliver_for_port(ds, parameter=param.ClassSelector(class_=dict)) is ds

    # Selection.filter pushes predicates through XarrayQueryable
    sel = Selection((Predicate("lat", "eq", 20.0), Predicate("lon", "le", 10.0)))
    filtered_ds = sel.filter(ds)
    assert isinstance(filtered_ds, xr.Dataset)
    assert filtered_ds.sizes == {"time": 3, "lat": 1, "lon": 2}


def test_global_filter_bar_on_xarray_data_ports():
    import panel as pn
    import param
    from panel.viewable import Viewer

    from panel_flowdash.agent import DashboardOps
    from panel_flowdash.editor import FlowDash
    from panel_flowdash.registry import register
    from panel_flowdash.ui.global_filters import FilterBar

    @register(component=True, page=False, provides=[{"key": "data", "type": "xarray.Dataset"}])
    class GridSource(Viewer):
        data = param.Parameter(default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("grid source")

    @register(
        component=True,
        page=False,
        tags=["view"],
        requires=[{"key": "data", "type": "xarray.Dataset"}],
    )
    class GridView(Viewer):
        data = param.ClassSelector(class_=xr.Dataset, default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("grid view")

    @register(
        component=True,
        page=False,
        tags=["view"],
        requires=[{"key": "table", "type": "DataFrame"}],
    )
    class PandasView(Viewer):
        table = param.DataFrame(default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("pandas view")

    components = {
        "Grid/Source": GridSource,
        "Grid/View": GridView,
        "Grid/Table": PandasView,
    }

    ds_lazy, temp_arr, precip_arr = _make_lazy_backend_dataset()
    editor = FlowDash(components, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("Grid/Source", {}, name="src")
    ops.add_node("Grid/View", {}, name="grid_view")
    ops.add_node("Grid/Table", {}, name="table_view")

    editor._component_instances[ops._instance("src")].data = ds_lazy
    ops.connect("src.data", "grid_view.data")

    grid_view = editor._component_instances[ops._instance("grid_view")]
    assert isinstance(grid_view.data, xr.Dataset)
    assert temp_arr.reads == []
    assert precip_arr.reads == []

    # Global filter bar discovers coordinates, widget types, options, and spans without reading data
    filters = editor._global_filters
    assert filters.widget({"column": "lat"}) == "range"
    assert filters.widget({"column": "time"}) == "range"
    assert filters.widget({"column": "band"}) == "select"
    assert filters.options("band") == ["mid", "north", "south"]
    assert filters.span("lat") == (10.0, 30.0)
    assert temp_arr.reads == []
    assert precip_arr.reads == []

    # Coordinate filters push down lazily to GridView; lazy data variable filter renders hint
    editor.mode = "dashboard"
    bar = FilterBar(filters=filters)
    editor.set_filters(
        [
            {"column": "lat", "label": "Latitude", "widget": "range", "value": [10.0, 20.0]},
            {"column": "band", "label": "Band", "value": ["south"]},
            {"column": "temp", "label": "Temp", "widget": "range", "value": [280.0, 300.0]},
        ]
    )
    bar.sync()
    assert bar.has_content

    # GridView received lazily filtered Dataset with 0 reads of data variables
    assert grid_view.data.sizes == {"time": 3, "lat": 1, "lon": 4}
    assert grid_view.data.coords["lat"].values.tolist() == [10.0]
    assert temp_arr.reads == []
    assert precip_arr.reads == []

    # UnappliedFilter on lazy data variable shows up as the tile's "Not filtered by Temp" hint
    _, hint, detail = filters.notes(ops._instance("grid_view"))
    assert hint == "Not filtered by Temp"
    assert "lazy data variable" in detail

    # Connecting a DataArray source to a pandas DataFrame consumer flattens filtered rows cleanly
    ops.connect("src.data", "table_view.table")
    table_view = editor._component_instances[ops._instance("table_view")]
    assert isinstance(table_view.table, pd.DataFrame)
    assert set(table_view.table["lat"].tolist()) == {10.0}
    assert set(table_view.table["band"].tolist()) == {"south"}

    # Switching source output to a DataArray also works on the data port
    editor._component_instances[ops._instance("src")].data = _make_dataset()["temp"]
    assert isinstance(table_view.table, pd.DataFrame)
    assert set(table_view.table["lat"].tolist()) == {10.0}
    assert "temp" in table_view.table.columns
    editor.dispose()


def test_global_filter_non_rectangular_mask_preserved_for_tabular_views():
    """Blocking #3: non-rectangular 2D coord filter omits masked corners in DataFrame views."""
    import panel as pn
    import param
    from panel.viewable import Viewer

    from panel_flowdash.agent import DashboardOps
    from panel_flowdash.editor import FlowDash
    from panel_flowdash.registry import register

    @register(component=True, page=False, provides=[{"key": "data", "type": "xarray.Dataset"}])
    class GridSource(Viewer):
        data = param.Parameter(default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("grid source")

    @register(
        component=True,
        page=False,
        tags=["view"],
        requires=[{"key": "data", "type": "xarray.Dataset"}],
    )
    class GridView(Viewer):
        data = param.ClassSelector(class_=xr.Dataset, default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("grid view")

    @register(
        component=True,
        page=False,
        tags=["view"],
        requires=[{"key": "table", "type": "DataFrame"}],
    )
    class PandasView(Viewer):
        table = param.DataFrame(default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("pandas view")

    @register(component=True, page=False, tags=["view"])
    class UntypedGridView(Viewer):
        data = param.Parameter(default=None, allow_None=True)

        def __panel__(self):
            return pn.pane.Markdown("untyped grid view")

    components = {
        "Grid/Source": GridSource,
        "Grid/View": GridView,
        "Grid/Table": PandasView,
        "Grid/Untyped": UntypedGridView,
    }
    editor = FlowDash(components, notifications=False)
    ops = DashboardOps(editor)
    ops.add_node("Grid/Source", {}, name="src")
    ops.add_node("Grid/View", {}, name="grid_view")
    ops.add_node("Grid/Table", {}, name="table_view")
    ops.add_node("Grid/Untyped", {}, name="untyped_view")

    editor._component_instances[ops._instance("src")].data = _make_dataset()
    ops.connect("src.data", "grid_view.data")
    ops.connect("src.data", "table_view.table")
    ops.connect("src.data", "untyped_view.data")

    editor.mode = "dashboard"
    editor.set_filters([{"column": "zone", "label": "Zone", "value": ["A"]}])

    grid_view = editor._component_instances[ops._instance("grid_view")]
    table_view = editor._component_instances[ops._instance("table_view")]
    untyped_view = editor._component_instances[ops._instance("untyped_view")]

    assert isinstance(grid_view.data, xr.Dataset)
    assert grid_view.data.sizes == {"time": 3, "lat": 2, "lon": 2}
    assert np.isnan(grid_view.data["temp"].sel(lat=20.0, lon=10.0).values).all()

    assert isinstance(table_view.table, pd.DataFrame)
    assert set(table_view.table["zone"].tolist()) == {"A"}
    assert len(table_view.table) == 9

    # Untyped param.Parameter() still receives the native xr.Dataset
    assert isinstance(untyped_view.data, xr.Dataset)

    # Updating upstream source while filter is already active also preserves the mask
    editor._component_instances[ops._instance("src")].data = _make_dataset()
    assert set(table_view.table["zone"].tolist()) == {"A"}
    assert len(table_view.table) == 9
    editor.dispose()


def test_apply_filters_fails_closed_and_hides_raw_exception_text(monkeypatch):
    """Blocking #2: non-comparison errors propagate; TypeError/ValueError uses static reason."""
    ds = _make_dataset()
    q = XarrayQueryable(ds)

    def _raise_runtime(*args, **kwargs):
        raise RuntimeError("secret /internal/path/credentials.json")

    monkeypatch.setattr(q, "_apply_one", _raise_runtime)
    with pytest.raises(RuntimeError, match="secret"):
        q.apply_filters([Predicate("lat", "eq", 10.0)])

    def _raise_value_error(*args, **kwargs):
        raise ValueError("secret backend detail")

    monkeypatch.setattr(q, "_apply_one", _raise_value_error)
    same, unapplied = q.apply_filters([Predicate("lat", "eq", 10.0)])
    assert same is q
    assert len(unapplied) == 1
    assert unapplied[0].reason == "holds values the filter cannot be compared with"
    assert "secret" not in unapplied[0].reason


def test_extension_dtypes_categorical_and_tz_aware_datetime():
    """Blocking #4 & Should-fix #2: CategoricalIndex (str/int) and tz-aware DatetimeIndex."""
    # String CategoricalIndex
    ds_cat_str = xr.Dataset(
        {"v": ("cat", [10, 20, 30])},
        coords={"cat": pd.CategoricalIndex(["alpha", "beta", "gamma"])},
    )
    q_str = XarrayQueryable(ds_cat_str)
    assert q_str.schema()["cat"].kind == "categorical"
    assert q_str.schema()["cat"].nullable is True
    assert q_str.distinct_values("cat") == ["alpha", "beta", "gamma"]

    f_eq, u_eq = q_str.apply_filters([Predicate("cat", "eq", "beta")])
    assert u_eq == []
    assert f_eq.to_dataset()["v"].values.tolist() == [20]

    f_in, u_in = q_str.apply_filters([Predicate("cat", "in", ["alpha", "gamma"])])
    assert u_in == []
    assert f_in.to_dataset()["v"].values.tolist() == [10, 30]

    f_cnt, u_cnt = q_str.apply_filters([Predicate("cat", "contains", "et")])
    assert u_cnt == []
    assert f_cnt.to_dataset()["v"].values.tolist() == [20]

    # Unordered categorical rejects range
    _, u_range = q_str.apply_filters([Predicate("cat", "range", ("alpha", "beta"))])
    assert len(u_range) == 1

    # Numeric CategoricalIndex
    ds_cat_num = xr.Dataset(
        {"v": ("code", [100, 200, 300])},
        coords={"code": pd.CategoricalIndex([1, 2, 3], ordered=True)},
    )
    q_num = XarrayQueryable(ds_cat_num)
    assert q_num.schema()["code"].kind == "categorical"
    f_num_eq, u_num_eq = q_num.apply_filters([Predicate("code", "eq", 2)])
    assert u_num_eq == []
    assert f_num_eq.to_dataset()["v"].values.tolist() == [200]

    f_num_in, u_num_in = q_num.apply_filters([Predicate("code", "in", [1, 3])])
    assert u_num_in == []
    assert f_num_in.to_dataset()["v"].values.tolist() == [100, 300]

    f_num_rng, u_num_rng = q_num.apply_filters([Predicate("code", "range", (1, 2))])
    assert u_num_rng == []
    assert f_num_rng.to_dataset()["v"].values.tolist() == [100, 200]

    # Tz-aware DatetimeIndex (UTC and named IANA zone)
    for tz_name in ("UTC", "America/New_York"):
        idx = pd.date_range("2024-01-01", periods=3, tz=tz_name)
        ds_tz = xr.Dataset({"v": ("time", [1.0, 2.0, 3.0])}, coords={"time": idx})
        q_tz = XarrayQueryable(ds_tz)
        schema = q_tz.schema()
        assert schema["time"].kind == "datetime"
        assert schema["time"].nullable is True
        assert len(q_tz.distinct_values("time")) == 3
        span = queryable_span(q_tz, "time")
        assert span is not None and span[0] < span[1]

        t0 = idx[0].to_pydatetime()
        t1 = idx[1].to_pydatetime()
        t2 = idx[2].to_pydatetime()

        sub_eq, u1 = q_tz.apply_filters([Predicate("time", "eq", t1)])
        assert u1 == []
        assert sub_eq.to_dataset()["v"].values.tolist() == [2.0]

        sub_in, u2 = q_tz.apply_filters([Predicate("time", "in", [t0, t2])])
        assert u2 == []
        assert sub_in.to_dataset()["v"].values.tolist() == [1.0, 3.0]

        sub_rng, u3 = q_tz.apply_filters([Predicate("time", "range", (t0, t2), closed="neither")])
        assert u3 == []
        assert sub_rng.to_dataset()["v"].values.tolist() == [2.0]

        sub_near, u4 = q_tz.apply_filters(
            [Predicate("time", "eq", t1 + dt.timedelta(hours=3), nearest=True)]
        )
        assert u4 == []
        assert sub_near.to_dataset()["v"].values.tolist() == [2.0]


def test_in_null_semantics_match_narwhals():
    """Should-fix #1: `in` containing None matches NaN/None entries."""
    ds = xr.Dataset({"v": ("x", [10, 20, 30])}, coords={"x": [1.0, np.nan, 3.0]})
    q = XarrayQueryable(ds)

    f_both, u1 = q.apply_filters([Predicate("x", "in", [1.0, None])])
    assert u1 == []
    assert f_both.to_dataset()["v"].values.tolist() == [10, 20]

    f_null_only, u2 = q.apply_filters([Predicate("x", "in", [None])])
    assert u2 == []
    assert f_null_only.to_dataset()["v"].values.tolist() == [20]

    f_empty, u3 = q.apply_filters([Predicate("x", "in", [])])
    assert u3 == []
    assert f_empty.to_dataset()["v"].values.tolist() == []


def test_multiindex_distinct_values_and_duplicate_monotonic_nearest():
    """Should-fix #3 & #4: MultiIndex deduplication and nearest on duplicate monotonic coords."""
    mi = pd.MultiIndex.from_tuples([("a", 1), ("a", 2), ("b", 1)], names=["k1", "k2"])
    ds_mi = xr.Dataset(
        {"v": ("m", [10, 20, 30])}, coords=xr.Coordinates.from_pandas_multiindex(mi, "m")
    )
    q_mi = XarrayQueryable(ds_mi)
    assert q_mi.distinct_values("k1") == ["a", "b"]
    assert q_mi.distinct_values("k2") == [1, 2]

    # Duplicate monotonic dimension coordinate with nearest=True falls back cleanly
    ds_dup = xr.Dataset({"v": ("x", [1, 2, 3])}, coords={"x": [10.0, 10.0, 20.0]})
    q_dup = XarrayQueryable(ds_dup)
    near_lo, u1 = q_dup.apply_filters([Predicate("x", "eq", 11.0, nearest=True)])
    assert u1 == []
    assert near_lo.to_dataset()["x"].values.tolist() == [10.0]

    near_hi, u2 = q_dup.apply_filters([Predicate("x", "eq", 19.0, nearest=True)])
    assert u2 == []
    assert near_hi.to_dataset()["x"].values.tolist() == [20.0]


def test_object_dtype_with_none_ordering_and_byte_string_coords():
    """Should-fix #5 & #7: ordering on object arrays with None, and fixed-length |S coords."""
    ds_obj = xr.Dataset(
        {"v": ("s", [1, 2, 3])},
        coords={"s": ("s", np.array(["a", None, "c"], dtype=object))},
    )
    q_obj = XarrayQueryable(ds_obj)

    f_lt, u1 = q_obj.apply_filters([Predicate("s", "lt", "b")])
    assert u1 == []
    assert f_lt.to_dataset()["v"].values.tolist() == [1]

    f_rng, u2 = q_obj.apply_filters([Predicate("s", "range", ("a", "c"), closed="both")])
    assert u2 == []
    assert f_rng.to_dataset()["v"].values.tolist() == [1, 3]

    # Fixed-length byte strings (|S...)
    ds_bytes = xr.Dataset(
        {"v": ("region", [10, 20, 30])},
        coords={"region": np.array([b"east", b"north", b"south"], dtype="S5")},
    )
    q_bytes = XarrayQueryable(ds_bytes)
    assert q_bytes.distinct_values("region") == ["east", "north", "south"]

    f_eq, u3 = q_bytes.apply_filters([Predicate("region", "eq", "north")])
    assert u3 == []
    assert f_eq.to_dataset()["v"].values.tolist() == [20]

    f_in, u4 = q_bytes.apply_filters([Predicate("region", "in", ["east", "south"])])
    assert u4 == []
    assert f_in.to_dataset()["v"].values.tolist() == [10, 30]

    f_rng_b, u5 = q_bytes.apply_filters([Predicate("region", "range", ("east", "north"))])
    assert u5 == []
    assert f_rng_b.to_dataset()["v"].values.tolist() == [10, 20]

    f_cnt, u6 = q_bytes.apply_filters([Predicate("region", "contains", "or")])
    assert u6 == []
    assert f_cnt.to_dataset()["v"].values.tolist() == [20]

    f_no_b, u7 = q_bytes.apply_filters([Predicate("region", "contains", "b'")])
    assert u7 == []
    assert f_no_b.to_dataset()["v"].values.tolist() == []


def test_masked_distinct_span_empty_dim_validation_lazy_0d_and_object_var():
    """Nits #1, #2, #3, #5: cell-masked distinct/span, empty-dim checks, lazy 0D limit=0, object var."""
    from xarray.core import indexing

    # Nit #1: distinct_values and column_span respect _cell_mask
    ds = _make_dataset()
    q_zone, unapplied = XarrayQueryable(ds).apply_filters([Predicate("zone", "eq", "A")])
    assert unapplied == []
    assert q_zone.distinct_values("zone") == ["A"]
    frame_temp = q_zone.to_frame()["temp"].to_list()
    assert queryable_span(q_zone, "temp") == (min(frame_temp), max(frame_temp))

    # Nit #2: empty-dimension validation runs before empty short-circuit
    ds_empty = xr.Dataset(
        {"v": ("station", np.array([], dtype=float))},
        coords={"station": np.array([], dtype="U10")},
    )
    q_empty = XarrayQueryable(ds_empty)
    same, u_near = q_empty.apply_filters([Predicate("station", "eq", "a", nearest=True)])
    assert same is q_empty
    assert len(u_near) == 1
    assert u_near[0].column == "station"

    same_notin, u_notin = q_empty.apply_filters([Predicate("station", "not_in", [])])
    assert same_notin is q_empty
    assert u_notin == []

    same_rng, u_rng = q_empty.apply_filters([Predicate("station", "range", (None, None))])
    assert same_rng is q_empty
    assert u_rng == []

    # Nit #3: lazy 0D Dataset to_frame(limit=0) performs 0 reads
    scalar_backend = _CountingBackendArray(np.array(42.0))
    ds_0d_lazy = xr.Dataset(
        {"val": xr.Variable((), indexing.LazilyIndexedArray(scalar_backend))},
        coords={"tag": "ok"},
    )
    q_0d = XarrayQueryable(ds_0d_lazy)
    empty_0d = q_0d.to_frame(limit=0)
    assert len(empty_0d) == 0
    assert list(empty_0d.columns) == ["tag", "val"]
    assert scalar_backend.reads == []

    # Nit #5: eager object-dtype data variable supports contains and temporal filters
    ds_obj_var = xr.Dataset(
        {
            "note": ("x", np.array(["wind_fast", "solar_peak", "wind_calm"], dtype=object)),
            "when": (
                "x",
                np.array(
                    [dt.date(2024, 1, 1), dt.date(2024, 2, 1), dt.date(2024, 3, 1)],
                    dtype=object,
                ),
            ),
        },
        coords={"x": [0, 1, 2]},
    )
    q_ov = XarrayQueryable(ds_obj_var)
    f_note, u_note = q_ov.apply_filters([Predicate("note", "contains", "wind")])
    assert u_note == []
    assert f_note.to_dataset()["x"].values.tolist() == [0, 2]

    f_when, u_when = q_ov.apply_filters([Predicate("when", "ge", dt.date(2024, 2, 1))])
    assert u_when == []
    assert f_when.to_dataset()["x"].values.tolist() == [1, 2]


def test_projection_never_changes_the_row_count():
    from panel_flowdash.queryable import queryable_frame

    ds = xr.Dataset(
        {
            "a": (("time", "lat"), np.arange(6.0).reshape(3, 2)),
            "b": (("time",), np.array([10.0, 20.0, 30.0])),
        },
        coords={"time": [0, 1, 2], "lat": [0.0, 1.0]},
    )
    q = XarrayQueryable(ds)
    assert len(queryable_frame(q)) == 6
    assert len(queryable_frame(q, columns=["time", "b"])) == 6
    filtered, _unapplied = q.apply_filters([Predicate("a", "gt", 2.5)])
    assert len(queryable_frame(filtered, columns=["time", "b"])) == len(queryable_frame(filtered))


@pytest.mark.parametrize("column", ["v", "i"])
@pytest.mark.parametrize("op", ["lt", "le", "gt", "ge"])
def test_ordering_predicate_with_none_is_unapplied(column, op):
    ds = xr.Dataset({"v": ("i", [1.0, 2.0, 3.0])}, coords={"i": [0, 1, 2]})
    q = XarrayQueryable(ds)
    res, unapplied = q.apply_filters([Predicate(column, op, None)])
    assert res is q
    assert res.to_dataset().sizes == {"i": 3}
    assert unapplied == [UnappliedFilter(column, f"{op!r} requires a non-null value")]
