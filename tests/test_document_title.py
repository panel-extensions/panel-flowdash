"""Tests for the browser tab's title: the page shown and the app's name."""

import pytest
from bokeh.document import Document

from panel_flowdash import MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.document_title import PANEL_DEFAULT_TITLE, tab_title
from panel_flowdash.project import PROJECT_FILE


def _app(tmp_path, **params):
    return FlowDashApp(registry={}, project_dir=tmp_path, store=MemoryAssetStore(), **params)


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
    assert app._document_title.title == "LUAD Targets"


def test_a_new_title_retitles_the_tab_and_the_header(tmp_path):
    app = _app(tmp_path)
    app.title = "Tumour Atlas"
    assert app._document_title.title == "Tumour Atlas"
    assert app._page.title == "Tumour Atlas"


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
