"""The wind energy example's Raw Data Export view builds without warnings on every supported Panel."""

import importlib
from pathlib import Path

import pandas as pd
import panel as pn
import pytest

from panel_flowdash.namespaces import forget_directory, register_directory

EXAMPLE = Path(__file__).parents[1] / "examples" / "wind_energy"


@pytest.fixture
def raw_export():
    yield importlib.import_module(f"{register_directory(EXAMPLE)}.Views.raw_export")
    forget_directory(EXAMPLE)


def test_download_is_an_outlined_button(raw_export):
    view = raw_export.app(turbines=pd.DataFrame({"t_cap": [1500, 2000]}))
    (download,) = view.__panel__().select(pn.ui.FileDownload)
    assert download.variant == "outlined"
    assert download.visible
