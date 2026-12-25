"""A private request sends no draft, tool trace or raw result to the browser."""

import asyncio
import re
import threading
from dataclasses import replace

import panel as pn
import pytest

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore
from panel_flowdash.agent.chat_policy import ChatPolicyApp, PrivateAnswer
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import Identity, resolve_identity
from tests._helpers.chat_policy import CANARY, Host, Vault
from tests._helpers.ui.shell import _serve_app, _store_with

from .util import AGENT_RUN_TIMEOUT, DASHBOARD_LOAD_TIMEOUT, open_assistant, wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui


@pytest.mark.parametrize(
    "surface,width", [("explore", 1280), ("explore", 390), ("assistant", 1280)]
)
def test_only_the_verified_answer_reaches_the_browser(page, monkeypatch, surface, width):
    release = threading.Event()
    host = Host()

    async def verify(run, text):
        if CANARY not in text or not await asyncio.to_thread(release.wait, 20):
            return None
        if run.question == "Again":
            return PrivateAnswer(
                '<img src="https://example.invalid/track"> ![pixel](https://example.invalid/pixel)'
            )
        return PrivateAnswer(
            "The **North** site produced **42 MWh** in May.",
            pn.ui.Chip(label="Verified against the May report", icon="verified", color="success"),
        )

    host.final = verify
    agent = Agent(FunctionModel(stream_function=host.stream))
    frames = []
    page.on("websocket", lambda socket: socket.on("framereceived", frames.append))
    monkeypatch.setattr("tests._helpers.ui.shell.FlowDashApp", ChatPolicyApp)
    page.set_viewport_size({"width": width, "height": 800})
    if surface == "explore":
        store = MemoryAssetStore()
        asset_id = store.create_asset(resolve_identity().user, "Notes", kind=CHAT_KIND).asset_id
    else:
        store, (asset_id,) = _store_with("Plant")
    _serve_app(
        page,
        store,
        f"/asset/{asset_id}",
        agent=agent,
        explore_agent=agent,
        chats=True,
        chat_policy=host.policy,
    )
    if surface == "explore":
        composer = page.locator(".flowdash-explore textarea").first
    else:
        open_assistant(page)
        composer = page.get_by_placeholder(re.compile("^Ask the agent")).filter(visible=True)
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer.fill("How much did the North site produce in May?")
    composer.press("Enter")
    slot = page.locator(".fd-private-answer").filter(visible=True)
    try:
        expect(slot).to_contain_text("Checking the sources", timeout=AGENT_RUN_TIMEOUT)
        expect(slot.get_by_role("button", name="Cancel")).to_be_visible()
        expect(page.locator(".pa-step-list-summary")).to_have_count(0)
    finally:
        release.set()
    footer = slot.get_by_text("Verified against the May report")
    expect(footer).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    expect(slot).to_contain_text("42 MWh")
    expect(composer).to_have_value("")
    assert footer.bounding_box()["x"] + footer.bounding_box()["width"] <= width
    composer.fill("Again")
    composer.press("Enter")
    expect(slot).to_contain_text("pixel", timeout=AGENT_RUN_TIMEOUT)
    expect(slot.locator("img")).to_have_count(0)
    expect(footer).to_have_count(0)
    assert frames and CANARY not in repr(frames)


def test_ending_the_session_discards_a_displayed_private_answer(page, monkeypatch):
    apps = []
    host = Host()

    def verify(run, text):
        end = pn.ui.Button(label="End session")
        end.on_click(lambda _: apps[0]._retire_session(notice="Access ended"))
        return PrivateAnswer("Verified result", end)

    host.final = verify
    agent = Agent(FunctionModel(stream_function=host.stream))
    monkeypatch.setattr("tests._helpers.ui.shell.FlowDashApp", ChatPolicyApp)
    store = MemoryAssetStore()
    chat = store.create_asset(resolve_identity().user, "Notes", kind=CHAT_KIND)
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        apps,
        agent=agent,
        explore_agent=agent,
        chats=True,
        chat_policy=host.policy,
    )
    composer = page.locator(".flowdash-explore textarea").first
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer.fill("How much?")
    composer.press("Enter")
    answer = page.get_by_text("Verified result")
    expect(answer).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    page.get_by_role("button", name="End session").click()
    expect(page.get_by_text("Access ended")).to_be_visible()
    expect(answer).to_have_count(0)
    assert not apps[0]._chat_turns.slots["explore"].objects


@pytest.mark.parametrize("change", ["identity", "missing", "revoked", "late"])
def test_private_reload_never_sends_unavailable_content(page, monkeypatch, change):
    host = Vault()
    store = MemoryAssetStore()
    chat = store.create_asset("alice", "Energy review", kind=CHAT_KIND)
    user = "alice"
    installed = True
    apps = []
    pending = threading.Event()
    cancelled = threading.Event()

    def factory(**params):
        if not installed:
            return FlowDashApp(**params)
        app = ChatPolicyApp(chat_policy=host.policy, **params)
        apps.append(app)
        return app

    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: Identity(user=user))
    monkeypatch.setattr("tests._helpers.ui.shell.FlowDashApp", factory)
    agent = Agent(FunctionModel(stream_function=host.stream))
    frames = []
    page.on("websocket", lambda socket: socket.on("framereceived", frames.append))
    page.set_viewport_size({"width": 1280, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        agent=agent,
        explore_agent=agent,
        chats=True,
    )
    composer = page.locator(".flowdash-explore textarea").first
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer.fill(f"What was the verified yield for {CANARY}?")
    composer.press("Enter")
    expect(page.locator(".fd-private-answer").filter(visible=True)).to_contain_text(
        "42 MWh", timeout=AGENT_RUN_TIMEOUT
    )
    assert len(host.records) == 1
    (ref,) = host.records
    if change == "revoked":
        policy = host.policy

        def revoke(_):
            host.allowed = False
            apps[-1].clear_private_chat()

        def with_view(identity):
            original = policy(identity)

            def lookup(ref, followup):
                result = original.protected.resolve(ref, followup)
                if result is None or followup:
                    return result
                button = pn.ui.Button(label="Revoke access")
                button.on_click(revoke)
                return replace(result, answer=replace(result.answer, view=button))

            return replace(original, protected=replace(original.protected, resolve=lookup))

        host.policy = with_view
    page.reload()
    restored = page.locator(".fd-protected-turns")
    expect(restored).to_contain_text("42 MWh", timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(restored).to_contain_text(f"What was the verified yield for {CANARY}?")
    assert ref.key not in repr(frames)
    if change == "revoked":
        restored.get_by_role("button", name="Revoke access").click()
        expect(restored).to_contain_text("Private answer unavailable")
        expect(restored).not_to_contain_text(CANARY)
    expect(restored.get_by_role("button")).to_have_count(0)
    if change == "identity":
        user = "bob"
        assert store.set_owner(chat.asset_id, user)
    elif change == "missing":
        installed = False
    elif change == "late":
        policy = host.policy

        def delayed(identity):
            original = policy(identity)

            async def lookup(ref, followup):
                if followup:
                    return None
                answer = original.protected.resolve(ref, None)
                pending.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    return answer

            def revoke(run):
                apps[-1].clear_private_chat()
                return original.begin(run)

            return replace(
                original, begin=revoke, protected=replace(original.protected, resolve=lookup)
            )

        host.policy = delayed
    frames.clear()
    host.requests.clear()
    page.reload()
    expect(restored).to_contain_text("Private answer unavailable", timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(composer).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    if change == "late":
        wait_until(pending.is_set, page, timeout=AGENT_RUN_TIMEOUT)
    composer.fill("public question" if change == "missing" else "Follow up")
    composer.press("Enter")
    result = "public answer" if change == "missing" else "Follow-up result"
    expect(page.get_by_text(result, exact=True).first).to_be_visible(timeout=AGENT_RUN_TIMEOUT)
    if change == "late":
        wait_until(cancelled.is_set, page, timeout=AGENT_RUN_TIMEOUT)
    expect(restored).to_contain_text("Private answer unavailable")
    assert host.requests and CANARY not in repr(host.requests)
    assert frames and CANARY not in repr(frames) and ref.key not in repr(frames)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_restored_private_turn_matches_live_alignment_in_explore_split_and_phone(
    page, monkeypatch, scheme
):
    from panel_agents.security import untrusted_markdown

    host = Vault()
    store = MemoryAssetStore()
    chat = store.create_asset("alice", "USGS Mineral Summaries", kind=CHAT_KIND)

    def citation_view():
        sources = pn.ui.Column(
            pn.ui.Button(
                label="[1] usgs-mcs2025-rare-earths.pdf, page 1", variant="text", margin=0
            ),
            sizing_mode="stretch_width",
        )
        return pn.ui.Column(
            pn.ui.Column(
                untrusted_markdown(
                    "Based only on the passages I could check:", sizing_mode="stretch_width"
                ),
                pn.ui.FlexBox(
                    untrusted_markdown(
                        "“45,000 tons of REO in mineral concentrates were produced.”", margin=0
                    ),
                    pn.ui.Button(label="1", size="small", margin=0),
                    sizing_mode="stretch_width",
                ),
                pn.ui.Accordion(
                    ("Sources", sources),
                    active=[],
                    elevation=0,
                    sizing_mode="stretch_width",
                ),
                sizing_mode="stretch_width",
            ),
            pn.ui.Typography("Index search · 3 of 3 PDFs indexed", variant="caption"),
        )

    base_policy = host.policy

    def with_citation(identity):
        original = base_policy(identity)

        def final(run, text):
            return PrivateAnswer(
                "Summary answer.",
                view=citation_view(),
                save=True,
                steps=("Read a passage", "Checked a quote"),
            )

        def lookup(ref, followup):
            result = original.protected.resolve(ref, followup)
            if result is None or followup:
                return result
            return replace(
                result,
                answer=PrivateAnswer(
                    "Summary answer.",
                    view=citation_view(),
                    steps=("Read a passage", "Checked a quote"),
                ),
            )

        return replace(
            original,
            final=final,
            protected=replace(original.protected, resolve=lookup),
        )

    host.policy = with_citation

    def configure(app, content, route):
        feed = app.editor.explore_feed
        if feed.chat_configured:
            return
        inspect_btn = pn.ui.IconButton(icon="description", aria_label="Inspect source", margin=0)
        inspect_btn.on_click(
            lambda _: feed.open_inspector(
                pn.ui.Typography("Source passage preview", variant="body2"), title="Source 1 of 1"
            )
        )
        feed.configure_chat(inspector=True, composer_action=inspect_btn)

    monkeypatch.setattr(
        "panel_flowdash.app.resolve_identity", lambda config: Identity(user="alice")
    )
    monkeypatch.setattr(
        "tests._helpers.ui.shell.FlowDashApp",
        lambda **params: ChatPolicyApp(chat_policy=host.policy, **params),
    )
    agent = Agent(FunctionModel(stream_function=host.stream))
    page.set_viewport_size({"width": 1280, "height": 800})
    _serve_app(
        page,
        store,
        f"/asset/{chat.asset_id}",
        agent=agent,
        explore_agent=agent,
        chats=True,
        configure_layout=configure,
        page_options={"dark_theme": scheme == "dark"},
    )
    explore = page.locator(".flowdash-explore")
    composer_input = explore.locator("textarea").first
    expect(composer_input).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    composer_input.fill("What was U.S. domestic production in 2024?")
    composer_input.press("Enter")

    def check_alignment(container, *, split: bool, width: int):
        composer = explore.locator(
            ".chat-interface-input-container .MuiOutlinedInput-root"
        ).first.bounding_box()
        bubble = container.locator(".fd-question .MuiPaper-root").first.bounding_box()
        steps = container.locator(".pa-step-list").first.bounding_box()
        answer = container.locator(".fd-turn-answer .fd-turn-markdown").first.bounding_box()
        paragraph = container.get_by_text(
            "Based only on the passages I could check:"
        ).bounding_box()
        quote = container.get_by_text(
            "“45,000 tons of REO in mineral concentrates were produced.”"
        ).bounding_box()
        accordion = container.locator(".MuiAccordion-root").first.bounding_box()
        sources_title = container.locator(".MuiAccordionSummary-content").first.bounding_box()
        caption = container.get_by_text("Index search · 3 of 3 PDFs indexed").bounding_box()

        c_left, c_right = composer["x"], composer["x"] + composer["width"]
        assert abs((bubble["x"] + bubble["width"]) - c_right) <= 1.0
        assert abs(steps["x"] - c_left) <= 1.0
        assert abs((steps["x"] + steps["width"]) - c_right) <= 1.0
        assert abs(answer["x"] - c_left) <= 1.0
        assert abs((answer["x"] + answer["width"]) - c_right) <= 1.0
        assert abs(paragraph["x"] - c_left) <= 1.0
        assert abs(quote["x"] - c_left) <= 1.0
        assert abs(accordion["x"] - c_left) <= 1.0
        assert abs((accordion["x"] + accordion["width"]) - c_right) <= 1.0
        assert abs(sources_title["x"] - c_left) <= 1.0
        assert abs(caption["x"] - c_left) <= 1.0
        if split:
            explore_box = explore.bounding_box()
            separator = explore.get_by_role("separator", name="Resize chat").bounding_box()
            assert c_left >= explore_box["x"] + 12
            assert c_right <= separator["x"] - 12
        else:
            assert c_left >= 12 and c_right <= width - 12

    # Check live private turn alignment (with outer Column omitting sizing_mode).
    live_slot = page.locator(".fd-private-answer").filter(visible=True)
    expect(live_slot).to_contain_text("Summary answer.", timeout=AGENT_RUN_TIMEOUT)
    check_alignment(live_slot, split=False, width=1280)

    page.reload()
    restored = page.locator(".fd-protected-turns")
    expect(restored.locator(".fd-question")).to_contain_text(
        "What was U.S. domestic production in 2024?", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    # Question renders as a bubble with a visible timestamp; privacy sits once in the header.
    expect(restored.locator(".fd-question .chat-message-meta")).to_have_css("opacity", "1")
    expect(page.locator(".fd-chat-bar .fd-chat-privacy .MuiChip-label")).to_have_text("Private")
    expect(restored.get_by_text("Private", exact=True)).to_have_count(0)

    # Stored steps summary renders collapsed through the same StepList component.
    step_btn = restored.locator(".pa-step-list-summary button")
    expect(step_btn).to_contain_text("Read a passage")
    expect(step_btn).to_have_attribute("aria-expanded", "false")

    check_alignment(restored, split=False, width=1280)

    # Split view (inspector open beside the restored chat) keeps padding and alignment.
    explore.get_by_role("button", name="Inspect source").click()
    expect(page.get_by_role("dialog", name="Source 1 of 1")).to_be_visible()
    check_alignment(restored, split=True, width=1280)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog", name="Source 1 of 1")).to_be_hidden()

    # Phone width (390 px): wait until the sidebar collapses and the composer spans the phone column.
    page.set_viewport_size({"width": 390, "height": 800})
    wait_until(
        lambda: (
            (
                box := explore.locator(
                    ".chat-interface-input-container .MuiOutlinedInput-root"
                ).first.bounding_box()
            )
            is not None
            and box["x"] <= 20
            and 340 <= box["width"] < 380
        ),
        page,
    )
    check_alignment(restored, split=False, width=390)
