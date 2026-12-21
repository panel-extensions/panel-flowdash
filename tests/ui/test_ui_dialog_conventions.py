"""UI tests: the conventions every dialog and menu shares.

Dialogs focus their first field when they open, run their primary action on
Enter, close on Escape, keep the primary action at the bottom right with
Cancel to its left and line their content up with the title. Menus keep
their labels in one column, with or without an icon, and show the
destructive last entry in the error colour.
"""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.dialogs import (
    DialogFocus,
    cancel_button,
    dialog_body,
    make_dialog,
    primary_button,
)
from panel_flowdash.ui.menus import menu_button, with_danger_last

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Note", description="A short note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/note": note}

# The left edge of each visible menu row's label text, measured on its first text node.
_LABEL_LEFTS = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const rows = roots.flatMap((r) => [...r.querySelectorAll(".MuiMenu-list .MuiMenuItem-root")])
  return rows.filter((row) => row.getClientRects().length).map((row) => {
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT)
    let node
    while ((node = walker.nextNode())) {
      const icon = node.parentElement.closest(".MuiIcon-root, .material-icons, .fd-icon")
      if (!icon && node.textContent.trim()) break
    }
    const range = document.createRange()
    range.selectNodeContents(node)
    const box = range.getBoundingClientRect()
    return {label: node.textContent.trim(), left: box.left, color: getComputedStyle(row).color}
  })
}"""

# Material UI's default error.main, which the test app's theme keeps.
ERROR_COLOR = "rgb(211, 47, 47)"

# The left edge of an element's text.
_TEXT_LEFT = """(el) => {
  const range = document.createRange()
  range.selectNodeContents(el)
  return range.getBoundingClientRect().left
}"""


def _box(locator):
    box = locator.bounding_box()
    assert box is not None
    return box


def _assert_footer_layout(dialog, primary_name, cancel_name="Cancel"):
    """The primary action sits at the bottom right, Cancel just left of it on the same row."""
    paper = _box(dialog)
    primary = _box(dialog.get_by_role("button", name=primary_name, exact=True))
    cancel = _box(dialog.get_by_role("button", name=cancel_name, exact=True))
    close = _box(dialog.get_by_role("button", name="close"))
    right_inset = paper["x"] + paper["width"] - (primary["x"] + primary["width"])
    assert 0 <= right_inset <= 24
    assert cancel["x"] + cancel["width"] <= primary["x"] + 1
    assert abs((cancel["y"] + cancel["height"] / 2) - (primary["y"] + primary["height"] / 2)) <= 1
    assert primary["y"] > close["y"]
    assert close["x"] + close["width"] > primary["x"]


def _serve_dialog(page):
    name = pn.ui.TextInput(label="Name")
    note = pn.ui.Typography("Name the copy.", margin=0)
    create = primary_button("Create copy")
    cancel = cancel_button()
    created = []
    create.on_click(lambda _event: (created.append(name.value), dialog.param.update(open=False)))
    cancel.on_click(lambda _event: dialog.param.update(open=False))
    dialog = make_dialog(note, name, title="Copy the dashboard", primary=create, cancel=cancel)
    opener = pn.ui.Button(label="Open dialog")
    opener.on_click(lambda _event: dialog.param.update(open=True))
    serve_component(page, pn.Column(opener, dialog))
    page.get_by_role("button", name="Open dialog").click()
    shown = page.get_by_role("dialog").filter(has_text="Copy the dashboard")
    expect(shown).to_be_visible()
    return dialog, shown, created


def test_a_dialog_focuses_its_first_field_and_enter_runs_the_primary_action(page):
    _, shown, created = _serve_dialog(page)

    field = shown.get_by_label("Name", exact=True)
    expect(field).to_be_focused()
    page.keyboard.type("Copy of Plant")
    page.keyboard.press("Enter")

    expect(shown).to_be_hidden()
    wait_until(lambda: created == ["Copy of Plant"], page)


@pytest.mark.parametrize("has_field", [False, True])
def test_dialog_focus_only_polls_between_open_and_removal(page, has_field):
    """Only the latest opening can poll, and input or removal stops it."""
    work = page.evaluate(
        """async ([source, hasField]) => {
            const {render} = await import('data:text/javascript,' + encodeURIComponent(source))
            const paper = document.createElement('div')
            paper.className = 'MuiDialog-paper'
            const el = document.createElement('div')
            paper.append(el)
            const field = document.createElement('input')
            if (hasField) paper.append(field)
            document.body.append(paper)

            const events = {}, listeners = new Set(), timers = new Set()
            const capture = opts => typeof opts === 'boolean' ? opts : !!opts?.capture
            window.addEventListener = (name, fn, opts) => {
                listeners.add({name, fn, capture: capture(opts)})
            }
            window.removeEventListener = (name, fn, opts) => {
                for (const listener of listeners) {
                    if (listener.name === name && listener.fn === fn &&
                        listener.capture === capture(opts)) listeners.delete(listener)
                }
            }
            window.setTimeout = fn => { timers.add(fn); return fn }
            window.clearTimeout = fn => timers.delete(fn)
            const pending = () => [listeners.size, timers.size]
            const model = {opened: 0, on: (name, fn) => events[name] = fn}
            render({el, model})
            function openDialog() {
                field.blur()
                model.opened++
                events.opened()
                return pending()
            }
            const work = {closed: pending(), opened: openDialog()}
            const [firstTimer] = timers
            events.opened()
            work.repeated = pending()
            work.sameTimer = timers.has(firstTimer)
            work.reopened = openDialog()
            work.replaced = !timers.has(firstTimer)
            for (const name of ['keydown', 'pointerdown']) {
                const listener = [...listeners].find(l => l.name === name && l.capture)
                listener.fn()
                work[name] = pending()
                openDialog()
            }
            work.beforeRemoval = pending()
            events.remove()
            work.removed = pending()
            return work
        }""",
        [DialogFocus._esm.read_text(encoding="utf-8"), has_field],
    )
    assert work == {
        "closed": [0, 0],
        "opened": [2, 1],
        "repeated": [2, 1],
        "sameTimer": True,
        "reopened": [2, 1],
        "replaced": True,
        "keydown": [0, 0],
        "pointerdown": [0, 0],
        "beforeRemoval": [2, 1],
        "removed": [0, 0],
    }


@pytest.mark.parametrize("refocus", [False, True])
def test_dialog_removal_during_focus_stops_polling(page, refocus):
    """A focus handler can remove the dialog before focus() returns."""
    page.set_content('<div class="MuiDialog-paper"><input><div id="helper"></div></div>')
    timers = page.evaluate(
        """async ([source, refocus]) => {
            const {render} = await import('data:text/javascript,' + encodeURIComponent(source))
            const events = {}
            const model = {opened: 1, on: (name, fn) => events[name] = fn}
            const field = document.querySelector('input')
            const timers = []
            window.setTimeout = fn => timers.push(fn)
            let focuses = 0
            field.addEventListener('focus', () => {
                if (++focuses === 1 && refocus) return
                field.parentNode.remove()
                events.remove()
            })
            render({el: document.querySelector('#helper'), model})
            if (refocus) {
                field.blur()
                const checkFocus = timers.shift()
                checkFocus()
            }
            return timers.length
        }""",
        [DialogFocus._esm.read_text(encoding="utf-8"), refocus],
    )
    expect(page.locator("input")).to_have_count(0)
    assert timers == 0


def test_escape_closes_a_dialog(page):
    dialog, shown, created = _serve_dialog(page)

    page.keyboard.press("Escape")

    expect(shown).to_be_hidden()
    wait_until(lambda: dialog.open is False, page)
    assert created == []


def test_a_dialog_keeps_its_actions_at_the_bottom_right_and_its_content_under_the_title(page):
    _, shown, _ = _serve_dialog(page)

    _assert_footer_layout(shown, "Create copy")
    title = shown.get_by_text("Copy the dashboard", exact=True).evaluate(_TEXT_LEFT)
    text = shown.get_by_text("Name the copy.", exact=True).evaluate(_TEXT_LEFT)
    field = _box(shown.locator(".MuiOutlinedInput-root").first)["x"]
    assert abs(text - title) <= 1
    assert abs(field - title) <= 1


def test_dialog_body_spaces_the_fields_inside_the_material_column(page):
    body = dialog_body(
        pn.ui.Typography("First", margin=0, css_classes=["first-field"]),
        pn.ui.Typography("Second", margin=0, css_classes=["second-field"]),
        gap=16,
    )
    serve_component(page, body)
    first = stable_box(page.locator(".first-field"), page)
    second = stable_box(page.locator(".second-field"), page)
    assert second["y"] - first["y"] - first["height"] == pytest.approx(16, abs=1)


def test_menu_labels_share_one_column_and_the_destructive_entry_is_red(page):
    menu = menu_button(
        label="Actions",
        items=with_danger_last(
            [
                {"label": "Rename", "icon": "edit"},
                {"label": "Move to the top"},
                {"label": "Duplicate", "icon": "content_copy"},
                {"label": "Delete", "icon": "delete"},
            ]
        ),
        danger_last=True,
    )
    serve_component(page, pn.Column(menu))

    page.get_by_role("button", name="Actions").click()
    expect(page.get_by_role("menuitem", name="Delete")).to_be_visible()
    # The menu grows in from a smaller scale.
    stable_box(page.locator(".MuiMenu-paper").filter(visible=True), page)
    rows = page.evaluate(_LABEL_LEFTS)

    assert [row["label"] for row in rows] == ["Rename", "Move to the top", "Duplicate", "Delete"]
    lefts = [row["left"] for row in rows]
    assert max(lefts) - min(lefts) <= 1
    assert rows[-1]["color"] == ERROR_COLOR
    assert all(row["color"] != ERROR_COLOR for row in rows[:-1])
    # panel-material-ui 0.18.0rc9 puts each icon in a ListItemIcon; earlier it is the row's first child.
    icons = page.locator(".MuiMenu-list .MuiMenuItem-root .MuiIcon-root").filter(visible=True)
    expect(icons).to_have_count(3)
    assert {round(_box(icons.nth(i))["width"]) for i in range(icons.count())} == {20}
    colors = [
        icons.nth(i).evaluate("(el) => getComputedStyle(el).color") for i in range(icons.count())
    ]
    assert colors[-1] == ERROR_COLOR
    assert all(color != ERROR_COLOR for color in colors[:-1])


def _serve_app(page, suffix=lambda _model: ""):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [AssetItem(instance_id="n1", component_id="Test/note", x=0, y=0)]
    store.save_asset(model)
    apps = []

    def factory():
        app = FlowDashApp(
            registry=normalize_components(COMPONENTS), store=store, notifications=False
        )
        apps.append(app)
        return app

    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, {"/": factory, "/asset/[^/]+": factory}, suffix=suffix(model))
    return store, model


def test_the_rename_dialog_focuses_the_name_and_escape_cancels(page):
    store, model = _serve_app(page)
    page.get_by_role("button", name="More actions for Plant").click()
    page.get_by_role("menuitem", name="Rename").click()
    dialog = page.get_by_role("dialog").filter(has_text="Rename dashboard")
    expect(dialog).to_be_visible()

    expect(dialog.get_by_label("Name", exact=True)).to_be_focused()
    _assert_footer_layout(dialog, "Rename dashboard")
    page.keyboard.press("Escape")

    expect(dialog).to_be_hidden()
    assert store.find_by_id_or_title(model.asset_id).title == "Plant"


def test_enter_creates_a_report_from_the_create_report_dialog(page):
    store, _ = _serve_app(page)
    page.get_by_role("button", name="New", exact=False).first.click()
    page.get_by_role("menuitem", name="Report").click()
    dialog = page.get_by_role("dialog").filter(has_text="Create report")
    expect(dialog).to_be_visible()

    expect(dialog.get_by_label("Name", exact=True)).to_be_focused()
    page.keyboard.type("Weekly numbers")
    # Enter waits for the typed name to enable the primary action.
    expect(dialog.get_by_role("button", name="Create report")).to_be_enabled()
    page.keyboard.press("Enter")

    expect(dialog).to_be_hidden()
    wait_until(
        lambda: any(m.title == "Weekly numbers" for m in store.all_assets(REPORT_KIND)),
        page,
    )


def test_the_settings_and_clear_canvas_dialogs_share_the_footer(page):
    _serve_app(page, suffix=lambda model: f"/asset/{model.asset_id}?edit=true")
    expect(page.get_by_role("button", name="Done")).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    page.get_by_role("button", name="Settings", exact=True).click()
    settings = page.get_by_role("dialog").filter(has_text="Dashboard settings")
    expect(settings).to_be_visible()
    _assert_footer_layout(settings, "Save settings")
    page.keyboard.press("Escape")
    expect(settings).to_be_hidden()

    page.get_by_role("button", name="More actions").click()
    page.get_by_role("menuitem", name="Clear canvas").click()
    clear = page.get_by_role("dialog").filter(has_text="Clear the canvas?")
    expect(clear).to_be_visible()
    _assert_footer_layout(clear, "Clear canvas")
    page.keyboard.press("Escape")
    expect(clear).to_be_hidden()
