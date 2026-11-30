"""Tests that the app shell follows the browser's colour scheme until the user picks one."""

import panel_material_ui as pmui
import pytest

from panel_flowdash import project as project_module
from panel_flowdash.admin.sections import project_overrides
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig
from panel_flowdash.dashboard_store import MemoryDashboardStore
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.ui.color_scheme import ColorSchemeFollower


def _app(tmp_path, **params):
    return FlowDashApp(
        registry={},
        project_dir=tmp_path,
        store=MemoryDashboardStore(),
        auth_config=AuthConfig(),
        **params,
    )


class TestFollower:
    def test_follows_the_system_scheme(self):
        page = pmui.Page()
        follower = ColorSchemeFollower(page=page)
        follower.system_dark = True
        assert page.dark_theme is True
        follower.system_dark = False
        assert page.dark_theme is False
        assert follower.choice is None

    def test_a_toggle_is_kept_over_later_system_changes(self):
        page = pmui.Page()
        follower = ColorSchemeFollower(page=page)
        follower.system_dark = True
        page.dark_theme = False
        assert follower.choice == "light"
        follower.system_dark = False
        follower.system_dark = True
        assert page.dark_theme is False

    def test_a_stored_choice_wins_over_the_system(self):
        page = pmui.Page()
        follower = ColorSchemeFollower(page=page)
        follower.param.update(choice="dark", system_dark=False)
        assert page.dark_theme is True

    def test_following_again_applies_the_system_scheme(self):
        page = pmui.Page()
        follower = ColorSchemeFollower(page=page, following=False)
        follower.system_dark = True
        assert page.dark_theme is False
        follower.following = True
        assert page.dark_theme is True

    def test_without_a_page_it_does_nothing(self):
        follower = ColorSchemeFollower()
        follower.system_dark = True
        assert not follower.following


class TestApp:
    def test_follows_the_system_by_default(self, tmp_path):
        app = _app(tmp_path)
        assert app._color_scheme.following
        app._color_scheme.system_dark = True
        assert app._page.dark_theme is True

    def test_a_scheme_set_in_code_is_kept(self, tmp_path):
        app = _app(tmp_path, page_options={"dark_theme": False})
        assert not app._color_scheme.following
        app._color_scheme.system_dark = True
        assert app._page.dark_theme is False

    @pytest.mark.parametrize(("scheme", "following"), [("dark", False), ("system", True)])
    def test_the_project_file_scheme(self, tmp_path, scheme, following):
        (tmp_path / PROJECT_FILE).write_text(f"theme:\n  color_scheme: {scheme}\n")
        app = _app(tmp_path)
        assert app._color_scheme.following is following
        assert app._page.dark_theme is (scheme == "dark")

    def test_system_sets_no_page_option(self, tmp_path):
        project = project_module.Project(str(tmp_path / PROJECT_FILE))
        project._values["theme"] = {"color_scheme": "system"}
        assert project_overrides(project, lambda target: False) == {}

    def test_switching_the_project_back_to_system_follows_again(self, tmp_path):
        project_file = tmp_path / PROJECT_FILE
        project_file.write_text("theme:\n  color_scheme: light\n")
        app = _app(tmp_path)
        app._color_scheme.system_dark = True
        assert not app._color_scheme.following
        assert app._page.dark_theme is False
        app._settings_project()._values["theme"] = {"color_scheme": "system"}
        app._apply_theme()
        assert app._color_scheme.following
        assert app._page.dark_theme is True
