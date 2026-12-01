"""UI tests for a dashboard's controls after moving between dashboards inside the app."""

import panel_material_ui as pmui
import pytest
from panel.tests.util import wait_until

from panel_flowdash import DashboardItem, MemoryDashboardStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

# The app re-renders the editor as it loads a dashboard, so a click can reach
# Bokeh as a model it already knows, which only warns; see test_ui.py.
pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, sidebar=True, title="State")
def state_select(config):
    return pmui.Select(label="State", options=["TX", "CA"], sizing_mode="stretch_both")


@register(page=False, component=True, sidebar=True, title="Project")
def project_select(config):
    return pmui.Select(label="Project", options=["Alpha", "Beta"], sizing_mode="stretch_both")


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


COMPONENTS = {"Test/state": state_select, "Test/project": project_select, "Test/note": note}

# Each dashboard's title and the label of the control in its sidebar.
DASHBOARDS = {"Plant": "State", "Depot": "Project"}


def _store():
    store = MemoryDashboardStore()
    user = resolve_identity().user
    for title, control in DASHBOARDS.items():
        model = store.create_dashboard(user, title)
        model.items = [
            DashboardItem(instance_id="c1", component_id=f"Test/{control.lower()}", x=0, y=0),
            DashboardItem(instance_id="n1", component_id="Test/note", x=0, y=200),
        ]
        model.tile_layout = [
            {"instance_id": "c1", "area": "sidebar"},
            {"instance_id": "n1", "width": 100, "height": 200},
        ]
        store.save_dashboard(model)
    return store


def _serve_app(page, **params):
    store = _store()

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS),
            store=store,
            notifications=False,
            controls_position="left",
            **params,
        )

    routes = {
        "/": factory,
        "/browse": factory,
        "/dashboards": factory,
        "/dash/[^/]+": factory,
    }
    serve_component(page, routes)


def _expect_controls(page, title):
    """Wait for *title* to be shown with the control of its sidebar, and no other's."""
    switcher = page.get_by_role("button", name=title, exact=True)
    expect(switcher).to_be_visible(timeout=15000)
    panel = page.locator(".fd-controls-panel")
    expect(panel.get_by_role("combobox", name=DASHBOARDS[title])).to_be_visible(timeout=15000)
    expect(panel.get_by_role("combobox")).to_have_count(1)


# A project's `edit_workspace: split` sets the editor's mode to "split" for
# viewers too, who are shown the grid alone.
@pytest.mark.parametrize("mode", ["dashboard", "split"])
def test_controls_show_after_every_move_between_dashboards(page, mode):
    page.set_viewport_size({"width": 1400, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _serve_app(page, editor_options={"mode": mode})

    page.get_by_text("Depot", exact=True).last.click()
    _expect_controls(page, "Depot")
    current = "Depot"
    # Through the breadcrumb's switcher the editor stays on the page while the
    # sidebar empties and fills again; through Browse it leaves the page.
    for via in ["switcher", "browse"] * 3:
        target = "Plant" if current == "Depot" else "Depot"
        if via == "switcher":
            page.get_by_role("button", name=current, exact=True).click()
            page.get_by_role("menuitem", name=target).click()
        else:
            page.get_by_role("button", name="Browse", exact=True).first.click()
            page.get_by_text("Dataflow dashboards built").wait_for()
            page.get_by_text(target, exact=True).last.click()
        _expect_controls(page, target)
        current = target
    wait_until(lambda: not errors, page, timeout=1000)
