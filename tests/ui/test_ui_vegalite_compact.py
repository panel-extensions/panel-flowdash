"""UI test: integer and whole-number columns sent in compact dtypes draw the same values."""

import pandas as pd
import panel as pn
import pytest

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import VegaLite

pytestmark = pytest.mark.ui

SPEC = {
    "mark": "text",
    "encoding": {
        "x": {"field": "year", "type": "ordinal"},
        "y": {"field": "month", "type": "ordinal"},
        "text": {"field": "count", "type": "quantitative"},
    },
}


def test_compact_columns_draw_the_original_values(page, mount_component):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    frame = pd.DataFrame(
        {"year": [1961, 2025, 2025], "month": [1, 12, 6], "count": [3.0, 40000.0, None]}
    )

    def app():
        return pn.ui.Column(VegaLite(data=frame, spec=SPEC), height=400, width=600)

    mount_component(app, width=800, height=600)
    marks = page.locator(".vega-embed svg .mark-text.role-mark text")
    expect(marks.first).to_be_visible()
    texts = page.locator(".vega-embed svg text").all_text_contents()
    assert {"1961", "2025"} <= set(texts)
    assert sorted(marks.all_text_contents()) == ["3", "40,000", "null"]
    assert errors == []
