"""A source component whose ``data`` output is a fixed object, for wiring views in tests."""

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.registry import register


def source_of(data, title, *, label=None, type="Queryable"):
    """A component class titled *title* whose ``data`` output of *type* is *data*.

    It renders *label*, or *title* when no label is given.
    """

    @register(page=False, component=True, title=title, provides=[{"key": "data", "type": type}])
    class Source(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return data

        def __panel__(self):
            return pn.ui.Str(title if label is None else label)

    return Source
