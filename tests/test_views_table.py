"""Unit tests for built-in Views/Table with typed Tabulator formatters and Queryable push-down."""

from __future__ import annotations

import re

import duckdb
import narwhals as nw
import pandas as pd
import panel as pn
import polars as pl
import pyarrow as pa
import pytest

from panel_flowdash import (
    TABLE_SETTINGS,
    FlowDash,
    Predicate,
    Selection,
    Table,
    check_table,
    tabulator_options,
)
from panel_flowdash.agent.ops import DashboardOps
from panel_flowdash.export.build import ExportContext
from panel_flowdash.views.table import (
    TABLE_ID,
    frozen_column,
    set_frozen_column,
    table_fields,
)
from tests._helpers.view_sources import source_of
from tests._helpers.views import SpyQueryable


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "state": ["TX", "CA", "NY", "TX"],
            "turbines": [100, 80, 30, 50],
            "capacity": [1234.56, 890.12, 345.67, 600.0],
            "active": [True, True, False, True],
            "secret_col": ["x", "y", "z", "w"],
        }
    )


def _unwrapped(formatter):
    """Return a formatter Tabulator gets wrapped to leave missing values empty, by the name it wraps."""
    name = re.search(r"lookupFormatter\('(\w+)'\)", formatter["type"].js_code).group(1)
    return {**formatter, "type": name}


class TestTableValidationAndOptions:
    def test_check_table_validates_formatters_titles_widths_and_sorters(self):
        spec = {
            "page_size": 25,
            "layout": "fit_columns",
            "show_index": False,
            "header_filters": True,
            "frozen_columns": ["state"],
            "hidden_columns": ["secret_col"],
            "sorters": [{"field": "capacity", "dir": "desc"}],
            "formatters": {
                "turbines": "number",
                "capacity": {"type": "money", "symbol": "$", "decimals": 1},
                "active": {"type": "tickCross", "allowEmpty": True},
            },
            "titles": {"capacity": "Capacity (MW)"},
            "widths": {"state": 100},
        }
        cols = ["state", "turbines", "capacity", "active", "secret_col"]
        checked = check_table(spec, cols)
        assert checked == spec
        assert table_fields(checked) == {"state", "secret_col", "capacity", "turbines", "active"}

        opts = tabulator_options(checked, whole_columns=("turbines",))
        assert opts["pagination"] == "remote"
        assert _unwrapped(opts["formatters"]["turbines"]) == {
            "type": "money",
            "symbol": "",
            "precision": 0,
        }
        assert _unwrapped(opts["formatters"]["capacity"]) == {
            "type": "money",
            "symbol": "$",
            "precision": 1,
        }
        assert opts["formatters"]["active"] == {"type": "tickCross", "allowEmpty": True}

    @pytest.mark.parametrize("name", ["number", "money", "progress", "star", "traffic"])
    def test_formatters_of_numbers_leave_a_missing_value_empty(self, name):
        formatter = tabulator_options({"formatters": {"a": name}})["formatters"]["a"]
        code = formatter["type"].js_code
        assert "isNaN(value))) { return ''; }" in code
        assert _unwrapped(formatter)["type"] == ("money" if name == "number" else name)

    @pytest.mark.parametrize("name", ["plaintext", "textarea", "tickCross", "color"])
    def test_other_formatters_are_handed_to_tabulator_as_they_are(self, name):
        assert tabulator_options({"formatters": {"a": name}})["formatters"]["a"] == name

    def test_check_table_refuses_unsafe_formatters_and_html(self):
        with pytest.raises(ValueError, match="Unknown table option"):
            check_table({"bogus": 1}, ["a"])
        with pytest.raises(ValueError, match="use one of"):
            check_table({"formatters": {"a": "html"}}, ["a"])
        with pytest.raises(ValueError, match="without HTML"):
            check_table({"formatters": {"a": {"type": "money", "symbol": "<b>$</b>"}}}, ["a"])
        with pytest.raises(ValueError, match="without HTML"):
            check_table({"titles": {"a": "<script>x</script>"}}, ["a"])
        with pytest.raises(ValueError, match="decimals"):
            check_table({"formatters": {"a": {"type": "number", "decimals": 20}}}, ["a"])
        for key in ("color", "legendColor"):
            for bad in (
                "red;background:url(x)",
                "url(https://x.test/a)",
                3,
                "expression(alert(1))",
            ):
                with pytest.raises(ValueError, match=r"CSS color|without HTML"):
                    check_table({"formatters": {"a": {"type": "progress", key: bad}}}, ["a"])
            for good in ("steelblue", "#4682b4", "rgba(70, 130, 180, 0.5)"):
                check_table({"formatters": {"a": {"type": "progress", key: good}}}, ["a"])
        with pytest.raises(ValueError, match="No column"):
            check_table({"hidden_columns": ["nope"]}, ["a"])

    def test_frozen_column_helpers_and_settings(self):
        spec: dict = {}
        assert frozen_column(spec) is None
        set_frozen_column(spec, "state")
        assert spec["frozen_columns"] == ["state"]
        assert frozen_column(spec) == "state"
        set_frozen_column(spec, None)
        assert "frozen_columns" not in spec
        assert any(s.key == "frozen_columns" and s.of == "data" for s in TABLE_SETTINGS)


class TestTableView:
    def test_paging_and_sorting_reuse_the_filtered_count(self, monkeypatch):
        counts = []
        length = nw.len

        def counted():
            counts.append(1)
            return length()

        monkeypatch.setattr(nw, "len", counted)
        view = Table(
            data=duckdb.sql("SELECT i, i%2 AS g FROM range(100) t(i)"), spec={"page_size": 10}
        )
        table = view._rendered
        assert table.count == 100
        table.page = 3
        table.sorters = [{"field": "i", "dir": "desc"}]
        assert table.value.i.tolist() == list(range(99, 89, -1))
        assert len(counts) == 1
        table.filters = [{"field": "g", "type": "=", "value": 0}]
        table.page = 2
        assert table.count == 50 and len(counts) == 2
        view.__flowdash_apply_selections__([Selection((Predicate("i", "ge", 80),))])
        assert table.count == 10 and len(counts) == 3

    def test_duckdb_selection_pages_in_sql_and_resets_to_first_page(self):
        rows = duckdb.sql("SELECT i FROM range(1000) t(i)")
        view = Table(data=rows, spec={"page_size": 10})
        table = view._rendered
        assert table.count == 1000 and len(table.value) == 10
        table.page = 3
        assert table.value.i.tolist() == list(range(20, 30))
        view.__flowdash_apply_selections__([Selection((Predicate("i", "range", (950, 970)),))])
        assert view._rendered is table
        assert table.page == 1 and table.count == 21
        assert table.value.i.tolist() == list(range(950, 960))
        table.page = 3
        assert table.value.i.tolist() == [970]
        view.__flowdash_apply_selections__([])
        assert table.page == 1 and table.count == 1000

    def test_renders_across_backends_and_pushes_projection_and_limit(self):
        pdf = _sample_df()
        pl_lf = pl.from_pandas(pdf).lazy()
        pa_tbl = pa.Table.from_pandas(pdf)
        con = duckdb.connect(":memory:")
        con.register("src", pdf)
        duck_rel = con.sql("SELECT * FROM src")

        for native in (pdf, pl_lf, pa_tbl, duck_rel):
            view = Table(data=native)
            assert view._error == ""
            assert isinstance(view._rendered, pn.widgets.Tabulator)
            assert len(view._rendered.value) == 4

        spy = SpyQueryable(nw.from_native(pdf))
        view = Table(
            data=spy,
            spec={
                "hidden_columns": ["secret_col"],
                "formatters": {"turbines": "number", "capacity": "number"},
                "titles": {"capacity": "Capacity MW"},
            },
            row_limit=2,
        )
        assert ("select", ("state", "turbines", "capacity", "active")) in spy.log
        assert ("to_frame", 3) in spy.log
        assert len(view._rendered.value) == 2
        assert "secret_col" not in view._rendered.value.columns
        assert _unwrapped(view._rendered.formatters["turbines"]) == {
            "type": "money",
            "symbol": "",
            "precision": 0,
        }
        assert _unwrapped(view._rendered.formatters["capacity"]) == {
            "type": "money",
            "symbol": "",
            "precision": 2,
        }

    def test_global_filters_opt_out_selection_and_export(self):
        spy = SpyQueryable(nw.from_native(_sample_df()), reject_columns={"active"})

        SpySource = source_of(spy, "Spy Source")

        editor = FlowDash({"Test/SpySource": SpySource}, notifications=False)
        ops = DashboardOps(editor)
        ops.add_node("Test/SpySource", {}, name="src")
        ops.add_node(
            TABLE_ID,
            {"spec": {"hidden_columns": ["secret_col"], "titles": {"capacity": "MW"}}},
            name="tbl",
        )
        ops.connect("src.data", "tbl.data")
        tbl_iid = ops._instance("tbl")
        tbl = editor._component_instances[tbl_iid]

        editor.set_filters(
            [
                {"column": "state", "label": "State", "value": ["TX"]},
                {"column": "active", "label": "Active", "value": [True]},
            ]
        )
        assert list(tbl._rendered.value["state"]) == ["TX", "TX"]
        _, hint, detail = editor._global_filters.notes(tbl_iid)
        assert "Active" in hint
        assert "rejected by backend" in detail

        # Incoming cross-filter selection composes with global filters
        tbl.__flowdash_apply_selections__(
            [Selection(predicates=(Predicate("turbines", "ge", 80),))]
        )
        assert list(tbl._rendered.value["turbines"]) == [100]

        # Export drops hidden_columns and applies titles
        exported = tbl.__export__(ExportContext(format="html", node="tbl"))
        assert "secret_col" not in exported.columns
        assert "MW" in exported.columns
        assert len(exported.rows) == 1
        editor.dispose()


class TestTableReviewFixes:
    def test_sorters_apply_before_the_row_limit(self):
        df = pl.DataFrame({"id": list(range(10)), "amount": [(i * 7) % 10 for i in range(10)]})
        view = Table(
            data=df.lazy(),
            spec={"sorters": [{"field": "amount", "dir": "desc"}]},
            row_limit=3,
        )
        assert view._rendered.value["amount"].tolist() == [9, 8, 7]

    def test_sorted_columns_are_fetched_even_when_hidden(self):
        spy = SpyQueryable(nw.from_native(_sample_df()))
        view = Table(
            data=spy,
            spec={
                "hidden_columns": ["secret_col", "turbines"],
                "sorters": [{"field": "turbines", "dir": "desc"}],
                "frozen_columns": ["state"],
            },
        )
        selected = next(args for name, args in spy.log if name == "select")
        assert "turbines" in selected
        assert "secret_col" not in selected
        assert view._rendered.hidden_columns == ["turbines"]

    def test_truncation_is_reported_with_table_wording(self):
        view = Table(data=_sample_df(), row_limit=2)
        assert view._summary({}, view._last_frame) == (
            "Table, first 2 rows (more not shown), 5 columns"
        )
        assert "sorting and column filters apply to those rows only" in view.truncation_note

        captions = []

        class Ctx:
            def table(self, frame, caption=""):
                captions.append(caption)

        view.__export__(Ctx())
        assert captions == [view.truncation_note]

    def test_untruncated_table_has_no_note(self):
        view = Table(data=_sample_df())
        assert view.truncation_note is None
        assert view._summary({}, view._last_frame).startswith("Table, 4 rows")

    @pytest.mark.parametrize(
        "titles",
        [{"turbines": "state"}, {"turbines": "Count", "capacity": "Count"}],
    )
    def test_colliding_titles_are_rejected(self, titles):
        with pytest.raises(ValueError, match=r"already a column|needs its own title"):
            check_table({"titles": titles}, list(_sample_df().columns))

    def test_integer_columns_come_from_the_frame(self):
        view = Table(
            data=pd.DataFrame({"a": [1, 2], "b": [1.5, 2.5]}),
            spec={"formatters": {"a": "number", "b": "number"}},
        )
        assert view._rendered.formatters["a"]["precision"] == 0
        assert view._rendered.formatters["b"]["precision"] == 2

    def test_frozen_column_returns_the_first_of_several(self):
        assert frozen_column({"frozen_columns": ["a", "b"]}) == "a"
