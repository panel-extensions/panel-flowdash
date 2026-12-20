"""An output's own repr never reaches the UI or the agent: a source's repr lists its secrets."""

import datetime as dt
import json
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import editor as editor_module, register, util as util_module
from panel_flowdash.agent.preview import preview_editor, sample_value
from panel_flowdash.dataflow_engine import exception_text
from panel_flowdash.editor import FlowDash
from panel_flowdash.text_components import fill_template
from panel_flowdash.ui.inspect_sheet import python_literal
from panel_flowdash.ui.inspector import summarize_input_html
from panel_flowdash.ui.node_preview import format_value, summarize_value
from panel_flowdash.ui.status_bar import select_on_canvas
from panel_flowdash.util import ReactiveError, notify
from panel_flowdash.value_text import (
    held_table_names,
    is_plain,
    object_label,
    safe_frame,
    safe_repr,
    safe_str,
)

SECRETS = ("hunter2", "sk-secret")


class SecretSource(param.Parameterized):
    """Stands in for a Lumen source, whose parameters hold a connection URI and a token."""

    uri = param.String(default="postgresql://u:hunter2@h/db")
    token = param.String(default="sk-secret")
    tables = param.Dict(default={"turbines": "SELECT 1", "farms": "SELECT 2"})


@dataclass
class Credentials:
    password: str = "hunter2"


class SecretText:
    """An object whose own text is a secret."""

    def __str__(self):
        return "sk-secret"

    __repr__ = __str__


def secret_frame():
    frame = pd.DataFrame({"x": [1, 2, 3], "o": [SecretSource(), SecretText(), Credentials()]})
    frame.attrs["uri"] = "postgresql://u:hunter2@h/db"
    return frame


@register(
    page=False,
    component=True,
    title="Secret source",
    config=["expr"],
    provides=[
        {"key": "source"},
        {"key": "sources"},
        {"key": "nested"},
        {"key": "text"},
        {"key": "frame", "type": "DataFrame"},
    ],
)
class SecretNode(Viewer):
    expr = param.String(
        default="x", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )

    @param.output(param.Parameter)
    def source(self):
        return SecretSource(name="turbines")

    @param.output(param.Parameter)
    def sources(self):
        return {"main": SecretSource(), "creds": [Credentials()]}

    @param.output(param.Parameter)
    def nested(self):
        return {"a": [{"b": (SecretSource(), Credentials())}], "c": SecretText()}

    @param.output(param.Parameter)
    def text(self):
        return SecretText()

    @param.output(param.DataFrame)
    def frame(self):
        return secret_frame()

    def __panel__(self):
        return "secret"


NODE = "Demo/secret"
PORTS = ["source", "sources", "nested", "text", "frame"]


@pytest.fixture
def editor():
    editor = FlowDash({NODE: SecretNode}, notifications=False, include_builtin_components=False)
    return editor


def _all_text(*viewables) -> str:
    texts = []
    for viewable in viewables:
        for obj in pn.panel(viewable).select(lambda o: hasattr(o, "param")):
            for name in ("object", "label", "text", "title", "value"):
                value = getattr(obj, name, None) if name in obj.param else None
                if isinstance(value, str):
                    texts.append(value)
    return "\n".join(texts)


def _frame_text(viewable) -> str:
    """The cells a table widget or pane renders, as the browser would get them."""
    texts = []
    for obj in pn.panel(viewable).select(
        lambda o: isinstance(o, (pn.pane.DataFrame, pn.widgets.Tabulator))
    ):
        frame = obj.value if isinstance(obj, pn.widgets.Tabulator) else obj.object
        texts.append(frame.to_string())
        if isinstance(obj, pn.pane.DataFrame):
            texts.append(
                obj._get_properties(None)["text"] if hasattr(obj, "_get_properties") else ""
            )
    return "\n".join(texts)


def _assert_no_secrets(text: str):
    for secret in SECRETS:
        assert secret not in text


def test_object_label_names_type_and_a_given_name_only():
    assert object_label(SecretSource(name="turbines")) == "SecretSource · turbines"
    assert object_label(SecretSource()) == "SecretSource"
    assert object_label(Credentials()) == "Credentials"


def test_plain_data_is_written_out_and_objects_named():
    assert safe_str(dt.date(2026, 1, 2)) == "2026-01-02"
    assert safe_str(1.5) == "1.5"
    assert safe_repr("a") == "'a'"
    assert safe_repr([1, SecretSource(name="x"), {"k": Credentials()}]) == (
        "[1, SecretSource · x, {'k': Credentials}]"
    )


def test_held_table_names_reads_only_the_attribute():
    assert held_table_names(SecretSource()) == ["turbines", "farms"]
    assert held_table_names(object()) is None


@pytest.mark.parametrize(
    "value",
    [
        SecretSource(),
        Credentials(),
        SecretText(),
        [SecretSource()],
        {"a": Credentials()},
        {SecretText(): 1},
        {"a": [{"b": (SecretSource(), Credentials())}], "c": SecretText()},
        np.array(SecretSource(), dtype=object),
    ],
)
def test_text_helpers_never_show_secrets(value):
    _assert_no_secrets(summarize_value(value))
    _assert_no_secrets(format_value(value))
    _assert_no_secrets(fill_template("{{ value }}", value))
    _assert_no_secrets(json.dumps(sample_value(value)))


def test_agent_sample_names_the_source_and_its_tables():
    sample = sample_value(SecretSource(name="turbines"))
    assert sample == {
        "type": "SecretSource",
        "value": "SecretSource · turbines",
        "tables": ["turbines", "farms"],
    }


def test_copied_python_of_a_frame_names_objects_in_cells():
    frame = pd.DataFrame({"source": [SecretSource(name="a"), [Credentials()]]})
    source = python_literal(frame)
    _assert_no_secrets(source)
    assert "'SecretSource · a'" in source


@pytest.mark.parametrize("port", PORTS)
def test_value_popup_never_shows_secrets(editor, port):
    node = editor.add_component(NODE)
    value = getattr(editor.graph.get_state(node), port)
    popup = editor._build_value_popup("Secret", None, value)
    _assert_no_secrets(_all_text(popup) + _frame_text(popup))


def test_value_popup_shows_type_name_and_tables(editor):
    preview = editor._value_preview(SecretSource(name="turbines"))
    assert preview.object == "SecretSource · turbines · `turbines`, `farms`"


def test_inspector_never_shows_secrets(editor):
    node = editor.add_component(NODE)
    select_on_canvas(editor._flow, node_id=node)
    editor._inspector._node_tabs.active = editor._inspector._tab_labels.index("Data")
    text = _all_text(editor._inspector._data_column)
    _assert_no_secrets(text + _frame_text(editor._inspector._data_column))
    assert "SecretSource · turbines · turbines, farms" in text
    spec = editor._component_specs[NODE]
    sections = editor._inspection_sections(node, spec)
    _assert_no_secrets(_all_text(*(section for _, section in sections)))


@pytest.mark.parametrize("port", PORTS)
def test_code_panel_result_never_shows_secrets(editor, port):
    node = editor.add_component(NODE)
    assert editor.open_code_panel(node, "expr")
    panel = editor.code_panel
    panel.outputs.value = port
    body = pn.Column(*panel._result_body, panel._result_footer)
    _assert_no_secrets(_all_text(body) + _frame_text(body))


def test_agent_preview_never_shows_secrets(editor):
    node = editor.add_component(NODE)
    report = preview_editor(editor, {node: "secret"})
    text = json.dumps(report, default=str)
    _assert_no_secrets(text)
    assert report["nodes"]["secret"]["outputs"]["source"]["value"] == "SecretSource · turbines"


def test_safe_frame_labels_object_cells_without_touching_the_frame():
    frame = secret_frame()
    shown = safe_frame(frame)
    assert list(shown["o"]) == ["SecretSource", "SecretText", "Credentials"]
    assert list(shown["x"]) == [1, 2, 3]
    assert isinstance(frame["o"][0], SecretSource)
    _assert_no_secrets(shown.to_string())


def test_a_0d_object_array_is_not_plain():
    assert not is_plain(np.array(SecretSource(), dtype=object))
    assert is_plain(np.float64(1.5))


def test_exception_text_masks_credentials():
    exc = ValueError("cannot reach postgresql://u:hunter2@h/db?sslmode=x&token=sk-secret")
    assert exception_text(exc) == (
        "ValueError: cannot reach postgresql://u:***@h/db?sslmode=x&token=***"
    )
    assert exception_text(KeyError("password=hunter2")) == "KeyError: 'password=***'"


@pytest.mark.parametrize(
    "message, shown",
    [
        ("cannot reach redis://:hunter2@h/0", "cannot reach redis://:***@h/0"),
        (
            'bad config {"password": "hunter2", "user": "u"}',
            'bad config {"password": "***", "user": "u"}',
        ),
        (
            "bad config {'secret': 'sk-secret', 'api_key': 'sk-secret'}",
            "bad config {'secret': '***', 'api_key': '***'}",
        ),
        ("connect(password='hunter2')", "connect(password='***')"),
        ("sent Authorization: Bearer sk-secret", "sent Authorization: Bearer ***"),
        ("sent Authorization: hunter2", "sent Authorization: ***"),
        ("rejected Bearer sk-secret.42 for h", "rejected Bearer *** for h"),
        ("bad config {'api-key': 'sk-secret'}", "bad config {'api-key': '***'}"),
        ("sent X-Api-Key: sk-secret", "sent X-Api-Key: ***"),
        ("login failed, password: hunter2", "login failed, password: ***"),
        ("login failed, password=hunter2 for u", "login failed, password=*** for u"),
        ("sent apikey=sk-secret", "sent apikey=***"),
        ("rejected Bearer abcdefghijklmnopqrst", "rejected Bearer ***"),
        ("connect(authorization='Basic sk-secret')", "connect(authorization='Basic ***')"),
        (
            'headers {"authorization": "Bearer sk-secret"}',
            'headers {"authorization": "Bearer ***"}',
        ),
        ("sent authorization=Bearer sk-secret", "sent authorization=Bearer ***"),
        ("sent Authorization: Token abc123", "sent Authorization: Token ***"),
        ("sent X-Api-Key: Secret", "sent X-Api-Key: ***"),
        ("connect(authorization='hunter')", "connect(authorization='***')"),
        ("sent Authorization: Bearer abcdef", "sent Authorization: Bearer ***"),
        ("sent Authorization: bEaReR abcdef", "sent Authorization: bEaReR ***"),
        ("sent Authorization: Basic abc", "sent Authorization: Basic ***"),
        ("sent Authorization: Basic dXNlcjpwYXNzd29yZA==", "sent Authorization: Basic ***"),
        ("sent Authorization: BASIC dXNlcjpwYXNzd29yZA==", "sent Authorization: BASIC ***"),
        ("sent Authorization: Token abcdef", "sent Authorization: Token ***"),
        ("sent Authorization: abcdef", "sent Authorization: ***"),
        ("sent X-Api-Key: secretkey", "sent X-Api-Key: ***"),
    ],
)
def test_exception_text_masks_quoted_and_bearer_credentials(message, shown):
    assert exception_text(ValueError(message)) == f"ValueError: {shown}"


@pytest.mark.parametrize(
    "message",
    [
        "Invalid token",
        "Bearer token required.",
        "Bearer authentication failed",
        "token: expired",
        "Authorization: token required",
        "Authorization: required",
        "Authorization: Token required",
        "Authorization header missing",
        "X-Api-Key: missing",
        "password must be set",
        "Password: must be at least 8 characters",
        '"max_tokens": 5',
        "http://h:8080/x",
    ],
)
def test_exception_text_keeps_messages_without_credentials(message):
    assert exception_text(ValueError(message)) == f"ValueError: {message}"


def test_safe_frame_labels_object_index_values_and_column_labels():
    frame = pd.DataFrame(
        [[1, 2], [3, 4]], index=[SecretSource(), "b"], columns=["x", SecretText()]
    )
    shown = safe_frame(frame)
    assert list(shown.index) == ["SecretSource", "b"]
    assert list(shown.columns) == ["x", "SecretText"]
    assert isinstance(frame.index[0], SecretSource)
    _assert_no_secrets(shown.to_html() + shown.to_string())
    nested = frame.set_axis(
        pd.MultiIndex.from_tuples([("a", SecretSource()), ("b", 1)], names=[SecretText(), "k"])
    )
    shown = safe_frame(nested)
    assert list(shown.index) == [("a", "SecretSource"), ("b", 1)]
    assert list(shown.index.names) == ["SecretText", "k"]
    _assert_no_secrets(shown.to_html())
    plain = pd.DataFrame({"x": [1], "s": ["a"]})
    assert safe_frame(plain) is plain
    plain_nested = plain.set_axis(pd.MultiIndex.from_tuples([("a", 1)], names=["k", "n"]))
    assert safe_frame(plain_nested) is plain_nested


def test_safe_frame_writes_out_tuple_labels():
    frame = pd.DataFrame([[1, 2]], columns=pd.MultiIndex.from_tuples([("a", 1), ("b", 2)]))
    shown = safe_frame(frame.set_axis(frame.columns.to_flat_index(), axis=1))
    assert list(shown.columns) == ["('a', 1)", "('b', 2)"]
    nested = pd.DataFrame(
        [[1]], columns=pd.Index([("a", SecretText())], name=("n", 1), tupleize_cols=False)
    )
    shown = safe_frame(nested)
    assert list(shown.columns) == ["('a', SecretText)"]
    assert shown.columns.name == "('n', 1)"


def test_inspector_input_summary_names_object_columns():
    frame = pd.DataFrame([[1, 2]], columns=["x", SecretText()])
    html = summarize_input_html(frame, "DataFrame")
    _assert_no_secrets(html)
    assert "SecretText" in html


def test_card_popout_table_never_shows_secrets(editor, monkeypatch):
    shown = []
    monkeypatch.setattr(editor_module, "open_dialog", lambda title, body, **kw: shown.append(body))
    node = editor.add_component(NODE)
    spec = editor._component_specs[NODE]
    editor._show_card_popout(node, spec, ("frame", secret_frame()))
    (body,) = shown
    _assert_no_secrets(_all_text(body) + _frame_text(body))
    assert "SecretText" in _frame_text(body)


def test_failed_output_message_never_shows_secrets(editor):
    node = editor.add_component(NODE)
    error = ReactiveError(ConnectionError("no route to postgresql://u:hunter2@h/db"))
    _assert_no_secrets(_all_text(editor._value_preview(error)))
    report = preview_editor(editor, {node: "secret"})
    _assert_no_secrets(json.dumps(report, default=str))


CONNECT_ERROR = "cannot connect to postgresql://u:SECRET@h/db"


class Notifications:
    def __init__(self):
        self.shown = []

    def error(self, message, duration):
        self.shown.append(message)


def test_a_toast_never_shows_a_password(monkeypatch, caplog):
    area = Notifications()
    monkeypatch.setattr(
        util_module, "pn", SimpleNamespace(state=SimpleNamespace(notifications=area), ui=pn.ui)
    )
    notify("error", f"Could not load the dashboard: {CONNECT_ERROR}")
    assert area.shown == [
        "Could not load the dashboard: cannot connect to postgresql://u:***@h/db"
    ]
    monkeypatch.setattr(
        util_module, "pn", SimpleNamespace(state=SimpleNamespace(notifications=None), ui=pn.ui)
    )
    notify("error", CONNECT_ERROR)
    assert "SECRET" not in caplog.text and "u:***@h" in caplog.text


def test_a_rejected_value_names_no_credential():
    from panel_flowdash.agent.validation import _check_value

    message = _check_value(param.Selector(objects=["a"]), "password=hunter2")
    assert "password=***" in message
    assert "hunter2" not in message


def test_the_csv_download_quotes_text_a_spreadsheet_would_run():
    from panel_flowdash.ui.inspect_sheet import csv_text

    frame = pd.DataFrame(
        {
            "=cmd()": ['=HYPERLINK("https://x.example")', "+1", "@SUM(A1)", "-2", "plain"],
            "n": [-1, 2, 3, 4, 5],
        }
    )
    rows = csv_text(frame).splitlines()
    assert rows[0] == "'=cmd(),n"
    assert rows[1].startswith("\"'=HYPERLINK(") and rows[1].endswith(",-1")
    assert [r.split(",")[0] for r in rows[2:]] == ["'+1", "'@SUM(A1)", "'-2", "plain"]


def test_the_csv_download_quotes_formulas_in_categories_arrow_strings_and_column_levels():
    pa = pytest.importorskip("pyarrow")
    from panel_flowdash.ui.inspect_sheet import csv_text

    frame = pd.DataFrame(
        {
            "c": pd.Categorical(["=HYPERLINK(1)", "+1+1", "ok"]),
            "s": pd.Series(["=CMD()", "-2+3", "ok"], dtype=pd.ArrowDtype(pa.string())),
            "l": pd.Series(["@A1", None, "ok"], dtype=pd.ArrowDtype(pa.large_string())),
            "t": pd.Series(["=1", "x", "ok"], dtype="string"),
        }
    )
    rows = csv_text(frame).splitlines()
    assert rows[1:] == ["'=HYPERLINK(1),'=CMD(),'@A1,'=1", "'+1+1,'-2+3,,x", "ok,ok,ok,ok"]

    nested = pd.DataFrame([[1]], columns=pd.MultiIndex.from_tuples([("=cmd()", "+sub")]))
    assert csv_text(nested).splitlines()[:2] == ["'=cmd()", "'+sub"]
