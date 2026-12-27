"""The KPI's format picker and thresholds editor."""

import panel as pn
import param
import pytest

from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.choice_widgets import plain_widget
from panel_flowdash.ui.number_widgets import (
    FormatInput,
    ThresholdsInput,
    format_example,
    format_problem,
)
from panel_flowdash.ui.status_bar import select_on_canvas
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.widgets import KPI, check_kpi
from tests._helpers.config_choices import _settle


def _widgets(kpi):
    form = pn.Param(
        kpi,
        parameters=["format", "thresholds"],
        widgets={
            "format": plain_widget(KPI.param.format, kpi.format),
            "thresholds": plain_widget(KPI.param.thresholds, kpi.thresholds),
        },
        show_name=False,
    )
    return form.layout[0], form.layout[1]


class TestFormat:
    def test_examples_and_problems(self):
        assert format_example(",.0f") == "1,235"
        assert format_example(",.1%") == "12.3%"
        assert format_example("") == "1,234.57"
        assert format_example(",d") == "1,235"
        assert format_problem(",.2f") is None
        assert format_problem(" .2f") is None
        assert format_problem(",d") is None
        assert (
            format_problem(".3q")
            == "'.3q' is not a number format; try e.g. ',.2f', '.1%' or ',d'."
        )

    def test_a_currency_symbol_points_at_the_prefix_or_suffix(self):
        assert format_problem("$,.0f") == (
            "'$,.0f' is not a number format; put the currency symbol in the prefix "
            "and use ',.0f' as the format."
        )
        assert format_problem("€.2f") == (
            "'€.2f' is not a number format; put the currency symbol in the prefix "
            "and use '.2f' as the format."
        )
        assert format_problem("$") == (
            "'$' is not a number format; put the currency symbol in the prefix."
        )
        assert format_problem("$q") == (
            "'$q' is not a number format; put the currency symbol in the prefix."
        )
        assert format_problem("$>10,.0f") is None, "'$' as a fill character is a valid spec"
        assert format_problem(",.2f €") == (
            "',.2f €' is not a number format; put the currency symbol in the suffix "
            "and use ',.2f' as the format."
        )
        assert format_problem(",.0f$") == (
            "',.0f$' is not a number format; put the currency symbol in the suffix "
            "and use ',.0f' as the format."
        )
        assert format_problem("$ ,.0f") == (
            "'$ ,.0f' is not a number format; put the currency symbol in the prefix "
            "and use ',.0f' as the format."
        ), "the space is dropped, not kept as the sign option"
        assert format_problem("$>10,.0q") == (
            "'$>10,.0q' is not a number format; try e.g. ',.2f', '.1%' or ',d'."
        ), "a fill character is no currency symbol"

    def test_the_kpi_says_it_cannot_apply_its_format(self):
        kpi = KPI(format="$,.0f", value=1234.5)
        html = kpi._pane.object
        assert '<div class="fd-kpi-value">1,234.50</div>' in html
        assert (
            '<div class="fd-kpi-problem">&#x27;$,.0f&#x27; is not a number format; put the '
            "currency symbol in the prefix and use &#x27;,.0f&#x27; as the format.</div>"
        ) in html
        assert "fd-kpi-problem" in KPI(format="$,.0f")._pane.object, "shown without a value too"
        kpi.param.update(prefix="$", format=",.0f")
        assert "fd-kpi-problem" not in kpi._pane.object
        assert '<div class="fd-kpi-value">$1,234</div>' in kpi._pane.object
        assert "fd-kpi-problem" not in KPI(value=1.0)._pane.object

    def test_a_report_export_says_it_cannot_apply_its_format(self):
        problem = format_problem("$,.0f")
        block = KPI(format="$,.0f", value=1234.5, caption="Q3").__export__(None)
        assert (block.value, block.detail) == ("1,234.50", f"Q3 {problem}")
        assert KPI(format="$,.0f").__export__(None).detail == problem
        assert KPI(format=",.0f", value=1234.5).__export__(None).detail == ""

    def test_a_stored_spec_it_cannot_apply_opens_as_custom_with_its_problem(self):
        field, _ = _widgets(KPI(format="$,.0f"))
        assert field._preset.value == "custom" and field._custom.value == "$,.0f"
        assert (
            field._note.visible and "put the currency symbol in the prefix" in field._note.object
        )

    def test_the_kpi_fields_get_their_editors(self):
        assert plain_widget(KPI.param.format, "") == {"type": FormatInput}
        assert plain_widget(KPI.param.thresholds, []) == {"type": ThresholdsInput}
        assert plain_widget(param.String(), "") is None

    def test_a_preset_sets_its_spec(self):
        kpi = KPI()
        field, _ = _widgets(kpi)
        assert field._preset.value == "" and not field._custom.visible
        field._preset.value = ",.1%"
        assert kpi.format == ",.1%"

    def test_a_custom_spec_is_checked_before_it_applies(self):
        kpi = KPI(format=",.1f")
        field, _ = _widgets(kpi)
        field._preset.value = "custom"
        assert field._custom.visible and field._custom.value == ",.1f"
        field._custom.value = ".3q"
        assert kpi.format == ",.1f"
        assert "is not a number format" in field._note.object
        field._custom.value = ",.3f"
        assert kpi.format == ",.3f" and field._note.object == "Shows like 1,234.568"
        field._custom.value = " .2f"
        assert kpi.format == " .2f", "a leading space is part of the spec"

    def test_a_stored_custom_spec_opens_as_custom(self):
        field, _ = _widgets(KPI(format="+,.0f"))
        assert field._preset.value == "custom" and field._custom.value == "+,.0f"


class TestThresholds:
    def test_rows_add_edit_and_remove_pairs(self):
        kpi = KPI()
        _, editor = _widgets(kpi)
        assert len(editor._rows) == 0 and not editor._hint.visible
        for _ in range(3):
            editor._add.clicks += 1
        assert kpi.thresholds == [[100, "error"], [200, "warning"], [300, "success"]]
        (limit, color, _), picker = editor._rows[0]
        limit.value = 50.0
        assert kpi.thresholds[0] == [50, "error"] and isinstance(kpi.thresholds[0][0], int)
        limit.value = 50.5
        assert kpi.thresholds[0] == [50.5, "error"]
        color.value = "custom"
        assert picker.visible and kpi.thresholds[0] == [50.5, "error"], "nothing stored yet"
        picker.value = "#ff0000"
        assert kpi.thresholds[0] == [50.5, "#ff0000"]
        editor._rows[1][0][2].clicks += 1
        assert kpi.thresholds == [[50.5, "#ff0000"], [300, "success"]]

    def test_colors_it_does_not_offer_are_kept(self):
        kpi = KPI(
            thresholds=[[50, "red"], [80, "rgb(0, 128, 0)"], [90, "danger"], [100, "#00aa00"]]
        )
        _, editor = _widgets(kpi)
        colors = [row[0][1].value for row in editor._rows]
        assert colors == ["red", "rgb(0, 128, 0)", "danger", "#00aa00"]
        assert "red" in editor._rows[0][0][1].options
        editor._rows[1][0][0].value = 85.0
        assert kpi.thresholds[1] == [85, "rgb(0, 128, 0)"]
        assert kpi.thresholds[0] == [50, "red"]

    def test_pairs_it_cannot_read_are_kept_and_can_be_removed(self):
        kpi = KPI(thresholds=[[50, "error"], [2], "junk", [80, "success"]])
        _, editor = _widgets(kpi)
        assert len(editor._rows) == 4
        (unreadable,) = editor._rows[1]
        assert unreadable[0].object == escape_markdown("Can't read [2]; the KPI ignores it.")
        editor._rows[3][0][0].value = 90.0
        assert kpi.thresholds == [[50, "error"], [2], "junk", [90, "success"]]
        unreadable[1].clicks += 1
        assert kpi.thresholds == [[50, "error"], "junk", [90, "success"]]

    def test_danger_shows_as_error_and_stays_stored(self):
        kpi = KPI(thresholds=[[50, "danger"]])
        _, editor = _widgets(kpi)
        (limit, color, _), _picker = editor._rows[0]
        assert color.value == "danger"
        assert {v: k for k, v in color.options.items()}["danger"] == "Error"
        assert "Danger" not in color.options
        limit.value = 60.0
        assert kpi.thresholds == [[60, "danger"]]

    def test_whole_limits_show_without_decimals(self):
        _, editor = _widgets(KPI(thresholds=[[90, "error"]]))
        assert editor._rows[0][0][0].format == "0[.][00000]"

    def test_a_value_set_elsewhere_redraws_the_rows(self):
        kpi = KPI()
        _, editor = _widgets(kpi)
        kpi.thresholds = [[10, "info"]]
        assert len(editor._rows) == 1 and editor._rows[0][0][1].value == "info"

    def test_the_fields_keep_their_doc_tooltips(self):
        field, editor = _widgets(KPI())
        assert "format spec" in field._preset.description
        assert "[limit, color]" in editor._label[1].value


class TestCheck:
    def test_the_kpi_refuses_what_its_fields_refuse(self):
        problems = check_kpi(
            {"format": "garbage", "thresholds": [[1, "nope;}"], [1, 2, 3], [2], ["a", "red"]]},
            {},
        )
        assert problems == [
            "'garbage' is not a number format; try e.g. ',.2f', '.1%' or ',d'.",
            "Threshold 1: 'nope;}' is not a color; use a theme color (primary, secondary, "
            "success, warning, error, info) or a CSS color like 'red' or '#22aa66'.",
            "Threshold 2 is not a [limit, color] pair: [1, 2, 3].",
            "Threshold 3 is not a [limit, color] pair: [2].",
            "Threshold 4 has no number as its limit: 'a'.",
        ]
        assert check_kpi({"format": ",d", "thresholds": [[1, "red"], [2, "danger"]]}, {}) == []

    def test_the_kpi_names_a_column_its_data_cannot_aggregate(self):
        import pandas as pd

        data = pd.DataFrame({"n": [1, 2], "s": ["a", "b"], "flag": [True, False]})
        assert check_kpi({"column": "n", "aggregation": "sum"}, {"data": data}) == []
        for aggregation in ("sum", "mean"):
            assert check_kpi({"column": "flag", "aggregation": aggregation}, {"data": data}) == []
        [missing] = check_kpi({"column": "zz", "aggregation": "sum"}, {"data": data})
        assert "no column 'zz'" in missing
        [text] = check_kpi({"column": "s", "aggregation": "sum"}, {"data": data})
        assert "numeric" in text
        assert check_kpi({"column": "s", "aggregation": "count"}, {"data": data}) == []

    def test_the_missing_column_message_caps_the_column_list(self):
        import pandas as pd

        data = pd.DataFrame({f"c{i}": [1] for i in range(30)})
        [text] = check_kpi({"column": "zz", "aggregation": "sum"}, {"data": data})
        assert "c19" in text and "c20" not in text and "and 10 more" in text

    def test_the_kpi_allows_a_column_whose_kind_is_unknown(self, monkeypatch):
        import panel_flowdash.queryable as queryable

        class Stub:
            def schema(self):
                return {"x": queryable.ColumnMeta(name="x", dtype="float64")}

        monkeypatch.setattr(queryable, "try_as_queryable", lambda data: Stub())
        assert check_kpi({"column": "x", "aggregation": "sum"}, {"data": object()}) == []

    def test_a_cosmetic_change_does_not_aggregate_again(self, monkeypatch):
        import pandas as pd

        import panel_flowdash.queryable as queryable

        calls = []
        real = queryable.queryable_aggregate
        monkeypatch.setattr(
            queryable, "queryable_aggregate", lambda *a, **k: calls.append(1) or real(*a, **k)
        )
        kpi = KPI(data=pd.DataFrame({"n": [1, 2, 3]}), column="n", aggregation="sum")
        assert len(calls) == 1
        kpi.label = "Total"
        kpi.prefix = "$"
        assert len(calls) == 1
        kpi.aggregation = "mean"
        assert len(calls) == 2

    async def test_a_kpi_saved_with_unreadable_values_stays_editable(self):
        from panel_flowdash.agent import DashboardOps
        from panel_flowdash.asset_store import AssetItem, AssetModel

        model = AssetModel("d", "local", "Old")
        model.items = [
            AssetItem(
                "kpi",
                "Widgets/KPI",
                config={"format": "garbage", "thresholds": [[50, "error"], [2]]},
            )
        ]
        editor = FlowDash(notifications=False)
        editor.load_model(model)
        ops = DashboardOps(editor)
        config = ops.set_config(ops._names()["kpi"], {"label": "Revenue"})
        assert config["label"] == "Revenue"
        assert config["format"] == "garbage" and config["thresholds"] == [[50, "error"], [2]]
        assert any("not a number format" in w for w in ops.last_check.warnings)
        saved = editor.to_model().items[0].config
        assert saved["format"] == "garbage" and saved["thresholds"] == [[50, "error"], [2]]
        editor.dispose()
        await _settle(0.1)

    async def test_a_loaded_dashboard_warns_about_its_format(self):
        from panel_flowdash.agent import DashboardOps

        editor = FlowDash(notifications=False)
        editor.import_dashboard(
            "flowdash: 1\ntitle: Fraud\nnodes:\n"
            "  loss: {component: Widgets/KPI, config: {format: '$,.0f'}, position: [0, 0]}\n"
        )
        issues = DashboardOps(editor).validate()
        assert [(i.path, i.message, i.severity) for i in issues] == [
            (
                "nodes.loss.config",
                "'$,.0f' is not a number format; put the currency symbol in the prefix "
                "and use ',.0f' as the format.",
                "warning",
            )
        ]
        editor.dispose()
        await _settle(0.1)

    async def test_the_agent_is_refused_too(self):
        from panel_flowdash.agent import DashboardOps, OperationError

        editor = FlowDash(notifications=False)
        editor.new_dashboard("KPIs")
        ops = DashboardOps(editor)
        name = ops.add_node("Widgets/KPI", name="total")
        with pytest.raises(OperationError, match="not a number format"):
            ops.set_config(name, {"format": "garbage"})
        with pytest.raises(OperationError, match="not a color"):
            ops.set_config(name, {"thresholds": [[1, "nope;}"]]})
        ops.set_config(name, {"format": ",.1f", "thresholds": [[1, "red"]]})
        editor.dispose()
        await _settle(0.1)


async def test_the_inspector_edits_a_placed_kpi():
    editor = FlowDash(notifications=False, history_coalesce=0)
    node = editor.add_component("Widgets/KPI")
    select_on_canvas(editor._flow, node_id=node)
    body = pn.Column(*editor._inspector._body)
    (field,) = body.select(FormatInput)
    (thresholds,) = body.select(ThresholdsInput)
    await _settle()
    field._preset.value = ",.0f"
    await _settle()
    thresholds._add.clicks += 1
    await _settle()
    config = editor._tile_items[0]["config"]
    assert config["format"] == ",.0f" and config["thresholds"] == [[100, "error"]]
    assert editor._component_instances[node].thresholds == [[100, "error"]]
    editor.dispose()
    await _settle(0.1)


def test_color_change_keeps_previous_limit_when_limit_cleared():
    widget = ThresholdsInput(value=[[50, "error"], [100, "success"]])
    row, picker = widget._rows[0]
    number, select = row.objects[0], row.objects[1]

    number.value = None
    select.value = "primary"
    assert widget.value == [[50, "primary"], [100, "success"]]
    assert number.value == 50

    number.value = None
    picker.value = "#123456"
    assert widget.value == [[50, "#123456"], [100, "success"]]
    assert number.value == 50
