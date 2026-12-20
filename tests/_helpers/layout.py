import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.tile_layout import update_tile


def _editor(**params):
    return FlowDash(
        {MAP: MapView, CHART: ChartView},
        notifications=False,
        include_builtin_components=False,
        **params,
    )


@register(
    page=False, component=True, title="Map", min_size={"height": 200}, max_size={"height": 600}
)
class MapView(Viewer):
    """A view with height bounds."""

    def __panel__(self):
        return pn.ui.Markdown("map")


@register(page=False, component=True, title="Chart")
class ChartView(Viewer):
    def __panel__(self):
        return pn.ui.Markdown("chart")


@register(page=False, component=True, sidebar=True, title="State Filter")
class StateFilter(Viewer):
    """A widget shown beside the dashboard rather than as a tile."""

    state = param.String(default="TX")

    def __panel__(self):
        return pn.ui.TextInput.from_param(self.param.state)


MAP, CHART, FILTER = "Demo/map", "Demo/chart", "Demo/filter"


@pytest.fixture
def editor():
    return _editor()


@pytest.fixture(name="editor")
def filtered_editor():
    return FlowDash(
        {MAP: MapView, CHART: ChartView, FILTER: StateFilter},
        notifications=False,
        include_builtin_components=False,
    )


def tiled_editor():
    editor = _editor()
    ids = [editor.add_component(c) for c in (MAP, CHART)]
    for instance_id in ids:
        update_tile(editor, instance_id, width=50.0, height=300)
    editor.dirty = False
    return editor, ids
