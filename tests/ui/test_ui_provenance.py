"""UI tests of "How was this made?": a node the agent added shows the request that made it."""

import re
import sys

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_agents import RunState, events as ev
from pydantic_ai import Agent

from panel_flowdash.agent import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, MemoryAssetStore
from panel_flowdash.turns import agent_edits
from tests._helpers.agent import scripted
from tests._helpers.editors import _editor
from tests._helpers.ui.report import DOC as REPORT_DOC, REPORT as REPORT_BLOCK
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import DASHBOARD_LOAD_TIMEOUT, ask_button, in_session, open_assistant, serve_component

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


def _report(apps):
    """Write what the agent session did and where every thread is, for a run that never answered."""
    import threading
    import traceback

    lines = []
    for app in apps:
        session = app._agent_session
        runner = session.runner if session is not None else None
        lines.append(f"session {session} running {getattr(runner, 'running', None)}")
        if runner is not None:
            lines += [
                f"event {type(e).__name__} {getattr(e, 'run_id', None)}"
                for e in runner.state.events[-15:]
            ]
    lines += [f"thread {thread.name}" for thread in threading.enumerate()]
    for tid, frame in sys._current_frames().items():
        lines.append(f"stack {tid}\n" + "".join(traceback.format_stack(frame)[-8:]))
    sys.stdout.write("\n".join(lines) + "\n")


def _ask_for_a_note(page, apps=None):
    store, (dash,) = _store_with("Plant")
    agent = Agent(
        scripted(("add_node", {"component": "Test/note"})),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    apps = [] if apps is None else apps
    _serve_app(page, store, f"/asset/{dash}", apps, agent=agent)
    page.get_by_text("note tile").first.wait_for()
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill("Add another note")
    chat.press("Enter")
    try:
        page.get_by_text(re.compile(r"Done: Added node 'note_[0-9a-f]{6}'\.")).wait_for(
            timeout=20000
        )
    except Exception:
        _report(apps)
        raise
    editor = apps[0]._editor
    wait_until(lambda: len(editor._tile_items) == 2, page, timeout=20000)
    added = next(
        i["instance_id"] for i in editor._tile_items if editor.made_by_agent(i["instance_id"])
    )
    return editor, added


def test_the_sidecars_history_tab_shows_how_a_node_the_agent_added_was_made(page):
    _, added = _ask_for_a_note(page)
    ask_button(page).click()
    page.get_by_role("button", name="Dataflow", exact=True).click()
    page.locator(f".react-flow__node[data-id='{added}']").click()
    expect(page.get_by_role("button", name="How was this made?")).to_have_count(0)
    page.locator(".fd-sidecar").get_by_role("tab", name="History").click()

    expect(page.get_by_text("How this was made", exact=True)).to_be_visible()
    view = page.locator(".span-view")
    expect(view.locator(".sv-question")).to_have_text("Add another note")
    expect(view.locator(".tool-call-card", has_text="add_node")).to_be_visible()
    expect(view.locator(".model-call-card").first).to_be_visible()
    expect(view.get_by_text("Published", exact=True)).to_be_visible()
    expect(page.locator(".flowdash-inspect-sheet .span-view")).to_have_count(0)
    # The Save and Done buttons stay reachable.
    expect(page.get_by_role("button", name="Done")).to_be_visible()

    page.locator(".fd-sidecar").get_by_role("tab", name="Settings").click()
    expect(page.locator(".span-view")).to_be_hidden()


def test_the_tile_menu_shows_it_and_a_viewer_sees_their_own_request_in_full(page):
    apps = []
    editor, _added = _ask_for_a_note(page, apps)
    ask_button(page).click()
    page.get_by_role("button", name="Done").click()
    page.get_by_role("button", name="Save and leave").click()
    wait_until(lambda: not editor.editable, page, timeout=8000)

    page.locator(".flowdash-tile").last.hover()
    page.locator(".flowdash-tile").last.get_by_role("button", name=re.compile("^More for")).click()
    page.get_by_role("menuitem", name="How was this made?").click()
    sheet = page.locator(".flowdash-inspect-sheet")
    expect(sheet.locator(".sv-question")).to_have_text("Add another note")

    # Viewing only, the person who asked still sees their own request.
    shown = editor._span_view
    editor.read_only = True
    wait_until(lambda: editor._span_view not in (None, shown), page, timeout=8000)
    expect(sheet.locator(".sv-question")).to_have_text("Add another note")
    page.get_by_role("button", name="Close inspector").click()
    wait_until(lambda: not editor._inspect_dialog.open, page, timeout=8000)
    expect(sheet.locator(".sv-question")).to_be_hidden()
    # In view mode the bar's Ask docks the Explore feed, so the drawer is opened as a
    # link's ?open=history opens it.
    apps[0]._agent_session.drawer.open = True
    page.locator(".run-details button").click()
    expect(page.get_by_role("dialog").locator(".sv-question")).to_have_text("Add another note")


def test_the_side_sheet_closes_when_editing_starts(page):
    editor, _added = _ask_for_a_note(page)
    ask_button(page).click()
    page.get_by_role("button", name="Done").click()
    page.get_by_role("button", name="Save and leave").click()
    wait_until(lambda: not editor.editable, page, timeout=8000)
    page.locator(".flowdash-tile").last.hover()
    page.locator(".flowdash-tile").last.get_by_role("button", name=re.compile("^More for")).click()
    page.get_by_role("menuitem", name="How was this made?").click()
    sheet = page.locator(".flowdash-inspect-sheet")
    expect(sheet.locator(".sv-question")).to_have_text("Add another note")

    page.get_by_role("button", name="Edit").click()
    wait_until(lambda: editor.editable, page, timeout=8000)
    # The sheet closes with the switch to edit mode, which the browser shows once it
    # has rendered the editor.
    expect(page.get_by_role("button", name="Done")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(sheet.locator(".sv-question")).to_be_hidden(timeout=DASHBOARD_LOAD_TIMEOUT)
    assert not editor._inspect_dialog.open
    # Save and Done are no longer covered, and the workspace has its width back.
    page.get_by_role("button", name="Done").click(trial=True)
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)
    # The sidecar's History tab takes over what the sheet showed.
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_role("tab", name="History", selected=True)).to_be_visible(timeout=8000)
    expect(sidecar.locator(".sv-question")).to_have_text("Add another note")


def test_someone_elses_request_is_redacted_for_viewers_and_for_restricted_nodes(page):
    store = MemoryAssetStore()
    editor = _editor(store, finance=True)
    editor.new_dashboard("Pay")
    with agent_edits(run="run-a", question="Double the number"):
        editor.add_component("T/number", instance_id="base")
    with agent_edits(run="run-s", question="Show salaries"):
        editor.add_component("T/secret", instance_id="secret")
    editor.agent_state = RunState.from_events(
        [
            ev.RunStarted(run_id="run-a", input="Double the number", timestamp=0),
            ev.ToolCallStart(tool_call_id="c", tool_name="add_node", run_id="run-a", timestamp=1),
            ev.ToolCallResult(tool_call_id="c", content="ok", run_id="run-a", timestamp=2),
            ev.RunFinished(run_id="run-a", timestamp=3),
        ]
    )
    editor.authorize_component = lambda entry: entry.app_id != "T/secret"
    editor.read_only = True
    editor.editable = False
    serve_component(page, editor)

    page.locator(".flowdash-tile").first.hover()
    page.get_by_role("button", name=re.compile("^More for")).first.click()
    page.get_by_role("menuitem", name="How was this made?").click()
    sheet = page.locator(".flowdash-inspect-sheet")
    expect(sheet.locator(".sv-question")).to_have_text("The question is hidden.")
    expect(sheet.locator(".tool-call-card", has_text="add_node")).to_be_visible()
    expect(sheet.get_by_text("Double the number")).to_have_count(0)

    editor.show_how_made("secret")
    expect(sheet.get_by_text("Made by the assistant", exact=False)).to_be_visible()
    expect(sheet.get_by_text("Show salaries")).to_have_count(0)
    expect(sheet.get_by_text("Added secret")).to_have_count(0)


def _left_edges_match(*locators):
    lefts = [locator.bounding_box()["x"] for locator in locators]
    return max(lefts) - min(lefts) <= 1


@pytest.mark.parametrize("width", [1280, 900])
def test_the_caption_lines_up_with_the_request_in_the_history_tab(page, width):
    _, added = _ask_for_a_note(page)
    ask_button(page).click()
    page.get_by_role("button", name="Dataflow", exact=True).click()
    page.locator(f".react-flow__node[data-id='{added}']").click()
    page.locator(".fd-sidecar").get_by_role("tab", name="History").click()
    page.set_viewport_size({"width": width, "height": 900})

    caption = page.locator(".fd-history-caption")
    content = page.locator(".span-view .sv-question")
    expect(content).to_be_visible()
    wait_until(lambda: _left_edges_match(caption, content), page, timeout=5000)


@pytest.mark.parametrize("width", [1280, 420])
def test_the_title_lines_up_with_the_request_in_the_side_sheet(page, width):
    editor, added = _ask_for_a_note(page)
    ask_button(page).click()
    page.get_by_role("button", name="Done").click()
    page.get_by_role("button", name="Save and leave").click()
    wait_until(lambda: not editor.editable, page, timeout=8000)
    page.set_viewport_size({"width": width, "height": 900})

    page.locator(".flowdash-tile").last.hover()
    page.locator(".flowdash-tile").last.get_by_role("button", name=re.compile("^More for")).click()
    page.get_by_role("menuitem", name="How was this made?").click()
    sheet = page.locator(".flowdash-inspect-sheet")
    header = sheet.locator(".flowdash-inspect-header")
    title = header.get_by_text(editor._instance_title(added), exact=True)
    caption = header.get_by_text("How this was made", exact=True)
    content = sheet.locator(".span-view .sv-question")
    expect(content).to_be_visible()
    wait_until(lambda: _left_edges_match(caption, title, content), page, timeout=5000)


def _report_run_state():
    return RunState.from_events(
        [
            ev.RunStarted(run_id="r1", input="How much does the plant make?", timestamp=0),
            ev.ToolCallStart(tool_call_id="c1", tool_name="add_node", run_id="r1", timestamp=1),
            ev.ToolCallResult(tool_call_id="c1", content="ok", run_id="r1", timestamp=2),
            ev.RunFinished(run_id="r1", timestamp=3),
        ]
    )


def _report_editor():
    from panel_flowdash import FlowDash

    editor = FlowDash({}, notifications=False, editable=False)
    editor.import_dashboard(REPORT_DOC + REPORT_BLOCK)
    editor.agent_state = _report_run_state()
    return editor


def _serve_provenance_app(page, kind=REPORT_KIND):
    from panel_flowdash.auth import resolve_identity

    source = _report_editor()
    store = MemoryAssetStore()
    model = source.to_model()
    model.kind = kind
    model.user_id = resolve_identity().user
    store.save_asset(model)
    source.dispose()

    apps = []
    page.set_viewport_size({"width": 1280, "height": 900})
    _serve_app(page, store, f"/asset/{model.asset_id}", apps, include_builtin_components=True)
    shown = page.locator(".flowdash-report") if kind == REPORT_KIND else page
    expect(shown.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    editor = apps[0]._editor
    in_session(page, editor, lambda: setattr(editor, "agent_state", _report_run_state()))
    return editor


def test_how_was_this_made_opens_the_sheet_in_report_view(page):
    _serve_provenance_app(page)
    report = page.locator(".flowdash-report")

    # Click "How was this made?" under "Answered by the assistant".
    report.locator(".fd-report-how-made").click()

    paper = page.locator(".flowdash-inspect-sheet .MuiDrawer-paper")
    expect(paper).to_be_visible(timeout=8000)
    expect(paper.get_by_text("How this was made", exact=True)).to_be_visible()
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    expect(page.locator(".fd-ask-row.flowdash-inspecting")).to_have_count(1)

    # Entering Report edit mode while the sheet is open keeps it visible.
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(report.locator(".fd-report-block-turn").first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(paper).to_be_visible(timeout=8000)
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    expect(page.locator(".fd-ask-row.flowdash-inspecting")).to_have_count(1)

    paper.get_by_role("button", name="Close inspector").click()
    expect(paper).to_be_hidden(timeout=8000)
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)

    # In Report edit mode, both modal dialogs (Settings) and the inspect sheet work, and
    # switching to Dataflow hands the open sheet over to the sidecar's History tab.
    page.get_by_role("button", name="Settings", exact=True).click()
    settings = page.get_by_role("dialog")
    expect(settings.get_by_text("Dashboard settings")).to_be_visible(timeout=8000)
    settings.get_by_role("button", name="Close").first.click()
    expect(settings).to_be_hidden(timeout=8000)

    report.locator(".fd-report-how-made").click()
    expect(paper).to_be_visible(timeout=8000)
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    expect(page.locator(".fd-ask-row.flowdash-inspecting")).to_have_count(1)

    page.get_by_role("button", name="Dataflow", exact=True).click()
    expect(paper).to_be_hidden(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_role("tab", name="History", selected=True)).to_be_visible(timeout=8000)
    expect(sidecar.locator(".sv-question")).to_have_text("How much does the plant make?")


def test_editing_from_explore_hands_the_open_sheet_to_the_history_tab(page):
    editor = _serve_provenance_app(page, kind=DASHBOARD_KIND)
    in_session(page, editor, lambda: setattr(editor, "surface", "explore"))
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    in_session(page, editor, lambda: editor.show_how_made("output"))
    paper = page.locator(".flowdash-inspect-sheet .MuiDrawer-paper")
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")

    # Edit leaves Explore for the workspace, whose sidecar takes over what the sheet showed.
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("button", name="Done", exact=True).filter(visible=True)).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(paper).to_be_hidden(timeout=8000)
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_role("tab", name="History", selected=True)).to_be_visible(timeout=8000)
    expect(sidecar.locator(".sv-question")).to_have_text("How much does the plant make?")


def test_editing_a_report_from_explore_keeps_the_open_sheet(page):
    editor = _serve_provenance_app(page)
    in_session(page, editor, lambda: setattr(editor, "surface", "explore"))
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    in_session(page, editor, lambda: editor.show_how_made("output"))
    paper = page.locator(".flowdash-inspect-sheet .MuiDrawer-paper")
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")

    # A report is edited in the Report view, which has no sidecar, so the sheet stays open.
    page.get_by_role("button", name="Edit", exact=True).click()
    report = page.locator(".flowdash-report")
    expect(report.locator(".fd-report-block-turn").first).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    expect(report.get_by_role("button", name="Insert a block at the start")).to_be_visible(
        timeout=DASHBOARD_LOAD_TIMEOUT
    )
    assert editor.surface == "report" and editor.editable
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    expect(page.locator(".fd-sidecar")).to_be_hidden()


def test_turning_provenance_off_removes_the_history_tab_in_place(page):
    editor = _serve_provenance_app(page, kind=DASHBOARD_KIND)
    in_session(page, editor, lambda: setattr(editor, "surface", "explore"))
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    in_session(page, editor, lambda: editor.show_how_made("output"))
    page.get_by_role("button", name="Edit", exact=True).click()
    sidecar = page.locator(".fd-sidecar")
    expect(sidecar.get_by_role("tab", name="History", selected=True)).to_be_visible(timeout=8000)
    expect(sidecar.locator(".sv-question")).to_have_text("How much does the plant make?")

    in_session(page, editor, lambda: setattr(editor, "provenance", False))
    expect(sidecar.get_by_role("tab", name="History")).to_have_count(0, timeout=8000)
    expect(sidecar.get_by_role("tab", name="Settings", selected=True)).to_be_visible()
    expect(sidecar.locator(".sv-question")).to_have_count(0)

    in_session(page, editor, lambda: setattr(editor, "provenance", True))
    history = sidecar.get_by_role("tab", name="History")
    expect(history).to_be_visible(timeout=8000)
    expect(sidecar.get_by_role("tab", name="Settings", selected=True)).to_be_visible()
    history.click()
    expect(sidecar.locator(".sv-question")).to_have_text("How much does the plant make?")


def test_how_was_this_made_works_from_explore_and_dashboard_surfaces(page):
    editor = _report_editor()
    page.set_viewport_size({"width": 1280, "height": 900})
    serve_component(page, editor)

    paper = page.locator(".flowdash-inspect-sheet .MuiDrawer-paper")

    # Dashboard surface via the tile menu.
    tile = page.locator(".flowdash-tile").last
    tile.hover()
    tile.get_by_role("button", name=re.compile("^More for")).click()
    page.get_by_role("menuitem", name="How was this made?").click()
    expect(paper).to_be_visible(timeout=8000)
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    paper.get_by_role("button", name="Close inspector").click()
    expect(paper).to_be_hidden(timeout=8000)

    # Explore surface: the sheet and Explore's trace dialog are both hosted and open cleanly.
    in_session(page, editor, lambda: setattr(editor, "surface", "explore"))
    expect(page.locator(".flowdash-explore")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    in_session(page, editor, lambda: editor.show_how_made("output"))
    expect(paper).to_be_visible(timeout=8000)
    expect(paper.get_by_text("How this was made", exact=True)).to_be_visible()
    expect(paper.locator(".sv-question")).to_have_text("How much does the plant make?")
    expect(page.locator(".fd-ask-row.flowdash-inspecting")).to_have_count(1)

    paper.get_by_role("button", name="Close inspector").click()
    expect(paper).to_be_hidden(timeout=8000)
    expect(page.locator(".flowdash-inspecting")).to_have_count(0)

    in_session(page, editor, lambda: editor.explore_feed._open_trace("r1"))
    trace = page.locator(".fd-answer-trace")
    expect(trace.get_by_text("The trace of this answer")).to_be_visible(timeout=8000)
