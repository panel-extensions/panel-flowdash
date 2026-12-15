"""Open sessions under sign-in limits: checked before anything the browser sends, retired when access changes."""

from __future__ import annotations

import socket
from functools import partial
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")

import panel as pn
from bokeh.document import Document
from bokeh.models import Div
from panel.io.state import set_curdoc

from panel_flowdash import MemoryAssetStore, users
from panel_flowdash.admin import ADMIN_ROUTE
from panel_flowdash.admin.page import AdminPage
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig
from panel_flowdash.project import PROJECT_FILE

ADMIN = "admin@example.com"
KIM = "kim@example.com"
INVITED = f"users:\n  access: invited\ngeneral:\n  admins: [auth:{ADMIN}]\n"


@pytest.fixture
def sign_in(monkeypatch):
    """Sign in with Google: ``sign_in(email, **claims)`` returns the account's user info."""
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    users._REFUSED.clear()
    state: dict = {}
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: state.get("user")))
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: state.get("info")))

    def signed_in(email, **claims):
        state["user"] = email
        state["info"] = {"email": email, "email_verified": True, **claims}
        return state["info"]

    yield signed_in
    users._REFUSED.clear()


@pytest.fixture
def served(tmp_path, authorize_callback_restored):
    """Write an invited-only project file and install its app's gate; return the gate."""
    (tmp_path / PROJECT_FILE).write_text(INVITED)
    FlowDashApp.build_routes(registry={}, project_dir=tmp_path)
    return users.installed_gate()


def _doc():
    """A Document with the session context Bokeh gives a served session, from another machine."""
    context = SimpleNamespace(address=("203.0.113.9", 50000), address_family=socket.AF_INET)
    request = SimpleNamespace(
        arguments={},
        cookies={},
        headers={},
        connection=SimpleNamespace(context=context),
        protocol="http",
        host="flowdash.example.com",
        path="/",
        uri="/",
    )
    session_context = SimpleNamespace(id="live", request=request, server_context=None)
    doc = Document()
    doc._session_context = lambda: session_context
    return doc


class Session(SimpleNamespace):
    """A served session of the app: its Document, rendered as Panel renders it, and a model the browser changes."""

    def change(self, text):
        """Apply the browser's change of the probe's text, as Bokeh applies a ``PATCH-DOC``."""
        patch = {
            "events": [
                {
                    "kind": "ModelChanged",
                    "model": {"id": self.probe.id},
                    "attr": "text",
                    "new": text,
                }
            ]
        }
        with set_curdoc(self.doc):
            self.doc.apply_json_patch(patch)
        return self.probe.text == text

    def check(self):
        with set_curdoc(self.doc):
            self.app._check_access()


def _open(tmp_path, **params) -> Session:
    doc = _doc()
    with set_curdoc(doc):
        app = FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryAssetStore(),
            notifications=False,
            include_builtin_components=False,
            auth_config=params.pop("auth_config", AuthConfig()),
            **params,
        )
        pn.panel(app).server_doc(doc)
        probe = Div(text="")
        doc.add_root(probe)
    return Session(app=app, doc=doc, probe=probe, location=pn.state._locations.get(doc))


def test_the_guard_wraps_the_handler_panel_installs_when_it_renders(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    handler = session.doc.apply_json_patch
    assert session.app._document_guarded(session.doc)
    # Panel's own wrapper is still the one the guard calls, keeping unsent models unsent.
    assert getattr(handler, "_panel_keeps_unsent", False)
    assert session.change("allowed")


def test_a_revoked_member_applies_nothing_their_browser_sends(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    ran = []
    session.probe.on_change("text", lambda attr, old, new: ran.append("callback"))
    assert session.change("before") and ran == ["callback"]

    assert directory.revoke(KIM, by=ADMIN)
    assert not session.change("after revoke")
    assert ran == ["callback"]
    assert session.app._access_ended
    assert session.location.pathname == users.NO_ACCESS_ROUTE and session.location.reload
    assert session.doc.session_callbacks == []
    assert not any(cb.running for cb in pn.state._periodic.get(session.doc, ()))

    # Ended for good, even once access is given back.
    directory.restore(KIM)
    assert not session.change("restored")


def test_an_idle_session_ends_on_the_periodic_check(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    assert session.doc.session_callbacks
    session.check()
    assert not session.app._access_ended
    directory.revoke(KIM, by=ADMIN)
    session.check()
    assert session.app._access_ended
    assert session.location.pathname == users.NO_ACCESS_ROUTE
    assert session.app._page.main == []


def test_the_periodic_check_puts_back_a_guard_something_replaced(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    # As Panel installs its handler when it renders a document again.
    session.doc.apply_json_patch = partial(Document.apply_json_patch, session.doc)
    session.check()
    assert session.app._document_guarded(session.doc)
    assert session.change("guarded again")


def test_a_group_taken_away_retires_the_session(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.MEMBER, ["sales", "ops"])
    sign_in(KIM)
    session = _open(tmp_path)
    assert session.app._identity.groups == {"sales", "ops"}
    directory.set_groups(KIM, ["sales", "ops", "finance"])
    assert session.change("group added")
    assert session.app._identity.groups == {"sales", "ops", "finance"}
    assert not session.app._access_ended

    directory.set_groups(KIM, ["sales", "finance"])
    assert not session.change("group removed")
    assert session.app._access_ended
    # Still let in: the browser reloads the page it is on for a session with the groups as they are.
    assert session.location.pathname != users.NO_ACCESS_ROUTE
    assert session.location.reload


def test_a_group_the_permissions_take_away_retires_the_session(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM)
    path = tmp_path / PROJECT_FILE
    path.write_text(
        INVITED + "permissions:\n  people:\n    kim@example.com:\n      groups: [sales]\n"
    )
    sign_in(KIM)
    session = _open(tmp_path)
    assert "sales" in session.app._identity.groups
    path.write_text(INVITED)
    assert not session.change("after")
    assert session.app._access_ended and session.location.reload


def test_a_demoted_admin_is_retired_and_admin_is_not_built_again(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.ADMIN)
    sign_in(KIM)
    session = _open(tmp_path)
    app = session.app
    assert app.is_admin
    with set_curdoc(session.doc):
        assert isinstance(app._admin_view(f"{ADMIN_ROUTE}/users"), AdminPage)
    assert "users" in app._admin_page._views

    directory.set_role(KIM, users.MEMBER)
    # Still let in as a member, but nothing built for an admin is shown again.
    with set_curdoc(session.doc):
        view = app._admin_view(f"{ADMIN_ROUTE}/users")
    assert not isinstance(view, AdminPage)
    assert app._admin_page is None and app._access_ended
    assert session.location.reload and session.location.pathname != users.NO_ACCESS_ROUTE
    assert not session.change("after demotion")


def test_a_demoted_admin_is_retired_on_their_next_change(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.ADMIN)
    sign_in(KIM)
    session = _open(tmp_path)
    assert session.change("admin")
    directory.set_role(KIM, users.MEMBER)
    assert not session.change("member")
    assert session.app._access_ended and session.location.reload


def test_the_admin_page_builds_and_shows_no_section_without_authority(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM, users.ADMIN)
    sign_in(KIM)
    app = _open(tmp_path).app
    allowed = {"now": True}
    page = AdminPage(app, app._settings_project(), authorize=lambda: allowed["now"])
    allowed["now"] = False
    page.show("users")
    assert "users" not in page._views and list(page._body) == []
    allowed["now"] = True
    page.show("users")
    assert "users" in page._views


def test_a_project_file_the_gate_cant_read_ends_the_session(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    (tmp_path / PROJECT_FILE).write_text(INVITED + "permissions: {broken: [}\n")
    assert not session.change("unreadable")
    assert session.app._access_ended
    assert session.location.pathname == users.NO_ACCESS_ROUTE


def test_groups_that_cant_be_read_end_the_session_in_place(sign_in, tmp_path):
    path = tmp_path / PROJECT_FILE
    path.write_text("permissions:\n  people:\n    kim@example.com:\n      groups: [sales]\n")
    sign_in(KIM)
    session = _open(tmp_path)
    assert session.app._document_guarded(session.doc)
    path.write_text("permissions:\n  people: 5\n")
    assert not session.change("unreadable")
    assert session.app._access_ended
    # No reload: it would build a session whose access can't be checked either.
    assert not session.location.reload
    assert "can't be checked" in session.app._page.main[0].object


def test_a_session_without_sign_in_is_not_watched(tmp_path, monkeypatch):
    monkeypatch.setattr(pn.config, "oauth_provider", None)
    session = _open(tmp_path)
    assert not session.app._document_guarded(session.doc)
    assert session.change("open")
