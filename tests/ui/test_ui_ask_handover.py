"""UI tests of adding an answer from Ask in view mode, which hands it to the assistant in edit mode."""

import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.agent.highlight import TILE_CLASSES
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from tests._helpers.agent import scripted
from tests._helpers.ui.phone import PHONE

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, _shot, ask_button, serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

QUESTION = "Ask a question about this dashboard…"


@register(page=False, component=True, title="Panel", default_size={"width": 600, "height": 360})
def panel(config):
    return "panel tile"


@register(page=False, component=True, title="Answer", default_size={"width": 600, "height": 300})
def answer(config):
    return "answer tile"


COMPONENTS = {"Test/panel": panel, "Test/answer": answer}


def _assistant(prompts):
    """The assistant, recording what it is asked."""

    async def stream(messages, info):
        request = next(m for m in reversed(messages) if isinstance(m, ModelRequest))
        prompts.extend(p.content for p in request.parts if isinstance(p, UserPromptPart))
        yield "Noted."

    return Agent(FunctionModel(stream_function=stream), deps_type=FlowDashDeps)


def _serve(page, *, width=1400, scheme="light", tiles=4, prompts=None, name="memo"):
    """Serve a dashboard of *tiles* tall panels, whose Explore agent answers with a tile of its own."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width == PHONE else 900})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id=f"panel_{i}", component_id="Test/panel", x=0, y=200 * i)
        for i in range(tiles)
    ]
    store.save_asset(model)
    explore = Agent(
        scripted(("add_node", {"component": "Test/answer", "name": name})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            agent=_assistant(prompts if prompts is not None else []),
            explore_agent=explore,
            page_options={"dark_theme": scheme == "dark"},
        )
        apps.append(app)
        return app

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.get_by_text("panel tile").first.wait_for(timeout=DASHBOARD_LOAD_TIMEOUT)
    return apps


def _ask_explore(page, apps, phone=False, name="memo"):
    """Ask the Explore agent in view mode, Ask docked or, on a phone, the Explore view, and return the answer's card."""
    if phone:
        page.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Ask").click()
    else:
        ask = ask_button(page)
        expect(ask).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        ask.click()
    composer = page.get_by_placeholder(QUESTION)
    composer.fill("Add a memo")
    composer.press("Enter")
    runner = apps[0]._agent_session.explore_runner
    wait_until(
        lambda: bool(runner.state.runs) and not runner.state.running,
        page,
        timeout=AGENT_RUN_TIMEOUT,
    )
    card = page.locator(".answer-card").last
    expect(card.get_by_role("button", name="Add to this dashboard")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    return card


def _in_view(page, locator):
    box = locator.bounding_box()
    size = page.viewport_size
    return box is not None and box["y"] >= 0 and box["y"] + box["height"] <= size["height"]


def _notice(page):
    """The handover's row in the notice stack on screen."""
    return page.locator(".pa-ns-row:visible", has_text="Added ")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_answer_added_from_the_dock_is_handed_to_the_assistant(page, scheme):
    prompts = []
    apps = _serve(page, scheme=scheme, prompts=prompts)
    card = _ask_explore(page, apps)
    card.get_by_role("button", name="Add to this dashboard").click()

    # Edit mode on the Layout tab, the new tile marked and scrolled into view below the others.
    tile = page.locator(f".{TILE_CLASSES['add']}")
    expect(tile).to_have_count(1, timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(tile.get_by_text("answer tile")).to_be_visible()
    wait_until(lambda: _in_view(page, tile), page, timeout=5000)
    editor, session = apps[0]._editor, apps[0]._agent_session
    assert editor.editable and editor.mode == "dashboard"
    expect(page.locator(".flowdash-explore")).to_have_count(0)
    # The assistant's drawer opens beside it, the new node mentioned in its input.
    expect(ask_button(page)).to_have_attribute("aria-pressed", "true")
    assistant = page.get_by_placeholder("Ask the agent…")
    expect(assistant).to_be_visible()
    notice = _notice(page)
    expect(notice).to_contain_text("Added memo to the dashboard")
    expect(notice.get_by_role("button", name="Undo")).to_be_visible()
    expect(notice.get_by_role("button", name="Ask")).to_have_count(0)
    # The notice sits on the drawer's input, in the stack docked on it.
    box, composer = notice.bounding_box(), assistant.bounding_box()
    assert box["y"] + box["height"] <= composer["y"]
    assert (
        box["x"] <= composer["x"] and box["x"] + box["width"] >= composer["x"] + composer["width"]
    )
    mention = page.locator(".agent-chat-mention")
    expect(mention).to_contain_text("memo")
    _shot(page, f"desktop-handover-{scheme}")
    assistant.fill("make it wider")
    assistant.press("Enter")
    expect(page.get_by_text("@memo make it wider", exact=True)).to_be_visible(
        timeout=AGENT_RUN_TIMEOUT
    )
    wait_until(lambda: any(p.endswith("@memo make it wider") for p in prompts), page)
    expect(mention).to_have_count(0)

    # Done brings Ask back beside the dashboard, where the card says where the answer went.
    page.get_by_role("button", name="Done").first.click()
    page.get_by_role("button", name="Save and leave").click()
    page.locator("header.MuiAppBar-root").get_by_role("button", name="Edit", exact=True).wait_for()
    expect(page.locator(".flowdash-explore")).to_be_visible()
    expect(card.locator(".pa-answer-card-status")).to_contain_text(
        "On this dashboard", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(card.get_by_role("button", name="Add to this dashboard")).to_have_count(0)
    expect(_notice(page)).to_be_hidden()
    assert editor.ask_docked and not session.drawer.open
    if scheme == "light":
        _shot(page, "desktop-on-dashboard-light")


def test_undo_takes_the_answer_back_and_returns_to_the_docked_feed(page):
    apps = _serve(page)
    card = _ask_explore(page, apps)
    card.get_by_role("button", name="Add to this dashboard").click()
    expect(page.locator(f".{TILE_CLASSES['add']}")).to_have_count(
        1, timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _notice(page).get_by_role("button", name="Undo").click()

    # Straight back to view mode, with no unsaved changes to ask about.
    page.locator("header.MuiAppBar-root").get_by_role("button", name="Edit", exact=True).wait_for(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(page.get_by_role("button", name="Save and leave")).to_have_count(0)
    expect(page.locator(".flowdash-explore")).to_be_visible()
    expect(card.get_by_role("button", name="Add to this dashboard")).to_be_visible()
    expect(page.get_by_text("answer tile")).to_have_count(1)
    editor = apps[0]._editor
    assert not editor.editable and not editor.dirty
    assert "memo" not in [i["instance_id"] for i in editor._tile_items]
    expect(_notice(page)).to_be_hidden()
    assert apps[0]._agent_session.drawer.chat.mentions == []


LONG_NAME = "monthly_revenue_by_region_and_segment"


@pytest.mark.parametrize(
    ("scheme", "name"), [("light", "memo"), ("dark", "memo"), ("light", LONG_NAME)]
)
def test_a_phone_keeps_the_new_tile_in_sight_and_opens_the_assistant_from_the_notice(
    page, scheme, name
):
    apps = _serve(page, width=PHONE, scheme=scheme, tiles=2, name=name)
    card = _ask_explore(page, apps, phone=True, name=name)
    card.get_by_role("button", name="Add to this dashboard").click()

    tile = page.locator(f".{TILE_CLASSES['add']}")
    expect(tile).to_have_count(1, timeout=DASHBOARD_LOAD_TIMEOUT)
    wait_until(lambda: _in_view(page, tile), page, timeout=5000)
    notice = _notice(page)
    expect(notice.locator(".pa-ns-title")).to_have_text(re.compile(f"^Added {name[:10]}"))
    # A long name gives way to the actions, which stay on the screen.
    for label in ("Undo", "Ask", "Dismiss"):
        action = notice.get_by_role("button", name=label)
        expect(action).to_be_visible()
        action_box = action.bounding_box()
        assert action_box["x"] >= 0 and action_box["x"] + action_box["width"] <= PHONE
    box = notice.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= PHONE
    # Clear of the Layout tab's floating Arrange tiles button.
    fab = page.locator(".fd-arrange-tiles").filter(visible=True)
    expect(fab).to_have_count(1)
    assert box["y"] + box["height"] <= fab.bounding_box()["y"]
    session = apps[0]._agent_session
    assert not session.drawer.open
    _shot(page, f"phone-added-{scheme}" + ("-long" if name == LONG_NAME else ""))

    notice.get_by_role("button", name="Ask").click()
    assistant = page.get_by_placeholder("Ask the agent…")
    expect(assistant).to_be_visible()
    # The notice moves onto the drawer's input, without the way to open it.
    expect(notice.get_by_role("button", name="Undo")).to_be_visible()
    expect(notice.get_by_role("button", name="Ask")).to_have_count(0)
    assert notice.bounding_box()["y"] < assistant.bounding_box()["y"]
    expect(page.locator(".agent-chat-mention")).to_contain_text(name)
    if name != LONG_NAME:
        _shot(page, f"phone-assistant-{scheme}")


def test_undo_on_a_phone_returns_to_the_explore_view(page):
    apps = _serve(page, width=PHONE, tiles=2)
    card = _ask_explore(page, apps, phone=True)
    card.get_by_role("button", name="Add to this dashboard").click()
    expect(page.locator(f".{TILE_CLASSES['add']}")).to_have_count(
        1, timeout=DASHBOARD_LOAD_TIMEOUT
    )
    _notice(page).get_by_role("button", name="Undo").click()
    expect(card.get_by_role("button", name="Add to this dashboard")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    editor = apps[0]._editor
    wait_until(lambda: not editor.editable and editor.surface == "explore", page)
