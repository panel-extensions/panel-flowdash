"""Tests for duration-weighted UI test sharding in tests/conftest.py."""

from types import SimpleNamespace

import pytest

from tests.conftest import _DurationRecorder, _load_durations, _partition_shards, _select_shard


def _item(nodeid: str, group: str | None = None):
    marker = pytest.mark.xdist_group(group).mark if group is not None else None
    return SimpleNamespace(
        nodeid=nodeid,
        get_closest_marker=lambda name: marker if name == "xdist_group" else None,
    )


def test_partition_without_durations_interleaves_and_keeps_groups_together():
    items = [
        _item("a::t1"),
        _item("a::t2", group="shared"),
        _item("a::t3"),
        _item("a::t4", group="shared"),
        _item("a::t5"),
        _item("a::t6"),
    ]
    shards = _partition_shards(items, count=3, durations={})
    all_nodeids = [it.nodeid for shard in shards for it in shard]
    assert sorted(all_nodeids) == sorted(it.nodeid for it in items)
    # Both members of the xdist_group land in the same shard in original order.
    shared_shards = [
        [it.nodeid for it in shard if it.nodeid in ("a::t2", "a::t4")] for shard in shards
    ]
    assert ["a::t2", "a::t4"] in shared_shards
    assert sum(bool(s) for s in shared_shards) == 1


def test_partition_with_durations_balances_skewed_tests_and_orders_heaviest_first():
    items = [
        _item("slow::a"),
        _item("slow::b"),
        _item("med::a"),
        _item("med::b"),
        _item("med::c"),
        _item("fast::a"),
        _item("fast::b"),
        _item("fast::c"),
    ]
    durations = {
        "slow::a": 60.0,
        "slow::b": 55.0,
        "med::a": 25.0,
        "med::b": 25.0,
        "med::c": 20.0,
        "fast::a": 5.0,
        "fast::b": 5.0,
        "fast::c": 5.0,
    }
    shards = _partition_shards(items, count=3, durations=durations)
    loads = [sum(durations[it.nodeid] for it in shard) for shard in shards]
    # Total is 200s across 3 shards (~66.7s each); LPT should stay within a few seconds.
    assert max(loads) - min(loads) <= 10.0, loads
    # Every shard schedules its heaviest items first to avoid xdist worker tails.
    for shard in shards:
        weights = [durations[it.nodeid] for it in shard]
        assert weights == sorted(weights, reverse=True)


def test_partition_keeps_xdist_group_together_and_accounts_for_group_weight():
    items = [
        _item("ex::t1", group="example"),
        _item("ex::t2", group="example"),
        _item("ex::t3", group="example"),
        _item("other::a"),
        _item("other::b"),
        _item("other::c"),
    ]
    durations = {
        "ex::t1": 10.0,
        "ex::t2": 10.0,
        "ex::t3": 10.0,
        "other::a": 15.0,
        "other::b": 15.0,
        "other::c": 10.0,
    }
    shards = _partition_shards(items, count=2, durations=durations)
    group_shards = [
        [it.nodeid for it in shard if it.nodeid.startswith("ex::")] for shard in shards
    ]
    assert ["ex::t1", "ex::t2", "ex::t3"] in group_shards
    loads = [sum(durations[it.nodeid] for it in shard) for shard in shards]
    assert loads == [40.0, 30.0] or loads == [30.0, 40.0]


def test_partition_assigns_unknown_items_median_weight_deterministically():
    items = [_item(f"t::{i}") for i in range(9)]
    durations = {"t::0": 20.0, "t::1": 4.0, "t::2": 6.0}
    first = _partition_shards(items, count=3, durations=durations)
    second = _partition_shards(items, count=3, durations=durations)
    assert [[i.nodeid for i in s] for s in first] == [[i.nodeid for i in s] for s in second]
    assert sorted(i.nodeid for s in first for i in s) == sorted(i.nodeid for i in items)
    # The 6 unknown tests (median=6.0) balance out t::0 (20.0), so the shard with t::0
    # gets fewer tests than the other two shards.
    counts = [len(s) for s in first]
    assert min(counts) < max(counts), counts


def test_partition_uses_explicit_default_duration_when_present():
    items = [_item(f"t::{i}") for i in range(6)]
    # Only the slow test is recorded explicitly; __default__ gives the typical test weight.
    durations = {"__default__": 5.0, "t::0": 25.0}
    shards = _partition_shards(items, count=2, durations=durations)
    # t::0 (25s) should be balanced against the five 5s unknown tests (25s).
    counts = sorted(len(s) for s in shards)
    assert counts == [1, 5], counts


def test_select_shard_rejects_bad_spec():
    class _Config:
        def __init__(self, shard):
            self._shard = shard

        def getoption(self, name, default=None):
            return self._shard if name == "--shard" else default

    with pytest.raises(pytest.UsageError, match="expects I/N"):
        _select_shard(_Config("bad"), [])
    with pytest.raises(pytest.UsageError, match="between 1 and 3"):
        _select_shard(_Config("4/3"), [])
    with pytest.raises(pytest.UsageError, match="between 1 and 3"):
        _select_shard(_Config("0/3"), [])


def test_duration_recorder_merges_phases_and_load_durations_reads_it(tmp_path):
    out = tmp_path / "durations.json"
    recorder = _DurationRecorder(str(out))
    for nodeid, when, dur in [
        ("a::t1", "setup", 0.5),
        ("a::t1", "call", 3.25),
        ("a::t1", "teardown", 0.25),
        ("a::t2", "call", 1.5),
    ]:
        recorder.pytest_runtest_logreport(SimpleNamespace(nodeid=nodeid, when=when, duration=dur))
    session = SimpleNamespace(config=SimpleNamespace())
    recorder.pytest_sessionfinish(session, 0)

    class _Config:
        def getoption(self, name, default=None):
            return str(out) if name == "--durations-file" else default

    loaded = _load_durations(_Config())
    assert loaded == {"a::t1": 4.0, "a::t2": 1.5}
