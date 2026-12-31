"""Tests for the admin view: who gets it, its sections and how they reach the project file."""

import argparse
import concurrent.futures
import getpass
import importlib.metadata
import sys
import threading
import types
from types import SimpleNamespace

import panel as pn
import pytest
from panel.command.serve import Serve as PanelServe

from panel_flowdash import project as project_module
from panel_flowdash._deprecated import reset_warnings
from panel_flowdash.admin import (
    ADMIN_ROUTE,
    AdminPage,
    SettingsForm,
    access,
    is_admin,
)
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig, Identity
from panel_flowdash.command.serve import Serve
from panel_flowdash.project import PROJECT_FILE, ProjectSection, load_project
from panel_flowdash.ui.states import EmptyState
from tests._helpers.admin import admin_app as _app


def _admin(app, section=None) -> AdminPage:
    return app._admin_view(f"{ADMIN_ROUTE}/{section}" if section else ADMIN_ROUTE)


@pytest.fixture
def token(monkeypatch):
    """Give the test a fresh admin token, as a server start does."""
    monkeypatch.delenv(access.TOKEN_ENV, raising=False)
    access.reset_admin_token()
    yield access.admin_token()
    access.reset_admin_token()


class TestWhoIsAdmin:
    def test_members_of_an_admin_group_are_admins(self):
        identity = Identity(user="ana", oauth_user="ana", groups=frozenset({"admins"}))
        assert is_admin(identity, {"admins"})

    def test_without_the_token_nobody_else_is(self):
        identity = Identity(user="philipp", system_user="philipp")
        assert not is_admin(identity, ())
        assert is_admin(identity, (), token=True)

    def test_a_missing_or_wrong_token_is_refused(self, tmp_path, sections, token):
        app = _app(tmp_path, auth_config=AuthConfig())
        for wrong in ("", token[:-1], token + "x", "x" * len(token)):
            app._token_exchange.token = wrong
            assert not app._is_admin
        assert isinstance(_admin(app), EmptyState)
        assert not (tmp_path / PROJECT_FILE).exists()

    def test_the_token_makes_the_local_user_an_admin_on_every_start(
        self, tmp_path, sections, token
    ):
        app = _app(tmp_path, auth_config=AuthConfig())
        assert "admin" not in [item["key"] for item in app._shell.rail_items()]
        app._token_exchange.token = token
        assert app._is_admin
        assert [item["key"] for item in app._shell.rail_items()][-2:] == ["admin", "help"]
        assert isinstance(_admin(app), AdminPage)
        user = getpass.getuser()
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "admins": [f"local:{user}"]
        }

        # A restart makes a new token, and the recorded user needs none.
        access.reset_admin_token()
        assert access.admin_token() != token
        assert _app(tmp_path, auth_config=AuthConfig())._is_admin

    def test_a_signed_in_user_who_claims_it_is_recorded_and_others_are_not_admin(
        self, tmp_path, sections, token, monkeypatch
    ):
        def signed_in(name):
            identity = Identity(user=name, oauth_user=name)
            monkeypatch.setattr("panel_flowdash.app.resolve_identity", lambda config: identity)

        signed_in("alice")
        app = _app(tmp_path, auth_config=AuthConfig())
        app._token_exchange.token = token
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {"admins": ["auth:alice"]}

        access.reset_admin_token()
        assert _app(tmp_path, auth_config=AuthConfig())._is_admin
        signed_in("bob")
        assert not _app(tmp_path, auth_config=AuthConfig())._is_admin

    def test_a_claim_once_the_project_has_an_admin_is_refused(self, tmp_path, sections, token):
        path = tmp_path / PROJECT_FILE
        path.write_text("general:\n  admins: [ana]\n")
        app = _app(tmp_path, auth_config=AuthConfig())
        app._token_exchange.token = token
        assert not app._is_admin
        assert load_project(path).get("general") == {"admins": ["ana"]}

    def test_a_claim_with_admin_groups_set_in_code_is_refused(self, tmp_path, sections, token):
        app = _app(tmp_path, auth_config=AuthConfig(admin_groups=frozenset({"admins"})))
        app._token_exchange.token = token
        assert not app._is_admin
        assert not (tmp_path / PROJECT_FILE).exists()

    def test_admin_link_adds_an_admin_and_keeps_the_other_settings(
        self, tmp_path, sections, token
    ):
        (tmp_path / PROJECT_FILE).write_text("general:\n  tile_titles: true\n  admins: [ana]\n")
        access.allow_adding_admins()
        app = _app(tmp_path, auth_config=AuthConfig())
        app._token_exchange.token = token
        assert app._is_admin
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "tile_titles": True,
            "admins": ["ana", f"local:{getpass.getuser()}"],
        }

    def test_the_token_works_once(self, tmp_path, sections, token, monkeypatch):
        first = _app(tmp_path, auth_config=AuthConfig())
        first._token_exchange.token = token
        assert first._is_admin

        # Even when adding admins is allowed, the used token claims nothing more.
        access.allow_adding_admins()
        monkeypatch.setattr(
            "panel_flowdash.app.resolve_identity",
            lambda config: Identity(user="eve", oauth_user="eve"),
        )
        second = _app(tmp_path, auth_config=AuthConfig())
        second._token_exchange.token = token
        assert not second._is_admin
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "admins": [f"local:{getpass.getuser()}"]
        }

    def test_of_two_claims_at_once_one_wins_cleanly(self, tmp_path, sections, token):
        from panel_flowdash.admin.sections import claim_admin

        project = _app(tmp_path)._settings_project()
        barrier = threading.Barrier(8)

        def claim(user):
            barrier.wait()
            return claim_admin(project, user, token)

        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(claim, [f"user{i}" for i in range(8)]))
        assert sorted(outcomes) == ["claimed"] + ["invalid"] * 7
        winner = f"user{outcomes.index('claimed')}"
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {"admins": [winner]}

    def test_admins_add_and_remove_others_in_general(self, tmp_path, sections):
        (tmp_path / PROJECT_FILE).write_text("general:\n  admins: [ana, ben]\n")
        page = _admin(_app(tmp_path))
        form = page.view("general")
        chosen = form._widgets["admins"]
        assert chosen.value == ["ana", "ben"]
        chosen.value = ["ana"]
        add = chosen._flowdash_parts[0]
        add.value = "cleo"
        add.param.trigger("enter_pressed")
        # Without sign-in a name added is a local account.
        assert chosen.value == ["ana", "local:cleo"]
        add.value = "auth:dan"
        add.param.trigger("enter_pressed")
        assert chosen.value == ["ana", "local:cleo", "auth:dan"]
        assert page.save("general")
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "admins": ["ana", "local:cleo", "auth:dan"]
        }

    def test_the_token_can_be_fixed_for_scripted_setups(self, monkeypatch):
        monkeypatch.setenv(access.TOKEN_ENV, "scripted-token")
        access.reset_admin_token()
        try:
            assert access.admin_token() == "scripted-token"
            assert access.check_token("scripted-token")
        finally:
            access.reset_admin_token()

    def test_the_link_carries_the_token_in_its_fragment(self, token):
        # Browsers never send the fragment, so the token is in no request line or access log.
        path = access.admin_path("/app")
        assert path == f"/app/admin#token={token}"
        assert token not in path.split("#")[0]

    def test_the_admin_link_can_be_turned_off(self, tmp_path, sections, token):
        off = _app(tmp_path, auth_config=AuthConfig(), admin_link=False)
        assert not off._is_admin
        assert not hasattr(off, "_token_exchange")

    def test_the_rail_offers_admin_to_admins_only(self, tmp_path, sections):
        admin = _app(tmp_path)
        assert admin._is_admin
        assert [item["key"] for item in admin._shell.rail_items()][-2:] == ["admin", "help"]

        other = _app(tmp_path, auth_config=AuthConfig(admin_groups=frozenset({"admins"})))
        assert not other._is_admin
        assert "admin" not in [item["key"] for item in other._shell.rail_items()]

    def test_without_sign_in_or_token_admin_is_refused(self, tmp_path, sections):
        app = _app(tmp_path, auth_config=AuthConfig())
        assert not app._is_admin
        view = _admin(app)
        assert isinstance(view, EmptyState)
        assert "Admin" in view.title


class TestSections:
    def test_lists_general_users_and_theme_first(self, tmp_path, sections):
        page = _admin(_app(tmp_path))
        assert list(page.sections)[:3] == ["general", "users", "theme"]
        assert page.section == "general"
        assert isinstance(page.view("general"), SettingsForm)

    def test_the_route_selects_the_section(self, tmp_path, sections):
        app = _app(tmp_path)
        assert _admin(app, "theme").section == "theme"
        assert _admin(app, "unknown").section == "general"

    def test_a_section_registered_through_an_entry_point_appears(
        self, tmp_path, sections, monkeypatch
    ):
        def limits_view(project, editable):
            return pn.ui.Typography(f"Limits {editable}")

        module = types.ModuleType("fd_admin_ext")
        module.LIMITS = ProjectSection(
            "limits",
            lambda section: dict(section.value),
            title="Limits",
            icon="speed",
            description="Row limits.",
            settings_view=limits_view,
        )
        module.SOURCES = ProjectSection(
            "sources", dict, title="Sources", settings_view=limits_view, group="Data"
        )
        monkeypatch.setitem(sys.modules, "fd_admin_ext", module)
        group = project_module.ENTRY_POINT_GROUP
        entry_points = [
            importlib.metadata.EntryPoint(name.lower(), f"fd_admin_ext:{name}", group)
            for name in ("LIMITS", "SOURCES")
        ]
        monkeypatch.setattr(
            importlib.metadata,
            "entry_points",
            lambda group=None: entry_points if group == project_module.ENTRY_POINT_GROUP else [],
        )
        monkeypatch.setattr(project_module, "_entry_points_loaded", False)

        page = _admin(_app(tmp_path))
        assert list(page.sections) == [
            "general",
            "users",
            "theme",
            "ai",
            "permissions",
            "mcp",
            "assets",
            "audit",
            "components",
            "transfer",
            "feedback",
            "schedules",
            "sources",
            "limits",
        ]
        assert list(page._menus) == ["App", "Content", "Data", "Extensions"]
        assert [item["label"] for item in page._menus["Data"].items] == ["Sources"]
        assert [item["label"] for item in page._menus["Extensions"].items] == ["Limits"]
        page.show("limits")
        assert page._title.object == "Limits"
        assert page.view("limits").object == "Limits True"
        # A view that is not a SettingsForm saves on its own.
        assert not page._save_button.visible

    def test_a_section_whose_view_fails_shows_why(self, tmp_path, sections):
        def broken(project, editable):
            raise RuntimeError("no database")

        project_module.register_section("broken", dict, title="Broken", settings_view=broken)
        page = _admin(_app(tmp_path))
        view = page.view("broken")
        assert isinstance(view, pn.pane.Alert)
        assert "no database" in view.object


class TestRoundTrip:
    def test_saving_writes_the_section_and_a_new_session_uses_it(self, tmp_path, sections):
        page = _admin(_app(tmp_path))
        general = page.view("general")
        general._widgets["history_limit"].value = 100
        general._widgets["edit_canvas"].value = "split"
        assert general.dirty and page.dirty
        assert page.save("general")
        assert not page.dirty

        theme = page.view("theme")
        theme._widgets["primary_color"].value = "#006D77"
        theme._widgets["border_radius"].value = 8
        assert page.save("theme")

        stored = load_project(tmp_path / PROJECT_FILE)
        assert stored.get("general") == {"edit_canvas": "split", "history_limit": 100}
        assert stored.get("theme") == {"primary_color": "#006D77", "border_radius": 8}

        app = _app(tmp_path)
        assert app._editor.history_limit == 100
        assert (app._editor.mode, app._editor.split) == ("dashboard", True)
        theme_config = app._page.theme_config
        assert theme_config["palette"]["primary"] == {"main": "#006D77"}
        assert theme_config["shape"] == {"borderRadius": 8}
        form = _admin(app).view("general")
        assert form.values["history_limit"] == 100
        assert not form.dirty

    def test_discard_puts_the_saved_values_back(self, tmp_path, sections):
        page = _admin(_app(tmp_path))
        form = page.view("general")
        form._widgets["tile_titles"].value = True
        page.discard()
        assert form._widgets["tile_titles"].value is False
        assert not page.dirty
        assert not (tmp_path / PROJECT_FILE).exists()

    def test_other_sections_and_comments_are_kept(self, tmp_path, sections):
        (tmp_path / PROJECT_FILE).write_text("# My app\nmetrics:\n  capacity: 1\n")
        page = _admin(_app(tmp_path))
        page.view("general")._widgets["tile_cards"].value = False
        assert page.save("general")
        text = (tmp_path / PROJECT_FILE).read_text()
        assert text.startswith("# My app\nmetrics:\n  capacity: 1\n")
        assert "general:\n  tile_cards: false\n" in text

    def test_leaving_with_unsaved_settings_asks_first(self, tmp_path, sections, monkeypatch):
        app = _app(tmp_path)
        page = _admin(app)
        monkeypatch.setattr(pn.state, "_location", SimpleNamespace(pathname="/admin/general"))
        page.view("general")._widgets["tile_titles"].value = True
        assert app._has_unsaved_changes()
        assert app._unsaved_changes() == [("settings", "General settings")]


class TestConcurrentAdmins:
    def test_two_admins_saving_keep_each_others_changes(self, tmp_path, sections):
        first = _admin(_app(tmp_path)).view("general")
        second = _admin(_app(tmp_path)).view("general")
        first._widgets["tile_cards"].value = False
        second._widgets["tile_titles"].value = True
        assert first.save()
        assert second.save()
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "tile_cards": False,
            "tile_titles": True,
        }

    def test_a_change_written_by_another_process_is_kept(self, tmp_path, sections):
        form = _admin(_app(tmp_path)).view("theme")
        (tmp_path / PROJECT_FILE).write_text("theme:\n  border_radius: 8\n")
        form._widgets["primary_color"].value = "#5E35B1"
        assert form.save()
        assert load_project(tmp_path / PROJECT_FILE).get("theme") == {
            "border_radius": 8,
            "primary_color": "#5E35B1",
        }
        assert form.values["border_radius"] == 8

    def test_a_setting_both_change_takes_the_last_save(self, tmp_path, sections):
        first = _admin(_app(tmp_path)).view("general")
        second = _admin(_app(tmp_path)).view("general")
        first._widgets["history_limit"].value = 100
        second._widgets["history_limit"].value = 200
        assert first.save() and second.save()
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {"history_limit": 200}


class TestLogo:
    @pytest.mark.parametrize(
        "logo", ["../outside.svg", "assets/../../outside.svg", "/etc/logo.png", "ftp://x/logo.png"]
    )
    def test_a_logo_outside_the_project_directory_is_refused(self, tmp_path, sections, logo):
        page = _admin(_app(tmp_path))
        form = page.view("theme")
        form._widgets["logo"].value = logo
        assert not page.save("theme")
        assert "inside the project directory" in form._texts["logo"].object
        assert not (tmp_path / PROJECT_FILE).exists()

    def test_a_file_written_by_hand_with_such_a_logo_is_not_used(self, tmp_path, sections):
        from panel_flowdash.admin.sections import project_overrides

        project = project_module.Project(
            str(tmp_path / PROJECT_FILE), {"theme": {"logo": "../../etc/passwd"}}
        )
        project._values["theme"] = {"logo": "../../etc/passwd"}
        assert project_overrides(project, lambda target: False) == {}

    @pytest.mark.parametrize("logo", ["logo.svg", "assets/logo.svg", "https://x.org/logo.svg"])
    def test_a_url_or_a_file_inside_is_used(self, tmp_path, sections, logo):
        page = _admin(_app(tmp_path))
        page.view("theme")._widgets["logo"].value = logo
        assert page.save("theme")
        expected = logo if "://" in logo else str((tmp_path / logo).resolve())
        assert _app(tmp_path)._page.logo == expected


class TestValidation:
    def test_a_rejected_value_is_shown_at_its_field(self, tmp_path, sections):
        page = _admin(_app(tmp_path))
        form = page.view("theme")
        form._widgets["primary_color"].value = "teal"
        assert not page.save("theme")
        widget = form._widgets["primary_color"]
        assert widget.error_state
        assert "hex colour" in form._texts["primary_color"].object
        assert [p.keys for p in form.problems] == [("primary_color",)]
        assert page.dirty
        assert not (tmp_path / PROJECT_FILE).exists()

        widget.value = "#C2185B"
        assert page.save("theme")
        assert not widget.error_state
        assert "problem" not in form._texts["primary_color"].object

    def test_problems_in_one_part_of_a_row_mark_that_part(self, tmp_path, sections):
        page = _admin(_app(tmp_path))
        form = page.view("general")
        form._widgets["history_max_days"].value = -1
        assert not page.save("general")
        assert form._widgets["history_max_days"].error_state
        assert not form._widgets["history_limit"].error_state
        assert "at least 0" in form._texts["history_keep"].object

    def test_a_file_the_loader_rejects_starts_from_the_defaults(self, tmp_path, sections):
        (tmp_path / PROJECT_FILE).write_text("theme:\n  border_radius: round\n")
        app = _app(tmp_path)
        form = _admin(app, "theme").view("theme")
        assert form.values["border_radius"] == 4
        assert "is a number" in form._texts["border_radius"].object

    def test_unknown_settings_are_reported_where_they_are_written(self, tmp_path, sections):
        path = tmp_path / PROJECT_FILE
        path.write_text("general:\n  tiles: true\n")
        with pytest.raises(project_module.ProjectError, match=r":2:3: Unknown setting 'tiles'"):
            load_project(path)

    def test_the_old_edit_workspace_key_still_applies_and_is_saved_as_edit_canvas(
        self, tmp_path, sections
    ):
        reset_warnings()
        (tmp_path / PROJECT_FILE).write_text("general:\n  edit_workspace: split\n")
        with pytest.warns(FutureWarning, match="general.edit_workspace"):
            app = _app(tmp_path)
        assert (app._editor.mode, app._editor.split) == ("dashboard", True)

        page = _admin(app)
        general = page.view("general")
        assert general._widgets["edit_canvas"].value == "split"
        general._widgets["history_limit"].value = 100
        assert page.save("general")
        stored = load_project(tmp_path / PROJECT_FILE)
        assert stored.raw("general") == {"edit_canvas": "split", "history_limit": 100}
        assert "edit_workspace" not in (tmp_path / PROJECT_FILE).read_text()

    def test_edit_canvas_wins_over_the_old_edit_workspace_key(self, tmp_path, sections):
        reset_warnings()
        path = tmp_path / PROJECT_FILE
        path.write_text("general:\n  edit_workspace: split\n  edit_canvas: layout\n")
        with pytest.warns(FutureWarning, match="general.edit_workspace"):
            stored = load_project(path)
        assert stored.get("general") == {"edit_canvas": "layout"}


class TestLocked:
    @pytest.mark.parametrize(
        ("mode", "split", "expected"),
        [
            ("dashboard", True, "split"),
            ("dashboard", False, "layout"),
            ("wiring", True, "dataflow"),
        ],
    )
    def test_locked_edit_canvas(self, tmp_path, sections, mode, split, expected):
        app = _app(tmp_path, editor_options={"mode": mode, "split": split})
        general = _admin(app).view("general")
        assert general._locked_values["edit_canvas"] == expected

    def test_settings_given_in_code_are_read_only_with_their_source(self, tmp_path, sections):
        (tmp_path / PROJECT_FILE).write_text("general:\n  home_dashboard: other\n")
        app = _app(
            tmp_path,
            home_dashboard="fleet",
            editor_options={"popup_trigger": "hover"},
            title="Wind",
            settings_sources={"home_dashboard": "__init__.py", "title": "--title"},
        )
        general = _admin(app).view("general")
        assert general.locks == {
            "home_dashboard": "home_dashboard in __init__.py",
            "live_values": "editor_options set in code",
        }
        assert general._widgets["home_dashboard"].disabled
        assert general.values["live_values"] == "hover"
        assert "home_dashboard in __init__.py" in general._texts["home_dashboard"].object
        assert not general._widgets["tile_cards"].disabled
        theme = _admin(app).view("theme")
        assert theme.locks == {"title": "set with --title"}
        assert theme.values["title"] == "Wind"

        # Code wins over the file, and saving keeps what the file has for a locked setting.
        assert app.home_dashboard == "fleet"
        general._widgets["tile_cards"].value = False
        assert _admin(app).save("general")
        assert load_project(tmp_path / PROJECT_FILE).get("general") == {
            "home_dashboard": "other",
            "tile_cards": False,
        }

    def test_an_extension_locks_settings_through_the_project_context(self, tmp_path, sections):
        project = project_module.Project(
            str(tmp_path / PROJECT_FILE),
            context={"locked_settings": {"theme": {"logo": "--logo"}}},
        )
        app = _app(tmp_path, project=project)
        assert _admin(app).view("theme").locks == {"logo": "--logo"}


def test_serve_names_where_each_option_is_set(
    tmp_path, monkeypatch, sections, caplog, capsys, token
):
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    (project_dir / "__init__.py").write_text(
        "from panel_flowdash.asset_store import MemoryAssetStore\n"
        "store = MemoryAssetStore()\n"
        "title = 'Wind'\n"
    )
    built = {}
    build_routes = FlowDashApp.build_routes

    def record(**kwargs):
        built["routes"] = build_routes(**kwargs)
        return built["routes"]

    monkeypatch.setattr(FlowDashApp, "build_routes", record)
    monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(tmp_path)
    parser = argparse.ArgumentParser()
    serve = Serve(parser)
    serve.invoke(parser.parse_args([str(project_dir), "--home-dashboard", "fleet"]))
    serve.customize_server(SimpleNamespace(address=None, port=5006))
    app = built["routes"]["/"]()
    assert app.settings_sources == {
        "title": "__init__.py",
        "home_dashboard": "--home-dashboard",
        "auth_config": "__init__.py",
    }
    assert app._code_setting_source("title") == "title in __init__.py"
    assert app._code_setting_source("home_dashboard") == "set with --home-dashboard"
    out = capsys.readouterr().out
    assert f"/admin#token={access.admin_token()}" in out
    assert access.admin_token() not in caplog.text
    # Without a project file the admin view writes one in the project directory.
    assert app._settings_project().path == str((project_dir / PROJECT_FILE).resolve())


@pytest.mark.parametrize(
    ("project_file", "argv", "printed"),
    [
        (None, [], True),
        ("general:\n  tile_titles: true\n", [], True),
        ("general:\n  admins: [ana]\n", [], False),
        ("general:\n  admins: [ana]\n", ["--admin-link"], True),
    ],
)
def test_serve_prints_the_admin_link_while_no_one_is_admin(
    tmp_path, monkeypatch, sections, capsys, token, project_file, argv, printed
):
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    (project_dir / "__init__.py").write_text(
        "from panel_flowdash.asset_store import MemoryAssetStore\nstore = MemoryAssetStore()\n"
    )
    if project_file is not None:
        (project_dir / PROJECT_FILE).write_text(project_file)
    monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(tmp_path)
    parser = argparse.ArgumentParser()
    serve = Serve(parser)
    serve.invoke(parser.parse_args([str(project_dir), "--port", "0", *argv]))
    assert f"/admin#token={token}" not in capsys.readouterr().out
    # The link is printed once the server is bound, with the port the OS picked.
    serve.customize_server(SimpleNamespace(address=None, port=5999))
    out = capsys.readouterr().out
    assert (f"http://localhost:5999/admin#token={token}" in out) is printed


@pytest.mark.parametrize(
    ("address", "port", "ssl", "url"),
    [
        (None, 5006, False, "http://localhost:5006/app"),
        ("0.0.0.0", 5006, False, "http://localhost:5006/app"),
        ("::", 5006, False, "http://localhost:5006/app"),
        ("example.org", 443, True, "https://example.org:443/app"),
        ("::1", 5006, False, "http://[::1]:5006/app"),
        ("[::1]", 5006, True, "https://[::1]:5006/app"),
        ("fe80::1", 8080, False, "http://[fe80::1]:8080/app"),
        (None, None, False, "/app"),
    ],
)
def test_server_base_url(address, port, ssl, url):
    from panel_flowdash.command.serve import server_base_url

    assert server_base_url(address, port, ssl=ssl, prefix="/app") == url


def test_serve_prints_the_admin_link_with_the_bound_address(monkeypatch):
    shown = []
    monkeypatch.setattr("panel_flowdash.command.serve.show_admin_link", shown.append)
    serve = Serve(argparse.ArgumentParser())
    serve._admin_link_prefix = "/fd"
    serve._ssl = True
    serve.customize_server(SimpleNamespace(address="::1", port=8443))
    assert shown == ["https://[::1]:8443/fd"]


def test_serve_prints_the_admin_link_with_the_port_a_real_server_bound(monkeypatch):
    from bokeh.server.server import Server

    shown = []
    monkeypatch.setattr("panel_flowdash.command.serve.show_admin_link", shown.append)
    serve = Serve(argparse.ArgumentParser())
    serve._admin_link_prefix = "/fd"
    server = Server({}, port=0, address="127.0.0.1")
    try:
        serve.customize_server(server)
        assert server.port != 0
        assert shown == [f"http://127.0.0.1:{server.port}/fd"]
    finally:
        server.stop()


@pytest.mark.parametrize(("certfile", "ssl"), [("cert.pem", True), (None, False)])
def test_serve_links_with_https_when_given_a_certificate(monkeypatch, certfile, ssl):
    monkeypatch.setattr(
        PanelServe,
        "customize_kwargs",
        lambda self, args, kwargs: {**kwargs, "extra_patterns": []},
    )
    serve = Serve(argparse.ArgumentParser())
    serve.customize_kwargs(argparse.Namespace(), {"ssl_certfile": certfile})
    assert serve._ssl is ssl


def test_serve_does_not_offer_asgi_servers():
    parser = argparse.ArgumentParser()
    Serve(parser)
    with pytest.raises(SystemExit):
        parser.parse_args([".", "--server", "fastapi"])


@pytest.mark.parametrize(
    ("primary", "text"),
    [("#0072B5", "#59a3cf"), ("#90caf9", "#90caf9")],
)
def test_theme_preview_tints_dark_primary_text_like_panel_material_ui(primary, text):
    from panel_flowdash.admin.sections import dark_primary_text

    assert dark_primary_text(primary, ["#121212", "#1a1a1a"]).lower() == text


@pytest.mark.parametrize("nav_variant", ["rail", "left", "right"])
async def test_switching_admin_sections_keeps_the_docked_page_mounted(
    tmp_path, sections, monkeypatch, nav_variant
):
    pytest.importorskip("pydantic_ai")
    (tmp_path / PROJECT_FILE).write_text("theme:\n  title: Wind\n")
    app = _app(tmp_path, agent_models=["test"], nav_variant=nav_variant)
    drawer = app._agent_session.drawer

    async def visit(pathname):
        monkeypatch.setattr(
            type(pn.state), "location", SimpleNamespace(pathname=pathname, search="")
        )
        await app._load_page_layout()

    await visit(f"{ADMIN_ROUTE}/general")
    docked = list(drawer._layout.objects)
    nav_row = list(app._nav_row.objects)

    await visit(f"{ADMIN_ROUTE}/theme")

    assert app._admin_page.section == "theme"
    # A new wrapper around the same page would make the browser mount it anew.
    assert drawer._layout.objects == docked
    assert app._nav_row.objects == nav_row


def test_a_toolbar_centres_its_items_and_keeps_its_own_styles(served_stylesheets):
    from panel_flowdash.admin.kit import heading, toolbar

    row = toolbar(
        pn.pane.HTML("a"), pn.ui.Button(label="b"), styles={"gap": "8px"}, margin=(0, 0, 16, 0)
    )
    assert "/assets/admin-center.css" in row.stylesheets
    assert row.styles == {"align-items": "center", "flex-wrap": "wrap", "gap": "8px"}
    assert row.margin == (0, 0, 16, 0)
    assert row.sizing_mode == "stretch_width"
    assert row.min_width == 0
    # A heading's aside, such as a caption or a button, sits on the heading's line.
    assert "/assets/admin-center.css" in heading("Models", pn.pane.HTML("note")).stylesheets


def test_admin_page_and_toolbars_do_not_inherit_child_min_widths(tmp_path):
    from bokeh.document import Document

    from panel_flowdash.admin.kit import toolbar
    from panel_flowdash.admin.page import AdminPage, admin_sections

    from .fake_sources import FakeRegistry

    # Wrapping toolbars must not sum fixed-width children into a Bokeh min_width floor.
    filters = toolbar(*(pn.ui.Select(options=["a"], width=170) for _ in range(5)))
    assert filters.get_root(Document()).min_width == 0

    # No section's content sets a min-width floor wider than a phone.
    app = _app(tmp_path, source_registry=FakeRegistry())
    admin_page = AdminPage(app, app._settings_project())
    for section in admin_sections():
        admin_page.show(section.name)
        root = admin_page._body.get_root(Document())
        floors = {
            type(model).__name__: model.min_width
            for model in root.references()
            if (getattr(model, "min_width", None) or 0) > 390
        }
        assert floors == {}, section.name


def test_docked_admin_page_keeps_zero_min_width_for_every_section(tmp_path):
    pytest.importorskip("pydantic_ai")
    from bokeh.document import Document

    from panel_flowdash.admin.page import admin_sections

    from .fake_sources import FakeRegistry

    app = _app(tmp_path, agent_models=["test"], source_registry=FakeRegistry())
    admin_page = app._admin_view(f"{ADMIN_ROUTE}/general")
    docked = app._nav_content(admin_page)
    for section in admin_sections():
        admin_page.show(section.name)
        root = pn.panel(docked).get_root(Document())
        assert root.min_width == 0, section.name
