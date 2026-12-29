"""UI tests of the edit history in the assistant's drawer: reverting to an earlier version."""

import re

import pytest
from panel.io.state import set_curdoc
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.util import _dialogs, open_dialog
from tests._helpers.agent import scripted
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import open_assistant

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _opened_row(page):
    """The history row of the dashboard as opened, not the tooltip showing its detail."""
    return page.locator(".MuiListItemText-root", has_text="Opened the dashboard")


def test_reverting_from_the_drawer_restores_the_canvas(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)

    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    editor = apps[0]._editor
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=20000)
    wait_until(lambda: not editor.edit_history.busy, page, timeout=20000)
    wait_until(lambda: len(editor.edit_history.versions) == 2, page, timeout=20000)

    page.get_by_role("button", name="Artifacts").click()
    # One item for the request, with the dashboard as opened folded below it.
    expect(page.get_by_text("Add another note")).to_be_visible()
    page.get_by_text(re.compile(r" edited$")).click()
    _opened_row(page).click()
    revert = page.get_by_role("button", name="Revert to v1")
    revert.click()
    wait_until(lambda: len(editor._tile_items) == 1, page, timeout=20000)
    expect(page.get_by_text(re.compile(r"^v1\b.*\bapplied\b"))).to_be_visible(timeout=10000)
    # The button stops spinning: v1 is applied, so it is gone, and nothing else is loading.
    expect(revert).to_have_count(0)
    expect(page.locator(".MuiButton-loading")).to_have_count(0)
    assert editor.edit_history.artifact.applied == 1
    assert errors == []


def test_the_history_is_there_after_a_reload_and_reverts(page):
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    _serve_app(page, store, f"/asset/{dash}?edit=true", apps, agent=agent)

    page.get_by_role("button", name="Done").wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    editor = apps[0]._editor
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=20000)
    wait_until(lambda: not editor.edit_history.busy, page, timeout=20000)
    page.get_by_role("button", name="Save", exact=True).click()
    wait_until(lambda: not editor.dirty, page, timeout=10000)

    page.reload()
    page.get_by_role("button", name="Done").wait_for()
    wait_until(lambda: len(apps) == 2, page, timeout=10000)
    editor = apps[1]._editor
    assert len(editor._tile_items) == 2
    open_assistant(page)
    page.get_by_role("button", name="Artifacts").click()
    expect(page.locator(".MuiListItemText-primary", has_text="Add another note")).to_be_visible(
        timeout=10000
    )
    page.get_by_text(re.compile(r" edited$")).click()
    _opened_row(page).click()
    revert = page.get_by_role("button", name="Revert to v1")
    revert.click()
    wait_until(lambda: len(editor._tile_items) == 1, page, timeout=20000)
    expect(page.get_by_text(re.compile(r"^v1\b.*\bapplied\b"))).to_be_visible(timeout=10000)
    expect(page.locator(".MuiButton-loading")).to_have_count(0)
    assert errors == []


def test_a_history_of_a_newer_format_is_named_in_the_drawer(page):
    store, (dash,) = _store_with("Plant")
    store.append_history(dash, {"flowdash_history": 99})
    agent = Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _serve_app(page, store, f"/asset/{dash}?edit=true", agent=agent)
    page.get_by_role("button", name="Done").wait_for()
    open_assistant(page)
    # The notice is a row of the stack on the drawer's input; its description
    # may be cut short there, so the row's text is checked rather than its visibility.
    row = page.locator(".pa-ns-row:visible").filter(has_text="The edit history can't be shown")
    expect(row).to_be_visible(timeout=10000)
    expect(row).to_contain_text("History was written by a newer FlowDash")


def test_a_refused_revert_says_why_and_stops_spinning(page, monkeypatch):
    from panel_flowdash.history import EditHistory

    def refuse(self, artifact, version):
        raise PermissionError("That would bring back 'secret', which you may not use here.")

    monkeypatch.setattr(EditHistory, "_on_apply", refuse)
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    editor = apps[0]._editor
    wait_until(lambda: len(editor.edit_history.versions) == 2, page, timeout=20000)

    page.get_by_role("button", name="Artifacts").click()
    page.get_by_text(re.compile(r" edited$")).click()
    _opened_row(page).click()
    revert = page.get_by_role("button", name="Revert to v1")
    revert.click()
    expect(page.get_by_text("which you may not use here").first).to_be_visible(timeout=10000)
    expect(revert).to_be_enabled()
    expect(page.locator(".MuiButton-loading")).to_have_count(0)
    assert len(editor._tile_items) == 2 and editor.edit_history.artifact.applied == 2


@pytest.fixture
def wind_app(page, tmp_path, monkeypatch):
    import importlib.util
    import sys

    from panel_flowdash import MemoryAssetStore
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.auth import resolve_identity
    from panel_flowdash.registry import build_registry
    from tests._helpers.ui.wind_energy import EXAMPLE, EXAMPLE_LOAD_TIMEOUT

    from .util import serve_component

    if not (EXAMPLE / "_data" / "turbines.csv.gz").exists():
        pytest.skip("Example data not available.")
    # Headless Chromium draws WebGL in software, where the turbine map's 71,790 points
    # stalled the page for up to a minute when the grid reflowed after the added tile.
    # The revert is what this measures, so the map's deck.gl scripts fail to load.
    page.route(re.compile(r".*/deck\.gl@[^/]+/"), lambda route: route.abort())
    monkeypatch.setenv("WIND_ENERGY_DB", str(tmp_path / "dashboards.db"))
    monkeypatch.setattr(sys, "path", [str(EXAMPLE), *sys.path])
    spec = importlib.util.spec_from_file_location("wind_energy_init", EXAMPLE / "__init__.py")
    project = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(project)
    project.store.close()
    store = MemoryAssetStore()
    project.seed_dashboards(store, resolve_identity().user)
    registry = build_registry(EXAMPLE)
    apps = []

    def app():
        agent = Agent(
            scripted(("set_settings", {"settings": {"description": "Edited by the agent"}})),
            deps_type=FlowDashDeps,
            toolsets=[dashboard_toolset()],
        )
        apps.append(
            FlowDashApp(
                registry=registry,
                store=store,
                home_dashboard="wind-overview",
                notifications=False,
                propagate_failures=project.propagate_failures,
                settings_class=project.settings_class,
                editor_options=project.editor_options,
                page_options=project.page_options,
                agent=agent,
            )
        )
        return apps[-1]

    serve_component(page, {"/": app, "/asset/[^/]+": app}, suffix="/asset/wind-overview?edit=true")
    page.get_by_role("button", name="Done").wait_for(timeout=EXAMPLE_LOAD_TIMEOUT)
    yield apps
    for name in list(sys.modules):
        if name.split(".")[0] in {"Sources", "Controls", "Transforms", "Views", "Explore"}:
            del sys.modules[name]


@pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index")
def test_reverting_a_large_dashboard_ends_quickly(page, wind_app, monkeypatch):
    import time

    from panel_flowdash.editor import FlowDash

    full_loads, reverts = [], []
    load, restore = FlowDash._hydrate_model, FlowDash._restore_version

    def counted(self, *args, **kwargs):
        if self._history_quiet:
            full_loads.append(args)
        return load(self, *args, **kwargs)

    def timed(self, *args, **kwargs):
        start = time.monotonic()
        try:
            return restore(self, *args, **kwargs)
        finally:
            reverts.append(time.monotonic() - start)

    monkeypatch.setattr(FlowDash, "_hydrate_model", counted)
    monkeypatch.setattr(FlowDash, "_restore_version", timed)

    page.keyboard.press("ControlOrMeta+k")
    search = page.get_by_role("combobox", name=re.compile("^Search dashboards"))
    search.press_sequentially("markdown")
    search.press("Enter")
    editor = wind_app[0]._editor
    wait_until(lambda: any(i["component_id"] == "Text/Markdown" for i in editor._tile_items), page)
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Describe it")
    chat.press("Enter")
    wait_until(lambda: editor.settings.description == "Edited by the agent", page, timeout=20000)
    wait_until(lambda: not editor.edit_history.busy, page, timeout=20000)

    # The browser renders this dashboard slowly on busy runners, so the steps get its load timeout.
    from tests._helpers.ui.wind_energy import EXAMPLE_LOAD_TIMEOUT

    page.get_by_role("button", name="Artifacts").click(timeout=EXAMPLE_LOAD_TIMEOUT)
    page.get_by_text(re.compile(r" edited$")).click(timeout=EXAMPLE_LOAD_TIMEOUT)
    _opened_row(page).click(timeout=EXAMPLE_LOAD_TIMEOUT)
    page.get_by_role("button", name="Revert to v1").click(timeout=EXAMPLE_LOAD_TIMEOUT)
    wait_until(lambda: editor.edit_history.artifact.applied == 1, page, timeout=10000)
    expect(page.get_by_text(re.compile(r"^v1\b.*\bapplied\b"))).to_be_visible(
        timeout=EXAMPLE_LOAD_TIMEOUT
    )
    # The Apply bar hides once v1 is applied; only a spinner left on screen counts.
    expect(page.locator(".MuiButton-loading:visible")).to_have_count(
        0, timeout=EXAMPLE_LOAD_TIMEOUT
    )
    # Only what changed is patched: the dashboard is not loaded again.
    assert full_loads == []
    # Timed in Python, without the click and the round trips: on a desktop the
    # revert takes 0.15 s and loading this dashboard in full 1 to 2 s, so 5 s
    # holds on a runner 15 times slower, where a full load would not.
    assert len(reverts) == 1 and reverts[0] < 5, reverts
    assert not any(i["component_id"] == "Text/Markdown" for i in editor._tile_items)
    assert editor.settings.description == ""


def test_escape_answers_the_overwrite_question_with_keep(page):
    """Escape cancels the question, so the agent's apply ends and the user's edits stay."""
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, editor_options={"history": False})

    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    editor = apps[0]._editor
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=20000)
    session = apps[0]._agent_session
    wait_until(lambda: not session.runner.state.running, page, timeout=20000)
    # Edits the agent has not seen, so reverting asks before dropping them.
    editor.add_component("Test/note")
    chat.fill("Thanks")
    chat.press("Enter")
    state = session.runner.state
    wait_until(lambda: len(state.runs) == 2 and not state.running, page, timeout=20000)
    editor.add_component("Test/note")
    wait_until(lambda: len(editor._tile_items) == 4, page, timeout=20000)

    page.get_by_role("button", name="Artifacts").click()
    # Undo applies v1, the agent's version; the history may group v2 with it or not.
    page.get_by_role("button", name="Undo", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Apply version 1?")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    # The apply is answered, so its button stops spinning and the canvas keeps the edit.
    expect(page.locator(".MuiButton-loading")).to_have_count(0)
    assert len(editor._tile_items) == 4


def test_replacing_the_overwrite_question_cancels_the_apply(page):
    """Another dialog replacing "Apply version N?" answers it with Keep, so the apply ends."""
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = []
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent, editor_options={"history": False})

    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    editor = apps[0]._editor
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=20000)
    session = apps[0]._agent_session
    wait_until(lambda: not session.runner.state.running, page, timeout=20000)
    editor.add_component("Test/note")
    chat.fill("Thanks")
    chat.press("Enter")
    state = session.runner.state
    wait_until(lambda: len(state.runs) == 2 and not state.running, page, timeout=20000)
    editor.add_component("Test/note")
    wait_until(lambda: len(editor._tile_items) == 4, page, timeout=20000)

    page.get_by_role("button", name="Artifacts").click()
    page.get_by_role("button", name="Undo", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Apply version 1?")).to_be_visible()

    doc = next(d for d, shown in list(_dialogs.items()) if shown.title == "Apply version 1?")

    def replace():
        with set_curdoc(doc):
            open_dialog("Details", "Something else to read")

    doc.add_next_tick_callback(replace)

    expect(dialog.get_by_text("Something else to read")).to_be_visible()
    expect(dialog.get_by_text("Apply version 1?")).to_have_count(0)
    # The apply is answered, so its button stops spinning and the canvas keeps the edit.
    expect(page.locator(".MuiButton-loading")).to_have_count(0)
    assert len(editor._tile_items) == 4
    # The replacement stays open: the cancel did not close it.
    page.wait_for_timeout(300)
    expect(dialog.get_by_text("Something else to read")).to_be_visible()
