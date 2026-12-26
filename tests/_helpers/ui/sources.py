import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register


def data_source(title, data, label, type="Queryable"):
    """Return a registered component titled *title* whose ``data`` output is *data*, declared as *type*."""

    @register(page=False, component=True, title=title, provides=[{"key": "data", "type": type}])
    class Source(Viewer):
        @param.output("data", param.Parameter)
        def data_out(self):
            return data

        def __panel__(self):
            return pn.ui.Str(label)

    return Source
