"""UI tests for the size, look and alignment of the controls in the row above the tiles."""

import dataclasses
import itertools

import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import AssetItem, FlowDash, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.compiled import sheet_params
from panel_flowdash.widgets import DateRange, MultiChoice, Select, Slider, Toggle

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box, stable_boxes

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

LONG_STATE = "TX (18,315 turbines)"


# A control's view is often wrapped in a column sized like the widget, e.g. by
# the failure overlay, which then keeps the widget's default 300px as its minimum.
def _wrapped(widget):
    return pn.Column(widget, width=widget.width, sizing_mode="stretch_width", margin=0)


@register(page=False, component=True, sidebar=True, title="State")
class StatePicker(Viewer):
    state = param.Selector(default=LONG_STATE, objects=["All states", LONG_STATE])

    def __panel__(self):
        return _wrapped(
            pn.ui.Select.from_param(
                self.param.state, label="State", searchable=True, sizing_mode="stretch_width"
            )
        )


@register(page=False, component=True, sidebar=True, title="Project")
class ProjectPicker(Viewer):
    project = param.String(default=None, allow_None=True)

    def __panel__(self):
        return _wrapped(
            pn.ui.AutocompleteInput.from_param(
                self.param.project,
                options=["Alpha", "Beta"],
                label="Project",
                placeholder="Type a project name",
                sizing_mode="stretch_width",
            )
        )


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/state": StatePicker, "Test/project": ProjectPicker, "Test/note": note}


def _serve(page, width, header_layout, copies=1, **params):
    page.set_viewport_size({"width": width, "height": 900})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        *(
            AssetItem(instance_id=f"{name}{i}", component_id=f"Test/{name}")
            for i in range(copies)
            for name in ("state", "project")
        ),
        AssetItem(instance_id="note", component_id="Test/note"),
    ]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            header_layout=header_layout,
            **params,
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.locator(".flowdash-tile").filter(visible=True).first.wait_for()


def test_widgets_sharing_a_bundle_keep_opposite_breakpoints(page):
    def app():
        return pn.ui.Row(
            pn.ui.Button(label="Phone", **sheet_params("phone-only")),
            pn.ui.Button(label="Desktop", **sheet_params("off-phone")),
        )

    serve_component(page, app)
    for width, shown, hidden in [(390, "Phone", "Desktop"), (1200, "Desktop", "Phone")]:
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.get_by_text(shown, exact=True)).to_be_visible()
        expect(page.get_by_text(hidden, exact=True)).to_be_hidden()


def test_loading_controls_align_with_taller_kpis(page):
    controls = FlowDash(COMPONENTS, notifications=False)._view_controls
    controls.show_loading(top=[None, "kpi"], side=[])
    serve_component(page, controls)

    placeholders = page.locator(".fd-controls-bar .fd-control-full")
    expect(placeholders).to_have_count(2)
    control, kpi = stable_boxes([placeholders.nth(0), placeholders.nth(1)], page)
    assert control["height"] < kpi["height"]
    control_margin, kpi_margin = placeholders.evaluate_all(
        "els => els.map(el => parseFloat(getComputedStyle(el).marginBottom))"
    )
    control_bottom = control["y"] + control["height"] + control_margin
    kpi_bottom = kpi["y"] + kpi["height"] + kpi_margin
    assert abs(control_bottom - kpi_bottom) <= 1


def test_the_shell_loads_its_stylesheets_in_their_own_roots(page):
    """Only the tokens belong to the document, before the host's overrides."""
    _serve(page, 1440, "compact", page_options={"raw_css": [":root { --fd-gutter: 30px; }"]})

    def sheets(selector):
        return page.locator(selector).first.evaluate("""el => [...el.getRootNode().styleSheets]
            .map(sheet => sheet.href)
            .filter(url => url?.includes('/static/extensions/panel-flowdash/css/'))
            .map(url => new URL(url).pathname.split('/').pop())""")

    assert sheets("html") == ["tokens.css"]
    expect(page.locator("html")).to_have_css("--fd-gutter", "30px")
    assert sheets(".fd-nav-progress") == ["shell.css"]
    assert sheets(".fd-edit-button button") == ["shell.css"]
    assert sheets(".fd-more-actions button") == ["shell.css"]
    assert sheets(".fd-controls-bar .MuiOutlinedInput-root") == ["dashboard.css"]
    assert sheets(".fd-control-handle") == ["dashboard.css"]


@pytest.mark.parametrize("header_layout", ["compact", "full"])
@pytest.mark.parametrize("width", [1440, 1024])
def test_controls_row_is_even_and_lines_up_with_the_tiles(page, width, header_layout):
    _serve(page, width, header_layout)

    row = page.locator(".fd-controls-bar")
    outlines = row.locator(".MuiInputBase-root")
    expect(outlines).to_have_count(2)
    expect(row.get_by_role("combobox").first).to_have_text(LONG_STATE)
    boxes = [stable_box(outlines.nth(i), page) for i in range(2)]
    state, project = boxes

    assert not _overlap(state, project)
    assert abs(state["height"] - project["height"]) <= 1
    assert abs(state["y"] - project["y"]) <= 1

    # Both labels sit in the outline's notch, so it is open for each of them.
    for i, label in enumerate(["State", "Project"]):
        notch = (
            outlines.nth(i).locator("legend").evaluate("(el) => el.getBoundingClientRect().width")
        )
        assert notch > 10, label
        label_box = stable_box(row.locator("label").filter(has_text=label), page)
        assert label_box["y"] < boxes[i]["y"] + 2, label

    first_tile = stable_box(page.locator(".flowdash-tile").filter(visible=True).first, page)
    assert abs(state["x"] - first_tile["x"]) <= 2


def _overlap(a, b):
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def test_controls_wrap_instead_of_overlapping(page):
    # Six controls are wider than the row at 1024 px, so they take two lines.
    _serve(page, 1024, "compact", copies=3)

    row = page.locator(".fd-controls-bar")
    outlines = row.locator(".MuiInputBase-root")
    expect(outlines).to_have_count(6)
    boxes = [stable_box(outlines.nth(i), page) for i in range(6)]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert not _overlap(a, b)
    tops = sorted(box["y"] for box in boxes)
    assert sum(b - a > 2 for a, b in itertools.pairwise(tops)) == 1
    row_box = stable_box(row, page)
    assert all(box["x"] + box["width"] <= row_box["x"] + row_box["width"] for box in boxes)


def _in_sidebar(cls):
    sidebar = type(f"Sidebar{cls.__name__}", (cls,), {})
    sidebar.__panel_app_metadata__ = dataclasses.replace(cls.__panel_app_metadata__, sidebar=True)
    return sidebar


BUILTINS = {
    f"Sidebar/{cls.__name__}": _in_sidebar(cls) for cls in (Select, Toggle, DateRange, Slider)
}


def test_builtin_widgets_are_spaced_centred_and_uncut(page):
    page.set_viewport_size({"width": 1440, "height": 900})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id=f"{name.lower()}{i}", component_id=f"Sidebar/{name}")
        for i, name in enumerate(("Select", "Toggle", "DateRange", "Select", "Slider"))
    ]
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components(BUILTINS), store=store, notifications=False
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    row = page.locator(".fd-controls-bar")
    row.wait_for()
    outlines = row.locator(".MuiInputBase-root")
    expect(outlines).to_have_count(3, timeout=DASHBOARD_LOAD_TIMEOUT)
    select, dates, last, switch, track = stable_boxes(
        [
            outlines.nth(0),
            outlines.nth(1),
            outlines.nth(2),
            row.locator(".MuiSwitch-root"),
            row.locator(".MuiSlider-rail"),
        ],
        page,
    )

    # Each control keeps clear of the next, the switch included.
    assert switch["x"] - (select["x"] + select["width"]) >= 16
    assert dates["x"] - (switch["x"] + switch["width"]) >= 16
    assert last["x"] - (dates["x"] + dates["width"]) >= 16
    for control in (switch, track):
        assert (
            abs((control["y"] + control["height"] / 2) - (select["y"] + select["height"] / 2)) <= 2
        )
    assert abs(select["y"] - dates["y"]) <= 1

    field = row.locator(".MuiInputBase-input").nth(1)
    assert field.evaluate("(el) => el.scrollWidth <= el.clientWidth")


def test_a_phone_gives_each_control_the_whole_row(page):
    # Two controls never fit side by side on a phone, so each takes the row
    # rather than a select's width and the row is no taller than it must be.
    page.set_viewport_size({"width": 390, "height": 844})
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, "Plant")
    model.items = [
        AssetItem(instance_id=f"{name.lower()}{i}", component_id=f"Sidebar/{name}")
        for i, name in enumerate(("DateRange", "MultiChoice", "MultiChoice", "Select"))
    ]
    model.items.append(AssetItem(instance_id="note", component_id="Test/note"))
    store.save_asset(model)
    registry = {**BUILTINS, "Sidebar/MultiChoice": _in_sidebar(MultiChoice), "Test/note": note}

    def factory():
        return FlowDashApp(
            registry=normalize_components(registry), store=store, notifications=False
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    page.locator(".flowdash-tile").filter(visible=True).first.wait_for()
    row = page.locator(".fd-controls-bar")
    row.wait_for()
    outlines = row.locator(".MuiInputBase-root")
    expect(outlines).to_have_count(4)
    boxes = [stable_box(outlines.nth(i), page) for i in range(4)]
    tile = stable_box(page.locator(".flowdash-tile").filter(visible=True).first, page)

    for box in boxes:
        assert abs(box["x"] - tile["x"]) <= 2
        assert abs(box["width"] - tile["width"]) <= 2
    assert page.evaluate("document.documentElement.scrollWidth") == 390
