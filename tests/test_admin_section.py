"""Every admin section checks authority the same way: fail closed, and show problems as text."""

from __future__ import annotations

import datetime as dt
import getpass

import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.admin import ADMIN_ROUTE, admin_sections
from panel_flowdash.admin.ai import AISettings
from panel_flowdash.admin.assets import AssetsAdmin
from panel_flowdash.admin.audit import AuditAdmin
from panel_flowdash.admin.components import ComponentsSettings
from panel_flowdash.admin.feedback import FeedbackAdmin
from panel_flowdash.admin.kit import AdminSection
from panel_flowdash.admin.mcp import MCPSettings
from panel_flowdash.admin.schedules import SchedulesAdmin
from panel_flowdash.admin.sources import SourcesAdmin
from panel_flowdash.admin.transfer import ProjectTransfer
from panel_flowdash.admin.users import UsersAdmin
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import (
    PROJECT_FILE,
    Problem,
    Project,
    ProjectSection,
    load_project,
    register_section,
)
from panel_flowdash.value_text import ago
from tests._helpers.escaping import PAYLOAD
from tests.fake_sources import FakeRegistry
from tests.test_admin_text_escaping import _assert_shown_as_text

ME = getpass.getuser()

SECTIONS = {
    "ai": AISettings,
    "assets": AssetsAdmin,
    "audit": AuditAdmin,
    "components": ComponentsSettings,
    "data_sources": SourcesAdmin,
    "feedback": FeedbackAdmin,
    "mcp": MCPSettings,
    "schedules": SchedulesAdmin,
    "transfer": ProjectTransfer,
    "users": UsersAdmin,
}

pytestmark = pytest.mark.usefixtures("sections")


def _app(tmp_path, admins=(ME,), **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{', '.join(admins)}]\n")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
        source_registry=FakeRegistry(),
        **params,
    )


def _section(app, name):
    return app._admin_view(f"{ADMIN_ROUTE}/{name}").view(name)


@pytest.mark.parametrize("cls", SECTIONS.values(), ids=SECTIONS.keys())
def test_a_section_without_an_app_is_not_allowed(cls):
    section = cls(Project())
    assert isinstance(section, AdminSection)
    assert section.app is None and section.identity is None
    assert not section.allowed()


@pytest.mark.parametrize("name", SECTIONS)
def test_a_section_is_allowed_only_while_the_session_is_an_admin(tmp_path, name):
    app = _app(tmp_path)
    section = _section(app, name)
    assert section.app is app and section.user == app._identity.user
    assert section.allowed()

    section.editable = False
    assert not section.allowed()
    assert section.allowed(write=False)
    section.editable = True

    (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [someone-else]\n")
    assert not section.allowed()
    assert not section.allowed(write=False)


@pytest.mark.parametrize("name", SECTIONS)
def test_an_app_that_cannot_tell_is_not_allowed(tmp_path, name, monkeypatch):
    app = _app(tmp_path)
    section = _section(app, name)

    def broken():
        raise RuntimeError("no session")

    monkeypatch.setattr(app, "still_admin", broken)
    assert not section.allowed()
    monkeypatch.setattr(app, "still_admin", lambda: "yes")
    assert not section.allowed()


@pytest.mark.parametrize("name", SECTIONS)
def test_problems_show_as_text(tmp_path, name):
    section = _section(_app(tmp_path), name)
    section.show_problems([Problem(PAYLOAD)])
    _assert_shown_as_text(section._alert)
    section.show_problems(None)
    assert not section._alert.visible


@pytest.mark.parametrize(
    "name, alert",
    [
        ("ai", "_drawer_alert"),
        ("components", "_drawer_alert"),
        ("mcp", "_drawer_alert"),
        ("assets", "_dialog_alert"),
    ],
)
def test_problems_shown_again_in_a_drawer_stay_text(tmp_path, name, alert):
    section = _section(_app(tmp_path), name)
    section.show_problems([Problem(PAYLOAD)])
    section.show_problems(section._problems, alert=getattr(section, alert))
    _assert_shown_as_text(getattr(section, alert))


def test_ai_settings_without_an_app_write_nothing(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("general: {}\n")
    project = load_project(tmp_path / PROJECT_FILE)
    section = AISettings(project)
    assert not section.write({"default": "openai:gpt-6"})
    assert "ai" not in load_project(tmp_path / PROJECT_FILE).data
    assert section._alert.visible


def test_mcp_settings_without_an_app_write_nothing(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("general: {}\n")
    project = load_project(tmp_path / PROJECT_FILE)
    section = MCPSettings(project)
    assert not section.write({"servers": {"pages": {"url": "https://example.com/mcp"}}})
    assert "mcp" not in load_project(tmp_path / PROJECT_FILE).data


def test_components_without_an_app_are_not_turned_off(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("general: {}\n")
    project = load_project(tmp_path / PROJECT_FILE)
    section = ComponentsSettings(project)
    assert not section.set_enabled("table", False)
    assert "components" not in load_project(tmp_path / PROJECT_FILE).data


async def test_sources_without_an_app_change_nothing():
    section = SourcesAdmin(Project())
    assert not (await section.test()).ok
    assert await section.save() is None
    assert not await section.disconnect("warehouse")
    assert "admin" in section._alert.object


@pytest.mark.parametrize("name", ["audit", "feedback", "schedules", "users"])
def test_an_admin_reads_a_section_that_is_not_editable(tmp_path, name):
    app = _app(tmp_path)
    section = _section(app, name)
    section.editable = False
    section.refresh()
    assert not section._alert.visible


def test_a_read_only_section_still_refuses_changes(tmp_path):
    app = _app(tmp_path)
    schedules, users = _section(app, "schedules"), _section(app, "users")
    schedules.editable = users.editable = False
    assert not schedules.delete("weekly")
    assert "no longer an admin" in schedules._alert.object
    with pytest.raises(PermissionError):
        schedules.save_settings(schedules.settings())
    assert users._write(lambda directory: pytest.fail("changed a read-only directory")) is None
    assert users.open_invite() is None


def test_transfer_without_an_app_does_not_export():
    section = ProjectTransfer(Project())
    assert not section.export()
    assert "Only admins" in section._alert.object


def test_an_admin_still_writes(tmp_path):
    app = _app(tmp_path)
    section = _section(app, "components")
    assert section.set_enabled("table", False)
    assert load_project(tmp_path / PROJECT_FILE).data["components"] == {
        "table": {"enabled": False}
    }


def _lumen_section(applies):
    return register_section(
        ProjectSection(
            "metrics",
            lambda section: section.value,
            title="Metrics",
            group="Data",
            settings_view=lambda project, editable: AISettings(project, editable),
            applies=applies,
        )
    )


def test_a_section_is_listed_only_in_the_apps_it_applies_to(tmp_path):
    _lumen_section(lambda app: app.title == "Lumen")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    lumen, plain = _app(tmp_path / "a", title="Lumen"), _app(tmp_path / "b")
    assert "metrics" in lumen._admin_view(f"{ADMIN_ROUTE}/metrics").sections
    assert "metrics" not in plain._admin_view(f"{ADMIN_ROUTE}/metrics").sections
    with pytest.raises(KeyError):
        plain._admin_view(f"{ADMIN_ROUTE}/metrics").view("metrics")
    assert "metrics" not in [s.name for s in admin_sections()]
    assert "metrics" in [s.name for s in admin_sections(lumen)]


def test_a_section_whose_applies_fails_is_left_out(tmp_path):
    def applies(app):
        raise RuntimeError("broken")

    section = _lumen_section(applies)
    assert not section.applies_to(_app(tmp_path))


def test_a_section_without_applies_is_listed_everywhere(tmp_path):
    section = _lumen_section(None)
    assert section.applies_to(None) and section.applies_to(_app(tmp_path))


NOW = dt.datetime(2026, 6, 15, 12, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("delta", "options", "expected"),
    [
        (dt.timedelta(seconds=30), {}, "just now"),
        (dt.timedelta(seconds=90), {"just_now": "now", "recent": 120}, "now"),
        (dt.timedelta(minutes=5), {}, "5 min ago"),
        (dt.timedelta(minutes=1), {"long": True}, "1 minute ago"),
        (dt.timedelta(hours=3), {}, "3 h ago"),
        (dt.timedelta(hours=3), {"long": True}, "3 hours ago"),
        (dt.timedelta(days=1, hours=1), {}, "yesterday"),
        (dt.timedelta(days=1, hours=1), {"days": None, "yesterday": False}, "1 day ago"),
        (dt.timedelta(days=3), {}, "3 days ago"),
        (dt.timedelta(days=40), {"days": None}, "40 days ago"),
        (dt.timedelta(days=3), {"days": 0, "year": False}, "12 Jun"),
        (dt.timedelta(days=3), {"days": 0, "year": True}, "12 Jun 2026"),
        (dt.timedelta(days=30), {}, "16 May"),
        (dt.timedelta(days=400), {}, "11 May 2025"),
    ],
)
def test_ago(delta, options, expected):
    assert ago(NOW - delta, NOW, **options) == expected


def test_ago_reads_iso_text_and_naive_times_as_utc():
    assert ago("2026-06-15T10:00:00", NOW) == "2 h ago"
    assert ago("not a time", NOW) == "not a time"
