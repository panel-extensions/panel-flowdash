"""Every admin section checks authority the same way: fail closed, and show problems as text."""

from __future__ import annotations

import datetime as dt
import getpass

import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import MemoryAssetStore
from panel_flowdash.admin import ADMIN_ROUTE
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
from panel_flowdash.project import PROJECT_FILE, Problem, Project, load_project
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


def _app(tmp_path, admins=(ME,)):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{', '.join(admins)}]\n")
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        auth_config=AuthConfig(),
        source_registry=FakeRegistry(),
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
    section.editable = True

    (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [someone-else]\n")
    assert not section.allowed()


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
