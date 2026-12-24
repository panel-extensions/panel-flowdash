"""The import probe behind ``scripts/check_gil.py``."""

import importlib.util
import pathlib

import pytest

SCRIPT = pathlib.Path(__file__).parents[1] / "scripts" / "check_gil.py"


@pytest.fixture(scope="module")
def check_gil():
    spec = importlib.util.spec_from_file_location("check_gil", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_flowdash_modules_skip_main(check_gil):
    names = check_gil.flowdash_modules()
    assert "panel_flowdash" in names
    assert "panel_flowdash.registry" in names
    assert not [name for name in names if name.endswith("__main__")]


def test_probe_imports_every_root_past_system_exit(check_gil, tmp_path, monkeypatch):
    (tmp_path / "probe_exits.py").write_text("raise SystemExit(2)\n")
    (tmp_path / "probe_fails.py").write_text("raise ImportError('missing')\n")
    (tmp_path / "probe_last.py").write_text("raise ValueError('reached')\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    found, failed = check_gil.culprits(["probe_exits", "probe_fails", "probe_last"])

    assert found == []
    assert failed == {
        "probe_exits": "SystemExit: 2",
        "probe_fails": "ImportError: missing",
        "probe_last": "ValueError: reached",
    }


def test_probe_that_dies_fails_the_check(check_gil, tmp_path, monkeypatch):
    (tmp_path / "probe_dies.py").write_text("import os\nos._exit(3)\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    with pytest.raises(check_gil.ProbeError, match="exited with 3"):
        check_gil.culprits(["probe_dies"])


def test_failures_from_the_probes_own_blocks_are_told_apart(check_gil):
    halted = "ModuleNotFoundError: import of _duckdb halted; None in sys.modules"
    assert check_gil.describe_failure("duckdb", "duckdb", halted, ["_duckdb"]) == (
        "duckdb: duckdb stops at _duckdb, which the probe blocks to look past it; "
        "what it imports after that is not checked"
    )
    assert check_gil.describe_failure("duckdb", "duckdb", halted, []) == (
        f"duckdb: could not import duckdb ({halted})"
    )
    missing = "ModuleNotFoundError: No module named 'duckdb'"
    assert check_gil.describe_failure("duckdb", "duckdb", missing, ["_duckdb"]) == (
        f"duckdb: could not import duckdb ({missing})"
    )
