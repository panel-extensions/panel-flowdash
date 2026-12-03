"""UI tests that the served page links the favicon given, or the one made from the logo."""

import base64
import getpass
import io
import re

import pytest
from PIL import Image

pytest.importorskip("playwright")

from playwright.sync_api import expect

from panel_flowdash import MemoryDashboardStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.project import PROJECT_FILE

from .util import serve_component

pytestmark = pytest.mark.ui


def _serve(page, **options):
    def factory():
        return FlowDashApp(
            registry={}, store=MemoryDashboardStore(), notifications=False, **options
        )

    serve_component(page, {"/": factory})


def _href(page, rel):
    return page.locator(f"link[rel='{rel}']").first.get_attribute("href")


def test_the_page_links_a_favicon_made_from_the_logo(page, tmp_path):
    logo = tmp_path / "logo.png"
    Image.new("RGB", (80, 40), "red").save(logo)
    _serve(page, page_options={"logo": str(logo)})
    mime, data = _href(page, "icon").split(",", 1)
    assert mime == "data:image/png;base64"
    assert Image.open(io.BytesIO(base64.b64decode(data))).size == (32, 32)
    mime, data = _href(page, "apple-touch-icon").split(",", 1)
    assert Image.open(io.BytesIO(base64.b64decode(data))).size == (180, 180)


def test_the_page_links_the_favicon_given_over_the_logo(page, tmp_path):
    logo = tmp_path / "logo.png"
    Image.new("RGB", (80, 40), "red").save(logo)
    favicon = tmp_path / "favicon.svg"
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect width="1" height="1"/></svg>'
    favicon.write_text(svg)
    _serve(page, page_options={"logo": str(logo), "favicon": str(favicon)})
    mime, data = _href(page, "icon").split(",", 1)
    assert mime == "data:image/svg+xml;base64"
    assert base64.b64decode(data).decode() == svg


def test_admin_theme_generates_the_favicon_from_the_logo(page, tmp_path):
    Image.new("RGB", (80, 40), "red").save(tmp_path / "logo.png")
    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\ntheme:\n  logo: logo.png\n"
    )

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryDashboardStore(),
            notifications=False,
            include_builtin_components=False,
        )

    serve_component(
        page, {"/": factory, "/admin": factory, "/admin/[^/]+": factory}, suffix="/admin/theme"
    )
    tools = page.locator(".flowdash-favicon-tools")
    expect(tools.get_by_text("Made from the logo")).to_be_visible()
    tools.get_by_role("button", name="Generate from logo").click()
    expect(tools.get_by_text("The favicon above.")).to_be_visible()
    expect(tools.get_by_role("img", name="Favicon")).to_be_visible()
    assert (tmp_path / "favicon.png").exists()


def test_saving_the_theme_updates_the_open_tabs_favicon(page, tmp_path):
    Image.new("RGB", (32, 32), "red").save(tmp_path / "upload.png")
    (tmp_path / PROJECT_FILE).write_text(f"general:\n  admins: [{getpass.getuser()}]\n")

    def factory():
        return FlowDashApp(
            registry={},
            project_dir=tmp_path,
            store=MemoryDashboardStore(),
            notifications=False,
            include_builtin_components=False,
        )

    serve_component(
        page, {"/": factory, "/admin": factory, "/admin/[^/]+": factory}, suffix="/admin/theme"
    )
    before = _href(page, "icon")
    assert not before.startswith("data:")
    tools = page.locator(".flowdash-favicon-tools")
    tools.locator("input[type='file']").set_input_files(str(tmp_path / "upload.png"))
    expect(tools.get_by_text("The favicon above.")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    expect(page.locator("link[rel='icon']").first).to_have_attribute(
        "href", re.compile("^data:image/png;base64,")
    )
    expect(page.locator("link[rel='apple-touch-icon']").first).to_have_attribute(
        "href", re.compile("^data:image/png;base64,")
    )
