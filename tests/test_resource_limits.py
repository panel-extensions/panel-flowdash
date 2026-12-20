"""Limits that keep one person's dashboard, upload or download from exhausting the shared server."""

import io
import json
import re
import sys
import threading
import time
import zipfile

import pandas as pd
import pytest

from panel_flowdash.agent.yaml_format import MAX_EXPORT_SIZE, read_dashboard_text
from panel_flowdash.export import pdf
from panel_flowdash.export.build import ExportUnavailable
from panel_flowdash.favicon import MAX_ICON_BYTES, write_icon
from panel_flowdash.project import MAX_ALIASED_VALUES, ProjectError, parse_project_data
from panel_flowdash.spec_settings import SpecTextError, parse_spec_yaml
from panel_flowdash.transforms import MAX_FORMAT_PRECISION, MAX_FORMAT_WIDTH
from panel_flowdash.ui.number_widgets import format_example, format_problem
from panel_flowdash.views.base import MAX_ROW_LIMIT
from panel_flowdash.views.grid import MAX_GRID_CELLS, check_grid
from panel_flowdash.views.table import MAX_PAGE_SIZE, Table, check_table
from panel_flowdash.web_tables.extract import MAX_DECODED_BYTES, _download
from panel_flowdash.widgets import _format_number, check_kpi

WIDE = f">{MAX_FORMAT_WIDTH + 1}"
PRECISE = f",.{MAX_FORMAT_PRECISION + 1}f"


def _laughs(levels: int, fanout: int = 10) -> str:
    """YAML whose aliases expand to ``fanout ** levels`` values from a few lines."""
    lines = ["a0: &a0 x"]
    for i in range(1, levels + 1):
        lines.append(f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * fanout)}]")
    return "\n".join(lines) + "\n"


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

    def test_the_budget_counts_only_repeated_values(self):
        lines = "\n".join(f"k{i}: {i}" for i in range(MAX_ALIASED_VALUES + 10))
        data, _ = parse_project_data(lines)
        assert len(data) == MAX_ALIASED_VALUES + 10


class TestWebTableDecoding:
    # One long string the cells repeat: small on disk, large once each cell is copied.
    # openpyxl reads at most Excel's 32,767 characters of a cell.
    TEXT = "x" * 30_000
    ROWS = MAX_DECODED_BYTES // len(TEXT) + 10

    def test_an_xlsx_whose_shared_strings_expand_past_the_budget_is_refused(self):
        data = _repeating_workbook(self.TEXT, self.ROWS)
        assert len(data) < 100_000
        with pytest.raises(ValueError, match="Workbook too large"):
            _download("xlsx", data)

    def test_an_xlsx_within_the_budget_is_read(self):
        frame = _download("xlsx", _repeating_workbook(self.TEXT, 10))
        assert frame.shape == (10, 1)
        assert frame["name"].iloc[0] == self.TEXT

    def test_a_parquet_whose_dictionary_expands_past_the_budget_is_refused(self):
        data = io.BytesIO()
        pd.DataFrame({"name": [self.TEXT] * self.ROWS}).to_parquet(data, index=False)
        assert len(data.getvalue()) < 1_000_000
        with pytest.raises(ValueError, match="Parquet file too large"):
            _download("parquet", data.getvalue())

    def test_a_parquet_within_the_budget_is_read_in_full(self):
        data = io.BytesIO()
        frame = pd.DataFrame({"n": range(5000), "name": ["a", "b"] * 2500})
        frame.to_parquet(data, index=False)
        pd.testing.assert_frame_equal(_download("parquet", data.getvalue()), frame)

    def test_an_empty_parquet_is_read(self):
        data = io.BytesIO()
        pd.DataFrame({"n": pd.Series([], dtype="int64")}).to_parquet(data, index=False)
        assert list(_download("parquet", data.getvalue()).columns) == ["n"]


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
