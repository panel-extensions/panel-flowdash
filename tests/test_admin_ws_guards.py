"""Admin actions refuse what the browser can send for hidden, disabled or read-only controls."""

import getpass
import io
import pathlib

import pytest

from panel_flowdash import ai, app as app_module, audit, project as project_module
from panel_flowdash.admin import ADMIN_ROUTE, AdminPage, ai as ai_module
from panel_flowdash.admin.ai import AISettings
from panel_flowdash.admin.form import using_app
from panel_flowdash.admin.permissions import PermissionsForm
from panel_flowdash.admin.schedules import SchedulesAdmin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.delivery import DeliverySettings, delivery_settings
from panel_flowdash.project import PROJECT_FILE, load_project
from panel_flowdash.schedules import _STORES, Schedule

ME = getpass.getuser()

DOC = """\
flowdash: 1
title: Weekly sales
nodes:
  note:
    component: Text/Markdown
    config: {text: 'Sales are **up**'}
    position: [0, 0]
layout:
  tiles:
  - {node: note}
"""


@pytest.fixture
def sections(monkeypatch):
    """Give each test its own copy of the section registry, with the built-in sections."""
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    return project_module._SECTIONS


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(audit, "_TRAILS", {})
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    _STORES.clear()
    yield
    _STORES.clear()


def _app(tmp_path, text="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n{text}")
    params.setdefault("auth_config", AuthConfig())
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=params.pop("store", MemoryAssetStore()),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


def _section(app, name):
    return app._admin_view(f"{ADMIN_ROUTE}/{name}").view(name)


def _read_only(app, cls):
    with using_app(app):
        return cls(app._settings_project(), editable=False)


class TestAssetsChats:
    def _setup(self, tmp_path):
        store = MemoryAssetStore()
        dash = store.create_asset("ana", "Fleet")
        chat = store.create_asset("ana", "Q", kind=CHAT_KIND)
        app = _app(tmp_path, store=store)
        sent = []
        app._downloader.transfer = lambda **_kw: sent.append(
            (app._downloader.filename, app._downloader.callback())
        )
        return store, dash, chat, _section(app, "assets"), sent

    def test_change_owner_refuses_a_chat(self, sections, tmp_path):
        store, _dash, chat, view, _sent = self._setup(tmp_path)
        assert not view.change_owner([chat.asset_id], "bo")
        assert store.get_owner(chat.asset_id) == "ana"
        assert view._alert.visible

    def test_change_owner_moves_the_dashboards_of_a_mixed_selection(self, sections, tmp_path):
        store, dash, chat, view, _sent = self._setup(tmp_path)
        assert view.change_owner([dash.asset_id, chat.asset_id], "bo")
        assert store.get_owner(dash.asset_id) == "bo"
        assert store.get_owner(chat.asset_id) == "ana"

    def test_download_refuses_a_chat(self, sections, tmp_path):
        _store, _dash, chat, view, sent = self._setup(tmp_path)
        assert not view.download([chat.asset_id])
        assert sent == [] and view._alert.visible

    def test_download_exports_the_dashboards_of_a_mixed_selection(self, sections, tmp_path):
        _store, dash, chat, view, sent = self._setup(tmp_path)
        assert view.download([dash.asset_id, chat.asset_id])
        ((name, payload),) = sent
        assert name.endswith(".yaml") and isinstance(payload, io.StringIO)
        assert "Fleet" in payload.getvalue()

    def test_make_home_refuses_a_chat(self, sections, tmp_path):
        _store, dash, chat, view, _sent = self._setup(tmp_path)
        assert not view.make_home(chat.asset_id)
        general = load_project(tmp_path / PROJECT_FILE).get("general")
        assert "home_dashboard" not in general
        assert view.make_home(dash.asset_id)
        general = load_project(tmp_path / PROJECT_FILE).get("general")
        assert general["home_dashboard"] == dash.asset_id


class TestAdminPageSave:
    def _page(self, tmp_path, allowed):
        app = _app(tmp_path)
        page = AdminPage(app, app._settings_project(), authorize=lambda: allowed["now"])
        form = page.view("permissions")
        form._widgets["default_allow"].value = False
        return page

    def test_save_refuses_without_authority(self, sections, tmp_path):
        allowed = {"now": True}
        page = self._page(tmp_path, allowed)
        allowed["now"] = False
        assert not page.save("permissions")
        assert "no longer an admin" in page._views["permissions"]._alert.object
        assert not page.save_all()
        assert load_project(tmp_path / PROJECT_FILE).get("permissions") is None

    def test_save_writes_with_authority(self, sections, tmp_path):
        page = self._page(tmp_path, {"now": True})
        assert page.save("permissions")
        assert load_project(tmp_path / PROJECT_FILE).get("permissions")["default_allow"] is False


class TestSettingsFormReadOnly:
    def test_a_read_only_form_does_not_save(self, sections, tmp_path):
        app = _app(tmp_path)
        form = _read_only(app, PermissionsForm)
        form._widgets["default_allow"].value = False
        assert not form.save()
        assert load_project(tmp_path / PROJECT_FILE).get("permissions") is None

    def test_an_editable_form_saves(self, sections, tmp_path):
        app = _app(tmp_path)
        with using_app(app):
            form = PermissionsForm(app._settings_project())
        form._widgets["default_allow"].value = False
        assert form.save()
        assert load_project(tmp_path / PROJECT_FILE).get("permissions")["default_allow"] is False


AI_TEXT = "ai:\n  models:\n    - id: openai:a\n    - id: openai:b\n"


class TestAISettingsReadOnly:
    def test_a_read_only_view_changes_nothing(self, sections, tmp_path, monkeypatch):
        monkeypatch.setenv("FLOWDASH_AI_ENV_VARS", "TEAM_OPENAI_KEY")
        app = _app(tmp_path, AI_TEXT)
        before = (tmp_path / PROJECT_FILE).read_text()
        view = _read_only(app, AISettings)
        assert not view.write({"default": "openai:b"})
        assert not view.set_default("openai:b")
        assert not view.remove_model("openai:a")
        view.open_model(None)
        view._model_id.value = "openai:c"
        assert not view.save_model()
        view.open_key_dialog("openai")
        assert view._key_provider is None
        view._env_name.value = "TEAM_OPENAI_KEY"
        assert not view.save_key()
        view._save_web(None)
        assert (tmp_path / PROJECT_FILE).read_text() == before

    async def test_a_read_only_view_tests_no_key(self, sections, tmp_path, monkeypatch):
        checked = []

        async def check_key(*args):
            checked.append(args)

        monkeypatch.setattr(ai_module, "check_key", check_key)
        view = _read_only(_app(tmp_path, AI_TEXT), AISettings)
        view._key_provider = "openai"

        assert await view.test_typed() is None
        assert checked == []

    def test_an_editable_view_writes(self, sections, tmp_path):
        app = _app(tmp_path, AI_TEXT)
        view = _section(app, "ai")
        assert view.set_default("openai:b")
        assert view.remove_model("openai:a")
        ai_section = load_project(tmp_path / PROJECT_FILE).get("ai")
        assert ai_section["default"] == "openai:b"
        assert [m["id"] for m in ai_section["models"]] == ["openai:b"]


def _schedules_app(tmp_path):
    app = app_module.FlowDashApp(
        registry={}, store=MemoryAssetStore(), project_dir=tmp_path, deliveries={"capture": print}
    )
    app._is_admin = app._admin_possible = app._admin_by_token = True
    editor = app._editor
    model = editor.new_dashboard("Weekly sales")
    editor.import_dashboard(DOC)
    editor.save()
    app.asset_id = model.asset_id
    return app


class TestSchedulesReadOnly:
    def test_a_read_only_section_saves_nothing(self, isolated, tmp_path):
        app = _schedules_app(tmp_path)
        section = _read_only(app, SchedulesAdmin)
        schedule = Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture")
        with pytest.raises(PermissionError):
            section.save(schedule, new=True)
        assert app._schedule_store().all() == []
        with pytest.raises(PermissionError):
            section.save_settings(DeliverySettings(base_url="https://evil.example.com"))
        assert delivery_settings(app._settings_project()).base_url is None

    def test_an_editable_section_saves(self, isolated, tmp_path):
        app = _schedules_app(tmp_path)
        with using_app(app):
            section = SchedulesAdmin(app._settings_project())
        schedule = Schedule(asset_id=app.asset_id, owner=app._identity.user, channel="capture")
        saved = section.save(schedule, new=True)
        assert [s.id for s in app._schedule_store().all()] == [saved.id]
        section.save_settings(DeliverySettings(base_url="https://dash.example.com"))
        assert delivery_settings(app._settings_project()).base_url == "https://dash.example.com"


PERMISSIONS_TEXT = (
    "permissions:\n"
    "  people:\n    bo:\n      groups: [ops]\n"
    "  sensitive_components: [Sources/*]\n"
    "  approval_rules:\n    - tool: run_sql\n"
)


class TestPermissionsForm:
    def test_a_read_only_form_ignores_direct_edits(self, sections, tmp_path):
        app = _app(tmp_path, PERMISSIONS_TEXT)
        form = _read_only(app, PermissionsForm)
        before = (form.extra, set(form._added_groups))
        form.add_person("dee")
        form.add_group("sales")
        form.set_groups("bo", [])
        form.set_assistant("bo", False)
        form.remove_person("bo")
        form.add_pattern("Secret/*")
        form.remove_pattern("Sources/*")
        assert not form.add_rule("run_command")
        form.enable_rule(0, False)
        form.remove_rule(0)
        form._assistant_groups.value = ["ops"]
        assert (form.extra, form._added_groups) == before and not form.dirty

    def test_an_editable_form_takes_the_same_edits(self, sections, tmp_path):
        form = _section(_app(tmp_path, PERMISSIONS_TEXT), "permissions")
        form.add_person("dee")
        form.set_groups("dee", ["ops"])
        form.add_pattern("Secret/*")
        assert form.add_rule("run_command")
        form.enable_rule(0, False)
        form._assistant_groups.value = ["ops"]
        extra = form.extra
        assert extra["people"]["dee"] == {"groups": ["ops"]}
        assert extra["sensitive_components"] == ["Sources/*", "Secret/*"]
        assert extra["approval_rules"][0]["enabled"] is False
        assert extra["assistant_groups"] == ["ops"] and form.dirty

    def test_the_assistant_groups_ignore_the_browser_when_code_decides(self, sections, tmp_path):
        app = _app(tmp_path, PERMISSIONS_TEXT, agent_authorize=lambda identity: True)
        form = _section(app, "permissions")
        form._assistant_groups.value = ["ops"]
        assert form.extra["assistant_groups"] is None and not form.dirty

    def test_the_assistant_groups_are_edited_when_code_does_not_decide(self, sections, tmp_path):
        form = _section(_app(tmp_path, PERMISSIONS_TEXT), "permissions")
        form._assistant_groups.value = ["ops"]
        assert form.extra["assistant_groups"] == ["ops"] and form.dirty
