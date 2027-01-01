"""UI tests for PanelHeader, MetaLine and IconActions."""

import re

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash.ui import IconActions, MetaLine, PanelHeader
from tests.ui.util import brightness, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

TIMEOUT = 10000

ACTIONS = [
    {"name": "edit", "icon": "edit", "label": "Edit"},
    {"name": "share", "icon": "share", "label": "Share"},
    {"name": "delete", "icon": "delete_outline", "label": "Delete", "danger": True, "menu": True},
    {"name": "close", "icon": "close", "label": "Close", "pin": True},
]


def _color(locator):
    return locator.evaluate("el => getComputedStyle(el).color")


def _background(locator):
    return locator.evaluate("el => getComputedStyle(el).backgroundColor")


def _serve(page, obj, dark=False, width=600, theme=None):
    page.set_viewport_size({"width": width, "height": 600})
    serve_component(page, pn.ui.Page(main=[obj], dark_theme=dark, theme_config=theme or {}))


def test_meta_line_renders_its_items_and_a_tooltip_when_clipped(page):
    line = MetaLine(
        [
            {"status": "ok", "text": "Live"},
            ("schedule", "Updated today"),
            "Region: North and South America",
        ],
        width=180,
        sizing_mode="fixed",
    )
    _serve(page, line)
    meta = page.locator(".fd-meta-line")
    expect(meta).to_contain_text("Live", timeout=TIMEOUT)
    expect(meta).to_contain_text("Region: North")
    assert meta.evaluate("el => el.scrollWidth > el.clientWidth")
    meta.hover()
    tooltip = page.get_by_role("tooltip")
    expect(tooltip).to_have_text("Live · Updated today · Region: North and South America")

    line.wrap = True
    expect(meta).to_have_css("white-space", "normal")
    wait_until(lambda: meta.evaluate("el => el.scrollWidth <= el.clientWidth"), timeout=TIMEOUT)


def test_icon_actions_call_back_and_fold_into_the_menu_when_narrow(page):
    chosen = []
    actions = IconActions(ACTIONS, overflow_below=300, sizing_mode="stretch_width")
    actions.on_action(chosen.append)
    _serve(page, actions, width=800)

    edit = page.get_by_role("button", name="Edit")
    expect(edit).to_be_visible(timeout=TIMEOUT)
    edit.hover()
    expect(page.get_by_role("tooltip")).to_have_text("Edit", timeout=TIMEOUT)
    edit.click()
    wait_until(lambda: chosen == ["edit"], timeout=TIMEOUT)

    page.get_by_role("button", name="More actions").click()
    delete = page.get_by_role("menuitem", name="Delete")
    expect(delete).to_be_visible()
    delete.click()
    wait_until(lambda: chosen == ["edit", "delete"], timeout=TIMEOUT)

    page.set_viewport_size({"width": 280, "height": 600})
    expect(page.get_by_role("button", name="Edit")).to_have_count(0, timeout=TIMEOUT)
    expect(page.get_by_role("button", name="Close")).to_be_visible()
    page.get_by_role("button", name="More actions").click()
    expect(page.get_by_role("menuitem", name="Share")).to_be_visible()
    page.get_by_role("menuitem", name="Share").click()
    wait_until(lambda: chosen == ["edit", "delete", "share"], timeout=TIMEOUT)


ERROR_MAIN = "#8E24AA"


@pytest.mark.parametrize("dark", [False, True])
def test_a_danger_action_is_drawn_in_the_error_colour(page, dark):
    actions = IconActions(
        [
            {"name": "keep", "icon": "check", "label": "Keep"},
            {**ACTIONS[2], "menu": False},
            ACTIONS[1],
            {**ACTIONS[2], "name": "purge", "label": "Purge"},
        ]
    )
    _serve(page, actions, dark=dark, theme={"palette": {"error": {"main": ERROR_MAIN}}})
    keep, delete = (
        page.get_by_role("button", name="Keep"),
        page.get_by_role("button", name="Delete"),
    )
    expect(delete).to_be_visible(timeout=TIMEOUT)
    assert _color(delete) == "rgb(142, 36, 170)"
    assert _color(keep) != _color(delete)

    page.get_by_role("button", name="More actions").click()
    purge = page.get_by_role("menuitem", name="Purge")
    expect(purge).to_be_visible(timeout=TIMEOUT)
    assert _color(purge) == "rgb(142, 36, 170)"


MARKUP = '<img class="fd-injected" src=x onerror="document.title=1"> <b>bold</b>'


def test_panel_header_shows_markup_in_its_text_as_literal_text(page):
    header = PanelHeader(
        title=MARKUP,
        subtitle=MARKUP,
        message=MARKUP,
        meta=[MARKUP, ("schedule", MARKUP), {"text": MARKUP, "chip": True}],
    )
    _serve(page, pn.ui.Column(header, MetaLine([MARKUP])))
    expect(page.locator(".fd-panel-header-title")).to_have_text(MARKUP, timeout=TIMEOUT)
    expect(page.locator(".fd-panel-header-subtitle")).to_have_text(MARKUP)
    expect(page.locator(".fd-panel-header-message")).to_have_text(MARKUP)
    for line in page.locator(".fd-meta-line").all():
        expect(line).to_contain_text(MARKUP)
    expect(page.locator(".fd-meta-chip")).to_have_text(MARKUP)
    expect(page.locator(".fd-injected")).to_have_count(0)
    expect(page.locator(".fd-panel-header b, .fd-meta-line b")).to_have_count(0)


def test_panel_header_renders_status_meta_and_actions(page):
    chosen = []
    header = PanelHeader(
        title="Revenue by region",
        subtitle="Bar chart",
        description="Sums revenue per region.",
        icon="bar_chart",
        status="warning",
        status_label="Waiting for input",
        meta=["3 inputs", ("schedule", "Updated today")],
        actions=ACTIONS,
        message="Waiting for input",
        message_tone="warning",
    )
    header.on_action(chosen.append)
    _serve(page, header)

    expect(page.locator(".fd-panel-header-title")).to_have_text(
        "Revenue by region", timeout=TIMEOUT
    )
    expect(page.locator(".fd-panel-header-subtitle")).to_have_text("Bar chart")
    expect(page.locator(".fd-meta-line")).to_contain_text("3 inputs")
    expect(page.locator(".fd-panel-header-message")).to_have_text("Waiting for input")

    dot = page.get_by_role("img", name="Status: Waiting for input")
    dot.hover()
    expect(page.get_by_role("tooltip")).to_have_text("Waiting for input", timeout=TIMEOUT)

    page.locator(".fd-panel-header-info button").focus()
    tip = page.get_by_role("tooltip").filter(has_text="Sums revenue per region.")
    expect(tip).to_be_visible(timeout=TIMEOUT)

    page.get_by_role("button", name="Close").click()
    wait_until(lambda: chosen == ["close"], timeout=TIMEOUT)

    header.status = "ok"
    expect(page.locator(".fd-status-ok")).to_have_count(1, timeout=TIMEOUT)


def test_panel_header_stacks_below_its_width_and_places_its_extras(page):
    extra = pn.ui.TextInput(value="A note", sizing_mode="stretch_width", css_classes=["fd-extra"])
    hidden = pn.ui.Button(label="Hidden", visible=False)
    header = PanelHeader(
        title="Orders",
        icon="table_chart",
        variant="bar",
        size="sm",
        stack_below=500,
        extras=[extra, hidden],
        actions=ACTIONS,
    )
    _serve(page, header, width=900)

    root = page.locator(".fd-panel-header")
    expect(root).to_have_class(re.compile(r"\bfd-inline\b"), timeout=TIMEOUT)
    title_box = page.locator(".fd-panel-header-title").bounding_box()
    extra_box = page.locator(".fd-extra").bounding_box()
    assert (
        abs(
            (extra_box["y"] + extra_box["height"] / 2) - (title_box["y"] + title_box["height"] / 2)
        )
        < 12
    )
    expect(page.get_by_role("button", name="Hidden")).to_be_hidden()

    page.set_viewport_size({"width": 400, "height": 600})
    expect(root).to_have_class(re.compile(r"\bfd-stacked\b"), timeout=TIMEOUT)
    wait_until(
        lambda: (
            page.locator(".fd-extra").bounding_box()["y"]
            > page.locator(".fd-panel-header-title").bounding_box()["y"] + 10
        ),
        timeout=TIMEOUT,
    )

    hidden.visible = True
    expect(page.get_by_role("button", name="Hidden")).to_be_visible(timeout=TIMEOUT)


@pytest.mark.parametrize("dark", [False, True])
def test_panel_header_follows_the_theme(page, dark):
    header = PanelHeader(title="Orders", icon="table_chart", avatar=True, meta=["12 rows"])
    _serve(page, pn.ui.Paper(header, sizing_mode="stretch_width"), dark=dark)
    title = page.locator(".fd-panel-header-title")
    expect(title).to_have_text("Orders", timeout=TIMEOUT)
    text = brightness(_color(title))
    meta = brightness(_color(page.locator(".fd-meta-line")))
    assert (text > 180) if dark else (text < 80)
    assert (meta > 120) if dark else (meta < 140)
    avatar = page.locator(".fd-panel-header-avatar")
    assert _background(avatar) != "rgba(0, 0, 0, 0)"
