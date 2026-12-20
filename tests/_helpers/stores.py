"""Opt persistence tests into every backend without repeating editor workflows."""

import pytest

all_stores = pytest.mark.parametrize(
    "make_store", ["memory", "sqlite", "json", "sql"], indirect=True
)
