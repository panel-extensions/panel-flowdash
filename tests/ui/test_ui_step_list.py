import time

import panel_material_ui as pmui
import pytest
from panel.tests.util import wait_until
from panel_agents import StepList

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui

NOTICE = {
    "severity": "error",
    "title": "The answer stopped with an error",
    "text": "Nothing in this chat was changed.",
    "details": "Request timed out after 60 s",
    "actions": [
        {"label": "Retry", "icon": "refresh", "variant": "contained"},
        {"label": "Retry with another model", "variant": "outlined", "menu": ["gpt-a", "gpt-b"]},
        {"label": "Show details", "variant": "text", "details": True},
    ],
}


def _serve(page, **params):
    view = StepList(**params)
    events = []
    view.on_toggle(lambda opened: events.append(("toggle", opened)))
    view.on_action(lambda kind, msg: events.append((kind, msg)))
    frames = []
    page.on("websocket", lambda ws: ws.on("framereceived", lambda f: frames.append(len(f))))
    serve_component(page, pmui.Page(main=[view]))
    return view, events, frames


def test_a_running_step_counts_up_in_the_browser_without_the_server(page):
    now = time.time()
    _, _, frames = _serve(
        page,
        summary="Working · step 1",
        status="running",
        open=True,
        started=now - 5,
        clock=now,
        steps=[{"id": "c1", "status": "running", "label": "Add kpi…", "started": now - 2}],
        placeholder=True,
    )
    step = page.get_by_role("listitem", name="Add kpi…")
    expect(step).to_be_visible()
    expect(page.locator(".pa-answer-placeholder")).to_be_visible()
    first = step.locator(".pa-step-time").inner_text()
    header = page.locator(".pa-step-list-summary button").inner_text()
    sent = len(frames)

    page.wait_for_timeout(1200)

    assert step.locator(".pa-step-time").inner_text() != first
    assert page.locator(".pa-step-list-summary button").inner_text() != header
    assert len(frames) == sent


def test_opening_and_closing_happens_in_the_browser_and_tells_python(page):
    _, events, _ = _serve(
        page,
        summary="Looked at turbines",
        duration=3.6,
        steps=[{"id": "c1", "status": "success", "label": "Looked at turbines", "duration": 0.1}],
        model_label="gpt-test · 1 model call",
        model_calls=["gpt-test · 50 in · 8 out"],
    )
    summary = page.locator(".pa-step-list-summary button")
    expect(summary).to_contain_text("Looked at turbines · 3.6 s")
    expect(summary).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_role("list", name="Looked at turbines")).to_have_count(0)

    summary.click()
    expect(page.get_by_role("listitem", name="Looked at turbines")).to_contain_text("100 ms")
    expect(summary).to_have_attribute("aria-expanded", "true")
    wait_until(lambda: events == [("toggle", True)], page)
    page.get_by_role("button", name="Show model calls").click()
    expect(page.locator(".pa-model-call-list")).to_have_text("gpt-test · 50 in · 8 out")

    summary.click()
    expect(page.get_by_role("list", name="Looked at turbines")).to_have_count(0)
    wait_until(lambda: events[-1] == ("toggle", False), page)


def test_sql_and_trace_links_reach_python(page):
    _, events, _ = _serve(
        page,
        summary="Ran SQL",
        open=True,
        show_trace=True,
        trace_label="Open the trace",
        steps=[
            {
                "id": "c7",
                "status": "success",
                "label": "Ran SQL",
                "action_label": "SQL on the card",
            }
        ],
    )
    page.locator(".pa-step-link button").click()
    wait_until(lambda: ("step_action", {"type": "step_action", "step": "c7"}) in events, page)
    page.get_by_role("button", name="Open the trace").click()
    wait_until(lambda: ("trace", {"type": "trace"}) in events, page)


def test_a_running_steps_sql_can_be_copied(page, context):
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    _serve(
        page,
        summary="Working · step 1",
        status="running",
        open=True,
        clock=time.time(),
        steps=[
            {
                "id": "c1",
                "status": "running",
                "label": "Run SQL…",
                "code": "SELECT 1",
                "code_label": "Copy the SQL",
            }
        ],
    )
    page.get_by_role("button", name="Copy the SQL").click()
    wait_until(lambda: page.evaluate("navigator.clipboard.readText()") == "SELECT 1", page)


def test_a_notice_shows_details_in_the_browser_and_sends_its_actions(page):
    _, events, _ = _serve(page, show_steps=False, notices=[NOTICE])
    notice = page.locator(".pa-notice.error")
    expect(notice.get_by_text("The answer stopped with an error")).to_be_visible()
    expect(page.locator(".pa-step-list")).to_have_count(0)

    notice.get_by_role("button", name="Show details").click()
    expect(notice.locator(".pa-notice-details")).to_contain_text("timed out")
    notice.get_by_role("button", name="Retry", exact=True).click()
    notice.get_by_role("button", name="Retry with another model").click()
    page.get_by_role("menuitem", name="gpt-b").click()

    wait_until(
        lambda: (
            [msg for kind, msg in events if kind == "notice"]
            == [
                {"type": "notice", "notice": 0, "action": 0, "item": None},
                {"type": "notice", "notice": 0, "action": 1, "item": 1},
            ]
        ),
        page,
    )


def test_text_from_the_model_and_hosts_is_shown_as_text(page):
    hostile = "<img src=x onerror=window.__pwned=1>"
    _serve(
        page,
        summary=hostile,
        note=hostile,
        status="failed",
        open=True,
        duration=2.0,
        steps=[
            {
                "id": "c1",
                "status": "failed",
                "label": hostile,
                "detail": hostile,
                "error": hostile,
                "duration": 1.0,
            }
        ],
        model_label=hostile,
        model_calls=[hostile],
        notices=[
            {
                "severity": "warning",
                "title": hostile,
                "text": hostile,
                "details": hostile,
                "actions": [
                    {"label": "Pick", "variant": "outlined", "menu": [hostile]},
                    {"label": "Show details", "variant": "text", "details": True},
                ],
            }
        ],
    )
    block = page.locator(".pa-step-list")
    expect(block.locator(".pa-step-label")).to_have_text(hostile)
    expect(block.locator(".pa-step-detail")).to_have_text(hostile)
    expect(block.locator(".pa-step-error")).to_have_text(hostile)
    expect(block.locator(".pa-model-label")).to_have_text(hostile)
    page.get_by_role("button", name="Show model calls").click()
    expect(block.locator(".pa-model-call-list")).to_have_text(hostile)

    notice = page.locator(".pa-notice")
    expect(notice.locator(".pa-notice-title")).to_have_text(hostile)
    expect(notice.locator(".pa-notice-text")).to_have_text(hostile)
    notice.get_by_role("button", name="Show details").click()
    expect(notice.locator(".pa-notice-details-text")).to_have_text(hostile)
    notice.get_by_role("button", name="Pick").click()
    expect(page.get_by_role("menuitem")).to_have_text(hostile)

    expect(page.locator(".pa-step-list img, .pa-notice img, .MuiMenu-paper img")).to_have_count(0)
    assert page.evaluate("window.__pwned") is None
