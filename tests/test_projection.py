"""Tests for the Embed and project transform and its linked point map."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import narwhals as nw
import numpy as np
import pandas as pd
import polars as pl
import pytest

from panel_flowdash.projection import EmbedAndProject, _vectors
from panel_flowdash.queryable import Predicate

from .test_views_vegalite import SpyQueryable

FRAME = pd.DataFrame({"category": list("ABCA"), "price": [5.0, 15.0, 25.0, 35.0]})


def test_scaled_numeric_and_categorical_distances(monkeypatch):
    """PCA retains both dimensions of a numeric field and a binary category."""
    monkeypatch.setitem(sys.modules, "umap", None)
    rows = pd.DataFrame({"id": list("abcd"), "amount": [0, 1000, 0, 1000], "group": list("AABB")})
    result = EmbedAndProject(data=rows, row_key="id").projected()
    assert "PCA" in result.projection.note
    frame = result.to_native()
    pd.testing.assert_frame_equal(rows, frame[rows.columns])
    xy = frame[["x", "y"]].to_numpy()
    np.testing.assert_allclose(
        np.linalg.norm(xy - xy[0], axis=1), [0, 2, np.sqrt(2), np.sqrt(6)], rtol=1e-5
    )


def test_rare_categories_share_the_last_indicator():
    labels = [str(i) for i in range(34)] + ["33"]
    indicators = _vectors(pd.DataFrame({"label": labels}), ["label"], [])
    assert indicators.shape == (35, 32)
    np.testing.assert_array_equal(indicators.sum(axis=1), 1)
    assert indicators[30:33, -1].all()
    assert indicators[33, -1] == 0
    assert len(np.unique(indicators, axis=0)) == 32


@pytest.mark.parametrize("size", [0, 1, 3])
def test_small_inputs_keep_columns_and_get_finite_coordinates(size):
    rows = pl.DataFrame({"x": [None, 42.0, np.inf], "row_key": [2, 1, 3]}).head(size)
    result = EmbedAndProject(data=rows.lazy(), columns=["x"]).projected()
    assert result.projection.position == ("_x", "y")
    frame = result.to_native()
    assert frame["_row_key"].tolist() == list(range(size))
    assert frame["row_key"].tolist() == rows["row_key"].to_list()
    assert np.isfinite(frame[["_x", "y"]]).all().all()


@pytest.mark.parametrize("keys", [[1, 1], [1, None]])
def test_ambiguous_key_refused(keys):
    with pytest.raises(ValueError, match="unique"):
        EmbedAndProject(data=pd.DataFrame({"id": keys, "value": [2, 5]}), row_key="id").projected()


@pytest.mark.parametrize("backend", [pl.DataFrame, pd.DataFrame], ids=["polars", "pandas"])
@pytest.mark.parametrize("invalid", [np.nan, np.inf, -np.inf])
def test_nonfinite_key_refused(backend, invalid):
    rows = backend({"id": [1.0, invalid, 2.0], "value": [2, 5, 8]})
    with pytest.raises(ValueError, match="Row key 'id'"):
        EmbedAndProject(data=rows, row_key="id").projected()


@pytest.mark.parametrize(
    "options,message",
    [
        ({"columns": ["missing"]}, "Unknown projection columns: missing."),
        ({"row_key": "price"}, "Select at least one column to project."),
    ],
)
def test_invalid_columns_explained_in_summary(options, message):
    node = EmbedAndProject(data=FRAME[["price"]], **options)
    with pytest.raises(ValueError, match=message):
        node.projected()
    assert node._summary() == message


def test_summary_reports_offline_model(monkeypatch):
    monkeypatch.setattr(
        "panel_flowdash.projection._text_model", Mock(side_effect=OSError("Offline"))
    )
    node = EmbedAndProject(data=FRAME, text_columns=["category"])
    assert node._summary() == "Offline"


def test_projection_follows_rows_while_position_and_key_survive():
    rows = EmbedAndProject(data=FRAME, method="pca", row_key="price").projected()
    filtered, skipped = rows.apply_filters([Predicate("category", "eq", ("A",))])
    assert not skipped
    selected = filtered.select(["price", "x", "y"])
    ordered = selected.sorted([("price", True)])
    assert ordered.to_native().price.tolist() == [35, 5]
    for result in (filtered, selected, ordered):
        assert result.schema()["x"].attrs["projection"] == rows.projection
    for columns in (["x", "y"], ["x", "price"], ["y", "price"]):
        assert all("projection" not in col.attrs for col in rows.select(columns).schema().values())


def test_seeded_sample_and_bounded_query():
    rows = pd.DataFrame({"value": np.arange(100)})
    q = SpyQueryable(nw.from_native(rows))
    node = EmbedAndProject(data=q, method="pca", sample_size=10)
    sample = node.projected()
    assert node._summary() == sample.projection.note
    assert q.log == [("to_frame", 21)]
    assert node.projected() is sample
    assert q.log == [("to_frame", 21)] * 2
    assert "Sampled 10 of the first 20 rows" in sample.projection.note
    assert sample.to_native().row_key.tolist() == sample.to_native().value.tolist()
    node.data = rows
    full = node.projected()
    assert "Sampled 10 of 100 rows" in full.projection.note
    assert full.to_native().value.max() > 20
    node.seed += 1
    assert not full.to_native().equals(node.projected().to_native())
    node.seed -= 1
    pd.testing.assert_frame_equal(full.to_native(), node.projected().to_native())


def test_cached_per_version_and_settings(monkeypatch):
    q = SpyQueryable(nw.from_native(FRAME))
    q.data_version = 1
    reducer = Mock()
    reducer.return_value.fit_transform.return_value = np.ones((len(FRAME), 2))
    monkeypatch.setitem(sys.modules, "umap", SimpleNamespace(UMAP=reducer))
    node = EmbedAndProject(data=q, n_neighbors=2, seed=3, min_dist=0.25)
    result = node.projected()
    assert "UMAP" in result.projection.note
    assert node.projected() is result
    assert len(q.log) == 1
    reducer.assert_called_once_with(
        n_neighbors=2, min_dist=0.25, random_state=3, n_components=2, n_jobs=1
    )
    q.data_version += 1
    assert node.projected() is not result
    node.columns = ["price"]
    node.projected()
    node.min_dist = 0.1
    node.projected()
    assert reducer.call_count == 4
    node.data = FRAME.copy()
    old = node.projected()
    node.data.loc[0, "price"] = 100
    assert node.projected() is not old


@pytest.mark.parametrize("extra", ["umap", "embeddings"])
def test_explicit_missing_dependency_names_extra(monkeypatch, extra):
    monkeypatch.setitem(sys.modules, "umap" if extra == "umap" else "model2vec", None)
    options = {"method": "umap"} if extra == "umap" else {"text_columns": ["category"]}
    with pytest.raises(ImportError, match=extra):
        EmbedAndProject(data=FRAME, **options).projected()


def test_optional_text_embeddings(monkeypatch):
    model = Mock()
    model.encode.return_value = np.array([[0, 1], [0, 1], [1, 0]])
    monkeypatch.setattr("panel_flowdash.projection._text_model", lambda: model)
    rows = pd.DataFrame({"text": ["sun", "sunny", None]})
    frame = EmbedAndProject(data=rows, text_columns=["text"]).projected().to_native()
    model.encode.assert_called_once_with(["sun", "sunny", ""])
    assert frame.x[0] == pytest.approx(frame.x[1])
    assert frame.x[0] != pytest.approx(frame.x[2])
