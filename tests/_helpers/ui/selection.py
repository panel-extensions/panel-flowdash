import time

import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import SELECTION_TYPE, Selection, link_selection, register
from panel_flowdash.selection import EMPTY

FRAME = pd.DataFrame({"category": list("ABCDEF"), "price": [5, 15, 25, 35, 45, 55]})


SPEC = {
    "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
    "width": 300,
    "height": 200,
    "params": [{"name": "brush", "select": {"type": "interval", "encodings": ["x"]}}],
    "mark": "bar",
    "data": {"values": FRAME.to_dict("records")},
    "encoding": {
        "x": {"field": "category", "type": "nominal"},
        "y": {"field": "price", "type": "quantitative"},
    },
}


CHART, SINK = "UITest/SelectionChart", "UITest/SelectionSink"


@register(
    component=True,
    page=False,
    title="Selection chart",
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
    default_size={"width": 420, "height": 300},
)
class SelectionChart(Viewer):
    selection = param.ClassSelector(class_=Selection, default=EMPTY)

    spec = SPEC

    debounce = 150

    def __init__(self, **params):
        super().__init__(**params)
        self.pane = pn.ui.Vega(self.spec)
        self.link = link_selection(self, self.pane, debounce=self.debounce)

    def __panel__(self):
        return self.pane


def _drag(page, plot, start, end, steps=30, pause=0, y0=0.5, y1=0.5, times=None):
    # The plot area is the 300x200 chart, right of the y axis; positions are fractions of it.
    # *times* collects when each mouse move was sent, to bound what a slow runner may report.
    left = plot["x"] + plot["width"] - 300 - 5
    top = plot["y"] + 5
    page.mouse.move(left + 300 * start, top + 200 * y0)
    page.mouse.down()
    for i in range(1, steps + 1):
        page.mouse.move(
            left + 300 * (start + (end - start) * i / steps),
            top + 200 * (y0 + (y1 - y0) * i / steps),
        )
        if times is not None:
            times.append(time.monotonic())
        if pause:
            page.wait_for_timeout(pause)
    page.mouse.up()
    return left, top + 200 * y1


ROWS = "UITest/SelectionRows"


@register(
    component=True, page=False, title="Rows", provides=[{"key": "data", "type": "DataFrame"}]
)
class SelectionRows(Viewer):
    data = param.DataFrame(default=FRAME)

    def __panel__(self):
        return pn.ui.Str("rows")
