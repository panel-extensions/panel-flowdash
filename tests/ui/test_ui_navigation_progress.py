"""UI tests for the loading state a navigation shows from the click on, while the server builds the next page."""

import asyncio
import getpass
import re
import threading
import time
from urllib.parse import urlparse

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash import DataChip, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.sidebar import SECTION_NAV_CLASS, SidebarSection
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.navigation_progress import NavigationProgress

from .util import HeldSocket, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

HOLD = 2


@register(page=False, component=True, title="Note")
def note(config):
    return "note tile"


# Finds an element in the page, looking into shadow roots.
_FIND = """(selector, root = document) => {
    const hit = root.querySelector(selector);
    if (hit) return hit;
    for (const el of root.querySelectorAll("*")) {
        const inner = el.shadowRoot && find(selector, el.shadowRoot);
        if (inner) return inner;
    }
    return null;
}"""


@register(page=True, title="About the data")
def about_the_data():
    return "Where the turbine data comes from"


@pytest.fixture
def store():
    store = MemoryAssetStore()
    store.create_asset(resolve_identity().user, "Fleet overview")
    store.create_asset(
        resolve_identity().user, "Which manufacturers built the most?", kind=CHAT_KIND
    )
    return store


def _hold_chats(monkeypatch, seconds):
    """Hold the server for *seconds* while it builds /chats."""
    chats_page = FlowDashApp._chats_page

    def slow_chats_page(self, *args, **kwargs):
        time.sleep(seconds)
        return chats_page(self, *args, **kwargs)

    monkeypatch.setattr(FlowDashApp, "_chats_page", slow_chats_page)


@pytest.fixture
def slow_chats(monkeypatch):
    _hold_chats(monkeypatch, HOLD)


def _serve(page, store):
    routes = FlowDashApp.build_routes(
        registry=normalize_components({"Test/note": note, "Docs/about": about_the_data}),
        store=store,
        notifications=False,
        home="explore",
        explore_agent=False,
        data_chips=lambda _identity: [DataChip("duckdb:turbines", "turbines", "Wind")],
        suggest_questions=lambda chips: ["What data is there?"],
    )
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes)
    page.locator(".fd-nav-progress").wait_for(state="attached")


def _browse_card(page):
    return page.locator(".flowdash-dashboard-card").get_by_text("Fleet overview", exact=True)


def _chats_rail_item(page):
    return page.locator(".pmui-rail-item").get_by_text("Chats", exact=True)


def test_the_page_being_left_hides_at_once_and_the_next_one_shows_loading(page, store, slow_chats):
    socket = HeldSocket(page)
    _serve(page, store)
    expect(_browse_card(page)).to_be_visible()
    progress = page.locator(".fd-nav-progress")
    expect(progress).to_be_hidden()

    # Nothing from the server reaches the page, so the browser hides it on its own.
    socket.hold("server")
    _chats_rail_item(page).click()
    expect(_browse_card(page)).to_be_hidden(timeout=1000)
    expect(page.locator(".fd-nav-bar")).to_be_visible(timeout=1000)
    # The rail stays in reach while the next page loads.
    expect(_chats_rail_item(page)).to_be_visible()
    socket.release()

    # After a moment, while the server still builds the page, a spinner says it is loading.
    expect(progress.get_by_text("Loading…")).to_be_visible(timeout=HOLD * 1000)

    chat_card = page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )
    expect(chat_card).to_be_visible(timeout=10000)
    expect(progress).to_be_hidden()
    assert urlparse(page.url).path == "/chats"


# Records how long after the next popstate the loading state started.
_TIME_THE_NEXT_POPSTATE = f"""() => {{
    const find = {_FIND};
    const progress = find(".fd-nav-progress");
    window.__navigation = {{}};
    window.addEventListener("popstate", () => {{
        const start = performance.now();
        new MutationObserver((_records, observer) => {{
            if (progress.classList.contains("active")) {{
                window.__navigation.started = performance.now() - start;
                observer.disconnect();
            }}
        }}).observe(progress, {{attributes: true, attributeFilter: ["class"]}});
    }}, {{once: true}});
}}"""


def test_back_starts_the_loading_state_without_waiting_for_the_server(page, store):
    _serve(page, store)
    _chats_rail_item(page).click()
    chat_card = page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )
    expect(chat_card).to_be_visible(timeout=10000)
    chat_card.click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)

    page.evaluate(_TIME_THE_NEXT_POPSTATE)
    page.go_back()
    wait_until(
        lambda: page.evaluate("window.__navigation.started") is not None, page, timeout=2000
    )
    assert page.evaluate("window.__navigation.started") < 100
    # The server ends it once it handled the URL change.
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)


def test_a_stalled_navigation_says_so_and_retry_loads_its_page_again(page, store, monkeypatch):
    builds = []
    release = threading.Event()
    call_section_view = FlowDashApp._call_section_view

    async def held_section_view(self, section, *args, **kwargs):
        if section.id == CHATS_SECTION_ID:
            builds.append(time.monotonic())
            # The first build stalls until released; Retry's goes through.
            while len(builds) == 1 and not release.is_set():
                await asyncio.sleep(0.05)
        return await call_section_view(self, section, *args, **kwargs)

    monkeypatch.setattr(FlowDashApp, "_call_section_view", held_section_view)
    monkeypatch.setattr(NavigationProgress.param.slow_after, "default", 1000)
    _serve(page, store)
    _chats_rail_item(page).click()

    slow = page.get_by_text("Still loading. The server is slow to respond.")
    expect(slow).to_be_visible(timeout=5000)
    assert len(builds) == 1
    page.locator(".fd-nav-progress").get_by_role("button", name="Retry").click()
    expect(slow).to_be_hidden()

    # The page shows from Retry's build while the stalled one still waits.
    expect(_chat_card(page)).to_be_visible(timeout=10000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    assert len(builds) == 2
    assert not release.is_set()
    assert urlparse(page.url).path == "/chats"

    release.set()
    page.wait_for_timeout(500)
    expect(_chat_card(page)).to_be_visible()
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    assert len(builds) == 2


def _chat_card(page):
    return page.locator(".flowdash-chat-card .title").get_by_text(
        "Which manufacturers built the most?"
    )


def _open_chat(page):
    _chats_rail_item(page).click()
    expect(_chat_card(page)).to_be_visible(timeout=10000)
    _chat_card(page).click()
    wait_until(lambda: urlparse(page.url).path.startswith("/asset/"), page, timeout=10000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)


def _show_browse(page):
    expect(_browse_card(page)).to_be_visible(timeout=10000)


def _open_drawer(page):
    page.set_viewport_size({"width": 500, "height": 800})
    page.get_by_role("button", name="Open drawer").click()
    expect(page.locator(".flowdash-nav-list").get_by_text("Chats", exact=True)).to_be_visible()


def _activate_page_card(page):
    page.locator(".flowdash-page-card").get_by_text("About the data").click()


def _activate_page_card_by_key(page):
    page.locator(".flowdash-page-card").get_by_role("button").focus()
    page.keyboard.press("Enter")


def _activate_asset_card_by_space(page):
    page.get_by_role("button", name="Open Fleet overview").focus()
    page.keyboard.press(" ")


def _activate_section_of_open_chat(page):
    _chats_rail_item(page).click()


def _activate_rail_menu_item(page):
    page.locator(".pmui-rail-item").get_by_text("Pages", exact=True).click()
    page.get_by_role("menuitem", name="About the data").click()


def _activate_drawer_row(page):
    page.locator(".flowdash-nav-list").get_by_text("Chats", exact=True).click()


DESTINATIONS = {
    "page card": (_show_browse, _activate_page_card),
    "page card, Enter": (_show_browse, _activate_page_card_by_key),
    "asset card, Space": (_show_browse, _activate_asset_card_by_space),
    "rail section of the asset shown": (_open_chat, _activate_section_of_open_chat),
    "rail menu item": (None, _activate_rail_menu_item),
    "drawer row": (_open_drawer, _activate_drawer_row),
}


@pytest.mark.parametrize("destination", DESTINATIONS)
def test_every_kind_of_destination_starts_loading_without_the_server(page, store, destination):
    socket = HeldSocket(page)
    _serve(page, store)
    prepare, activate = DESTINATIONS[destination]
    if prepare is not None:
        prepare(page)
    path = urlparse(page.url).path

    socket.hold("server")
    activate(page)
    progress = page.locator(".fd-nav-progress")
    expect(progress).to_have_class(re.compile(r"\bactive\b"), timeout=1000)

    socket.release()
    wait_until(lambda: urlparse(page.url).path != path, page)
    expect(progress).to_be_hidden(timeout=10000)


@pytest.fixture
def requests_held_on_the_server(monkeypatch):
    """Drop the browser's ``requests`` changes on the server, as a held patch would."""
    process = NavigationProgress._process_property_change

    def without_requests(self, props):
        return {k: v for k, v in process(self, props).items() if k != "requests"}

    monkeypatch.setattr(NavigationProgress, "_process_property_change", without_requests)


def test_a_navigation_ends_when_its_start_never_reaches_the_server_as_a_property(
    page, store, requests_held_on_the_server
):
    _serve(page, store)
    _show_browse(page)
    path = urlparse(page.url).path

    _activate_page_card(page)

    wait_until(lambda: urlparse(page.url).path != path, page)
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)


OPENERS = {
    "rail menu": (
        None,
        lambda page: page.locator(".pmui-rail-item").get_by_text("Pages", exact=True).click(),
    ),
    "drawer group": (
        _open_drawer,
        lambda page: page.locator(".flowdash-nav-list").get_by_text("Pages", exact=True).click(),
    ),
    "card menu": (
        _show_browse,
        lambda page: page.get_by_role("button", name="More actions for Fleet overview").click(),
    ),
}


@pytest.mark.parametrize("opener", OPENERS)
def test_opening_a_menu_does_not_start_loading(page, store, opener):
    socket = HeldSocket(page)
    _serve(page, store)
    prepare, activate = OPENERS[opener]
    if prepare is not None:
        prepare(page)

    socket.hold("server")
    activate(page)
    page.wait_for_timeout(300)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    socket.release()


def _selected_rail_item(page):
    return _chats_rail_item(page)


def _selected_drawer_row(page):
    _open_drawer(page)
    return page.locator(".flowdash-nav-list").get_by_text("Chats", exact=True)


@pytest.mark.parametrize("destination", [_selected_rail_item, _selected_drawer_row])
def test_clicking_the_page_already_shown_does_not_start_loading(page, store, destination):
    socket = HeldSocket(page)
    _serve(page, store)
    _chats_rail_item(page).click()
    wait_until(lambda: urlparse(page.url).path == "/chats", page)
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)

    target = destination(page)
    expect(target).to_be_visible()
    socket.hold("server")
    target.click()
    page.wait_for_timeout(400)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    expect(page.locator(".main-content")).to_be_visible()


@pytest.mark.parametrize("rail", ["expanded", "collapsed"])
def test_the_progress_bar_is_flush_with_the_top_bar_and_the_main_view(page, store, rail):
    socket = HeldSocket(page)
    _serve(page, store)
    expect(_browse_card(page)).to_be_visible()
    if rail == "collapsed":
        page.get_by_role("button", name="Collapse navigation").click()
        wait_until(lambda: page.locator(".main-scroll").bounding_box()["x"] == 0, page)
    socket.hold("server")
    _browse_card(page).click()
    bar = page.locator(".fd-nav-bar")
    expect(bar).to_be_visible()

    bar_box = bar.bounding_box()
    header = page.locator(".MuiAppBar-root").bounding_box()
    main = page.locator(".main-scroll").bounding_box()
    assert bar_box["y"] == pytest.approx(header["y"] + header["height"], abs=0.5)
    assert bar_box["x"] == pytest.approx(main["x"], abs=0.5)
    assert bar_box["x"] + bar_box["width"] == pytest.approx(main["x"] + main["width"], abs=0.5)
    socket.release()
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=10000)


TABLES = ("turbines", "sites")


def _data_view(ctx, path):
    """A section with its own navigation beside its pages, as Lumen's Data section has."""
    table = path.strip("/") or TABLES[0]
    tables = pn.ui.MenuList(
        items=[{"label": name} for name in TABLES],
        active=(TABLES.index(table),),
        sizing_mode="stretch_width",
        margin=0,
    )
    tables.on_click(lambda item: ctx.navigate(f"/data/{item['label']}"))
    nav = pn.Column(
        tables,
        width=240,
        margin=0,
        sizing_mode="stretch_height",
        css_classes=["data-nav", SECTION_NAV_CLASS],
    )
    content = pn.pane.Markdown(f"# {table}", css_classes=["data-title"])
    return pn.Row(nav, content, sizing_mode="stretch_both", margin=0)


@pytest.fixture
def slow_pages(monkeypatch):
    """Hold the server for a while before it builds the page navigated to."""

    def hold():
        load_page_layout = FlowDashApp._load_page_layout

        async def slow_load_page_layout(self):
            await asyncio.sleep(HOLD)
            return await load_page_layout(self)

        monkeypatch.setattr(FlowDashApp, "_load_page_layout", slow_load_page_layout)

    return hold


def _serve_sections(page, tmp_path, suffix):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    data = SidebarSection(id="data", label="Data", icon="storage", route="data", view=_data_view)

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            notifications=False,
            include_builtin_components=False,
            sections=[data],
        )

    routes = {
        "/": factory,
        "/admin": factory,
        "/admin/[^/]+": factory,
        "/data": factory,
        "/data/[^/]+": factory,
    }
    page.set_viewport_size({"width": 1280, "height": 800})
    serve_component(page, routes, suffix=suffix)
    page.locator(".fd-nav-progress").wait_for(state="attached")


# Samples, on every frame from now on, whether the loading state shows and
# whether the section's navigation and the page beside it are on screen.
_SAMPLE_FRAMES = f"""([nav, content]) => {{
    const find = {_FIND};
    const shown = (el) => {{
        if (el === null || !el.isConnected || el.getBoundingClientRect().width === 0) return false;
        if (getComputedStyle(el).visibility !== "visible") return false;
        for (let node = el; node; node = node.parentElement ?? node.getRootNode().host) {{
            if (getComputedStyle(node).opacity === "0") return false;
        }}
        return true;
    }};
    const progress = find(".fd-nav-progress");
    window.__frames = [];
    const sample = () => {{
        window.__frames.push({{
            loading: progress.classList.contains("active"),
            nav: shown(find(nav)),
            content: shown(find(content)),
        }});
        requestAnimationFrame(sample);
    }};
    sample();
}}"""


def _frames(page):
    return page.evaluate("window.__frames")


_SECTIONS = {
    "admin": {
        "start": "/admin/general",
        "nav": ".flowdash-admin-nav",
        "content": ".flowdash-admin-content",
        "rail": "Admin",
        "next": lambda page: (
            page.locator(".flowdash-admin-nav").get_by_role("button", name="Theme").click()
        ),
        "arrived": lambda page: expect(
            page.locator(".flowdash-admin-content h5").first
        ).to_have_text("Theme", timeout=HOLD * 5000),
    },
    "data": {
        "start": "/data/turbines",
        "nav": ".data-nav",
        "content": ".data-title",
        "rail": "Data",
        "next": lambda page: page.locator(".data-nav").get_by_text("sites", exact=True).click(),
        "arrived": lambda page: expect(
            page.locator(".data-title").get_by_role("heading", name="sites")
        ).to_be_visible(timeout=HOLD * 5000),
    },
}


@pytest.mark.parametrize("section", list(_SECTIONS))
def test_a_sections_navigation_stays_in_view_while_another_of_its_pages_loads(
    page, tmp_path, slow_pages, section
):
    spec = _SECTIONS[section]
    _serve_sections(page, tmp_path, spec["start"])
    expect(page.locator(spec["nav"])).to_be_visible()
    slow_pages()

    page.evaluate(_SAMPLE_FRAMES, [spec["nav"], spec["content"]])
    spec["next"](page)
    bar = page.locator(".fd-nav-bar")
    expect(bar).to_be_visible()
    # The loading state takes the place of the page beside the navigation.
    nav = page.locator(spec["nav"]).bounding_box()
    main = page.locator(".main-scroll").bounding_box()
    bar_box = bar.bounding_box()
    assert bar_box["x"] == pytest.approx(nav["x"] + nav["width"], abs=0.5)
    assert bar_box["x"] + bar_box["width"] == pytest.approx(main["x"] + main["width"], abs=0.5)
    spec["arrived"](page)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()

    frames = _frames(page)
    loading = [frame for frame in frames if frame["loading"]]
    assert loading
    assert not any(frame["content"] for frame in loading)
    assert all(frame["nav"] for frame in frames)


def test_a_replacement_section_stays_covered_until_loading_ends(page, tmp_path, monkeypatch):
    """The new row can reach the browser before the end of loading."""
    _serve_sections(page, tmp_path, "/data/turbines")
    end = FlowDashApp._end_navigation
    pending = []

    def hold(app, request):
        pending.append((pn.state.curdoc, app, request))

    monkeypatch.setattr(FlowDashApp, "_end_navigation", hold)
    _SECTIONS["data"]["next"](page)
    title = page.locator(".data-title", has_text="sites")
    title.wait_for(state="attached")
    bar = page.locator(".fd-nav-bar")
    expect(bar).to_be_visible()
    nav = page.locator(".data-nav")
    expect(nav).to_be_visible()
    # The Markdown pane sets visibility on its own children. Opacity covers them too.
    expect(title).to_have_css("opacity", "0")
    wait_until(lambda: bool(pending), page)
    # The bar must follow the replacement navigation even without a window resize.
    nav.evaluate("el => el.style.minWidth = '320px'")
    expect(nav).to_have_css("width", "320px")
    right = nav.evaluate("el => el.getBoundingClientRect().right")
    wait_until(lambda: bar.bounding_box()["x"] == pytest.approx(right, abs=0.5), page)
    doc, app, request = pending.pop()
    doc.add_next_tick_callback(lambda: end(app, request))
    expect(title).to_have_css("opacity", "1")


@pytest.mark.parametrize("section", list(_SECTIONS))
def test_a_sections_navigation_shows_once_and_stays_when_entering_it(
    page, tmp_path, slow_pages, section
):
    spec = _SECTIONS[section]
    _serve_sections(page, tmp_path, "/")
    expect(page.locator(".pmui-rail-item").get_by_text(spec["rail"], exact=True)).to_be_visible()
    slow_pages()

    page.evaluate(_SAMPLE_FRAMES, [spec["nav"], spec["content"]])
    page.locator(".pmui-rail-item").get_by_text(spec["rail"], exact=True).click()
    expect(page.locator(".fd-nav-bar")).to_be_visible()
    expect(page.locator(spec["nav"])).to_be_visible(timeout=HOLD * 5000)
    expect(page.locator(".fd-nav-progress")).to_be_hidden()
    page.wait_for_timeout(500)

    navs = [frame["nav"] for frame in _frames(page)]
    assert navs[-1]
    first = navs.index(True)
    assert all(navs[first:])


@pytest.mark.parametrize("section", list(_SECTIONS))
def test_a_sections_navigation_hides_with_its_page_when_leaving_it(
    page, tmp_path, slow_pages, section
):
    spec = _SECTIONS[section]
    _serve_sections(page, tmp_path, spec["start"])
    expect(page.locator(spec["nav"])).to_be_visible()
    slow_pages()

    page.locator(".pmui-rail-item").get_by_text("Home", exact=True).click()
    expect(page.locator(".fd-nav-bar")).to_be_visible()
    expect(page.locator(spec["nav"])).to_be_hidden()
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=HOLD * 5000)


@pytest.mark.parametrize("section", list(_SECTIONS))
def test_a_click_leaving_the_section_overrides_a_pending_move_within_it(
    page, tmp_path, slow_pages, section, monkeypatch
):
    spec = _SECTIONS[section]
    _serve_sections(page, tmp_path, spec["start"])
    expect(page.locator(spec["nav"])).to_be_visible()
    slow_pages()

    spec["next"](page)
    expect(page.locator(".fd-nav-bar")).to_be_visible()
    expect(page.locator(spec["nav"])).to_be_visible()

    # A busy server: it blocks before it names where the click goes.
    navigate_to = FlowDashApp._navigate_to

    def busy_navigate_to(self, path, *args, **kwargs):
        if path == "/":
            time.sleep(1.5)
        return navigate_to(self, path, *args, **kwargs)

    monkeypatch.setattr(FlowDashApp, "_navigate_to", busy_navigate_to)
    page.evaluate(
        f"""() => {{
            const find = {_FIND};
            const host = find(".fd-nav-progress").getRootNode().host;
            window.__kept = [];
            document.addEventListener("click", () => {{
                const start = performance.now();
                const sample = () => {{
                    window.__kept.push({{
                        at: performance.now() - start,
                        kept: host.hasAttribute("data-fd-keep-section-nav"),
                    }});
                    if (performance.now() - start < 1000) requestAnimationFrame(sample);
                }};
                requestAnimationFrame(sample);
            }}, {{once: true}});
        }}"""
    )
    page.locator(".pmui-rail-item").get_by_text("Home", exact=True).click()
    page.wait_for_timeout(1200)
    # From the frame after the click is seen, which is when the browser knows it.
    samples = [sample for sample in page.evaluate("window.__kept") if sample["at"] > 100]
    assert len(samples) > 5
    assert not any(sample["kept"] for sample in samples)
    expect(page.locator(spec["nav"])).to_be_hidden()
    expect(page.locator(".fd-nav-progress")).to_be_hidden(timeout=HOLD * 10000)
