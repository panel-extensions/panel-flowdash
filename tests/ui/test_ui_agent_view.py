"""UI test: the assistant's view_dashboard tool gets a picture of the dashboard from the user's browser."""

import io
import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from PIL import Image
from pydantic_ai import Agent, BinaryContent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from panel_flowdash.agent.camera import BUNDLE_PANEL, bundled
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, open_assistant

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _looking_agent(args, returned):
    """An agent that calls view_dashboard with *args* once and keeps what it returned in *returned*."""

    def model(messages, info):
        parts = [
            p
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        ]
        if not parts:
            return ModelResponse(parts=[ToolCallPart("view_dashboard", args, tool_call_id="look")])
        returned.append(parts[-1].content)
        return ModelResponse(parts=[TextPart("I looked at it.")])

    async def stream(messages, info):
        (part,) = model(messages, info).parts
        if isinstance(part, TextPart):
            yield part.content
        else:
            yield {
                0: DeltaToolCall(
                    name=part.tool_name,
                    json_args=part.args_as_json_str(),
                    tool_call_id=part.tool_call_id,
                )
            }

    return Agent(
        FunctionModel(model, stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )


def _ask(page, text):
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill(text)
    chat.press("Enter")


def test_the_agent_gets_a_picture_of_the_dashboard_and_the_user_keeps_their_view(page):
    store, (dash,) = _store_with("Plant")
    returned = []
    apps = []
    _serve_app(
        page, store, f"/asset/{dash}", apps, agent=_looking_agent({"view": "dashboard"}, returned)
    )
    page.get_by_text("note tile").first.wait_for()
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Dataflow", exact=True).click()
    _ask(page, "How does the dashboard look?")

    wait_until(lambda: bool(returned), page, timeout=AGENT_RUN_TIMEOUT)
    (content,) = returned
    caption, image = content
    assert isinstance(image, BinaryContent) and image.media_type == "image/png"
    assert caption.startswith("A picture of the dashboard as the user's browser shows it")
    picture = Image.open(io.BytesIO(image.data)).convert("RGB")
    # The grid scrolls beside the controls; the picture is that column at its whole height.
    match = re.search(r"(\d+) by (\d+) pixels", caption)
    assert picture.size == (int(match[1]), int(match[2]))
    assert picture.width > 300 and picture.height > 100
    assert len(picture.getcolors(maxcolors=1 << 24)) > 20
    # The user was editing the wiring, which is shown again after the picture.
    assert "The user had the canvas on screen" in caption
    wait_until(lambda: apps[0]._editor.mode == "wiring", page)

    page.get_by_text("I looked at it.").wait_for(timeout=AGENT_RUN_TIMEOUT)
    page.get_by_role("button", name=re.compile(r"^\d+ steps?\b.*expand$")).click()
    card = page.locator(".tool-call-card", has_text="view_dashboard").first
    expect(card).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    card.get_by_role("button", name="show more").click()
    expect(page.locator("img[src^='data:image/png']").first).to_be_visible(timeout=20000)


def test_a_tile_is_pictured_on_its_own(page):
    store, (dash,) = _store_with("Plant")
    returned = []
    _serve_app(page, store, f"/asset/{dash}", [], agent=_looking_agent({"node": "n1"}, returned))
    page.get_by_text("note tile").first.wait_for()
    _ask(page, "Look at the note")

    wait_until(lambda: bool(returned), page, timeout=AGENT_RUN_TIMEOUT)
    caption, image = returned[0]
    assert caption.startswith("A picture of tile 'n1'")
    tile = Image.open(io.BytesIO(image.data))
    assert 50 < tile.width < 1568 and tile.height > 20


@pytest.mark.skipif(not bundled(), reason=f"the camera loads its bundle from Panel {BUNDLE_PANEL}")
def test_with_its_bundle_the_camera_shows_the_dashboard_and_needs_no_cdn(page):
    fetched = []
    # Block any modern-screenshot or unexpected esm.sh fetch while letting
    # panel-material-ui's own font stylesheets load so the document settles.
    page.route(
        re.compile(r"esm\.sh/(?!@fontsource/|material-icons@)|modern-screenshot"),
        lambda route: (fetched.append(route.request.url), route.abort()),
    )
    store, (dash,) = _store_with("Plant")
    returned = []
    _serve_app(page, store, f"/asset/{dash}", [], agent=_looking_agent({"node": "n1"}, returned))
    page.get_by_text("note tile").first.wait_for()
    _ask(page, "Look at the note")

    wait_until(lambda: bool(returned), page, timeout=AGENT_RUN_TIMEOUT)
    caption, image = returned[0]
    assert caption.startswith("A picture of tile 'n1'")
    assert Image.open(io.BytesIO(image.data)).width > 50
    assert fetched == []
