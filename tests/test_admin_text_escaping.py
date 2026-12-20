"""Names, addresses and messages from users, sign-in and settings show as text in the admin view."""

from __future__ import annotations

import getpass
import json

import panel as pn
import pytest

pytest.importorskip("sqlalchemy")

from panel_flowdash import MemoryAssetStore, project as project_module, users
from panel_flowdash.admin import ADMIN_ROUTE, kit
from panel_flowdash.admin.wizard import _BrokenStep
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.project import PROJECT_FILE, Project

from .test_text_escaping import _inner_html
from .test_ui_text_sink_escaping import _TEX, PAYLOAD, _shown

ME = getpass.getuser()


def _assert_shown_as_text(viewable, text=PAYLOAD):
    """No pane in *viewable* renders HTML, Markdown or TeX from *text*, and one shows it."""
    panes = pn.panel(viewable).select(
        lambda obj: isinstance(obj, (pn.ui.Markdown, pn.ui.HTML, pn.ui.Alert))
    )
    rendered = [_inner_html(pane) for pane in panes if isinstance(pane.object, str)]
    for markup in rendered:
        assert "<img" not in markup, markup
        assert "<em>" not in markup, markup
        assert not _TEX.search(markup), markup
    shown = [_shown(markup) for markup in rendered]
    assert any(" ".join(text.split()) in s for s in shown), shown


@pytest.fixture(autouse=True)
def sections(monkeypatch):
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)


def _app(tmp_path, text="", **params):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{ME}]\n{text}")
    params.setdefault("auth_config", AuthConfig())
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryAssetStore(),
        notifications=False,
        include_builtin_components=False,
        **params,
    )


def _section(app, name):
    return app._admin_view(f"{ADMIN_ROUTE}/{name}").view(name)


def test_kit_caption_and_heading():
    _assert_shown_as_text(kit.caption(PAYLOAD))
    _assert_shown_as_text(kit.heading(PAYLOAD))


def test_invite_links_dialog_shows_the_address(tmp_path):
    section = _section(_app(tmp_path), "users")
    dialog = section.open_links([users.Invite(id="abc", email=PAYLOAD)])
    _assert_shown_as_text(dialog)


def test_nav_shows_the_signed_in_name_and_admin_groups(tmp_path, monkeypatch):
    identity = Identity(user=PAYLOAD, oauth_user=PAYLOAD, groups=frozenset({PAYLOAD}))
    monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: identity)
    app = _app(tmp_path, auth_config=AuthConfig(admin_groups=frozenset({PAYLOAD})))
    page = app._admin_view(ADMIN_ROUTE)
    _assert_shown_as_text(page._nav, f"Signed in as {PAYLOAD} · {PAYLOAD}")


def test_model_drawer_title_shows_the_label(tmp_path):
    text = f"ai:\n  models:\n    - id: openai:a\n      label: {json.dumps(PAYLOAD)}\n"
    view = _section(_app(tmp_path, text), "ai")
    view.open_model("openai:a")
    _assert_shown_as_text(view._drawer_title)


def test_a_wizard_step_that_failed_shows_its_error_as_text(tmp_path):
    step = _BrokenStep(Project(tmp_path / PROJECT_FILE), PAYLOAD)
    _assert_shown_as_text(pn.ui.Column(step.view()))


def test_permission_editor_problems_and_lockout_reason(tmp_path):
    from panel_flowdash.admin.permission_editor import PermissionEditor
    from panel_flowdash.auth import Permission

    editor = PermissionEditor(
        Permission.from_spec(allow_groups=["eng"]), lockout_check=lambda permission: PAYLOAD
    )
    editor.show_problems([PAYLOAD])
    _assert_shown_as_text(editor._alert)
    _assert_shown_as_text(editor._lockout_warn)


def test_users_admin_error_is_text(tmp_path):
    section = _section(_app(tmp_path), "users")
    section._show_error(PAYLOAD)
    _assert_shown_as_text(section._alert)
