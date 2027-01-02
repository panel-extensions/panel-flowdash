"""Reuse only public, unchanged node outputs, never a session's copy."""

import pickle
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from panel_flowdash import _output_cache, cached_output, share_data
from panel_flowdash.global_filters import column_options
from panel_flowdash.queryable import NarwhalsQueryable
from tests._helpers.collect import collect_garbage


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(_output_cache, "_cache", OrderedDict())


@cached_output
def public_rows(contents):
    return pd.DataFrame({"city": contents.decode().split(",")})


def test_source_version_component_and_config():
    calls = []

    def read(data, setting):
        calls.append((data, setting))
        return pd.DataFrame({"value": [data.decode(), str(setting)]})

    first, second = cached_output(read), cached_output(read)
    edited = first(b"one", (True,))
    edited.iloc[0, 0] = "edited"
    assert first(b"one", (True,)).value.tolist() == ["one", "(True,)"]
    assert len(calls) == 1
    assert first(b"two", (True,)).value[0] == "two"
    assert first(b"one", (1,)).value[1] == "(1,)"
    second(b"one", (True,))
    assert len(calls) == 4


@pytest.mark.parametrize("setting", [["TX"], {"state": "TX"}, "x" * 1024])
def test_unsupported_settings_bypass_reuse(setting):
    calls = []

    @cached_output
    def read(data, config):
        calls.append(config)
        return data

    assert read(b"a", setting) == read(b"a", setting) == b"a"
    assert calls == [setting, setting]


@pytest.mark.parametrize("args, kwargs", [((), {}), ((b"a",), {"x": 1})])
def test_implicit_or_keyword_settings_bypass_reuse(args, kwargs):
    calls = []

    @cached_output
    def read(data=b"a", x=1):
        calls.append((data, x))
        return data

    assert read(*args, **kwargs) == read(*args, **kwargs) == b"a"
    assert len(calls) == 2


def test_signed_zero_settings_are_distinct():
    @cached_output
    def read(data, setting):
        return setting.hex()

    assert read(b"a", -0.0) != read(b"a", 0.0)


@pytest.mark.parametrize("as_frame", [False, True])
def test_unpicklable_output_is_returned_uncached(as_frame):
    def local():
        return "local"

    result = pd.DataFrame({"fn": [local]}) if as_frame else local

    @cached_output
    def read(data):
        return result

    assert read(b"a") is result
    assert not _output_cache._cache


def test_nested_mutable_results_are_private_on_misses_and_hits():
    calls = []

    @cached_output
    def read(data):
        calls.append(data)
        return {"cities": [["London"]]}

    for _ in range(3):
        result = read(b"a")
        assert result == {"cities": [["London"]]}
        result["cities"][0].clear()
    assert calls == [b"a"]


@pytest.mark.parametrize("declared", [False, True])
def test_private_frames_cannot_seed_or_read_public_results(declared):
    """Neither ordinary rows nor a separate map sharing declaration opt into node caching."""
    calls = []

    @cached_output
    def cities(rows):
        calls.append(rows.city.tolist())
        return rows[["city"]]

    for city in ["Berlin", "Reno", "Berlin"]:
        private = pd.DataFrame({"city": [city]})
        if declared:
            share_data(private, "map")
        assert cities(private).city.tolist() == [city]
    assert calls == [["Berlin"], ["Reno"], ["Berlin"]]


def test_user_edits_cannot_poison_cold_or_warm_outputs():
    @cached_output
    def names(frame):
        return frame.city.tolist()

    alice = public_rows(b"Berlin")
    alice.iloc[0, 0] = "Alice only"
    assert names(alice) == ["Alice only"]
    bob = public_rows(b"Berlin")
    assert names(bob) == ["Berlin"]
    bob.iloc[0, 0] = "Bob only"
    assert names(bob) == ["Bob only"]
    assert names(public_rows(b"Berlin")) == ["Berlin"]


def test_session_metadata_bypasses_cache():
    @cached_output
    def attrs(frame):
        return list(frame.attrs)

    rows = public_rows(b"London")
    rows.attrs["private"] = lambda: None
    assert attrs(rows) == ["private"]
    assert attrs(public_rows(b"London")) == []


def test_active_ancestors_outlive_changing_filters(monkeypatch):
    monkeypatch.setattr(_output_cache, "_MAX_ENTRIES", 5)
    reads = []

    @cached_output
    def read(data):
        reads.append(data)
        return pd.DataFrame({"value": range(20)})

    @cached_output
    def select(frame, start):
        return frame.iloc[start:]

    @cached_output
    def count(frame):
        return len(frame)

    root = read(b"source")
    for start in range(16):
        assert count(select(root, start)) == 20 - start
    assert read(b"source").equals(root)
    assert reads == [b"source"]
    for _, source, _ in _output_cache._cache:
        if isinstance(source, _output_cache._Snapshot):
            assert _output_cache._cache[source.key] is source


def test_filter_options_reuse_only_unchanged_columns(monkeypatch):
    calls = []
    distinct = NarwhalsQueryable.distinct_values

    def record(self, column, limit):
        calls.append(column)
        return distinct(self, column, limit)

    monkeypatch.setattr(NarwhalsQueryable, "distinct_values", record)
    cities = b"Berlin,Reno"
    column_options([public_rows(cities)], "city").clear()
    rows = public_rows(cities)
    assert column_options([rows], "city") == ["Berlin", "Reno"]
    assert calls == ["city"]
    rows.iloc[1, 0] = "Seoul"
    assert column_options([rows], "city") == ["Berlin", "Seoul"]
    assert column_options([public_rows(cities)], "city") == ["Berlin", "Reno"]


@pytest.mark.parametrize("limit", ["entries", "bytes"])
def test_cache_releases_old_outputs_and_bypasses_large_results(monkeypatch, limit):
    if limit == "entries":
        monkeypatch.setattr(_output_cache, "_MAX_ENTRIES", 2)
    else:
        size = len(pickle.dumps(b"a", protocol=5))
        monkeypatch.setattr(_output_cache, "_MAX_CACHE_BYTES", 2 * size)
    calls = []

    @cached_output
    def read(data):
        calls.append(data)
        return data

    for value in (b"a", b"b", b"a", b"c", b"b"):
        assert read(value) == value
    assert calls == [b"a", b"b", b"c", b"b"]
    monkeypatch.setattr(_output_cache, "_MAX_BYTES", 4)
    assert read(b"large") == read(b"large") == b"large"
    assert calls[-2:] == [b"large", b"large"]


def test_expired_input_cannot_hit_a_derived_entry(monkeypatch):
    monkeypatch.setattr(_output_cache, "_MAX_ENTRIES", 2)
    calls = []

    @cached_output
    def cities(rows):
        calls.append(rows.city[0])
        return rows.city.tolist()

    original = public_rows(b"London")
    assert cities(original) == ["London"]
    public_rows(b"Berlin")
    public_rows(b"Reno")
    collect_garbage()
    assert all(isinstance(source, bytes) for _, source, _ in _output_cache._cache)
    assert cities(original) == ["London"]
    assert calls == ["London", "London"]


def test_parent_evicted_during_computation_does_not_leave_an_orphan(monkeypatch):
    monkeypatch.setattr(_output_cache, "_MAX_ENTRIES", 1)

    @cached_output
    def cities(rows):
        public_rows(b"Berlin")
        return rows.city.tolist()

    assert cities(public_rows(b"London")) == ["London"]
    assert all(isinstance(source, bytes) for _, source, _ in _output_cache._cache)


def test_concurrent_sessions_get_independent_frames():
    def visit(user):
        frame = public_rows(b"London")
        original = frame.city[0]
        frame.iloc[0, 0] = user
        return original

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(visit, map(str, range(16)))) == ["London"] * 16
