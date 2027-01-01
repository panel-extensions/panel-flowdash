"""The answer card: its words and numbers, and the feed's cards in a chat and on a dashboard."""

import asyncio
import datetime as dt

import pandas as pd
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash.ui.answer_card import (
    AddTarget,
    AddToMenu,
    answer_kind,
    answer_title,
    asks,
    derive_title,
    find_sql,
    format_value,
    frame_text,
    humanize,
    sql_html,
    table_html,
)
from panel_flowdash.views.table import shows_rows, table_frame, table_labels
from tests._helpers.agent import _app, scripted

pytest.importorskip("pydantic_ai")

from pydantic_ai import Agent

from panel_flowdash.agent.tools import FlowDashDeps, dashboard_toolset
from panel_flowdash.asset_store import CHAT_KIND, REPORT_KIND

from ._docs import LockedDoc
from .answer_components import (
    CHART_CALLS,
    COMPONENTS,
    SQL,
    TABLE_CALLS,
    TABLE_VIEW_CALLS,
    TOP_TABLE_CALLS,
    by_question,
)


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("capacity_mw", "Capacity (MW)"),
        ("new_capacity_mw", "New capacity (MW)"),
        ("t_manu", "T manu"),
        ("yearOnline", "Year online"),
        ("share_pct", "Share (%)"),
        ("GE", "GE"),
        ("mw", "Mw"),
    ],
)
def test_column_names_read_as_words(name, label):
    assert humanize(name) == label


@pytest.mark.parametrize(
    ("value", "column", "text"),
    [
        (47852.0, "capacity", "47,852"),
        (17192.44, "capacity", "17,192.4"),
        (48.6123, "share", "48.61"),
        (0.012345, "ratio", "0.0123"),
        (2010, "p_year", "2010"),
        (2010, "turbines", "2,010"),
        (float("nan"), "x", "\u2013"),
        (None, "x", "\u2013"),
        (True, "x", "True"),
        (dt.datetime(2024, 1, 2), "day", "2024-01-02"),
        ("GE Wind", "t_manu", "GE Wind"),
    ],
)
def test_values_are_formatted_as_people_read_them(value, column, text):
    assert format_value(value, column) == text


def test_the_table_has_words_over_names_and_no_filler():
    frame = pd.DataFrame({"t_manu": ["GE <b>Wind</b>", "Vestas"], "capacity_mw": [47852.0, 3.5]})
    html = table_html(frame, labels=lambda name: "Manufacturer" if name == "t_manu" else None)
    assert '<div>Manufacturer</div><div class="name">t_manu</div>' in html
    assert "<div>Capacity (MW)</div>" in html and '<td class="num">47,852</td>' in html
    assert "GE &lt;b&gt;Wind&lt;/b&gt;" in html
    assert html.count("<tr>") == 3 and "2 rows" in html
    long = table_html(pd.DataFrame({"x": range(120)}), max_rows=50)
    assert long.count("<tr>") == 51 and "50 of 120 rows" in long


def test_sql_is_escaped_and_marked():
    html = sql_html("SELECT '<a>' AS x, 10 FROM t")
    assert '<span class="kw">SELECT</span>' in html
    assert '<span class="str">&#x27;&lt;a&gt;&#x27;</span>' in html
    assert '<span class="num">10</span>' in html


def test_titles_come_from_the_question_without_its_mentions():
    assert derive_title("how much new capacity came online each year since 2010?") == (
        "How much new capacity came online each year since 2010"
    )
    assert derive_title('@"New capacity" only since 2015') == "Only since 2015"
    assert derive_title("") is None
    assert derive_title("word " * 30).endswith("…")


def test_a_request_asks_when_it_is_a_question():
    assert asks("Which merchants have the highest fraud rate this quarter?")
    assert asks("how windy is it")
    assert asks('@"Fraud rate" what about last quarter?')
    assert not asks("Pipeline isn't connected")
    assert not asks("Use bars instead")
    assert not asks("")


def test_a_follow_up_that_asks_nothing_is_titled_by_its_chart_else_its_node():
    spec = {"spec": {"title": "Fraud rate by merchant", "mark": "bar"}}
    question = "Pipeline isn't connected"
    assert answer_title(spec, question, "rates_chart", follow_up=True) == "Fraud rate by merchant"
    assert answer_title({}, question, "q4_rates_chart", follow_up=True) == "Q4 rates chart"
    titled = {"spec": {"title": {"text": ["Fraud rate", "by merchant"]}}}
    assert answer_title(titled, question, "x", follow_up=True) == "Fraud rate by merchant"
    # A question, or the chat's first request, still titles its answer.
    assert answer_title(spec, "Which merchants?", "x", follow_up=True) == "Which merchants"
    assert answer_title(spec, "Show me the card testing bursts", "x") == (
        "Show me the card testing bursts"
    )
    # A title of the node's own always wins.
    assert answer_title({"title": "Top merchants"}, question, "x", follow_up=True) == (
        "Top merchants"
    )


@pytest.mark.parametrize(
    "chart_title",
    [
        "Avg. Fraud Rate by Merchant",
        "Q4 vs. Q3 Fraud Rate",
        "U.S. Merchant Fraud",
        "iOS vs Android",
    ],
)
def test_a_chart_title_keeps_its_abbreviations_and_casing(chart_title):
    spec = {"spec": {"title": chart_title}}
    assert answer_title(spec, "Use bars", "x", follow_up=True) == chart_title


def test_a_long_chart_title_is_shortened_at_a_word():
    spec = {"spec": {"title": "Fraud rate by merchant category, card network and issuing bank"}}
    assert answer_title(spec, "Use bars", "x", follow_up=True, limit=30) == (
        "Fraud rate by merchant…"
    )


def test_a_node_name_title_has_single_spaces_and_skips_blank_chart_lines():
    assert answer_title({}, "Use bars", "rates__chart_", follow_up=True) == "Rates chart"
    blank = {"spec": {"title": [None, " ", "Fraud rate"]}}
    assert answer_title(blank, "Use bars", "x", follow_up=True) == "Fraud rate"
    assert answer_title({"spec": {"title": [None]}}, "Use bars", "x", follow_up=True) == "X"


def test_an_answers_kind():
    assert answer_kind("Line chart", "Test/line", "view", False) == "chart"
    assert answer_kind("KPI", "Test/kpi", "view", False) == "number"
    assert answer_kind("SQL query", "Test/sql", "transform", True) == "data"
    assert answer_kind("Doubler", "T/doubler", "transform", False) == "number"


def test_a_view_that_shows_its_rows_has_them_as_its_answer():
    rows = ["view", "table", "rows"]
    assert answer_kind("Table", "Views/Table", "view", False, rows, has_rows=True) == "data"
    # Without its rows the view still shows itself.
    assert answer_kind("Table", "Views/Table", "view", False, rows) == "chart"
    # A table view that reshapes its rows keeps its own tab.
    assert answer_kind(
        "Models", "Views/Models", "view", False, ["view", "table"], has_rows=True
    ) == ("chart")
    assert (
        answer_kind("KPI", "Test/kpi", "view", False, ["view", "kpi"], has_rows=True) == "number"
    )
    assert answer_kind("Map", "Views/DeckGL", "view", False, ["view", "map"], has_rows=True) == (
        "chart"
    )
    # The tag only counts on a view: a query's rows are data anyway.
    assert answer_kind("Doubler", "T/doubler", "transform", False, ["rows"]) == "number"


def test_only_the_built_in_table_view_is_tagged_as_showing_its_rows():
    from panel_flowdash import FlowDash
    from panel_flowdash.views.table import TABLE_ID

    editor = FlowDash({}, notifications=False)
    assert shows_rows(editor._component_entries[TABLE_ID].metadata.tags)
    assert editor._node_role(TABLE_ID) == "view"
    assert not shows_rows(["view", "table"])


def test_a_table_views_rows_are_sorted_without_hidden_columns():
    frame = pd.DataFrame({"year": [2010, 2012, 2011], "mw": [1.0, 3.0, 2.0], "note": list("abc")})
    spec = {"sorters": [{"field": "year", "dir": "desc"}, {"field": "gone"}],
            "hidden_columns": ["note", "gone"]}  # fmt: skip
    rows = table_frame(frame, spec)
    assert list(rows.columns) == ["year", "mw"] and list(rows["year"]) == [2012, 2011, 2010]
    assert list(frame.columns) == ["year", "mw", "note"]
    assert table_frame(frame, None) is frame and table_frame(frame, {}) is frame
    assert table_frame("rows", spec) == "rows"
    mixed = pd.DataFrame({"a": [1, "x", None]})
    assert list(table_frame(mixed, {"sorters": [{"field": "a"}]})["a"]) == [1, "x", None]


def test_a_table_views_string_sort_ignores_case_and_survives_incomparable_values():
    names = pd.DataFrame({"n": ["Zebra", "apple", "Mango"]})
    assert list(table_frame(names, {"sorters": [{"field": "n"}]})["n"]) == [
        "apple",
        "Mango",
        "Zebra",
    ]
    when = pd.DataFrame(
        {"t": [pd.Timestamp("2020-01-02", tz="UTC"), pd.Timestamp("2020-01-01")]}, dtype=object
    )
    assert len(table_frame(when, {"sorters": [{"field": "t"}]})) == 2


def test_a_table_views_titles_label_its_columns():
    labels = table_labels({"titles": {"mw": "Added (MW)", "blank": " "}}, str.upper)
    assert labels("mw") == "Added (MW)" and labels("blank") == "BLANK" and labels("x") == "X"
    assert table_labels({"titles": {"mw": "MW"}}, None)("year") is None
    assert table_labels({}, str.upper) is str.upper
    assert table_labels(None, None) is None


def _agent(calls):
    model = by_question(calls) if isinstance(calls, dict) else scripted(*calls)
    return Agent(model, deps_type=FlowDashDeps, toolsets=[dashboard_toolset()])


async def _asked(store, monkeypatch, calls=CHART_CALLS, kind=CHAT_KIND, question=None):
    asset = store.create_asset("alice", "Capacity", kind=kind)
    app = _app(store, monkeypatch, components=COMPONENTS, agent=_agent(calls),
               explore_agent=_agent(calls), chats=True)  # fmt: skip
    app._load_dashboard_sync(asset.asset_id)
    feed = app._editor.explore_feed
    feed.shown = True
    runner = app._agent_session.explore_runner
    await runner.run(question or "How much new capacity came online each year since 2010?")
    # RunFinished reaches the feed before the runner records the answers.
    assert feed._cards, "The answer should appear without a manual feed sync"
    ((run, node),) = list(feed._cards)
    return app, feed, feed.answer_card(run, node), run


def _click_snackbar(snackbar, label):
    button = next(b for b in snackbar._actions_row.objects if b.label == label)
    button.clicks += 1


async def test_a_chart_answers_card(store, monkeypatch):
    _app, feed, card, _run = await _asked(store, monkeypatch)
    assert card.title == "New capacity by year online"
    assert card.caption == "13 rows · from turbines · line chart"
    assert card.tabs == ["chart", "data", "sql"] and card.tab == "chart"
    assert find_sql(feed._exploration().editor, ["capacity_chart", "capacity_by_year"]) == (
        SQL,
        "capacity_by_year",
    )
    card.show_tab("sql")
    assert card.tab == "sql" and "GROUP" in card._sql_html
    card.show_tab("number")
    assert card.tab == "chart"
    card.show_tab("nonsense")
    assert card.tab == "chart"
    # No header actions on an answer's cell: the card has its own.
    (artifact,) = [a for a in feed.state.artifacts if a.artifact_id.startswith("explore:")]
    assert feed._placement_in(CHAT_KIND, artifact) is None
    assert card.primary_action == "Add to…" and card.primary_menu


async def test_a_table_answer_shows_its_rows_titled_from_the_question(store, monkeypatch):
    _app, _feed, card, _run = await _asked(
        store, monkeypatch, TABLE_CALLS, question="turbines since 2010 by year?"
    )
    assert card.kind == "data" and card.tabs == ["data", "sql"]
    assert card.title == "Turbines since 2010 by year"
    assert "<div>Year online</div>" in card._data_html


async def test_a_table_view_answer_shows_only_its_data_and_sql(store, monkeypatch):
    _app, _feed, card, _run = await _asked(store, monkeypatch, TABLE_VIEW_CALLS)
    assert card.kind == "data" and card.tabs == ["data", "sql"] and card.tab == "data"
    assert card.object is None
    assert "<div>Added (MW)</div>" in card._data_html
    # Newest first, as the table sorts them: the first ten rows run from 2022 down to 2013.
    assert card._data_html.index(">2022<") < card._data_html.index(">2013<")
    assert ">2010<" not in card._data_html


async def test_a_table_answer_uses_editor_labels_only_for_columns_without_titles(
    store, monkeypatch
):
    app, feed, _card, run = await _asked(store, monkeypatch, TABLE_VIEW_CALLS)
    app._editor.column_labels = {"year_online": "Online since", "new_capacity_mw": "Power"}.get

    card = feed._answer_card(feed._exploration(), run, "capacity_table")
    assert "<div>Online since</div>" in card._data_html
    assert "<div>Added (MW)</div>" in card._data_html


async def test_an_answer_from_a_table_view_that_reshapes_its_rows_keeps_its_view(
    store, monkeypatch
):
    _app, _feed, card, _run = await _asked(store, monkeypatch, TOP_TABLE_CALLS)
    assert card.kind == "chart" and card.tabs == ["chart", "data", "sql"]
    assert card.object is not None


async def test_adding_from_a_chat_remembers_the_pick_and_undo_takes_it_back(store, monkeypatch):
    fleet = store.create_asset("alice", "Fleet Overview")
    store.create_asset("alice", "Board deck", kind=REPORT_KIND)
    _app, feed, card, run = await _asked(store, monkeypatch)
    targets = feed._add_targets()
    assert {(t.title, t.kind) for t in targets} >= {
        ("Fleet Overview", "dashboard"),
        ("Board deck", REPORT_KIND),
    }
    await feed._add_answer(
        (run, "capacity_chart"), next(t for t in targets if t.title == "Fleet Overview")
    )
    stored = store._load_any(fleet.asset_id)
    assert "capacity_chart" in [i.instance_id for i in stored.items]
    card.refresh()
    assert card.status_label == "On Fleet Overview"
    assert card.primary_action == "Add to Fleet Overview"
    assert feed.snackbar.visible
    assert "Added “New capacity by year online” to Fleet Overview" in feed.snackbar._text.object

    _click_snackbar(feed.snackbar, "Undo")
    assert store._load_any(fleet.asset_id).items == []
    card.refresh()
    assert not card.status_label


async def test_a_new_dashboard_from_the_card_is_named_after_it_and_undo_deletes_it(
    store, monkeypatch
):
    _app, feed, _card, run = await _asked(store, monkeypatch)
    await feed._add_answer((run, "capacity_chart"), AddTarget(None, "dashboard", "New dashboard"))
    (made,) = [m for m in store.all_assets("dashboard")]
    assert made.title == "New capacity by year online"
    _click_snackbar(feed.snackbar, "Undo")
    assert store.all_assets("dashboard") == []


async def test_undo_leaves_a_dashboard_changed_since(store, monkeypatch):
    fleet = store.create_asset("alice", "Fleet Overview")
    _app, feed, _card, run = await _asked(store, monkeypatch)
    target = next(t for t in feed._add_targets() if t.title == "Fleet Overview")
    await feed._add_answer((run, "capacity_chart"), target)
    changed = store._load_any(fleet.asset_id)
    changed.title = "Fleet"
    store.save_asset(changed)
    _click_snackbar(feed.snackbar, "Undo")
    assert "changed since" in feed.snackbar._text.object
    assert store._load_any(fleet.asset_id).items


async def test_refine_puts_the_card_in_the_composer(store, monkeypatch):
    _app, feed, card, run = await _asked(store, monkeypatch)
    feed.refine(run, "capacity_chart")
    feed.refine(run, "capacity_chart")
    (mention,) = feed.chat.mentions
    assert mention.label == "New capacity by year online"
    # The agent and Builds on read the card's node, not only its title.
    assert mention.written == '@"New capacity by year online" (capacity_chart)'
    question = f"{mention.written} since 2015?"
    assert derive_title(question) == "Since 2015"
    assert feed._builds_on(question, "other", "Other") == ("New capacity by year online", card.key)
    assert feed._builds_on(question, "capacity_chart", "Other") is None
    # A title with quotes is written escaped and still read back.
    quoted = '@"Say \\"hi\\"" (gone) and more'
    assert feed._builds_on(quoted, "other", "Other") == ('Say "hi"', None)
    assert derive_title(quoted) == "And more"
    assert feed._builds_on("Plain question", "other", "Other") is None


async def test_on_a_dashboard_the_card_adds_here_or_elsewhere(store, monkeypatch):
    other = store.create_asset("alice", "Turbine health")
    app, feed, card, run = await _asked(store, monkeypatch, kind="dashboard")
    assert card.primary_action == "Add to this dashboard" and card.primary_menu
    assert not card.status_label
    targets = feed._add_targets()
    assert [t.title for t in targets] == ["Turbine health"]
    await feed._add_answer((run, "capacity_chart"), targets[0])
    assert "capacity_chart" in [i.instance_id for i in store._load_any(other.asset_id).items]
    # The open dashboard is unchanged, and the card says where the answer went.
    assert "capacity_chart" not in [i["instance_id"] for i in app._editor._tile_items]
    card.refresh()
    assert card.status_label == "On Turbine health"
    _click_snackbar(feed.snackbar, "Undo")
    assert store._load_any(other.asset_id).items == []


def test_add_to_picks_the_clicked_target_among_same_titled_ones():
    picked = []
    menu = AddToMenu(picked.append)
    mine = AddTarget("a", "dashboard", "Fleet Overview", "Yours")
    theirs = AddTarget("b", "dashboard", "Fleet Overview", "bob · you can edit")
    menu.offer([mine, theirs], "Capacity")
    picker = menu.picker
    assert [i["group"] for i in picker.items] == ["New", "New", *["Recent dashboards"] * 2]
    picker._handle_msg({"type": "pick", "offer": picker.offer, "index": 3})
    assert picked == [theirs]
    assert not picker.open


def test_add_to_lists_new_first_and_groups_reports_apart():
    menu = AddToMenu(lambda target: None)
    menu.offer(
        [
            AddTarget("a", "dashboard", "Fleet Overview", "Yours", last_used=True),
            AddTarget("r", REPORT_KIND, "Board deck", "Yours"),
        ],
        "Capacity",
        phone=True,
    )
    picker = menu.picker
    assert picker.open and picker.phone
    assert [(i["title"], i["group"], i["new"]) for i in picker.items] == [
        ("New dashboard", "New", True),
        ("New report", "New", True),
        ("Fleet Overview", "Recent dashboards", False),
        ("Board deck", "Recent reports", False),
    ]
    assert picker.items[0]["detail"] == "Named “Capacity”"
    assert picker.items[2]["primary"] and picker.items[3]["icon"] == "article"


def test_add_to_ignores_a_pick_from_an_earlier_opening_or_out_of_range():
    picked = []
    menu = AddToMenu(picked.append)
    menu.offer([AddTarget("a", "dashboard", "Fleet Overview")], "Capacity")
    stale = menu.picker.offer
    menu.offer([AddTarget("b", "dashboard", "Turbine health")], "Capacity")
    menu.picker._handle_msg({"type": "pick", "offer": stale, "index": 2})
    menu.picker._handle_msg({"type": "pick", "offer": menu.picker.offer, "index": 7})
    menu.picker._handle_msg({"type": "pick", "offer": menu.picker.offer, "index": "2"})
    menu.picker._handle_msg("pick")
    # Items the page grew past what was offered.
    menu.picker.items = [*menu.picker.items, *menu.picker.items]
    menu.picker._handle_msg({"type": "pick", "offer": menu.picker.offer, "index": 5})
    assert picked == []
    menu.picker._handle_msg({"type": "pick", "offer": menu.picker.offer, "index": 0})
    assert picked == [AddTarget(None, "dashboard", "New dashboard", "Named “Capacity”")]


def test_the_data_tab_reads_the_first_dataframe_output_not_the_first_output():
    from types import SimpleNamespace as NS

    from panel_flowdash.explore import _data_port

    # Lumen's SQL node outputs its pipeline before its DataFrame.
    sql_node = NS(
        outputs=[NS(name="pipeline", type="Pipeline"), NS(name="data", type="DataFrame")]
    )
    assert _data_port(sql_node) == "data"
    assert _data_port(NS(outputs=[NS(name="chart", type="Viewable")])) is None
    assert _data_port(None) is None


@pytest.mark.parametrize("fails", [False, True], ids=["adds", "fails"])
async def test_the_add_button_loads_from_the_pick_until_the_add_settles(fails):
    from panel_flowdash.ui.answer_card import AnswerCard

    started = asyncio.Event()
    finish = asyncio.Event()

    async def add(target):
        started.set()
        await finish.wait()
        if fails:
            raise RuntimeError("the store is gone")

    card = AnswerCard(title="Capacity", kind="data", main=None, add=add)
    card._pick(AddTarget("a", "dashboard", "Fleet Overview", "Yours"))
    assert card.busy

    await asyncio.wait_for(started.wait(), 5)
    assert card.busy
    finish.set()
    for _ in range(50):
        if not card.busy:
            break
        await asyncio.sleep(0.01)
    assert not card.busy


def _card(**params):
    import panel as pn

    from panel_flowdash.ui.answer_card import AnswerCard

    frame = pd.DataFrame({"year_online": [2010, 2011], "new_capacity_mw": [5214.5, 6810.2]})
    return AnswerCard(
        title="Capacity",
        kind="chart",
        main=pn.pane.HTML("chart"),
        data=lambda: frame,
        sql="SELECT 1",
        filename="capacity",
        **params,
    )


def test_the_data_and_sql_tabs_are_filled_when_first_shown():
    card = _card()
    assert card.tabs == ["chart", "data", "sql"] and card._has_data
    assert card._data_html == "" and card._sql_html == ""
    card.show_tab("data")
    assert "<div>Year online</div>" in card._data_html and card._sql_html == ""
    card.tab = "sql"
    assert "SELECT" in card._sql_html and card.sql == "SELECT 1"


def test_copy_and_download_send_the_rows_when_asked(monkeypatch):
    card = _card()
    sent = []
    monkeypatch.setattr(card, "_send_msg", sent.append)
    card._handle_msg({"type": "copy"})
    card._handle_msg({"type": "download"})
    (copied, downloaded) = sent
    assert copied == {
        "type": "copy",
        "text": "year_online\tnew_capacity_mw\n2010\t5214.5\n2011\t6810.2\n",
    }
    assert downloaded["type"] == "download" and downloaded["filename"] == "capacity.csv"
    assert downloaded["text"].startswith("year_online,new_capacity_mw\n")


def test_the_card_only_runs_the_actions_it_offers():
    calls = []
    card = _card(refine=lambda: calls.append("refine"))
    for msg in ({"type": "primary"}, {"type": "primary_menu"}, {"type": "status"}, {"type": "sql_action"},
                {"type": "builds_on"}, {"type": "more", "index": 99}, "primary"):  # fmt: skip
        card._handle_msg(msg)
    assert (
        calls == [] and card.overlay is None and card._add_menu is None and card._scroller is None
    )
    card._handle_msg({"type": "action", "action": "refine"})
    assert calls == ["refine"]


def test_the_card_gates_its_actions_on_what_the_browser_cannot_write():
    calls = []
    card = _card(
        placed=lambda: None,
        on_placed=lambda: calls.append("status"),
        comment=lambda: calls.append("comment"),
        may_comment=lambda: False,
    )
    card.param.update(
        primary_action="Add",
        primary_menu=True,
        busy=False,
        status_label="On X",
        builds_on="Y",
        sql_action_label="Open SQL",
        actions=[
            {"id": "refine", "label": "Refine"},
            {"id": "menu", "label": "Add to…"},
            {"id": "comment", "label": "Comment"},
        ],
        _more_items=[
            {"label": "Add to…", "action": "menu"},
            {"label": "Comment", "action": "comment"},
        ],
    )
    for msg in (
        {"type": "primary"},
        {"type": "primary_menu"},
        {"type": "status"},
        {"type": "builds_on"},
        {"type": "sql_action"},
        {"type": "action", "action": "refine"},
        {"type": "action", "action": "menu"},
        {"type": "action", "action": "comment"},
        {"type": "more", "index": 0},
        {"type": "more", "index": 1},
    ):
        card._handle_msg(msg)
    assert (
        calls == [] and card.overlay is None and card._add_menu is None and card._scroller is None
    )


def test_non_plain_objects_carrying_secrets_are_redacted(monkeypatch):
    import panel as pn
    import param

    from panel_flowdash.ui.answer_card import AnswerCard

    class _SecretSource(param.Parameterized):
        dsn = param.String(default="postgres://user:super-secret-pw@db/prod")

        def __str__(self):
            return repr(self)

    secret = "super-secret-pw"
    source = _SecretSource(name="prod_db")
    assert secret in repr(source) and secret in str(source)

    assert secret not in format_value(source)
    assert "_SecretSource" in format_value(source)
    assert secret not in humanize(source)

    frame = pd.DataFrame({source: [source]})
    for rendered in (table_html(frame), frame_text(frame)):
        assert secret not in rendered
        assert "_SecretSource" in rendered

    card = AnswerCard(
        title="Secrets",
        kind="chart",
        main=pn.pane.HTML("chart"),
        data=lambda: frame,
        filename="secrets",
    )
    card.show_tab("data")
    assert secret not in card._data_html and "_SecretSource" in card._data_html

    sent = []
    monkeypatch.setattr(card, "_send_msg", sent.append)
    card._handle_msg({"type": "copy"})
    card._handle_msg({"type": "download"})
    copied, downloaded = sent
    assert secret not in copied["text"] and "_SecretSource" in copied["text"]
    assert secret not in downloaded["text"] and "_SecretSource" in downloaded["text"]


def test_overlay_row_is_reused_in_place_across_multiple_overlays():
    target = AddTarget("a", "dashboard", "Fleet Overview", "Yours")
    card = _card(
        slot=lambda: "Capacity",
        targets=lambda: [target],
        add=lambda target: None,
        builds_on="Earlier",
        builds_on_key="earlier-card",
    )
    assert card.overlay is card._slot_bridge
    card._handle_msg({"type": "primary_menu"})
    row = card.overlay
    assert row is card._overlay_row
    assert list(row.objects) == [card._add_menu_view, card._slot_bridge]
    card._handle_msg({"type": "builds_on"})
    assert card.overlay is row
    assert list(row.objects) == [card._add_menu_view, card._scroller, card._slot_bridge]


async def test_an_add_under_way_is_not_started_again_when_the_browser_clears_adding():
    target = AddTarget("a", "dashboard", "Fleet Overview", "Yours")
    started = []
    release = asyncio.Event()

    async def add(target):
        started.append(target)
        await release.wait()

    card = _card(primary=lambda: target, add=add)
    card._handle_msg({"type": "primary"})
    await asyncio.sleep(0.01)
    card.busy = False
    card._handle_msg({"type": "primary"})
    await asyncio.sleep(0.01)
    assert started == [target]
    release.set()
    for _ in range(100):
        if not card._busy:
            break
        await asyncio.sleep(0.01)
    assert not card._busy


def test_copy_is_answered_even_without_rows(monkeypatch):
    card = _card()
    card._frame = None
    sent = []
    monkeypatch.setattr(card, "_send_msg", sent.append)
    card._handle_msg({"type": "copy"})
    assert sent == [{"type": "copy", "text": None}]


def test_add_to_is_made_when_first_opened_and_opens_from_the_split_button():
    target = AddTarget("a", "dashboard", "Fleet Overview", "Yours")
    card = _card(targets=lambda: [target], add=lambda target: None)
    assert card.overlay is None and card.primary_menu
    card._handle_msg({"type": "primary_menu"})
    assert card.overlay is card._add_menu.picker
    assert card._add_menu.picker.open
    assert card._add_menu.shown[-1] == target


async def test_a_docked_cards_slot_names_it_and_is_placed_below_the_tiles(store, monkeypatch):
    app, feed, card, _run = await _asked(store, monkeypatch, kind="dashboard")
    feed.docked = True
    feed.sync()
    (card,) = feed._cards.values()
    assert card.slot == "New capacity by year online"
    assert feed._slot in app._editor._workspace_area.objects


async def test_the_docked_slot_stays_below_the_tiles_when_the_workspace_is_rebuilt(
    store, monkeypatch
):
    app, feed, _card, _run = await _asked(store, monkeypatch, kind="dashboard")
    feed.docked = True
    feed.sync()
    editor = app._editor
    editor.preview = not editor.preview
    editor.preview = not editor.preview
    assert feed._slot in editor._workspace_area.objects
    feed.docked = False
    assert feed._slot not in editor._workspace_area.objects


async def test_find_sits_in_the_header_of_each_placement_and_jumps_through_the_server(
    store, monkeypatch
):
    _app, feed, _card, _run = await _asked(store, monkeypatch, kind="dashboard")
    navigator = feed.navigator
    assert navigator in feed._chat_bar._layout.objects
    feed.sync()
    assert feed._find_bar in feed._layout.objects and navigator.main_view
    feed.docked = True
    feed.sync()
    assert feed._dock_header() in feed._layout.objects
    assert navigator in feed._dock_header().objects and not navigator.main_view

    # The browser names the entry by its rendered model; the feed scrolls to its index.
    log = feed.chat.feed._chat_log
    jumps = []
    monkeypatch.setattr(log, "scroll_to", jumps.append)
    entry = feed.chat.feed.objects[1]
    model = entry.get_root(Document())
    navigator._handle_msg({"jump": model.ref["id"]})
    assert jumps == [1]
    navigator._handle_msg({"jump": "unknown"})
    navigator._handle_msg("jump")
    assert jumps == [1]


async def test_find_in_earlier_requests_searches_the_card_titles_shown(store, monkeypatch):
    app, feed, card, run = await _asked(
        store, monkeypatch, {"capacity": CHART_CALLS, "": ()}, kind=CHAT_KIND
    )
    title = "New capacity by year online"
    assert card.title == title
    await app._agent_session.explore_runner.run("Anything else to note?")
    feed.page_size = 1
    feed._first = None
    feed.sync()
    navigator = feed.navigator
    assert navigator.earlier == 1
    # The card's title, not its node's name, is what an earlier request is found by.
    navigator._handle_msg({"find_older": "BY YEAR online"})
    assert navigator.older_hits == 1
    navigator._handle_msg({"find_older": "capacity_chart"})
    assert navigator.older_hits == 0
    navigator._handle_msg({"show_older": "by year online"})
    assert navigator.earlier == 0
    assert feed.answer_card(run, "capacity_chart").title == title


async def test_the_docked_slot_is_only_offered_on_the_workspace(store, monkeypatch):
    app, feed, _card, _run = await _asked(store, monkeypatch, kind="dashboard")
    feed.docked = True
    feed.sync()
    app._editor.surface = "report"
    feed.refresh()
    (card,) = feed._cards.values()
    assert card.slot == ""
    assert feed._slot not in app._editor._workspace_area.objects


def test_the_card_uses_panel_agents_bundle():
    import panel_agents as pa

    from panel_flowdash.ui.answer_card import AnswerCard

    assert AnswerCard._bundle == pa.AnswerCard._bundle
    bundle = AnswerCard._bundle.read_text(encoding="utf-8")
    assert len(bundle) < 40_000 and "createTheme" not in bundle


async def test_an_add_picked_on_the_card_changes_the_page_and_editor_under_the_lock(
    store, monkeypatch
):
    fleet = store.create_asset("alice", "Fleet Overview")
    _app, feed, card, _run = await _asked(store, monkeypatch)
    doc = LockedDoc()
    seen = []
    ops = feed.explorations
    add_to_other = ops.add_to_other

    async def after_a_worker_thread(*args, **kwargs):
        await asyncio.to_thread(lambda: None)
        return await add_to_other(*args, **kwargs)

    monkeypatch.setattr(ops, "add_to_other", after_a_worker_thread)
    for owner, name in [(store, "save_asset"), (feed.snackbar, "show")]:
        original = getattr(owner, name)

        def record(*args, _name=name, _original=original, **kwargs):
            seen.append((_name, doc.locked))
            return _original(*args, **kwargs)

        monkeypatch.setattr(owner, name, record)

    target = next(t for t in feed._add_targets() if t.title == "Fleet Overview")
    with set_curdoc(doc):
        card._pick(target)
    assert card.busy
    for _ in range(200):
        if not card.busy:
            break
        await asyncio.sleep(0.01)
    assert not card.busy

    assert "capacity_chart" in [i.instance_id for i in store._load_any(fleet.asset_id).items]
    assert ("save_asset", True) in seen and ("show", True) in seen
    assert all(locked for _name, locked in seen)
