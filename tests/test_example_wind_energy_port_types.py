"""The wind energy example's port types exist before any of its components is placed."""

import sys
from pathlib import Path

import pytest

from panel_flowdash import FlowDash, MemoryAssetStore, port_types
from panel_flowdash.namespaces import forget_directory, import_directory

EXAMPLE = Path(__file__).parents[1] / "examples" / "wind_energy"

pytestmark = pytest.mark.skipif(
    not (EXAMPLE / "_data" / "turbines.csv.gz").exists(), reason="Example data not available."
)


@pytest.fixture
def fresh_port_types(monkeypatch):
    """A port type registry holding only the built-in types, as in a new process."""
    monkeypatch.setattr(port_types, "_ALIASES", {})
    monkeypatch.setattr(port_types, "_SUPERTYPES", {})
    port_types._register_builtin_types()
    assert not port_types.port_types_compatible("Turbines", "DataFrame")


@pytest.fixture
def editor(fresh_port_types, tmp_path, monkeypatch):
    monkeypatch.setenv("WIND_ENERGY_DB", str(tmp_path / "dashboards.db"))
    forget_directory(EXAMPLE)
    project = import_directory(EXAMPLE)
    editor = FlowDash(str(EXAMPLE), store=MemoryAssetStore(), notifications=False)
    yield editor
    editor.dispose()
    project.store.close()
    forget_directory(EXAMPLE)


def project_package():
    return import_directory(EXAMPLE).__name__


def test_transforms_connect_before_any_source_is_placed(editor):
    filtered = editor.add_component("Transforms/filter_turbines")
    kpi = editor.add_component("Views/kpi")
    join = editor.add_component("Transforms/state_join")
    assert f"{project_package()}.Sources" not in sys.modules

    assert editor.connect(filtered, "filtered", kpi, "turbines") is True
    assert editor.connect(filtered, "filtered", join, "turbines") is True
    assert "Type mismatch" in editor.connect(filtered, "filtered", join, "population")
