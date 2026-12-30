"""Reuse only public, unchanged node outputs, never a session's copy."""

import gc
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from panel_flowdash import _output_cache, share_data
from panel_flowdash._output_cache import cached_output
from panel_flowdash.global_filters import column_options
from panel_flowdash.queryable import NarwhalsQueryable
from panel_flowdash.util import ResultCache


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


def test_cache_releases_old_outputs_and_bypasses_large_results(monkeypatch):
    monkeypatch.setattr(_output_cache, "_cache", ResultCache(2))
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
    monkeypatch.setattr(_output_cache, "_cache", ResultCache(2))
    calls = []

    @cached_output
    def cities(rows):
        calls.append(rows.city[0])
        return rows.city.tolist()

    original = public_rows(b"London")
    assert cities(original) == ["London"]
    public_rows(b"Berlin")
    gc.collect()
    assert cities(original) == ["London"]
    assert calls == ["London", "London"]


def test_concurrent_sessions_get_independent_frames():
    def visit(user):
        frame = public_rows(b"London")
        original = frame.city[0]
        frame.iloc[0, 0] = user
        return original

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(visit, map(str, range(16)))) == ["London"] * 16
