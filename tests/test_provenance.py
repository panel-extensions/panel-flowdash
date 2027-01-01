import pytest
from panel_agents import RunState, events as ev

from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.turns import agent_edits
from panel_flowdash.ui.provenance import NOT_RECORDED
from tests._helpers.editors import _editor


@pytest.fixture
def editor():
    editor = _editor(MemoryAssetStore(), finance=True)
    editor.new_dashboard("Mine")
    editor.add_component("T/number", instance_id="mine")
    with agent_edits(run="run-1", question="Double it"):
        editor.add_component("T/doubler", instance_id="double")
    # As a wide window's browser reports it, so the open sheet reserves its column.
    editor._inspect_dialog.placement = "column"
    yield editor
    editor.dispose()


def _run(run_id="run-1", question="Double it") -> list[ev.Event]:
    return [
        ev.RunStarted(run_id=run_id, input=question, timestamp=0),
        ev.ToolCallStart(
            tool_call_id=f"{run_id}-c", tool_name="add_node", run_id=run_id, timestamp=1
        ),
        ev.ToolCallResult(tool_call_id=f"{run_id}-c", content="ok", run_id=run_id, timestamp=2),
        ev.RunFinished(run_id=run_id, timestamp=3),
    ]


def _sheet(editor):
    return editor._inspect_dialog


def _shown(sheet):
    """What the sheet shows below the header the shell draws."""
    return list(sheet.body.objects[0].objects) if sheet.body.objects else []


def _sheet_text(sheet) -> str:
    return "\n".join([sheet.caption, sheet.title, _texts(_shown(sheet))])


def _texts(objects) -> str:
    out = []
    for obj in objects:
        out.append(str(getattr(obj, "object", "") or getattr(obj, "label", "") or ""))
        out.append(_texts(getattr(obj, "objects", [])))
    return "\n".join(out)


def _history_span(inspector):
    return inspector._history_release.__self__


@pytest.fixture
def viewing(editor):
    """The editor in view mode, where the action opens the side sheet."""
    editor.editable = False
    return editor


def test_only_nodes_an_agent_request_created_offer_how_it_was_made(editor):
    assert editor.made_by_agent("double") and not editor.made_by_agent("mine")
    assert editor.origin_turn("double").run == "run-1"
    assert editor.origin_turn("missing") is None
    editor.provenance = False
    assert not editor.made_by_agent("double")


def test_how_it_was_made_shows_the_span_of_the_run(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    sheet = _sheet(viewing)
    assert sheet.opened
    span = _shown(sheet)[0]
    assert "span-view" in span.css_classes
    assert "Double it" in span.objects[0].object
    assert viewing._inspected_id == "double"


def test_in_edit_mode_it_opens_the_sidecars_history_tab(editor):
    editor.agent_state = RunState.from_events(_run())
    editor._flow.selection = {"nodes": ["double"], "edges": []}
    assert editor._inspector._history_column is None
    editor.show_how_made("double")
    assert not _sheet(editor).opened
    inspector = editor._inspector
    assert editor._flow.selection["nodes"] == ["double"]
    assert inspector._shown == ("node", "double")
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"
    history = inspector._history_column.objects
    assert "fd-history-caption" in history[0].css_classes
    assert "span-view" in history[1].css_classes
    span = _history_span(inspector)
    assert not span._released
    inspector.refresh(force=True)
    assert span._released


def test_a_side_sheet_open_when_editing_starts_hands_over_to_the_history_tab(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    assert _sheet(viewing).opened
    viewing.editable = True
    assert not _sheet(viewing).opened
    inspector = viewing._inspector
    assert inspector._shown == ("node", "double")
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"


def test_viewers_see_someone_elses_request_redacted_and_their_own_in_full(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.read_only = True
    viewing.show_how_made("double")
    assert "The question is hidden." in _shown(_sheet(viewing))[0].objects[0].object
    assert viewing.run_redacted("run-1")
    viewing.note_own_run("run-1")
    assert not viewing.run_redacted("run-1")
    viewing.show_how_made("double")
    assert "Double it" in _shown(_sheet(viewing))[0].objects[0].object


def test_a_request_that_made_a_restricted_node_is_redacted():
    editor = _editor(MemoryAssetStore(), finance=True)
    editor.new_dashboard("Pay")
    with agent_edits(run="run-s", question="Show salaries"):
        editor.add_component("T/secret", instance_id="secret")
    editor.agent_state = RunState.from_events(_run("run-s", "Show salaries"))
    assert not editor.run_redacted("run-s")
    editor.authorize_component = lambda entry: entry.app_id != "T/secret"
    assert editor.run_redacted("run-s")
    editor.editable = False
    editor.show_how_made("secret")
    assert "Show salaries" not in _sheet_text(_sheet(editor))
    editor.dispose()


def test_a_run_without_recorded_steps_falls_back_to_the_turn(viewing):
    # A stored history restores the run and its versions, but not its steps.
    viewing.agent_state = RunState.from_events(
        [ev.RunStarted(run_id="run-1", input="Double it"), ev.RunFinished(run_id="run-1")]
    )
    viewing.show_how_made("double")
    text = _sheet_text(_sheet(viewing))
    assert "Double it" in text and "Added double." in text
    assert "Made by the assistant on" in text and NOT_RECORDED in text
    assert "Model requests" not in text
    viewing.read_only = True
    text = _sheet_text(_sheet(viewing))
    assert "Double it" not in text and "Added double." not in text


def test_later_changes_are_listed_and_open_their_request(viewing):
    viewing.editable = True
    with agent_edits(run="run-2", question="Rewire it"):
        viewing.connect("mine", "value", "double", "value")
    viewing.add_component("T/number", instance_id="other")
    viewing.end_turn()
    viewing.editable = False
    assert [t.run for t in viewing.later_turns("double")] == ["run-2"]
    viewing.agent_state = RunState.from_events([*_run(), *_run("run-2", "Rewire it")])
    viewing.show_how_made("double")
    later = _shown(_sheet(viewing))[-1]
    assert "flowdash-provenance-later" in later.css_classes
    assert "Changed later by 1 request" in later.objects[0].object
    later.objects[1].clicks += 1
    sheet = _sheet(viewing)
    assert "How this was changed" in _sheet_text(sheet) and "Rewire it" in _sheet_text(sheet)


def test_nodes_made_by_a_person_open_nothing(viewing):
    viewing.show_how_made("mine")
    assert not _sheet(viewing).opened


def test_the_tile_menu_offers_how_it_was_made(viewing):
    tiles = viewing._inspect_tiles
    assert {"double", "mine"} <= set(tiles)

    def labels(tile):
        return [i["label"] for i in tile.menu]

    assert "How was this made?" in labels(tiles["double"])
    assert "How was this made?" not in labels(tiles["mine"])
    tiles["double"]._on_menu({"action": "how_made"})
    assert _sheet(viewing).opened
    viewing.provenance = False
    assert "How was this made?" not in labels(tiles["double"])


def test_closing_the_sheet_releases_the_span(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    span = viewing._span_view
    assert span is not None and not span._released
    header = span._header.object
    viewing._close_inspection_dialog()
    assert span._released and viewing._span_view is None
    viewing.agent_state.apply(
        ev.GuardrailFired(name="sql", message="Blocked", severity="block", run_id="run-1")
    )
    assert span._header.object == header


def test_replacing_the_sheet_releases_the_span(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    first = viewing._span_view
    viewing.show_how_made("double")
    assert first._released and viewing._span_view is not first
    assert not viewing._span_view._released


def test_the_sheet_follows_a_change_of_read_only(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    header = (_sheet(viewing).caption, _sheet(viewing).title)
    viewing.read_only = True
    # Re-rendered in place: still open, under the same header.
    assert _sheet(viewing).opened
    assert (_sheet(viewing).caption, _sheet(viewing).title) == header
    assert "The question is hidden." in _shown(_sheet(viewing))[0].objects[0].object


def test_a_request_that_changed_a_restricted_node_is_redacted():
    editor = _editor(MemoryAssetStore(), finance=True)
    editor.new_dashboard("Pay")
    editor.add_component("T/secret", instance_id="secret")
    editor.add_component("T/doubler", instance_id="double")
    with agent_edits(run="run-c", question="Double the salaries"):
        editor.connect("secret", "value", "double", "value")
    assert editor.origin_turn("double").run is None
    assert not editor.run_redacted("run-c")
    editor.authorize_component = lambda entry: entry.app_id != "T/secret"
    assert editor.run_redacted("run-c")
    editor.dispose()


def test_a_closed_sheet_stays_closed_when_read_only_changes(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    viewing._close_inspection_dialog()
    viewing.read_only = True
    assert not _sheet(viewing).opened and _sheet(viewing).body.objects == []
    assert viewing._span_view is None


def test_later_changes_say_at_least_when_a_summary_was_cut_short(viewing):
    viewing.editable = True
    with agent_edits(run="run-2", question="Rewire it"):
        viewing.connect("mine", "value", "double", "value")
    with agent_edits(run="run-3", question="Add many"):
        for i in range(10):
            viewing.add_component("T/number", instance_id=f"n{i}")
    viewing.editable = False
    assert "And 2 more changes" in viewing.turns[-1].summary
    viewing.show_how_made("double")
    later = _shown(_sheet(viewing))[-1]
    assert "Changed later by at least 1 request" in later.objects[0].object


@pytest.mark.parametrize("surface", ["report", "explore"])
def test_how_it_was_made_opens_the_hosted_sheet_on_report_and_explore(viewing, surface):
    viewing.agent_state = RunState.from_events(_run())
    viewing.surface = surface
    assert _sheet(viewing) in viewing._dialogs.objects
    assert viewing._dialogs in viewing._view.objects

    viewing.show_how_made("double")

    sheet = _sheet(viewing)
    assert sheet.opened
    assert "Double it" in _shown(sheet)[0].objects[0].object
    assert "flowdash-inspecting" in viewing._ask_row.css_classes


def test_a_sheet_opened_in_report_edit_mode_hands_over_when_returning_to_workspace(editor):
    editor.agent_state = RunState.from_events(_run())
    editor.surface = "report"
    editor.show_how_made("double")

    assert _sheet(editor).opened
    assert "flowdash-inspecting" in editor._ask_row.css_classes

    editor.surface = "workspace"

    assert not _sheet(editor).opened
    assert "flowdash-inspecting" not in editor._ask_row.css_classes
    inspector = editor._inspector
    assert inspector._shown == ("node", "double")
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"


def test_toggling_provenance_at_runtime_mounts_the_sheet():
    editor = _editor(MemoryAssetStore(), finance=True)
    editor.param.update(inspect_outputs=False, provenance=False)
    assert _sheet(editor) not in editor._dialogs.objects

    editor.provenance = True

    assert _sheet(editor) in editor._dialogs.objects
    editor.dispose()


@pytest.mark.parametrize("kind", ["how_made", "inspect"])
def test_disabling_provenance_and_inspect_outputs_closes_open_sheet(viewing, kind):
    viewing.inspect_outputs = True
    viewing.agent_state = RunState.from_events(_run())
    if kind == "how_made":
        viewing.show_how_made("double")
    else:
        viewing._on_inspect_clicked("double", viewing._inspect_tiles["double"])
    sheet = _sheet(viewing)
    span = viewing._span_view
    assert sheet.opened
    if kind == "how_made":
        assert span is not None and not span._released
    assert "flowdash-inspecting" in viewing._ask_row.css_classes

    viewing.param.update(provenance=False, inspect_outputs=False)

    assert not sheet.opened
    assert sheet.body.objects == []
    if span is not None:
        assert span._released
    assert viewing._span_view is None
    assert viewing._how_made_shown is None and viewing._inspected_id is None
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert sheet not in viewing._dialogs.objects


def test_disabling_provenance_alone_closes_how_made_sheet_but_keeps_sheet_mounted(viewing):
    viewing.inspect_outputs = True
    viewing.agent_state = RunState.from_events(_run())
    viewing.show_how_made("double")
    sheet = _sheet(viewing)
    span = viewing._span_view
    assert sheet.opened and span is not None

    viewing.provenance = False

    assert not sheet.opened
    assert span._released and viewing._span_view is None
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert sheet in viewing._dialogs.objects


def test_disabling_inspect_outputs_closes_data_sheet_and_keeps_how_made_sheet(viewing):
    viewing.inspect_outputs = True
    viewing.agent_state = RunState.from_events(_run())
    tile = viewing._inspect_tiles["double"]
    viewing._on_inspect_clicked("double", tile)
    sheet = _sheet(viewing)
    assert sheet.opened and viewing._how_made_shown is None
    assert "flowdash-inspecting" in viewing._ask_row.css_classes

    viewing.inspect_outputs = False

    assert not sheet.opened
    assert viewing._inspected_id is None
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert sheet in viewing._dialogs.objects

    # Disabling inspect_outputs does not close a "How was this made?" sheet, and
    # disabling provenance does not close an "Inspect data" sheet.
    viewing.inspect_outputs = True
    viewing.show_how_made("double")
    assert sheet.opened
    viewing.inspect_outputs = False
    assert sheet.opened and viewing._how_made_shown is not None

    viewing._close_inspection_dialog()
    viewing.inspect_outputs = True
    viewing._on_inspect_clicked("double", viewing._inspect_tiles["double"])
    assert sheet.opened and viewing._how_made_shown is None
    viewing.provenance = False
    assert sheet.opened and viewing._inspected_id == "double"


@pytest.mark.parametrize("surface", ["report", "explore"])
def test_toggling_editable_on_report_or_explore_keeps_sheet_open(viewing, surface):
    viewing.agent_state = RunState.from_events(_run())
    viewing.surface = surface
    viewing.show_how_made("double")
    sheet = _sheet(viewing)
    shown_before = viewing._inspector._shown
    selection_before = list(viewing._flow.selection["nodes"])
    assert sheet.opened
    assert "flowdash-inspecting" in viewing._ask_row.css_classes

    viewing.editable = True

    assert sheet.opened
    assert "flowdash-inspecting" in viewing._ask_row.css_classes
    assert viewing._inspector._shown == shown_before
    assert viewing._flow.selection["nodes"] == selection_before

    # Switching back to workspace hands the open sheet over to the sidecar as usual.
    viewing.surface = "workspace"
    assert not sheet.opened
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert viewing._inspector._shown == ("node", "double")
    assert viewing._inspector._tab_labels[viewing._inspector._node_tabs.active] == "History"


@pytest.mark.parametrize("surface", ["report", "explore"])
def test_split_surface_hands_open_sheet_over_and_opens_how_made_in_sidecar(viewing, surface):
    viewing.agent_state = RunState.from_events(_run())
    viewing.surface = surface
    viewing.show_how_made("double")
    sheet = _sheet(viewing)
    assert sheet.opened

    viewing.editable = True
    assert sheet.opened

    viewing.split = True
    assert not sheet.opened
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert viewing._inspector.visible
    assert viewing._inspector._shown == ("node", "double")
    assert viewing._inspector._tab_labels[viewing._inspector._node_tabs.active] == "History"

    viewing.show_how_made("double")
    assert not sheet.opened
    assert viewing._inspector._shown == ("node", "double")

    # Entering edit mode on Report/Explore with split already enabled hands over immediately.
    viewing.editable = False
    viewing.show_how_made("double")
    assert sheet.opened
    viewing.editable = True
    assert not sheet.opened
    assert "flowdash-inspecting" not in viewing._ask_row.css_classes
    assert viewing._inspector.visible
    assert viewing._inspector._shown == ("node", "double")


@pytest.mark.parametrize(
    ("surface", "split"),
    [("workspace", False), ("report", True), ("explore", True)],
)
def test_entering_edit_mode_with_open_sheet_expands_collapsed_sidecar(editor, surface, split):
    editor.agent_state = RunState.from_events(_run())
    editor._sidecar.user_toggle(False)
    assert editor._inspector.collapsed

    editor.param.update(editable=False, surface=surface, split=split)
    editor.show_how_made("double")
    sheet = _sheet(editor)
    assert sheet.opened

    editor.editable = True

    assert not sheet.opened
    assert editor._inspector.visible
    assert not editor._inspector.collapsed
    assert editor._inspector._shown == ("node", "double")
    assert editor._inspector._tab_labels[editor._inspector._node_tabs.active] == "History"


def test_entering_edit_mode_in_preview_keeps_the_sheet_on_the_workspace(viewing):
    viewing.agent_state = RunState.from_events(_run())
    viewing.param.update(mode="dashboard", preview=True)
    viewing.show_how_made("double")
    sheet = _sheet(viewing)
    assert sheet.opened

    # Preview hides the sidecar, so there is nothing to hand the sheet over to.
    viewing.editable = True

    assert not viewing._inspector.visible
    assert sheet.opened
    assert "flowdash-inspecting" in viewing._ask_row.css_classes


@pytest.mark.parametrize("surface", ["report", "explore"])
def test_revoking_edit_access_redacts_the_split_history_tab(editor, surface):
    editor.agent_state = RunState.from_events(_run()[:2])
    editor.param.update(surface=surface, split=True)
    editor.show_how_made("double")
    inspector = editor._inspector
    assert not _sheet(editor).opened
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"
    assert "Double it" in _texts(inspector._history_column.objects)
    span = _history_span(inspector)

    editor.read_only = True

    assert editor.run_redacted("run-1")
    assert span._released
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"
    history = _texts(inspector._history_column.objects)
    assert "Double it" not in history and "The question is hidden." in history

    editor.agent_state.apply(
        ev.NoticeInjected(kind="test.note", content="Sent after revoking", run_id="run-1")
    )
    editor.agent_state.apply(ev.RunFinished(run_id="run-1", timestamp=4))
    assert "Sent after revoking" not in _texts(inspector._history_column.objects)


@pytest.mark.parametrize("surface", ["report", "explore"])
def test_toggling_provenance_rebuilds_the_split_history_tab(editor, surface):
    editor.agent_state = RunState.from_events(_run())
    editor.param.update(surface=surface, split=True)
    editor.show_how_made("double")
    inspector = editor._inspector
    span = _history_span(inspector)

    editor.provenance = False

    assert span._released
    assert "History" not in inspector._tab_labels
    assert "Double it" not in _texts(inspector._body.objects)
    inspector._node_tabs.active = inspector._tab_labels.index("Settings")
    assert "Double it" not in _texts(inspector._body.objects)

    editor.provenance = True

    assert inspector._shown == ("node", "double")
    assert "History" in inspector._tab_labels
    editor.show_how_made("double")
    assert not _sheet(editor).opened
    assert inspector._tab_labels[inspector._node_tabs.active] == "History"
    assert "Double it" in _texts(inspector._history_column.objects)
