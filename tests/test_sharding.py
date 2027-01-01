"""Tests for duration-weighted UI sharding, module-scoped server fixtures, and FLAKY_UI_TESTS."""

import ast
import importlib.util
import inspect
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from panel.io.state import state

from tests.conftest import (
    _PERSISTENT_SERVERS,
    FLAKY_UI_TESTS,
    _DurationRecorder,
    _load_durations,
    _partition_shards,
    _select_shard,
    server_cleanup,
)
from tests.ui.util import ModuleServer, serve_component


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


def _unit_durations():
    path = Path(__file__).parent.parent / "scripts" / "unit_durations.py"
    spec = importlib.util.spec_from_file_location("unit_durations", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_shards(folder: Path, *shards: object) -> None:
    for i, data in enumerate(shards):
        (folder / f"shard{i}").mkdir()
        (folder / f"shard{i}" / "unit_durations.json").write_text(json.dumps(data))


def test_unit_durations_lists_slow_tests_and_shares_a_default(tmp_path):
    _write_shards(tmp_path, {"a::slow": 2.0, "a::fast": 0.1}, {"b::fast": 0.3, "b::slow": 0.5})
    out = tmp_path / "durations.json"
    assert _unit_durations().merge(tmp_path, out) == 2
    assert json.loads(out.read_text()) == {"__default__": 0.2, "a::slow": 2.0, "b::slow": 0.5}


def test_unit_durations_default_never_rounds_to_zero(tmp_path):
    # conftest ignores a __default__ of 0 and would weigh unknown tests like slow ones.
    _write_shards(tmp_path, {"a::instant": 0.0001, "a::slow": 3.0})
    out = tmp_path / "durations.json"
    module = _unit_durations()
    module.merge(tmp_path, out)
    assert json.loads(out.read_text())["__default__"] == module.MIN_DEFAULT > 0


@pytest.mark.parametrize(
    "data",
    [[1.0], {"t": True}, {"t": "1"}, {"t": None}, {"t": -1.0}, {"t": math.inf}, {"t": math.nan}],
    ids=["list", "bool", "str", "null", "negative", "inf", "nan"],
)
def test_unit_durations_rejects_invalid_files(tmp_path, data):
    _write_shards(tmp_path, data)
    out = tmp_path / "durations.json"
    with pytest.raises(ValueError):
        _unit_durations().merge(tmp_path, out)
    assert not out.exists()


def test_unit_durations_cli_reports_usage_and_empty_folders(tmp_path, capsys):
    module = _unit_durations()
    with pytest.raises(SystemExit) as exc:
        module.main([])
    assert exc.value.code == 2
    assert "folder" in capsys.readouterr().err
    with pytest.raises(SystemExit, match=r"No \*/unit_durations\.json"):
        module.main([str(tmp_path)])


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


def _options(**options):
    return SimpleNamespace(getoption=lambda name, default=None: options.get(name, default))


def test_the_whole_ui_suite_runs_its_heaviest_groups_first(tmp_path):
    durations = tmp_path / "durations.json"
    durations.write_text(
        json.dumps({"a::fast": 1, "b::grouped1": 20, "b::grouped2": 20, "c::slow": 30})
    )
    items = [
        _item("a::fast"),
        _item("b::grouped1", group="b"),
        _item("c::slow"),
        _item("b::grouped2", group="b"),
    ]
    config = _options(**{"--shard": None, "--ui": True, "--durations-file": str(durations)})

    _select_shard(config, items)

    assert [item.nodeid for item in items] == ["b::grouped1", "b::grouped2", "c::slow", "a::fast"]


def test_the_unit_suite_keeps_its_collection_order(tmp_path):
    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({"a::fast": 1, "c::slow": 30}))
    items = [_item("a::fast"), _item("c::slow")]
    config = _options(**{"--shard": None, "--ui": False, "--durations-file": str(durations)})

    _select_shard(config, items)

    assert [item.nodeid for item in items] == ["a::fast", "c::slow"]


@pytest.mark.parametrize("suffix", ["", "@header_narrow", "@tests.ui.test_ui_asset_pages"])
def test_duration_recorder_uses_the_collected_nodeid(tmp_path, suffix):
    """Keep @ in parameter IDs but drop any group that xdist appends after collection."""
    out = tmp_path / "durations.json"
    recorder = _DurationRecorder(str(out))
    nodeid = "test_ui.py::test_user[me@example.org]"
    recorder.pytest_runtest_logreport(
        SimpleNamespace(nodeid=nodeid + suffix, when="call", duration=2.5)
    )
    recorder.pytest_sessionfinish(None, 0)

    assert json.loads(out.read_text(encoding="utf-8")) == {nodeid: 2.5}


def test_duration_recorder_writes_fresh_file_and_drops_stale_keys(tmp_path):
    """Recording durations writes a fresh file so renamed or deleted tests do not accumulate."""
    out = tmp_path / "durations.json"
    out.write_text('{"stale::removed_test": 99.0}\n', encoding="utf-8")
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


def test_module_server_reuses_the_port_but_not_the_test_app():
    server = ModuleServer()
    server.base_url = "http://127.0.0.1:1234"
    page = Mock()
    store = {}
    with server.for_page(page):
        messages, port = serve_component(page, {"/": lambda: store}, suffix="/admin", wait=False)
        assert port == 1234
        page.goto.assert_called_once_with(
            f"{server.base_url}/admin", wait_until="domcontentloaded"
        )
        event, handler = page.on.call_args.args
        assert event == "console"
        # Older Playwright versions attach attributes to the handler.
        assert inspect.isfunction(handler)
        handler("loaded")
        assert messages == ["loaded"]
        assert server.create() is store

    with server.for_page(Mock()) as other:
        assert server.create() is None
        editor = object()
        _, other_port = serve_component(other, editor, wait=False)
        assert other_port == port
        assert server.create() is editor


@pytest.mark.parametrize("options", [{"prefix": "/dash"}, {"subpaths": False}])
def test_module_server_leaves_custom_server_options_to_panel(monkeypatch, options):
    start = Mock(return_value=([], 4321))
    monkeypatch.setattr("tests.ui.util._serve_component", start)
    server = ModuleServer()
    editor = object()
    with server.for_page(Mock()) as page:
        _, port = serve_component(page, editor, wait=False, **options)
        assert port == 4321
        start.assert_called_once_with(page, editor, suffix="", wait=False, **options)
        assert server.create() is None


def test_server_cleanup_preserves_persistent_servers_and_stops_transient_ones():
    """Module-scoped servers registered in _PERSISTENT_SERVERS survive function-scoped server_cleanup."""
    stopped = []

    class _FakeServer:
        def __init__(self, sid):
            self.sid = sid

        def stop(self):
            stopped.append(("server", self.sid))

    class _FakeThread:
        def __init__(self, sid):
            self.sid = sid

        def stop(self):
            stopped.append(("thread", self.sid))

    keep_id = "persistent-test-server"
    drop_id = "transient-test-server"
    keep_server = (_FakeServer(keep_id), None, None)
    keep_thread = _FakeThread(keep_id)
    drop_server = (_FakeServer(drop_id), None, None)
    drop_thread = _FakeThread(drop_id)

    _PERSISTENT_SERVERS.add(keep_id)
    state._servers[keep_id] = keep_server
    state._threads[keep_id] = keep_thread
    state._servers[drop_id] = drop_server
    state._threads[drop_id] = drop_thread
    try:
        gen = server_cleanup.__wrapped__()
        next(gen)
        with pytest.raises(StopIteration):
            next(gen)

        assert state._servers.get(keep_id) is keep_server
        assert state._threads.get(keep_id) is keep_thread
        assert drop_id not in state._servers
        assert drop_id not in state._threads
        assert ("server", keep_id) not in stopped
        assert ("thread", keep_id) not in stopped
    finally:
        _PERSISTENT_SERVERS.discard(keep_id)
        state._servers.pop(keep_id, None)
        state._threads.pop(keep_id, None)
        state._servers.pop(drop_id, None)
        state._threads.pop(drop_id, None)


def test_flaky_ui_tests_all_exist():
    """Every entry in FLAKY_UI_TESTS resolves to a test function in its file."""
    root = Path(__file__).resolve().parent.parent
    missing = []
    for nodeid in sorted(FLAKY_UI_TESTS):
        rel_path, test_name = nodeid.split("::", 1)
        path = root / rel_path
        if not path.is_file():
            missing.append(nodeid)
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        defs = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if test_name not in defs:
            missing.append(nodeid)
    assert not missing, f"Stale FLAKY_UI_TESTS entries: {missing}"
