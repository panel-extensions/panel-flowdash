"""Regression test for complex_dataflow's data_source component."""

import importlib.util
from pathlib import Path

import pandas as pd
import panel as pn
import pytest

DATA_SOURCE = (
    Path(__file__).parent.parent
    / "examples"
    / "complex_dataflow"
    / "Components"
    / "data_source.py"
)


def _load_data_source():
    spec = importlib.util.spec_from_file_location("example_complex_data_source", DATA_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_data_source_surfaces_invalid_filter_expression(monkeypatch):
    sample = pd.DataFrame({"t_cap": [1.0, 2.0, 3.0]})
    monkeypatch.setattr(pn.state, "as_cached", lambda key, fn, **kwargs: sample)
    module = _load_data_source()
    source = module.app(n_rows=100, filters=["capacity > 1"])
    with pytest.raises(pd.errors.UndefinedVariableError):
        source.dataset()
