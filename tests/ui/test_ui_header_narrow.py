"""UI tests that the top bar's actions, search, assistant and theme toggle never overlap."""

import re
from itertools import pairwise

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai import Agent

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.dashboard_bar import (
    SAVE_STATE_TEXT_BREAKPOINT,
    SETTINGS_MENU_BREAKPOINT,
    VIEW_MENU_BREAKPOINT,
)
from tests._helpers.agent import scripted
from tests._helpers.ui.header import (
    _HITS_ITSELF,
    EDIT_ACTIONS,
    TOP_BAR,
    VIEW_ACTIONS,
    _button,
    _store,
)
from tests._helpers.ui.view_header import COMPONENTS

from .conftest import _CDN, _from_cache
from .util import (
    DASHBOARD_LOAD_TIMEOUT,
    goto_served,
    serve_component,
    serve_module_app,
    stable_box,
    stable_boxes,
)

pytestmark = [
    pytest.mark.ui,
    pytest.mark.xdist_group("header_narrow"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]

# The boxes of the visible buttons, chips and texts in the top bar: the
# actions, crumbs, health chip and save state. A text inside a button counts
# with its button.
_TOP_BAR_ITEMS = """() => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const bar = roots.map((r) => r.querySelector("header.MuiAppBar-root")).find(Boolean).getBoundingClientRect()
  const items = roots.flatMap((r) => [
    ...r.querySelectorAll("button"),
    ...[...r.querySelectorAll(".MuiTypography-root")].filter(
      (t) => !t.closest("button") && !t.classList.contains("MuiBreadcrumbs-root") && t.textContent.trim()
    ),
  ])
  return items.flatMap((el) => {
    const box = el.getBoundingClientRect()
    if (box.width === 0 || box.top < bar.top || box.bottom > bar.bottom + 1) return []
    const name = el.getAttribute("aria-label") || el.textContent.trim()
    return [{name, left: box.left, right: box.right, height: box.height}]
  })
}"""

# The content of the tooltip shown below a control while it is hovered.
_TOOLTIP = "(el) => getComputedStyle(el, '::after').content"

# The Ask toggle's name, which its tooltip shows below the width its label needs.
ASK = "Ask about this dashboard"


def _agent():
    return Agent(scripted(), deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


def _described_store():
    """The long-titled dashboard with a description, so the title shares its room with the info button."""
    store, dash = _store()
    model = store.load_asset(resolve_identity().user, dash)
    model.settings = {"description": "Wind capacity commissioned across Texas."}
    store.save_asset(model)
    return store, dash


def _expected_names(width: int, edit: bool) -> list[str]:
    # With an assistant, edit mode has Ask too, which opens it.
    names = [*([*EDIT_ACTIONS, "Ask"] if edit else VIEW_ACTIONS), *TOP_BAR]
    if not edit:
        names.append("About this dashboard")
        if width >= VIEW_MENU_BREAKPOINT:
            names += ["Comments", "Full screen"]
    if width < SETTINGS_MENU_BREAKPOINT:
        # Settings is in the overflow menu, so the title keeps its room.
        names = [name for name in names if name != "Settings"]
    return names


def _wait_for_bar(page, width: int, edit: bool) -> list[str]:
    names = _expected_names(width, edit)
    for name in names:
        expect(_button(page, name)).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    stable_boxes([_button(page, name) for name in names], page)
    if edit and width >= SAVE_STATE_TEXT_BREAKPOINT:
        expect(page.get_by_text("All changes saved")).to_be_visible()
    return names


@pytest.fixture(scope="module")
def _header_server():
    template_store, dash = _described_store()
    template = template_store.load_asset(resolve_identity().user, dash)
    registry = normalize_components(COMPONENTS)

    def factory():
        return FlowDashApp(
            registry=registry,
            store=MemoryAssetStore({dash: template}),
            notifications=False,
            agent=_agent(),
        )

    routes = {"/": factory, "/asset/[^/]+": factory}
    with serve_module_app(routes) as base_url:
        yield base_url, dash


def _serve(page, server, width: int, edit: bool):
    base_url, dash = server
    page.set_viewport_size({"width": width, "height": 900})
    suffix = f"/asset/{dash}" + ("?edit=true" if edit else "")
    goto_served(page, base_url, suffix=suffix)
    return _wait_for_bar(page, width, edit)


@pytest.mark.parametrize("edit", [False, True], ids=["view", "edit"])
@pytest.mark.parametrize("width", [640, 899, 900, 1199, 1200, 1535, 1536])
def test_top_bar_items_never_overlap(page, _header_server, width, edit):
    names = _serve(page, _header_server, width, edit)

    items = sorted(page.evaluate(_TOP_BAR_ITEMS), key=lambda item: item["left"])
    if edit and width >= SAVE_STATE_TEXT_BREAKPOINT:
        assert "All changes saved" in [item["name"] for item in items]
    assert items[0]["left"] >= 0
    assert items[-1]["right"] <= width
    for before, after in pairwise(items):
        assert before["right"] <= after["left"] + 1, f"{before['name']} overlaps {after['name']}"
    for name in names:
        assert _button(page, name).evaluate(_HITS_ITSELF), f"{name} is covered"


@pytest.mark.parametrize("width", [640, 899])
def test_a_narrow_window_finds_comments_and_full_screen_in_the_overflow_menu(
    page, _header_server, width
):
    _serve(page, _header_server, width, False)

    for name in ("Comments", "Full screen"):
        expect(_button(page, name)).to_be_hidden()
    _button(page, "More actions").click()
    for name in ("Comments", "Full screen"):
        expect(page.get_by_role("menuitem", name=name)).to_be_visible()
    page.get_by_role("menuitem", name="Comments").click()
    expect(page.locator(".fd-comments-panel")).to_be_visible()


@pytest.mark.parametrize("edit", [False, True], ids=["view", "edit"])
@pytest.mark.parametrize("width", [900, 1440])
def test_top_bar_buttons_keep_their_height_without_labels(page, _header_server, width, edit):
    _serve(page, _header_server, width, edit)

    if edit:
        groups = [
            (["Dataflow", "Layout", "Show the dataflow beside", "Ask"], 36.75),
            (["Settings", "Share", "More actions", "Discard", "Save", "Done"], 34.75),
        ]
    else:
        groups = [([*VIEW_ACTIONS, "Comments", "Full screen", *TOP_BAR], 40)]
    for names, height in groups:
        boxes = stable_boxes([_button(page, name) for name in names], page)
        heights = {name: box["height"] for name, box in zip(names, boxes, strict=True)}
        assert max(heights.values()) - min(heights.values()) <= 1, heights
        assert boxes[0]["height"] == pytest.approx(height, abs=1)
        if not edit and width == 900:
            for name, box in zip(names, boxes, strict=True):
                if name != "Update automatically":
                    assert box["width"] == pytest.approx(height, abs=1), name


def test_refresh_controls_stay_grouped(page, _header_server):
    """Leave the same space on both sides of the refresh pair as before the view utilities."""
    _serve(page, _header_server, 1440, False)
    names = ["Edit", "Refresh now", "Update automatically", "Comments", "Full screen"]
    boxes = stable_boxes([_button(page, name) for name in names], page)
    before, within, after, utilities = [
        right["x"] - left["x"] - left["width"] for left, right in pairwise(boxes)
    ]
    assert within < min(before, after)
    assert after == pytest.approx(before, abs=2)
    assert after == pytest.approx(utilities, abs=2)


@pytest.mark.parametrize("width", [390, 640, 900, 1440])
def test_view_actions_appear_once_across_toolbar_and_menu(page, _header_server, width):
    base_url, dash = _header_server
    page.set_viewport_size({"width": width, "height": 844})
    goto_served(page, base_url, suffix=f"/asset/{dash}")
    page.get_by_text("output chart tile").first.wait_for()
    bar = page.locator("header.MuiAppBar-root")
    actions = [
        "Ask",
        "Edit",
        "Refresh now",
        "Comments",
        "Full screen",
        "About this dashboard",
        *TOP_BAR,
    ]
    more = bar.get_by_role("button", name="More actions")
    expect(more).to_be_visible()
    counts = {
        name: bar.get_by_role("button", name=re.compile(f"^{name}")).count() for name in actions
    }
    more.click()
    menu = page.get_by_role("menu")
    expect(menu).to_be_visible()
    for name, count in counts.items():
        assert count in (0, 1), name
        expect(menu.get_by_role("menuitem", name=name)).to_have_count(1 - count)


@pytest.mark.parametrize(
    ("edit", "names"),
    [
        (False, {"Ask": ASK}),
        (
            True,
            {
                "Dataflow": "Dataflow",
                "Layout": "Layout",
                "Ask": ASK,
            },
        ),
    ],
    ids=["view", "edit"],
)
def test_icon_only_controls_show_their_name_on_hover(page, _header_server, edit, names):
    _serve(page, _header_server, 800, edit)

    for name, tooltip in names.items():
        button = _button(page, name)
        page.mouse.move(1, 400)
        wait_until(lambda b=button: b.evaluate(_TOOLTIP) == "none", page)
        button.hover()
        wait_until(lambda b=button, t=tooltip: b.evaluate(_TOOLTIP) == f'"{t}"', page)
    page.mouse.move(1, 400)

    # Edit is a button rather than a toggle, with a tooltip of its own.
    if not edit:
        _button(page, "Edit").hover()
        expect(page.get_by_role("tooltip").filter(has_text="Edit")).to_be_visible()
        page.mouse.move(1, 400)

    # A disabled button takes no pointer events, so its host shows its name.
    for name in ["Discard", "Save"] if edit else []:
        button = _button(page, name)
        expect(button).to_be_disabled()
        box = stable_box(button, page)
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        wait_until(lambda b=button, n=name: b.evaluate(_TOOLTIP) == f'"{n}"', page)


@pytest.mark.parametrize(("name", "tooltip"), [("Layout", "Layout"), ("Ask", ASK)])
def test_clicking_a_toggle_dismisses_its_tooltip_without_moving_the_pointer(
    page, _header_server, name, tooltip
):
    _serve(page, _header_server, 1200, edit=True)
    button = _button(page, name)
    button.hover()
    wait_until(lambda: button.evaluate(_TOOLTIP) == f'"{tooltip}"', page)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    wait_until(lambda: button.evaluate(_TOOLTIP) == "none", page)


@pytest.mark.parametrize("width", [1200, 1535])
def test_crumbs_give_way_before_the_title_truncates(page, width):
    store, dash = _store(title="Fleet Overview")
    page.set_viewport_size({"width": width, "height": 900})

    def factory():
        return FlowDashApp(
            registry=normalize_components(COMPONENTS), store=store, notifications=False
        )

    serve_component(page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{dash}")
    title = page.locator('nav.MuiBreadcrumbs-root [aria-current="page"]')
    expect(title).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    stable_box(title, page)

    # The trail gives way before the dashboard's title truncates.
    text = title.locator(".nb-label")
    assert text.evaluate("el => el.scrollWidth <= el.clientWidth")


def test_tapping_an_icon_only_control_leaves_no_tooltip_open(browser, _header_server):
    context = browser.new_context(
        viewport={"width": 800, "height": 900}, has_touch=True, is_mobile=True
    )
    context.route(_CDN, _from_cache)
    page = context.new_page()
    try:
        for edit, name in ((False, "Ask"), (True, "Dataflow")):
            _serve(page, _header_server, 800, edit)
            button = _button(page, name)
            button.tap()
            page.wait_for_timeout(800)
            assert button.evaluate(_TOOLTIP) == "none"
    finally:
        context.close()
