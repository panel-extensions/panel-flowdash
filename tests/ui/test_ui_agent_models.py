"""UI tests of the assistant's model picker."""

import getpass
import re

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_agents import ModelChoice
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.project import PROJECT_FILE, load_project

from .test_ui_shell import _serve_app, _store_with
from .util import ask_button, open_assistant

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def answering(name):
    async def stream(messages, info):
        yield f"Answered by {name}."

    return FunctionModel(stream_function=stream, model_name=name)


def _ask(page, text):
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill(text)
    chat.press("Enter")


def _open(page, **params):
    store, (dash,) = _store_with("Plant")
    apps = []
    agent = Agent(answering("fast-model"), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, **params)
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    return apps


def test_one_model_is_named_without_a_picker(page):
    _open(page)
    label = page.locator(".pa-model-fixed")
    expect(label).to_have_text("Model: function:fast-model")
    expect(label).to_have_accessible_name("Model: function:fast-model")
    label.focus()
    expect(page.locator(".pa-model-tip")).to_be_hidden()
    _ask(page, "Hello")
    expect(page.get_by_text("Answered by fast-model.")).to_be_visible(timeout=20000)
    expect(page.get_by_role("button", name=re.compile("^Model:"))).to_have_count(0)


def test_one_labelled_model_shows_its_id_in_a_tooltip(page):
    store, (dash,) = _store_with("Plant")
    models = [ModelChoice("test", label="Fast")]
    _serve_app(page, store, f"/asset/{dash}", agent=True, agent_models=models)
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    label = page.locator(".pa-model-fixed")
    expect(label).to_have_text("Model: Fast")
    expect(label).to_have_accessible_name("Model: Fast, test")
    tip = page.get_by_role("tooltip", name="test", exact=True)
    expect(tip).to_be_hidden()
    label.hover()
    expect(tip).to_have_text("test")
    page.mouse.move(0, 0)
    expect(tip).to_be_hidden()
    label.focus()
    expect(tip).to_have_text("test")
    expect(page.get_by_role("button", name=re.compile("^Model:"))).to_have_count(0)


def test_a_ready_made_agent_shows_its_configured_label(page):
    _open(page, agent_models=[{"id": "fast-model", "label": "Fast"}])
    label = page.locator(".pa-model-fixed")
    expect(label).to_have_text("Model: Fast")
    expect(label).to_have_accessible_name("Model: Fast, fast-model")
    _ask(page, "Hello")
    expect(page.get_by_text("Answered by fast-model.")).to_be_visible(timeout=20000)


MODELS = [
    ModelChoice("fast-model", label="Fast", model=answering("fast-model")),
    ModelChoice("deep-model", label="Deep", description="Slower", model=answering("deep-model")),
    {"id": "bogus:model", "label": "Broken"},
]


def test_a_picked_model_answers_the_next_request_and_its_details_name_it(page):
    apps = _open(page, agent_models=MODELS)
    picker = page.get_by_role("button", name="Model: Fast")
    expect(picker).to_have_text("Fast")
    _ask(page, "First")
    expect(page.get_by_text("Answered by fast-model.")).to_be_visible(timeout=20000)

    picker.click()
    listbox = page.get_by_role("listbox", name="Model")
    broken = listbox.get_by_role("option", name=re.compile("^Broken"))
    expect(broken).to_have_attribute("aria-disabled", "true")
    expect(broken.get_by_text("Unavailable: Unknown model: bogus:model")).to_be_visible()
    expect(
        listbox.get_by_role("option", name=re.compile("^Deep")).get_by_text("Slower")
    ).to_be_visible()
    listbox.get_by_role("option", name=re.compile("^Deep")).click()
    expect(page.get_by_role("button", name="Model: Deep")).to_be_visible()
    wait_until(lambda: apps[0]._agent_session.runner.model is MODELS[1].model, page)
    _ask(page, "Second")
    expect(page.get_by_text("Answered by deep-model.")).to_be_visible(timeout=20000)
    runs = apps[0]._agent_session.runner.state.runs.values()
    wait_until(lambda: [run.models for run in runs] == [["fast-model"], ["deep-model"]], page)

    expect(page.get_by_text("Details", exact=True)).to_have_count(2, timeout=15000)
    page.get_by_text("Details", exact=True).last.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("deep-model").first).to_be_visible()
    expect(dialog.get_by_text("fast-model")).to_have_count(0)


def test_the_keyboard_opens_the_picker_in_the_drawer(page):
    apps = _open(page, agent_models=MODELS)
    button = page.get_by_role("button", name="Model: Fast")
    button.focus()
    page.keyboard.press("Enter")
    listbox = page.get_by_role("listbox", name="Model")
    expect(listbox).to_be_visible()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Model: Deep")).to_be_focused()
    wait_until(lambda: apps[0]._agent_session.runner.model is MODELS[1].model, page)
    assert not apps[0]._agent_session.runner.state.runs


def test_the_browser_remembers_the_pick(page):
    apps = _open(page, agent_models=MODELS)
    page.get_by_role("button", name="Model: Fast").click()
    page.get_by_role("option", name=re.compile("^Deep")).click()
    wait_until(
        lambda: (
            page.evaluate("() => localStorage.getItem('flowdash-agent-model')") == "deep-model"
        ),
        page,
    )
    # The page reloads in edit mode, where Ask opens the drawer.
    page.reload()
    open_assistant(page)
    expect(page.get_by_role("button", name="Model: Deep")).to_be_visible()
    _ask(page, "Hi")
    expect(page.get_by_text("Answered by deep-model.")).to_be_visible(timeout=20000)
    assert len(apps) == 2


def test_a_viewer_without_the_assistant_sees_no_picker(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(answering("fast-model"), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(
        page,
        store,
        f"/asset/{dash}",
        agent=agent,
        agent_models=MODELS,
        agent_authorize=lambda _: False,
    )
    page.get_by_text("note tile").first.wait_for()
    expect(page.get_by_role("button", name=re.compile("^Model:"))).to_have_count(0)
    # Without an assistant, edit mode has no Ask to open one.
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("button", name="Done", exact=True)).to_be_visible()
    expect(ask_button(page)).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("^Model:"))).to_have_count(0)


def test_explore_offers_the_same_models_and_shares_the_pick(page):
    store, (dash,) = _store_with("Plant")
    apps = []
    agent = Agent(answering("fast-model"), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, agent_models=MODELS)
    page.get_by_text("note tile").first.wait_for()
    ask_button(page).click()
    explore = page.locator(".flowdash-explore")
    explore.get_by_role("button", name="Model: Fast").click()
    page.get_by_role("listbox", name="Model").get_by_role(
        "option", name=re.compile("^Deep")
    ).click()
    expect(explore.get_by_role("button", name="Model: Deep")).to_be_visible()
    composer = page.get_by_placeholder("Ask a question about this dashboard…")
    composer.fill("Hello")
    composer.press("Enter")
    expect(explore.get_by_text("Answered by deep-model.")).to_be_visible(timeout=20000)
    session = apps[0]._agent_session
    assert session.drawer.chat.model_id == "deep-model"
    # In edit mode Ask is the drawer, which has the same pick.
    open_assistant(page)
    expect(page.get_by_role("button", name="Model: Deep")).to_be_visible()


def test_an_admin_reaches_the_ai_settings_from_the_model_menu(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store, (dash,) = _store_with("Plant")
    models = [ModelChoice("test", label="Fast"), "bogus:x"]
    _serve_app(
        page, store, f"/asset/{dash}", project_dir=tmp_path, agent=True, agent_models=models
    )
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    page.get_by_role("button", name="Model: Fast").click()
    listbox = page.get_by_role("listbox", name="Model")
    expect(listbox.get_by_role("option", name=re.compile("^bogus:x"))).to_have_attribute(
        "aria-disabled", "true"
    )
    page.get_by_role("button", name="Manage models in Admin").click()
    wait_until(lambda: page.evaluate("location.pathname") == "/admin/ai", page)


def test_a_model_added_in_admin_is_offered_in_the_picker_without_a_reload(page, tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    store, (dash,) = _store_with("Plant")
    models = [ModelChoice("test", label="Fast"), "bogus:x"]
    _serve_app(
        page, store, f"/asset/{dash}", project_dir=tmp_path, agent=True, agent_models=models
    )
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    page.get_by_role("button", name="Model: Fast").click()
    page.get_by_role("button", name="Manage models in Admin").click()
    wait_until(lambda: page.evaluate("location.pathname") == "/admin/ai", page)
    page.evaluate("window.__not_reloaded = true")

    page.get_by_role("button", name="Add model").click()
    drawer = page.locator(".flowdash-admin-model-drawer")
    expect(drawer.get_by_role("button", name="Assistant", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(drawer.get_by_role("button", name="Explore", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    drawer.get_by_label("Model id").fill("openai:gpt-6.2-sol")
    drawer.get_by_label("Label").fill("Sol")
    drawer.get_by_role("button", name="Save").click()
    expect(drawer).not_to_be_visible()
    models_table = page.locator(".flowdash-admin-models")
    expect(models_table).to_contain_text("Sol")
    expect(models_table).not_to_contain_text("Hidden: offered to no one")
    ai = load_project(tmp_path / PROJECT_FILE).get("ai")
    assert ai["models"] == [{"id": "openai:gpt-6.2-sol", "label": "Sol"}]

    page.get_by_role("button", name="Home", exact=True).first.click()
    page.get_by_text("Plant").first.click()
    page.get_by_text("note tile").first.wait_for()
    assert page.evaluate("window.__not_reloaded") is True
    open_assistant(page)
    page.get_by_role("button", name="Model: Fast").click()
    listbox = page.get_by_role("listbox", name="Model")
    expect(listbox.get_by_role("option", name=re.compile("^Sol"))).to_be_visible()
