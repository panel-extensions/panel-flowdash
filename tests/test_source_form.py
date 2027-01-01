"""The connect-a-source form as a component of its own, as Admin > Sources and a host app's dialog embed it."""

from __future__ import annotations

import logging

import panel as pn
import pytest

from panel_flowdash.admin.sources import KEEP_SECRET, SourceForm
from panel_flowdash.sources import SourceKind

from .fake_sources import PASSWORD, SCHEMA

KIND = SourceKind(
    "warehouse", "Warehouse", SCHEMA, test=lambda request: None, connect=lambda request: None
)


def test_the_form_shows_the_fields_its_conditions_ask_for():
    form = SourceForm(KIND, {"host": "db", "auth": "password"})
    assert form.shown == ["host", "port", "auth", "password"]
    assert list(pn.panel(form).objects) == [form.widgets[n] for n in form.shown]
    events = []
    form.param.watch(events.append, "changed")
    form.widgets["auth"].value = "token"
    assert form.shown == ["host", "port", "auth", "token"]
    assert events


def test_a_schema_works_without_a_kind():
    form = SourceForm(SCHEMA, {"host": "db"})
    assert form.values()["host"] == "db"
    assert form.values()["port"] == "5432"


def test_validated_checks_required_fields_and_types():
    form = SourceForm(KIND, {"auth": "password"})
    values, problems = form.validated()
    assert any("Host" in p for p in problems)
    form.widgets["host"].value = "db"
    form.widgets["password"].value = PASSWORD
    values, problems = form.validated()
    assert not problems
    assert values["port"] == 5432 and values["password"] == PASSWORD


def test_references_are_limited_to_the_allowed_variables():
    refused = SourceForm(KIND, {"host": "db", "auth": "password", "password": "${HOME_SECRET}"})
    assert any("HOME_SECRET" in p for p in refused.validated()[1])
    allowed = SourceForm(
        KIND,
        {"host": "db", "auth": "password", "password": "${WAREHOUSE_PASSWORD}"},
        allowed_env=["WAREHOUSE_*"],
    )
    values, problems = allowed.validated()
    assert not problems and values["password"] == "${WAREHOUSE_PASSWORD}"


def test_an_edit_keeps_an_empty_secret():
    form = SourceForm(KIND, {"host": "db", "auth": "password"}, editing=True)
    assert form.widgets["password"].helper_text == KEEP_SECRET
    assert not form.validated()[1]
    assert any("Password" in p for p in SourceForm(KIND, {"host": "db"}).validated()[1])


def test_a_secret_stays_out_of_the_debug_log(caplog):
    form = SourceForm(KIND, {"host": "db", "auth": "password"})
    with caplog.at_level(logging.DEBUG):
        form.widgets["password"]._log("received %s", PASSWORD)
    assert PASSWORD not in caplog.text


def test_clear_secrets_empties_only_the_secret_fields():
    form = SourceForm(KIND, {"host": "db", "auth": "password", "password": PASSWORD})
    form.clear_secrets()
    assert form.values()["password"] == ""
    assert form.values()["host"] == "db"


def test_a_boolean_field_starts_at_its_default():
    schema = {
        "properties": {"ssl": {"type": "boolean", "default": True}, "verbose": {"type": "boolean"}}
    }
    form = SourceForm(schema)
    assert form.widgets["ssl"].value is True and form.widgets["verbose"].value is False
    assert SourceForm(schema, {"ssl": False}).widgets["ssl"].value is False


def test_a_multiline_secret_stays_out_of_the_debug_log(caplog):
    key = "first line of the key\nabc123secret\nlast line"
    schema = {"properties": {"key": {"type": "string", "writeOnly": True, "format": "textarea"}}}
    form = SourceForm(schema, {"key": key})
    with caplog.at_level(logging.DEBUG):
        form.widgets["key"]._log("received %s", key)
    assert "abc123secret" not in caplog.text
    assert form.values()["key"] == key


@pytest.mark.parametrize("kind", ["integer", "number"])
def test_a_number_field_refuses_text(kind):
    schema = {"properties": {"size": {"type": kind, "title": "Size"}}}
    _, problems = SourceForm(schema, {"size": "many"}).validated()
    assert any("Size" in p for p in problems)


def test_an_edit_keeps_a_reference_to_a_variable():
    form = SourceForm(
        KIND,
        {"host": "db", "auth": "password", "password": "${WAREHOUSE_PASSWORD}"},
        editing=True,
        allowed_env=["WAREHOUSE_*"],
    )
    values, problems = form.validated()
    assert not problems and values["password"] == "${WAREHOUSE_PASSWORD}"


def test_clear_secrets_drops_what_was_typed_but_not_committed():
    form = SourceForm(KIND, {"host": "db", "auth": "password"})
    form.widgets["password"]._process_events({"value_input": PASSWORD})
    assert form.values()["password"] == PASSWORD
    form.clear_secrets()
    assert form.values()["password"] == ""
