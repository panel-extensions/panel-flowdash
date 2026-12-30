"""Loading a dashboard runs each component once with all of its inputs, not once per edge."""

import asyncio
import threading

import panel as pn
import param
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import register
from panel_flowdash.asset_store import AssetEdge, AssetItem, AssetModel
from panel_flowdash.editor import FlowDash


@register(page=False, component=True, title="Number", provides=[{"key": "value", "type": "int"}])
class Number(pn.viewable.Viewer):
    value = param.Integer(default=1)

    def __panel__(self):
        return pn.pane.Markdown("number")


@register(
    page=False,
    component=True,
    title="Sum",
    requires=[{"key": "a", "type": "int"}, {"key": "b", "type": "int"}],
    provides=[{"key": "total", "type": "int"}],
)
class Sum(pn.viewable.Viewer):
    a = param.Integer(default=None, allow_None=True)
    b = param.Integer(default=None, allow_None=True)
    total = param.Integer(default=None, allow_None=True)

    def __init__(self, **params):
        self.runs = []
        super().__init__(**params)

    @param.depends("a", "b", watch=True)
    def _run(self):
        self.runs.append((self.a, self.b))
        self.total = (self.a or 0) + (self.b or 0)

    def __panel__(self):
        return pn.pane.Markdown(pn.bind(str, self.param.total))


@register(page=False, component=True, title="Show", requires=[{"key": "x", "type": "int"}])
class Show(pn.viewable.Viewer):
    x = param.Integer(default=None, allow_None=True)

    def __init__(self, **params):
        self.runs = []
        self.threads = []
        self.holds = []
        super().__init__(**params)

    @param.depends("x", watch=True)
    def _run(self):
        self.runs.append(self.x)
        self.threads.append(threading.get_ident())
        doc = pn.state.curdoc
        self.holds.append(doc.callbacks.hold_value if doc is not None else None)

    def __panel__(self):
        return pn.pane.Markdown(pn.bind(str, self.param.x))


COMPONENTS = {"t/number": Number, "t/sum": Sum, "t/show": Show}


def _model():
    # The consumer's edge comes first, so it is wired before its source has its inputs.
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Sum",
        items=[
            AssetItem("x", "t/number", config={}),
            AssetItem("y", "t/number", config={}),
            AssetItem("sum", "t/sum"),
            AssetItem("show", "t/show"),
        ],
        edges=[
            AssetEdge("sum", "total", "show", "x"),
            AssetEdge("x", "value", "sum", "a"),
            AssetEdge("y", "value", "sum", "b"),
        ],
    )


def _editor():
    return FlowDash(COMPONENTS, include_builtin_components=False, notifications=False)


def test_loading_runs_a_component_once_with_all_of_its_inputs():
    editor = _editor()
    editor.load_model(_model())

    assert editor._component_instances["sum"].runs == [(1, 1)]
    assert editor._component_instances["show"].runs == [2]
    editor.dispose()


def test_inputs_set_after_loading_reach_the_component_at_once():
    editor = _editor()
    editor.load_model(_model())

    editor._component_instances["x"].value = 5

    assert editor._component_instances["sum"].runs[-1] == (5, 1)
    assert editor._component_instances["show"].runs[-1] == 6
    editor.dispose()


def test_reloading_runs_the_new_components_once():
    editor = _editor()
    editor.load_model(_model())
    editor.load_model(_model())

    assert editor._component_instances["sum"].runs == [(1, 1)]
    assert editor._component_instances["show"].runs == [2]
    editor.dispose()


@register(
    page=False,
    component=True,
    title="Choice",
    requires=[{"key": "options"}],
    provides=[{"key": "selected"}],
)
class Choice(pn.viewable.Viewer):
    """Selects the first of its options, a word until it has some."""

    options = param.List(default=[])

    @param.output()
    @param.depends("options")
    def selected(self):
        return self.options[0] if self.options else "none yet"

    def __panel__(self):
        return pn.pane.Markdown("choice")


@register(page=False, component=True, title="Numbers", provides=[{"key": "values"}])
class Numbers(pn.viewable.Viewer):
    values = param.List(default=[3, 4])

    def __panel__(self):
        return pn.pane.Markdown("numbers")


def test_a_saved_edge_is_checked_against_its_source_with_the_inputs_wired_before_it():
    editor = FlowDash(
        {**COMPONENTS, "t/choice": Choice, "t/numbers": Numbers},
        include_builtin_components=False,
        notifications=False,
    )
    editor.load_model(
        AssetModel(
            asset_id="d",
            user_id="u",
            title="Choice",
            items=[
                AssetItem("numbers", "t/numbers"),
                AssetItem("choice", "t/choice"),
                AssetItem("show", "t/show"),
            ],
            edges=[
                AssetEdge("numbers", "values", "choice", "options"),
                # Only an int once the choice has its options.
                AssetEdge("choice", "selected", "show", "x"),
            ],
        )
    )

    assert editor._unresolved_edges == []
    assert editor._component_instances["show"].runs == [3]
    editor.dispose()


def test_a_held_load_runs_each_component_once_off_the_event_loop():
    editor = _editor()
    with editor.holding_inputs():
        editor.load_model(_model())
    show = editor._component_instances["show"]
    assert editor._component_instances["sum"].runs == [] and show.runs == []

    asyncio.run(editor.settle_held_inputs())

    assert editor._component_instances["sum"].runs == [(1, 1)]
    assert show.runs == [2]
    assert show.threads and threading.get_ident() not in show.threads
    # Inputs set afterwards reach the components at once again.
    editor._component_instances["x"].value = 5
    assert show.runs[-1] == 6
    editor.dispose()


def test_a_held_load_sends_what_each_component_changes_as_one_patch():
    editor, doc = _editor(), Document()
    with set_curdoc(doc):
        with editor.holding_inputs():
            editor.load_model(_model())
        asyncio.run(editor.settle_held_inputs())
    show = editor._component_instances["show"]
    assert show.runs == [2]
    assert show.holds[0] in ("combine", "collect")
    assert not doc.callbacks.hold_value
    editor.dispose()


def test_dropping_held_inputs_runs_nothing_more():
    editor = _editor()
    with editor.holding_inputs():
        editor.load_model(_model())
    editor.drop_held_inputs()

    assert editor._component_instances["show"].runs == []
    # Only what changes afterwards reaches them: the sum never received its other input.
    editor._component_instances["x"].value = 5
    assert editor._component_instances["show"].runs == [5]
    editor.dispose()
