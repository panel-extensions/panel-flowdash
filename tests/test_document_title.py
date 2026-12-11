"""Tests for the browser tab's title: the page shown and the app's name."""

import getpass

import param
import pytest
from bokeh.document import Document

from panel_flowdash import MemoryAssetStore
from panel_flowdash.admin.page import ADMIN_ROUTE
from panel_flowdash.app import FlowDashApp
from panel_flowdash.auth import AuthConfig
from panel_flowdash.document_title import PANEL_DEFAULT_TITLE, tab_title
from panel_flowdash.project import PROJECT_FILE, load_project

ADMINS = AuthConfig(
    user_groups={getpass.getuser(): frozenset({"admins"})}, admin_groups=frozenset({"admins"})
)


def _app(tmp_path, **params):
    return FlowDashApp(registry={}, project_dir=tmp_path, store=MemoryAssetStore(), **params)


def _routes_app(tmp_path, **params):
    return FlowDashApp.build_routes(tmp_path, registry={}, store=MemoryAssetStore(), **params)[
        "/"
    ]()


@pytest.mark.parametrize(
    ("app_name", "page", "expected"),
    [
        ("LUAD Targets", (), "LUAD Targets"),
        ("LUAD Targets", ["Cell atlas"], "Cell atlas · LUAD Targets"),
        ("LUAD Targets", ["Theme", "Admin"], "Theme · Admin · LUAD Targets"),
        ("LUAD Targets", ["", "  "], "LUAD Targets"),
        ("", ["Cell atlas"], "Cell atlas"),
    ],
)
def test_tab_title_names_the_page_before_the_app(app_name, page, expected):
    assert tab_title(app_name, page) == expected


def test_the_tab_title_starts_as_the_app_title(tmp_path):
    app = _app(tmp_path, title="LUAD Targets")
    assert app._page.title == "LUAD Targets"
    assert app._page.site == "LUAD Targets"


def test_a_new_title_retitles_the_tab_and_the_header(tmp_path):
    app = _app(tmp_path)
    app.title = "Tumour Atlas"
    assert app._page.title == "Tumour Atlas"
    assert app._page.site == "Tumour Atlas"


@pytest.mark.parametrize("served_as", [None, PANEL_DEFAULT_TITLE])
def test_a_document_served_without_a_title_is_titled_after_the_app(tmp_path, served_as):
    app = _app(tmp_path)
    doc = app._page.server_doc(Document(), served_as)
    assert doc.title == "FlowDash"


def test_the_servers_title_names_an_app_without_its_own(tmp_path):
    app = _app(tmp_path)
    doc = app._page.server_doc(Document(), "Host App")
    assert doc.title == "Host App"
    assert app.title == "Host App"
    assert app._page.title == "Host App"


def test_a_title_given_in_code_wins_over_the_servers(tmp_path):
    app = _app(tmp_path, title="In Code")
    assert app._page.server_doc(Document(), "Host App").title == "In Code"


def test_the_project_files_title_wins_over_the_servers(tmp_path):
    (tmp_path / PROJECT_FILE).write_text("theme:\n  title: From File\n")
    app = FlowDashApp.build_routes(tmp_path, registry={}, store=MemoryAssetStore())["/"]()
    assert app._page.server_doc(Document(), "Host App").title == "From File"


def test_the_default_title_names_an_app_nothing_else_names(tmp_path):
    app = _app(tmp_path, default_title="Lumen")
    assert app.title == "Lumen"
    assert app._page.title == "Lumen"
    assert app._page.server_doc(Document(), PANEL_DEFAULT_TITLE).title == "Lumen"


@pytest.mark.parametrize(
    ("in_code", "in_file", "served_as", "expected"),
    [
        ({"title": "In Code"}, "From File", "Host App", "In Code"),
        ({}, "From File", "Host App", "From File"),
        ({}, None, "Host App", "Host App"),
        ({}, None, PANEL_DEFAULT_TITLE, "Lumen"),
        ({}, "", None, "Lumen"),
        ({}, "  ", "Host App", "Host App"),
    ],
)
def test_code_then_the_project_file_then_the_server_then_the_default_title_name_the_app(
    tmp_path, in_code, in_file, served_as, expected
):
    if in_file is not None:
        (tmp_path / PROJECT_FILE).write_text(f"theme:\n  title: '{in_file}'\n")
    app = _routes_app(tmp_path, default_title="Lumen", **in_code)
    doc = app._page.server_doc(Document(), served_as)
    assert doc.title == expected
    assert app.title == expected


def test_a_new_default_title_renames_an_app_only_it_names(tmp_path):
    app = _app(tmp_path)
    app.default_title = "Lumen"
    assert app._page.title == "Lumen"
    assert app._page.site == "Lumen"
    named = _app(tmp_path, title="In Code")
    named.default_title = "Lumen"
    assert named.title == "In Code"


@pytest.mark.parametrize(("served_as", "expected"), [(None, "Lumen"), ("Host App", "Host App")])
def test_clearing_the_theme_title_brings_back_the_fallback_in_the_open_session(
    tmp_path, served_as, expected
):
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\ntheme:\n  title: From File\n"
    )
    app = _routes_app(tmp_path, default_title="Lumen", auth_config=ADMINS)
    app._page.server_doc(Document(), served_as)
    assert app.title == "From File"

    admin = app._admin_view(f"{ADMIN_ROUTE}/theme")
    theme = admin.view("theme")
    theme._widgets["title"].value = ""
    assert admin.save("theme")
    assert app.title == expected
    assert app._page.site == expected
    assert app._page.title.endswith(expected)

    theme._widgets["title"].value = "Renamed"
    assert admin.save("theme")
    assert app.title == "Renamed"


def test_the_theme_form_offers_the_apps_fallback_name_without_a_title(tmp_path):
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")
    app = _routes_app(tmp_path, default_title="Lumen", auth_config=ADMINS)
    admin = app._admin_view(f"{ADMIN_ROUTE}/theme")
    theme = admin.view("theme")
    title = theme.widget("title")
    assert (title.value, title.placeholder) == ("", "Lumen")
    assert theme.values["title"] is None
    assert not theme.dirty
    assert "Lumen" in theme._aside._html.object

    title.value = "Lumen"
    assert theme.dirty
    assert admin.save("theme")
    assert load_project(tmp_path / PROJECT_FILE).get("theme") == {"title": "Lumen"}

    title.value = ""
    assert admin.save("theme")
    assert not (load_project(tmp_path / PROJECT_FILE).get("theme") or {}).get("title")
    title = app._admin_view(f"{ADMIN_ROUTE}/theme").view("theme").widget("title")
    assert (title.value, title.placeholder) == ("", "Lumen")


def test_a_title_code_sets_after_construction_is_kept(tmp_path):
    app = _app(tmp_path)
    app.title = "Set Later"
    assert app._page.server_doc(Document(), "Host App").title == "Set Later"
    app.default_title = "Lumen"
    assert app.title == "Set Later"


def test_a_subclass_default_title_names_the_app(tmp_path):
    class Platform(FlowDashApp):
        title = param.String(default="Wind Platform")

    app = Platform(registry={}, project_dir=tmp_path, store=MemoryAssetStore())
    assert app.title == "Wind Platform"
    assert app._page.server_doc(Document(), None).title == "Wind Platform"
