from types import SimpleNamespace

import pandas as pd
import param
from bokeh.document import Document
from panel.viewable import Viewer

from panel_flowdash import ComponentSpec, PanelAppMetadata, RegistryEntry, register


@register(page=False, component=True, title="Ticker", provides=[{"key": "ticker", "type": "str"}])
def ticker_select(config):
    return "selector"


@register(page=False, component=True, title="Chart", requires=[{"key": "ticker", "type": "str"}])
def price_chart(config):
    return "chart"


@register(page=False, component=True, requires=[{"key": "tickers", "type": "List"}])
def ticker_list(config):
    return "list"


class Shouter(Viewer):
    """A Viewer component with a real input param and output method."""

    ticker = param.String(default="")

    @param.output(param.String)
    def shouted(self):
        return self.ticker.upper()

    def __panel__(self):
        return self.ticker


SELECTOR = "Demo/selector"


CHART = "Demo/chart"


SHOUTER = "Demo/shouter"


# Explicit ids, so the tests do not depend on how ids are derived from modules.
COMPONENTS = {SELECTOR: ticker_select, CHART: price_chart, SHOUTER: Shouter}


class Disposable(Viewer):
    """A Viewer that counts how often its dispose hook runs."""

    ticker = param.String(default="")

    def __init__(self, **params):
        super().__init__(**params)
        self.disposals = 0

    @param.output(param.String)
    def shouted(self):
        return self.ticker.upper()

    def dispose(self):
        self.disposals += 1
        self.ticker = "disposed"

    def __panel__(self):
        return self.ticker


DISPOSABLE = "Demo/disposable"


def _place_disposable(editor, component_id=DISPOSABLE):
    instance_id = editor.add_component(component_id)
    return instance_id, editor._component_instances[instance_id]


def _session_doc():
    doc = Document()
    session_context = SimpleNamespace(
        id="session", request=SimpleNamespace(arguments={}), server_context=None
    )
    doc._session_context = lambda: session_context
    return doc, session_context


class Frame(Viewer):
    """A Viewer whose output is a table with one column."""

    @param.output(param.DataFrame)
    def frame(self):
        return pd.DataFrame({"a": [1, 2]})

    def __panel__(self):
        return "frame"


class Inverse(Viewer):
    """A Viewer whose output raises for some inputs."""

    value = param.Number(default=1)

    @param.output(param.Number)
    @param.depends("value")
    def inverse(self):
        return 1 / self.value

    def __panel__(self):
        return str(self.value)


class AsyncInverse(Viewer):
    """A Viewer whose async output raises for some inputs."""

    value = param.Number(default=1)

    @param.output(param.Number)
    async def inverse(self):
        return 1 / self.value

    def __panel__(self):
        return str(self.value)


class GenInverse(Viewer):
    """A Viewer whose async generator output raises after its first value."""

    value = param.Number(default=1)

    @param.output(param.Number)
    async def inverse(self):
        yield self.value
        yield 1 / self.value

    def __panel__(self):
        return str(self.value)


@register(
    page=False,
    component=True,
    requires=["value"],
    provides=["echo"],
    handles_failures=["value"],
)
class Tolerant(Viewer):
    """A Viewer that takes failures on an untyped input and forwards its value."""

    value = param.Parameter(default=None)

    @param.output(param.Parameter)
    @param.depends("value")
    def echo(self):
        return self.value

    def __panel__(self):
        return str(self.value)


class WaitingInverse(Inverse):
    """An Inverse that shows a placeholder until its value is set."""

    value = param.Number(default=None, allow_None=True, metadata={"flowdash": {"required": True}})


@register(page=False, component=True, requires=["value"], handles_failures=["value"])
class WaitingTolerant(Viewer):
    """A Viewer that waits for a value and presents a failure on it itself."""

    value = param.Parameter(default=None)

    def __panel__(self):
        return str(self.value)


FAILING_COMPONENTS = {
    "Demo/waiting_inverse": WaitingInverse,
    "Demo/waiting_tolerant": WaitingTolerant,
    "Demo/inverse": Inverse,
    "Demo/async_inverse": AsyncInverse,
    "Demo/gen_inverse": GenInverse,
    "Demo/tolerant": Tolerant,
    "Demo/list": ticker_list,
    "Demo/frame": Frame,
}


def make_entry(app, *, component_id="test/comp"):
    metadata = PanelAppMetadata.from_app(app)
    return RegistryEntry(
        app_id=component_id,
        section="test",
        name="comp",
        page_path="/test/comp",
        module_name="test.comp",
        app=app,
        metadata=metadata,
    )


def make_spec(component_id, inputs=None, outputs=None):
    return ComponentSpec(
        component_id=component_id,
        title=component_id,
        description=None,
        icon=None,
        tags=[],
        outputs=outputs or [],
        inputs=inputs or [],
        default_size=None,
    )
