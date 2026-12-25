"""Shared state that sessions on several threads reach at once.

Each test lines threads up on a barrier and runs the same operation many times,
so a race shows up as an exception or a duplicate rather than depending on
timing. They pass with the GIL too, and catch the races on free-threaded
Python, where the 3.14t CI job runs them with the GIL off.
"""

import contextvars
import importlib
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

THREADS = 8
ROUNDS = 200


def hammer(work, *, threads=THREADS, rounds=ROUNDS, before=None, after=None):
    """Run ``work(thread_index)`` on *threads* threads at once, *rounds* times.

    *before* runs alone ahead of each round and *after* alone after it, with
    the round's results. Exceptions in a thread are raised here.
    """
    barrier = threading.Barrier(threads)

    def run(index):
        barrier.wait()
        return work(index)

    with ThreadPoolExecutor(threads) as pool:
        for _ in range(rounds):
            if before is not None:
                before()
            results = [f.result() for f in [pool.submit(run, i) for i in range(threads)]]
            if after is not None:
                after(results)


def test_row_cache_evicts_while_sessions_read(monkeypatch):
    from panel_flowdash import decisions

    monkeypatch.setattr(decisions, "_ROW_CACHE_SIZE", 4)
    monkeypatch.setattr(decisions, "_ROW_CACHE", decisions.OrderedDict())
    answer = object()

    def work(index):
        for i in range(50):
            key = f"k{(index + i) % 12}"
            decisions.remember_answer(key, answer, scope="s")
            decisions.cached_answer(key, scope="s")

    hammer(work, rounds=50)
    assert len(decisions._ROW_CACHE) <= 4


def test_clearing_mcp_checks_while_others_are_stored(monkeypatch):
    from panel_flowdash import mcp

    monkeypatch.setattr(mcp, "MCP_CHECKS", {})
    check = object()

    def work(index):
        for i in range(100):
            if index % 2:
                mcp.set_mcp_check("srv", check, project_key="p", user=f"u{index}-{i}")
            else:
                mcp.clear_mcp_check("srv", project_key="p")

    hammer(work, rounds=50)


SHARED_POOLS = pytest.mark.parametrize(
    ("module", "pool", "factory"),
    [
        ("panel_flowdash.auth", "_GRAPH_EXECUTOR", "_entra_graph_executor"),
        ("panel_flowdash.config_check", "_POOL", "_executor"),
        ("panel_flowdash.ui.home", "_suggest_pool", "_suggest_executor"),
        ("panel_flowdash.ui.node_preview", "_POOL", "_executor"),
    ],
)


@SHARED_POOLS
def test_one_executor_for_concurrent_first_callers(monkeypatch, module, pool, factory):
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, pool, None)
    created = []

    def reset():
        executor = getattr(mod, pool)
        if executor is not None:
            created.append(executor)
        setattr(mod, pool, None)

    def check(results):
        assert len({id(r) for r in results}) == 1

    try:
        hammer(lambda _: getattr(mod, factory)(), before=reset, after=check)
    finally:
        reset()
        for executor in created:
            executor.shutdown(wait=False)


def test_one_exploration_editor_class_per_base():
    from panel_flowdash.agent import exploration

    bases = []

    def before():
        bases.append(type("Base", (), {}))

    def check(results):
        assert len(set(results)) == 1
        assert exploration._EDITOR_CLASSES.pop(bases[-1]) is results[0]

    hammer(lambda _: exploration._editor_class(bases[-1]), before=before, after=check)


def test_text_model_loaded_once(monkeypatch):
    from panel_flowdash import projection

    loads = []

    class StaticModel:
        @classmethod
        def from_pretrained(cls, name):
            loads.append(name)
            return cls()

    monkeypatch.setitem(sys.modules, "model2vec", types.SimpleNamespace(StaticModel=StaticModel))

    cached = projection._load_text_model

    def before():
        cached.cache_clear()
        loads.clear()

    def check(results):
        assert len(loads) == 1
        assert len({id(r) for r in results}) == 1

    try:
        hammer(lambda _: projection._text_model(), before=before, after=check)
    finally:
        cached.cache_clear()


SESSION = contextvars.ContextVar("session", default=None)


@SHARED_POOLS
def test_shared_pool_threads_start_without_the_submitters_context(
    monkeypatch, module, pool, factory
):
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, pool, None)
    executor = getattr(mod, factory)()
    try:
        # Each session's task may be the one that starts a thread of the pool.
        for session in range(8):
            token = SESSION.set(session)
            try:
                assert executor.submit(SESSION.get).result() is None
            finally:
                SESSION.reset(token)
    finally:
        executor.shutdown(wait=False)


def test_import_without_extensions_blocks_only_current_thread(tmp_path, monkeypatch):
    from panel_flowdash import _threads

    (tmp_path / "_ft_blocked_ext.py").write_text("VALUE = 'loaded'\n")
    (tmp_path / "_ft_consumer.py").write_text(
        "try:\n    import _ft_blocked_ext\n    LOADED = True\n"
        "except ImportError:\n    LOADED = False\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(_threads, "gil_disabled", lambda: True)

    def before():
        sys.modules.pop("_ft_consumer", None)
        sys.modules.pop("_ft_blocked_ext", None)

    def work(index):
        mod = _threads.import_without_extensions("_ft_consumer", ("_ft_blocked_ext",))
        return mod.LOADED

    def check(results):
        assert results == [False] * len(results)
        assert "_ft_blocked_ext" not in sys.modules

    try:
        hammer(work, rounds=40, before=before, after=check)
        # Other threads / unguarded imports still see the module normally.
        assert importlib.import_module("_ft_blocked_ext").VALUE == "loaded"
    finally:
        sys.modules.pop("_ft_consumer", None)
        sys.modules.pop("_ft_blocked_ext", None)


def test_flowdash_features_keep_gil_off_without_python_gil_env():
    import os
    import subprocess
    import sysconfig

    if not sysconfig.get_config_var("Py_GIL_DISABLED"):
        pytest.skip("Free-threaded Python only")

    script = """
import datetime as dt, io, sys
from pathlib import Path
import panel_flowdash
from panel_flowdash._threads import import_without_extensions
from panel_flowdash.project import _rewrite, parse_project_data
from panel_flowdash.spec_settings import format_spec_yaml, parse_spec_yaml
from panel_flowdash.web_tables.extract import _download, extract
from panel_flowdash.export.document import ExportDocument, Heading, Provenance, Table, Text
from panel_flowdash.export.docx import write_docx
from panel_flowdash.export.pdf import available_engine, write_pdf

src = "general:\\n  title: Demo\\nother:\\n  x: 1 # keep\\n"
data, _ = parse_project_data(src)
rewritten = _rewrite(src, data, "general", {"title": "New"}, None)
assert "# keep" in rewritten
spec, doc = parse_spec_yaml("mark: bar # keep\\non: true\\n")
assert "on" in spec and "# keep" in format_spec_yaml(spec, doc)[0]

body = Path("tests/data/web-tables.html").read_bytes()
class _Fetcher:
    def fetch(self, url):
        return url, "html", body
assert len(list(extract(_Fetcher(), "https://rivers.example/annual", "basin"))) == 2

openpyxl = import_without_extensions("openpyxl", ("lxml",))
wb = openpyxl.Workbook()
wb.active.append(["k", "v"])
wb.active.append(["a", 1])
buf = io.BytesIO()
wb.save(buf)
assert _download("xlsx", buf.getvalue()).shape == (1, 2)

export_doc = ExportDocument(
    title="Report",
    provenance=Provenance(dashboard="Report", generated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC)),
    blocks=[Heading("Intro"), Text("Hello **world**"), Table(["k", "v"], [["a", "1"]], 1)],
)
assert write_docx(export_doc).startswith(b"PK")
if available_engine() == "weasyprint":
    assert write_pdf(export_doc, engine="weasyprint").startswith(b"%PDF")

for name in ("_ruamel_yaml", "_ruamel_yaml_clibz", "lxml", "lxml.etree"):
    assert name not in sys.modules, f"{name} loaded"
assert not sys._is_gil_enabled(), "GIL was re-enabled"
"""
    env = {k: v for k, v in os.environ.items() if k != "PYTHON_GIL"}
    result = subprocess.run(
        [sys.executable, "-W", "always::RuntimeWarning", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "global interpreter lock (GIL) has been enabled" not in result.stderr


def test_docx_subprocess_export_round_trips_and_handles_missing_docx(monkeypatch):
    import datetime as dt
    import importlib.util
    import xml.etree.ElementTree as ET
    import zipfile
    from io import BytesIO

    from panel_flowdash.export.build import ExportUnavailable
    from panel_flowdash.export.document import (
        KPI,
        Chart,
        Code,
        ExportDocument,
        Heading,
        Image,
        Placeholder,
        Provenance,
        Section,
        Table,
        Text,
    )
    from panel_flowdash.export.docx import _write_docx_subprocess

    doc = ExportDocument(
        title="Subprocess report",
        provenance=Provenance(
            dashboard="Sales",
            generated_at=dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC),
            generator="panel-flowdash",
            parameters=[("region", "North")],
            filters=[("year", "2026")],
        ),
        blocks=[
            Section(
                title="Overview",
                blocks=[
                    Heading("Summary", level=2),
                    Text("Revenue is **up**."),
                    KPI(label="Total", value="$100", detail="+5%"),
                    Table(columns=["a", "b"], rows=[["1", "2"]], total_rows=1, caption="Cap"),
                    Code(source="SELECT 1", language="sql", title="Query"),
                    Placeholder(reason="Pending", title="Q1"),
                    Chart(svg="<svg/>", png=b"\x89PNG\r\n\x1a\n", title="C1"),
                    Image(data=b"abc", mime="image/png", alt="Logo"),
                ],
            )
        ],
    )
    rebuilt = ExportDocument.from_dict(doc.to_dict())
    assert rebuilt == doc

    if importlib.util.find_spec("docx") is not None:
        raw = _write_docx_subprocess(doc)
        assert raw.startswith(b"PK")
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            xml_text = ET.fromstring(archive.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        text = " ".join(t.text or "" for t in xml_text.findall(".//w:t", ns))
        assert "Subprocess report" in text and "Revenue is" in text and "SELECT 1" in text

    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(ExportUnavailable, match="python-docx"):
        _write_docx_subprocess(doc)
