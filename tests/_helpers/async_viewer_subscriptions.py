import asyncio
import weakref

import panel as pn
import param

from panel_flowdash import current_dashboard, register

FIRED: list[str] = []


MARKERS: list[weakref.ref] = []


class _Marker:
    pass


async def _settle():
    """Let the bodies Panel scheduled when the tiles' panes were created run to the end."""
    for _ in range(10):
        await asyncio.sleep(0)


def _subscribe(label):
    marker = _Marker()
    MARKERS.append(weakref.ref(marker))
    current_dashboard().param.watch(lambda _event, m=marker: FIRED.append(label), "refresh")


@register(page=False, component=True, title="Async viewer")
class AsyncViewer(pn.viewable.Viewer):
    async def __panel__(self):
        await asyncio.sleep(0)
        _subscribe("viewer")
        return "viewer"


@register(page=False, component=True, title="Async viewer with inputs")
class AsyncViewerWithInputs(pn.viewable.Viewer):
    count = param.Integer(default=0)

    @param.depends("count")
    async def __panel__(self):
        await asyncio.sleep(0)
        _subscribe(f"viewer {self.count}")
        return f"count {self.count}"


async def _later():
    await asyncio.sleep(0)
    _subscribe("awaitable")
    return "awaitable"


async def _stream():
    yield "loading"
    _subscribe("stream")
    yield "streamed"


@register(page=False, component=True, title="Returns an awaitable")
def returns_awaitable(config):
    return _later()


@register(page=False, component=True, title="Returns an async generator")
def returns_stream(config):
    return _stream()


COMPONENTS = {
    "T/viewer": AsyncViewer,
    "T/viewer-inputs": AsyncViewerWithInputs,
    "T/awaitable": returns_awaitable,
    "T/stream": returns_stream,
}
