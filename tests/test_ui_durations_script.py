"""Tests for scripts/ui_durations.py, which merges the UI shards' durations artifacts."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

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


@pytest.mark.parametrize(
    "content",
    [
        '{"bad::t": ',
        "[]",
        '{"bad::t": true}',
        '{"bad::t": Infinity}',
        '{"bad::t": NaN}',
        '{"bad::t": -1}',
        '{"bad::t": "1"}',
    ],
    ids=["truncated", "not-a-mapping", "bool", "infinity", "nan", "negative", "string"],
)
def test_a_malformed_artifact_is_skipped_without_losing_the_other_shards(tmp_path, content):
    run = _run(tmp_path, "Linux", {1: {"a::t": 2.0}})
    bad = tmp_path / "ui_durations_Linux_2"
    bad.mkdir()
    (bad / "ui_durations.json").write_text(content)

    assert ui_durations.read_run(run, "Linux") == {"a::t": 2.0}


def test_a_malformed_fallback_keeps_only_its_valid_times(tmp_path):
    run = _run(tmp_path / "1", "Linux", {1: {"a::t": 1.0}})
    fallback = tmp_path / "committed.json"
    fallback.write_text('{"inf::t": Infinity, "flag::t": true, "new::t": 40.0}')
    out = tmp_path / "durations.json"

    assert ui_durations.main(["merge", str(run), "--fallback", str(fallback), "-o", str(out)]) == 0
    assert json.loads(out.read_text()) == {"a::t": 1.0, "new::t": 40.0}


def test_prefix_selects_other_durations_artifacts(tmp_path):
    run = tmp_path / "1"
    for name, seconds in (("ui_durations_Linux_1", 1.0), ("ui_perf_Linux_1", 7.0)):
        (run / name).mkdir(parents=True)
        (run / name / "d.json").write_text(json.dumps({"a::t": seconds}))
    out = tmp_path / "durations.json"

    assert ui_durations.main(["merge", str(run), "--prefix", "ui_perf_", "-o", str(out)]) == 0
    assert json.loads(out.read_text()) == {"a::t": 7.0}


def _fake_gh(monkeypatch, runs: dict[int, dict | None]):
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("run", "list"):
            return json.dumps([{"databaseId": run_id} for run_id in runs])
        run_id = int(args[2])
        target = Path(args[args.index("--dir") + 1])
        if runs[run_id] is None:
            raise subprocess.CalledProcessError(1, ["gh", *args])
        _run(target, "Linux", {1: runs[run_id]})
        return ""

    monkeypatch.setattr(ui_durations, "_gh", gh)
    return calls


def test_fetch_skips_runs_without_artifacts_and_stops_at_count(tmp_path, monkeypatch):
    calls = _fake_gh(monkeypatch, {1: {"a::t": 1.0}, 2: None, 3: {"a::t": 3.0}, 4: {"a::t": 9.0}})

    runs = ui_durations.fetch_runs("o/r", "", "ci.yml", 2, "Linux", tmp_path, "ui_durations_")

    assert runs == [{"a::t": 1.0}, {"a::t": 3.0}]
    assert "--branch" not in calls[0]
    assert "4" not in [call[2] for call in calls[1:]]
    assert ("--pattern", "ui_durations_Linux_*") == calls[1][5:7]


def test_fetch_filters_on_a_branch_when_given_one(tmp_path, monkeypatch):
    calls = _fake_gh(monkeypatch, {1: {"a::t": 1.0}})

    ui_durations.fetch_runs("o/r", "main", "ci.yml", 1, "Linux", tmp_path, "ui_durations_")

    listed = calls[0]
    assert listed[listed.index("--branch") + 1] == "main"
