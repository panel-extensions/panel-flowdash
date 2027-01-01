"""Tests for the compact node cards, the inspector and the status bar of the wiring canvas."""

import itertools

import pandas as pd
import panel as pn
import pytest

from panel_flowdash import MemoryAssetStore
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.editor import FlowDash
from panel_flowdash.node_actions import Provenance
from panel_flowdash.placeholders import Placeholder
from panel_flowdash.ui.code_field import CodeField
from panel_flowdash.ui.input_rows import IssueList
from panel_flowdash.ui.inspector import _MAX_ISSUES
from panel_flowdash.ui.node_card import (
    CARD_WIDTH,
    NodeCard,
    card_height,
    placeholder_card,
    summarize_value,
)
from panel_flowdash.ui.spec_field import SpecEditor
from panel_flowdash.ui.status_bar import canvas_issues, select_on_canvas
from panel_flowdash.ui.text import escape_markdown
from tests._helpers.components import CHART, COMPONENTS, FAILING_COMPONENTS, SELECTOR
from tests._helpers.spec_settings import COMPONENTS as SPEC_COMPONENTS
from tests._helpers.tables import (
    CUSTOM,
    ROWS,
    TABLE,
    TABLE_COMPONENTS,
    _texts,
)


@pytest.fixture
def editor():
    return FlowDash(TABLE_COMPONENTS, notifications=False)


def _menu(body):
    """The inspector's overflow menu inside *body*."""
    return next(
        b
        for b in body.select(pn.viewable.Viewable)
        if "fd-inspector-menu" in getattr(b, "css_classes", [])
    )


def _card(editor, instance_id) -> NodeCard:
    return next(n["view"] for n in editor._flow.nodes if n["id"] == instance_id)


class TestNodeCard:
    @pytest.mark.parametrize("ports", [(0, 0), (1, 0), (1, 1), (2, 1), (3, 5)])
    async def test_rows_clear_header_and_summary(self, ports):
        from panel_flowdash.ui.node_card import port_tops

        height = card_height(*ports)
        tops_in, tops_out = port_tops(*ports)
        all_tops = [*tops_in, *tops_out]
        assert all(44 + 11 <= o <= height - 34 - 11 for o in all_tops)
        assert all(b - a == 22 for a, b in itertools.pairwise(all_tops))

    async def test_labels_types_and_required_marker(self, editor):
        table = editor.add_component(TABLE)
        card = _card(editor, table)
        markup = card.__panel__().object
        assert card.title == "Table"
        assert len(card.inputs) == 1
        assert card.inputs[0]["name"] == "rows"
        assert card.inputs[0]["label"] == "Rows"
        assert card.inputs[0]["type"] == "DataFrame"
        assert card.inputs[0]["required"] is True
        assert card.inputs[0]["missing"] is True
        # Names only on rows; type is in the handle's tooltip and colour, missing required is a ring.
        assert 'data-port="rows"' in markup
        assert "DataFrame" in card.handle_layout()[0]["in:rows"]["tooltip"]
        assert 'class="fd-required"' not in markup
        assert 'class="fd-type"' not in markup
        handles, _ = card.handle_layout()
        assert handles["in:rows"]["missing"] is True
        assert card.__panel__().width == CARD_WIDTH
        assert card.__panel__().height == card_height(1, 0)

    async def test_node_shows_card_and_tile_shows_live_view(self, editor):
        table = editor.add_component(TABLE)
        node = next(n for n in editor._flow.nodes if n["id"] == table)
        assert isinstance(node["view"], NodeCard)
        assert editor._tile_objects[0] is not node["view"]
        assert not isinstance(editor._tile_objects[0], NodeCard)

    async def test_summary_follows_output(self, editor):
        src = editor.add_component(ROWS)
        card = _card(editor, src)
        assert card.summary == "3 rows, 2 columns"
        editor._component_instances[src].size = 1200
        assert card.summary == "1,200 rows, 2 columns"

    async def test_view_waits_then_summarizes_its_input(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        card = _card(editor, table)
        assert (card.status, card.status_detail) == ("waiting", "Needs Rows")
        editor.connect(src, "rows", table, "rows")
        assert card.status == "ok"
        assert card.summary == "Showing 3 rows, 2 columns"

    async def test_widget_summary_is_its_value(self):
        editor = FlowDash({}, notifications=False)
        select = editor.add_component("Widgets/Select", config={"default_options": ["A", "B"]})
        card = _card(editor, select)
        assert card.summary == "selected: A"
        editor._tile_objects[0].value = "B"
        assert card.summary == "selected: B"

    @pytest.mark.failures
    async def test_failed_input_marks_the_card(self):
        editor = FlowDash(FAILING_COMPONENTS, notifications=False, propagate_failures=True)
        src, dst = editor.add_component("Demo/inverse"), editor.add_component("Demo/inverse")
        editor.connect(src, "inverse", dst, "value")
        editor.graph.get_state(src).value = 4
        editor.graph.get_state(src).value = 0
        assert _card(editor, dst).status == "failed"
        assert _card(editor, src).status == "failed"

    async def test_placeholder_card(self):
        card = placeholder_card(Placeholder("missing", "Gone/widget", "Not available."))
        assert (card.status, card.title, card.summary) == (
            "unavailable",
            "Gone/widget",
            "Not available.",
        )
        assert card.inputs == card.outputs == []

    @pytest.mark.parametrize(
        ("value", "text"),
        [
            (None, "No value yet"),
            (pd.DataFrame({"a": [1, 2]}), "2 rows, 1 column"),
            (["A", "B"], "A, B"),
            (list(range(10)), "10 items"),
            ({"a": 1}, "1 entry"),
            ({"a": 1, "b": 2}, "2 entries"),
            ("x" * 80, "x" * 59 + "…"),
        ],
    )
    async def test_summarize_value(self, value, text):
        assert summarize_value(value) == text

    async def test_cards_release_their_watchers_with_the_component(self, editor):
        src = editor.add_component(ROWS)
        state = editor.graph.get_state(src)
        card = _card(editor, src)
        editor.remove_component(src)
        state.rows = pd.DataFrame({"a": [1]})
        assert card.summary == "3 rows, 2 columns"


class TestCanvasOptions:
    async def test_config_is_edited_in_the_inspector_not_on_the_node(self, editor):
        node_id = editor.add_component(CUSTOM)
        assert editor._flow.editor_mode == "side"
        assert editor._flow.node_editors == {}
        # ReactFlow builds a node's editor once the node is selected.
        select_on_canvas(editor._flow, node_id=node_id)
        assert editor._flow._node_editors == {node_id: None}
        assert editor._flow._selected_editor is None

    async def test_popups_open_on_click(self, editor):
        assert editor.popup_trigger == editor._flow.popup_trigger == "click"

    async def test_color_mode_follows_the_page_theme(self, editor):
        editor._status_bar.issues_button.dark_theme = True
        assert editor._flow.color_mode == "dark"
        editor._status_bar.issues_button.dark_theme = False
        assert editor._flow.color_mode == "light"

    async def test_edge_click_leaves_the_value_to_the_inspector(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        editor.connect(src, "rows", table, "rows")
        edge_id = editor._flow.edges[0]["id"]
        editor._on_edge_clicked({"edge_id": edge_id, "position": {"x": 1, "y": 1}}, editor._flow)
        assert editor._flow._value_popup is None


class TestInspector:
    async def test_shown_in_every_tab_while_editing(self, editor):
        assert editor._inspector.visible and editor._status_bar.visible
        editor.mode = "dashboard"
        # The status bar stays and describes the tile grid in the Layout tab.
        assert editor._inspector.visible and editor._status_bar.visible
        editor.preview = True
        assert not editor._inspector.visible
        editor.preview = False
        editor.mode = "wiring"
        editor.editable = False
        assert not editor._inspector.visible and not editor._status_bar.visible

    async def test_edit_opens_one_summary_and_keeps_it_across_modes(self, editor):
        editor.editable = False
        table = editor.add_component(TABLE)
        body = editor._inspector._body
        changes = []
        body.param.watch(lambda event: changes.append(event.new), "objects")

        editor._start_edit("layout")
        editor.mode = "wiring"

        assert len(changes) == 1
        (issues,) = body.select(IssueList)
        issues._handle_msg({"type": "issue", "index": 0})
        assert editor._flow.selection["nodes"] == [table]

    async def test_summary_without_a_selection(self, editor):
        editor.add_component(TABLE)
        texts = _texts(editor._inspector._body)
        assert "Untitled dashboard" in texts
        assert "1 component, 0 connections" in texts
        (issues,) = pn.Column(*editor._inspector._body).select(IssueList)
        assert issues.issues == [
            {"label": "Table: Needs Rows", "severity": "warning", "target": True}
        ]
        assert issues.more == 0

    async def test_issues_past_the_limit_are_counted_and_each_opens_its_own(self, editor):
        for _ in range(_MAX_ISSUES + 2):
            editor.add_component(TABLE)
        (view,) = pn.Column(*editor._inspector._body).select(IssueList)
        assert len(view.issues) == _MAX_ISSUES
        assert view.more == 2

        view._handle_msg({"type": "issue", "index": 5})

        assert editor._flow.selection == {
            "nodes": [canvas_issues(editor)[5].instance_id],
            "edges": [],
        }

    async def test_selecting_a_node_does_not_query_the_palette(self, editor):
        table = editor.add_component(TABLE)
        checked = []
        editor.refuse_placement = checked.append
        assert checked
        checked.clear()

        select_on_canvas(editor._flow, node_id=table)

        assert editor._inspector._shown == ("node", table)
        assert checked == []

    async def test_node_frame_follows_selection_and_releases_previous_node(self, editor):
        table = editor.add_component(TABLE, description="Table description")
        source = editor.add_component(ROWS, description="Source description")
        inspector = editor._inspector
        select_on_canvas(editor._flow, node_id=table)
        header, tabs = inspector._body
        state = editor.graph.get_state(source)
        watchers = list(state.param.watchers["rows"]["value"])

        select_on_canvas(editor._flow, node_id=source)
        assert len(state.param.watchers["rows"]["value"]) > len(watchers)
        assert list(inspector._body) == [header, tabs]
        field = next(
            w
            for w in header.select(pn.ui.TextInput)
            if "fd-inspector-description" in w.css_classes
        )
        assert field.value == "Source description"
        field.value = "Changed source"

        select_on_canvas(editor._flow, node_id=table)
        assert state.param.watchers["rows"]["value"] == watchers
        assert list(inspector._body) == [header, tabs]
        assert field.value == "Table description"
        field.value = "Changed table"
        assert editor.node_description(source) == "Changed source"
        assert editor.node_description(table) == "Changed table"

    @pytest.mark.parametrize("field_type", [CodeField, SpecEditor])
    def test_unsent_text_in_settings_follows_selection(self, field_type, monkeypatch):
        editor = FlowDash(SPEC_COMPONENTS, notifications=False)
        monkeypatch.setattr(editor, "_code_panel_allowed", lambda: False)
        node = editor.add_component("D/both")
        other = editor.add_component("D/frame")
        inspector = editor._inspector
        select_on_canvas(editor._flow, node_id=node)
        (field,) = inspector._body.select(field_type)
        assert not inspector.has_unsent_text()
        if field_type is CodeField:
            field._large.value_input = "SELECT 2"
        else:
            field.editor.value_input = "{}"
        assert inspector.has_unsent_text()
        select_on_canvas(editor._flow, node_id=other)
        assert not inspector.has_unsent_text()

    @pytest.mark.parametrize("leave", ["discard", "select", "close", "code"])
    def test_unsent_spec_text_only_counts_while_mounted(self, leave):
        editor = FlowDash(SPEC_COMPONENTS, notifications=False, store=MemoryAssetStore())
        editor.new_dashboard("Charts")
        node = editor.add_component("D/plain")
        other = editor.add_component("D/both" if leave == "code" else "D/frame")
        editor.save()
        inspector = editor._inspector
        bar = editor._dashboard_bar
        assert editor.open_code_panel(node)
        panel = editor.code_panel
        panel.run_on_change = False
        panel.view_toggle.value = "json"
        assert not inspector.has_unsent_text()
        panel.spec_editor.editor.value_input = '{"title":'
        assert inspector.has_unsent_text()
        assert not bar.save_button.disabled
        if leave == "discard":
            bar.discard()
            assert not editor.dirty and not panel.has_drafts
            assert bar.save_button.disabled
        elif leave == "close":
            editor.close_code_panel()
        elif leave == "code":
            assert editor.open_code_panel(other, "sql")
        else:
            select_on_canvas(editor._flow, node_id=other)
        assert not inspector.has_unsent_text()
        if leave in ("close", "code"):
            assert panel.has_drafts and not bar.save_button.disabled
            editor.drop_code_drafts()
            assert bar.save_button.disabled

    def test_bottom_tabs_follow_selection_and_catch_up_after_redocking(self):
        editor = FlowDash(SPEC_COMPONENTS, notifications=False)
        chart = editor.add_component("D/plain")
        frame = editor.add_component("D/frame")
        inspector = editor._inspector
        select_on_canvas(editor._flow, node_id=chart)
        header = inspector._header
        menu = header.tab_menu
        inspector.toggle_dock()
        menu.active = 3
        assert header.tabs.active == 3 and inspector._tab_labels[3] == "Tile"
        for node, count in [(frame, 3), (chart, 4)]:
            select_on_canvas(editor._flow, node_id=node)
            assert len(menu.items) == count
            assert menu.items == inspector._tab_labels
            assert menu.active == header.tabs.active
        inspector.toggle_dock()
        changes = []
        menu.param.watch(lambda *events: changes.extend(events), ["items", "active"])
        select_on_canvas(editor._flow, node_id=frame)
        inspector.open_tab(frame, "Tile")
        assert not changes
        inspector.toggle_dock()
        assert menu.items == inspector._tab_labels
        assert menu.active == header.tabs.active == 2

    def test_switching_provenance_does_not_hide_the_chip(self, editor, monkeypatch):
        first, second, third = (editor.add_component(TABLE) for _ in range(3))
        labels = {node: (Provenance(node), node) for node in (first, second)}
        monkeypatch.setattr(editor, "node_provenance", labels.get)
        select_on_canvas(editor._flow, node_id=first)
        row = editor._inspector._header.provenance
        changes = []
        row.param.watch(lambda event: changes.append(event.new), "visible")
        select_on_canvas(editor._flow, node_id=second)
        assert row.visible and row[0].label == second
        assert changes == []
        select_on_canvas(editor._flow, node_id=third)
        assert not row.visible

    def test_tile_activation_after_node_removal(self, editor, monkeypatch):
        node = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=node)
        inspector = editor._inspector
        monkeypatch.setattr(inspector, "_item", lambda _: None)
        inspector.open_tab(node, "Tile")
        assert inspector.tile_options is None

    async def test_tile_options_built_once_on_first_activation(self, editor):
        node = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=node)
        inspector = editor._inspector
        assert inspector.tile_options is None
        inspector.open_tab(node, "Tile")
        options = inspector.tile_options
        assert options.instance_id == node
        inspector.open_tab(node, "Settings")
        inspector.open_tab(node, "Tile")
        assert inspector.tile_options is options

    async def test_selecting_a_node_shows_its_config(self, editor):
        table = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=table)
        body = editor._inspector._body
        texts = _texts(body)
        assert "Table" in texts
        # Description lives in the inline info icon tooltip, not a body paragraph.
        assert "Shows rows." not in texts
        assert "Configuration" not in texts
        info_tips = [
            obj
            for obj in pn.Column(*body).select(pn.viewable.Viewable)
            if "fd-inspector-info" in getattr(obj, "css_classes", [])
        ]
        assert len(info_tips) == 1 and info_tips[0].description == "Shows rows."
        form = next(iter(pn.Column(*body).select(pn.Param)))
        assert form.object is editor.graph.get_config_state(table)
        assert [n for n in form._widgets if n != "_title"] == ["title", "page_size"]

    async def test_editing_config_updates_the_component(self, editor):
        table = editor.add_component(TABLE)
        editor.dirty = False
        select_on_canvas(editor._flow, node_id=table)
        form = next(iter(pn.Column(*editor._inspector._body).select(pn.Param)))
        form._widgets["title"].value = "Capacity"
        assert editor._component_instances[table].title == "Capacity"
        assert editor._tile_items[0]["config"] == {"title": "Capacity"}
        assert editor.dirty
        assert editor.to_model().items[0].config == {"title": "Capacity"}

    async def test_custom_config_editor(self, editor):
        custom = editor.add_component(CUSTOM)
        select_on_canvas(editor._flow, node_id=custom)
        button = next(iter(pn.ui.Column(*editor._inspector._body).select(pn.ui.Button)))
        assert button.label == "custom Mine"
        button.clicks += 1
        assert editor._component_instances[custom].title == "From custom"
        assert editor._tile_items[0]["config"] == {"title": "From custom"}

    async def test_status_and_data_follow_the_component(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=table)
        assert editor._inspector._header.status_dot.title == "Needs Rows"
        assert editor._inspector._status_info == ("Needs Rows", "warning")
        editor.connect(src, "rows", table, "rows")
        editor._inspector._node_tabs.active = editor._inspector._tab_labels.index("Data")
        assert editor._inspector._header.status_dot.title == "Up to date"
        assert editor._inspector._status_info == ("Up to date", "success")
        assert "3 rows \u00d7 2 columns" in _texts(editor._inspector._data_column)

    async def test_wired_inputs_list_source_and_transform(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        editor.connect(src, "rows", table, "rows", [{"op": "head", "n": 2}])
        select_on_canvas(editor._flow, node_id=table)
        inputs = editor._inspector._inputs
        assert inputs.connected == "1 of 1 connected"
        (row,) = inputs.rows
        assert row["wired"] and row["origin"].startswith("from Rows, rows, with transform")
        summary = row["summary"]
        assert "2 rows \u00d7 2" in summary
        assert "<code>a</code>" in summary and "<code>b</code>" in summary

    async def test_remove_from_dashboard(self, editor):
        table = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=table)
        body = pn.Column(*editor._inspector._body)
        # Remove lives only in the overflow menu, never as a separate button.
        assert not [
            b
            for b in body.select(pn.viewable.Viewable)
            if getattr(b, "label", None) == "Remove from dashboard"
        ]
        menu = _menu(body)
        labels = [item["label"] for item in menu.items if item]
        assert labels == ["Duplicate", "Remove from dashboard"]
        editor._inspector._on_node_menu(table, menu.items[-1])
        assert editor._tile_items == []
        assert editor._flow.nodes == []
        assert "0 components, 0 connections" in _texts(editor._inspector._body)

    async def test_duplicate_from_menu(self, editor):
        table = editor.add_component(TABLE, config={"title": "Original"})
        select_on_canvas(editor._flow, node_id=table)
        menu = _menu(pn.ui.Column(*editor._inspector._body))
        dup_item = next(item for item in menu.items if item["action"] == "duplicate")
        editor._inspector._on_node_menu(table, dup_item)
        assert len(editor._tile_items) == 2
        copy_id = next(i["instance_id"] for i in editor._tile_items if i["instance_id"] != table)
        assert editor._component_instances[copy_id].title == "Original"
        assert editor._flow.selection == {"nodes": [copy_id], "edges": []}

    async def test_a_copy_is_named_after_the_original_and_keeps_its_tile_size(self, editor):
        from panel_flowdash.ui.tile_layout import tile_entry, update_tile

        table = editor.add_component(TABLE, instance_id="by_state")
        update_tile(editor, table, width=50.0, height=400)
        editor._inspector._duplicate_component(table)
        editor._inspector._duplicate_component(table)
        ids = [i["instance_id"] for i in editor._tile_items]
        assert ids == ["by_state", "by_state_copy", "by_state_copy_2"]
        entry = tile_entry(editor, "by_state_copy")
        assert (entry["width"], entry["height"]) == (50.0, 400)

    async def test_history_tab_only_when_agent_made(self, editor):
        from panel_flowdash.turns import agent_edits

        with agent_edits(run="r1", question="Add table"):
            made = editor.add_component(TABLE, instance_id="agent_table")
        select_on_canvas(editor._flow, node_id=made)
        body = pn.Column(*editor._inspector._body)
        assert not [
            b
            for b in body.select(pn.viewable.Viewable)
            if getattr(b, "label", None) == "How was this made?"
        ]
        menu = _menu(body)
        assert [item["label"] for item in menu.items if item] == [
            "Duplicate",
            "Remove from dashboard",
        ]
        assert editor._inspector._tab_labels == ["Settings", "Data", "Tile", "History"]
        mine = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=mine)
        assert editor._inspector._tab_labels == ["Settings", "Data", "Tile"]

    async def test_summarize_input_html_for_a_table_without_dtypes(self):
        from panel_flowdash.ui.inspector import summarize_input_html

        class Grid:
            shape = (3, 2)
            columns = ("a", "b")

            def head(self, n=5):
                return self

        html = summarize_input_html(Grid())
        assert "3 rows" in html and "<code>a</code>" in html and "<code>b</code>" in html

    async def test_summarize_input_html_for_rich_types(self, monkeypatch):
        from panel_flowdash import port_types
        from panel_flowdash.port_types import register_port_type
        from panel_flowdash.ui.inspector import summarize_input_html

        monkeypatch.setattr(port_types, "_COLUMN_READERS", dict(port_types._COLUMN_READERS))
        monkeypatch.setattr(port_types, "_ALIASES", dict(port_types._ALIASES))
        monkeypatch.setattr(
            port_types, "_SUPERTYPES", {k: set(v) for k, v in port_types._SUPERTYPES.items()}
        )

        class LazyPipe:
            def __init__(self, cols):
                self._cols = cols

            def __repr__(self):
                return "<LazyPipe object at 0x1234>"

        class DuckSource:
            def __init__(self):
                self.tables = {"turbines": "SELECT 1", "state_population": "SELECT 2"}

            def get_tables(self):
                raise AssertionError("listing the tables may query the source")

        class OpaqueVal:
            def __repr__(self):
                return "<OpaqueVal object at 0xdead>"

            def __flowdash_preview__(self):
                raise AssertionError("the inspector never calls a preview hook")

        register_port_type("test.lazy_pipe", columns=lambda v: v._cols)

        pipe_html = summarize_input_html(
            LazyPipe(["case_id", "t_state", "p_name", "t_cap"]), "test.lazy_pipe"
        )
        assert "4 columns" in pipe_html
        assert "<code>case_id</code>" in pipe_html
        assert "<LazyPipe" not in pipe_html

        src_html = summarize_input_html(DuckSource())
        assert "DuckSource" in src_html
        assert "<code>turbines</code>" in src_html
        assert "<code>state_population</code>" in src_html

        frame_html = summarize_input_html(pd.DataFrame({"x": [1, 2], "y": [3, 4]}))
        assert "2 rows \u00d7 2" in frame_html and "<code>x</code>" in frame_html

        chips_html = summarize_input_html(["TX", "IA", "OK"])
        assert chips_html.count('class="fd-inp-chip"') == 3
        assert ">TX<" in chips_html and ">IA<" in chips_html and ">OK<" in chips_html

        opaque_html = summarize_input_html(OpaqueVal())
        assert "OpaqueVal" in opaque_html and "0xdead" not in opaque_html

        xss_html = summarize_input_html(["<img src=x onerror=alert(1)>"])
        assert "<img" not in xss_html and "&lt;img" in xss_html

    async def test_the_input_summary_follows_the_upstream_value(self, editor):
        src = editor.add_component(ROWS)
        table = editor.add_component(TABLE)
        editor.connect(src, "rows", table, "rows")
        select_on_canvas(editor._flow, node_id=table)
        inputs = editor._inspector._inputs
        assert "3 rows" in inputs.rows[0]["summary"]
        editor._component_instances[src].size = 5
        assert "5 rows \u00d7 2" in inputs.rows[0]["summary"]

    async def test_tile_settings_change_the_saved_layout(self, editor):
        table = editor.add_component(TABLE)
        select_on_canvas(editor._flow, node_id=table)
        editor._inspector.open_tab(table, "Tile")
        options = editor._inspector.tile_options
        show, width, height = options.show_switch, options.width_select, options.height_select
        assert height.value == 300
        assert "Half (6/12)" in width.options and "5/12" in width.options
        show.value = False
        width.value = 6
        height.value = 400
        entry = editor.to_model().tile_layout[0]
        assert (entry["visible"], entry["width"], entry["height"]) == (False, 50.0, 400)
        width.value = "auto"
        assert "width" not in editor.to_model().tile_layout[0]

    async def test_edge_selection_hook(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        editor.connect(src, "rows", table, "rows")
        edge_id = editor._flow.edges[0]["id"]
        select_on_canvas(editor._flow, edge_id=edge_id)
        texts = _texts(editor._inspector._body)
        assert "Rows to Table" in texts
        assert escape_markdown("In: 3 rows, 2 columns") in texts

    async def test_edge_view_can_be_replaced(self, editor):
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        editor.connect(src, "rows", table, "rows")
        marker = pn.pane.Markdown("edge editor")
        editor._inspector._edge_view = lambda edge_id: [marker]
        select_on_canvas(editor._flow, edge_id=editor._flow.edges[0]["id"])
        assert editor._inspector._body.objects == [marker]

    async def test_collapse(self, editor):
        inspector = editor._inspector
        inspector.collapse_button.clicks += 1
        assert inspector.collapsed and inspector.current_width < 60
        inspector.expand_button.clicks += 1
        assert not inspector.collapsed and inspector.current_width == 360
        inspector.width = 480
        assert inspector.__panel__().styles["width"] == "480px"

    async def test_placeholder_selection(self, editor):
        editor.load_model(
            AssetModel(
                asset_id="d",
                user_id="u",
                title="Kept",
                items=[AssetItem(instance_id="gone", component_id="Gone/widget", x=0, y=0)],
            )
        )
        node = editor.add_component(ROWS)
        inspector = editor._inspector
        state = editor.graph.get_state(node)
        watchers = list(state.param.watchers["rows"]["value"])
        select_on_canvas(editor._flow, node_id=node)
        assert inspector._header.tabs is not None
        select_on_canvas(editor._flow, node_id="gone")
        placeholder = inspector._header
        assert placeholder.tabs is None
        assert state.param.watchers["rows"]["value"] == watchers
        for item in (None, {}, {"action": "description"}):
            placeholder._choose(item)
        texts = _texts(editor._inspector._body)
        assert "Gone/widget" in texts
        menu = _menu(pn.ui.Column(*editor._inspector._body))
        assert [item["label"] for item in menu.items if item] == ["Remove from dashboard"]
        select_on_canvas(editor._flow, node_id=node)
        assert inspector._header is not placeholder
        assert inspector._header.tabs is inspector._node_tabs is not None

    @pytest.mark.parametrize("component_id", ["Gone/widget", SELECTOR])
    async def test_placeholder_node_and_tile_are_separate_views(self, component_id):
        # A Panel object rendered in two places at once blanks the page in the
        # browser ("reference ... isn't known"); a restricted component is locked.
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            authorize_component=lambda entry: entry.app_id != SELECTOR,
        )
        editor.load_model(
            AssetModel(
                asset_id="d",
                user_id="u",
                title="Kept",
                items=[AssetItem(instance_id="p", component_id=component_id, x=0, y=0)],
            )
        )
        (item,) = editor._tile_items
        assert item["placeholder"].private == (component_id == SELECTOR)
        (node,) = editor._flow.nodes
        (tile,) = editor._tile_objects
        assert node["view"] is not tile
        assert all(view is not node["view"] for view in tile.select())


class TestStatusBar:
    async def test_counts_and_issues(self, editor):
        bar = editor._status_bar
        assert bar.issues_button.label == "All outputs up to date"
        src, table = editor.add_component(ROWS), editor.add_component(TABLE)
        assert bar.counts.object == "2 components, 0 connections"
        assert bar.issues_button.label == "1 issue: Table"
        assert bar.issues_button.color == "warning"
        editor.connect(src, "rows", table, "rows")
        assert bar.counts.object == "2 components, 1 connection"
        assert bar.issues_button.label == "All outputs up to date"

    async def test_clicking_the_issues_selects_the_first(self, editor):
        editor.add_component(ROWS)
        table = editor.add_component(TABLE)
        editor._status_bar.issues_button.clicks += 1
        assert editor._flow.selection == {"nodes": [table], "edges": []}
        assert next(n for n in editor._flow.nodes if n["id"] == table)["selected"]
        assert editor._inspector._shown == ("node", table)

    async def test_issues_list_unresolved_edges(self):
        editor = FlowDash(COMPONENTS, notifications=False)
        a, b = editor.add_component(SELECTOR), editor.add_component(CHART)
        editor.connect(a, "ticker", b, "ticker")
        issues = canvas_issues(editor)
        assert [(i.instance_id, i.status) for i in issues] == [(b, "waiting")]

    async def test_zoom(self, editor):
        editor._flow.viewport = {"x": 0, "y": 0, "zoom": 0.75}
        assert editor._status_bar.zoom.object == "Zoom 75%"

    async def test_minimap_is_off_until_toggled(self, editor):
        toggle = editor._status_bar.minimap_toggle
        assert not editor._flow.show_minimap
        assert not toggle.value
        toggle.value = True
        assert editor._flow.show_minimap
        editor._flow.show_minimap = False
        assert not toggle.value
