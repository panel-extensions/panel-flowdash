import time

import pandas as pd
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import Choices, FlowDash, MemoryAssetStore, register
from panel_flowdash.ui.status_bar import select_on_canvas
from tests._helpers.config_choices import _settle


@register(page=False, component=True, title="Num", provides=[{"key": "value", "type": "Number"}])
class Num(Viewer):
    v = param.Number(default=5)

    @param.output(param.Number)
    @param.depends("v")
    def value(self):
        return self.v

    def __panel__(self):
        return "num"


def state_choices(config, inputs):
    return {"state": ["TX", "CA"]}


@register(page=False, component=True, title="Show", config_choices=state_choices)
class Show(Viewer):
    value = param.Number(default=None, allow_None=True, bounds=(0, 100))
    span = param.Range(default=(0, 1))
    state = param.String(default="")
    rows = param.DataFrame(default=None, allow_None=True)
    title = param.String(default="", precedence=-1)

    def __panel__(self):
        return "show"


@register(
    page=False,
    component=True,
    title="Count",
    requires=[
        {"key": "limit", "type": "int", "required": True},
        {"key": "items", "type": "list", "required": False},
    ],
)
def count(config):
    return "count"


@register(
    page=False,
    component=True,
    title="Years",
    config=["label"],
    requires=[{"key": "span", "type": "tuple", "required": False}],
)
class Years(Viewer):
    span = param.Range(default=(2000, 2020))
    label = param.String(default="")

    def __panel__(self):
        return "years"


@register(page=False, component=True, title="Span", provides=[{"key": "out", "type": "tuple"}])
class Span(Viewer):
    @param.output(param.Tuple)
    def out(self):
        return (1, 2)

    def __panel__(self):
        return "span"


def slow_choices(config, inputs):
    time.sleep(0.4)
    return {"tag": Choices(["late", "later"], restrict=False)}


@register(page=False, component=True, title="Slow", config_choices=slow_choices)
class Slow(Viewer):
    limit = param.Integer(default=None, allow_None=True)
    tag = param.String(default="")

    def __panel__(self):
        return "slow"


@register(
    page=False, component=True, title="Codes", provides=[{"key": "out", "type": "DataFrame"}]
)
class Codes(Viewer):
    @param.output(param.DataFrame)
    def out(self):
        return pd.DataFrame({"t_state": ["TX", "IA", "CA"]})

    def __panel__(self):
        return "codes"


@register(page=False, component=True, title="Pick")
class Pick(Viewer):
    """Offers the states of its data as options, like complex_dataflow's state_filter."""

    dataset = param.DataFrame()
    state = param.Selector(default="Texas", objects=["Texas"])

    @param.depends("dataset", watch=True, on_init=True)
    def _update_states(self):
        if self.dataset is not None and "t_state" in self.dataset.columns:
            states = sorted(self.dataset["t_state"].unique().tolist())
            self.param.state.objects = states
            if self.state not in states:
                self.state = states[0]

    def __panel__(self):
        return "pick"


COMPONENTS = {
    "D/num": Num,
    "D/show": Show,
    "D/count": count,
    "D/years": Years,
    "D/span": Span,
    "D/slow": Slow,
}

CHECKED_INPUTS: list[dict] = []


def _record_inputs(config, inputs):
    CHECKED_INPUTS.append(dict(inputs))
    return []


@register(page=False, component=True, title="Checked pick", check_config=_record_inputs)
class CheckedPick(Pick):
    """A Pick whose config check records the inputs it is given."""


RUNTIME_OPTIONS = {"D/codes": Codes, "D/pick": Pick, "D/checked_pick": CheckedPick}


def _editor(components=COMPONENTS, **params):
    params.setdefault("history_coalesce", 0)
    return FlowDash(components, notifications=False, include_builtin_components=False, **params)


@pytest.fixture
async def input_editor():
    # Async, so the editor is disposed while the test's event loop still runs:
    # disposing it may schedule work on the loop.
    editor = _editor(store=MemoryAssetStore())
    editor.new_dashboard("Mine")
    yield editor
    editor.dispose()
    await _settle(0.1)


def _placed(editor):
    return editor.add_component("D/num", instance_id="num"), editor.add_component(
        "D/show", instance_id="show"
    )


async def _inspect(editor, node_id):
    """Select a node and let the inspector ask for its choices, which runs off the loop."""
    select_on_canvas(editor._flow, node_id=node_id)
    inspector = editor._inspector
    # Choices arriving later rebuild the input rows, so wait for them under load.
    deadline = time.monotonic() + 10
    await _settle(0.2)
    while inspector._choices_busy is not None and time.monotonic() < deadline:
        await _settle(0.05)
    return inspector
