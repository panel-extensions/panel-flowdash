"""Tests for Home with ``home="explore"``: the Ask landing, its hooks, chats it starts and Browse."""

import asyncio
import inspect
import re
import threading
from types import SimpleNamespace

import panel as pn
import pytest
from bokeh.document import Document

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import DataAction, DataChip, MemoryAssetStore, Suggestion
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.ai import UsageLedger
from panel_flowdash.app import (
    ASSET_ROUTE_PREFIX,
    LAUNCHER_ROUTE,
    LAUNCHER_ROUTES,
    FlowDashApp,
)
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND
from panel_flowdash.home import (
    SCOPE_SETTING,
    chat_scope,
    chat_title,
    read_chips,
    read_questions,
    scope_instructions,
    set_chat_scope,
)
from panel_flowdash.ui.chats import CHATS_SECTION_ID
from panel_flowdash.ui.home import (
    HOME_ASK,
    HOME_BROWSE,
    HOME_BROWSE_URL,
    SUGGEST_THREADS,
    AskLanding,
    HomePage,
    home_view,
    home_view_search,
)
from panel_flowdash.ui.launcher import Launcher
from panel_flowdash.ui.reports import REPORTS_SECTION_ID
from panel_flowdash.ui.source_chip import SourceChip, source_label
from tests.test_agent_tools import _app
from tests.test_navigation import FakeLocation

CHIPS = [
    DataChip("duckdb:turbines", "turbines", "Wind"),
    {"id": "duckdb:sites", "label": "sites", "group": "Wind"},
    {"id": "csv:prices", "label": "prices"},
]


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture(autouse=True)
def ledger(monkeypatch):
    """A ledger of each test's own, so a preference set in one test is not another's."""
    ledger = UsageLedger()
    monkeypatch.setattr(FlowDashApp, "_usage_ledger", lambda self: ledger)
    return ledger


@pytest.fixture
def location():
    previous = pn.state._location
    pn.state._location = FakeLocation()
    try:
        yield pn.state._location
    finally:
        pn.state._location = previous


@pytest.fixture
def store():
    return MemoryAssetStore()


def _model(prompts: list | None = None) -> FunctionModel:
    async def stream(messages, info):
        if prompts is not None:
            prompts.append(info.instructions or "")
        yield "ok"

    return FunctionModel(stream_function=stream, model_name="answering")


def _answering(prompts: list | None = None):
    """An Explore agent answering "ok", noting the instructions of each request in *prompts*."""
    return create_explore_agent(_model(prompts))


def _home_app(store, monkeypatch, **params):
    params.setdefault("home", "explore")
    params.setdefault("agent", Agent(_model(), deps_type=FlowDashDeps))
    params.setdefault("explore_agent", _answering())
    return _app(store, monkeypatch, **params)


def _served_doc():
    """A document that looks served: next tick callbacks run on the running loop."""
    doc = Document()
    doc._session_context = lambda: SimpleNamespace(
        id="session", session=None, request=SimpleNamespace(arguments={}, cookies={}, headers={})
    )
    loop = asyncio.get_running_loop()
    tasks = set()

    def add_next_tick_callback(callback):
        def run():
            result = callback()
            if inspect.isawaitable(result):
                task = asyncio.ensure_future(result)
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        loop.call_soon_threadsafe(run)

    doc.add_next_tick_callback = add_next_tick_callback
    return doc


def _chip_labels(landing):
    return [getattr(o, "label", None) or o.objects[0].label for o in landing._chip_row.objects]


def _texts(landing):
    return [suggestion.text for suggestion in landing.suggestions]


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


class TestChips:
    def test_chips_are_read_from_chips_and_mappings_and_bad_ones_are_skipped(self, caplog):
        chips = read_chips([*CHIPS, {"id": ""}, "turbines", CHIPS[0]])
        assert [c.id for c in chips] == ["duckdb:turbines", "duckdb:sites", "csv:prices"]
        assert chips[1] == DataChip("duckdb:sites", "sites", "Wind")
        assert chips[2].group is None
        assert "not valid" in caplog.text

    def test_a_hook_returning_no_list_offers_no_chips(self, caplog):
        assert read_chips(None) == []
        assert read_chips("turbines") == []
        assert "not a list of chips" in caplog.text

    def test_questions_are_trimmed_deduplicated_and_limited(self):
        found = read_questions([" A ", "A", "", 3, "B", "C", "D", "E"])
        assert [q.text for q in found] == ["A", "B", "C", "D"]
        assert read_questions("A") == []

    def test_a_question_may_name_the_columns_it_uses(self):
        found = read_questions(
            [
                "Plain?",
                {"text": "Most built?", "columns": ["t_manu"], "icon": "bar_chart"},
                {"text": " Over time? ", "columns": ["p_year", "", 3, "t_cap"]},
                {"text": "One column?", "columns": "t_state"},
                Suggestion("Made?", ("t_rd",)),
                {"columns": ["no text"]},
                {"text": "Plain?", "columns": ["dupe"]},
            ]
        )
        assert found == [
            Suggestion("Plain?"),
            Suggestion("Most built?", ("t_manu",), "bar_chart"),
            Suggestion("Over time?", ("p_year", "t_cap")),
            Suggestion("One column?", ("t_state",)),
        ]

    def test_a_suggestion_takes_one_column_as_a_string(self):
        assert Suggestion("Most built?", "t_manu").columns == ("t_manu",)

    def test_a_chip_may_carry_a_detail(self):
        (chip,) = read_chips([{"id": "a", "label": "turbines", "detail": "2 tables"}])
        assert chip.detail == "2 tables"
        assert chip.to_dict() == {"id": "a", "label": "turbines", "detail": "2 tables"}
        assert DataChip.coerce({"id": "b", "detail": " "}).detail is None

    def test_a_chip_may_carry_a_description(self):
        (chip,) = read_chips([{"id": "a", "label": "cells", "description": "One row per cell"}])
        assert chip.description == "One row per cell"
        assert chip.to_dict()["description"] == "One row per cell"
        assert DataChip.coerce({"id": "b", "description": " "}).description is None

    def test_a_data_action_needs_a_label_and_an_action(self):
        assert DataAction("Add a file", "/upload").icon == "add"
        with pytest.raises(ValueError):
            DataAction("", "/upload")
        with pytest.raises(TypeError):
            DataAction("Add", 3)


class TestScope:
    def test_a_chat_keeps_its_scope_in_its_settings(self, store):
        chat = store.create_asset("alice", "Q", kind=CHAT_KIND)
        set_chat_scope(chat, [CHIPS[0], DataChip("csv:prices", "prices")])
        store.save_asset(chat)
        stored = store._load_any(chat.asset_id)
        assert stored.settings[SCOPE_SETTING] == [
            {"id": "duckdb:turbines", "label": "turbines", "group": "Wind"},
            {"id": "csv:prices", "label": "prices"},
        ]
        assert chat_scope(stored) == [CHIPS[0], DataChip("csv:prices", "prices")]
        set_chat_scope(stored, [])
        assert SCOPE_SETTING not in stored.settings
        assert chat_scope(stored) == []

    def test_mixed_chip_kinds_and_legacy_scope_round_trip(self, store):
        chat = store.create_asset("alice", "Q", kind=CHAT_KIND)
        chips = [
            DataChip("table", "Sales"),
            DataChip("file", "Report", kind="file", icon="description"),
            DataChip("quote", "Summary", kind="excerpt", icon="format_quote"),
        ]
        set_chat_scope(chat, chips)
        assert chat.settings[SCOPE_SETTING][0] == {"id": "table", "label": "Sales"}
        store.save_asset(chat)
        assert chat_scope(store._load_any(chat.asset_id)) == chips
        assert DataChip.coerce({"id": "a", "kind": 3, "icon": " "}) == DataChip("a", "a")

    def test_a_dashboard_or_nothing_has_no_scope(self, store):
        assert chat_scope(None) == []
        assert chat_scope(store.create_asset("alice", "Fleet")) == []

    def test_the_instructions_name_the_scope_only_when_there_is_one(self):
        assert scope_instructions([]) == ""
        text = scope_instructions([CHIPS[0]])
        assert "'turbines' (id 'duckdb:turbines', in 'Wind')" in text

    def test_a_chat_is_titled_from_its_question(self):
        assert chat_title("  How many\nturbines?  ") == "How many turbines?"
        long = "word " * 40
        title = chat_title(long)
        assert len(title) <= 80 and title.endswith("…") and not title.endswith(" …")
        assert chat_title("   ") == "Untitled chat"


class TestOption:
    def test_launcher_is_the_default_and_leaves_chats_off(self, store, monkeypatch):
        app = _app(store, monkeypatch)
        assert app.home == "launcher" and not app.chats
        assert app._launcher_path() == HOME_BROWSE_URL

    def test_explore_turns_chats_on_and_keeps_browse_on_home(self, store, monkeypatch):
        app = _home_app(store, monkeypatch)
        assert app.chats
        assert [s.id for s in app.sections][:3] == [
            "dashboards",
            CHATS_SECTION_ID,
            REPORTS_SECTION_ID,
        ]
        assert app._launcher_path() == HOME_BROWSE_URL

    def test_explore_routes_serve_chats_dashboards_and_browse(self):
        routes = FlowDashApp.build_routes(registry={}, store=MemoryAssetStore(), home="explore")
        app = routes["/"]()
        assert all(app._is_route(path) for path in ("/", "/browse", "/dashboards", "/chats"))

    def test_the_rail_has_dashboards_instead_of_browse(self, store, monkeypatch):
        app = _app(store, monkeypatch)
        assert [s.id for s in app.sections] == ["dashboards", REPORTS_SECTION_ID]
        items = {item["key"]: item for item in app._shell.rail_items()}
        assert items["dashboards"]["label"] == "Dashboards"
        assert items["dashboards"]["path"] == "/dashboards"
        assert all(item["label"] != "Browse" for item in app._shell.rail_items())


class TestRoutes:
    def test_browse_and_dashboards_are_served(self):
        assert LAUNCHER_ROUTE == "/browse"
        assert LAUNCHER_ROUTES == ("/browse",)
        app = FlowDashApp.build_routes(registry={}, store=MemoryAssetStore())["/"]()
        assert app._is_route("/browse")
        assert app._is_route("/dashboards")

    @pytest.mark.parametrize(
        ("route", "pattern"),
        [
            ("browse", "clashes with the launcher"),
            ("browse/x", "clashes with the launcher"),
            ("dashboards", "overlaps with section"),
        ],
    )
    def test_a_section_route_may_not_take_browse_or_dashboards(self, route, pattern):
        from panel_flowdash.sidebar import SidebarSection

        section = SidebarSection(
            id="mine", label="Mine", icon="x", route=route, view=lambda c, p: "x"
        )
        with pytest.raises(ValueError, match=pattern):
            FlowDashApp.build_routes(registry={}, store=MemoryAssetStore(), sections=[section])

    async def test_browse_redirects_to_home_browse(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch)
        location.pathname = "/browse"
        await app._load_page_layout()
        assert location.pathname == "/" and location.search == "?view=browse"
        assert app._home_page is not None and app._home_page.choice == HOME_BROWSE
        assert app._launcher is not None and app._on_launcher()

    async def test_dashboards_route_opens_the_dashboards_asset_page(
        self, store, monkeypatch, location
    ):
        store.create_asset("alice", "Fleet")
        store.create_asset("alice", "Board deck", kind=REPORT_KIND)
        location.pathname = "/dashboards"
        app = _home_app(store, monkeypatch)
        await app._load_page_layout()
        assert location.pathname == "/dashboards" and location.search == ""
        page = app._dashboards_launcher
        assert isinstance(page, Launcher)
        assert page.kind == "dashboard" and page.fixed_kind
        assert page._browser.title == "Dashboards"
        assert page._browser.show_kinds is False
        assert [m.title for m in page.assets] == ["Fleet"]
        assert [c.label for c in app._shell.crumbs()] == ["Dashboards"]

    async def test_plain_home_shows_the_launcher(self, store, monkeypatch, location):
        app = _app(store, monkeypatch)
        assert app._home_content("/") is app._build_launcher()

    async def test_explore_home_shows_ask_and_browse_stays_at_its_route(
        self, store, monkeypatch, location
    ):
        app = _home_app(store, monkeypatch)
        home = app._home_content("/")
        assert isinstance(home, HomePage)
        assert app._home_content("/") is home
        assert isinstance(app._home_content("/browse"), Launcher)


class TestHome:
    async def test_home_opens_on_ask_under_the_switch(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch)
        home = HomePage(app)
        assert home.asking and isinstance(home.ask, AskLanding)
        assert home.choice == HOME_ASK and home.switch.value == HOME_ASK
        assert home.switch.visible
        assert home._layout.objects == [home.switch, home._body]
        assert home._body.objects == [home.ask.__panel__()]
        assert app._launcher is None

    async def test_the_switch_shows_browse_and_names_it_in_the_url(
        self, store, monkeypatch, location
    ):
        app = _home_app(store, monkeypatch)
        location.search = "?utm=1"
        home = HomePage(app)
        home.switch.value = HOME_BROWSE
        assert home.choice == HOME_BROWSE
        assert home._body.objects == [app._launcher.__panel__()]
        assert app._launcher.kind == "all" and not app._launcher.fixed_kind
        assert location.search == "?utm=1&view=browse"
        # Ask is the default, so it leaves the parameter out.
        home.switch.value = HOME_ASK
        assert home._body.objects == [home.ask.__panel__()]
        assert location.search == "?utm=1"

    async def test_a_url_naming_browse_opens_home_on_browse(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch)
        location.pathname, location.search = "/", "?view=browse"
        await app._load_page_layout()
        home = app._home_page
        assert home.choice == HOME_BROWSE and home.switch.value == HOME_BROWSE
        assert home._body.objects == [app._launcher.__panel__()]
        assert home.ask is None
        # The rail keeps Home, and the breadcrumb stays at the root: the switch is no segment.
        assert app._shell.rail.active == app._shell._rail_index("home")
        assert app._shell.segments() == []

    async def test_showing_home_again_follows_the_url(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch)
        home = HomePage(app)
        location.search = "?view=browse"
        home.refresh()
        assert home.choice == HOME_BROWSE
        assert home._body.objects == [app._launcher.__panel__()]
        location.search = ""
        home.refresh()
        assert home.choice == HOME_ASK
        assert home._body.objects == [home.ask.__panel__()]

    @pytest.mark.parametrize(
        ("search", "view"),
        [
            ("", HOME_ASK),
            ("?view=browse", HOME_BROWSE),
            ("?view=ask", HOME_ASK),
            ("?a=1&view=browse", HOME_BROWSE),
        ],
    )
    def test_home_view_reads_the_query(self, search, view):
        assert home_view(search) == view

    def test_home_view_search_keeps_the_other_parameters(self):
        assert home_view_search("?kiosk=1", HOME_BROWSE) == "?kiosk=1&view=browse"
        assert home_view_search("?view=browse&kiosk=1", HOME_ASK) == "?kiosk=1"
        assert home_view_search("", HOME_ASK) == ""

    async def test_an_earlier_browse_preference_is_ignored(
        self, store, monkeypatch, location, ledger
    ):
        ledger.set_preference("alice", "home", "browse")
        home = HomePage(_home_app(store, monkeypatch))
        assert home.asking and isinstance(home.ask, AskLanding)

    async def test_the_rail_lists_home_dashboards_chats_and_reports(
        self, store, monkeypatch, location
    ):
        app = _home_app(store, monkeypatch)
        app._shell.refresh()
        items = {item["key"]: item for item in app._shell.rail_items()}
        assert list(items)[:4] == ["home", "dashboards", CHATS_SECTION_ID, REPORTS_SECTION_ID]
        assert items["home"]["path"] == "/"
        assert items["dashboards"]["path"] == "/dashboards"
        assert items[CHATS_SECTION_ID]["path"] == "/chats"
        assert items[REPORTS_SECTION_ID]["path"] == "/reports"

    def test_a_visit_keeps_the_preferences(self, tmp_path):
        ledger = UsageLedger(tmp_path / "usage.json")
        ledger.set_preference("alice", "rail", False)
        ledger.see("alice", ["staff"])
        assert ledger.preference("alice", "rail") is False
        assert ledger.people()["alice"]["groups"] == ["staff"]
        assert ledger.preference("bob", "rail", True) is True


class TestLanding:
    async def test_no_hooks_show_no_chips_and_no_suggestions(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch))
        assert landing.chips == [] and not landing._chip_row.visible
        assert _texts(landing) == [] and not landing._suggestion_list.visible
        assert not landing.composer.disabled

    async def test_chips_from_the_hook_are_shown_grouped(self, store, monkeypatch, location):
        seen = []

        def chips(identity):
            seen.append(identity.user)
            return CHIPS

        app = _home_app(
            store, monkeypatch, data_chips=chips, add_data=DataAction("Add a file", "/upload")
        )
        landing = AskLanding(app)
        assert seen == ["alice"]
        assert [c.label for c in landing.chips] == ["turbines", "sites", "prices"]
        assert _chip_labels(landing) == ["Wind · 2 tables", "prices", "Add a file"]
        app.data_chips = lambda _i: [
            CHIPS[0],
            CHIPS[2],
            DataChip("x:y", "farms", "Wind"),
            DataChip("x:z", "z", "Solo", description="Only one"),
        ]
        landing.load_chips()
        assert _chip_labels(landing) == ["Wind · 2 tables", "prices", "z", "Add a file"]
        assert landing._chip_widgets["x:z"].description == "Solo · Only one"
        assert [c.id for c in landing.sources["Wind"].chips] == ["duckdb:turbines", "x:y"]

    async def test_picking_chips_asks_for_suggestions_again(self, store, monkeypatch, location):
        asked = []

        def suggest(chips):
            asked.append([c.id for c in chips])
            return [f"About {', '.join(c.label for c in chips) or 'everything'}?"]

        app = _home_app(store, monkeypatch, data_chips=lambda _i: CHIPS, suggest_questions=suggest)
        landing = AskLanding(app)
        assert _texts(landing) == ["About everything?"]
        landing.toggle("csv:prices")
        assert _texts(landing) == ["About prices?"]
        assert landing._chip_widgets["csv:prices"].variant == "filled"
        assert landing.sources["Wind"].chip.variant == "outlined"
        landing.toggle("duckdb:turbines")
        assert _texts(landing) == ["About turbines, prices?"]
        landing.toggle("csv:prices")
        landing.toggle("duckdb:turbines")
        assert asked == [
            [],
            ["csv:prices"],
            ["duckdb:turbines", "csv:prices"],
            ["duckdb:turbines"],
            [],
        ]
        # Everything is in scope again, so every chip is tonal and none has a check.
        assert landing._chip_widgets["csv:prices"].variant == "filled"
        assert landing._chip_widgets["csv:prices"].icon == "table_chart"

    async def test_an_async_suggestion_hook_is_awaited(self, store, monkeypatch, location):
        async def suggest(chips):
            await asyncio.sleep(0)
            return ["What changed?"]

        landing = AskLanding(_home_app(store, monkeypatch, suggest_questions=suggest))
        await _settle()
        assert _texts(landing) == ["What changed?"]
        assert [i["label"] for i in landing._suggestion_list.items] == ["What changed?"]

    async def test_a_superseded_call_is_dropped(self, store, monkeypatch, location):
        released: dict[tuple, asyncio.Event] = {}
        cancelled = []

        async def suggest(chips):
            key = tuple(c.id for c in chips)
            released[key] = asyncio.Event()
            try:
                await released[key].wait()
            except asyncio.CancelledError:
                cancelled.append(key)
                raise
            return [f"About {', '.join(key) or 'everything'}?"]

        app = _home_app(store, monkeypatch, data_chips=lambda _i: CHIPS, suggest_questions=suggest)
        landing = AskLanding(app)
        await _settle()
        assert landing._suggesting_note.visible
        landing.pick(["duckdb:sites"])
        await _settle()
        assert cancelled == [()]
        released[()].set()
        released[("duckdb:sites",)].set()
        await _settle()
        assert _texts(landing) == ["About duckdb:sites?"]
        assert not landing._suggesting_note.visible

    async def test_an_answer_arriving_after_a_newer_call_is_dropped(
        self, store, monkeypatch, location
    ):
        futures: list[asyncio.Future] = []

        async def suggest(chips):
            futures.append(asyncio.get_running_loop().create_future())
            return await asyncio.shield(futures[-1])

        app = _home_app(store, monkeypatch, data_chips=lambda _i: CHIPS, suggest_questions=suggest)
        landing = AskLanding(app)
        await _settle()
        landing.pick(["csv:prices"])
        await _settle()
        first, newest = futures[-2:]
        newest.set_result(["About prices?"])
        await _settle()
        first.set_result(["About everything?"])
        await _settle()
        assert _texts(landing) == ["About prices?"]
        assert landing._suggestion_list.styles == {"opacity": "1"}

    async def test_a_served_landing_runs_a_plain_hook_on_its_own_threads(
        self, store, monkeypatch, location
    ):
        release = threading.Event()
        threads = []

        def suggest(chips):
            if chips:
                threads.append(threading.current_thread().name)
                release.wait(5)
            return [f"About {chip.label}?" for chip in chips] or ["About everything?"]

        app = _home_app(store, monkeypatch, data_chips=lambda _i: CHIPS, suggest_questions=suggest)
        landing = AskLanding(app)
        landing._doc = _served_doc()
        landing._suggest()
        await _settle()
        assert _texts(landing) == ["About everything?"]
        try:
            for _ in range(SUGGEST_THREADS):
                landing.pick(["duckdb:sites"])
                await _settle()
                landing.pick(c.id for c in landing.chips)
                await _settle()
            landing.pick(["duckdb:sites"])
            await _settle()
            assert landing._suggestion_list.styles == {"opacity": "0.6"}
            # Hung hooks hold only the landing's own threads, not the loop's executor.
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
        finally:
            release.set()
        await _settle()
        assert _texts(landing) == ["About sites?"]
        assert landing._suggestion_list.styles == {"opacity": "1"}
        assert len(threads) == SUGGEST_THREADS + 1
        assert all(name.startswith("flowdash-suggest") for name in threads)

    async def test_a_failing_call_keeps_the_last_suggestions(
        self, store, monkeypatch, location, caplog
    ):
        async def suggest(chips):
            await asyncio.sleep(0)
            if chips:
                raise RuntimeError("warehouse down")
            return ["What data is there?"]

        app = _home_app(store, monkeypatch, data_chips=lambda _i: CHIPS, suggest_questions=suggest)
        landing = AskLanding(app)
        await _settle()
        assert _texts(landing) == ["What data is there?"]
        landing.pick(["duckdb:sites"])
        assert landing._suggestion_list.styles == {"opacity": "0.6"}
        await _settle()
        assert _texts(landing) == ["What data is there?"]
        assert landing._suggestion_list.styles == {"opacity": "1"}
        assert "The suggested questions hook failed" in caplog.text
        assert "warehouse down" in caplog.text

    async def test_a_failing_hook_offers_nothing(self, store, monkeypatch, location):
        def broken(*_args):
            raise RuntimeError("boom")

        landing = AskLanding(
            _home_app(store, monkeypatch, data_chips=broken, suggest_questions=broken)
        )
        assert landing.chips == [] and _texts(landing) == []

    async def test_recent_chats_are_the_persons_newest_five(self, store, monkeypatch, location):
        for i in range(6):
            store.create_asset("alice", f"Chat {i}", kind=CHAT_KIND)
        store.create_asset("alice", "Fleet")
        store.create_asset("bob", "Theirs", kind=CHAT_KIND)
        landing = AskLanding(_home_app(store, monkeypatch))
        labels = [item["label"] for item in landing._recent.items]
        assert len(labels) == 5
        assert "Fleet" not in labels and "Theirs" not in labels

    async def test_chips_and_the_picker_sit_in_the_composer(self, store, monkeypatch, location):
        chips = [
            {"id": "t", "label": "turbines", "detail": "2 tables"},
            {"id": "w", "label": "windfarm", "detail": "1 table"},
        ]
        app = _home_app(store, monkeypatch, data_chips=lambda _i: chips)
        landing = AskLanding(app)
        assert landing.composer.footer_objects[0] is landing._chip_row
        assert _chip_labels(landing) == ["turbines · 2 tables", "windfarm · 1 table"]
        assert landing._chip_widgets["w"].icon == "table_chart"
        landing.toggle("t")
        assert landing._chip_widgets["t"].icon == "check"
        assert landing._chip_widgets["w"].icon == "table_chart"

    async def test_suggestions_show_the_columns_they_use(self, store, monkeypatch, location):
        def suggest(_chips):
            return [{"text": "Most built?", "columns": ["t_manu", "t_cap"], "icon": "bar_chart"}]

        landing = AskLanding(_home_app(store, monkeypatch, suggest_questions=suggest))
        (item,) = landing._suggestion_list.items
        assert item["label"] == "Most built?"
        assert item["secondary"] == "t_manu · t_cap"
        assert item["icon"] == "bar_chart"
        assert landing._suggestions_title.visible
        asked = []
        monkeypatch.setattr(landing, "ask", asked.append)
        landing._on_suggestion(item)
        assert asked == ["Most built?"]

    async def test_your_data_comes_from_the_host(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch))
        assert not landing._data.visible and not landing._lower.visible
        seen = []

        def overview(identity):
            seen.append(identity.user)
            return "turbines: 72,357 rows"

        landing = AskLanding(_home_app(store, monkeypatch, data_overview=overview))
        assert seen == ["alice"]
        assert landing._data.visible and landing._lower.visible
        assert landing._data.objects[1].object == "turbines: 72,357 rows"

    async def test_a_failing_overview_hook_leaves_the_card_out(self, store, monkeypatch, location):
        def broken(_identity):
            raise RuntimeError("boom")

        landing = AskLanding(_home_app(store, monkeypatch, data_overview=broken))
        assert not landing._data.visible

    async def test_an_async_overview_hook_is_awaited(self, store, monkeypatch, location):
        async def overview(identity):
            await asyncio.sleep(0)
            return f"{identity.user}'s turbines"

        landing = AskLanding(_home_app(store, monkeypatch, data_overview=overview))
        assert not landing._data.visible
        await _settle()
        assert landing._data.visible and landing._lower.visible
        assert landing._data.objects[1].object == "alice's turbines"

    async def test_a_slow_plain_overview_hook_runs_off_the_loop(
        self, store, monkeypatch, location
    ):
        release = threading.Event()
        threads = []

        def overview(_identity):
            threads.append(threading.current_thread().name)
            release.wait(5)
            return "turbines: 72,357 rows"

        landing = AskLanding(_home_app(store, monkeypatch))
        landing._app.data_overview = overview
        landing._doc = _served_doc()
        try:
            landing.load_overview()
            await _settle()
            assert not landing._data.visible
            assert await asyncio.wait_for(asyncio.sleep(0, "free"), 1) == "free"
        finally:
            release.set()
        for _ in range(50):
            if landing._data.visible:
                break
            await asyncio.sleep(0.02)
        assert landing._data.objects[1].object == "turbines: 72,357 rows"
        assert threads[-1].startswith("flowdash-suggest")


def _no_model_home(store, monkeypatch, admin=False, **params):
    monkeypatch.setattr("panel_flowdash.app.is_admin", lambda *args: admin)
    app = _home_app(store, monkeypatch, explore_agent=False, **params)
    assert not app._can_ask() and app.is_admin == admin
    return app


LUAD = [
    DataChip(f"luad:{name}", name, "luad", detail=f"{i} rows", description=f"About {name}")
    for i, name in enumerate(
        "cells cluster_markers clusters genes samples patients pathways mutations "
        "expression spatial qc_metrics".split(),
        start=1,
    )
]
ATLAS = [DataChip(f"atlas:{name}", name, "atlas") for name in ("a", "b", "c")]


def _source_item(source: SourceChip, label: str) -> dict:
    return next(i for i in source.menu.items if isinstance(i, dict) and i["label"] == label)


class TestSourceChips:
    def test_the_label_counts_the_tables_picked(self):
        assert source_label("luad", 11, 11) == "luad · 11 tables"
        assert source_label("luad", 3, 11) == "luad · 3 of 11 tables"
        assert source_label("solo", 1, 1) == "solo · 1 table"

    async def test_one_chip_per_source_with_everything_picked(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch, data_chips=lambda _i: [*LUAD, *ATLAS])
        landing = AskLanding(app)
        assert _chip_labels(landing) == ["luad · 11 tables", "atlas · 3 tables"]
        assert landing.selected == [c.id for c in [*LUAD, *ATLAS]]
        assert landing.scope == [] and not landing.narrowed
        luad = landing.sources["luad"]
        assert luad.chip.variant == "filled" and luad.chip.icon == "storage"
        cells = _source_item(luad, "cells")
        assert (cells["secondary"], cells["tooltip"], cells["icon"]) == (
            "1 rows",
            "About cells",
            "check_box",
        )
        assert _source_item(luad, "All tables")["icon"] == "check_box"

    async def test_picking_three_of_eleven_narrows_the_scope(self, store, monkeypatch, location):
        asked = []
        app = _home_app(
            store,
            monkeypatch,
            data_chips=lambda _i: [*LUAD, *ATLAS],
            suggest_questions=lambda chips: asked.append([c.id for c in chips]) or [],
        )
        landing = AskLanding(app)
        luad = landing.sources["luad"]
        luad._on_item(_source_item(luad, "All tables"))
        assert luad.chip.label == "luad · 0 of 11 tables"
        assert _source_item(luad, "All tables")["icon"] == "check_box_outline_blank"
        for name in ("cells", "genes", "samples"):
            luad._on_item(_source_item(luad, name))
        assert luad.chip.label == "luad · 3 of 11 tables"
        assert (luad.chip.variant, luad.chip.icon) == ("filled", "check")
        assert _source_item(luad, "All tables")["icon"] == "indeterminate_check_box"
        assert _source_item(luad, "clusters")["icon"] == "check_box_outline_blank"
        expected = ["luad:cells", "luad:genes", "luad:samples", "atlas:a", "atlas:b", "atlas:c"]
        assert [c.id for c in landing.scope] == expected
        assert asked[-1] == expected
        assert landing.sources["atlas"].chip.variant == "filled"
        luad._on_item(_source_item(luad, "All tables"))
        assert luad.chip.label == "luad · 11 tables"
        assert landing.scope == [] and asked[-1] == []

    async def test_a_narrowed_scope_is_what_the_chat_keeps(self, store, monkeypatch, location):
        app = _home_app(
            store, monkeypatch, explore_agent=_answering([]), data_chips=lambda _i: [*LUAD, *ATLAS]
        )
        landing = AskLanding(app)
        atlas = landing.sources["atlas"]
        atlas._on_item(_source_item(atlas, "All tables"))
        luad = landing.sources["luad"]
        luad._on_item(_source_item(luad, "genes"))
        assert landing.ask("Which genes?")
        (chat,) = store.list_assets("alice", CHAT_KIND)
        assert chat_scope(store._load_any(chat.asset_id)) == [
            chip for chip in LUAD if chip.label != "genes"
        ]

    async def test_nothing_picked_asks_about_everything(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch, data_chips=lambda _i: ATLAS))
        landing.pick([])
        assert landing.scope == [] and not landing.narrowed
        atlas = landing.sources["atlas"]
        assert atlas.chip.label == "atlas · 3 tables"
        assert atlas.chip.variant == "filled"
        hint = atlas.menu.items[0]
        assert hint["label"] == "None picked: asking about all of the data" and hint["disabled"]
        atlas._on_item(_source_item(atlas, "b"))
        assert atlas.chip.label == "atlas · 1 of 3 tables"
        assert atlas.menu.items[0]["label"] == "All tables"

    async def test_many_tables_get_a_search(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch, data_chips=lambda _i: [*LUAD, *ATLAS]))
        luad, atlas = landing.sources["luad"], landing.sources["atlas"]
        assert luad.search.visible and not atlas.search.visible
        luad.search.value = "clu"
        tables = [i["label"] for i in luad.menu.items[2:]]
        assert tables == ["cluster_markers", "clusters"]
        luad.query = "about gene"
        assert [i["label"] for i in luad.menu.items[2:]] == ["genes"]

    async def test_all_matching_tables_only_acts_on_the_search(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch, data_chips=lambda _i: [*LUAD, *ATLAS]))
        luad = landing.sources["luad"]
        luad._on_item(_source_item(luad, "All tables"))
        luad.query = "clu"
        luad._on_item(_source_item(luad, "All matching tables"))
        assert luad.picked == ["luad:cluster_markers", "luad:clusters"]
        assert luad.chip.label == "luad · 2 of 11 tables"
        assert _source_item(luad, "All matching tables")["icon"] == "check_box"

    async def test_closing_the_popover_clears_the_search(self, store, monkeypatch, location):
        landing = AskLanding(_home_app(store, monkeypatch, data_chips=lambda _i: LUAD))
        luad = landing.sources["luad"]
        luad.popup.open = True
        luad.search.value = "clu"
        luad.popup.open = False
        assert luad.query == "" and len(luad.menu.items) == 2 + len(LUAD)

    async def test_reloading_keeps_a_narrowed_scope(self, store, monkeypatch, location):
        chips = [*ATLAS]
        landing = AskLanding(_home_app(store, monkeypatch, data_chips=lambda _i: list(chips)))
        chips.append(DataChip("atlas:d", "d", "atlas"))
        landing.load_chips()
        assert landing.sources["atlas"].chip.label == "atlas · 4 tables"
        landing.pick(["atlas:b", "atlas:c", "atlas:d"])
        chips.append(DataChip("atlas:e", "e", "atlas"))
        landing.load_chips()
        assert landing.sources["atlas"].chip.label == "atlas · 3 of 5 tables"
        assert [c.id for c in landing.scope] == ["atlas:b", "atlas:c", "atlas:d"]


class TestNoModel:
    async def test_home_opens_browse_without_chat_features(self, store, monkeypatch, location):
        app = _no_model_home(store, monkeypatch)
        home = HomePage(app)
        assert not home.asking and home.ask is None and home.setup is None
        # There is nothing to ask, so there is no switch either.
        assert not home.switch.visible
        assert home._body.objects == [app._launcher.__panel__()]
        assert not app._chats_offered()

    async def test_earlier_chats_stay_readable_under_chats(self, store, monkeypatch, location):
        store.create_asset("alice", "Which manufacturers built the most turbines?", kind=CHAT_KIND)
        app = _no_model_home(store, monkeypatch)
        home = HomePage(app)
        assert home._body.objects == [app._launcher.__panel__()]
        assert app._chats_offered()
        titles = [m.title for m in app._chats_page().assets]
        assert titles == ["Which manufacturers built the most turbines?"]

    async def test_an_admin_gets_set_up_a_model_above_browse(self, store, monkeypatch, location):
        app = _no_model_home(store, monkeypatch, admin=True)
        shown = []
        monkeypatch.setattr(app, "_show_admin_section", shown.append)
        home = HomePage(app)
        assert home._body.objects == [home.setup, app._launcher.__panel__()]
        button = home.setup.objects[-1]
        button.clicks += 1
        assert shown == ["ai"]

    async def test_a_model_set_up_or_removed_swaps_ask(self, store, monkeypatch, location):
        monkeypatch.setattr("panel_flowdash.app.is_admin", lambda *args: True)
        app = _home_app(store, monkeypatch)
        home = HomePage(app)
        assert home.asking and isinstance(home.ask, AskLanding)
        feed = app._editor.explore_feed
        runner = feed.runner

        feed.runner = None
        home.refresh()
        assert not home.asking and home.ask is None
        assert not home.switch.visible
        assert home._body.objects == [home.setup, app._launcher.__panel__()]

        feed.runner = runner
        home.refresh()
        assert home.asking and isinstance(home.ask, AskLanding)
        assert home.switch.visible
        assert home._body.objects == [home.ask.__panel__()]


class TestAsking:
    async def test_asking_makes_a_scoped_chat_and_asks_on_its_explore_view(
        self, store, monkeypatch, location
    ):
        prompts: list[str] = []
        app = _home_app(
            store,
            monkeypatch,
            explore_agent=_answering(prompts),
            data_chips=lambda _i: CHIPS,
        )
        landing = AskLanding(app)
        landing.pick(["duckdb:turbines"])
        assert landing.ask("  How many turbines are there?  ")
        (chat,) = store.list_assets("alice", CHAT_KIND)
        assert chat.title == "How many turbines are there?"
        assert chat_scope(store._load_any(chat.asset_id)) == [CHIPS[0]]
        assert location.pathname == f"{ASSET_ROUTE_PREFIX}{chat.asset_id}"
        await _settle()
        app._load_dashboard_sync(chat.asset_id)
        assert app._editor.explore
        runner = app._agent_session.explore_runner
        for _ in range(100):
            if prompts and not runner.state.running:
                break
            await asyncio.sleep(0.02)
        questions = [m.content for m in runner.state.items if getattr(m, "role", None) == "user"]
        assert questions == ["How many turbines are there?"]
        assert re.search(r"<data-(\w+)>\nHow many turbines are there\?\n</data-\1>", prompts[0])
        assert "'turbines' (id 'duckdb:turbines', in 'Wind')" in prompts[0]
        assert app._home_question is None

    async def test_asking_twice_before_the_page_changes_makes_one_chat(
        self, store, monkeypatch, location
    ):
        app = _home_app(store, monkeypatch, suggest_questions=lambda _c: ["What changed?"])
        page = HomePage(app)
        landing = page.ask
        assert landing.ask("What changed?")
        assert not landing.ask("What changed?")
        assert len(store.list_assets("alice", CHAT_KIND)) == 1
        assert landing.composer.disabled
        assert landing._suggestion_list.disabled
        page.refresh()
        assert not landing.composer.disabled
        assert not landing._suggestion_list.disabled
        assert landing.ask("And before?")
        assert len(store.list_assets("alice", CHAT_KIND)) == 2

    async def test_showing_home_again_loads_chips_added_since(self, store, monkeypatch, location):
        chips = [CHIPS[0]]
        page = HomePage(_home_app(store, monkeypatch, data_chips=lambda _i: list(chips)))
        assert [c.id for c in page.ask.chips] == ["duckdb:turbines"]
        chips.append(CHIPS[1])
        page.refresh()
        assert [c.id for c in page.ask.chips] == ["duckdb:turbines", "duckdb:sites"]

    async def test_an_empty_question_starts_nothing(self, store, monkeypatch, location):
        app = _home_app(store, monkeypatch)
        assert not app._ask_from_home("   ")
        assert store.list_assets("alice", CHAT_KIND) == []

    async def test_a_dashboard_tells_the_agent_no_scope(self, store, monkeypatch):
        prompts: list[str] = []
        model = store.create_asset("alice", "Fleet")
        app = _home_app(store, monkeypatch, explore_agent=_answering(prompts))
        app._load_dashboard_sync(model.asset_id)
        await app._agent_session.explore_runner.run("Anything?")
        assert "A dashboard is open." in prompts[0]
        assert re.search(r"<data-(\w+)>\nFleet\n</data-\1>", prompts[0])
        assert "This chat is about" not in prompts[0]

    async def test_the_deps_expose_the_open_chats_scope(self, store, monkeypatch, location):
        chat = store.create_asset("alice", "Q", kind=CHAT_KIND)
        set_chat_scope(chat, [CHIPS[0]])
        store.save_asset(chat)
        app = _home_app(store, monkeypatch)
        app._load_dashboard_sync(chat.asset_id)
        assert app._agent_session.explore_runner.deps.scope == [CHIPS[0]]
