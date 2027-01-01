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

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, ask_agent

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
    ask_agent(page, "How does the dashboard look?")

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
    head = page.locator(".pa-log-head").filter(visible=True)
    expect(head).to_contain_text("1 step")
    # The compact row holds the arguments; the run's Details hold the picture it returned.
    page.get_by_role("button", name=re.compile("^How this answer was made")).filter(
        visible=True
    ).click()
    card = page.locator(".tool-call-card", has_text="view_dashboard").filter(visible=True).first
    expect(card).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    card.get_by_role("button", name="show more").click()
    expect(page.locator("img[src^='data:image/png']").first).to_be_visible(timeout=20000)


def test_a_tile_is_pictured_on_its_own(page):
    store, (dash,) = _store_with("Plant")
    returned = []
    _serve_app(page, store, f"/asset/{dash}", [], agent=_looking_agent({"node": "n1"}, returned))
    page.get_by_text("note tile").first.wait_for()
    ask_agent(page, "Look at the note")

    wait_until(lambda: bool(returned), page, timeout=AGENT_RUN_TIMEOUT)
    page.get_by_text("I looked at it.").wait_for(timeout=AGENT_RUN_TIMEOUT)
    caption, image = returned[0]
    assert caption.startswith("A picture of tile 'n1'")
    tile = Image.open(io.BytesIO(image.data))
    assert 50 < tile.width < 1568 and tile.height > 20


#: Every request that does not go to the test server.
NOT_LOCAL = re.compile(r"^(?!https?://(localhost|127\.0\.0\.1)[:/])(https?|wss?)://")

#: The font stylesheets panel-agents' bundles import from esm.sh; the page does not
#: render without them, so they are answered locally with an empty stylesheet.
FONT_CSS = re.compile(r"^https://esm\.sh/(@fontsource/roboto|material-icons)@[^/]+/.+\.css$")


def test_the_camera_takes_pictures_offline(page):
    requested = []

    def offline(route):
        if FONT_CSS.match(route.request.url):
            route.fulfill(body="", content_type="text/css")
        else:
            requested.append(route.request.url)
            route.abort("internetdisconnected")

    page.route(NOT_LOCAL, offline)
    store, (dash,) = _store_with("Plant")
    returned = []
    _serve_app(page, store, f"/asset/{dash}", [], agent=_looking_agent({"node": "n1"}, returned))
    page.get_by_text("note tile").first.wait_for()
    ask_agent(page, "Look at the note")

    wait_until(lambda: bool(returned), page, timeout=AGENT_RUN_TIMEOUT)
    page.get_by_text("I looked at it.").wait_for(timeout=AGENT_RUN_TIMEOUT)
    assert requested == []
    caption, image = returned[0]
    assert caption.startswith("A picture of tile 'n1'")
    assert Image.open(io.BytesIO(image.data)).width > 50
