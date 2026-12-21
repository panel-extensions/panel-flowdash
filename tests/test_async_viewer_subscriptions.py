"""Subscriptions of async Viewer views and of awaitables sync components return end with them."""

import asyncio
import gc

import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash.asset_store import AssetModel
from panel_flowdash.editor import FlowDash
from tests._helpers.async_viewer_subscriptions import (
    COMPONENTS,
    FIRED,
    MARKERS,
)


@pytest.fixture(autouse=True)
def _reset():
    FIRED.clear()
    MARKERS.clear()
    yield


@pytest.fixture
def editor():
    with set_curdoc(Document()):
        yield FlowDash(COMPONENTS, include_builtin_components=False, notifications=False)


async def _settle():
    """Let the bodies Panel scheduled when the tiles' panes were created run to the end."""
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("component", "label"),
    [("T/viewer", "viewer"), ("T/awaitable", "awaitable"), ("T/stream", "stream")],
)
async def test_removing_the_component_ends_its_subscriptions_and_frees_them(
    editor, component, label
):
    node = editor.add_component(component)
    await _settle()
    editor.param.trigger("refresh")
    assert FIRED == [label]

    FIRED.clear()
    editor.remove_component(node)
    editor.param.trigger("refresh")

    assert FIRED == []
    assert node not in editor._component_wiring
    gc.collect()
    assert [ref() for ref in MARKERS] == [None]


@pytest.mark.parametrize("component", ["T/viewer", "T/awaitable", "T/stream"])
async def test_loading_another_dashboard_ends_the_subscriptions(editor, component):
    editor.add_component(component)
    await _settle()

    editor.load_model(AssetModel(asset_id="next", user_id="alice", title="Next"))
    editor.param.trigger("refresh")

    assert FIRED == []
    gc.collect()
    assert [ref() for ref in MARKERS] == [None]


async def test_every_rerender_of_an_async_viewer_is_tracked(editor):
    node = editor.add_component("T/viewer-inputs")
    await _settle()
    editor._component_instances[node].count = 1
    await _settle()
    editor.param.trigger("refresh")
    # The view of the first run was replaced, and its subscription released.
    assert FIRED == ["viewer 1"]

    FIRED.clear()
    editor.remove_component(node)
    editor.param.trigger("refresh")

    assert FIRED == []


async def test_releasing_an_async_viewer_frees_its_subscriptions_even_while_the_view_is_held(
    editor,
):
    editor.add_component("T/viewer")
    await _settle()
    held_view = editor._tile_objects[0]

    editor.load_model(AssetModel(asset_id="next", user_id="alice", title="Next"))
    editor.param.trigger("refresh")

    assert FIRED == []
    gc.collect()
    assert [ref() for ref in MARKERS] == [None]
    assert held_view is not None
