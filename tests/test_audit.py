"""The audit log: approvals, tool calls, model calls and data access, and Admin's Audit section."""

import asyncio
import csv
import io
import pathlib
import threading

import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc
from panel_agents import RunState, events as ev

from panel_flowdash import ai, app as app_module, audit
from panel_flowdash.admin.audit import AuditAdmin, describe
from panel_flowdash.admin.form import using_app
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.audit import AUDIT_FILE, AuditTrail, record_data_access, redact, to_csv
from panel_flowdash.project import Project
from panel_flowdash.ui.node_preview import run_off_loop


@pytest.fixture(autouse=True)
def fresh_trails(monkeypatch):
    monkeypatch.setattr(audit, "_TRAILS", {})


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    return tmp_path


def _who():
    return "ada"


def _what():
    return {"id": "d1", "title": "Fleet Overview", "kind": "dashboard"}


def _run(state, call_id="c1", tool="mcp_slack__post_message", args='{"channel": "#ops"}'):
    state.apply_many(
        [
            ev.RunStarted(run_id="r1"),
            ev.ToolCallStart(tool_call_id=call_id, tool_name=tool, run_id="r1"),
            ev.ToolCallArgs(tool_call_id=call_id, delta=args, run_id="r1"),
            ev.ToolCallEnd(tool_call_id=call_id, run_id="r1"),
        ]
    )


def test_redact_masks_credentials_and_cuts_long_text():
    value = {
        "api_key": "sk-123",
        "headers": {"Authorization": "Bearer abc"},
        "url": "postgres://me:hunter2@db/x",
        "text": "x" * 1000,
        "rows": object(),
    }
    out = redact(value)
    assert out["api_key"] == "***" and out["headers"]["Authorization"] == "***"
    assert "hunter2" not in out["url"]
    assert len(out["text"]) == audit.MAX_TEXT
    assert out["rows"] == "<object>"


# Built at run time so a scan for committed private keys does not flag the tests.
_PEM = "-----BEGIN {}PRIVATE" + " KEY-----"


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "apiKey",
        "X-Api-Key",
        "token",
        "access_token",
        "accessToken",
        "refresh_token",
        "secret",
        "client_secret",
        "secret_key",
        "aws_secret_access_key",
        "aws_access_key_id",
        "private_key",
        "passphrase",
        "password",
        "db_password",
        "Authorization",
        "auth",
        "credentials",
        "cookie",
        "Set-Cookie",
        "session_id",
    ],
)
def test_a_credential_key_is_masked(key):
    assert redact({key: _PEM.format("") + "abc", "q": 1}) == {key: "***", "q": 1}


@pytest.mark.parametrize(
    "key", ["input_tokens", "max_tokens", "author", "channel", "query", "table"]
)
def test_an_ordinary_key_stays_readable(key):
    assert redact({key: "orders"}) == {key: "orders"}


@pytest.mark.parametrize(
    "text, secret",
    [
        ("Authorization: Bearer abcdef1234567890xyz", "abcdef1234567890xyz"),
        ("postgres://me:hunter2@db/x", "hunter2"),
        ("password=hunter2&db=x", "hunter2"),
        ('{"api_key": "sk-live-123"}', "sk-live-123"),
        (
            _PEM.format("RSA ") + "\nMIIEow\n" + _PEM.format("RSA ").replace("BEGIN", "END"),
            "MIIEow",
        ),
        ("key id AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ],
)
def test_a_credential_in_text_is_masked(text, secret):
    assert secret not in redact({"note": text})["note"]


def test_the_value_of_a_secret_environment_variable_is_masked(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_TOKEN", "wh-0123456789")
    monkeypatch.setenv("WAREHOUSE_HOST", "db.example.com")
    out = redact({"sql": "connect('wh-0123456789') to db.example.com"})
    assert out == {"sql": "connect('***') to db.example.com"}


def test_an_entry_masks_secret_fields():
    entry = AuditTrail().record("data_access", person="ada", source="wh", password="p")
    assert entry["password"] == "***" and entry["source"] == "wh"


def test_approvals_tool_calls_and_model_calls_are_logged():
    trail = AuditTrail()
    state = RunState(flush_interval=0)
    stop = trail.watch(state, person=_who, asset=_what)
    _run(state)
    state.apply(
        ev.ApprovalRequested(
            tool_call_id="c1",
            tool_name="mcp_slack__post_message",
            args={"channel": "#ops", "token": "t-1"},
            run_id="r1",
        )
    )
    state.resolve_approval("c1", True, args={"channel": "#team", "token": "t-1"}, user="ada")
    state.apply(ev.ToolCallResult(tool_call_id="c1", content="posted all the rows", run_id="r1"))
    state.apply(ev.Usage(model="openai:gpt-6-luna", input_tokens=50, output_tokens=3, run_id="r1"))
    stop()
    state.apply(ev.Usage(model="ignored", run_id="r1"))

    approval, call, model = trail.entries()
    assert approval["kind"] == "approval" and approval["decision"] == "approved"
    assert approval["edited"] and approval["decided_by"] == "ada"
    assert approval["args"] == {"channel": "#team", "token": "***"}
    assert approval["person"] == "ada" and approval["asset"] == "d1"
    assert approval["asset_title"] == "Fleet Overview" and approval["asset_kind"] == "dashboard"
    assert call["kind"] == "tool_call" and call["tool"] == "mcp_slack__post_message"
    # The call runs with the arguments as approved.
    assert call["status"] == "success" and call["args"] == {"channel": "#team", "token": "***"}
    # The tool's result is never logged.
    assert "posted all the rows" not in str(call)
    assert model["kind"] == "model_call" and model["model"] == "openai:gpt-6-luna"
    assert model["input_tokens"] == 50


def test_a_denied_call_and_a_failed_tool_are_logged():
    trail = AuditTrail()
    state = RunState(flush_interval=0)
    trail.watch(state, person=_who, asset=lambda: None)
    _run(state)
    state.apply(ev.ApprovalRequested(tool_call_id="c1", tool_name="drop", args={}, run_id="r1"))
    state.resolve_approval("c1", False, reason="No", user="ada")
    _run(state, call_id="c2", tool="run_sql", args="{}")
    state.apply(ev.ToolCallResult(tool_call_id="c2", content="boom", is_error=True, run_id="r1"))
    denied, failed = trail.entries()
    assert denied["decision"] == "denied" and denied["reason"] == "No" and denied["asset"] is None
    assert failed["status"] == "failed"


def test_data_access_is_logged_for_the_session_that_ran_the_query():
    trail = AuditTrail()
    doc = Document()
    audit.bind_session(
        doc, lambda **fields: trail.record("data_access", person="ada", asset=_what(), **fields)
    )
    assert record_data_access("warehouse", "orders") is None
    with set_curdoc(doc):
        entry = record_data_access("warehouse", "orders", node="orders_by_month")
    assert entry["source"] == "warehouse" and entry["table"] == "orders"
    assert (
        entry["person"] == "ada" and entry["asset"] == "d1" and entry["node"] == "orders_by_month"
    )
    assert describe(entry) == "warehouse · orders"


def test_data_access_from_a_preview_thread_is_logged_for_its_session():
    trail = AuditTrail()
    doc = Document()
    audit.bind_session(doc, lambda **fields: trail.record("data_access", person="ada", **fields))
    done = threading.Event()

    def work():
        try:
            return record_data_access("warehouse", "orders")
        finally:
            done.set()

    run_off_loop(work, lambda result: None, doc)
    assert done.wait(5)
    (entry,) = trail.entries()
    assert entry["person"] == "ada" and entry["table"] == "orders"


def test_data_access_names_its_document_from_a_thread_of_its_own():
    trail = AuditTrail()
    doc = Document()
    audit.bind_session(doc, lambda **fields: trail.record("data_access", person="ada", **fields))
    thread = threading.Thread(
        target=record_data_access, args=("wh", "t"), kwargs={"document": doc}
    )
    thread.start()
    thread.join()
    assert [e["table"] for e in trail.entries()] == ["t"]


def test_a_destroyed_session_logs_no_more_data_access():
    trail = AuditTrail()
    doc = Document()
    audit.bind_session(doc, lambda **fields: trail.record("data_access", person="ada", **fields))
    for callback in list(doc.session_destroyed_callbacks):
        callback(None)
    with set_curdoc(doc):
        assert record_data_access("warehouse", "orders") is None
    assert trail.entries() == []


def test_opt_in_audit_rotation_keeps_the_previous_log(tmp_path):
    path = tmp_path / "audit.jsonl"
    trail = AuditTrail(path, max_bytes=1)
    for table in ("one", "two", "three"):
        trail.record("data_access", person="ada", table=table)
    assert [entry["table"] for entry in trail.entries()] == ["three"]
    previous = AuditTrail(tmp_path / "audit.jsonl.1")
    assert [entry["table"] for entry in previous.entries()] == ["two"]


def test_rotation_between_check_and_open_returns_no_entries(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    trail = AuditTrail(path)
    trail.record("data_access", person="ada", table="sales")
    original = type(path).open

    def rotate_then_open(file, *args, **kwargs):
        if file == path:
            path.replace(tmp_path / "audit.jsonl.1")
        return original(file, *args, **kwargs)

    monkeypatch.setattr(type(path), "open", rotate_then_open)
    assert trail.entries() == []


def test_partial_utf8_does_not_hide_later_audit_entries(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_bytes(b'"\xc3')
    trail = AuditTrail(path)
    trail.record("data_access", person="ada", table="sales")
    assert [entry["table"] for entry in trail.entries()] == ["sales"]


def test_the_latest_entries_are_read_without_the_rest(tmp_path):
    trail = AuditTrail(tmp_path / "audit.jsonl")
    for i in range(5):
        trail.record("data_access", person="ada", table=str(i))
    assert [e["table"] for e in trail.entries(limit=2)] == ["3", "4"]
    assert len(trail.entries()) == 5


def test_an_app_without_a_project_dir_keeps_the_log_in_memory(cwd):
    app = FlowDashApp(registry={}, store=MemoryAssetStore())
    app._audit("data_access", source="wh", table="t")
    trail = app._audit_trail()
    assert trail.path is None and len(trail.entries()) == 1
    assert list(cwd.iterdir()) == []


def test_a_project_dir_keeps_the_log_in_its_flowdash_folder(cwd, tmp_path_factory):
    project_dir = tmp_path_factory.mktemp("project")
    app = FlowDashApp(registry={}, store=MemoryAssetStore(), project_dir=str(project_dir))
    app._audit("data_access", source="wh", table="t")
    assert (project_dir / AUDIT_FILE).is_file()
    assert list(cwd.iterdir()) == []
    audit._TRAILS.clear()
    (entry,) = audit.trail_for(project_dir).entries()
    assert entry["table"] == "t"


def test_an_audit_sink_receives_every_entry(cwd):
    received = []
    app = FlowDashApp(registry={}, store=MemoryAssetStore(), audit_sink=received.append)
    app._audit("data_access", source="wh", table="t")
    assert [e["table"] for e in received] == ["t"]
    assert app._audit_trail().entries() == received
    assert list(cwd.iterdir()) == []


def test_a_failing_sink_does_not_raise():
    def broken(entry):
        raise RuntimeError("down")

    assert AuditTrail(broken).record("tool_call", person="ada", tool="x")["tool"] == "x"


def test_the_log_exports_as_csv():
    trail = AuditTrail()
    trail.record(
        "tool_call", person="ada", asset=_what(), tool="run_sql", status="success", args={"q": 1}
    )
    rows = list(csv.reader(io.StringIO(to_csv(trail.entries()))))
    assert rows[0][:4] == ["time", "kind", "person", "asset"]
    header = rows[0]
    row = dict(zip(header, rows[1], strict=True))
    assert row["tool"] == "run_sql" and row["asset_title"] == "Fleet Overview"
    assert '"args": {"q": 1}' in row["details"]


@pytest.mark.parametrize("text", ["=1+1", "+1", "-2+3", "@SUM(A1)", "\tx", "\rx"])
def test_a_formula_in_the_export_is_quoted(text):
    trail = AuditTrail()
    trail.record("approval", person=text, asset={"title": text}, reason=text)
    header, row = csv.reader(io.StringIO(to_csv(trail.entries())))
    row = dict(zip(header, row, strict=True))
    assert row["person"] == row["asset_title"] == "'" + text
    assert row["details"].startswith("{")


def _admin_app(cwd, admin=True):
    app = FlowDashApp(registry={}, store=MemoryAssetStore())
    app._is_admin = app._admin_possible = app._admin_by_token = admin
    trail = app._audit_trail()
    trail.record("tool_call", person="ada", asset=_what(), tool="run_sql", status="success")
    trail.record(
        "approval", person="bob", asset=None, tool="mcp_slack__post_message", decision="denied"
    )
    trail.record("data_access", person="ada", asset=_what(), source="wh", table="orders")
    return app


def test_admin_audit_lists_and_filters_the_log(cwd):
    app = _admin_app(cwd)
    with using_app(app):
        section = AuditAdmin(Project(None))
    assert [e["kind"] for e in section.filtered()] == ["data_access", "approval", "tool_call"]
    assert "3 entries" in section._count.object
    assert set(section._selects["person"].options.values()) == {"", "ada", "bob"}
    section.person = "ada"
    assert [e["kind"] for e in section.filtered()] == ["data_access", "tool_call"]
    section.param.update(person="", kind="approval")
    assert [e["person"] for e in section.filtered()] == ["bob"]
    section.param.update(kind="", tool="run_sql")
    assert len(section.filtered()) == 1
    section.param.update(tool="", asset="d1", since=24)
    assert len(section.filtered()) == 2
    exported = section._csv_file().getvalue().splitlines()
    assert len(exported) == 3


def test_admin_audit_rows_fill_every_column(cwd):
    app = _admin_app(cwd)
    with using_app(app):
        table = AuditAdmin(Project(None))._table

    assert table.object
    keys = set().union(*table.object)
    assert [c["key"] for c in table.columns if c["key"] not in keys] == []


def test_admin_audit_shows_nothing_to_someone_no_longer_an_admin(cwd):
    app = _admin_app(cwd, admin=False)
    with using_app(app):
        section = AuditAdmin(Project(None))
    assert section.filtered() == [] and section._alert.visible
    assert section._csv_file().getvalue() == ""


def test_audit_is_a_section_of_admin():
    from panel_flowdash.admin.page import admin_sections

    assert "audit" in [s.name for s in admin_sections()]


def test_an_explore_run_through_an_mcp_approval_is_logged(cwd, monkeypatch):
    pytest.importorskip("pydantic_ai")
    fastmcp = pytest.importorskip("fastmcp")
    from pydantic_ai import Agent
    from pydantic_ai.models.function import DeltaToolCall, DeltaToolCalls, FunctionModel

    from panel_flowdash.mcp import MCPServerConfig
    from tests._helpers.agent import _app

    posted = []
    server = fastmcp.FastMCP("slack")

    @server.tool
    def post_message(channel: str, text: str) -> str:
        """Post a message to a channel."""
        posted.append(channel)
        return "posted"

    async def stream(messages, info):
        if len(messages) == 1:
            yield DeltaToolCalls(
                {
                    0: DeltaToolCall(
                        name="mcp_slack__post_message",
                        json_args='{"channel": "#ops", "text": "hi"}',
                        tool_call_id="c1",
                    )
                }
            )
        else:
            yield "Posted."

    store = MemoryAssetStore()
    model = store.create_asset("alice", "Live")
    app = _app(
        store,
        monkeypatch,
        agent=Agent(FunctionModel(stream_function=stream), name="Test"),
        explore_agent=Agent(FunctionModel(stream_function=stream), name="Explore"),
        agent_palette=False,
        mcp_servers={"slack": MCPServerConfig(name="slack", transport="http", toolset=server)},
    )
    app._load_dashboard_sync(model.asset_id)
    session = app._agent_session
    runner = session.explore_runner
    feed = app._editor.explore_feed

    def approve(event):
        if isinstance(event, ev.ApprovalRequested):
            card = feed._approval(runner.state.approvals[event.tool_call_id], runner.state)
            asyncio.get_running_loop().call_soon(card.approve)

    runner.state.subscribe(approve)
    asyncio.run(runner.run("Post this to #ops"))
    assert posted == ["#ops"]
    entries = app._audit_trail().entries()
    kinds = [e["kind"] for e in entries]
    assert "approval" in kinds and "tool_call" in kinds and "model_call" in kinds
    approval = next(e for e in entries if e["kind"] == "approval")
    assert approval["decision"] == "approved" and approval["decided_by"] == "alice"
    assert approval["person"] == "alice" and approval["asset"] == model.asset_id
    call = next(e for e in entries if e["kind"] == "tool_call")
    assert call["tool"] == "mcp_slack__post_message" and call["args"]["channel"] == "#ops"


def test_redact_masks_credentials_in_mapping_keys():
    value = {"urls": {"postgresql://ada:hunter22@db/x": "main"}, "password": "hunter22"}
    redacted = redact(value)
    assert "hunter22" not in repr(redacted)
    assert redacted["urls"] == {"postgresql://ada:***@db/x": "main"}
    assert redacted["password"] == "***"
