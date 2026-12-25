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


def test_ruamel_and_lxml_are_not_in_known(check_gil):
    assert "_ruamel_yaml" not in check_gil.KNOWN
    assert "lxml.etree" not in check_gil.KNOWN


def test_probe_that_dies_fails_the_check(check_gil, tmp_path, monkeypatch):
    (tmp_path / "probe_dies.py").write_text("import os\nos._exit(3)\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    with pytest.raises(check_gil.ProbeError, match="exited with 3"):
        check_gil.culprits(["probe_dies"])
