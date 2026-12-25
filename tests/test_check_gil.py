"""The import probe behind ``scripts/check_gil.py``."""

import importlib.util
import pathlib

import pytest
from packaging.version import Version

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


def test_ruamel_is_not_in_known(check_gil):
    assert "_ruamel_yaml" not in check_gil.KNOWN
    assert "_ruamel_yaml" not in check_gil.known_extensions("6.2.1")


@pytest.mark.parametrize("version", ["5.4.0", "6.2.1", "6.99.0"])
def test_older_lxml_is_in_known(check_gil, version):
    known = check_gil.known_extensions(version)
    assert "lxml.etree" in known
    assert "lxml 7" in known["lxml.etree"]


@pytest.mark.parametrize("version", ["7.0.0b1", "7.0.0b2", "7.0.0", "7.1.0", None])
def test_lxml_7_or_missing_is_not_in_known(check_gil, version):
    assert "lxml.etree" not in check_gil.known_extensions(version)


def test_known_matches_installed_lxml_version(check_gil):
    version = check_gil._installed_version("lxml")
    if version is None or Version(version).major >= 7:
        assert "lxml.etree" not in check_gil.KNOWN
    else:
        assert "lxml.etree" in check_gil.KNOWN


def test_probe_that_dies_fails_the_check(check_gil, tmp_path, monkeypatch):
    (tmp_path / "probe_dies.py").write_text("import os\nos._exit(3)\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    with pytest.raises(check_gil.ProbeError, match="exited with 3"):
        check_gil.culprits(["probe_dies"])
