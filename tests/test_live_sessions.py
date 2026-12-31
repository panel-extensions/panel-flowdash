"""Open sessions under sign-in limits: checked before anything the browser sends, retired when access changes."""

from __future__ import annotations

import asyncio
import socket
import sys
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
from panel_flowdash.routing import navigate

ADMIN = "admin@example.com"
KIM = "kim@example.com"
INVITED = f"users:\n  access: invited\ngeneral:\n  admins: [auth:{ADMIN}]\n"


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
            registry=params.pop("registry", {}),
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
    location = pn.state._locations.get(doc)
    # The page loaded at the root, as the frontend reports; routes are relative to it.
    location._loaded_pathname = "/"
    return Session(app=app, doc=doc, probe=probe, location=location)


def test_the_guard_wraps_the_handler_panel_installs_when_it_renders(sign_in, served, tmp_path):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    handler = session.doc.apply_json_patch
    assert session.app._document_guarded(session.doc)
    # Panel's own wrapper is still the one the guard calls, keeping unsent models unsent.
    assert getattr(handler, "_panel_keeps_unsent", False)
    assert session.change("allowed")


def test_each_access_check_opens_the_directory_once(sign_in, served, tmp_path, monkeypatch):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    opened = []
    directory_for = users.directory_for
    monkeypatch.setattr(
        users, "directory_for", lambda *a, **k: opened.append(1) or directory_for(*a, **k)
    )

    assert session.change("first")
    assert session.change("second")
    assert len(opened) == 2


def test_a_directory_made_during_a_check_is_what_the_rest_of_it_reads(served):
    made = served.directory(create=True)
    calls = []

    def directory(create=False):
        calls.append(create)
        return made if create else None

    served._directory = directory
    with served.one_check():
        assert served.directory() is None
        assert served.directory(create=True) is made
        assert served.directory() is made
        assert served.directory(create=True) is made
    assert calls == [False, True]
    assert served.directory() is None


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
    assert session.change("same groups")

    directory.set_groups(KIM, ["sales"])
    assert not session.change("group removed")
    assert session.app._access_ended
    # Still let in: the browser reloads the page it is on for a session with the groups as they are.
    assert session.location.pathname != users.NO_ACCESS_ROUTE
    assert session.location.reload


@pytest.fixture
def pages(tmp_path):
    """A project section with a page some groups are denied and one only some groups get."""
    section = tmp_path / "Reports"
    section.mkdir()
    (section / "__init__.py").write_text("")
    (section / "denied.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Denied', deny_groups=['restricted'])\n"
        "def app():\n    return 'denied page'\n"
    )
    (section / "finance.py").write_text(
        "from panel_flowdash import register\n\n"
        "@register(page=True, title='Finance', allow_groups=['finance'])\n"
        "def app():\n    return 'finance page'\n"
    )
    sys.path.insert(0, str(tmp_path))
    yield
    sys.path.remove(str(tmp_path))
    for name in [m for m in sys.modules if m == "Reports" or m.startswith("Reports.")]:
        del sys.modules[name]


async def _entry(app, key):
    await app._resolve_pending_entries()
    return app._entry_from_key(tuple(key.split("/")))


@pytest.mark.parametrize(
    ("groups", "denied_after", "finance_after"),
    [(["sales", "restricted"], False, False), (["sales", "finance"], True, True)],
    ids=["denies-an-open-page", "grants-a-page"],
)
async def test_a_group_added_reloads_the_session(
    sign_in, served, tmp_path, pages, groups, denied_after, finance_after
):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.MEMBER, ["sales"])
    sign_in(KIM)
    session = _open(tmp_path, registry=None)
    app = session.app
    with set_curdoc(session.doc):
        assert app._can_access_entry(await _entry(app, "Reports/denied"))
        assert not app._can_access_entry(await _entry(app, "Reports/finance"))
        navigate("/Reports/denied")
        await app._load_page_layout()
        assert app._shown_page is not None and app._page.main

        directory.set_groups(KIM, groups)
        # The page on screen and its callbacks were authorized for the old groups.
        assert not session.change("group added")
        assert app._access_ended
        assert session.location.reload and session.location.pathname != users.NO_ACCESS_ROUTE
        assert app._page.main == []

    reopened = _open(tmp_path, registry=None)
    app = reopened.app
    assert app._identity.groups == set(groups)
    with set_curdoc(reopened.doc):
        assert app._can_access_entry(await _entry(app, "Reports/denied")) is denied_after
        assert app._can_access_entry(await _entry(app, "Reports/finance")) is finance_after
        navigate("/Reports/finance")
        await app._load_page_layout()
    shown = " ".join(str(pane.object) for pane in app._page.main[0].select(pn.pane.PaneBase))
    assert ("finance page" in shown) is finance_after


async def test_a_page_still_loading_stays_away_once_the_session_retires(
    sign_in, served, tmp_path, pages
):
    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path, registry=None)
    app = session.app
    started, release = asyncio.Event(), asyncio.Event()

    async def held_page(entry, **kwargs):
        started.set()
        await release.wait()
        return pn.pane.Markdown("loaded after retirement")

    app._instantiate_entry = held_page
    with set_curdoc(session.doc):
        navigate("/Reports/denied")
        loading = asyncio.create_task(app._load_page_layout())
        await asyncio.wait_for(started.wait(), 5)
        directory.revoke(KIM, by=ADMIN)
        session.check()
        assert app._access_ended and app._page.main == []
        release.set()
        await asyncio.wait_for(loading, 5)
    assert app._page.main == []
    assert app._shown_page is None
    assert app._main_task is None


async def test_editing_a_dashboard_after_revocation_loads_nothing(sign_in, served, tmp_path):
    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    app = session.app
    dashboard = app.store.create_asset(app._user_id, "Mine")
    with set_curdoc(session.doc):
        # Revoked after Edit scheduled the load, before it runs.
        directory.revoke(KIM, by=ADMIN)
        await app._load_dashboard_edit(dashboard.asset_id)
    assert app._access_ended and app._current_dashboard is None
    assert app._page.main == []
    assert session.location.pathname == users.NO_ACCESS_ROUTE


async def test_a_demotion_while_admin_loads_keeps_the_retired_page_empty(
    sign_in, served, tmp_path
):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.ADMIN)
    sign_in(KIM)
    session = _open(tmp_path)
    app = session.app
    started, release = asyncio.Event(), asyncio.Event()
    resolve = app._resolve_pending_entries

    async def held_resolve():
        started.set()
        await release.wait()
        await resolve()

    app._resolve_pending_entries = held_resolve
    with set_curdoc(session.doc):
        navigate(f"{ADMIN_ROUTE}/users")
        loading = asyncio.create_task(app._load_page_layout())
        await asyncio.wait_for(started.wait(), 5)
        directory.set_role(KIM, users.MEMBER)
        release.set()
        await asyncio.wait_for(loading, 5)
    assert app._access_ended and session.location.reload
    assert app._page.main == []
    assert app._admin_page is None


SECRET_URL = "postgresql://kim:LATE-SECRET-MARKER@db.example.com/flow"


def _failing_on_cancel(started):
    """A page that waits until cancelled and then fails with an error naming a credential."""

    async def view(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise RuntimeError(SECRET_URL) from None

    return view


async def _retire_while_loading(session, directory, started):
    app = session.app
    loading = asyncio.create_task(app._load_page_layout())
    await asyncio.wait_for(started.wait(), 5)
    directory.revoke(KIM, by=ADMIN)
    session.check()
    assert app._access_ended
    await asyncio.wait_for(loading, 5)
    assert app._page.main == []
    assert app._shown_page is None


async def test_a_registered_page_failing_as_the_session_retires_logs_no_secrets(
    sign_in, served, tmp_path, pages, caplog
):
    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path, registry=None)
    started = asyncio.Event()
    session.app._instantiate_entry = _failing_on_cancel(started)
    caplog.set_level("DEBUG", logger="panel_flowdash")
    with set_curdoc(session.doc):
        navigate("/Reports/denied")
        await _retire_while_loading(session, directory, started)
    assert "failed to load" in caplog.text
    assert "LATE-SECRET-MARKER" not in caplog.text
    assert "Error rendering" not in caplog.text


async def test_a_section_view_failing_as_the_session_retires_logs_no_secrets(
    sign_in, served, tmp_path, caplog
):
    from panel_flowdash import SidebarSection

    directory = served.directory(create=True)
    directory.add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    started = asyncio.Event()
    session.app.add_section(
        SidebarSection(
            id="data", label="Data", icon="star", route="data", view=_failing_on_cancel(started)
        )
    )
    caplog.set_level("DEBUG", logger="panel_flowdash")
    with set_curdoc(session.doc):
        navigate("/data")
        await _retire_while_loading(session, directory, started)
    assert "failed to load" in caplog.text
    assert "LATE-SECRET-MARKER" not in caplog.text
    assert "Error rendering" not in caplog.text


async def test_a_retired_sessions_late_error_logs_no_secrets(sign_in, served, tmp_path, caplog):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path)
    app = session.app

    async def failing_layout():
        # An error raised outside the page's own task, e.g. in resolving the route.
        app._retire_session()
        raise RuntimeError(SECRET_URL)

    app._load_page_layout = failing_layout
    caplog.set_level("DEBUG", logger="panel_flowdash")
    with set_curdoc(session.doc):
        await app._load_navigated_page(app._loading_navigation)
    assert "failed to load" in caplog.text
    assert "LATE-SECRET-MARKER" not in caplog.text


async def test_a_live_sessions_page_error_still_shows(sign_in, served, tmp_path, pages):
    served.directory(create=True).add_member(KIM)
    sign_in(KIM)
    session = _open(tmp_path, registry=None)

    async def failing(*args, **kwargs):
        raise RuntimeError("page broke")

    session.app._instantiate_entry = failing
    with set_curdoc(session.doc):
        navigate("/Reports/denied")
        await session.app._load_page_layout()
    assert not session.app._access_ended
    assert session.app._page.main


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


def test_a_retained_admin_page_builds_and_returns_no_section_after_demotion(
    sign_in, served, tmp_path
):
    directory = served.directory(create=True)
    directory.add_member(KIM, users.ADMIN)
    sign_in(KIM)
    session = _open(tmp_path)
    app = session.app
    with set_curdoc(session.doc):
        page = app._admin_view(f"{ADMIN_ROUTE}/users")
        assert isinstance(page, AdminPage) and "users" in page._views
        unseen = next(name for name in page.sections if name not in page._views)

        directory.set_role(KIM, users.MEMBER)
        assert not app._still_admin()
        for name in ("users", unseen):
            with pytest.raises(PermissionError):
                page.view(name)
        assert unseen not in page._views
        assert app._access_ended
        page.show(unseen)
    assert unseen not in page._views and list(page._body) == []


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
    notice = session.app._page.main[0].object
    assert "can't be checked" in notice
    # The error names the server's files and the parser's diagnostics: only the log keeps it.
    assert str(tmp_path) not in notice and PROJECT_FILE not in notice and "people" not in notice


def test_a_session_without_sign_in_is_not_watched(tmp_path, monkeypatch):
    monkeypatch.setattr(pn.config, "oauth_provider", None)
    session = _open(tmp_path)
    assert not session.app._document_guarded(session.doc)
    assert session.change("open")
