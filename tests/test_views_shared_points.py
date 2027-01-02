"""Point maps over data declared with share_data share one copy of the resident columns."""

from __future__ import annotations

import gc
import runpy
import threading
import weakref
from concurrent.futures import Future

import duckdb
import numpy as np
import pandas as pd
import pytest

from panel_flowdash import Predicate, Selection, share_data
from panel_flowdash.queryable import NarwhalsQueryable, shared_key
from panel_flowdash.views.deckgl import DeckGL

pytest.importorskip("datashader_rs")
pytest.importorskip("panel_deckgl")

from panel_flowdash.views import _points
from tests._helpers.collect import collect_garbage


def _frame():
    return pd.DataFrame(
        {
            "state": ["TX", "TX", "CA", "NY"],
            "lon": [-97.7, -96.8, -118.2, -74.0],
            "lat": [30.3, 32.8, 34.1, 40.7],
            "capacity": [100.0, 200.0, 150.0, 80.0],
            "owner": ["alice", "bob", "alice", "bob"],
        }
    )


def _relation(key=None, where=""):
    """A new connection and relation, as each session's source node makes."""
    relation = duckdb.connect().from_df(_frame())
    if where:
        relation = relation.filter(where)
    return relation if key is None else share_data(relation, key)


@pytest.fixture
def spec(monkeypatch):
    monkeypatch.setattr(_points, "_layer_module", lambda _: "data:text/javascript,")
    layer = {
        "@@type": "DatashaderLayer",
        "getPosition": "@@=[lon, lat]",
        "category": "state",
        "selectionFields": ["capacity"],
        "mode": "server",
    }
    return {"layers": [layer]}


@pytest.fixture(autouse=True)
def store(monkeypatch):
    store = _points._PointStore()
    monkeypatch.setattr(_points, "_store", store)
    return store


def _map(data, spec):
    view = DeckGL(data=data, spec=spec)
    assert not view._error, view._error
    return view


def _released(store):
    collect_garbage()
    return not store._live and store.reserved == 0


def test_sessions_on_the_same_declared_data_share_one_copy(spec, store):
    first = _map(_relation(("ais", 1)), spec)
    second = _map(_relation(("ais", 1)), spec)
    assert first._points.data.points is second._points.data.points
    assert first._points.data is not second._points.data
    assert store.reserved > 0 and len(store._live) == 1


def test_selections_stay_with_each_map(spec):
    first = _map(_relation(("ais", 1)), spec)
    second = _map(_relation(("ais", 1)), spec)
    brush = Selection((Predicate("state", "in", ("TX",)),), "map")
    first.__flowdash_apply_selections__([brush])
    assert first._points.data.mask.to_indices().tolist() == [0, 1]
    assert second._points.data.mask is None and not second._points.data.cache


def test_undeclared_data_is_never_shared(spec, store):
    frame = _frame()
    first, second = _map(frame, spec), _map(frame, spec)
    assert first._points.data.points is not second._points.data.points
    assert not store._live and store.reserved == 0


@pytest.mark.parametrize(
    "change",
    [
        # Per-user data declared with its user, e.g. a view filtered to that user's rows.
        lambda spec: (_relation(("ais", "bob"), "owner = 'bob'"), spec),
        # A new version of the data, e.g. after a refresh or upload.
        lambda spec: (_relation(("ais", 2)), spec),
        # Other columns, layer options or positions.
        lambda spec: (_relation(("ais", "alice")), _layer(spec, selectionFields=[])),
        lambda spec: (_relation(("ais", "alice")), _layer(spec, mode="resident")),
        lambda spec: (_relation(("ais", "alice")), _layer(spec, category=None)),
        lambda spec: (_relation(("ais", "alice")), _layer(spec, getPosition="@@=[lat, lon]")),
    ],
)
def test_different_visibility_version_or_layer_is_not_shared(spec, change):
    alice = _map(_relation(("ais", "alice"), "owner = 'alice'"), spec)
    other = _map(*change(spec))
    assert alice._points.data.points is not other._points.data.points


def _layer(spec, **options):
    layer = {**spec["layers"][0], **options}
    return {"layers": [{k: v for k, v in layer.items() if v is not None}]}


def test_users_with_different_rows_never_see_each_others_points(spec):
    alice = _map(_relation(("ais", "alice"), "owner = 'alice'"), spec)
    bob = _map(_relation(("ais", "bob"), "owner = 'bob'"), spec)
    again = _map(_relation(("ais", "alice"), "owner = 'alice'"), spec)
    assert alice._points.data.length == bob._points.data.length == 2
    assert alice._points.data.points is again._points.data.points
    assert alice._points.data.points is not bob._points.data.points
    lon = bob._points.data.columns["lon"].tolist()
    assert lon == [-96.8, -74.0]


def test_global_filters_are_part_of_the_key(spec):
    texas = Predicate("state", "in", ("TX",))
    views = []
    for predicate in (texas, texas, Predicate("state", "in", ("CA",)), None):
        view = _map(_relation(("ais", 1)), spec)
        if predicate is not None:
            view.__flowdash_apply_filters__({"state": predicate})
        views.append(view._points.data)
    assert [len(v.frame) for v in views] == [2, 2, 1, 4]
    assert views[0].points is views[1].points
    assert len({id(v.points) for v in views}) == 3


def test_equal_filter_values_of_different_types_are_kept_apart(spec):
    first = _map(_relation(("ais", 1)), spec)
    first.__flowdash_apply_filters__({"capacity": Predicate("capacity", "ge", (True,))})
    second = _map(_relation(("ais", 1)), spec)
    second.__flowdash_apply_filters__({"capacity": Predicate("capacity", "ge", (1,))})
    assert first._points.data.points is not second._points.data.points


def test_columns_are_released_with_the_last_map(spec, store):
    first = _map(_relation(("ais", 1)), spec)
    second = _map(_relation(("ais", 1)), spec)
    points = weakref.ref(first._points.data.points)
    first.data = None
    assert points() is not None and store.reserved > 0
    second.data = None
    del first, second
    assert _released(store) and points() is None


def test_a_new_version_builds_again_and_the_old_one_is_released(spec, store):
    view = _map(_relation(("ais", 1)), spec)
    old = weakref.ref(view._points.data.points)
    view.data = _relation(("ais", 2))
    assert not view._error and view._points.data.points is not old()
    collect_garbage()
    assert old() is None and len(store._live) == 1


def test_concurrent_first_loads_build_once(monkeypatch, spec, store):
    builds = []
    started = threading.Event()
    release = threading.Event()
    build = _points.PointColumns.__init__

    def slow(self, *args, **kwargs):
        builds.append(threading.get_ident())
        started.set()
        release.wait(5)
        build(self, *args, **kwargs)

    monkeypatch.setattr(_points.PointColumns, "__init__", slow)
    relations = [_relation(("ais", 1)) for _ in range(4)]
    views = [None] * 4

    def open_map(i):
        views[i] = DeckGL(data=relations[i], spec=spec)

    threads = [threading.Thread(target=open_map, args=(i,)) for i in range(4)]
    threads[0].start()
    assert started.wait(5)
    for thread in threads[1:]:
        thread.start()
    release.set()
    for thread in threads:
        thread.join(10)
    assert len(builds) == 1
    assert all(not v._error for v in views)
    assert len({id(v._points.data.points) for v in views}) == 1
    assert not store._building


def test_a_failed_build_reaches_every_waiter_and_is_tried_again(monkeypatch, spec, store):
    monkeypatch.setattr(_points, "_COLUMN_BYTES", 50)
    assert "memory cap" in DeckGL(data=_relation(("ais", 1)), spec=spec)._error
    assert not store._building and store.reserved == 0
    monkeypatch.setattr(_points, "_COLUMN_BYTES", 4 << 30)
    assert not DeckGL(data=_relation(("ais", 1)), spec=spec)._error


def test_shared_columns_stay_within_one_budget(monkeypatch, spec, store):
    # Four rows of three float64 columns and a DuckDB string column, counted as 8 bytes.
    monkeypatch.setenv("FLOWDASH_DATASHADER_MAX_BYTES", "150")
    first = _map(_relation(("ais", 1)), spec)
    assert store.reserved == 128
    error = DeckGL(data=_relation(("ais", 2)), spec=spec)._error
    assert "maps already open fill the memory cap" in error
    # Undeclared data keeps its own budget.
    assert not DeckGL(data=_relation(), spec=spec)._error
    first.data = None
    del first
    assert not DeckGL(data=_relation(("ais", 2)), spec=spec)._error


def test_shared_columns_are_read_only(spec):
    data = _map(_relation(("ais", 1)), spec)._points.data
    with pytest.raises(ValueError, match="read-only"):
        data.columns["lon"][0] = 0
    with pytest.raises(TypeError):
        data.columns["extra"] = np.zeros(4)
    with pytest.raises(AttributeError):
        data.points.key = "state"
    with pytest.raises(AttributeError):
        data.key = "state"


def test_share_data_declarations():
    relation = _relation(("ais", 1))
    assert shared_key(relation) == (__file__, ("ais", 1))
    assert shared_key(NarwhalsQueryable(relation)) == (__file__, ("ais", 1))
    assert shared_key(relation.filter("lon < 0")) is None
    assert shared_key(_frame()) is None
    frame = share_data(_frame(), "frame")
    assert shared_key(frame) == (__file__, "frame")
    with pytest.raises(TypeError):
        share_data(_frame(), ["unhashable"])
    with pytest.raises(TypeError, match="cannot be declared shared"):
        share_data((1, 2), "tuple")
    declared = shared_key.__globals__["_shared_keys"]
    idents = {id(frame), id(relation)}
    assert idents <= declared.keys()
    del frame, relation
    collect_garbage()
    assert not idents & declared.keys()


def test_equal_keys_declared_by_different_projects_are_not_shared(spec, tmp_path):
    declare = {}
    for project in ("harbour", "fleet", "harbour"):
        source = tmp_path / project / "Sources" / "ais.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(
            "from panel_flowdash import share_data\n\n"
            "def positions(data):\n"
            "    return share_data(data, ('positions', 1))\n"
        )
        declare.setdefault(project, []).append(runpy.run_path(str(source))["positions"])
    harbour, again = (_map(f(_relation()), spec) for f in declare["harbour"])
    fleet = _map(declare["fleet"][0](_relation()), spec)
    assert harbour._points.data.points is again._points.data.points
    assert harbour._points.data.points is not fleet._points.data.points


class _Cyclic:
    def __init__(self):
        self.cycle = self


def _returns(target, timeout=5):
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    return not thread.is_alive()


@pytest.fixture
def no_gc():
    gc.collect()
    gc.disable()
    yield
    gc.enable()


def test_columns_collected_while_the_store_is_locked_are_released(monkeypatch, store, no_gc):
    def build(nbytes):
        def build(reserve):
            reserve(nbytes)
            return _Cyclic()

        return build

    # A closed map's columns, left for the cycle collector.
    store.get("closed", build(10), 100)
    assert store.reserved == 10 and store._live
    # The collector runs in an allocation the store makes while it holds its lock.
    monkeypatch.setattr(_points, "Future", lambda: (gc.collect(), Future())[1])
    opened = []
    assert _returns(lambda: opened.append(store.get("open", build(20), 100)))
    assert list(store._live) == ["open"] and store.reserved == 20


def test_data_collected_while_declaring_is_forgotten(monkeypatch, no_gc):
    from panel_flowdash import queryable

    class Collecting(dict):
        def __setitem__(self, key, value):
            gc.collect()
            super().__setitem__(key, value)

    declared = Collecting(queryable._shared_keys)
    monkeypatch.setattr(queryable, "_shared_keys", declared)
    stale = share_data(_Cyclic(), "stale")
    del stale
    fresh = []
    assert _returns(lambda: fresh.append(share_data(_Cyclic(), "fresh")))
    assert shared_key(fresh[0]) == (__file__, "fresh")
    assert all(ref() is not None for ref, _ in declared.values())
