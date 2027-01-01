"""Limits that keep one person's dashboard, upload or download from exhausting the shared server."""

import asyncio
import base64
import datetime
import io
import json
import re
import sys
import threading
import time
import types
import zipfile

import pandas as pd
import pytest

from panel_flowdash import project
from panel_flowdash.agent.yaml_format import MAX_EXPORT_SIZE, read_dashboard_text
from panel_flowdash.asset_store import MAX_DASHBOARD_FILE_BYTES
from panel_flowdash.export import pdf
from panel_flowdash.export.build import ExportUnavailable
from panel_flowdash.favicon import MAX_ICON_BYTES, write_icon
from panel_flowdash.project import (
    MAX_ALIASED_CHARS,
    ProjectError,
    parse_project_data,
)
from panel_flowdash.spec_settings import SpecTextError, parse_spec_yaml
from panel_flowdash.transforms import MAX_FORMAT_PRECISION, MAX_FORMAT_WIDTH
from panel_flowdash.ui.number_widgets import format_example, format_problem
from panel_flowdash.views import grid as grid_module
from panel_flowdash.views.base import MAX_ROW_LIMIT
from panel_flowdash.views.grid import MAX_GRID_CELLS, Grid, check_grid
from panel_flowdash.views.table import MAX_PAGE_SIZE, Table, _page_size, check_table
from panel_flowdash.widgets import _format_number, check_kpi

WIDE = f">{MAX_FORMAT_WIDTH + 1}"
PRECISE = f",.{MAX_FORMAT_PRECISION + 1}f"


def _laughs(levels: int, fanout: int = 10) -> str:
    """YAML whose aliases expand to ``fanout ** levels`` values from a few lines."""
    lines = ["a0: &a0 x"]
    for i in range(1, levels + 1):
        lines.append(f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * fanout)}]")
    return "\n".join(lines) + "\n"


def _merge_chain(levels: int, fanout: int = 10) -> list[str]:
    """Anchored mappings whose merge keys copy ``10 * fanout ** levels`` entries in all."""
    chain = ["&a0 {" + ", ".join(f"k{i}: {i}" for i in range(10)) + "}"]
    for i in range(1, levels + 1):
        chain.append(f"&a{i} {{<<: [{', '.join([f'*a{i - 1}'] * fanout)}]}}")
    return chain


def _merges(levels: int) -> str:
    return "".join(f"a{i}: {mapping}\n" for i, mapping in enumerate(_merge_chain(levels)))


def _empty_merges(entries: int) -> str:
    """YAML whose ``entries`` mappings each merge a list of ``entries`` empty mappings."""
    text = "e: &e {}\n" + f"s: &s [{', '.join(['*e'] * entries)}]\n"
    return text + "".join(f"m{i}: {{<<: *s}}\n" for i in range(entries))


def _repeated_text(levels: int, size: int = 50_000) -> str:
    """YAML whose aliases repeat one long string ``10 ** levels`` times."""
    text = f's: &s "{"x" * size}"\nl1: &l1 [{", ".join(["*s"] * 10)}]\n'
    for i in range(2, levels + 1):
        text += f"l{i}: &l{i} [{', '.join([f'*l{i - 1}'] * 10)}]\n"
    return text


def _repeated_keys(size: int, mappings: int = 100) -> str:
    """YAML whose *mappings* each use one long anchored string as their key."""
    return f's: &s "{"x" * size}"\nm: [{", ".join(["{*s : 1}"] * mappings)}]\n'


def _row_group_reads(monkeypatch) -> list:
    """Record the bytes each Parquet row group holds once it is read."""
    import pyarrow.parquet as pq

    sizes = []
    read = pq.ParquetFile.read_row_group

    def read_row_group(self, *args, **kwargs):
        group = read(self, *args, **kwargs)
        sizes.append(group.nbytes)
        return group

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", read_row_group)
    return sizes


def _missing_as_none(column) -> list:
    """pandas 3 reads missing text as NaN where pandas 2 reads None."""
    return [None if pd.isna(value) else value for value in column.tolist()]


def _parquet(table, **options) -> bytes:
    import pyarrow.parquet as pq

    data = io.BytesIO()
    pq.write_table(table, data, **options)
    return data.getvalue()


def _repeating_workbook(text: str, rows: int) -> bytes:
    """An XLSX whose cells all refer to one shared string, as a crafted file can."""
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["name"])
    plain = io.BytesIO()
    book.save(plain)
    cells = '<row r="1"><c r="A1" t="inlineStr"><is><t>name</t></is></c></row>' + "".join(
        f'<row r="{n}"><c r="A{n}" t="s"><v>0</v></c></row>' for n in range(2, rows + 2)
    )
    shared = (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" '
        f'uniqueCount="1"><si><t>{text}</t></si></sst>'
    )
    out = io.BytesIO()
    with zipfile.ZipFile(plain) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name).decode()
            if name == "xl/worksheets/sheet1.xml":
                data = re.sub(
                    r"<sheetData>.*</sheetData>", f"<sheetData>{cells}</sheetData>", data
                )
            elif name == "[Content_Types].xml":
                data = data.replace(
                    "</Types>",
                    '<Override PartName="/xl/sharedStrings.xml" ContentType="application/'
                    'vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
                )
            elif name == "xl/_rels/workbook.xml.rels":
                data = data.replace(
                    "</Relationships>",
                    '<Relationship Id="rIdShared" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
                    "</Relationships>",
                )
            dst.writestr(name, data)
        dst.writestr("xl/sharedStrings.xml", shared)
    return out.getvalue()


class TestKPIFormat:
    @pytest.mark.parametrize("spec", [WIDE, PRECISE])
    def test_a_spec_beyond_the_bounds_falls_back_to_the_default_format(self, spec):
        assert _format_number(1234.5, spec) == "1,234.50"
        assert _format_number(3.0, spec) == "3"

    def test_a_spec_within_the_bounds_still_formats(self):
        assert _format_number(1234.5, ",.1f") == "1,234.5"
        assert _format_number(0.5, f">{MAX_FORMAT_WIDTH}").strip() == "0.5"
        assert format_problem(f".{MAX_FORMAT_PRECISION}f") is None

    @pytest.mark.parametrize("spec", [WIDE, PRECISE])
    def test_the_inspector_and_the_check_refuse_a_spec_beyond_the_bounds(self, spec):
        assert "exceeds the maximum" in format_problem(spec)
        with pytest.raises(ValueError, match="exceeds the maximum"):
            format_example(spec)
        assert any("exceeds the maximum" in problem for problem in check_kpi({"format": spec}, {}))


class TestFormatSpecDigits:
    @pytest.mark.parametrize("spec", ["9" * 5000 + "f", "." + "9" * 5000 + "f"])
    def test_a_spec_with_more_digits_than_python_reads_is_refused(self, spec):
        assert "exceeds the maximum" in format_problem(spec)
        assert "5,000 digits" in format_problem(spec)
        assert _format_number(1234.5, spec) == "1,234.50"

    def test_leading_zeros_do_not_count_against_the_bounds(self):
        assert format_problem("0" * 5000 + "5.1f") is None

    def test_a_spec_that_is_not_text_falls_back_to_the_default_format(self):
        assert _format_number(1234.5, 123) == "1,234.50"


class TestYAMLAliases:
    def test_a_spec_whose_aliases_expand_past_the_budget_is_refused(self):
        with pytest.raises(SpecTextError, match="aliases repeat more than"):
            parse_spec_yaml(_laughs(6))

    def test_a_spec_nested_too_deeply_is_refused(self):
        with pytest.raises(SpecTextError, match="nested deeper"):
            parse_spec_yaml("a: " + "[" * 200 + "]" * 200 + "\n")

    def test_a_spec_may_still_reuse_an_anchor(self):
        spec, _ = parse_spec_yaml(
            "base: &base {type: quantitative, title: Wind}\n"
            "encoding: {x: *base, y: {<<: *base, title: Gust}}\n"
        )
        assert spec["encoding"]["x"] == {"type": "quantitative", "title": "Wind"}
        assert spec["encoding"]["y"] == {"type": "quantitative", "title": "Gust"}

    def test_a_project_file_whose_aliases_expand_past_the_budget_is_refused(self):
        with pytest.raises(ProjectError, match="Aliases repeat more than"):
            parse_project_data(_laughs(6), "flowdash.yaml")

    def test_a_recursive_alias_in_a_project_file_is_refused(self):
        with pytest.raises(ProjectError, match="Nested deeper"):
            parse_project_data("a: &a [*a]\n", "flowdash.yaml")

    def test_a_project_file_may_still_reuse_an_anchor(self):
        data, positions = parse_project_data(
            "defaults: &d {theme: dark}\nsettings: {<<: *d, title: Wind}\nother: *d\n"
        )
        assert data["settings"] == {"theme": "dark", "title": "Wind"}
        assert data["other"] == {"theme": "dark"}
        assert positions[("other",)] == (3, 1)

    def test_a_project_file_whose_merge_keys_expand_past_the_budget_is_refused(self):
        start = time.monotonic()
        with pytest.raises(ProjectError, match="Aliases repeat more than"):
            parse_project_data(_merges(7), "flowdash.yaml")
        assert time.monotonic() - start < 5

    def test_a_merge_key_that_merges_itself_is_refused(self):
        with pytest.raises(ProjectError, match="Nested deeper"):
            parse_project_data("a: &a {<<: *a}\n", "flowdash.yaml")

    @pytest.mark.parametrize(
        "text",
        [
            "a: &a {<<: *a}\n",
            "a: &a {<<: [*a]}\n",
            "a: &a {b: {<<: *a}}\n",
            "a: &a {b: &b {<<: *a}, <<: *b}\n",
        ],
        ids=["itself", "in-a-list", "from-inside", "through-another"],
    )
    def test_a_spec_whose_merge_key_merges_a_mapping_that_holds_it_is_refused(self, text):
        with pytest.raises(SpecTextError, match="merges a mapping that holds it"):
            parse_spec_yaml(text)

    def test_a_spec_may_merge_one_anchor_at_several_depths(self):
        spec, _ = parse_spec_yaml("base: &b {x: 1}\nc: {<<: *b, d: {<<: *b}}\n")
        assert spec["c"] == {"x": 1, "d": {"x": 1}}

    @pytest.mark.parametrize(
        "parse", [parse_spec_yaml, parse_project_data], ids=["spec", "project"]
    )
    @pytest.mark.parametrize("aliased", [False, True], ids=["direct", "aliased"])
    @pytest.mark.parametrize(
        "value",
        [
            "!!set {? a, ? b}",
            "!!pairs [a: 1, b: 2]",
            "!!pairs [a: !!set {? x}]",
            "!!omap [a: 1, b: 2]",
            "!!omap [a: 1, a: 2]",
            "!!binary aGVsbG8=",
            "!!python/name:os.system",
            "!local text",
            "[1, {k: !!set {? x}}]",
            "{<<: !!set {? a}}",
            "{<<: !!omap [x: 1]}",
            "{<<: !!pairs [x: 1]}",
            "{<<: !local [{x: 1}]}",
        ],
        ids=[
            "set",
            "pairs",
            "set-in-pairs",
            "omap",
            "omap-duplicate-keys",
            "binary",
            "python",
            "local",
            "nested-set",
            "merged-set",
            "merged-omap",
            "merged-pairs",
            "merged-local-list",
        ],
    )
    def test_a_value_that_is_not_json_shaped_is_refused(self, parse, aliased, value):
        if aliased:
            text = f"v: &v {value}\n" + "".join(
                f"l{i}: &l{i} [{', '.join([f'*{prev}'] * 10)}]\n"
                for i, prev in enumerate(["v", "l0", "l1", "l2"])
            )
        else:
            text = f"v: {value}\n"
        error = SpecTextError if parse is parse_spec_yaml else ProjectError
        with pytest.raises(error, match="must be text, numbers"):
            parse(text)

    @pytest.mark.parametrize(
        "parse", [parse_spec_yaml, parse_project_data], ids=["spec", "project"]
    )
    @pytest.mark.parametrize("levels", [1, 4])
    def test_aliased_integers_count_their_digits_against_the_budget(self, parse, levels):
        digits = 4000 if levels == 1 else 1000
        aliases = MAX_ALIASED_CHARS // digits + 10 if levels == 1 else 10
        text = f"i: &i {'9' * digits}\nl1: &l1 [{', '.join(['*i'] * aliases)}]\n"
        for i in range(2, levels + 1):
            text += f"l{i}: &l{i} [{', '.join([f'*l{i - 1}'] * 10)}]\n"
        error = SpecTextError if parse is parse_spec_yaml else ProjectError
        with pytest.raises(error, match="characters"):
            parse(text)

    @pytest.mark.parametrize(
        "parse", [parse_spec_yaml, parse_project_data], ids=["spec", "project"]
    )
    @pytest.mark.parametrize(
        "text",
        [
            "i: " + "9" * 4500,
            "i: 0x" + "f" * 5000,
            # Fewer than 4,300 characters, but more than 4,300 decimal digits.
            "i: 0x" + "f" * 4000,
            "? 0x" + "f" * 4000 + "\n: 1",
        ],
        ids=["decimal", "hex", "short-hex", "short-hex-key"],
    )
    def test_an_integer_past_pythons_digit_limit_is_refused(self, parse, text):
        error = SpecTextError if parse is parse_spec_yaml else ProjectError
        with pytest.raises(error, match="at most 4,300 digits"):
            parse(text + "\n")

    @pytest.mark.parametrize(
        "parse", [parse_spec_yaml, parse_project_data], ids=["spec", "project"]
    )
    @pytest.mark.parametrize(
        "text",
        [
            "x: 2024-02-30\n",
            "x: !!int abc\n",
            "x: !!bool notabool\n",
            "x: !!bool ''\n",
            "x: !!int ''\n",
            "x: !!int 0x\n",
            "x: !!float ''\n",
            "x: !!float 1e\n",
        ],
        ids=[
            "date",
            "int",
            "bool",
            "empty-bool",
            "empty-int",
            "bare-hex",
            "empty-float",
            "exponent",
        ],
    )
    def test_a_scalar_its_tag_cannot_read_is_refused(self, parse, text):
        error = SpecTextError if parse is parse_spec_yaml else ProjectError
        with pytest.raises(error, match="Not valid YAML"):
            parse(text)

    def test_json_shaped_values_and_core_tags_are_still_read(self):
        text = (
            "a: 1\nb: 2.5\nc: true\nd: null\ne: text\nf: 2024-01-31\n"
            'g: !!str 123\nh: !!int "5"\ni: [1, {j: k}]\nbig: ' + "9" * 4300 + "\n"
        )
        spec, _ = parse_spec_yaml(text)
        expected = {
            "a": 1,
            "b": 2.5,
            "c": True,
            "d": None,
            "e": "text",
            "f": "2024-01-31",
            "g": "123",
            "h": 5,
            "i": [1, {"j": "k"}],
            "big": int("9" * 4300),
        }
        assert spec == expected
        data, _ = parse_project_data(text)
        assert data == {**expected, "f": datetime.date(2024, 1, 31)}

    def test_merge_keys_that_repeat_empty_mappings_are_refused(self):
        with pytest.raises(ProjectError, match="Aliases repeat more than"):
            parse_project_data(_empty_merges(2000), "flowdash.yaml")

    def test_a_spec_whose_merge_keys_repeat_empty_mappings_is_refused(self):
        start = time.monotonic()
        with pytest.raises(SpecTextError, match="merge keys merge more than"):
            parse_spec_yaml(_empty_merges(2000))
        assert time.monotonic() - start < 5

    def test_a_spec_whose_mappings_all_merge_one_anchor_is_refused(self):
        text = "e: &e {a: 1}\n" + "".join(f"m{i}: {{<<: *e, k: {i}}}\n" for i in range(1000))
        with pytest.raises(SpecTextError, match="merge keys merge more than"):
            parse_spec_yaml(text)

    def test_a_spec_may_merge_one_anchor_into_many_encodings(self):
        text = "base: &b {type: quantitative, axis: {grid: false}}\n" + "".join(
            f"e{i}: {{<<: *b, field: f{i}}}\n" for i in range(40)
        )
        spec, _ = parse_spec_yaml(text)
        assert spec["e39"] == {"type": "quantitative", "axis": {"grid": False}, "field": "f39"}

    def test_a_mapping_key_is_refused_without_being_built(self):
        # The merge keys sit in the key alone, which no other value reaches.
        start = time.monotonic()
        with pytest.raises(ProjectError, match="Keys must be text"):
            parse_project_data(f"? [{', '.join(_merge_chain(7))}]\n: 1\n", "flowdash.yaml")
        assert time.monotonic() - start < 5

    def test_a_spec_whose_merge_keys_chain_is_read_without_copying(self):
        spec, _ = parse_spec_yaml(_merges(7))
        assert spec["a7"] == {f"k{i}": i for i in range(10)}

    @pytest.mark.parametrize("levels", [1, 4])
    def test_a_spec_whose_aliases_repeat_too_much_text_is_refused(self, levels):
        text = _repeated_text(levels, size=MAX_ALIASED_CHARS // 10**levels + 1)
        with pytest.raises(SpecTextError, match="characters"):
            parse_spec_yaml(text)

    def test_a_project_file_whose_aliases_repeat_too_much_text_is_refused(self):
        with pytest.raises(ProjectError, match="characters"):
            parse_project_data(_repeated_text(4), "flowdash.yaml")

    def test_a_spec_whose_aliased_keys_repeat_too_much_text_is_refused(self):
        with pytest.raises(SpecTextError, match="characters"):
            parse_spec_yaml(_repeated_keys(MAX_ALIASED_CHARS // 100 + 1))

    def test_a_project_file_whose_aliased_keys_repeat_too_much_text_is_refused(self):
        with pytest.raises(ProjectError, match="characters"):
            parse_project_data(_repeated_keys(MAX_ALIASED_CHARS // 100 + 1), "flowdash.yaml")

    @pytest.mark.parametrize(
        "key", ["[*s, *s]", "{k: *s}", "[*l]"], ids=["list", "mapping", "aliased-list"]
    )
    def test_a_spec_with_a_mapping_or_list_key_is_refused(self, key):
        with pytest.raises(SpecTextError, match="keys must be text"):
            parse_spec_yaml(f"s: &s xyz\nl: &l [1, 2]\n? {key}\n: 1\n")

    def test_a_spec_with_aliased_keys_within_the_budget_is_read(self):
        spec, _ = parse_spec_yaml(_repeated_keys(1000, mappings=3))
        assert spec["m"] == [{"x" * 1000: 1}] * 3
        data, _ = parse_project_data(_repeated_keys(1000, mappings=3))
        assert data["m"] == [{"x" * 1000: 1}] * 3

    def test_a_spec_may_use_numbers_and_dates_as_keys(self):
        spec, _ = parse_spec_yaml("1: a\n2024-01-31: b\n2.5: c\n")
        assert spec == {"1": "a", "2024-01-31": "b", "2.5": "c"}

    def test_aliased_text_within_the_budget_is_read(self):
        spec, _ = parse_spec_yaml(_repeated_text(1, size=1000))
        assert spec["l1"] == ["x" * 1000] * 10
        data, _ = parse_project_data(_repeated_text(1, size=1000))
        assert data["l1"] == ["x" * 1000] * 10

    def test_a_spec_whose_alias_refers_to_itself_does_not_expand(self):
        # ruamel's round-trip reader breaks the cycle while it reads, before the budget runs.
        assert parse_spec_yaml("a: &a [*a]\n")[0] == {"a": [None]}

    def test_the_budget_counts_only_repeated_values(self, monkeypatch):
        # A smaller budget checks the same count without parsing 100,000 lines.
        budget = 50
        monkeypatch.setattr(project, "MAX_ALIASED_VALUES", budget)
        lines = "\n".join(f"k{i}: {i}" for i in range(budget + 10))
        data, _ = parse_project_data(lines)
        assert len(data) == budget + 10
        with pytest.raises(ProjectError, match="Aliases repeat more than 50 values"):
            parse_project_data(_laughs(2))


class TestWebTableDecoding:
    # One long string the cells repeat: small on disk, large once each cell is copied.
    # openpyxl reads at most Excel's 32,767 characters of a cell.
    TEXT = "x" * 30_000

    @pytest.fixture(autouse=True)
    def web_decoder(self):
        pytest.importorskip("httpx")
        from panel_flowdash.web_tables.extract import MAX_DECODED_BYTES, _download

        self.rows = MAX_DECODED_BYTES // len(self.TEXT) + 10
        self.download = _download

    def test_an_xlsx_whose_shared_strings_expand_past_the_budget_is_refused(self):
        data = _repeating_workbook(self.TEXT, self.rows)
        assert len(data) < 100_000
        with pytest.raises(ValueError, match="Workbook too large"):
            self.download("xlsx", data)

    def test_an_xlsx_within_the_budget_is_read(self):
        frame = self.download("xlsx", _repeating_workbook(self.TEXT, 10))
        assert frame.shape == (10, 1)
        assert frame["name"].iloc[0] == self.TEXT

    def test_a_parquet_whose_dictionary_expands_past_the_budget_is_refused(self):
        data = io.BytesIO()
        pd.DataFrame({"name": [self.TEXT] * self.rows}).to_parquet(data, index=False)
        assert len(data.getvalue()) < 1_000_000
        with pytest.raises(ValueError, match="Parquet file too large"):
            self.download("parquet", data.getvalue())

    def test_a_parquet_within_the_budget_is_read_in_full(self):
        data = io.BytesIO()
        frame = pd.DataFrame({"n": range(5000), "name": ["a", "b"] * 2500})
        frame.to_parquet(data, index=False)
        pd.testing.assert_frame_equal(self.download("parquet", data.getvalue()), frame)

    def test_a_parquet_whose_dictionary_columns_expand_past_the_budget_is_refused_unread(
        self, monkeypatch
    ):
        import pyarrow as pa

        entries = pa.DictionaryArray.from_arrays(
            pa.array([0] * 1024, pa.int32()), pa.array([self.TEXT])
        )
        # Without the stored Arrow schema nothing but the reader keeps the columns dictionaries.
        data = _parquet(pa.table({f"c{i}": entries for i in range(10)}), store_schema=False)
        reads = _row_group_reads(monkeypatch)
        with pytest.raises(ValueError, match="Parquet file too large"):
            self.download("parquet", data)
        # The ten columns decode to 300 MB; read as dictionaries they hold a few hundred KB.
        assert reads and max(reads) < 50_000_000

    @pytest.mark.parametrize("kind", ["string_view", "binary_view"])
    def test_a_parquet_whose_view_columns_expand_past_the_budget_is_refused_unread(
        self, kind, monkeypatch
    ):
        import pyarrow as pa

        value = self.TEXT if kind == "string_view" else self.TEXT.encode()
        column = pa.array([value] * 1024, getattr(pa, kind)())
        data = _parquet(pa.table({f"c{i}": column for i in range(10)}))
        assert len(data) < 100_000
        reads = _row_group_reads(monkeypatch)
        with pytest.raises(ValueError, match="Parquet file too large"):
            self.download("parquet", data)
        assert reads and max(reads) < 50_000_000

    @pytest.mark.parametrize("kind", ["string_view", "binary_view"])
    def test_a_parquet_with_view_columns_is_read(self, kind):
        import pyarrow as pa

        values = ["a", None] if kind == "string_view" else [b"a", None]
        frame = self.download(
            "parquet", _parquet(pa.table({"v": pa.array(values, getattr(pa, kind)())}))
        )
        assert _missing_as_none(frame["v"]) == values

    def test_a_parquet_whose_fixed_size_binary_expands_past_the_budget_is_refused_unread(
        self, monkeypatch
    ):
        import pyarrow as pa
        import pyarrow.parquet as pq

        column = pa.array([self.TEXT.encode()] * 1024, pa.binary(len(self.TEXT)))
        data = _parquet(pa.table({f"c{i}": column for i in range(10)}), compression="zstd")
        assert len(data) < 100_000

        def read_row_group(*args, **kwargs):
            raise AssertionError("A fixed size column is read at its full size.")

        monkeypatch.setattr(pq.ParquetFile, "read_row_group", read_row_group)
        with pytest.raises(ValueError, match="Parquet file too large"):
            self.download("parquet", data)

    def test_a_parquet_with_a_small_fixed_size_binary_column_is_read(self):
        import pyarrow as pa

        data = _parquet(pa.table({"id": pa.array([b"ab", b"cd"], pa.binary(2))}))
        assert self.download("parquet", data)["id"].tolist() == [b"ab", b"cd"]

    def test_a_parquet_with_too_many_columns_is_refused(self):
        import pyarrow as pa

        with pytest.raises(ValueError, match="Parquet file too large"):
            self.download("parquet", _parquet(pa.table({f"c{i}": [1] for i in range(257)})))

    def test_a_parquet_with_nested_columns_is_refused(self):
        import pyarrow as pa

        with pytest.raises(ValueError, match="flat Parquet table"):
            self.download("parquet", _parquet(pa.table({"values": [[1, 2]]})))

    def test_a_parquet_with_text_and_categories_reads_as_plain_columns(self):
        import pyarrow as pa

        frame = pd.DataFrame(
            {"n": [1, 2, 3], "name": ["a", None, "c"], "kind": pd.Categorical(["p", "q", "p"])}
        )
        data = _parquet(pa.Table.from_pandas(frame, preserve_index=False), row_group_size=2)
        result = self.download("parquet", data)
        assert _missing_as_none(result["name"]) == ["a", None, "c"]
        assert result["kind"].tolist() == ["p", "q", "p"]
        assert not isinstance(result["kind"].dtype, pd.CategoricalDtype)

    @pytest.mark.parametrize(
        "method", [zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2], ids=["lzma", "bzip2"]
    )
    def test_an_xlsx_with_parts_compressed_another_way_is_refused(self, method):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", method) as archive:
            archive.writestr("xl/workbook.xml", "x" * 1000)
        with pytest.raises(ValueError, match="Invalid workbook"):
            self.download("xlsx", data.getvalue())

    def test_a_file_that_is_no_zip_is_an_invalid_workbook(self):
        with pytest.raises(ValueError, match="Invalid workbook"):
            self.download("xlsx", b"not a workbook")

    def test_an_empty_parquet_is_read(self):
        data = io.BytesIO()
        pd.DataFrame({"n": pd.Series([], dtype="int64")}).to_parquet(data, index=False)
        assert list(self.download("parquet", data.getvalue()).columns) == ["n"]


class TestDashboardFiles:
    def test_a_json_export_larger_than_the_limit_is_refused_before_it_is_parsed(self, monkeypatch):
        loads = []
        monkeypatch.setattr(json, "loads", lambda *a, **k: loads.append(a) or {})
        text = json.dumps({"items": [], "pad": "x" * MAX_EXPORT_SIZE})
        with pytest.raises(ValueError, match="Too large"):
            read_dashboard_text(text)
        with pytest.raises(ValueError, match="Too large"):
            read_dashboard_text(text.encode())
        assert loads == []

    def test_a_json_export_within_the_limit_is_read(self):
        assert (
            read_dashboard_text(json.dumps({"items": [], "pad": "x" * 2_000_000}))["items"] == []
        )


class TestDashboardUploads:
    @pytest.fixture
    def chooser(self, monkeypatch):
        from panel_flowdash import FlowDash
        from panel_flowdash.ui import dashboard_actions

        editor = FlowDash({}, notifications=False)
        dropped, notes, dialogs = [], [], []
        monkeypatch.setattr(
            dashboard_actions, "open_dialog", lambda *args, **kw: dialogs.append(args)
        )
        monkeypatch.setattr(dashboard_actions, "close_dialog", lambda: None)
        monkeypatch.setattr(editor, "_on_files_dropped", dropped.append)
        monkeypatch.setattr(editor, "_notify", lambda *args, **kw: notes.append(args))
        editor._dashboard_bar.open_import()
        chooser = next(obj for obj in dialogs[0][1].objects if hasattr(obj, "max_file_size"))
        return chooser, dropped, notes

    def test_the_chooser_limits_the_file_size(self, chooser):
        assert chooser[0].max_file_size == MAX_DASHBOARD_FILE_BYTES

    def test_a_file_is_passed_on_as_bytes(self, chooser):
        chooser, dropped, notes = chooser
        chooser.filename = "board.json"
        chooser.value = base64.b64encode(b'{"items": []}').decode()
        assert dropped == [[{"name": "board.json", "content": b'{"items": []}'}]]
        assert notes == []

    def test_an_oversize_file_is_refused_before_it_is_decoded(self, chooser, monkeypatch):
        from panel_flowdash.ui import dashboard_actions

        chooser, dropped, notes = chooser
        monkeypatch.setattr(
            dashboard_actions.base64, "b64decode", lambda *a: pytest.fail("decoded")
        )
        chooser.value = "data:application/json;base64," + "A" * (MAX_DASHBOARD_FILE_BYTES * 2)
        assert dropped == []
        assert "larger than" in notes[0][1]

    def test_an_oversize_byte_upload_is_refused(self, chooser):
        chooser, dropped, notes = chooser
        chooser.value = b"x" * (MAX_DASHBOARD_FILE_BYTES + 1)
        assert dropped == []
        assert "larger than" in notes[0][1]

    def test_the_launcher_limits_the_file_size_and_refuses_an_oversize_file(self):
        from panel_flowdash.ui.launcher import Launcher, parse_dashboard_file

        owner = types.SimpleNamespace(_on_import=lambda event: None)
        assert (
            Launcher._make_import_input(owner, "Import").max_file_size == MAX_DASHBOARD_FILE_BYTES
        )
        with pytest.raises(ValueError, match="Too large"):
            parse_dashboard_file(b" " * (MAX_DASHBOARD_FILE_BYTES + 1), "someone")


class TestFavicon:
    def test_an_icon_is_replaced_atomically_and_readable(self, tmp_path):
        target = tmp_path / "favicon.png"
        assert write_icon(target, b"one") is False
        assert write_icon(target, b"two") is True
        assert target.read_bytes() == b"two"
        if sys.platform != "win32":
            assert oct(target.stat().st_mode & 0o777) == oct(0o644)
        assert sorted(p.name for p in tmp_path.iterdir()) == ["favicon.png"]

    @pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need privileges")
    def test_an_icon_is_not_written_through_a_symbolic_link(self, tmp_path):
        outside = tmp_path / "outside.txt"
        outside.write_text("keep")
        project = tmp_path / "project"
        project.mkdir()
        (project / "favicon.png").symlink_to(outside)
        with pytest.raises(OSError, match="symbolic link"):
            write_icon(project / "favicon.png", b"icon")
        assert outside.read_text() == "keep"

    def test_an_icon_larger_than_the_limit_is_refused(self, tmp_path):
        with pytest.raises(OSError, match="larger than"):
            write_icon(tmp_path / "favicon.png", b"x" * (MAX_ICON_BYTES + 1))
        assert not (tmp_path / "favicon.png").exists()


class TestViewBounds:
    def test_row_limit_is_bounded(self):
        assert Table(row_limit=MAX_ROW_LIMIT).row_limit == MAX_ROW_LIMIT
        with pytest.raises(ValueError):
            Table(row_limit=MAX_ROW_LIMIT + 1)

    def test_table_page_size_is_bounded(self):
        assert check_table({"page_size": MAX_PAGE_SIZE}, [])["page_size"] == MAX_PAGE_SIZE
        with pytest.raises(ValueError, match="page_size"):
            check_table({"page_size": MAX_PAGE_SIZE + 1}, [])

    def test_a_page_size_the_browser_sets_is_bounded(self):
        assert _page_size(MAX_PAGE_SIZE * 50, 10**6) == MAX_PAGE_SIZE
        assert _page_size(50, 20) == 20
        assert _page_size(-1, 10**6) == 25
        assert _page_size(None, 10**6) == 25

    @pytest.mark.filterwarnings("ignore:.*duckdb.typing:DeprecationWarning")
    def test_a_paged_table_reads_at_most_the_largest_page(self):
        import duckdb

        view = Table(data=duckdb.sql("SELECT i FROM range(20000) t(i)"), spec={"page_size": 10})
        table = view._rendered
        table.page_size = MAX_PAGE_SIZE * 50
        assert len(table.value) == MAX_PAGE_SIZE

    def test_a_grid_draws_at_most_the_largest_number_of_cells(self, monkeypatch):
        import numpy as np
        import xarray as xr

        seen = []

        def coarsen(da, x, y, max_cells):
            seen.append(max_cells)
            raise RuntimeError("stop")

        monkeypatch.setattr(grid_module, "_coarsen_2d", coarsen)
        ds = xr.Dataset({"t": (("y", "x"), np.zeros((2, 2)))}, coords={"x": [0, 1], "y": [0, 1]})
        for max_cells in (MAX_GRID_CELLS * 10, -5):
            with pytest.raises(RuntimeError, match="stop"):
                Grid()._build_grid_pane({"x": "x", "y": "y", "max_cells": max_cells}, ds)
        assert seen == [MAX_GRID_CELLS, 1]

    def test_grid_max_cells_is_bounded(self):
        assert check_grid({"max_cells": MAX_GRID_CELLS}, [])["max_cells"] == MAX_GRID_CELLS
        with pytest.raises(ValueError, match="max_cells"):
            check_grid({"max_cells": MAX_GRID_CELLS + 1}, [])


class TestPDFConcurrency:
    @pytest.fixture
    def blocked(self, monkeypatch):
        release = threading.Event()
        running = []
        peak = []

        def render(page):
            running.append(page)
            peak.append(len(running))
            release.wait(10)
            running.remove(page)
            return b"%PDF"

        monkeypatch.setattr(pdf, "write_html", lambda document: document)
        monkeypatch.setattr(pdf, "_weasyprint", render)
        return release, running, peak

    def test_at_most_max_concurrent_exports_render_at_once(self, blocked):
        release, running, peak = blocked
        results = []
        threads = [
            threading.Thread(
                target=lambda i=i: results.append(pdf.write_pdf(f"p{i}", "weasyprint"))
            )
            for i in range(pdf.MAX_CONCURRENT + 2)
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while len(running) < pdf.MAX_CONCURRENT and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        assert len(running) == pdf.MAX_CONCURRENT
        release.set()
        for thread in threads:
            thread.join(10)
        assert results == [b"%PDF"] * len(threads)
        assert max(peak) == pdf.MAX_CONCURRENT

    def test_an_export_that_waits_too_long_for_a_slot_is_refused(self, blocked, monkeypatch):
        release, running, _ = blocked
        monkeypatch.setattr(pdf, "SLOT_TIMEOUT", 0.05)
        threads = [
            threading.Thread(target=pdf.write_pdf, args=(f"p{i}", "weasyprint"))
            for i in range(pdf.MAX_CONCURRENT)
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while len(running) < pdf.MAX_CONCURRENT and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            with pytest.raises(ExportUnavailable, match="Other PDF exports"):
                pdf.write_pdf("late", "weasyprint")
        finally:
            release.set()
            for thread in threads:
                thread.join(10)
        assert pdf.write_pdf("after", "weasyprint") == b"%PDF"

    def test_a_failed_export_frees_its_slot(self, monkeypatch):
        monkeypatch.setattr(pdf, "write_html", lambda document: document)
        monkeypatch.setattr(pdf, "_weasyprint", lambda page: 1 / 0)
        for _ in range(pdf.MAX_CONCURRENT + 1):
            with pytest.raises(ZeroDivisionError):
                pdf.write_pdf("page", "weasyprint")


class TestChromiumTimeout:
    @pytest.fixture
    def chromium(self, monkeypatch):
        """A stand-in for Playwright whose print never finishes."""
        calls = {"closed": False, "launch": None}

        class Tab:
            async def set_content(self, page, wait_until):
                calls["page"] = page

            async def pdf(self, **options):
                await asyncio.sleep(60)

        class Context:
            async def new_page(self):
                return Tab()

        class Browser:
            async def new_context(self, **options):
                calls["context"] = options
                return Context()

            async def close(self):
                calls["closed"] = True

        class Chromium:
            async def launch(self, **options):
                calls["launch"] = options
                return Browser()

        class Playwright:
            chromium = Chromium()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        module = types.ModuleType("playwright.async_api")
        module.async_playwright = Playwright
        monkeypatch.setitem(sys.modules, "playwright.async_api", module)
        monkeypatch.setattr(pdf, "write_html", lambda document: document)
        monkeypatch.setattr(pdf, "RENDER_TIMEOUT", 0.2)
        return calls

    def test_a_print_that_takes_too_long_is_stopped_and_frees_its_slot(self, chromium):
        start = time.monotonic()
        with pytest.raises(ExportUnavailable, match="took too long"):
            pdf.write_pdf("page", "chromium")
        assert time.monotonic() - start < 5
        assert chromium["closed"]
        assert chromium["launch"] == {"timeout": 200}
        assert chromium["context"] == {"java_script_enabled": False, "offline": True}
        for _ in range(pdf.MAX_CONCURRENT):
            assert pdf._SLOTS.acquire(timeout=0)
        for _ in range(pdf.MAX_CONCURRENT):
            pdf._SLOTS.release()
