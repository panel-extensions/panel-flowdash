"""Explore tabular rows as points, retaining the fields used by linked views."""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np
import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash.queryable import NarwhalsQueryable, as_queryable, queryable_frame
from panel_flowdash.registry import register
from panel_flowdash.ui.text import text_typography
from panel_flowdash.value_text import error_text

_COLUMNS = {"flowdash": {"choices": "columns", "of": "data"}}
_TUNING = {"flowdash": {"catalogue": False}}
_SETTINGS = [
    "row_key",
    "columns",
    "text_columns",
    "method",
    "n_neighbors",
    "min_dist",
    "seed",
    "sample_size",
]


# lru_cache lets concurrent first callers each load the model; this lock only
# guards that one load, so sessions embedding at once wait for a single copy.
_TEXT_MODEL_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _load_text_model():
    try:
        from model2vec import StaticModel
    except ImportError as exc:
        raise ImportError("Install panel-flowdash[embeddings] to embed text columns.") from exc
    return StaticModel.from_pretrained("minishlab/potion-base-8M")


def _text_model():
    if _load_text_model.cache_info().currsize:
        return _load_text_model()
    with _TEXT_MODEL_LOCK:
        return _load_text_model()


def _vectors(frame, columns, text_columns):
    blocks = []
    for name in columns:
        series = frame[name]
        if name in text_columns:
            texts = series.astype("string").fillna("").tolist()
            block = np.asarray(_text_model().encode(texts), dtype=np.float32)
        elif pd.api.types.is_numeric_dtype(series):
            values = series.to_numpy(dtype=float, na_value=np.nan)
            valid = np.isfinite(values)
            block = np.zeros((len(values), 1), dtype=np.float32)
            if valid.any():
                observed = values[valid]
                block[valid, 0] = (observed - observed.mean()) / (observed.std() or 1)
        else:
            # Bound one-hot width even for a column of unique names or free text.
            codes, labels = pd.factorize(series.astype("string"), use_na_sentinel=False)
            if len(labels) > 32:
                common = np.argsort(-np.bincount(codes), kind="stable")[:31]
                codes = pd.Index(common).get_indexer(codes)
            block = np.eye(min(32, len(labels)), dtype=np.float32)[codes]
        blocks.append(block)
    return np.concatenate(blocks, axis=1)


def _project(vectors, method, n_neighbors, min_dist, seed):
    if method != "pca" and len(vectors) >= 4:
        try:
            from umap import UMAP
        except ImportError as exc:
            if method == "umap":
                raise ImportError(f"Check the panel-flowdash[umap] installation: {exc}") from exc
        else:
            reducer = UMAP(
                n_components=2,
                n_neighbors=min(n_neighbors, len(vectors) - 1),
                min_dist=min_dist,
                random_state=seed,
                n_jobs=1,
            )
            return reducer.fit_transform(vectors), "UMAP"
    centered = vectors - vectors.mean(axis=0)
    u, s, _ = np.linalg.svd(centered, full_matrices=False)
    xy = np.zeros((len(vectors), 2))
    xy[:, : min(len(s), 2)] = u[:, :2] * s[:2]
    return xy, "PCA"


def _unused(name, columns):
    while name in columns:
        name = "_" + name
    return name


@dataclass(frozen=True)
class Projection:
    """The fields and caveat a point map needs, independent of global filters."""

    position: tuple[str, str]
    key: str
    note: str


class ProjectedRows(NarwhalsQueryable):
    """Describe the projection on the x column so DeckGL can default from the schema."""

    def __init__(self, frame, projection):
        super().__init__(frame)
        self.projection = projection

    def schema(self):
        """Keep the projection on the x field even when the input also contains lon/lat."""
        schema = super().schema()
        x, _ = self.projection.position
        schema[x] = replace(schema[x], attrs={"projection": self.projection})
        return schema

    def _rewrap(self, result):
        required = {*self.projection.position, self.projection.key}
        if result is self or not required.issubset(result.frame.columns):
            return result
        return ProjectedRows(result.frame, self.projection)

    def apply_filters(self, predicates):
        result, unapplied = super().apply_filters(predicates)
        return self._rewrap(result), unapplied

    def select(self, columns):
        return self._rewrap(super().select(columns))

    def sorted(self, order):
        return self._rewrap(super().sorted(order))


@dataclass
class _CachedProjection:
    source: object
    settings: tuple
    sample: str
    snapshot: pd.DataFrame
    result: ProjectedRows


@register(
    page=False,
    component=True,
    title="Embed and project",
    icon="scatter_plot",
    description=(
        "Explore similar rows with PCA or UMAP. Connect projected to a DeckGL Map for a "
        "datashaded point cloud. Choose a unique row key to link brushes to the original data."
    ),
    summary="Project rows onto an exploratory 2D map with linked selections.",
    tags=["transform"],
    config=_SETTINGS,
    requires=[{"key": "data", "type": "Queryable", "required": True}],
    provides=[{"key": "projected", "type": "Queryable"}],
    default_size={"width": 320, "height": 110},
)
class EmbedAndProject(Viewer):
    """Attach exploratory coordinates and a stable selection key to a sample of rows."""

    columns = param.List(
        item_type=str,
        metadata=_COLUMNS,
        doc="Columns to scale or encode. Leave empty for all columns except the row key.",
    )

    data = param.Parameter(doc="A Queryable or tabular frame.")

    method = param.Selector(
        default="auto",
        objects=["auto", "pca", "umap"],
        doc="Auto uses UMAP when installed, otherwise PCA. Fewer than four rows use PCA.",
    )

    min_dist = param.Number(
        default=0.1, bounds=(0, 1), metadata=_TUNING, doc="UMAP minimum distance."
    )

    n_neighbors = param.Integer(
        default=15, bounds=(2, 200), metadata=_TUNING, doc="UMAP neighborhood size."
    )

    row_key = param.String(
        metadata=_COLUMNS,
        doc="Unique, non-null ID for linking to other views. Leave empty to generate row numbers.",
    )

    sample_size = param.Integer(
        default=10_000,
        bounds=(1, 50_000),
        doc="Maximum rows to project. Larger inputs are sampled.",
    )

    seed = param.Integer(
        default=42, bounds=(0, 2**32 - 1), metadata=_TUNING, doc="Sampling and UMAP random seed."
    )

    text_columns = param.List(
        item_type=str,
        metadata=_COLUMNS,
        doc="Additional or selected columns to embed with model2vec instead of one-hot encoding.",
    )

    _cache = None

    def _sample(self, q):
        # Queryable only guarantees a head limit. Never collect an unbounded remote table.
        eager = isinstance(q, NarwhalsQueryable) and not q.is_lazy
        window = 2 * self.sample_size
        rows = queryable_frame(q, limit=None if eager else window + 1)
        truncated = not eager and len(rows) > window
        total = window if truncated else len(rows)
        key = self.row_key or _unused("row_key", rows.columns)
        columns = self.columns or [c for c in rows.columns if c != key]
        columns = list(dict.fromkeys([*columns, *self.text_columns]))
        if missing := set(columns + ([key] if self.row_key else [])) - set(rows.columns):
            raise ValueError(f"Unknown projection columns: {', '.join(sorted(missing))}.")
        if not columns:
            raise ValueError("Select at least one column to project.")
        if self.row_key:
            ids = rows[key]
            if (
                ids.null_count()
                or (ids.dtype.is_float() and not ids.is_finite().all())
                or ids.n_unique() != len(rows)
            ):
                raise ValueError(
                    f"Row key {key!r} must be unique with no missing or infinite values."
                )
        sample = ""
        if total > self.sample_size:
            indices = np.random.default_rng(self.seed).choice(
                total, self.sample_size, replace=False
            )
            indices.sort()
            rows = rows[indices]
            population = f"the first {total:,}" if truncated else f"{total:,}"
            sample = f" Sampled {len(rows):,} of {population} rows."
        else:
            indices = np.arange(total)
        frame = rows.to_pandas().reset_index(drop=True)
        if not self.row_key:
            frame[key] = indices
        return frame, columns, key, sample

    @param.output(param.Parameter)
    @param.depends("data", *_SETTINGS)
    def projected(self):
        """Return the sampled rows with x, y and a row key, without changing source fields."""
        return self._projected(summary=False)

    def _projected(self, *, summary):
        if self.data is None:
            self._cache = None
            return None
        q = as_queryable(self.data)
        version = getattr(q, "data_version", None)
        settings = (
            version,
            self.row_key,
            tuple(self.columns),
            tuple(self.text_columns),
            self.method,
            self.n_neighbors,
            self.min_dist,
            self.seed,
            self.sample_size,
        )
        cached = self._cache
        # The caption describes the last projection. Only a new output request
        # needs to fetch an unversioned source again to check for changes.
        if (
            cached
            and cached.source is self.data
            and cached.settings == settings
            and (summary or version is not None)
        ):
            return cached.result
        self._cache = None
        frame, columns, key, sample = self._sample(q)
        # Queryable does not require a version token. Compare the bounded snapshot
        # including row order and fields retained for peer brushes instead.
        if (
            cached
            and cached.settings == settings
            and cached.sample == sample
            and frame.equals(cached.snapshot)
        ):
            cached.source = self.data
            self._cache = cached
            return cached.result
        x, y = (_unused(c, frame.columns) for c in ("x", "y"))
        if len(frame):
            vectors = _vectors(frame, columns, self.text_columns)
            xy, method = _project(vectors, self.method, self.n_neighbors, self.min_dist, self.seed)
        else:
            xy, method = np.empty((0, 2)), "No rows"
        note = f"Exploratory ({method}): distances and cluster sizes are not meaningful.{sample}"
        result = ProjectedRows(
            frame.assign(**{x: xy[:, 0], y: xy[:, 1]}), Projection((x, y), key, note)
        )
        self._cache = _CachedProjection(self.data, settings, sample, frame, result)
        return result

    @param.depends("data", *_SETTINGS)
    def _summary(self):
        try:
            result = self._projected(summary=True)
        except (ValueError, TypeError, ImportError, OSError) as exc:
            return error_text(exc)
        return result.projection.note if result is not None else "Waiting for data"

    def __panel__(self):
        """Show how the projection was computed and whether rows were sampled."""
        return text_typography(self._summary, variant="body2")
