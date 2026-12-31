"""Tests for the framed dashboard tiles, their failed and waiting states and the inspect sheet."""

import io
import logging

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.agent.preview import node_health, output_failures, preview_editor, sample_value
from panel_flowdash.asset_store import AssetItem, AssetModel
from panel_flowdash.dataflow_engine import exception_text
from panel_flowdash.editor import FlowDash
from panel_flowdash.failure_overlay import (
    RESTRICTED_TEXT,
    FailureMessage,
    FailureOverlay,
    is_restricted,
    restricted_placeholder,
    with_failure_overlay,
)
from panel_flowdash.ui.health import DashboardHealth
from panel_flowdash.ui.inspect_sheet import (
    MAX_COLUMNS,
    MAX_ROWS,
    SHEET_WIDTH,
    dataframe_preview,
    describe_value,
    python_literal,
    reserve_space,
    short_dtype,
)
from panel_flowdash.ui.inspector import value_preview
from panel_flowdash.ui.inspector_slot import InspectorSlot
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.ui.tile import VIEW_HEADING_CLASS, Tile
from panel_flowdash.ui.tile_layout import TILE_GUTTER
from panel_flowdash.ui.waiting import WaitingPlaceholder, join_labels
from panel_flowdash.value_text import RESTRICTED_ERROR_TEXT

FRAME = pd.DataFrame({f"c{i}": range(40) for i in range(12)}).assign(
    name=[f"n{i}" for i in range(40)]
)


@register(
    page=False,
    component=True,
    title="Source",
    description="Loads the frame.\n\nMore detail nobody needs on a tile.",
)
class Source(Viewer):
    rows = param.Integer(default=40)

    @param.output(param.DataFrame)
    @param.depends("rows")
    def frame(self):
        return FRAME.head(self.rows)

    def __panel__(self):
        return pn.pane.Markdown("source tile")


@register(page=False, component=True, title="Table", config=["title"])
class Table(Viewer):
    frame = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )

    title = param.String(default="")

    @param.output(param.Integer)
    @param.depends("frame")
    def count(self):
        return None if self.frame is None else len(self.frame)

    def __panel__(self):
        return pn.pane.Markdown("table tile")


@register(page=False, component=True, title="Inverse")
class Inverse(Viewer):
    value = param.Number(default=1)

    @param.output(param.Number)
    @param.depends("value")
    def inverse(self):
        return 1 / self.value

    def __panel__(self):
        return pn.pane.Markdown(str(self.value))


@register(page=False, component=True, title="Fleet age")
class Guarded(Viewer):
    allowed = param.Boolean(default=True)

    @param.output(param.Number)
    @param.depends("allowed")
    def age(self):
        if not self.allowed:
            raise PermissionError("You do not have permission to access metric 'fleet_age'.")
        return 12.0

    def __panel__(self):
        return pn.pane.Markdown("guarded")


@register(page=False, component=True, title="Refusing view")
class RefusingView(Viewer):
    """Draws once, then refuses, as a view that checks access when it is shown again."""

    def __panel__(self):
        if not getattr(self, "_drawn", False):
            self._drawn = True
            return pn.pane.Markdown("salaries")
        raise PermissionError("You do not have permission to access table 'salaries'.")


@register(page=False, component=True, title="Chart", config=["spec"])
class Chart(Viewer):
    spec = param.Dict(default={})

    def __panel__(self):
        return pn.pane.Markdown("chart tile")


@register(page=False, component=True, title="Vega-Lite view", config=["debounce"])
class SpecView(Viewer):
    """A view whose spec is a parameter of its own, outside its config, as Lumen's are."""

    spec = param.Dict(default={})
    debounce = param.Integer(default=0)

    def __panel__(self):
        return pn.pane.Markdown("spec view tile")


COMPONENTS = {"Test/source": Source, "Test/table": Table, "Test/inverse": Inverse}


@pytest.fixture
def editor():
    return FlowDash(
        COMPONENTS, notifications=False, include_builtin_components=False, inspect_outputs=True
    )


def _texts(viewable):
    return [str(pane.object) for pane in viewable.select(pn.pane.base.PaneBase)]


def _all_texts(viewable):
    return [
        str(obj.object)
        for obj in viewable.select()
        if isinstance(getattr(obj, "object", None), str)
    ]


def _view_tiles(editor):
    editor.editable = False
    return {tile.view: tile for tile in editor._tile_grid.objects}


class TestTileFrame:
    def test_view_mode_frames_every_tile_without_a_title_by_default(self, editor):
        editor.add_component("Test/source")
        editor.editable = False

        (tile,) = editor._tile_grid.objects
        assert isinstance(tile, Tile)
        assert tile.chrome
        assert "flowdash-tile-framed" in tile.css_classes
        assert "flowdash-tile-floating" in tile.css_classes
        assert not tile.titled

    def test_titles_are_opt_in_per_dashboard(self, editor):
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        editor.settings.tile_titles = True

        assert tile.titled
        assert tile.title == "Source"
        # The registry description says what the component is, not what the tile shows.
        assert not (tile.titled and tile.subtitle)
        assert "Loads the frame." not in (tile.title, tile.subtitle)
        assert "flowdash-tile-floating" not in tile.css_classes
        assert editor.dirty
        assert editor.to_model().settings["tile_titles"] is True

    def test_unframed_tiles_float_their_actions(self, editor):
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        editor.settings.tile_cards = False

        assert "flowdash-tile-framed" not in tile.css_classes
        assert "flowdash-tile-floating" in tile.css_classes
        assert tile.chrome and tile.inspectable
        assert tile.body_margin == [12, 12, 12, 12]

        editor.settings.tile_titles = True
        assert not tile.titled
        assert "flowdash-tile-floating" in tile.css_classes

        editor.settings.tile_cards = True
        assert "flowdash-tile-framed" in tile.css_classes
        assert "flowdash-tile-floating" not in tile.css_classes
        assert tile.titled

    def test_editor_default_applies_to_dashboards_without_the_setting(self):
        editor = FlowDash(
            COMPONENTS, notifications=False, include_builtin_components=False, tile_cards=False
        )
        assert editor.settings.tile_cards is False
        assert not editor.dirty
        editor.load_model(AssetModel(asset_id="a", user_id="u", title="A"))
        assert editor.settings.tile_cards is False
        editor.load_model(
            AssetModel(asset_id="b", user_id="u", title="B", settings={"tile_cards": True})
        )
        assert editor.settings.tile_cards is True

    def test_setting_is_offered_in_the_settings_form(self, editor):
        assert {"tile_cards", "tile_titles"} <= set(editor._settings_view._extra_form._widgets)

    def test_compact_rows_is_a_dashboard_setting(self):
        editor = FlowDash(notifications=False)
        editor.add_component("Widgets/KPI")
        (tile,) = _view_tiles(editor).values()
        assert not editor._tile_grid.compact_rows
        assert "compact_rows" in editor._settings_view._extra_form._widgets
        editor.settings.compact_rows = True
        assert editor._tile_grid.compact_rows
        assert tile.sizing_mode == "stretch_height"
        assert "max_width" not in editor._tile_grid.layout[0]
        assert "max_width" not in editor.layout[0]
        assert not tile.titled
        other = FlowDash(notifications=False)
        other.load_model(editor.to_model())
        assert other.settings.compact_rows
        other.load_model(AssetModel(asset_id="b", user_id="u", title="B"))
        assert not other.settings.compact_rows

    @pytest.mark.parametrize(
        ("sizing", "width", "natural"),
        [
            (None, None, True),
            ("fixed", 195, True),
            ("stretch_height", 190, True),
            ("stretch_width", None, False),
            ("scale_both", 180, False),
        ],
    )
    def test_compact_frame_follows_content_sizing(self, sizing, width, natural):
        @register(page=False, component=True)
        def output(config):
            return pn.pane.Markdown("42", sizing_mode=sizing, width=width)

        editor = FlowDash({"Test/output": output}, notifications=False, compact_rows=True)
        editor.add_component("Test/output")
        (tile,) = _view_tiles(editor).values()
        assert tile.sizing_mode == ("stretch_height" if natural else "stretch_both")
        assert all("max_width" not in entry for entry in editor.layout)

    @pytest.mark.parametrize("component", ["Text/Markdown", "Text/Notes", "Text/Heading"])
    def test_compact_text_has_no_synthetic_cap(self, component):
        editor = FlowDash(notifications=False, compact_rows=True)
        editor.add_component(component)
        (tile,) = _view_tiles(editor).values()
        assert tile.sizing_mode == "stretch_height"
        assert "max_width" not in editor._tile_grid.layout[0]

    def test_explicit_compact_limit_survives_saving_and_toggling(self):
        editor = FlowDash(notifications=False, editable=False, compact_rows=True)
        editor.import_dashboard("""\
flowdash: 1
title: Totals
nodes:
  a: {component: Widgets/KPI, position: [0, 0]}
layout:
  tiles:
  - {node: a, width: 100, max_width: 210}
""")
        assert editor._tile_grid.layout[0]["max_width"] == 210
        editor.settings.compact_rows = False
        assert editor.to_model().tile_layout[0]["max_width"] == 210

    def test_arranging_leaves_the_frame_to_the_grid(self, editor):
        instance_id = editor.add_component("Test/source")
        editor.mode = "dashboard"

        tile = editor._inspect_tiles[instance_id]
        assert not tile.chrome
        assert "flowdash-tile-framed" not in tile.css_classes

        editor.settings.tile_cards = False
        assert "flowdash-tile-floating" not in tile.css_classes

        editor.editable = False
        assert tile.chrome
        assert "flowdash-tile-floating" in tile.css_classes

    def test_title_follows_the_configured_title(self, editor):
        instance_id = editor.add_component("Test/table", {"title": "Top projects"})
        editor.settings.tile_titles = True
        tile = _view_tiles(editor)[editor._tile_objects[0]]
        assert tile.title == "Top projects"
        assert tile.label == "Top projects"

        editor.graph.get_config_state(instance_id).title = ""

        assert tile.title == "Table"

    def test_title_follows_the_charts_own_title(self):
        editor = FlowDash({"Test/chart": Chart}, notifications=False)
        instance_id = editor.add_component("Test/chart", {"spec": {"title": "Delays by month"}})
        editor.settings.tile_titles = True
        (tile,) = _view_tiles(editor).values()
        assert tile.title == "Delays by month"

        editor.graph.get_config_state(instance_id).spec = {"title": {"text": "Delays by day"}}
        assert tile.title == "Delays by day"

        editor.graph.get_config_state(instance_id).spec = {"mark": "bar"}
        assert tile.title == "Chart"

    def test_title_follows_a_spec_the_component_holds_itself(self):
        editor = FlowDash({"Test/view": SpecView}, notifications=False)
        instance_id = editor.add_component("Test/view", {"spec": {"title": "Delays"}})
        editor.settings.tile_titles = True
        (tile,) = _view_tiles(editor).values()
        assert tile.title == "Delays"

        editor._component_instances[instance_id].spec = {"title": "Delays by carrier"}
        assert tile.title == "Delays by carrier"

    def test_title_falls_back_to_the_nodes_name(self):
        editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
        editor.load_model(
            AssetModel(
                asset_id="d",
                user_id="u",
                title="D",
                items=[AssetItem(instance_id="busiest_routes", component_id="Test/source")],
                settings={"tile_titles": True},
            )
        )
        (tile,) = _view_tiles(editor).values()
        assert tile.title == "Busiest routes"

    def test_a_generated_id_is_never_the_title(self):
        editor = FlowDash({"chart": Chart}, notifications=False, include_builtin_components=False)
        instance_id = editor.add_component("chart")
        editor.settings.tile_titles = True
        (tile,) = _view_tiles(editor).values()
        assert instance_id.startswith("chart_")
        assert tile.title == editor._component_specs["chart"].title

    def test_a_kpi_tile_is_never_titled(self):
        editor = FlowDash(notifications=False)
        editor.add_component("Widgets/KPI", {"label": "Capacity"})
        editor.settings.tile_titles = True
        (tile,) = _view_tiles(editor).values()
        assert not tile.titled
        assert tile.compact

    def test_floating_notes_keep_room_above_the_view(self):
        tile = Tile(pn.pane.Markdown("rows"), title="Rows", label="Rows")
        assert tile.body_margin == [12, 12, 12, 12]

        tile.set_filters(hint="Not filtered by State")
        assert tile.body_margin == [32, 12, 12, 12]

        tile.set_style(framed=True, titled=True)
        assert tile.body_margin == [0, 12, 12, 12]

        tile.set_style(framed=True, titled=False)
        tile.set_chrome(False)
        assert tile.body_margin == [50, 12, 12, 12]

        tile.set_filters()
        assert tile.body_margin == [12, 12, 12, 12]

    def test_floating_notes_sit_beside_the_views_own_heading(self):
        heading = pn.Column(pn.pane.Markdown("Mix"), css_classes=[VIEW_HEADING_CLASS])
        tile = Tile(pn.Column(heading, pn.pane.Markdown("chart")), title="Mix", label="Mix")
        tile.set_filters(chips=[("f", "Country")])
        assert tile.body_margin == [12, 12, 12, 12]

        tile.set_chrome(False)
        assert tile.body_margin == [30, 12, 12, 12]

        tile.set_style(framed=True, titled=True)
        assert tile.body_margin == [0, 12, 12, 12]

    def test_a_view_without_a_heading_at_its_top_keeps_room_above_it(self):
        heading = pn.ui.Typography("Mix", css_classes=[VIEW_HEADING_CLASS])
        tile = Tile(pn.Column(pn.pane.Markdown("rows"), heading), title="Rows", label="Rows")
        tile.set_filters(hint="Not filtered by State")
        assert tile.body_margin == [32, 12, 12, 12]

        tile.set_view(pn.ui.Column(pn.Column(heading), pn.pane.Markdown("rows")))
        assert tile.body_margin == [12, 12, 12, 12]

        tile.set_view(pn.pane.Markdown("rows"))
        assert tile.body_margin == [32, 12, 12, 12]

    def test_a_gated_view_is_headed_by_the_heading_of_the_view_it_waits_to_show(self):
        heading = pn.Column(pn.pane.Markdown("Mix"), css_classes=[VIEW_HEADING_CLASS])
        view = pn.Column(heading, pn.pane.Markdown("chart"))
        gated = pn.Column(WaitingPlaceholder(), pn.Column(view, visible=False))
        tile = Tile(gated, title="Mix", label="Mix")
        tile.set_filters(chips=[("f", "Country")])
        assert tile.body_margin == [12, 12, 12, 12]

    def test_a_compact_tile_lets_its_notes_float_over_it(self):
        tile = Tile(pn.pane.Markdown("12"), title="KPI", label="KPI", compact=True)
        tile.set_filters(hint="Not filtered by State")
        assert bool(tile.notes)
        assert tile.body_margin == [12, 12, 12, 12]

    def test_actions_have_accessible_names(self, editor):
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        assert tile.label == "Source"

    def test_expand_moves_the_view_into_a_dialog_and_back(self, editor):
        editor.add_component("Test/source")
        view = editor._tile_objects[0]
        (tile,) = _view_tiles(editor).values()

        assert tile.dialog is None

        tile._handle_msg({"type": "expand"})

        assert tile.expanded and tile.dialog.open
        assert tile.dialog.objects == [view]
        assert tile.object is None

        tile.dialog.open = False

        assert not tile.expanded
        assert tile.object is view
        assert tile.dialog.objects == []

    def test_menu_never_repeats_a_visible_button(self, editor):
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        assert tile.inspectable and tile.chrome
        assert tile.menu == []

        editor.show_in_editor = lambda _: None

        assert [item["label"] for item in tile.menu] == ["Show in editor"]

    def test_inspect_button_opens_the_sheet(self, editor):
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        tile._on_inspect()

        assert editor._inspect_dialog.opened

    def test_no_inspect_action_without_outputs_to_inspect(self):
        editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        assert not tile.inspectable
        assert tile.chrome
        assert not tile.menu

    def test_restricted_placeholder_is_framed_under_its_own_title(self):
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            include_builtin_components=False,
            inspect_outputs=True,
            authorize_component=lambda entry: False,
        )
        editor.load_model(
            AssetModel(
                asset_id="d",
                user_id="u",
                title="D",
                items=[AssetItem(instance_id="s1", component_id="Test/source")],
            )
        )
        (tile,) = _view_tiles(editor).values()

        assert tile.title == "Restricted component"
        assert tile.label == "Restricted component"
        assert not tile.inspectable
        assert "Source" not in (tile.title, tile.subtitle)
        # Shown as data the viewer may not access is, not as a warning.
        assert "flowdash-restricted" in tile.view.css_classes
        texts = _all_texts(tile.view)
        assert "Restricted" in texts
        assert "You do not have access to this component." in texts
        assert not tile.view.select(pn.ui.Alert)

    def test_tile_carries_width_bounds_for_the_grid(self):
        @register(page=False, component=True, min_size={"width": 240}, max_size={"width": 800})
        def bounded(config):
            return pn.pane.Markdown("bounded")

        editor = FlowDash({"Test/bounded": bounded}, notifications=False)
        editor.add_component("Test/bounded")
        (tile,) = _view_tiles(editor).values()

        assert (tile.min_width, tile.max_width) == (240 + TILE_GUTTER, 800 + TILE_GUTTER)


class TestShowInEditor:
    def test_offered_only_in_view_mode_when_wired_and_not_read_only(self, editor):
        shown = []
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()
        assert "editor" not in [item["action"] for item in tile.menu]

        editor.show_in_editor = shown.append
        assert "editor" in [item["action"] for item in tile.menu]

        tile._on_menu({"label": "Show in editor", "action": "editor"})
        assert shown == [editor._tile_items[0]["instance_id"]]

        editor.read_only = True
        assert "editor" not in [item["action"] for item in tile.menu]

        editor.param.update(read_only=False, editable=True)
        assert "editor" not in [item["action"] for item in tile.menu]

    def test_hook_is_not_called_once_the_action_is_withdrawn(self, editor):
        shown = []
        editor.show_in_editor = shown.append
        editor.add_component("Test/source")
        (tile,) = _view_tiles(editor).values()

        editor.read_only = True
        tile._on_menu({"label": "Show in editor", "action": "editor"})

        assert shown == []


class TestWaitingState:
    def test_tile_says_what_it_needs_and_shows_a_waiting_chip(self, editor):
        source = editor.add_component("Test/source")
        target = editor.add_component("Test/table")
        tiles = _view_tiles(editor)
        tile = tiles[editor._tile_objects[1]]
        placeholder, body = tile.view
        assert isinstance(placeholder, WaitingPlaceholder)
        assert placeholder.visible and not body.visible
        assert placeholder.headline.object == "This tile needs Frame"
        assert "connected component" in placeholder.hint.object
        assert tile.status_color is not None and tile.status_label == "Waiting"

        editor.connect(source, "frame", target, "frame")

        assert not placeholder.visible and body.visible
        assert tile.status_color is None

    def test_registered_message_leads_and_names_the_input(self):
        placeholder = WaitingPlaceholder()
        placeholder.show(["Project"], "Pick a wind project to see its turbines")

        assert placeholder.headline.object == "Pick a wind project to see its turbines"
        assert placeholder.hint.object.startswith("This tile needs Project.")

    @pytest.mark.parametrize(
        ("labels", "text"),
        [(["A"], "A"), (["A", "B"], "A and B"), (["A", "B", "C"], "A, B and C")],
    )
    def test_labels_join_like_a_sentence(self, labels, text):
        assert join_labels(labels) == text


class TestFailureOverlay:
    def _failures(self, **failed):
        from panel_flowdash.dataflow_engine import InputFailures

        return InputFailures(failed=failed)

    def test_message_names_the_sources_and_keeps_details_behind_a_toggle(self):
        failures = self._failures()
        overlay = with_failure_overlay(
            pn.pane.Markdown("chart"),
            failures,
            lambda failed: FailureMessage(sources=["Quality Gate"], details="ValueError: too few"),
        )
        (scrim,) = [c for c in overlay.select(pn.Column) if "flowdash-failure" in c.css_classes]
        assert not scrim.visible

        failures.failed = {"filtered": object()}

        assert scrim.visible
        assert "This tile could not update" in _texts(scrim)
        assert overlay.summary.object == (
            "**Quality Gate** stopped the data, so this shows its last result."
        )
        assert overlay.details.object == escape_markdown("ValueError: too few")
        assert not overlay.details.visible

        overlay.details_toggle.clicks += 1
        assert overlay.details.visible
        assert overlay.details_toggle.label == "Hide details"

    def test_failure_controls_join_the_view_only_on_first_failure(self):
        failures = self._failures()
        overlay = with_failure_overlay(pn.ui.Markdown("chart"), failures, lambda f: next(iter(f)))
        action = pn.ui.Button(label="Retry")
        overlay.actions.append(action)
        scrim = overlay.objects[1]
        assert not scrim.objects

        failures.failed = {"first": object()}
        assert action in scrim.select(pn.ui.Button)
        details = overlay.details
        assert details.object == "first"

        failures.failed = {}
        assert not scrim.visible
        assert details.object == ""
        failures.failed = {"second": object()}
        assert scrim.visible
        assert overlay.details is details
        assert details.object == "second"
        assert scrim.select(pn.ui.Button).count(action) == 1

    def test_plain_string_descriptions_still_work(self):
        failures = self._failures(value=object())
        overlay = with_failure_overlay(pn.pane.Markdown("x"), failures, lambda failed: "boom")

        assert overlay.details.object == "boom"
        assert overlay.summary.object.startswith("An upstream step failed")

    @pytest.mark.parametrize(
        ("view_sizing", "expected"),
        [
            ({"sizing_mode": "stretch_width"}, {"sizing_mode": "stretch_both"}),
            ({"sizing_mode": "stretch_height"}, {"sizing_mode": "stretch_both"}),
            ({"sizing_mode": "stretch_both"}, {"sizing_mode": "stretch_both"}),
            (
                {"sizing_mode": "stretch_width", "height": 200},
                {"sizing_mode": "stretch_width", "height": 200},
            ),
            (
                {"sizing_mode": "stretch_width", "width": 300},
                {"sizing_mode": "stretch_both", "width": None, "min_width": 300},
            ),
            (
                {"sizing_mode": "stretch_height", "height": 200},
                {"sizing_mode": "stretch_both", "height": None, "min_height": 200},
            ),
            (
                {"sizing_mode": "stretch_both", "width": 300, "height": 200},
                {
                    "sizing_mode": "stretch_both",
                    "width": None,
                    "height": None,
                    "min_width": 300,
                    "min_height": 200,
                },
            ),
            ({"sizing_mode": "scale_width"}, {"sizing_mode": "scale_both"}),
            (
                {"sizing_mode": "scale_width", "height": 200},
                {"sizing_mode": "scale_width", "height": 200},
            ),
            (
                {"sizing_mode": "scale_width", "width": 300},
                {"sizing_mode": "scale_both", "width": None, "min_width": 300},
            ),
            (
                {"sizing_mode": "scale_height", "height": 200},
                {"sizing_mode": "scale_both", "height": None, "min_height": 200},
            ),
            (
                {"sizing_mode": "scale_both", "width": 300, "height": 200},
                {
                    "sizing_mode": "scale_both",
                    "width": None,
                    "height": None,
                    "min_width": 300,
                    "min_height": 200,
                },
            ),
            ({"width": 300, "height": 200}, {"sizing_mode": None, "width": 300, "height": 200}),
            ({}, {"sizing_mode": None}),
        ],
    )
    def test_takes_the_views_sizing_without_a_warning(self, view_sizing, expected, caplog):
        view = pn.ui.Markdown("x", sizing_mode=view_sizing.get("sizing_mode"))
        # Set afterwards, as a view may be sized once made, so Panel keeps them
        # as given rather than converting them itself.
        for axis in ("width", "height"):
            if axis in view_sizing:
                setattr(view, axis, view_sizing[axis])
        with caplog.at_level(logging.WARNING, logger="param"):
            overlay = with_failure_overlay(view, self._failures(), lambda failed: "")
            root = overlay.get_root()
        assert not [r for r in caplog.records if "FailureOverlay" in r.name]
        for name, value in expected.items():
            assert getattr(overlay, name) == value
        # The scrim stretches both ways, so only a fixed axis keeps the wrapper from doing so.
        fixed = {axis for axis in ("width", "height") if expected.get(axis)}
        prefix = (expected["sizing_mode"] or "stretch").partition("_")[0]
        assert (
            root.sizing_mode
            == {
                frozenset(): f"{prefix}_both",
                frozenset({"height"}): f"{prefix}_width",
                frozenset({"width", "height"}): None,
            }[frozenset(fixed)]
        )

    def test_keeps_view_and_overlay_as_its_objects(self):
        view = pn.pane.Markdown("x", height=120)
        overlay = with_failure_overlay(view, self._failures(), lambda failed: "")

        assert isinstance(overlay, FailureOverlay)
        assert overlay.objects[0] is view
        assert overlay.height == 120

    @pytest.mark.failures
    def test_failed_tile_names_the_upstream_component_and_offers_the_editor(self):
        shown = []
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            include_builtin_components=False,
            propagate_failures=True,
            show_in_editor=shown.append,
        )
        src = editor.add_component("Test/inverse")
        dst = editor.add_component("Test/inverse")
        editor.connect(src, "inverse", dst, "value")
        tile = _view_tiles(editor)[editor._tile_objects[1]]
        overlay = tile.view
        (button,) = overlay.actions

        editor.graph.get_state(src).value = 0

        assert tile.status_label == "Failed" and tile.status_color is not None
        assert overlay.summary.object.startswith("**Inverse** stopped the data")
        assert "ZeroDivisionError" in overlay.details.object
        assert button.visible
        button.clicks += 1
        assert shown == [dst]

        editor.graph.get_state(src).value = 2
        assert tile.status_color is None

    @pytest.mark.failures
    def test_editor_action_is_hidden_on_the_canvas(self):
        editor = FlowDash(
            COMPONENTS,
            notifications=False,
            include_builtin_components=False,
            propagate_failures=True,
            show_in_editor=lambda _: None,
        )
        editor.add_component("Test/inverse")
        overlay = editor._tile_objects[0]
        _view_tiles(editor)
        (button,) = overlay.actions
        assert button.visible

        editor.editable = True

        assert not button.visible


class TestRestricted:
    def _failure(self, exc):
        from panel_flowdash.dataflow_engine import InputFailure, InputFailures

        return InputFailures(
            failed={"value": InputFailure("src", "out", param.ReactiveError(exc))}
        )

    def test_a_permission_error_is_restricted_also_behind_another_error(self):
        assert is_restricted(PermissionError("no"))
        assert is_restricted(param.ReactiveError(PermissionError("no")))
        try:
            try:
                raise PermissionError("no")
            except PermissionError as exc:
                raise ValueError("The input failed") from exc
        except ValueError as wrapped:
            assert is_restricted(wrapped)
        assert not is_restricted(ValueError("no"))
        assert not is_restricted(None)

    def test_an_error_raised_with_its_context_suppressed_is_not_restricted(self):
        try:
            try:
                raise PermissionError("no")
            except PermissionError:
                raise ValueError("a bug") from None
        except ValueError as suppressed:
            assert not is_restricted(suppressed)
        try:
            try:
                raise PermissionError("no")
            except PermissionError:
                raise ValueError("a bug while handling it")  # noqa: B904
        except ValueError as unsuppressed:
            assert is_restricted(unsuppressed)

    def test_a_permission_error_of_the_os_is_not_restricted(self):
        assert not is_restricted(PermissionError(13, "Permission denied", "/etc/secret"))
        try:
            raise ValueError("could not read") from PermissionError(13, "Permission denied")
        except ValueError as wrapped:
            assert not is_restricted(wrapped)
        assert exception_text(PermissionError(13, "Permission denied")).startswith(
            "PermissionError"
        )

    def test_a_permission_error_with_a_status_code_for_an_errno_is_restricted(self):
        assert is_restricted(PermissionError(403, "Forbidden"))
        assert exception_text(PermissionError(403, "Forbidden")) == RESTRICTED_ERROR_TEXT

    def test_a_refusal_in_an_exception_group_is_restricted(self):
        group = ExceptionGroup("two failed", [ValueError("boom"), PermissionError("no")])
        assert is_restricted(group)
        nested = ExceptionGroup("outer", [ValueError("a"), ExceptionGroup("inner", [group])])
        assert is_restricted(nested)
        assert not is_restricted(ExceptionGroup("failed", [ValueError("boom")]))
        assert not is_restricted(
            ExceptionGroup("os", [PermissionError(13, "Permission denied", "/etc/secret")])
        )
        assert exception_text(group) == RESTRICTED_ERROR_TEXT

    def test_overlay_says_restricted_without_names_or_details(self):
        failures = self._failure(
            PermissionError("You do not have permission to access 'secret_table'.")
        )
        described = []
        overlay = with_failure_overlay(
            pn.pane.Markdown("chart"),
            failures,
            lambda failed: described.append(failed) or FailureMessage(["Secret metric"], "boom"),
        )
        (scrim,) = [c for c in overlay.select(pn.Column) if "flowdash-failure" in c.css_classes]

        assert scrim.visible
        assert "flowdash-restricted" in scrim.css_classes
        texts = " ".join(_texts(scrim))
        assert "Restricted" in texts
        assert overlay.summary.object == RESTRICTED_TEXT
        assert "Secret metric" not in texts and "permission" not in texts
        assert "secret_table" not in texts
        assert not overlay.details_toggle.visible and not overlay.actions.visible
        assert described == []

    def test_overlay_turns_back_to_a_failure(self):
        failures = self._failure(PermissionError("no"))
        overlay = with_failure_overlay(
            pn.pane.Markdown("chart"), failures, lambda failed: FailureMessage(["Inverse"], "boom")
        )
        failures.failed = {}
        failures.failed = self._failure(ValueError("boom")).failed

        (scrim,) = [c for c in overlay.select(pn.Column) if "flowdash-failure" in c.css_classes]
        assert "flowdash-restricted" not in scrim.css_classes
        assert "This tile could not update" in _texts(scrim)
        assert overlay.details_toggle.visible

    def test_placeholder(self):
        placeholder = restricted_placeholder(sizing_mode="fixed", height=100)
        assert placeholder.height == 100
        assert "Restricted" in _texts(placeholder)
        assert RESTRICTED_TEXT in _texts(placeholder)

    @pytest.mark.failures
    def test_a_tile_fed_by_a_refused_node_shows_restricted_without_a_failed_chip(self):
        editor = FlowDash(
            {**COMPONENTS, "Test/guarded": Guarded},
            notifications=False,
            include_builtin_components=False,
            propagate_failures=True,
        )
        src = editor.add_component("Test/guarded")
        dst = editor.add_component("Test/inverse")
        editor.connect(src, "age", dst, "value")
        tile = _view_tiles(editor)[editor._tile_objects[1]]
        overlay = tile.view

        editor.graph.get_state(src).allowed = False

        assert overlay.summary.object == RESTRICTED_TEXT
        assert "fleet_age" not in " ".join(_texts(overlay.objects[1]))
        assert tile.status_color is None

        editor.graph.get_state(src).allowed = True
        assert not overlay.objects[1].visible

    def _refused(self):
        editor = FlowDash(
            {**COMPONENTS, "Test/guarded": Guarded},
            notifications=False,
            include_builtin_components=False,
            propagate_failures=True,
        )
        src = editor.add_component("Test/guarded")
        dst = editor.add_component("Test/inverse")
        editor.connect(src, "age", dst, "value")
        editor.graph.get_state(src).allowed = False
        return editor, src, dst

    @pytest.mark.failures
    def test_the_agent_is_told_restricted_without_the_resource_name(self):
        editor, src, dst = self._refused()
        value = editor.graph.get_state(src).age

        assert output_failures(editor, src) == {"age": RESTRICTED_ERROR_TEXT}
        status, message = node_health(editor, dst)
        assert status == "failed" and RESTRICTED_ERROR_TEXT in message
        assert sample_value(value) == {"type": "failure", "error": RESTRICTED_ERROR_TEXT}
        previewed = str(preview_editor(editor, {src: "age", dst: "inverse"}))
        assert "fleet_age" not in previewed and "permission" not in previewed.lower()

    @pytest.mark.failures
    def test_the_inspector_and_port_popup_say_restricted_without_the_resource_name(self):
        editor, src, _ = self._refused()
        value = editor.graph.get_state(src).age

        for shown in [*value_preview(editor, value), editor._value_preview(value)]:
            texts = " ".join(_all_texts(shown)).replace("\\", "")
            assert RESTRICTED_ERROR_TEXT in texts
            assert "fleet_age" not in texts

    @pytest.mark.failures
    def test_a_restricted_tile_does_not_count_as_failed(self):
        editor, _, dst = self._refused()
        health = DashboardHealth(editor)
        health.track()

        assert health.failed == [] and health.origins == []
        assert health.status(dst) == "ok"
        assert "failed" not in health.summary()

    @pytest.mark.failures
    def test_the_code_panel_says_restricted_while_the_output_keeps_its_last_value(self):
        editor = FlowDash(
            {**COMPONENTS, "Test/guarded": Guarded},
            notifications=False,
            include_builtin_components=False,
        )
        src = editor.add_component("Test/guarded")
        editor.graph.get_state(src).allowed = False
        assert editor.open_code_panel(src)
        panel = editor.code_panel
        panel._show_result()

        assert panel._failed
        texts = " ".join(_all_texts(panel._result_body)).replace("\\", "")
        assert RESTRICTED_ERROR_TEXT in texts
        assert "fleet_age" not in texts and "PermissionError" not in texts

    def test_the_wiring_error_toast_says_restricted(self, monkeypatch):
        editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
        toasts = []
        monkeypatch.setattr(
            editor, "_notify", lambda severity, message, **_: toasts.append(message)
        )
        refusal = PermissionError("You do not have permission to access metric 'fleet_age'.")

        editor._on_wiring_error("a", "out", "b", "value", refusal)
        editor._on_wiring_error("a", "out", "b", "value", ValueError("bad value"))

        assert RESTRICTED_ERROR_TEXT in toasts[0] and "fleet_age" not in toasts[0]
        assert "bad value" in toasts[1]

    async def test_the_agent_preview_check_says_restricted_when_a_view_refuses(self):
        from panel_flowdash.agent import DashboardOps
        from panel_flowdash.agent.yaml_format import dashboard_to_dict

        editor = FlowDash(
            {**COMPONENTS, "Test/refusing": RefusingView},
            notifications=False,
            include_builtin_components=False,
        )
        ops = DashboardOps(editor)
        ops.add_node("Test/refusing", {}, name="secret")
        ops.add_node("Test/inverse", {}, name="inverse")

        problems = await ops.view_problems_async(dashboard_to_dict(editor), ["secret", "inverse"])

        assert problems == {"secret": RESTRICTED_ERROR_TEXT}


class TestInspectSheet:
    def _open(self, editor, instance_id):
        _view_tiles(editor)
        editor._inspect_tiles[instance_id]._on_inspect()
        return editor._inspect_dialog

    def test_dataframe_shows_shape_lineage_columns_and_first_rows_only(self, editor):
        source = editor.add_component("Test/source")
        target = editor.add_component("Test/table", {"title": "Projects"})
        editor.connect(source, "frame", target, "frame")
        editor.set_edge_transform(source, "frame", target, "frame", [{"op": "head", "n": 20}])

        sheet = self._open(editor, source)

        texts = _texts(sheet)
        assert sheet.opened
        assert "Computed" in texts
        assert "DataFrame" in texts
        assert "40 rows, 13 columns" in texts
        assert "Projects" in texts
        assert "+1 more" in texts
        (table,) = sheet.select(pn.pane.HTML)
        assert table.object.count("<tr>") == MAX_ROWS + 1
        assert table.object.count("</th>") == MAX_COLUMNS
        assert "First 10 rows and 8 of 13 columns" in texts

        target_sheet = self._open(editor, target)
        texts = _texts(target_sheet)
        assert any(text.startswith("Source, ") for text in texts)

    def test_sheet_reserves_its_width_while_it_is_a_column(self, editor):
        source = editor.add_component("Test/source")
        self._open(editor, source)
        # Only a column takes room from the page; an overlay or a sheet covers it.
        assert "flowdash-inspecting" not in editor._ask_row.css_classes
        editor._inspect_dialog.placement = "column"
        assert "flowdash-inspecting" in editor._ask_row.css_classes
        assert any("padding-right" in css for css in editor._ask_row.stylesheets)
        editor._inspect_dialog.placement = "overlay"
        assert "flowdash-inspecting" not in editor._ask_row.css_classes
        editor._inspect_dialog.placement = "column"

        editor._close_inspection_dialog()

        assert "flowdash-inspecting" not in editor._ask_row.css_classes
        assert not editor._inspect_dialog.opened

    def test_sheet_is_the_shells_inspector_at_the_windows_edge(self, editor):
        sheet = editor._inspect_dialog
        assert isinstance(sheet, InspectorSlot)
        assert (sheet.anchor, sheet.docked) == ("edge", False)

    def test_value_repr_replaces_the_dataframe_preview(self, editor):
        editor.value_repr = lambda value: f"custom {type(value).__name__}"
        source = editor.add_component("Test/source")

        sheet = self._open(editor, source)

        assert "custom DataFrame" in _texts(sheet)
        assert not sheet.select(pn.pane.HTML)

    def test_download_writes_the_whole_frame(self):
        preview = dataframe_preview(FRAME, "frame")
        (download,) = preview.select(pn.ui.FileDownload)

        data = download.callback()

        assert isinstance(data, io.StringIO)
        assert pd.read_csv(data).shape == FRAME.shape
        assert download.filename == "frame.csv"

    def test_copy_as_python_rebuilds_the_first_rows(self):
        frame = pd.DataFrame(
            {"x": [1.5, None], "when": pd.to_datetime(["2020-01-01", None]), "s": ["a", "b"]}
        )
        namespace = {}
        exec(python_literal(frame), namespace)

        pd.testing.assert_frame_equal(namespace["df"], frame, check_dtype=False)

    def test_duplicate_columns_preview_and_copy_as_python(self):
        frame = pd.DataFrame([[1, 2], [3, 4]], columns=["a", "a"])
        preview = dataframe_preview(frame, "dup")
        assert preview is not None
        namespace = {}
        exec(python_literal(frame), namespace)
        pd.testing.assert_frame_equal(namespace["df"], frame, check_dtype=False)

        empty = pd.DataFrame(columns=["a", "a"])
        namespace_empty = {}
        exec(python_literal(empty), namespace_empty)
        assert list(namespace_empty["df"].columns) == ["a", "a"]

    def test_copy_of_a_long_frame_is_truncated_and_says_so(self):
        source = python_literal(pd.DataFrame({"x": range(500)}))

        assert "# The first 50 of 500 rows" in source

    def test_describe_value(self):
        assert describe_value(None) == (None, None)
        assert describe_value(FRAME) == ("DataFrame", "40 rows, 13 columns")
        assert describe_value(FRAME["c0"]) == ("Series", "40 values")
        assert describe_value([1, 2]) == ("list", "2 items")
        assert describe_value(3) == ("int", None)

    def test_short_dtypes(self):
        frame = pd.DataFrame(
            {"f": [1.0], "i": [1], "b": [True], "s": ["x"], "t": pd.to_datetime(["2020"])}
        )
        assert [short_dtype(frame[c]) for c in frame] == [
            "float",
            "int",
            "bool",
            "str",
            "datetime",
        ]

    def test_reserve_space_adds_its_stylesheet_once(self):
        layout = pn.Column(styles={"overflow": "hidden"})
        reserve_space(layout, True)
        reserve_space(layout, False)
        reserve_space(layout, True)

        assert len(layout.stylesheets) == 1
        assert layout.styles == {
            "overflow": "hidden",
            "--fd-inspect-sheet-width": f"{SHEET_WIDTH}px",
        }
        assert layout.css_classes == ["flowdash-inspecting"]
