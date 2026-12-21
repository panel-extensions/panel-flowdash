"""UI tests of the Report view: the dashboard read as a document over the live graph."""

import param
import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import FlowDash
from tests._helpers.ui.report import DOC, REPORT, _editor, _report

from .util import DASHBOARD_LOAD_TIMEOUT, ask_button, in_session, serve_component, stable_box

pytestmark = [
    pytest.mark.ui,
    pytest.mark.filterwarnings("ignore:reference already known"),
    pytest.mark.xdist_group(__name__),
    pytest.mark.usefixtures("shared_server"),
]


def test_switching_to_the_report_and_back_keeps_the_tiles_working(page):
    editor = _editor(report=False)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    serve_component(page, editor)
    expect(page.get_by_text("40 MW")).to_be_visible()

    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    report = _report(page)
    expect(report.get_by_text("40 MW")).to_be_visible()
    assert editor.surface == "report" and not editor.explore
    # The slider is in the controls bar above the document, not in its body.
    expect(
        report.locator(".fd-report-controls .noUi-target, .fd-report-controls .MuiSlider-root")
    ).to_have_count(1)

    in_session(page, editor, lambda: setattr(editor, "surface", "workspace"))
    expect(_report(page)).to_have_count(0)
    editor._component_instances["level"].value = 55
    expect(page.get_by_text("55 MW")).to_be_visible()

    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    expect(_report(page).get_by_text("55 MW")).to_be_visible()
    # Ask docks the feed beside the report, which stays, and then beside the tiles.
    ask_button(page).click()
    expect(page.locator(".flowdash-explore")).to_be_visible()
    expect(_report(page).get_by_text("55 MW")).to_be_visible()
    in_session(page, editor, lambda: setattr(editor, "surface", "workspace"))
    expect(_report(page)).to_have_count(0)
    expect(page.locator(".flowdash-explore")).to_be_visible()
    editor._component_instances["level"].value = 60
    expect(page.get_by_text("60 MW")).to_be_visible()
    assert errors == []


def test_switching_to_the_report_and_back_releases_the_old_tile_grid(page):
    # Muuri keeps every grid in a module-level registry until it is destroyed, and the
    # grid holds every tile's view, so a grid left behind leaks the whole dashboard.
    editor = _editor(report=False)
    serve_component(page, editor)
    expect(page.get_by_text("40 MW")).to_be_visible()

    for _ in range(3):
        page.locator(".muuri-grid").evaluate_all(
            "(els) => { window.__fdGrids = Array.from(new Set([...(window.__fdGrids || []), ...els])) }"
        )
        in_session(page, editor, lambda: setattr(editor, "surface", "report"))
        expect(_report(page)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
        in_session(page, editor, lambda: setattr(editor, "surface", "workspace"))
        expect(_report(page)).to_have_count(0)
        expect(page.get_by_text("40 MW")).to_be_visible()

    # Muuri drops its `muuri` container class in destroy(), so a detached grid element
    # that still has it was never destroyed and is still in the registry.
    def released():
        return page.evaluate(
            """() => window.__fdGrids.filter((el) => !el.isConnected)
                .every((el) => !el.classList.contains('muuri'))"""
        )

    assert page.evaluate("() => window.__fdGrids.some((el) => !el.isConnected)")
    wait_until(released, page)


def test_report_sheets_load_in_their_shadow_roots(page):
    def app():
        editor = _editor()
        editor.surface = "report"
        return editor

    serve_component(page, {"app": app}, prefix="/dash", suffix="/dash/app")
    report = _report(page)
    for element, sheet in [
        (report.locator(".fd-report-value"), "report-prose"),
        (report.locator(".fd-contents-list").first, "report-contents"),
    ]:
        expect(element).to_be_attached()
        links = element.evaluate(
            "el => Array.from(el.getRootNode().styleSheets, sheet => sheet.href)"
        )
        prefix = f"/dash/static/extensions/panel-flowdash/css/{sheet}.css?v="
        assert any(prefix in url for url in links if url)


def test_live_values_follow_a_control(page):
    editor = _editor()
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    value = report.locator(".fd-report-value")
    expect(value).to_have_text("40")
    editor._component_instances["level"].value = 75
    expect(value).to_have_text("75")
    expect(report.get_by_text("75 MW")).to_be_visible()
    expect(report.locator(".fd-report-meta")).to_contain_text("Level: 75")


_NOTE = (
    "Over budget: 170% of the hour budget is used. As a fixed-fee project, revenue stops "
    "at the fee while costs keep coming. Losing money: cost exceeds revenue"
)

_UNITS = """\
report:
  title: Plant review
  blocks:
  - text: 'Revenue is ${{ revenue.selected:,.0f }}, a margin of {{ margin.selected }}%. {{ note.text }}.'
"""

# Each value's text against the text beside it: the gap between the last glyph
# before (or the first after) and the value's own glyphs, measured with Ranges
# so the highlight's padding and margins are left out.
_GAPS = """(span) => {
    const rect = (node, start, end) => {
        const range = document.createRange();
        range.setStart(node, start);
        range.setEnd(node, end);
        return range.getBoundingClientRect();
    };
    const text = span.firstChild;
    const value = [rect(text, 0, 1), rect(text, text.length - 1, text.length)];
    const before = span.previousSibling, after = span.nextSibling;
    return {
        before: before.textContent.slice(-1),
        after: after.textContent.slice(0, 1),
        left: value[0].left - rect(before, before.length - 1, before.length).right,
        right: rect(after, 0, 1).left - value[1].right,
    };
}"""


@pytest.mark.parametrize("editable", [False, True], ids=["read", "edit"])
def test_live_values_wrap_and_sit_against_their_units(page, editable):
    page.set_viewport_size({"width": 520, "height": 900})
    doc = DOC.replace(
        "edges:\n",
        "  revenue: {component: Widgets/NumberInput, config: {default_value: 380000}, "
        "position: [0, 200]}\n"
        "  margin: {component: Widgets/NumberInput, config: {default_value: -7.4}, "
        "position: [0, 400]}\n"
        f"  note: {{component: Widgets/TextInput, config: {{default_value: '{_NOTE}'}}, "
        "position: [0, 600]}\nedges:\n",
    )
    editor = FlowDash({}, notifications=False, editable=editable)
    editor.import_dashboard(doc + _UNITS)
    editor.read_only = not editable
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    values = report.locator(".fd-report-value")
    expect(values).to_have_text(["380,000", "-7.4", _NOTE])
    paragraph = values.first.locator("xpath=..")
    expect(paragraph).to_have_text(f"Revenue is $380,000, a margin of -7.4%. {_NOTE}.")

    money, margin, note = (values.nth(i).evaluate(_GAPS) for i in range(3))
    assert (money["before"], money["after"], margin["after"], note["after"]) == (
        "$",
        ",",
        "%",
        ".",
    )
    for gap in (money["left"], money["right"], margin["right"], note["right"]):
        assert abs(gap) < 1, (money, margin, note)

    # The long value breaks over lines, each inside the text's column.
    column = paragraph.bounding_box()
    lines = values.nth(2).evaluate("el => Array.from(el.getClientRects(), r => [r.left, r.right])")
    assert len(lines) > 1
    assert all(
        column["x"] - 4 <= left and right <= column["x"] + column["width"] + 4
        for left, right in lines
    ), (lines, column)


_TOKEN = "A" * 160

_OVERFLOW = "el => [el.scrollWidth, el.clientWidth]"


def _token_editor():
    editor = FlowDash({}, notifications=False, editable=False)
    note = f"  note: {{component: Widgets/TextInput, config: {{default_value: {_TOKEN}}}, position: [0, 200]}}\n"
    report = (
        "report:\n  title: Plant review\n  blocks:\n  - text: 'Before {{ note.text }} after'\n"
    )
    editor.import_dashboard(DOC.replace("edges:\n", note + "edges:\n", 1) + report)
    prose = editor.add_component("Text/Markdown", config={"text": "Before {{ value }} after"})
    assert editor.connect("note", "text", prose, "value") is True
    return editor


def test_an_unbroken_live_value_wraps_in_the_report_tile_and_export(page, tmp_path):
    page.set_viewport_size({"width": 520, "height": 900})
    editor = _token_editor()
    editor.read_only = True
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    paragraph = report.locator(".fd-report-value").locator("xpath=..")
    expect(paragraph).to_contain_text(_TOKEN)
    scroll, client = paragraph.evaluate(_OVERFLOW)
    # The highlight reaches 2px past the text on each side by design.
    assert scroll <= client + 4, (scroll, client)

    report.locator(".fd-report-export").click()
    dialog = page.get_by_role("dialog", name="Export report")
    with page.expect_download() as download:
        dialog.get_by_role("button", name="Export", exact=True).click()
    path = tmp_path / "report.html"
    download.value.save_as(path)
    for media in ("screen", "print"):
        page.emulate_media(media=media)
        page.goto(path.as_uri())
        text = page.locator(".fd-text").first
        expect(text).to_contain_text(_TOKEN)
        scroll, client = text.evaluate(_OVERFLOW)
        assert scroll <= client, (media, scroll, client)
    page.emulate_media(media="screen")

    editor = _token_editor()
    editor.mode = "dashboard"
    serve_component(page, editor)
    prose = page.locator(".fd-text-view").first
    expect(prose).to_contain_text(_TOKEN)
    scroll, client = prose.evaluate(_OVERFLOW)
    assert scroll <= client, (scroll, client)


def test_derived_and_authored_reports(page):
    editor = _editor(report=False)
    editor.read_only = False
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    expect(report.get_by_text("Built from this dashboard")).to_be_visible()
    expect(report.get_by_text("Click Edit report to customize it.")).to_be_visible()
    expect(report.get_by_role("button", name="Edit report")).to_be_visible()
    expect(report.get_by_role("button", name="Customize")).to_be_hidden()
    # The derived report shows the group as a section, headed by its label.
    expect(report.locator(".fd-report-group").get_by_text("Plant output")).to_be_visible()
    expect(report.locator(".fd-report-title")).to_have_text("Plant")

    blocks = [{"heading": "Summary"}, {"group": "output"}]
    editor.set_report({"title": "Plant review", "blocks": blocks})
    expect(report.locator(".fd-report-title")).to_have_text("Plant review")
    expect(report.get_by_text("Built from this dashboard")).to_be_hidden()
    expect(report.locator(".fd-contents-list").first).to_contain_text("Summary")


def test_done_and_pending_turns(page):
    editor = _editor()
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    turn = report.locator(".fd-report-turn")
    expect(turn.get_by_text("How much does the plant make?")).to_be_visible()
    expect(turn.get_by_text("40 MW")).to_be_visible()
    pending = report.locator(".fd-report-pending")
    expect(pending).to_contain_text("Which month was the best?")
    expect(pending).to_contain_text("Not answered yet.")
    expect(pending.get_by_role("button", name="Run")).to_be_disabled()
    notice = pending.locator(".MuiPaper-root").first.evaluate(
        """el => {
          const probe = document.createElement("div")
          probe.style.backgroundColor = "var(--mui-palette-Alert-warningStandardBg)"
          document.body.appendChild(probe)
          const alert = getComputedStyle(probe).backgroundColor
          probe.remove()
          const style = getComputedStyle(el)
          return [style.backgroundColor, alert, style.boxShadow]
        }"""
    )
    assert notice[0] == notice[1] and notice[2] == "none"
    item = report.locator(".fd-contents-list .fd-contents-item", has_text="Which month")
    expect(item.first).to_contain_text("Not run")


def test_run_answers_a_pending_question_in_place(page):
    from panel_flowdash.turns import agent_edits

    editor = _editor()
    asked = []

    def run_pending(turn_id):
        asked.append(turn_id)
        # As the assistant does: the request's edits answer the question.
        editor.answer_pending(turn_id, "run-answer")
        with agent_edits("run-answer", "Which month was the best?"):
            editor.add_component(
                "Widgets/KPI", {"label": "Best", "suffix": " MW"}, instance_id="best"
            )
            editor.connect("level", "selected", "best", "value")
        editor.end_agent_turns("run-answer")

    editor.run_pending = run_pending
    editor.surface = "report"
    serve_component(page, editor)
    report = _report(page)
    pending = report.locator(".fd-report-pending")
    run = pending.get_by_role("button", name="Run")
    expect(run).to_be_enabled()
    run.click()
    wait_until(lambda: asked == ["t2"], page)
    expect(pending).to_have_count(0)
    answer = report.locator(".fd-report-turn", has_text="Which month was the best?")
    expect(answer.locator(".fd-report-node")).to_have_count(1)
    expect(answer).to_contain_text("40 MW")
    assert editor.node_origin("best") == "t2"


def test_run_clicked_twice_asks_once_and_shows_it_running(page):
    editor = _editor()
    asked = []

    def run_pending(turn_id):
        asked.append(turn_id)
        editor.running_pending = [*editor.running_pending, turn_id]

    editor.run_pending = run_pending
    serve_component(page, editor)
    editor.surface = "report"
    pending = _report(page).locator(".fd-report-pending")
    run = pending.get_by_role("button", name="Run")
    expect(run).to_be_enabled()
    run.dblclick()
    running = pending.get_by_role("button", name="Running")
    expect(running).to_be_disabled()
    wait_until(lambda: asked == ["t2"], page)
    page.wait_for_timeout(300)
    assert asked == ["t2"]
    editor.running_pending = []
    expect(pending.get_by_role("button", name="Run")).to_be_enabled()


def test_a_done_turn_keeps_its_output_above_the_next_block(page):
    editor = _editor()
    serve_component(page, editor)
    editor.surface = "report"
    report = _report(page)
    node = report.locator(".fd-report-turn .fd-report-node")
    expect(node.get_by_text("40 MW")).to_be_visible()
    pending = report.locator(".fd-report-pending")

    def apart():
        turn = report.locator(".fd-report-turn").bounding_box()
        box = node.bounding_box()
        return (
            box["y"] + box["height"] <= turn["y"] + turn["height"] + 1
            and turn["y"] + turn["height"] <= pending.bounding_box()["y"]
        )

    wait_until(apart, page, timeout=5000)


def test_undo_refreshes_the_report(page):
    editor = _editor()
    editor.history_coalesce = 0
    serve_component(page, editor)
    editor.surface = "report"
    title = _report(page).locator(".fd-report-title")
    expect(title).to_have_text("Plant review")
    editor.set_report({**editor.report, "title": "Renamed"})
    expect(title).to_have_text("Renamed")
    assert in_session(page, editor, editor.undo)
    expect(title).to_have_text("Plant review")


def test_phone_width_is_one_column_with_chips(page):
    page.set_viewport_size({"width": 390, "height": 844})
    editor = _editor()
    serve_component(page, editor)
    editor.surface = "report"
    report = _report(page)
    expect(report.locator(".fd-report-value")).to_have_text("40")
    # The contents list and the controls fold into chips.
    expect(report.locator(".fd-contents-chip > button")).to_be_visible()
    expect(report.locator(".fd-contents-label")).to_be_hidden()
    controls = report.locator(".fd-report-controls")
    expect(controls).to_be_hidden()
    report.get_by_role("button", name="Filters · 1").click()
    expect(controls).to_be_visible()

    article = report.locator(".fd-report-article").bounding_box()
    assert article["x"] >= 0 and article["x"] + article["width"] <= 390
    wait_until(
        lambda: page.evaluate("document.documentElement.scrollWidth") <= 390, page, timeout=5000
    )

    report.locator(".fd-contents-chip > button").click()
    report.locator(".fd-contents-chip .fd-contents-item", has_text="Which month").click()
    pending = report.locator(".fd-report-pending")
    wait_until(lambda: 0 <= pending.bounding_box()["y"] < 844, page, timeout=5000)


_HIT_AT_CENTER = """(el) => {
  const box = el.getBoundingClientRect()
  const x = box.left + box.width / 2, y = box.top + box.height / 2
  let root = document, hit = null
  while (root) {
    const found = root.elementFromPoint(x, y)
    if (!found || found === hit) { break }
    hit = found
    root = found.shadowRoot
  }
  return hit !== null && (hit === el || el.contains(hit))
}"""


def test_phone_contents_chip_opens_its_whole_list(page):
    page.set_viewport_size({"width": 390, "height": 844})
    editor = _editor()
    serve_component(page, editor)
    editor.surface = "report"
    report = _report(page)
    report.locator(".fd-contents-chip > button").click()
    items = report.locator(".fd-contents-chip .fd-contents-item")
    expect(items.last).to_be_visible()
    chip = report.locator(".fd-contents-chip > button").bounding_box()
    listing = report.locator(".fd-contents-chip .fd-contents-list").bounding_box()
    assert listing["y"] >= chip["y"] + chip["height"]
    assert listing["height"] >= items.count() * 30
    # The row the chip sits in scrolls sideways, which must not clip the list to its height:
    # each item is what the page hits at its center, without scrolling anything into view.
    for i in range(items.count()):
        assert items.nth(i).evaluate(_HIT_AT_CENTER)
    items.last.click()
    expect(report.locator(".fd-contents-chip .fd-contents-list")).to_be_hidden()


def test_no_output_switch_at_narrow_width(page):
    page.set_viewport_size({"width": 1000, "height": 800})
    editor = _editor()
    serve_component(page, editor)
    expect(page.locator(".fd-output-switch")).to_have_count(0)
    expect(page.get_by_role("button", name="Report", exact=True)).to_have_count(0)


# --------------------------------------------------------------------------
# Authoring
# --------------------------------------------------------------------------


EXTRA = """\
  extra: {component: Widgets/KPI, config: {label: Extra}, group: spare, position: [600, 0]}
"""


def _author(report=True, extra=False):
    """An editor in edit mode, with every gesture its own version."""
    doc = DOC
    if extra:
        doc = (
            doc.replace("groups:\n", "groups:\n  spare: {label: Spare}\n")
            .replace("edges:\n", EXTRA + "edges:\n")
            .replace("  - {node: output}\n", "  - {node: output}\n  - {node: extra}\n")
        )
    editor = FlowDash({}, notifications=False, editable=True, history_coalesce=0)
    editor.import_dashboard(doc + (REPORT if report else ""))
    editor.read_only = False
    editor.surface = "report"
    return editor


def _open_report(page):
    """Wait until the Report view is visible."""
    expect(_report(page)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def _kinds(editor):
    return [next(iter(block)) for block in editor.report["blocks"]]


def _shown(page, count, timeout=10000):
    """Wait until the edited report shows *count* blocks, each with its handle."""
    expect(_report(page).locator(".fd-report-handle button")).to_have_count(count, timeout=timeout)


# The first word of each kind's handle label; a node's is its title.
_HANDLE_WORD = {"turn": "question", "node": None}


def _visual_nth(locator, index):
    """Return the element of *locator* at visual position *index* (top to bottom)."""
    dom_index = locator.evaluate_all(
        """(els, idx) => {
          const ordered = els
            .map((el, i) => [el.getBoundingClientRect().top, i])
            .sort((a, b) => a[0] - b[0]);
          return ordered[idx]?.[1] ?? idx;
        }""",
        index,
    )
    return locator.nth(dom_index)


def _shown_in_order(page, kinds, timeout=10000):
    """Wait until the edited report shows blocks of *kinds*, in visual order.

    The blocks are reordered by CSS flex order a moment after the report
    changes, so the page can still show the previous order once the report
    has the new one.
    """
    words = [_HANDLE_WORD.get(kind, kind) for kind in kinds]
    handles = _report(page).locator(".fd-report-handle button")

    def shown():
        labels = handles.evaluate_all(
            """(els) => [...els]
                .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
                .map((el) => el.getAttribute('aria-label'))"""
        )
        shown = [(label or "").removeprefix("Drag to reorder: ").split(" ")[0] for label in labels]
        return len(shown) == len(words) and all(
            w in (None, s) for w, s in zip(words, shown, strict=True)
        )

    wait_until(shown, page, timeout=timeout)


def _undo_redo(page, editor, before, after):
    """Undo and redo the last gesture, checking the blocks each time."""
    assert in_session(page, editor, editor.undo)
    wait_until(lambda: _kinds(editor) == before, page)
    _shown_in_order(page, before)
    assert in_session(page, editor, editor.redo)
    wait_until(lambda: _kinds(editor) == after, page)
    _shown_in_order(page, after)


def _pick(page, index, label, menu=None):
    """Pick *label* from the menu of block *index* (in visual order), or from *menu*, once the menu lists it."""
    if menu is None:
        menu = _visual_nth(_report(page).locator(".fd-report-block-menu button"), index)
    item = page.get_by_role("menuitem", name=label)

    def picked():
        # The menu closes if its entries change as it opens, e.g. just after a move.
        menu.click()
        try:
            item.click(timeout=1500)
        except Exception:
            page.keyboard.press("Escape")
            return False
        return True

    wait_until(picked, page, timeout=15000)


def _insert_value(page, text, label):
    """Open Insert value on the text block *text* and pick the value labelled *label*."""
    text.get_by_role("button", name="Insert value").click()
    values = page.locator(".fd-insert-value-list")
    values.get_by_text(label, exact=True).click()
    expect(values).to_have_count(0)


def test_editing_a_derived_report_customizes_implicitly_without_a_customize_step(page):
    editor = _author(report=False)
    editor.editable = False
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    expect(report.get_by_text("Built from this dashboard")).to_be_visible()
    expect(report.get_by_text("Click Edit report to customize it.")).to_be_visible()
    expect(report.get_by_role("button", name="Customize")).to_be_hidden()

    # Clicking "Edit report" enters edit mode on the report directly.
    report.get_by_role("button", name="Edit report").click()
    wait_until(lambda: editor.editable and editor.surface == "report", page)
    # Still derived (follows dashboard until first edit), yet handles and insert slots are ready.
    assert editor.report is None
    expect(report.get_by_text("Built from this dashboard")).to_be_visible()
    expect(report.get_by_role("button", name="Customize")).to_be_hidden()
    expect(report.locator(".fd-report-handle")).to_have_count(1)
    expect(report.locator(".fd-report-group").get_by_text("40 MW")).to_be_visible()

    # Inserting a block customizes implicitly in one undoable edit.
    report.get_by_role("button", name="Insert a block at the start").click()
    report.locator(".fd-report-insert-bar").get_by_role("button", name="Heading").click()
    wait_until(
        lambda: editor.report == {"blocks": [{"heading": "New section"}, {"group": "output"}]},
        page,
    )
    expect(report.get_by_text("Built from this dashboard")).to_be_hidden()
    expect(report.locator(".fd-report-handle")).to_have_count(2)

    assert in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report is None, page)
    expect(report.get_by_text("Built from this dashboard")).to_be_visible()
    assert in_session(page, editor, editor.redo)
    wait_until(lambda: editor.report is not None, page)
    expect(report.locator(".fd-report-handle")).to_have_count(2)


def test_quick_structural_gestures_undo_one_at_a_time(page):
    editor = _author(report=False)
    editor.history_coalesce = 3
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    _shown(page, 1)
    report.get_by_role("button", name="Insert a block at the start").click()
    report.locator(".fd-report-insert-bar").get_by_role("button", name="Heading").click()
    _shown(page, 2)
    _shown_in_order(page, ["heading", "group"])
    _visual_nth(report.locator(".fd-report-handle button"), 0).focus()
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _kinds(editor) == ["group", "heading"], page)

    assert in_session(page, editor, editor.undo)
    wait_until(lambda: _kinds(editor) == ["heading", "group"], page)
    assert in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report is None, page)


def test_insert_each_kind_of_block(page):
    editor = _author(extra=True)
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    expect(report.locator(".fd-report-handle")).to_have_count(4)
    bar = report.locator(".fd-report-insert-bar")
    start = ["heading", "text", "turn", "turn"]

    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar.get_by_role("button", name="Heading").click()
    wait_until(lambda: _kinds(editor) == ["heading", "heading", *start[1:]], page)
    expect(report.locator(".fd-report-heading-input input").nth(1)).to_have_value("New section")
    _undo_redo(page, editor, start, ["heading", "heading", *start[1:]])
    in_session(page, editor, editor.undo)
    _shown(page, 4)

    report.locator(".fd-report-insert-last .fd-report-insert-button").click()
    bar.get_by_role("button", name="Text").click()
    wait_until(lambda: _kinds(editor) == [*start, "text"], page)
    # The new text block opens for writing.
    expect(report.locator(".CodeMirror-focused")).to_have_count(1)
    page.keyboard.press("Escape")
    in_session(page, editor, editor.undo)
    _shown(page, 4)

    report.locator(".fd-report-insert-last .fd-report-insert-button").click()
    bar.get_by_role("button", name="Node").click()
    bar.get_by_label("Find a node").fill("ext")
    item = bar.get_by_role("button", name="Extra")
    expect(item).to_contain_text("KPI · on the dashboard")
    item.click()
    wait_until(lambda: editor.report["blocks"][-1] == {"node": "extra"}, page)
    expect(report.locator(".fd-report-block-node").last).to_contain_text("also on the dashboard")
    _undo_redo(page, editor, start, [*start, "node"])
    in_session(page, editor, editor.undo)
    _shown(page, 4)

    report.locator(".fd-report-insert-last .fd-report-insert-button").click()
    bar.get_by_role("button", name="Group").click()
    bar.get_by_role("button", name="Spare").click()
    wait_until(lambda: editor.report["blocks"][-1] == {"group": "spare"}, page)
    _undo_redo(page, editor, start, [*start, "group"])
    in_session(page, editor, editor.undo)
    _shown(page, 4)

    report.locator(".fd-report-insert-last .fd-report-insert-button").click()
    expect(bar.get_by_role("button", name="Ask")).to_be_disabled()


def test_reorder_by_drag_and_by_menu(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    # The first page a worker opens can take a while to render the edited blocks.
    _shown(page, 4, timeout=DASHBOARD_LOAD_TIMEOUT)

    # Drag the heading below the text, once the blocks have stopped moving.
    handle = stable_box(report.locator(".fd-report-handle button").first, page)
    target = stable_box(report.locator(".fd-report-insert").nth(2), page)
    x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 5)
    page.mouse.move(x, target["y"] + target["height"] / 2, steps=10)
    expect(page.locator(".fd-report-drop-line")).to_be_visible()
    page.mouse.up()
    wait_until(lambda: _kinds(editor) == ["text", "heading", "turn", "turn"], page, timeout=10000)
    _shown_in_order(page, ["text", "heading", "turn", "turn"])
    _undo_redo(
        page, editor, ["heading", "text", "turn", "turn"], ["text", "heading", "turn", "turn"]
    )

    # Move it back up with its menu, and down again with the keyboard.
    _pick(page, 1, "Move up")
    wait_until(lambda: _kinds(editor) == ["heading", "text", "turn", "turn"], page)
    _undo_redo(
        page, editor, ["text", "heading", "turn", "turn"], ["heading", "text", "turn", "turn"]
    )
    _visual_nth(report.locator(".fd-report-handle button"), 0).focus()
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _kinds(editor) == ["text", "heading", "turn", "turn"], page)
    _shown_in_order(page, ["text", "heading", "turn", "turn"])
    expect(_visual_nth(report.locator(".fd-report-handle button"), 1)).to_be_focused()


def test_two_quick_arrow_presses_move_a_block_twice_and_are_announced(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    _shown_in_order(page, ["heading", "text", "turn", "turn"])
    report.locator(".fd-report-handle button").first.focus()
    # The second press lands while the first move is still re-rendering the blocks.
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _kinds(editor) == ["text", "turn", "heading", "turn"], page)
    _shown_in_order(page, ["text", "turn", "heading", "turn"])
    expect(_visual_nth(report.locator(".fd-report-handle button"), 2)).to_be_focused()
    status = page.locator(".fd-report-move-status")
    expect(status).to_have_attribute("aria-live", "polite")
    expect(status).to_have_text(
        "Moved heading Summary below question How much does the plant make?"
    )

    page.keyboard.press("ArrowUp")
    wait_until(lambda: _kinds(editor) == ["text", "heading", "turn", "turn"], page)
    expect(status).to_have_text(
        "Moved heading Summary below text The plant runs at {{ level.selected }} t"
    )


def test_a_move_after_an_undo_moves_the_focused_block_and_is_announced_again(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    _shown_in_order(page, ["heading", "text", "turn", "turn"])
    page.evaluate(
        """() => {
          window.fdSaid = []
          const live = document.querySelector(".fd-report-move-status")
          new MutationObserver(() => {
            if (live.textContent) { window.fdSaid.push(live.textContent) }
          }).observe(live, { childList: true, characterData: true, subtree: true })
        }"""
    )
    report.locator(".fd-report-handle button").first.focus()
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _kinds(editor) == ["text", "heading", "turn", "turn"], page)
    wait_until(lambda: len(page.evaluate("window.fdSaid")) == 1, page)
    assert in_session(page, editor, editor.undo)
    _shown_in_order(page, ["heading", "text", "turn", "turn"])
    report.locator(".fd-report-handle button").first.focus()
    page.keyboard.press("ArrowDown")
    wait_until(lambda: _kinds(editor) == ["text", "heading", "turn", "turn"], page)
    wait_until(lambda: len(page.evaluate("window.fdSaid")) == 2, page)
    said = page.evaluate("window.fdSaid")
    assert (
        said[0]
        == said[1]
        == "Moved heading Summary below text The plant runs at {{ level.selected }} t"
    )


def test_an_arrow_key_after_a_click_elsewhere_does_not_move_a_block(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    _shown_in_order(page, ["heading", "text", "turn", "turn"])
    report.locator(".fd-report-handle button").first.focus()
    page.keyboard.press("ArrowDown")
    # Clicking the page before the move settles leaves the focus on the page.
    page.mouse.click(5, 5)
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("ArrowDown")
    _shown_in_order(page, ["text", "heading", "turn", "turn"])
    page.wait_for_timeout(500)
    assert _kinds(editor) == ["text", "heading", "turn", "turn"]


def test_edit_prose_and_insert_a_value(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    text = report.locator(".fd-report-block-text")
    expect(text.locator(".fd-report-value")).to_have_text("40")

    text.locator(".fd-text-view").click()
    expect(text.locator(".CodeMirror-focused")).to_be_visible()
    expect(text.locator("button.bold")).to_be_visible()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("Output is ")
    _insert_value(page, text, "level")
    expected = "Output is {{ level.selected }}"
    wait_until(lambda: editor.report["blocks"][1]["text"] == expected, page)
    expect(text.locator(".CodeMirror-focused")).to_be_visible()

    page.keyboard.press("ControlOrMeta+a")
    text.locator("button.bold").click()
    page.keyboard.press("ControlOrMeta+Enter")
    wait_until(lambda: editor.report["blocks"][1]["text"] == f"**{expected}**", page)
    expect(text.locator(".CodeMirror")).to_have_count(0)
    expect(text.locator("strong .fd-report-value")).to_have_text("40")
    editor._component_instances["level"].value = 65
    expect(text.locator(".fd-report-value")).to_have_text("65")

    in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report["blocks"][1]["text"] == expected, page)
    in_session(page, editor, editor.redo)
    wait_until(lambda: editor.report["blocks"][1]["text"] == f"**{expected}**", page)

    # The title is edited in place, and an empty one goes back to the dashboard's.
    title = report.locator(".fd-report-title-input input")
    title.fill("Plant notes")
    title.press("Enter")
    wait_until(lambda: editor.report.get("title") == "Plant notes", page)
    in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report.get("title") == "Plant review", page)
    expect(title).to_have_value("Plant review")


def test_remove_caption_table_and_page_break_from_the_menu(page):
    editor = _author()
    editor.set_report({"blocks": [{"heading": "Summary"}, {"node": "output"}]})
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    expect(report.locator(".fd-report-handle")).to_have_count(2)

    _pick(page, 1, "Add caption")
    caption = report.locator(".fd-report-caption-input input")
    caption.fill("Output right now")
    caption.press("Enter")
    wait_until(lambda: editor.report["blocks"][1].get("caption") == "Output right now", page)

    _pick(page, 1, "Page break before")
    wait_until(lambda: editor.report["blocks"][1].get("page_break") is True, page)
    node = report.locator(".fd-report-block-node")
    expect(node.get_by_text("Page break", exact=True)).to_be_visible()

    _pick(page, 0, "Remove from report")
    wait_until(lambda: _kinds(editor) == ["node"], page)
    _undo_redo(page, editor, ["heading", "node"], ["node"])


def test_select_on_canvas_from_the_block_menu(page):
    editor = _author()
    editor.set_report({"blocks": [{"node": "output"}]})
    serve_component(page, editor)
    _open_report(page)
    _pick(page, 0, "Select on canvas")
    wait_until(lambda: editor.surface == "workspace" and editor.mode in ("wiring", "split"), page)
    wait_until(lambda: (editor._flow.selection or {}).get("nodes") == ["output"], page)
    expect(page.locator(".react-flow__node.selected")).to_have_count(1)
    reported = []
    editor._flow.on("selection_changed", reported.append)
    # The inspector opens for the selection before the session closes, and the
    # canvas, back on the page, does not report a selection of its own.
    page.wait_for_timeout(1000)
    assert (editor._flow.selection or {}).get("nodes") == ["output"]
    assert reported == []


def test_viewers_read_the_report(page):
    editor = _author()
    editor.read_only = True
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    expect(report.locator(".fd-report-value")).to_have_text("40")
    expect(report.locator(".fd-report-handle")).to_have_count(0)
    expect(report.locator(".fd-report-block-menu")).to_have_count(0)
    expect(report.locator(".fd-report-insert-button")).to_have_count(0)
    expect(report.locator(".fd-report-title-input")).to_be_hidden()
    expect(report.locator(".fd-report-title")).to_have_text("Plant review")
    report.locator(".fd-report-text").click()
    expect(report.locator(".CodeMirror")).to_have_count(0)

    expect(report.locator(".CodeMirror")).to_have_count(0)


# --------------------------------------------------------------------------
# Inline Ask & editing discoverability
# --------------------------------------------------------------------------


def _serve_report_app(page, agent, **app_kwargs):
    from panel_flowdash import MemoryAssetStore
    from panel_flowdash.auth import resolve_identity
    from tests._helpers.ui.shell import _serve_app

    store = MemoryAssetStore()
    user = resolve_identity().user
    seed = FlowDash({}, notifications=False, store=store, user=user)
    seed.new_dashboard("Plant")
    seed.import_dashboard(
        DOC
        + """\
report:
  title: Plant review
  blocks:
  - heading: Summary
  - text: The plant runs at {{ level.selected }} today.
"""
    )
    saved = seed.save()
    seed.dispose()
    apps = []
    _serve_app(
        page,
        store,
        f"/asset/{saved.asset_id}",
        apps,
        agent=agent,
        include_builtin_components=True,
        **app_kwargs,
    )
    expect(page.get_by_text("40 MW")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    editor = apps[0]._editor
    in_session(page, editor, lambda: setattr(editor, "surface", "report"))
    report = _report(page)
    expect(report.locator(".fd-report-title")).to_have_text("Plant review")
    return apps[0], editor, report


def test_inline_ask_ai_inserts_text_and_node_without_prompt_and_undoes_as_one(page):
    import json

    pytest.importorskip("pydantic_ai")
    from pydantic_ai import Agent
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from panel_flowdash.agent import FlowDashDeps, dashboard_toolset

    async def stream(messages, info):
        results = [
            part
            for m in messages
            for part in getattr(m, "parts", [])
            if part.part_kind == "tool-return"
        ]
        if len(results) == 0:
            yield {
                0: DeltaToolCall(
                    name="add_node",
                    json_args=json.dumps(
                        {
                            "component": "Widgets/KPI",
                            "name": "peak_kpi",
                            "config": {"label": "Peak", "suffix": " MW"},
                        }
                    ),
                    tool_call_id="c1",
                )
            }
            return
        if len(results) == 1:
            yield {
                0: DeltaToolCall(
                    name="connect",
                    json_args=json.dumps({"source": "level.selected", "target": "peak_kpi.value"}),
                    tool_call_id="c2",
                )
            }
            return
        yield "Peak capacity tracks the plant level directly."

    agent = Agent(
        FunctionModel(stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    _app_inst, editor, report = _serve_report_app(page, agent)
    report.get_by_role("button", name="Edit report").click()
    _shown(page, 2)

    # Open insert bar after Summary, open Ask, Esc cancels it.
    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar = report.locator(".fd-report-insert-bar")
    bar.get_by_role("button", name="Ask").click()
    prompt_input = bar.locator(".fd-insert-ask-input input")
    expect(prompt_input).to_be_visible()
    prompt_input.focus()
    page.keyboard.press("Escape")
    expect(bar).to_have_count(0)

    # Re-open at index 1 and submit with Enter.
    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar.get_by_role("button", name="Ask").click()
    prompt_text = "Add a peak capacity KPI and explain it"
    prompt_input = bar.locator(".fd-insert-ask-input input")
    prompt_input.fill(prompt_text)
    prompt_input.press("Enter")

    # Text and Node blocks land at index 1 and 2; prompt is NOT visible in the report.
    wait_until(
        lambda: (
            [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text", "node", "text"]
        ),
        page,
        timeout=15000,
    )
    _shown(page, 4)
    expect(report.get_by_text("Peak capacity tracks the plant level directly.")).to_be_visible()
    expect(report.get_by_text(prompt_text)).to_have_count(0)

    # Block menu offers "How was this made?", which opens the visible sheet with the prompt.
    _pick(page, 1, "How was this made?")
    sheet = page.locator(".flowdash-inspect-sheet")
    expect(sheet.locator(".sv-question")).to_have_text(prompt_text)
    assert editor._inspect_dialog.open
    assert editor._turn_how_made_shown is not None
    assert editor._span_view is not None
    page.get_by_role("button", name="Close inspector").click()
    expect(sheet.locator(".sv-question")).to_be_hidden()

    # One Undo removes the entire insertion (both blocks and the created node).
    assert in_session(page, editor, editor.undo)
    wait_until(
        lambda: [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text"],
        page,
    )
    assert "peak_kpi" not in {i["instance_id"] for i in editor._tile_items}

    # Redo restores them; "Show the question" turns the hidden prompt into a heading.
    assert in_session(page, editor, editor.redo)
    wait_until(
        lambda: (
            [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text", "node", "text"]
        ),
        page,
    )
    _shown(page, 4)
    _pick(page, 1, "Show the question")
    wait_until(
        lambda: editor.report["blocks"][1] == {"heading": prompt_text, "level": 2},
        page,
    )
    _shown(page, 5)
    _shown_in_order(page, ["heading", "heading", "text", "node", "text"])
    _pick(page, 2, "Hide the question")
    wait_until(
        lambda: (
            [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text", "node", "text"]
        ),
        page,
    )


def test_inline_ask_ai_progress_cancel_and_failure_retry(page):
    import asyncio

    pytest.importorskip("pydantic_ai")
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent import FlowDashDeps, dashboard_toolset

    gate = asyncio.Event()
    state = {"mode": "block"}

    async def stream(messages, info):
        if state["mode"] == "block":
            await gate.wait()
            yield "Never reached"
            return
        if state["mode"] == "fail":
            state["mode"] = "ok"
            raise RuntimeError("Upstream model unavailable")
        yield "Recovered summary paragraph."

    agent = Agent(
        FunctionModel(stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    _app_inst, editor, report = _serve_report_app(page, agent)
    report.get_by_role("button", name="Edit report").click()
    _shown(page, 2)

    # Cancel path: progress placeholder appears at the slot and Cancel clears it cleanly.
    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar = report.locator(".fd-report-insert-bar")
    bar.get_by_role("button", name="Ask").click()
    bar.locator(".fd-insert-ask-input input").fill("Wait forever")
    bar.locator(".fd-insert-ask-input input").press("Enter")
    progress = report.locator(".fd-report-ask-progress")
    expect(progress).to_be_visible(timeout=10000)
    progress.get_by_role("button", name="Cancel").click()
    expect(progress).to_have_count(0)
    assert [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text"]

    # Failure + Retry path: error shown inline, prompt kept, Retry succeeds at the same index.
    state["mode"] = "fail"
    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar.get_by_role("button", name="Ask").click()
    bar.locator(".fd-insert-ask-input input").fill("Write a short summary")
    bar.locator(".fd-insert-ask-input input").press("Enter")

    err = report.locator(".fd-report-ask-error")
    expect(err).to_be_visible(timeout=10000)
    expect(err).to_contain_text("Upstream model unavailable")
    expect(err.locator(".fd-report-ask-retry-input input")).to_have_value("Write a short summary")
    err.get_by_role("button", name="Retry").click()
    wait_until(
        lambda: [next(iter(b)) for b in editor.report["blocks"]] == ["heading", "text", "text"],
        page,
        timeout=15000,
    )
    expect(report.get_by_text("Recovered summary paragraph.")).to_be_visible()
    assert editor.report["blocks"][1]["text"] == "Recovered summary paragraph."


def test_inline_ask_ai_shows_model_picker_with_multiple_models(page):
    pytest.importorskip("pydantic_ai")
    from panel_agents import ModelChoice
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent import FlowDashDeps, dashboard_toolset

    def answering(label):
        async def stream(messages, info):
            yield f"Written by {label}."

        return FunctionModel(stream_function=stream, model_name=label)

    models = [
        ModelChoice("fast-model", label="Fast", model=answering("Fast")),
        ModelChoice("deep-model", label="Deep", model=answering("Deep")),
    ]
    agent = Agent(answering("Fast"), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])
    _app_inst, editor, report = _serve_report_app(page, agent, agent_models=models)
    report.get_by_role("button", name="Edit report").click()
    _shown(page, 2)

    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar = report.locator(".fd-report-insert-bar")
    bar.get_by_role("button", name="Ask").click()
    picker = bar.locator(".fd-insert-ask-model").get_by_role("button", name="Model: Fast")
    expect(picker).to_be_visible()
    picker.click()
    page.get_by_role("listbox", name="Model").get_by_role("option", name="Deep").click()
    expect(
        bar.locator(".fd-insert-ask-model").get_by_role("button", name="Model: Deep")
    ).to_be_visible()
    bar.locator(".fd-insert-ask-input input").fill("Add a note")
    bar.locator(".fd-insert-ask-input input").press("Enter")
    wait_until(
        lambda: (
            len(editor.report["blocks"]) == 3
            and editor.report["blocks"][1].get("text") == "Written by Deep."
        ),
        page,
        timeout=15000,
    )


def test_text_is_committed_on_escape_blur_and_done(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    text = report.locator(".fd-report-block-text")
    original = editor.report["blocks"][1]["text"]

    # The keyboard reaches the rendered text and opens it with Enter.
    text.locator(".fd-text-view").focus()
    page.keyboard.press("Enter")
    expect(text.locator(".CodeMirror-focused")).to_be_visible()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type(" Escaped.")
    page.keyboard.press("Escape")
    wait_until(lambda: editor.report["blocks"][1]["text"] == original + " Escaped.", page)
    expect(text.locator(".CodeMirror")).to_have_count(0)
    expect(text.locator(".fd-text-view")).to_contain_text("Escaped.")

    # Clicking elsewhere commits while the block stays open; Done closes it.
    text.locator(".fd-text-view").click()
    expect(text.locator(".CodeMirror-focused")).to_be_visible()
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type(" Blurred.")
    report.locator(".fd-report-heading-input input").first.click()
    wait_until(lambda: editor.report["blocks"][1]["text"].endswith("Escaped. Blurred."), page)
    expect(text.locator(".CodeMirror")).to_have_count(1)
    text.get_by_role("button", name="Done").click()
    expect(text.locator(".CodeMirror")).to_have_count(0)

    # Each commit is a step of the edit history.
    in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report["blocks"][1]["text"] == original + " Escaped.", page)
    in_session(page, editor, editor.undo)
    wait_until(lambda: editor.report["blocks"][1]["text"] == original, page)


def test_text_block_shows_editable_affordance_on_hover(page):
    editor = _author()
    serve_component(page, editor)
    _open_report(page)
    report = _report(page)
    view = report.locator(".fd-report-block-text .fd-text-view")
    expect(view).to_be_visible()
    view.hover()
    outline = view.evaluate("el => getComputedStyle(el).outlineStyle")
    assert outline == "dashed"


def test_inline_ask_ai_locks_text_blocks_and_insert_buttons_while_running(page):
    """Inline Ask disables text block editing and insert slots until the run ends."""
    import asyncio

    pytest.importorskip("pydantic_ai")
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel

    from panel_flowdash.agent import FlowDashDeps, dashboard_toolset

    gate = asyncio.Event()

    async def stream(messages, info):
        await gate.wait()
        yield "Never reached"

    agent = Agent(
        FunctionModel(stream_function=stream),
        deps_type=FlowDashDeps,
        toolsets=[dashboard_toolset()],
    )
    _app_inst, _editor, report = _serve_report_app(page, agent)
    report.get_by_role("button", name="Edit report").click()
    _shown(page, 2)

    report.get_by_role("button", name="Insert a block after heading Summary").click()
    bar = report.locator(".fd-report-insert-bar")
    bar.get_by_role("button", name="Ask").click()
    bar.locator(".fd-insert-ask-input input").fill("Hold the run")
    bar.locator(".fd-insert-ask-input input").press("Enter")

    progress = report.locator(".fd-report-ask-progress")
    expect(progress).to_be_visible(timeout=10000)

    view = report.locator(".fd-report-block-text .fd-text-view")
    editor_box = report.locator(".fd-report-block-text .CodeMirror")
    expect(view).not_to_have_attribute("tabindex", "0")
    expect(editor_box).to_have_count(0)

    # Clicking or pressing Enter on the disabled text must not open the editor.
    view.click(force=True)
    view.dispatch_event("keydown", {"key": "Enter"})
    expect(editor_box).to_have_count(0)

    insert_buttons = report.locator(".fd-report-insert button")
    assert insert_buttons.count() > 0
    for idx in range(insert_buttons.count()):
        expect(insert_buttons.nth(idx)).to_be_disabled()

    progress.get_by_role("button", name="Cancel").click()
    expect(progress).to_have_count(0)

    expect(view).to_have_attribute("tabindex", "0")
    for idx in range(insert_buttons.count()):
        expect(insert_buttons.nth(idx)).to_be_enabled()

    view.click()
    expect(editor_box).to_have_count(1)


def test_report_text_keeps_its_size_when_the_editor_opens(page):
    editor = _author()
    editor.set_report({"blocks": [{"text": "# One\n\n## Two\n\n### Three\n\nBody"}]})
    serve_component(page, editor)
    _open_report(page)
    text = _report(page).locator(".fd-report-block-text")

    def px(locator, prop="fontSize"):
        return locator.first.evaluate(f"e => parseFloat(getComputedStyle(e).{prop})")

    view = text.locator(".fd-text-view")
    expect(view.locator("h1")).to_be_visible()
    rendered = [px(view.locator(sel)) for sel in ("p", "h1", "h2", "h3")]
    rendered_line = px(view.locator("p"), "lineHeight")

    view.click()
    expect(text.locator(".CodeMirror-focused")).to_be_visible()
    body_line = text.locator(".CodeMirror-line").nth(6)
    expect(body_line).to_have_text("Body")
    expect(text.locator(".cm-header-3:not(.cm-formatting)")).to_be_visible()

    def measured():
        return [
            px(body_line),
            *(px(text.locator(f".cm-header-{n}:not(.cm-formatting)")) for n in (1, 2, 3)),
        ]

    wait_until(lambda: measured() == pytest.approx(rendered, abs=0.5), page)
    assert px(body_line, "lineHeight") == pytest.approx(rendered_line, abs=1.5)


SQL_DOC = """\
flowdash: 1
title: Plant
nodes:
  level: {component: Widgets/Slider, config: {label: Level, default_value: 40}, position: [0, 0]}
  plant: {component: Test/Source, position: [0, 200]}
  total_mw:
    component: Test/SQL
    config: {query: 'SELECT SUM(mw) AS mw FROM plant'}
    position: [300, 200]
  by_month:
    component: Test/SQL
    config: {query: 'SELECT month, mw FROM plant ORDER BY mw DESC', title: Output by month}
    position: [300, 400]
  output:
    component: Widgets/KPI
    config: {label: Output, format: ',.0f', suffix: ' MW'}
    position: [600, 200]
edges:
- {from: plant.source, to: total_mw.source}
- {from: plant.source, to: by_month.source}
- {from: total_mw.result, to: output.data}
layout:
  tiles:
  - {node: level}
  - {node: output}
  - {node: by_month}
report:
  title: Plant review
  blocks:
  - text: The plant runs at {{ level.selected }} today.
  - node: output
  - node: by_month
    show: table
"""


class _Plant:
    """A database handle, which no text can quote."""


def _sql_components():
    import sqlite3

    import pandas as pd

    from panel_flowdash import register

    @register(
        page=False,
        component=True,
        title="Source",
        provides=[{"key": "source", "type": "any"}],
    )
    def source(config):
        config.source = _Plant()
        return "source"

    class SQLConfig(param.Parameterized):
        query = param.String(default="")

    @register(
        page=False,
        component=True,
        title="SQL",
        config_schema=SQLConfig,
        requires=[{"key": "source", "type": "any", "required": False}],
        provides=[{"key": "result", "type": "DataFrame"}],
    )
    def sql(config, instance_config):
        db = sqlite3.connect(":memory:")
        pd.DataFrame({"month": ["Jan", "Feb", "Mar"], "mw": [1200.0, 900.0, 1500.0]}).to_sql(
            "plant", db, index=False
        )
        config.result = pd.read_sql(instance_config.query, db)
        db.close()
        return "sql"

    return {"Test/Source": source, "Test/SQL": sql}


def test_insert_value_names_previews_and_orders_the_values(page):
    editor = FlowDash(
        components=_sql_components(), notifications=False, editable=True, history_coalesce=0
    )
    editor.import_dashboard(SQL_DOC)
    editor.read_only = False
    editor.surface = "report"
    serve_component(page, editor)
    _open_report(page)
    text = _report(page).locator(".fd-report-block-text")
    text.locator(".fd-text-view").click()
    text.get_by_role("button", name="Insert value").click()
    values = page.locator(".fd-insert-value-list")
    expect(values).to_be_visible()
    # The value the text quotes, then what the report's KPI reads, then More; no source.
    items = values.locator(":scope .MuiListItemText-root")
    expect(items).to_have_count(3)
    expect(items.nth(0)).to_have_text("levelLevel · 40")
    expect(items.nth(1)).to_have_text("total_mw · mw3,600")
    expect(items.nth(2)).to_contain_text("More")
    expect(values.get_by_text("plant", exact=True)).to_have_count(0)
    items.nth(2).click()
    expect(values.get_by_text("by_month · month", exact=True)).to_be_visible()
    expect(values.get_by_text("Output by month · Mar · first of 3 rows")).to_be_visible()
    values.get_by_text("total_mw · mw", exact=True).click()
    expect(values).to_have_count(0)
    expected = "The plant runs at {{ level.selected }} today.{{ total_mw.result.mw }}"
    page.keyboard.press("ControlOrMeta+Enter")
    wait_until(
        lambda: editor.report["blocks"][0]["text"].replace(" ", "") == expected.replace(" ", ""),
        page,
    )
    expect(text.locator(".fd-report-value").nth(1)).to_have_text("3,600")
