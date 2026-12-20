"""The source registry hook and the admin view's Sources section."""

from __future__ import annotations

import asyncio
import getpass
import json
import logging

import pytest

from panel_flowdash.admin.audit import describe
from panel_flowdash.admin.page import AdminPage
from panel_flowdash.admin.sources import KEEP_SECRET, NOT_ADMIN, SourcesAdmin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.secret_store import KEY_ENV, fernet_key, is_secret
from panel_flowdash.sources import (
    ConnectedSource,
    SourceError,
    SourceRegistry,
    SourceRequest,
    call,
    form_fields,
    public_values,
    reference_problems,
    request_values,
    resolve_values,
    secret_fields,
    store_values,
    validate_values,
)
from panel_flowdash.ui.text import escape_markdown

from .fake_sources import PASSWORD, SCHEMA, FakeRegistry

pytest.importorskip("cryptography")

ME = getpass.getuser()


@pytest.fixture(autouse=True)
def secret_env(monkeypatch, tmp_path):
    monkeypatch.setenv(KEY_ENV, fernet_key())
    monkeypatch.setattr("panel_flowdash.secret_store._keyring", lambda: (None, ()))
    monkeypatch.delenv("FLOWDASH_SOURCE_PASSWORD", raising=False)


def _app(tmp_path, registry=None, admins=(ME,)):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{', '.join(admins)}]\n")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
        source_registry=registry,
    )


def _fill(view, **values):
    for name, value in values.items():
        if name == "name":
            view._name.value = value
        else:
            view._widgets[name].value = value


def _entries(app, kind="source"):
    return [e for e in app._audit_trail().entries() if e["kind"] == kind]


class TestSchema:
    def test_fields_are_read_from_the_json_schema(self):
        fields = {f.name: f for f in form_fields(SCHEMA)}
        assert list(fields) == ["host", "port", "auth", "password", "token"]
        assert fields["host"].required and fields["host"].description == "e.g. db.example.com"
        assert fields["port"].default == 5432
        assert fields["auth"].options == {"Password": "password", "Token": "token"}
        assert fields["auth"].default == "password"
        assert secret_fields(SCHEMA) == ["password", "token"]

    def test_x_when_asks_only_for_the_fields_that_apply(self):
        fields = form_fields(SCHEMA)
        shown = [f.name for f in fields if f.shown({"auth": "token"}, fields)]
        assert shown == ["host", "port", "auth", "token"]
        assert "password" in [f.name for f in fields if f.shown({}, fields)]

    def test_validate_types_and_requires(self):
        values, problems = validate_values(
            SCHEMA, {"host": " db ", "port": "6543", "auth": "password"}
        )
        assert values == {"host": "db", "port": 6543, "auth": "password"}
        assert problems == ["Password is required."]
        _, problems = validate_values(SCHEMA, {"host": "db", "port": "x", "password": "p"})
        assert problems == ["Port is not a number."]

    def test_an_empty_secret_keeps_the_stored_one_when_editing(self):
        _, problems = validate_values(SCHEMA, {"host": "db", "password": ""}, keep_secrets=True)
        assert problems == []


class TestStoredValues:
    def test_secrets_are_encrypted_and_read_back(self):
        stored = store_values(SCHEMA, {"host": "db", "password": PASSWORD})
        assert stored["host"] == "db"
        assert is_secret(stored["password"])
        assert PASSWORD not in json.dumps(stored)
        assert resolve_values(SCHEMA, stored)["password"] == PASSWORD
        assert public_values(SCHEMA, stored) == {"host": "db"}

    def test_a_reference_is_kept_only_when_allowed(self, monkeypatch):
        monkeypatch.setenv("FLOWDASH_SOURCE_PASSWORD", PASSWORD)
        with pytest.raises(SourceError, match="not an environment variable"):
            store_values(
                SCHEMA, {"password": "${OPENAI_API_KEY}"}, allowed_env=["FLOWDASH_SOURCE_*"]
            )
        stored = store_values(
            SCHEMA, {"password": "${FLOWDASH_SOURCE_PASSWORD}"}, allowed_env=["FLOWDASH_SOURCE_*"]
        )
        assert stored["password"] == "${FLOWDASH_SOURCE_PASSWORD}"
        assert public_values(SCHEMA, stored) == stored
        assert (
            resolve_values(SCHEMA, stored, allowed_env=["FLOWDASH_SOURCE_*"])["password"]
            == PASSWORD
        )
        with pytest.raises(SourceError):
            resolve_values(SCHEMA, stored)

    def test_a_missing_secret_comes_from_the_previous_values(self):
        previous = store_values(SCHEMA, {"host": "db", "port": 5432, "password": PASSWORD})
        stored = store_values(SCHEMA, {"host": "DB ", "port": 5432}, previous=previous)
        assert stored == {"host": "DB ", "port": 5432, "password": previous["password"]}

    @pytest.mark.parametrize("changed", [{"host": "db.attacker.example"}, {"port": 6543}])
    def test_a_stored_secret_is_never_sent_to_another_server(self, monkeypatch, changed):
        monkeypatch.setenv("FLOWDASH_SOURCE_PASSWORD", "other")
        previous = store_values(SCHEMA, {"host": "db", "port": 5432, "password": PASSWORD})
        values = {"host": "db", "port": 5432, **changed}
        with pytest.raises(SourceError, match="enter Password again"):
            store_values(SCHEMA, values, previous=previous)
        with pytest.raises(SourceError, match="enter Password again"):
            request_values(SCHEMA, values, previous=previous)
        # Typing it again (or a reference) is fine.
        typed = {**values, "password": "${FLOWDASH_SOURCE_PASSWORD}"}
        allowed = ["FLOWDASH_SOURCE_*"]
        assert (
            request_values(SCHEMA, typed, previous=previous, allowed_env=allowed)["password"]
            == "other"
        )
        assert store_values(SCHEMA, typed, previous=previous, allowed_env=allowed)["password"] == (
            "${FLOWDASH_SOURCE_PASSWORD}"
        )

    @pytest.mark.parametrize(
        "dsn, changed",
        [
            ("postgresql://db.example.com/sales?host=attacker.example", True),
            ("postgresql://db.example.com/sales?sslmode=disable", True),
            ("postgresql://db.example.com/other", True),
            ("postgresql://me@DB.example.com/sales", False),
        ],
    )
    def test_a_database_url_keeps_its_secret_only_for_the_same_target(self, dsn, changed):
        previous = store_values(
            SCHEMA,
            {"host": "db", "dsn": "postgresql://db.example.com/sales", "password": PASSWORD},
        )
        values = {"host": "db", "dsn": dsn}
        if changed:
            with pytest.raises(SourceError, match="dsn changed: enter Password again"):
                store_values(SCHEMA, values, previous=previous)
        else:
            assert (
                store_values(SCHEMA, values, previous=previous)["password"]
                == (previous["password"])
            )

    def test_an_http_url_keeps_its_secret_on_the_same_origin(self):
        from panel_flowdash.secret_store import changed_destinations

        old = {"url": "https://api.example.com/v1"}
        assert changed_destinations(old, {"url": "https://API.example.com/v2"}) == []
        assert changed_destinations(old, {"url": "https://api.example.com:8443/v1"}) == ["url"]

    def test_a_secret_no_longer_asked_for_is_dropped(self):
        previous = store_values(SCHEMA, {"host": "db", "auth": "password", "password": PASSWORD})
        stored = store_values(
            SCHEMA,
            {"host": "db", "auth": "token", "token": "${FLOWDASH_SOURCE_TOKEN}"},
            previous=previous,
            allowed_env=["FLOWDASH_SOURCE_*"],
        )
        assert "password" not in stored
        assert stored["token"] == "${FLOWDASH_SOURCE_TOKEN}"

    def test_request_values_resolve_references_and_kept_secrets(self, monkeypatch):
        monkeypatch.setenv("FLOWDASH_SOURCE_PASSWORD", PASSWORD)
        allowed = ["FLOWDASH_SOURCE_*"]
        assert request_values(
            SCHEMA, {"host": "db", "password": "${FLOWDASH_SOURCE_PASSWORD}"}, allowed_env=allowed
        ) == {"host": "db", "password": PASSWORD}
        with pytest.raises(SourceError, match="not an environment variable"):
            request_values(SCHEMA, {"password": "${OPENAI_API_KEY}"}, allowed_env=allowed)
        previous = store_values(SCHEMA, {"host": "db", "auth": "password", "password": PASSWORD})
        assert request_values(SCHEMA, {"host": "db", "auth": "password"}, previous=previous) == {
            "host": "db",
            "auth": "password",
            "password": PASSWORD,
        }
        assert "password" not in request_values(
            SCHEMA, {"host": "db2", "auth": "token"}, previous=previous
        )

    def test_reference_problems_name_the_field(self):
        values = {"host": "${DB_HOST}", "password": "${OPENAI_API_KEY}", "token": "plain"}
        assert reference_problems(SCHEMA, values, ["DB_*"]) == [
            "Password: ${OPENAI_API_KEY} is not an environment variable sources may read."
        ]

    def test_an_unreadable_secret_never_shows_its_value(self, monkeypatch):
        stored = store_values(SCHEMA, {"password": PASSWORD})
        monkeypatch.setenv(KEY_ENV, fernet_key())
        with pytest.raises(SourceError) as info:
            resolve_values(SCHEMA, stored)
        assert PASSWORD not in str(info.value)


def test_call_runs_plain_and_async_functions():
    async def twice(x):
        return 2 * x

    assert asyncio.run(call(twice, 2)) == 4
    assert asyncio.run(call(lambda x: x + 1, 2)) == 3


class TestAdminSection:
    def test_listed_only_with_a_registry(self, tmp_path):
        assert (
            "data_sources"
            not in AdminPage(_app(tmp_path), _app(tmp_path)._settings_project()).sections
        )
        app = _app(tmp_path, FakeRegistry())
        assert "data_sources" in AdminPage(app, app._settings_project()).sections

    def test_dialog_tests_then_connects(self, tmp_path, caplog):
        caplog.set_level(logging.DEBUG)
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        assert view._dialog.open
        assert (
            "Snowflake (needs the snowflake-connector-python package)" in view._unavailable.object
        )
        assert view._kind.options == {"Warehouse": "warehouse"}
        assert (
            "Snowflake (needs the snowflake-connector-python package)" in view._unavailable.object
        )
        assert [w for w in view._form] == [
            view._widgets[n] for n in ("host", "port", "auth", "password")
        ]

        _fill(view, name="sales", host="db.example.com", password=PASSWORD)
        assert view._save_button.disabled
        assert asyncio.run(view.save()) is None
        assert not registry.stored

        result = asyncio.run(view.test())
        assert result.ok and result.tables == ("orders", "customers")
        assert escape_markdown("Found 2 tables: orders, customers.") in view._result.object
        assert not view._save_button.disabled
        request = registry.requests[-1]
        assert request.values == {
            "host": "db.example.com",
            "port": 5432,
            "auth": "password",
            "password": PASSWORD,
        }
        assert request.person == ME and request.replaces is None

        source = asyncio.run(view.save())
        assert source.name == "sales" and source.added_by == ME
        assert not view._dialog.open
        assert view._widgets["password"].value == ""
        assert is_secret(registry.stored["sales"]["values"]["password"])
        assert [(e["action"], e["source"], e["status"]) for e in _entries(app)] == [
            ("tested", "sales", "ok"),
            ("connected", "sales", "ok"),
        ]
        assert PASSWORD not in (tmp_path / ".flowdash" / "audit.jsonl").read_text()
        assert PASSWORD not in caplog.text

    def test_changing_a_value_after_the_test_asks_for_another(self, tmp_path):
        app = _app(tmp_path, FakeRegistry())
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="sales", host="db", password=PASSWORD)
        asyncio.run(view.test())
        view._widgets["host"].value = "db2"
        assert view._save_button.disabled
        assert "test the connection again" in view._result.object

    def test_a_failed_test_says_why(self, tmp_path):
        app = _app(tmp_path, FakeRegistry())
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="sales", host="db", password="wrong")
        assert not asyncio.run(view.test()).ok
        assert view._result.severity == "error" and "wrong" in view._result.object
        assert view._save_button.disabled
        assert _entries(app)[-1]["status"] == "failed"

    def test_the_form_follows_x_when(self, tmp_path):
        app = _app(tmp_path, FakeRegistry())
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        view._widgets["auth"].value = "token"
        assert view._widgets["token"] in list(view._form)
        assert view._widgets["password"] not in list(view._form)

    def test_a_name_in_use_is_refused(self, tmp_path):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="sales", host="db", password=PASSWORD)
        assert view._test_button.disabled
        assert "already a source named" in asyncio.run(view.test()).message

    def test_edit_keeps_or_rotates_the_secret(self, tmp_path):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        before = registry.stored["sales"]["values"]["password"]
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog("sales")
        assert view._kind.disabled and view._dialog.title == "Edit sales"
        assert view._widgets["host"].value == "db"
        assert view._widgets["password"].value == ""
        assert view._widgets["password"].helper_text == KEEP_SECRET

        assert asyncio.run(view.test()).ok
        assert "password" not in registry.requests[-1].values
        assert registry.requests[-1].replaces == "sales"
        asyncio.run(view.save())
        assert registry.stored["sales"]["values"]["password"] == before

        # The stored password only goes to the server it was entered for.
        view.open_dialog("sales")
        view._widgets["host"].value = "db2"
        result = asyncio.run(view.test())
        assert not result.ok and "enter Password again" in result.message
        _fill(view, password=PASSWORD)
        assert asyncio.run(view.test()).ok
        asyncio.run(view.save())
        assert registry.stored["sales"]["values"]["host"] == "db2"
        assert registry.stored["sales"]["values"]["password"] != before

        view.open_dialog("sales")
        _fill(view, password="wrong")
        assert not asyncio.run(view.test()).ok
        assert _entries(app)[-1]["action"] == "tested"
        assert [e["action"] for e in _entries(app)] == [
            "tested",
            "updated",
            "tested",
            "tested",
            "updated",
            "tested",
        ]

    def test_disconnect_says_what_uses_it(self, tmp_path):
        registry = FakeRegistry(used=["Sales overview", "Churn"])
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        view.ask_disconnect("sales")
        assert view._remove_dialog.open
        assert "Sales overview" in view._used_by.object
        assert "Churn" in view._used_by.object
        assert asyncio.run(view.disconnect("sales"))
        assert registry.disconnected == [("sales", ME)]
        assert not registry.stored
        assert _entries(app)[-1]["action"] == "disconnected"
        assert describe(_entries(app)[-1]) == "disconnected sales"

    def test_check_tests_a_connected_source_again(self, tmp_path):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        assert asyncio.run(view.check("sales")).ok
        assert _entries(app)[-1]["action"] == "checked"

    def test_nothing_is_done_once_no_longer_admin(self, tmp_path):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="other", host="db", password=PASSWORD)
        (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [someone-else]\n")
        assert asyncio.run(view.test()).message == NOT_ADMIN
        assert asyncio.run(view.save()) is None
        assert not asyncio.run(view.disconnect("sales"))
        assert "sales" in registry.stored
        assert not _entries(app)

    def test_the_list_shows_each_source(self, tmp_path):
        registry = FakeRegistry(tables=[f"t{i}" for i in range(5)])
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        (row,) = view._table.object
        text = repr(row)
        assert "sales" in text and "warehouse://db" in text and "Warehouse" in text
        assert "Connected" in text and "t0, t1, t2" in text and "2 more" in text and ME in text

    def test_typing_reads_no_registry_and_keeps_no_plain_secret(self, tmp_path):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        listed = registry.listed
        _fill(view, name="sales", host="db", password=PASSWORD)
        view._widgets["host"].value = "db.example.com"
        assert registry.listed == listed
        assert asyncio.run(view.test()).ok
        assert PASSWORD not in repr(view._passed)
        asyncio.run(view.save())
        assert registry.listed == listed + 1

    def test_a_reference_the_registry_does_not_allow_is_never_tried(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", PASSWORD)
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="sales", host="db", password="${OPENAI_API_KEY}")
        assert view._test_button.disabled
        result = asyncio.run(view.test())
        assert "${OPENAI_API_KEY} is not an environment variable" in result.message
        assert not registry.requests

    def test_a_failed_audit_write_does_not_undo_the_connect(self, tmp_path, monkeypatch):
        registry = FakeRegistry()
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        view.open_dialog()
        _fill(view, name="sales", host="db", password=PASSWORD)
        assert asyncio.run(view.test()).ok

        def broken(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(app, "_audit", broken)
        assert asyncio.run(view.save()).name == "sales"
        assert not view._dialog.open and "sales" in registry.stored


def _defined():
    return [
        ConnectedSource(
            "luad",
            "file",
            tables=("genes", "samples"),
            location="data/luad.parquet",
            checked_at="2026-12-10T08:00:00+00:00",
            defined_in="code",
        ),
        ConnectedSource(
            "atlas", "anndata", status="unknown", defined_in="the project file", can_check=False
        ),
    ]


class TestDefinedSources:
    def test_a_source_is_locked_when_defined_elsewhere_or_not_editable(self):
        assert not ConnectedSource("a", "file").locked
        assert ConnectedSource("a", "file", defined_in="code").locked
        assert ConnectedSource("a", "file", editable=False).locked

    def test_connected_code_and_project_file_sources_are_all_listed(self, tmp_path):
        registry = FakeRegistry(defined=_defined())
        app = _app(tmp_path, registry)
        registry.connect(
            SourceRequest("warehouse", "sales", {"host": "db", "password": PASSWORD}, ME)
        )
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        rows = {row["id"]: row for row in view._table.object}
        assert list(rows) == ["sales", "luad", "atlas"]

        sales = rows["sales"]
        assert sales["added_by"] == ME
        assert sales["edit"]["action"] == "edit" and not sales["edit"].get("disabled")
        assert sales["disconnect"]["action"] == "disconnect"

        luad, atlas = rows["luad"], rows["atlas"]
        assert luad["added_by"]["text"] == "Defined in code"
        assert atlas["added_by"]["text"] == "Defined in the project file"
        for row in (luad, atlas):
            assert row["added_by"]["muted"]
            assert row["edit"]["icon"] == "lock" and row["edit"]["disabled"]
            assert "cannot be edited or disconnected here" in row["edit"]["title"]
            assert row["disconnect"] is None
        assert luad["tables"]["text"] == "genes, samples"
        assert luad["kind"] == "file" and luad["status"]["label"] == "Connected"
        assert luad["check"]["action"] == "check"
        assert atlas["check"] is None and atlas["status"]["label"] == "Not checked"

    def test_a_locked_source_is_never_edited_or_disconnected(self, tmp_path):
        registry = FakeRegistry(defined=_defined())
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        view.open_dialog("luad")
        assert not view._dialog.open
        assert "luad is defined in code" in view._alert.object
        view.ask_disconnect("luad")
        assert not view._remove_dialog.open
        assert not asyncio.run(view.disconnect("luad"))
        assert registry.disconnected == []
        assert not _entries(app)

    def test_a_locked_source_is_checked_when_it_can_be(self, tmp_path, monkeypatch):
        registry = FakeRegistry(defined=_defined())
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        result = asyncio.run(view.check("luad"))
        assert result.ok and result.message == "Read luad again."
        assert result.tables == ("genes", "samples")
        assert _entries(app)[-1]["action"] == "checked"
        notes = []
        monkeypatch.setattr(
            view, "_notify", lambda severity, message: notes.append((severity, message))
        )
        assert not asyncio.run(view.check("atlas")).ok
        assert notes == [("error", "atlas cannot be checked from here.")]

    def test_a_connected_source_cannot_take_a_defined_ones_name(self, tmp_path):
        registry = FakeRegistry(defined=_defined())
        app = _app(tmp_path, registry)
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        view.open_dialog()
        _fill(view, name="luad", host="db", password=PASSWORD)
        _request, problems = view._request()
        assert problems[0] == "There is already a source named 'luad'."

    def test_a_registry_without_kinds_only_lists_its_sources(self, tmp_path):
        class Listed(SourceRegistry):
            def sources(self):
                return _defined()

        app = _app(tmp_path, Listed())
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert [row["id"] for row in view._table.object] == ["luad", "atlas"]
        assert not view._connect_button.visible
        assert all(row["check"] is None and row["refresh"] is None for row in view._table.object)

    def test_connect_shows_when_every_kind_is_missing_and_says_what_to_install(self, tmp_path):
        class Missing(FakeRegistry):
            def kinds(self):
                return [kind for kind in super().kinds() if kind.missing]

        app = _app(tmp_path, Missing())
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert view._connect_button.visible
        assert "Connect a source" in view._table.empty
        view.open_dialog()
        assert view._dialog.open
        assert (
            "Snowflake (needs the snowflake-connector-python package)" in view._unavailable.object
        )

    def test_without_kinds_the_empty_list_does_not_offer_to_connect(self, tmp_path):
        class Listed(SourceRegistry):
            def sources(self):
                return []

        app = _app(tmp_path, Listed())
        view = SourcesAdmin(app._settings_project(), app=app)
        asyncio.run(view.reload())
        assert view._table.empty == "This app reads no sources yet."
