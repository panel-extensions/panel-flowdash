"""UI tests: one update reaches the browser as one message, so the page never draws its steps."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash import FlowDash
from tests.ui.test_ui_spec_settings import Chart, Rows
from tests.ui.util import PatchRecorder, model_ids, serve_component, touches

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Slow runners, e.g. Windows, take seconds for a round trip.
TIMEOUT = 15000


def test_a_spec_edit_shows_its_draft_and_its_result_each_in_one_message(page):
    editor = FlowDash(
        {"T/rows": Rows, "T/chart": Chart}, notifications=False, include_builtin_components=False
    )
    rows = editor.add_component("T/rows", position=(0, 0))
    chart = editor.add_component("T/chart", position=(320, 0))
    editor.connect(rows, "data", chart, "data")
    page.set_viewport_size({"width": 1440, "height": 900})
    recorder = PatchRecorder(page)
    serve_component(page, editor)
    page.locator(f".react-flow__node[data-id='{chart}']").click()
    wait_until(lambda: editor._flow.selection.get("nodes") == [chart], page, timeout=TIMEOUT)
    page.get_by_role("button", name="Layout").click()
    wait_until(lambda: editor.mode == "dashboard", page, timeout=TIMEOUT)
    page.locator(".fd-sidecar").get_by_role("tab", name="Spec", exact=True).click()
    title = page.locator(".fd-spec-tab .fd-code-panel").get_by_role(
        "textbox", name="Title", exact=True
    )
    expect(title).to_be_visible(timeout=TIMEOUT)
    recorder.settle()
    mark = recorder.mark()

    title.fill("Capacity by year")
    title.press("Enter")
    wait_until(
        lambda: editor._component_instances[chart].spec.get("title") == "Capacity by year",
        page,
        timeout=TIMEOUT,
    )
    recorder.settle()

    panel = editor.code_panel
    run, discard = model_ids(panel.run_button), model_ids(panel.discard_button)
    restyled = recorder.since(mark, panel.run_button)
    assert restyled
    # Run is filled while there is a draft and Discard shows with it, in the same message.
    assert all(touches(events, discard) for events in restyled)
    # The draft's text arrives with Run filled, and the result with Run outlined again.
    drafted = recorder.since(mark, panel.spec_editor.editor)
    assert touches(drafted[0], run)
    (result,) = recorder.since(mark, panel._result_body)
    assert touches(result, run)
