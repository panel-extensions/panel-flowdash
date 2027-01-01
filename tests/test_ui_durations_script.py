"""Tests for scripts/ui_durations.py, which merges the UI shards' durations artifacts."""

import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "ui_durations", Path(__file__).parents[1] / "scripts" / "ui_durations.py"
)
ui_durations = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ui_durations)


def _run(directory: Path, os_name: str, shards: dict[int, dict]):
    for shard, durations in shards.items():
        artifact = directory / f"ui_durations_{os_name}_{shard}"
        artifact.mkdir(parents=True)
        (artifact / "ui_durations.json").write_text(json.dumps(durations))
    return directory


def test_a_run_merges_its_shards_of_one_os(tmp_path):
    run = _run(tmp_path, "Linux", {1: {"a::t": 2.0}, 2: {"b::t": 3.0, "bad::t": "x"}})
    _run(tmp_path, "macOS", {1: {"a::t": 9.0}})

    assert ui_durations.read_run(run, "Linux") == {"a::t": 2.0, "b::t": 3.0}


def test_each_test_gets_its_median_over_the_runs_that_timed_it():
    runs = [{"a::t": 1.0, "b::t": 4.0}, {"a::t": 10.0}, {"a::t": 2.0, "b::t": 6.0}]

    assert ui_durations.median_durations(runs) == {"a::t": 2.0, "b::t": 5.0}


def test_merge_writes_the_median_and_refuses_when_nothing_was_timed(tmp_path, capsys):
    first = _run(tmp_path / "1", "Linux", {1: {"a::t": 1.0}})
    second = _run(tmp_path / "2", "Linux", {1: {"a::t": 3.0}})
    out = tmp_path / "durations.json"

    assert ui_durations.main(["merge", str(first), str(second), "-o", str(out)]) == 0
    assert json.loads(out.read_text()) == {"a::t": 2.0}

    assert ui_durations.main(["merge", str(tmp_path / "none"), "-o", str(out)]) == 1
    assert "No ui_durations_Linux_* artifacts" in capsys.readouterr().err


def test_a_fallback_file_keeps_the_times_of_tests_no_run_timed(tmp_path):
    run = _run(tmp_path / "1", "Linux", {1: {"a::t": 1.0}})
    fallback = tmp_path / "committed.json"
    fallback.write_text(json.dumps({"a::t": 9.0, "new::t": 40.0}))
    out = tmp_path / "durations.json"

    assert ui_durations.main(["merge", str(run), "--fallback", str(fallback), "-o", str(out)]) == 0
    assert json.loads(out.read_text()) == {"a::t": 1.0, "new::t": 40.0}
