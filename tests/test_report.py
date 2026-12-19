"""Reports: the report key of the model and the YAML, its integrity, the derived report and live values."""

import json
import sqlite3
from contextlib import closing

import panel as pn
import param
import pytest
import yaml

from panel_flowdash import FlowDash, MemoryAssetStore, register
from panel_flowdash.agent.yaml_format import (
    DashboardYAMLError,
    dashboard_from_yaml,
    dashboard_to_dict,
)
from panel_flowdash.asset_store import AssetModel, AssetStore
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.report import (
    ReportError,
    check_report,
    fill_report_text,
    insert_block,
    move_block,
    placeholder_text,
    remove_block,
    render_report_text,
    report_blocks,
    set_title,
    update_block,
)
from panel_flowdash.turns import change_labels
from panel_flowdash.ui.compiled import AssetSheet
from panel_flowdash.ui.report_editing import MIN_BLOCK_HEIGHT, BlockResize

SECRET = "sk-live-0123456789abcdef"


class Credentials:
    """An object whose every textual form gives its secret away."""

    def __str__(self):
        return SECRET

    __repr__ = __str__

    def __format__(self, spec):
        return SECRET


class SecretStr(str):
    def __format__(self, spec):
        return SECRET

    def __str__(self):
        return SECRET


class MetricsConfig(param.Parameterized):
    total = param.Number(default=1234567.891)
    label = param.String(default="<b>EMEA</b>")


@register(
    page=False,
    component=True,
    title="Metrics",
    config_schema=MetricsConfig,
    provides=[
        {"key": "total", "type": "float"},
        {"key": "info", "type": "any"},
        {"key": "label", "type": "str"},
        {"key": "secret", "type": "any"},
        {"key": "nested", "type": "any"},
    ],
)
def metrics(config, instance_config):
    config.total = instance_config.total
    config.info = {"share": 0.256, "region": "EMEA"}
    config.label = instance_config.label
    config.secret = Credentials()
    config.nested = {"rows": [1, Credentials()], "name": SecretStr("x")}
    return "metrics"


@register(
    page=False,
    component=True,
    title="Chart",
    requires=[{"key": "value", "type": "any", "required": False}],
)
def chart(config):
    return "chart"


@register(page=False, component=True, title="Note", tags=["text"])
def note(config):
    return "note"


@register(
    page=False,
    component=True,
    sidebar=True,
    tags=["widget"],
    title="Region",
    provides=[{"key": "region", "type": "str"}],
)
def region(config):
    config.region = "EMEA"
    return "region"


COMPONENTS = {"R/metrics": metrics, "R/chart": chart, "R/note": note, "R/region": region}

DOC = """\
flowdash: 1
title: Revenue
turns:
- {id: t1, actor: user, at: '2026-11-22T10:00:00Z'}
- {id: t2, status: pending, question: Which products drove the drop}
groups:
  regional: {label: By region}
nodes:
  m: {component: R/metrics, origin: t1, position: [0, 0]}
  intro: {component: R/note, position: [0, 200]}
  east: {component: R/chart, group: regional, position: [300, 0]}
  west: {component: R/chart, group: regional, position: [300, 200]}
  solo: {component: R/chart, position: [600, 0]}
  pick: {component: R/region, position: [600, 200]}
edges:
- {from: m.total, to: east.value}
layout:
  tiles:
  - {node: intro}
  - {node: solo}
  - {node: west}
  - {node: east}
  - {node: m, visible: false}
"""

REPORT = """\
report:
  title: Q3 review
  blocks:
  - heading: Summary
    level: 1
  - text: Revenue is {{ m.total:,.0f }}.
    origin: t1
  - node: solo
    show: table
    caption: Solo, as a table
    height: 300
    page_break: true
  - group: regional
  - turn: t2
"""


def _editor(**params):
    return FlowDash(
        components=COMPONENTS,
        include_builtin_components=False,
        notifications=False,
        user="alice",
        history_coalesce=0,
        **params,
    )


@pytest.fixture
def editor():
    editor = _editor()
    editor.new_dashboard("Revenue")
    editor.import_dashboard(DOC + REPORT)
    yield editor
    editor.dispose()


@pytest.fixture
def plain_editor():
    editor = _editor()
    editor.new_dashboard("Revenue")
    editor.import_dashboard(DOC)
    yield editor
    editor.dispose()


def _blocks(editor):
    return editor.report["blocks"]


class TestYAML:
    def test_round_trip(self, editor):
        doc = dashboard_to_dict(editor)
        assert doc["report"] == yaml.safe_load(REPORT)["report"]
        assert list(doc)[-1] == "report"

    def test_reads_names_as_ids(self):
        base = dashboard_from_yaml(DOC)
        base["items"][4]["instance_id"] = "R__chart_3fa2c1"
        text = (DOC + REPORT).replace("solo", "chart_3fa2c1")
        data = dashboard_from_yaml(text, base=base)
        assert data["report"]["blocks"][2]["node"] == "R__chart_3fa2c1"

    def test_extension_keys_are_accepted_and_dropped(self):
        doc = yaml.safe_load(DOC + REPORT)
        doc["report"]["x-tool"] = 1
        doc["report"]["blocks"][0]["x-note"] = "kept out"
        data = dashboard_from_yaml(yaml.safe_dump(doc))
        assert "x-tool" not in data["report"]
        assert data["report"]["blocks"][0] == {"heading": "Summary", "level": 1}

    def test_no_report_key_is_no_report(self):
        assert "report" not in dashboard_from_yaml(DOC)

    @pytest.mark.parametrize(
        ("edit", "message"),
        [
            (lambda r: r.update(pages=[]), r"report: unknown key 'pages'"),
            (lambda r: r.update(blocks={}), r"report.blocks: must be a list"),
            (lambda r: r.update(title=3), r"report.title: must be a string"),
            (lambda r: r["blocks"].append({"node": "nope"}), r"blocks\[5\].node: names no node"),
            (
                lambda r: r["blocks"].append({"group": "nope"}),
                r"blocks\[5\].group: names no group",
            ),
            (lambda r: r["blocks"].append({"turn": "t9"}), r"blocks\[5\].turn: names no turn"),
            (
                lambda r: r["blocks"][0].update(origin="t9"),
                r"blocks\[0\].origin: names no turn",
            ),
            (
                lambda r: r["blocks"].append({"heading": "A", "text": "B"}),
                r"blocks\[5\]: must have exactly one of",
            ),
            (lambda r: r["blocks"].append({"level": 2}), r"blocks\[5\]: must have exactly one"),
            (lambda r: r["blocks"].append("text"), r"blocks\[5\]: must be a mapping"),
            (
                lambda r: r["blocks"][0].update(show="table"),
                r"blocks\[0\]: unknown key 'show'",
            ),
            (lambda r: r["blocks"][0].update(level=4), r"blocks\[0\].level: must be 1, 2 or 3"),
            (lambda r: r["blocks"][2].update(show="chart"), r"blocks\[2\].show: must be view"),
            (
                lambda r: r["blocks"][2].update(height=-1),
                r"blocks\[2\].height: must be a positive",
            ),
            (lambda r: r["blocks"][2].update(page_break="yes"), r"page_break: must be true"),
            (lambda r: r["blocks"][1].update(text=None), r"blocks\[1\].text: must be a string"),
        ],
    )
    def test_refuses_malformed_reports(self, edit, message):
        doc = yaml.safe_load(DOC + REPORT)
        edit(doc["report"])
        with pytest.raises(DashboardYAMLError, match=message):
            dashboard_from_yaml(yaml.safe_dump(doc))

    def test_a_restricted_or_missing_reference_is_left_out_on_export(self, editor):
        data = editor.export_dashboard()
        data["report"]["blocks"].append({"node": "gone"})
        doc = dashboard_to_dict(data)
        assert {"node": "gone"} not in doc["report"]["blocks"]

    def test_the_schema_accepts_reports(self, editor):
        jsonschema = pytest.importorskip("jsonschema")
        from panel_flowdash.agent import dashboard_schema

        schema = dashboard_schema(editor.component_specs)
        doc = dashboard_to_dict(editor)
        jsonschema.validate(doc, schema)
        doc["report"]["blocks"][0]["show"] = "table"
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(doc, schema)
        doc["report"]["blocks"][0] = {"heading": " "}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(doc, schema)


class TestModel:
    def test_check_report(self):
        assert check_report({"blocks": [{"text": ""}]}) == {"blocks": [{"text": ""}]}
        with pytest.raises(ReportError, match="heading: must not be empty"):
            check_report({"blocks": [{"heading": " "}]})

    def test_a_version_3_model_loads_without_a_report(self):
        data = {"asset_id": "d", "user_id": "u", "title": "T", "version": 3, "items": []}
        assert AssetModel.from_dict(data).report is None

    def test_a_version_3_database_loads_and_saves_a_report(self, tmp_path):
        from .test_turns import _V3_SCHEMA

        path = tmp_path / "v3.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(_V3_SCHEMA)
            conn.execute(
                "INSERT INTO dashboards (dashboard_id, user_id, title, version) "
                "VALUES ('old', 'u', 'Old', 3)"
            )
        store = AssetStore(path)
        model = store.load_asset("u", "old")
        assert model.report is None
        model.report = {"blocks": [{"heading": "Hi"}]}
        store.save_asset(model)
        assert AssetStore(path).load_asset("u", "old").report == model.report

    def _model(self):
        model = AssetModel(asset_id="d1", user_id="alice", title="T")
        model.report = {"title": "R", "blocks": [{"text": "Hello"}, {"node": "n1"}]}
        return model

    def test_memory_store(self):
        store = MemoryAssetStore()
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").report == self._model().report

    def test_sqlite_store_drops_a_malformed_report(self, tmp_path):
        store = AssetStore(tmp_path / "db.sqlite")
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").report == self._model().report
        with closing(sqlite3.connect(tmp_path / "db.sqlite")) as conn, conn:
            conn.execute('UPDATE assets SET report_json = \'{"blocks": [{"node": 1}]}\'')
        assert store.load_asset("alice", "d1").report is None

    def test_json_store_drops_a_malformed_report(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(self._model())
        assert store.load_asset("alice", "d1").report == self._model().report
        path = next(tmp_path.glob("*.json"))
        data = json.loads(path.read_text())
        data["report"] = {"blocks": "bad"}
        path.write_text(json.dumps(data))
        loaded = store.load_asset("alice", "d1")
        assert loaded is not None and loaded.report is None


class TestEditor:
    def test_saved_and_loaded(self, editor):
        editor.store = MemoryAssetStore()
        model = editor.save()
        other = _editor(store=editor.store)
        other.load(model.asset_id)
        assert other.report == editor.report == model.report
        other.dispose()

    def test_removing_a_node_removes_its_blocks_and_one_undo_restores_both(self, editor):
        editor.add_component("R/chart", instance_id="extra")
        editor.set_report({"blocks": [*_blocks(editor), {"node": "extra"}, {"node": "solo"}]})
        versions = len(editor._history.versions)
        editor.remove_component("solo")
        assert len(editor._history.versions) == versions + 1
        assert all(block.get("node") != "solo" for block in _blocks(editor))
        assert {"node": "extra"} in _blocks(editor)
        assert all(block.get("node") != "solo" for block in editor.to_model().report["blocks"])
        assert editor.undo(whole_runs=False)
        assert any(i["instance_id"] == "solo" for i in editor._tile_items)
        assert [b.get("node") for b in _blocks(editor)].count("solo") == 2

    def test_a_removal_is_labelled_by_the_node_alone(self, editor):
        before = dashboard_to_dict(editor)
        editor.remove_component("solo")
        assert change_labels(before, dashboard_to_dict(editor)) == ["Removed solo"]

    def test_replacing_a_component_keeps_its_blocks(self, editor):
        editor._place("R/chart", "solo", {}, {"x": 0, "y": 0})
        assert _blocks(editor)[2]["node"] == "solo"

    def test_removing_a_group_drops_its_block(self, editor):
        editor.ungroup("regional")
        assert all("group" not in block for block in _blocks(editor))

    def test_set_report_is_an_undoable_edit_and_checks_references(self, editor):
        editor.set_report({"title": "Short", "blocks": [{"node": "solo"}]})
        assert editor.report == {"title": "Short", "blocks": [{"node": "solo"}]}
        labels = editor.turns[-1].summary
        assert "Changed the report" in labels
        with pytest.raises(ValueError, match=r"blocks\[0\]"):
            editor.set_report({"blocks": [{"node": "nope"}]})
        with pytest.raises(ValueError, match="exactly one"):
            editor.set_report({"blocks": [{}]})
        assert editor.undo(whole_runs=False)
        assert editor.report["title"] == "Q3 review"
        editor.set_report(None)
        assert editor.report is None and "report" not in dashboard_to_dict(editor)

    def test_turns_the_report_refers_to_are_kept_from_trimming(self, editor, monkeypatch):
        from panel_flowdash import turns

        monkeypatch.setattr(turns, "MAX_TURNS", 3)
        editor.remove_component("m")
        for i in range(4):
            editor.end_turn()
            editor.settings.refresh_period = i + 1
        ids = [turn.id for turn in editor.turns]
        # The import's turn is the origin of nodes, and the last turn is still open.
        assert ids[:2] == ["t1", "t2"] and len(ids) == 4
        assert {"turn": "t2"} in _blocks(editor)

    def test_an_origin_keeps_its_turn(self, editor, monkeypatch):
        from panel_flowdash import turns

        monkeypatch.setattr(turns, "MAX_TURNS", 2)
        editor.remove_component("m")
        editor.set_report({"blocks": [{"text": "Hi", "origin": "t1"}]})
        for i in range(3):
            editor.end_turn()
            editor.settings.refresh_period = i + 1
        ids = [turn.id for turn in editor.turns]
        assert ids[0] == "t1" and "t2" not in ids and len(ids) == 3


class TestDerivedReport:
    def test_groups_tiles_and_text_in_layout_order_with_controls_as_filters(self, plain_editor):
        resolved = report_blocks(plain_editor)
        assert resolved.derived and resolved.title == "Revenue"
        assert resolved.blocks == [{"node": "intro"}, {"node": "solo"}, {"group": "regional"}]
        assert resolved.filters == ["pick"]

    def test_authored_blocks(self, editor):
        resolved = report_blocks(editor)
        assert not resolved.derived
        assert resolved.title == "Q3 review"
        assert resolved.blocks == yaml.safe_load(REPORT)["report"]["blocks"]
        assert resolved.filters == ["pick"]

    def test_a_report_only_node_is_kept(self, editor):
        from panel_flowdash.ui import tile_layout

        tile_layout.update_tile(editor, "solo", visible=False)
        assert {"node": "solo"} not in report_blocks(editor).blocks
        assert _blocks(editor)[2]["node"] == "solo"


class TestPlaceholders:
    def test_fills_values_from_outputs(self, editor):
        html = render_report_text(
            editor,
            "Total **{{ m.total:,.0f }}**, share {{ m.info.share:.1% }} in {{ m.info.region }}.",
        )
        assert html == "<p>Total <strong>1,234,568</strong>, share 25.6% in EMEA.</p>\n"

    def test_values_are_literal_text(self, editor):
        html = render_report_text(editor, "In {{ m.label }}")
        assert "&lt;b&gt;EMEA&lt;/b&gt;" in html and "<b>" not in html
        assert fill_report_text(editor, "In {{ m.label }}") == "In &lt;b&gt;EMEA&lt;/b&gt;"

    def test_unknown_references_are_empty(self, editor):
        assert render_report_text(editor, "[{{ nope.total }}][{{ m.nope }}]") == "<p>[][]</p>\n"

    def test_a_secret_bearing_object_never_shows(self, editor):
        text = "{{ m.secret }} {{ m.secret:s }} {{ m.nested }} {{ m.nested.rows }} {{ m.nested.name }}"
        for rendered in (render_report_text(editor, text), fill_report_text(editor, text)):
            assert SECRET not in rendered
        assert render_report_text(editor, "{{ m.secret }}") == "<p>Credentials</p>\n"
        assert render_report_text(editor, "{{ m.nested.rows }}") == "<p>list</p>\n"
        assert render_report_text(editor, "{{ m.nested.name }}") == "<p>SecretStr</p>\n"

    def test_placeholder_text(self):
        np = pytest.importorskip("numpy")
        assert placeholder_text(np.float64(0.5), ".0%") == "50%"
        assert placeholder_text([1, 2.5, "a"]) == "1, 2.5, a"
        assert placeholder_text({"a": 1}) == "a: 1"
        assert placeholder_text(None) == ""
        assert placeholder_text(Credentials()) == "Credentials"
        assert placeholder_text({"k": Credentials()}) == "dict"

    def test_a_restricted_node_shows_nothing(self, editor, monkeypatch):
        monkeypatch.setattr(type(editor), "_node_restricted", lambda self, iid: iid == "m")
        assert render_report_text(editor, "{{ m.total }}") == "<p></p>\n"


class TestOps:
    def test_get_dashboard_round_trips_through_replace_yaml(self, editor):
        from panel_flowdash.agent import DashboardOps

        ops = DashboardOps(editor)
        text = ops.get_dashboard()
        assert "turn: t2" in text and "origin: t1" in text
        assert [i for i in ops.validate(text) if i.severity == "error"] == []
        ops.replace_yaml(text)
        assert editor.report == yaml.safe_load(REPORT)["report"]

    def test_block_origins_from_yaml_are_ignored(self, editor):
        from panel_flowdash.agent import DashboardOps

        ops = DashboardOps(editor)
        text = ops.get_dashboard().replace("origin: t1", "origin: t9")
        ops.replace_yaml(text)
        assert editor.report["blocks"][1]["origin"] == "t1"
        ops.replace_yaml(ops.get_dashboard().replace("Revenue is", "Sales are"))
        assert "origin" not in editor.report["blocks"][1]

    def test_a_turn_block_naming_no_turn_is_refused(self, editor):
        from panel_flowdash.agent import DashboardOps

        ops = DashboardOps(editor)
        text = ops.get_dashboard().replace("turn: t2", "turn: t9")
        issues = ops.validate(text)
        assert any("names no turn" in i.message for i in issues if i.severity == "error")

    def test_missing_placeholders_and_tables_are_warnings(self, editor):
        from panel_flowdash.agent import DashboardOps

        ops = DashboardOps(editor)
        doc = yaml.safe_load(ops.get_dashboard())
        doc["report"]["blocks"] += [
            {"text": "{{ nope.total }} {{ m.nope }} {{ m.total }}"},
            {"node": "intro", "show": "table"},
        ]
        issues = ops.validate(yaml.safe_dump(doc))
        warnings = [(i.path, i.message) for i in issues if i.severity == "warning"]
        assert [i for i in issues if i.severity == "error"] == []
        assert any("nope.total" in m and "names no node" in m for _, m in warnings)
        assert any("has no output 'nope'" in m for _, m in warnings)
        assert not any("m.total }}'" in m for _, m in warnings)
        assert (
            "report.blocks[6].show",
            "'intro' has no output to show as a table, so it shows nothing.",
        ) in warnings


class TestReportView:
    def test_compact_groups_restart_after_sections_and_page_breaks(self, editor):
        editor.set_report(
            {
                "blocks": [
                    {"node": "intro"},
                    {"group": "regional"},
                    {"node": "pick"},
                ]
            }
        )
        editor.settings.compact_rows = True
        editor.editable = False
        editor.surface = "report"
        view = editor.report_view
        view.sync()
        first, section, last = view._blocks.objects
        assert first.objects == [view._node_wrappers["intro"]]
        assert "fd-report-section" in section.css_classes
        assert last.objects == [view._node_wrappers["pick"]]
        editor.set_report({"blocks": [{"node": "intro"}, {"node": "pick", "page_break": True}]})
        view.sync()
        assert len(view._blocks.objects) == 2
        editor.settings.compact_rows = False
        view.sync()
        assert view._blocks.objects == [view._node_wrappers[i] for i in ("intro", "pick")]

    def test_compact_group_spans_rows_of_different_tile_kinds(self):
        editor = FlowDash(notifications=False, editable=False, compact_rows=True)
        editor.import_dashboard("""\
flowdash: 1
title: Totals
nodes:
  a: {component: Widgets/KPI, position: [0, 0]}
  b: {component: Widgets/KPI, position: [300, 0]}
  c: {component: Text/Markdown, config: {text: Last quarter}, position: [600, 0]}
layout:
  tiles:
  - {node: a, width: 50}
  - {node: b, width: 50}
  - {node: c, width: 100}
""")
        editor.surface = "report"
        view = editor.report_view
        view.sync()
        (row,) = view._blocks.objects
        assert row.objects == [view._node_wrappers[i] for i in "abc"]
        assert row.compact_rows
        assert all("max_width" not in entry for entry in row.layout)
        view.sync()
        assert view._blocks.objects == [row]

    def test_values_are_marked_as_chips_and_stay_literal(self, editor):
        html = render_report_text(editor, "In {{ m.label }} x", value_class="v")
        assert html == '<p>In <span class="v">&lt;b&gt;EMEA&lt;/b&gt;</span> x</p>\n'

    def test_surface_and_explore_follow_each_other(self, editor):
        editor.surface = "report"
        assert not editor.explore and editor.report_view.shown
        editor.explore = True
        assert editor.surface == "explore" and not editor.report_view.shown
        editor.explore = False
        assert editor.surface == "workspace"

    def test_authored_report_blocks(self, editor):
        editor.editable = False
        editor.surface = "report"
        view = editor.report_view
        classes = [obj.css_classes for obj in view._blocks.objects]
        assert any("fd-report-pending" in c for c in classes)
        assert not view._notice.visible
        assert [item["label"] for item in view._contents.items] == [
            "Summary",
            "By region",
            "Which products drove the drop",
        ]
        assert view._contents.items[-1]["badge"] == "Not run"
        assert view._texts[0][0].object == (
            '<p>Revenue is <span class="fd-report-value">1,234,568</span>.</p>\n'
        )

    def test_derived_report_shows_the_notice(self, plain_editor):
        plain_editor.surface = "report"
        view = plain_editor.report_view
        assert view._notice.visible and view._authoring
        assert view._filters == ["pick"]
        plain_editor.editable = False
        assert view._notice.visible
        assert view._edit_button.visible
        assert "Edit report" in view._notice_text.object


class TestProseValues:
    def test_a_pair_reads_as_a_range_and_years_have_no_separator(self):
        assert placeholder_text((1981, 2022)) == "1981 to 2022"
        assert placeholder_text([0.25, 0.5], ".0%") == "25% to 50%"
        assert placeholder_text(2022) == "2022"
        assert placeholder_text(2022, ",") == "2,022"
        assert placeholder_text(12345) == "12,345"
        assert placeholder_text(True) == placeholder_text(True, "")
        assert placeholder_text([1, 2, 3]) == "1, 2, 3"


BLOCKS_REPORT = {"title": "T", "blocks": [{"heading": "A"}, {"text": "b"}, {"node": "c"}]}


class TestBlockOperations:
    def test_insert_move_remove_and_update_return_copies(self):
        report = BLOCKS_REPORT
        assert insert_block(report, 1, {"heading": "New"})["blocks"][1] == {"heading": "New"}
        assert insert_block(report, None, {"text": ""})["blocks"][-1] == {"text": ""}
        assert [next(iter(b)) for b in move_block(report, 0, 2)["blocks"]] == [
            "text",
            "node",
            "heading",
        ]
        assert remove_block(report, 1)["blocks"] == [{"heading": "A"}, {"node": "c"}]
        updated = update_block(report, 2, show="table", caption="Hi", page_break=True)
        assert updated["blocks"][2] == {
            "node": "c",
            "show": "table",
            "caption": "Hi",
            "page_break": True,
        }
        assert update_block(updated, 2, caption=None)["blocks"][2].get("caption") is None
        assert report == {"title": "T", "blocks": [{"heading": "A"}, {"text": "b"}, {"node": "c"}]}

    def test_titles(self):
        assert set_title(BLOCKS_REPORT, "  New  ")["title"] == "New"
        assert "title" not in set_title(BLOCKS_REPORT, "")
        assert "title" not in set_title(BLOCKS_REPORT, None)

    @pytest.mark.parametrize(
        "change",
        [
            lambda r: insert_block(r, 4, {"text": ""}),
            lambda r: insert_block(r, 0, {"nope": 1}),
            lambda r: move_block(r, 0, 3),
            lambda r: remove_block(r, -1),
            lambda r: update_block(r, 0, show="table"),
            lambda r: update_block(r, 0, heading=""),
        ],
    )
    def test_malformed_changes_are_refused(self, change):
        with pytest.raises(ReportError):
            change(BLOCKS_REPORT)


class TestAuthoring:
    def test_customize_writes_the_derived_blocks_as_one_edit(self, plain_editor):
        derived = report_blocks(plain_editor).blocks
        versions = len(plain_editor._history.versions)
        assert plain_editor.customize_report()
        assert plain_editor.report == {"blocks": derived}
        assert len(plain_editor._history.versions) == versions + 1
        assert not plain_editor.customize_report()
        assert plain_editor.undo(whole_runs=False)
        assert plain_editor.report is None
        assert plain_editor.redo()
        assert plain_editor.report == {"blocks": derived}

    def test_asking_adds_a_pending_turn_and_its_block_in_one_edit(self, editor):
        versions = len(editor._history.versions)
        turn_id = editor.ask_in_report("  Why did March drop?  ", 1)
        assert _blocks(editor)[1] == {"turn": turn_id}
        turn = next(t for t in editor.turns if t.id == turn_id)
        assert (turn.status, turn.question) == ("pending", "Why did March drop?")
        assert len(editor._history.versions) == versions + 1
        assert editor.undo(whole_runs=False)
        assert all(t.id != turn_id for t in editor.turns)
        assert {"turn": turn_id} not in _blocks(editor)
        assert editor.redo()
        assert {"turn": turn_id} in _blocks(editor)

    def test_asking_nothing_or_out_of_place_changes_nothing(self, editor):
        turns = [t.id for t in editor.turns]
        with pytest.raises(ValueError):
            editor.ask_in_report("   ")
        with pytest.raises(ValueError):
            editor.ask_in_report("Why?", 99)
        assert [t.id for t in editor.turns] == turns

    def test_asking_in_a_derived_report_customizes_it(self, plain_editor):
        derived = report_blocks(plain_editor).blocks
        turn_id = plain_editor.ask_in_report("Why?")
        assert _blocks(plain_editor) == [*derived, {"turn": turn_id}]

    def test_removing_a_pending_question_drops_its_turn(self, editor):
        report = editor.report
        index = report["blocks"].index({"turn": "t2"})
        editor.set_report(remove_block(report, index))
        assert all(t.id != "t2" for t in editor.turns)
        assert editor.undo(whole_runs=False)
        assert any(t.id == "t2" and t.status == "pending" for t in editor.turns)

    def test_labels_name_the_gesture(self, editor):
        editor.set_report(move_block(editor.report, 0, 1), label="Moved a block in the report")
        assert editor.edit_history.undo_label.endswith("Moved a block in the report")


@pytest.fixture
def author(editor):
    editor.editable = True
    editor.surface = "report"
    return editor


class TestAuthoringView:
    def _kinds(self, editor):
        return [next(iter(b)) for b in _blocks(editor)]

    def test_blocks_get_handles_menus_and_places_to_insert(self, author):
        view = author.report_view
        assert [item.kind for item in view._edit_items] == self._kinds(author)
        assert view._article.objects[1] is view._edit_blocks
        assert view._title_input.visible and view._title_input.value == "Q3 review"
        slots = [o for o in view._edit_blocks.objects if "fd-report-insert" in o.css_classes]
        assert len(slots) == len(_blocks(author)) + 1
        node = view._edit_items[2]
        labels = [entry["label"] for entry in node.menu.items if entry]
        assert labels == [
            "Show as chart",
            "Remove caption",
            "Reset height",
            "Remove page break",
            "Select on canvas",
            "Move up",
            "Move down",
            "Remove from report",
        ]

    def test_readers_and_view_mode_get_the_document(self, author):
        view = author.report_view
        author.read_only = True
        assert not view._edit_items and view._article.objects[1] is view._blocks
        author.read_only = False
        author.editable = False
        assert not view._edit_items and not view._title_input.visible

    def test_gestures_are_one_version_each_and_undo(self, author):
        view = author.report_view
        history = author._history
        start = self._kinds(author)

        versions = len(history.versions)
        view._move(0, 3)
        assert self._kinds(author) == [start[1], start[2], start[3], start[0], start[4]]
        assert len(history.versions) == versions + 1
        assert author.undo(whole_runs=False)
        assert self._kinds(author) == start

        view._open_insert(1)
        assert view._insert_bar.__panel__() in view._edit_blocks.objects
        view._insert({"heading": "Notes"})
        assert _blocks(author)[1] == {"heading": "Notes"}
        assert view._insert_bar.__panel__() not in view._edit_blocks.objects

        view._open_insert(0)
        view._insert({"text": ""})
        text = view._edit_items[0].text
        assert text.editor.active
        text.editor.value = "Total is {{ m.total }}"
        assert _blocks(author)[0] == {"text": "Total is {{ m.total }}"}
        assert "1,234,567.891" in text.editor.html

        view._on_menu(view._edit_items[0], {"action": "remove"})
        assert _blocks(author)[0] == {"heading": "Summary", "level": 1}
        assert author.undo(whole_runs=False)
        assert _blocks(author)[0]["text"] == "Total is {{ m.total }}"

    def test_menu_actions(self, author):
        view = author.report_view
        node = next(item for item in view._edit_items if item.kind == "node")
        view._on_menu(node, {"action": "view"})
        assert "show" not in _blocks(author)[node.index]
        view._on_menu(node, {"action": "uncaption"})
        assert "caption" not in _blocks(author)[node.index]
        view._on_menu(node, {"action": "caption"})
        assert node.caption.visible
        node.caption.value = "Fresh"
        assert _blocks(author)[node.index]["caption"] == "Fresh"
        view._on_menu(node, {"action": "unbreak"})
        assert "page_break" not in _blocks(author)[node.index]
        assert not node.page_break.visible
        index = node.index
        view._on_menu(node, {"action": "up"})
        assert _blocks(author)[index - 1]["node"] == "solo"

    def _sized(self, layout):
        return [o for o in layout.select(pn.ui.Column) if "fd-report-sized" in o.css_classes]

    def test_chart_table_and_data_blocks_get_a_resize_handle(self, author):
        view = author.report_view
        solo = view._edit_items[2]
        assert solo.resize_row.visible
        assert "300 pixels high" in solo.resize.description
        assert [o.height for o in self._sized(solo.layout)] == [300]
        assert all(item.resize is None for item in view._edit_items if item.kind != "node")

    def test_table_blocks_scroll_at_their_height_and_fit_without_one(self, author):
        view = author.report_view
        report = author.report
        author.set_report(
            {**report, "blocks": [*report["blocks"], {"node": "m", "show": "table"}]}
        )
        index = len(_blocks(author)) - 1
        item = view._edit_items[index]
        tile = next(i for i in author._tile_items if i["instance_id"] == "m")
        assert view._shows_table(tile, _blocks(author)[index])
        assert item.resize_row.visible
        [sized] = self._sized(item.layout)
        assert sized.height is None and sized.scroll != "y-auto"
        assert AssetSheet("control-fit").text() in sized.stylesheets
        view._resize_block(index, 400)
        [sized] = self._sized(item.layout)
        assert sized.height == 400 and sized.scroll == "y-auto"

    @pytest.mark.parametrize("case", ["kpi", "text", "control", "placeholder", "restricted"])
    def test_kpi_text_placeholder_and_restricted_blocks_get_no_handle(
        self, author, monkeypatch, case
    ):
        view = author.report_view
        solo = view._edit_items[2]
        block = _blocks(author)[2]
        tile = dict(next(i for i in author._tile_items if i["instance_id"] == "solo"))
        kind = "chart"
        if case == "placeholder":
            tile["placeholder"] = "solo"
        elif case == "restricted":
            monkeypatch.setattr(type(author), "_node_restricted", lambda self, iid: True)
        else:
            kind = case
        assert not view._resizable(tile, block, kind)
        view._update_resize(solo, tile, block, kind)
        assert not solo.resize_row.visible

    def test_a_block_without_a_handle_cannot_be_resized_but_can_be_reset(
        self, author, monkeypatch
    ):
        view = author.report_view
        monkeypatch.setattr(type(author), "_node_restricted", lambda self, iid: True)
        view._resize_block(2, 500)
        assert _blocks(author)[2]["height"] == 300
        view._resize_block(2, None)
        assert "height" not in _blocks(author)[2]

    def test_resize_only_keeps_the_active_wrapper(self, author):
        view = author.report_view
        for height in (380, 420, 480):
            view._resize_block(2, height)
            view.sync()
        assert len(view._wrappers) == len(view._node_wrappers)
        active = dict(view._wrappers)
        view.sync()
        assert view._wrappers == active

    def test_resize_reset_and_undo(self, author):
        view = author.report_view
        history = author._history
        versions = len(history.versions)
        view._resize_block(2, 480)
        assert _blocks(author)[2]["height"] == 480
        assert len(history.versions) == versions + 1
        assert author.edit_history.undo_label.endswith("Resized a block in the report")
        solo = view._edit_items[2]
        assert [o.height for o in self._sized(solo.layout)] == [480]
        assert "480 pixels high" in solo.resize.description

        view._resize_block(2, 40)
        assert _blocks(author)[2]["height"] == MIN_BLOCK_HEIGHT

        view._on_menu(solo, {"action": "reset_height"})
        assert "height" not in _blocks(author)[2]
        assert "Reset height" not in [entry["label"] for entry in solo.menu.items if entry]
        assert "default height" in solo.resize.description
        assert author.undo(whole_runs=False)
        assert _blocks(author)[2]["height"] == MIN_BLOCK_HEIGHT
        assert author.undo(whole_runs=False)
        assert author.undo(whole_runs=False)
        assert _blocks(author)[2]["height"] == 300

    def test_arrow_key_resizes_are_one_version(self, author):
        view = author.report_view
        author.history_coalesce = 60
        author._history.flush()
        versions = len(author._history.versions)
        for height in (310, 320, 330):
            view._resize._handle_msg({"index": 2, "height": height, "key": True})
        author._history.flush()
        assert _blocks(author)[2]["height"] == 330
        assert len(author._history.versions) == versions + 1
        assert author.undo(whole_runs=False)
        assert _blocks(author)[2]["height"] == 300

    def test_resizing_only_node_blocks(self, author):
        view = author.report_view
        before = author.report
        view._resize_block(0, 400)
        view._resize_block(99, 400)
        assert author.report == before
        author.editable = False
        view._resize_block(2, 400)
        assert author.report == before

    def test_view_mode_keeps_the_stored_height(self, author):
        view = author.report_view
        author.editable = False
        assert 300 in [o.height for o in self._sized(view._blocks)]

    def test_title_and_headings_edit_in_place(self, author):
        view = author.report_view
        view._title_input.value = "Revenue"
        # The dashboard's own title is no title of the report's.
        assert "title" not in author.report
        view._title_input.value = "Board pack"
        assert author.report["title"] == "Board pack"
        heading = view._edit_items[0]
        heading.heading.value = "Overview"
        assert _blocks(author)[0]["heading"] == "Overview"
        heading.heading.value = "  "
        assert _blocks(author)[0]["heading"] == "Overview"
        assert heading.heading.value == "Overview"

    def test_the_pickers_offer_what_the_report_does_not_show(self, author):
        view = author.report_view
        view._open_insert(0)
        nodes = {node["id"]: node for node in view._insert_bar.nodes}
        # Nodes the report shows, by themselves or in a group, are not offered again.
        assert not {"solo", "east", "west"} & set(nodes)
        assert nodes["pick"]["on_dashboard"] and not nodes["m"]["on_dashboard"]
        assert view._insert_bar.groups == []
        from panel_flowdash.report import value_choices

        refs = [value["ref"] for value in value_choices(view.editor)]
        assert "m.total" in refs
        # Without an assistant Ask AI is disabled; wiring ask_report enables and invokes it.
        assert not view._insert_bar.ask_enabled
        asked = []
        author.ask_report = lambda prompt, index, **kw: (
            asked.append((prompt, index, kw)) or (lambda: None)
        )
        assert view._insert_bar.ask_enabled
        view._ask("Where next?")
        assert len(asked) == 1 and asked[0][:2] == ("Where next?", 0)
        assert view._ask_state is not None and view._ask_state.status == "running"
        asked[0][2]["on_done"]()
        assert view._ask_state is None

    def test_blocks_from_markdown(self):
        from panel_flowdash.report import blocks_from_markdown

        assert blocks_from_markdown("") == []
        assert blocks_from_markdown("   \n  ") == []
        assert blocks_from_markdown("Revenue grew 12%.") == [{"text": "Revenue grew 12%."}]
        assert blocks_from_markdown("## Highlights\n\nRevenue grew 12%.") == [
            {"heading": "Highlights", "level": 2},
            {"text": "Revenue grew 12%."},
        ]
        fenced = "Intro.\n\n```python\n# not a heading\nprint(1)\n```\n\n### Footnote\n\nDone."
        assert blocks_from_markdown(fenced) == [
            {"text": "Intro.\n\n```python\n# not a heading\nprint(1)\n```"},
            {"heading": "Footnote", "level": 3},
            {"text": "Done."},
        ]

    def test_implicit_customization_on_derived_report(self, plain_editor):
        plain_editor.editable = True
        plain_editor.read_only = False
        plain_editor.surface = "report"
        view = plain_editor.report_view
        view.sync()
        assert plain_editor.report is None
        assert view._authoring
        assert view._notice.visible
        # Inserting directly customizes implicitly without a Customize step.
        view._open_insert(0)
        view._insert({"heading": "Executive summary"})
        assert plain_editor.report is not None
        assert plain_editor.report["blocks"][0] == {"heading": "Executive summary"}
        assert not view._notice.visible
        # One undo reverts back to the derived report.
        assert plain_editor.undo()
        assert plain_editor.report is None

    def test_show_turn_how_made_and_show_question_menu(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-1", "Summarize the metrics"):
            author.set_report(
                {"blocks": [{"text": "Metrics are steady."}, *author.report["blocks"]]},
                label="Added content to the report",
                coalesce=False,
            )
        author.end_agent_turns("run-1")
        view = author.report_view
        view.sync()
        item = view._edit_items[0]
        labels = [entry["label"] for entry in item.menu.items if entry]
        assert "How was this made?" in labels
        assert "Show the question" in labels
        view._on_menu(item, {"action": "how_made"})
        assert author._inspect_dialog.open
        assert author._turn_how_made_shown is not None
        view._on_menu(item, {"action": "show_question"})
        assert author.report["blocks"][0] == {"heading": "Summarize the metrics", "level": 2}
        # Block shifted to index 1; its menu now offers Hide the question.
        view.sync()
        shifted = view._edit_items[1]
        assert "Hide the question" in [entry["label"] for entry in shifted.menu.items if entry]
        view._on_menu(shifted, {"action": "hide_question"})
        assert author.report["blocks"][0]["text"] == "Metrics are steady."

    def test_show_question_normalizes_multiline_prompt(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-ml", "Summarize\n  the   metrics\nplease"):
            author.set_report(
                {"blocks": [{"text": "Metrics are steady."}, *author.report["blocks"]]},
                label="Added content to the report",
                coalesce=False,
            )
        author.end_agent_turns("run-ml")
        view = author.report_view
        view.sync()
        item = view._edit_items[0]
        view._on_menu(item, {"action": "show_question"})
        assert author.report["blocks"][0] == {
            "heading": "Summarize the metrics please",
            "level": 2,
        }
        view.sync()
        shifted = view._edit_items[1]
        assert "Hide the question" in [entry["label"] for entry in shifted.menu.items if entry]
        view._on_menu(shifted, {"action": "hide_question"})
        assert author.report["blocks"][0]["text"] == "Metrics are steady."

    def test_provenance_disabled_hides_report_turn_actions_and_sheet(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-prov", "Explain the drop"):
            author.set_report(
                {"blocks": [{"text": "Drop happened in Q3."}, *author.report["blocks"]]},
                label="Added content to the report",
                coalesce=False,
            )
        author.end_agent_turns("run-prov")
        turn_id = author.report["blocks"][0]["origin"]
        author.provenance = False
        view = author.report_view
        view.sync()
        labels = [entry["label"] for entry in view._edit_items[0].menu.items if entry]
        assert "How was this made?" not in labels
        assert "Show the question" not in labels
        author.show_turn_how_made(turn_id, title="Drop happened in Q3.")
        assert not author._inspect_dialog.open
        assert author._turn_how_made_shown is None

    def test_view_mode_block_how_made_row_and_redaction(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-view", "Secret quarterly question"):
            author.set_report(
                {
                    "blocks": [
                        {"heading": "Highlights", "level": 2},
                        {"text": "Revenue rose 10%."},
                        *author.report["blocks"],
                    ]
                },
                label="Added content to the report",
                coalesce=False,
            )
        author.end_agent_turns("run-view")
        turn_id = author.report["blocks"][0]["origin"]
        author.editable = False
        view = author.report_view
        view.sync()
        # Two consecutive blocks from the same turn share one "How was this made?" row.
        prov_rows = [
            obj
            for obj in view._blocks.objects
            if "fd-report-block-provenance" in (obj.css_classes or ())
        ]
        assert len(prov_rows) == 1
        button = prov_rows[0][0]
        button.param.trigger("clicks")
        assert author._inspect_dialog.open
        assert author._turn_how_made_shown is not None
        assert author._turn_how_made_shown[0] == turn_id
        # Read-only viewer who did not run the request gets redacted provenance.
        author._close_inspection_dialog()
        author.read_only = True
        author.show_turn_how_made(turn_id, title="Highlights")
        assert author._inspect_dialog.open
        rendered = " ".join(
            str(getattr(obj, "object", "")) for obj in author._inspect_dialog.objects
        )
        assert "Secret quarterly question" not in rendered
        # Disabling provenance removes the view-mode row as well.
        author.provenance = False
        view.sync()
        assert not any(
            "fd-report-block-provenance" in (obj.css_classes or ()) for obj in view._blocks.objects
        )

    def test_restricted_run_hides_show_question_in_edit_menu(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-secret", "Show restricted numbers"):
            author.add_component("R/chart", {"label": "Secret"}, instance_id="secret_chart")
            author.set_report(
                {"blocks": [{"text": "Restricted summary."}, *author.report["blocks"]]},
                label="Added restricted summary",
                coalesce=False,
            )
        author.end_agent_turns("run-secret")
        author.authorize_component = lambda entry: entry.app_id != "R/chart"
        view = author.report_view
        view.sync()
        labels = [entry["label"] for entry in view._edit_items[0].menu.items if entry]
        assert "How was this made?" in labels
        assert "Show the question" not in labels
        # Calling show_question directly is also refused when redacted.
        view._on_menu(view._edit_items[0], {"action": "show_question"})
        assert author.report["blocks"][0]["text"] == "Restricted summary."

    def test_sync_ask_controls_reuses_model_picker_on_read_only_toggle(self, author):
        from types import SimpleNamespace

        from panel_agents import ModelChoice

        models = [
            ModelChoice("m1", label="Fast", model="test:m1"),
            ModelChoice("m2", label="Deep", model="test:m2"),
        ]
        runner = SimpleNamespace(model="test:m1")
        author.ask_report = lambda *args, **kwargs: lambda: None
        author.ask_report_models = lambda: (models, "m1", runner, None, [])
        view = author.report_view
        picker = view._insert_bar._picker
        assert picker is not None
        picker.value = "m2"
        author.read_only = True
        assert not view._insert_bar.ask_enabled
        assert view._insert_bar._picker is picker
        author.read_only = False
        assert view._insert_bar.ask_enabled
        assert view._insert_bar._picker is picker
        assert picker.value == "m2"

        # Changing the chat model updates the existing picker in place without rebuilding it.
        current_model = {"id": "m1"}
        author.ask_report_models = lambda: (models, current_model["id"], runner, None, [])
        view._sync_ask_controls()
        assert view._insert_bar._picker is picker
        current_model["id"] = "m2"
        view._sync_ask_controls()
        assert view._insert_bar._picker is picker
        assert picker.value == "m2"
        current_model["id"] = "m1"
        view._sync_ask_controls()
        assert view._insert_bar._picker is picker
        assert picker.value == "m1"

    def test_report_view_locks_editing_controls_while_inline_ask_is_running(self, author):
        callbacks: dict[str, object] = {}

        def fake_ask(prompt, index, **kwargs):
            callbacks.update(kwargs)
            return lambda: callbacks["on_cancel"]()

        author.ask_report = fake_ask
        view = author.report_view
        view.sync()
        text_item = next(item for item in view._edit_items if item.kind == "text")
        text_item.text.open()
        assert text_item.text.editor.active

        view._open_insert(1)
        view._ask("Summarize the revenue")
        assert view._ask_running
        assert not view._drag.enabled
        assert not view._resize.enabled
        assert view._title_input.disabled
        assert all(btn.disabled for _slot, btn in view._slots)
        assert all(item.handle.disabled and item.menu.disabled for item in view._edit_items)
        assert text_item.text.disabled
        assert not text_item.text.editor.active

        # Editing actions are ignored while running.
        before = author.report
        view._move(0, 1)
        view._on_text(text_item, "Ignored while running")
        view._on_menu(view._edit_items[0], {"action": "remove"})
        assert author.report == before

        # Failure unlocks controls so the user can edit or retry.
        callbacks["on_error"]("Temporary error")
        assert not view._ask_running
        assert view._drag.enabled
        assert view._resize.enabled
        assert not view._title_input.disabled
        assert all(not btn.disabled for _slot, btn in view._slots)
        assert all(
            not item.handle.disabled and not item.menu.disabled for item in view._edit_items
        )
        assert not text_item.text.disabled

    def test_enter_edit_uses_dashboard_bar_public_method(self, author):
        author.editable = False
        view = author.report_view
        view.sync()
        assert view._edit_button.visible
        assert callable(getattr(author._dashboard_bar, "enter_edit", None))
        view._enter_edit()
        assert author.editable
        assert author.surface == "report"

    def test_reordering_keeps_edit_blocks_stable_and_reuses_group_and_turn_sections(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-1", "Show extra"):
            author.add_component("R/chart", {"label": "Turn chart"}, instance_id="turn_chart")
        author.end_agent_turns("run-1")
        turn_id = author.turns[-1].id
        author.set_report(
            {
                "title": "Q3 review",
                "blocks": [
                    {"heading": "Summary"},
                    {"node": "solo"},
                    {"group": "regional"},
                    {"turn": turn_id},
                ],
            }
        )
        view = author.report_view
        view.sync()

        objects_before = list(view._edit_blocks.objects)
        group_item = next(item for item in view._edit_items if item.kind == "group")
        turn_item = next(item for item in view._edit_items if item.kind == "turn")
        node_item = next(item for item in view._edit_items if item.kind == "node")
        group_section_before = group_item.body.objects[0]
        turn_section_before = turn_item.body.objects[0]
        node_wrapper_before = node_item.body.objects[0]

        # Reordering must not mutate _edit_blocks.objects (so Panel's ColumnView never
        # detaches and re-inserts DOM nodes), and must reuse group/turn/node sections.
        view._move(0, 2)
        assert list(view._edit_blocks.objects) == objects_before
        assert group_item.body.objects[0] is group_section_before
        assert turn_item.body.objects[0] is turn_section_before
        assert node_item.body.objects[0] is node_wrapper_before

        # Visual order is driven by CSS flex order matching the report's block order.
        visual_blocks = sorted(
            (item.layout for item in view._edit_items),
            key=lambda obj: int(obj.styles["order"]),
        )
        assert visual_blocks == [item.layout for item in view._edit_items]

        # Opening and closing the insert bar keeps surviving blocks in their existing order.
        block_layouts = [item.layout for item in view._edit_items]
        before_block_order = [o for o in view._edit_blocks.objects if o in block_layouts]
        view._open_insert(1)
        assert [o for o in view._edit_blocks.objects if o in block_layouts] == before_block_order
        view._close_insert()
        assert [o for o in view._edit_blocks.objects if o in block_layouts] == before_block_order

        # Removing the group and turn prunes their cached sections.
        author.set_report({"title": "Q3 review", "blocks": [{"node": "solo"}]})
        view.sync()
        assert view._group_sections == {}
        assert view._turn_sections == {}

    def test_duplicate_turn_block_preserves_first_section(self, author):
        from panel_flowdash.turns import agent_edits

        with agent_edits("run-dup", "Show duplicate"):
            author.add_component("R/chart", {"label": "Turn chart"}, instance_id="turn_chart")
        author.end_agent_turns("run-dup")
        turn_id = author.turns[-1].id
        author.set_report(
            {
                "title": "Q3 review",
                "blocks": [{"turn": turn_id}, {"turn": turn_id}],
            }
        )
        view = author.report_view
        view.sync()

        first_item, second_item = view._edit_items
        section = first_item.body.objects[0]
        assert section is view._turn_sections[turn_id]["section"]
        # First block keeps its live node view (not wiped by the duplicate block).
        assert view._turn_sections[turn_id]["empty"] not in section.objects
        assert any(
            wrapper in section.objects
            for key, wrapper in view._wrappers.items()
            if key[0] == "turn_chart"
        )
        # Second block does not reuse the section and shows the duplicate caption.
        assert second_item.body.objects[0] is not section
        assert second_item.body.objects[0].object == "This question is shown above already."
        # Only one TOC entry was recorded for the turn heading.
        assert len(view._contents_items) == 1

        # View mode also omits the duplicate turn without touching the first section.
        author.editable = False
        view.sync()
        assert view._blocks.objects == [section]
        assert view._turn_sections[turn_id]["empty"] not in section.objects
        assert len(view._contents_items) == 1

    def test_derived_report_without_saved_dashboard_stays_derived_and_renders_nodes(self):
        editor = FlowDash(COMPONENTS, notifications=False, include_builtin_components=False)
        first = editor.add_component("R/chart", {"label": "First"})
        second = editor.add_component("R/chart", {"label": "Second"})
        editor.surface = "report"
        view = editor.report_view
        view.sync()

        assert editor.dashboard is None
        assert editor.report is None
        assert view._authoring is True
        assert view._title_input.value == "Untitled"
        assert set(view._node_wrappers) == {first, second}
        assert all(
            item.body.objects[0] is view._node_wrappers[item.ident]
            for item in view._edit_items
            if item.kind == "node"
        )


class TestBlockResize:
    def test_messages_are_checked_and_clamped(self):
        calls = []
        resize = BlockResize(on_resize=lambda *args: calls.append(args))
        resize._handle_msg({"index": 0, "height": 400})
        assert calls == []
        resize.enabled = True
        for msg in (
            None,
            {"index": -1, "height": 400},
            {"index": True, "height": 400},
            {"index": "0", "height": 400},
            {"index": 0, "height": True},
            {"index": 0, "height": "400"},
            {"index": 0, "height": 0},
            {"index": 0, "height": float("inf")},
        ):
            resize._handle_msg(msg)
        assert calls == []
        resize._handle_msg({"index": 1, "height": 401.6})
        resize._handle_msg({"index": 1, "height": 20, "key": True})
        resize._handle_msg({"index": 2, "height": None})
        # Clamping to the minimum height is left to the report view.
        assert calls == [(1, 402, False), (1, 20, True), (2, None, False)]


class Opaque:
    """A value no placeholder can write out, such as a source or a chart."""


@register(
    page=False,
    component=True,
    title="Sales",
    provides=[
        {"key": "table", "type": "DataFrame"},
        {"key": "totals", "type": "DataFrame"},
        {"key": "empty", "type": "DataFrame"},
        {"key": "source", "type": "any"},
    ],
)
def sales(config):
    import pandas as pd

    config.table = pd.DataFrame(
        {"region": ["EMEA", "APAC", "AMER"], "revenue": [120.5, 80.0, 99.0]}
    )
    config.totals = pd.DataFrame({"revenue": [299.5], "best": ["EMEA"]})
    config.empty = pd.DataFrame({"revenue": []})
    config.source = Opaque()
    return "sales"


@register(
    page=False,
    component=True,
    title="Lazy",
    provides=[
        {"key": "one", "type": "any"},
        {"key": "many", "type": "any"},
        {"key": "odd", "type": "DataFrame"},
        {"key": "allodd", "type": "any"},
    ],
)
def lazy(config):
    import pandas as pd

    from panel_flowdash import as_queryable

    config.one = as_queryable(pd.DataFrame({"mw": [12.5], "site": ["north"]}))
    config.many = as_queryable(pd.DataFrame({"mw": [1.5, 2.5, 3.5], "site": list("abc")}))
    config.odd = pd.DataFrame({"Total MW": [3.0], "avg.mw": [1.0], 0: [7], "ok": [5]})
    config.allodd = as_queryable(pd.DataFrame({"Total MW": [3.0]}))
    return "lazy"


VALUES_DOC = """\
flowdash: 1
title: Values
nodes:
  m: {component: R/metrics, position: [0, 0]}
  sales: {component: R/sales, config: {title: Sales by region}, position: [0, 200]}
  shown: {component: R/chart, position: [300, 0]}
  pick: {component: R/region, position: [600, 0]}
edges:
- {from: sales.totals, to: shown.value}
layout:
  tiles:
  - {node: m}
  - {node: sales}
  - {node: shown}
  - {node: pick}
"""

VALUES_REPORT = """\
report:
  blocks:
  - text: Picked {{ pick.region }}.
  - node: shown
"""


class TestValueChoices:
    @pytest.fixture
    def values_editor(self):
        editor = FlowDash(
            components={**COMPONENTS, "R/sales": sales},
            include_builtin_components=False,
            notifications=False,
            user="alice",
        )
        editor.new_dashboard("Values")
        editor.import_dashboard(VALUES_DOC + VALUES_REPORT)
        yield editor
        editor.dispose()

    def test_offers_single_values_named_and_previewed(self, values_editor):
        from panel_flowdash.report import value_choices

        choices = {c["ref"]: c for c in value_choices(values_editor)}
        assert choices["m.total"]["label"] == "m.total"
        assert choices["m.total"]["secondary"] == "1,234,567.891"
        assert choices["m.info.share"]["label"] == "m.info · share"
        assert choices["m.info.share"]["secondary"] == "0.256"
        # A node's own title comes before the preview; a one-port node is named alone.
        assert choices["sales.totals.revenue"]["label"] == "sales.totals · revenue"
        assert choices["sales.totals.revenue"]["secondary"] == "Sales by region · 299.5"
        assert choices["pick.region"]["label"] == "pick"
        assert choices["pick.region"]["secondary"] == "EMEA"
        # Only the first row of a longer table is quotable, so it is under More.
        first = choices["sales.table.region"]
        assert first["more"] and first["secondary"] == "Sales by region · EMEA · first of 3 rows"
        assert not choices["sales.totals.best"]["more"]

    def test_leaves_out_what_prose_cannot_quote(self, values_editor):
        from panel_flowdash.report import value_choices

        refs = [c["ref"] for c in value_choices(values_editor)]
        # Sources and other objects, tables without rows and anything holding one are left out.
        assert not [r for r in refs if r.startswith(("sales.source", "sales.empty", "m.secret"))]
        assert not [r for r in refs if r.startswith("m.nested")]
        assert "sales.table" not in refs and "sales.totals" not in refs
        assert SECRET not in json.dumps(value_choices(values_editor))
        assert len(refs) == len(set(refs))

    def test_orders_the_reports_nodes_first(self, values_editor):
        from panel_flowdash.report import value_choices

        refs = [c["ref"] for c in value_choices(values_editor) if not c["more"]]
        # The text quotes pick, the report shows a chart fed by sales.totals, then the rest.
        assert refs[:3] == ["pick.region", "sales.totals.revenue", "sales.totals.best"]
        assert refs.index("m.total") > 2
        more = [c["more"] for c in value_choices(values_editor)]
        assert more == sorted(more)

    def test_restricted_nodes_are_not_offered(self, values_editor, monkeypatch):
        from panel_flowdash.report import value_choices

        monkeypatch.setattr(values_editor, "_node_restricted", lambda iid: iid == "m")
        assert not [c for c in value_choices(values_editor) if c["ref"].startswith("m.")]

    def test_a_number_a_kpi_shows_is_quoted_in_its_format(self):
        from panel_flowdash.report import render_report_text, value_choices

        editor = FlowDash({}, notifications=False, editable=True)
        editor.import_dashboard(
            "flowdash: 1\ntitle: Plant\nnodes:\n"
            "  level: {component: Widgets/Slider, config: {label: Level, default_value: 40}, "
            "position: [0, 0]}\n"
            "  output: {component: Widgets/KPI, config: {label: Output, format: '.1f'}, "
            "position: [300, 0]}\n"
            "edges:\n- {from: level.selected, to: output.value}\n"
            "layout:\n  tiles:\n  - {node: level}\n  - {node: output}\n"
        )
        try:
            choice = next(c for c in value_choices(editor) if c["ref"].startswith("level."))
            assert choice == {
                "label": "level",
                "secondary": "Level · 40.0",
                "ref": "level.selected:.1f",
                "more": False,
            }
            assert ">40.0<" in render_report_text(editor, f"{{{{ {choice['ref']} }}}}", "v")
        finally:
            editor.dispose()

    @pytest.fixture
    def lazy_editor(self):
        editor = FlowDash(
            components={"R/lazy": lazy},
            include_builtin_components=False,
            notifications=False,
            user="alice",
        )
        editor.new_dashboard("Lazy")
        editor.import_dashboard(
            "flowdash: 1\ntitle: Lazy\nnodes:\n"
            "  shown: {component: R/lazy, position: [0, 0]}\n"
            "  hidden: {component: R/lazy, position: [300, 0]}\n"
            "layout:\n  tiles:\n  - {node: shown}\n  - {node: hidden}\n"
            "report:\n  blocks:\n  - text: '{{ shown.one.mw }}'\n"
        )
        yield editor
        editor.dispose()

    def test_columns_a_placeholder_cannot_name_are_not_offered(self, lazy_editor):
        from panel_flowdash.report import render_report_text, value_choices

        odd = [c for c in value_choices(lazy_editor) if c["ref"].startswith("shown.odd.")]
        assert [c["ref"] for c in odd] == ["shown.odd.ok"]
        assert not [c for c in value_choices(lazy_editor) if c["ref"].startswith("shown.allodd.")]
        for choice in value_choices(lazy_editor):
            text = render_report_text(lazy_editor, f"{{{{ {choice['ref']} }}}}", "v")
            preview = choice["secondary"].split(" · ")[-1] if not choice["more"] else None
            if preview and "first" not in preview:
                assert preview in text, choice

    def test_lazy_tables_are_previewed_for_the_reports_nodes_only(self, lazy_editor):
        from panel_flowdash.report import render_report_text, value_choices

        choices = {c["ref"]: c for c in value_choices(lazy_editor)}
        one = choices["shown.one.mw"]
        assert not one["more"] and one["secondary"] == "12.5"
        many = choices["shown.many.mw"]
        assert many["more"] and many["secondary"] == "1.5 · first row"
        assert ">12.5<" in render_report_text(lazy_editor, "{{ shown.one.mw }}", "v")
        assert ">1.5<" in render_report_text(lazy_editor, "{{ shown.many.mw }}", "v")
        assert not [r for r in choices if r.startswith(("hidden.one", "hidden.many"))]
        assert "hidden.odd.ok" in choices

    def test_the_text_editor_lists_values_with_a_more_group(self):
        from panel_flowdash.ui.report_editing import TextBlockEditor

        offered = [
            {"label": "a", "secondary": "1", "ref": "a.value"},
            {
                "label": "t · x",
                "secondary": "EMEA · first of 3 rows",
                "ref": "t.rows.x",
                "more": True,
            },
        ]
        calls = []
        text = TextBlockEditor(
            "", "", on_commit=lambda _: None, choices=lambda: calls.append(1) or offered
        )
        assert text.value_list.items[0]["label"] == "No values to insert"
        text._open_values()
        assert calls == [1] and text.value_popup.open
        items = text.value_list.items
        assert [i["label"] for i in items] == ["a", "More"]
        assert items[0]["secondary"] == "1"
        assert items[1]["items"][0]["ref"] == "t.rows.x"
        text._on_value(items[1])
        assert text.value_popup.open
        text._on_value(items[0])
        assert not text.value_popup.open
        assert text.editor.value == "{{ a.value }}"
