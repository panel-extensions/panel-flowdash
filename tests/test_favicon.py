"""The page's favicon: given in code or the project file, else generated from the logo."""

import base64
import getpass
import io
import os

import pytest
from PIL import Image

from panel_flowdash import project as project_module
from panel_flowdash.admin import ADMIN_ROUTE
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import AuthConfig
from panel_flowdash.favicon import (
    APPLE_TOUCH_SIZE,
    FAVICON_SIZE,
    MAX_ICON_BYTES,
    generated_icons,
    logo_source,
    page_icons,
    square_png,
    write_favicon,
)
from panel_flowdash.project import PROJECT_FILE, load_project

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20" viewBox="0 0 40 20">'
    '<rect width="40" height="20" fill="#0072B5"/></svg>'
)
ADMINS = AuthConfig(
    user_groups={getpass.getuser(): frozenset({"admins"})}, admin_groups=frozenset({"admins"})
)


@pytest.fixture
def sections(monkeypatch):
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    return project_module._SECTIONS


def _png(path, size=(64, 32), color="red"):
    Image.new("RGB", size, color).save(path)
    return path


def _decode(uri):
    mime, data = uri.split(",", 1)
    return mime, base64.b64decode(data)


def _image(data):
    return Image.open(io.BytesIO(data))


def _app(tmp_path, **params):
    params.setdefault("auth_config", ADMINS)
    return FlowDashApp(registry={}, project_dir=tmp_path, store=MemoryAssetStore(), **params)


def _theme(app):
    return app._admin_view(f"{ADMIN_ROUTE}/theme").view("theme")


def _find_tools(form):
    return form._below_views["favicon"]


class TestGenerator:
    def test_a_raster_logo_gives_a_square_32_px_favicon_and_a_180_px_touch_icon(self, tmp_path):
        icons = generated_icons(str(_png(tmp_path / "logo.png")))
        mime, data = _decode(icons.favicon)
        assert mime == "data:image/png;base64"
        assert _image(data).size == (FAVICON_SIZE, FAVICON_SIZE)
        mime, data = _decode(icons.apple_touch_icon)
        assert mime == "data:image/png;base64"
        touch = _image(data)
        assert touch.size == (APPLE_TOUCH_SIZE, APPLE_TOUCH_SIZE)
        # Opaque, padded on white: the corner is white, the centre the logo's colour.
        assert touch.convert("RGB").getpixel((0, 0)) == (255, 255, 255)
        assert touch.convert("RGB").getpixel((90, 90)) == (255, 0, 0)

    def test_a_wide_logo_is_padded_to_a_square_not_stretched(self):
        buffer = io.BytesIO()
        Image.new("RGB", (100, 20), "blue").save(buffer, format="PNG")
        icon = _image(square_png(buffer.getvalue(), 32)).convert("RGBA")
        assert icon.size == (32, 32)
        assert icon.getpixel((16, 0))[3] == 0
        assert icon.getpixel((16, 16))[:3] == (0, 0, 255)

    def test_an_svg_logo_is_the_favicon_as_it_is(self, tmp_path):
        (tmp_path / "logo.svg").write_text(SVG)
        icons = generated_icons(str(tmp_path / "logo.svg"))
        mime, data = _decode(icons.favicon)
        assert mime == "data:image/svg+xml;base64"
        assert data.decode() == SVG

    def test_an_svg_logo_gives_a_png_touch_icon(self, tmp_path):
        pytest.importorskip("vl_convert")
        (tmp_path / "logo.svg").write_text(SVG)
        mime, data = _decode(generated_icons(str(tmp_path / "logo.svg")).apple_touch_icon)
        assert mime == "data:image/png;base64"
        assert _image(data).size == (APPLE_TOUCH_SIZE, APPLE_TOUCH_SIZE)

    def test_a_logo_url_is_linked_as_it_is(self):
        icons = generated_icons("https://x.org/logo.svg")
        assert icons.favicon == "https://x.org/logo.svg"
        assert icons.apple_touch_icon is None

    def test_a_missing_or_unreadable_logo_gives_nothing(self, tmp_path):
        (tmp_path / "broken.png").write_bytes(b"not an image")
        assert generated_icons(str(tmp_path / "missing.png")).favicon is None
        assert generated_icons(str(tmp_path / "broken.png")).favicon is None

    def test_a_changed_logo_file_is_generated_again(self, tmp_path):
        path = _png(tmp_path / "logo.png", color="red")
        first = generated_icons(str(path)).favicon
        _png(path, color="green")
        os.utime(path, (1, 1))
        assert generated_icons(str(path)).favicon != first

    @pytest.mark.parametrize(
        ("logo", "expected"),
        [
            ({"dark": "d.png", "light": "l.png"}, "l.png"),
            ({"sm": "s.png", "md": "m.png"}, "m.png"),
            ("logo.png", "logo.png"),
            (None, None),
        ],
    )
    def test_the_logo_a_favicon_is_made_from(self, logo, expected):
        assert logo_source(logo) == expected

    def test_write_favicon_names_the_file_by_kind(self, tmp_path):
        (tmp_path / "logo.svg").write_text(SVG)
        assert write_favicon(str(tmp_path / "logo.svg"), tmp_path) == ("favicon.svg", False)
        assert write_favicon(str(_png(tmp_path / "logo.png")), tmp_path) == ("favicon.png", False)
        assert _image((tmp_path / "favicon.png").read_bytes()).size == (32, 32)
        assert write_favicon(str(tmp_path / "missing.png"), tmp_path) is None

    def test_write_favicon_says_when_it_replaced_another_file(self, tmp_path):
        logo = str(_png(tmp_path / "logo.png"))
        assert write_favicon(logo, tmp_path) == ("favicon.png", False)
        assert write_favicon(logo, tmp_path) == ("favicon.png", False)
        _png(tmp_path / "logo.png", color="blue")
        assert write_favicon(logo, tmp_path) == ("favicon.png", True)


class TestPrecedence:
    def test_a_given_favicon_wins_over_the_logo(self, tmp_path):
        icons = page_icons("https://x.org/given.ico", None, str(_png(tmp_path / "logo.png")))
        assert icons.favicon == "https://x.org/given.ico"
        # The touch icon is still made from the logo, which is larger than a favicon.
        assert icons.apple_touch_icon.startswith("data:image/png")

    def test_a_given_favicon_file_is_inlined(self, tmp_path):
        favicon = _png(tmp_path / "f.png", (16, 16), "blue")
        mime, data = _decode(page_icons(str(favicon), None, None).favicon)
        assert mime == "data:image/png;base64"
        assert data == favicon.read_bytes()

    @pytest.mark.parametrize("name", ["missing.png", "notes.txt", "fake.png"])
    def test_a_given_favicon_that_is_not_an_image_falls_back_to_the_logo(self, tmp_path, name):
        (tmp_path / "notes.txt").write_text("hello")
        (tmp_path / "fake.png").write_text("hello")
        logo = str(_png(tmp_path / "logo.png"))
        icons = page_icons(str(tmp_path / name), str(tmp_path / name), logo)
        assert icons == generated_icons(logo)
        assert page_icons(str(tmp_path / name), None, None) == page_icons()

    def test_without_one_it_is_generated_from_the_logo(self, tmp_path):
        icons = page_icons(None, None, str(_png(tmp_path / "logo.png")))
        assert icons.favicon.startswith("data:image/png")

    def test_without_favicon_or_logo_there_is_none(self):
        assert page_icons(None, None, None) == page_icons()
        assert page_icons().favicon is None

    def test_a_given_touch_icon_wins(self, tmp_path):
        icons = page_icons(None, "https://x.org/t.png", str(_png(tmp_path / "logo.png")))
        assert icons.apple_touch_icon == "https://x.org/t.png"

    def test_without_a_logo_the_touch_icon_comes_from_the_favicon(self, tmp_path):
        icons = page_icons(str(_png(tmp_path / "f.png", (64, 64))), None, None)
        assert icons.apple_touch_icon.startswith("data:image/png")


class TestApp:
    def test_page_options_favicon_is_the_pages(self, tmp_path):
        app = _app(tmp_path, page_options={"favicon": "https://x.org/f.ico"})
        assert app._page.favicon == "https://x.org/f.ico"

    def test_page_options_apple_touch_icon_goes_to_the_page(self, tmp_path):
        app = _app(tmp_path, page_options={"apple_touch_icon": "https://x.org/t.png"})
        assert app._page.apple_touch_icon == "https://x.org/t.png"

    def test_a_logo_in_code_gives_a_generated_favicon(self, tmp_path):
        logo = str(_png(tmp_path / "logo.png"))
        app = _app(tmp_path, page_options={"logo": logo})
        assert app._page.favicon.startswith("data:image/png")
        assert app._page.apple_touch_icon.startswith("data:image/png")

    def test_the_project_files_favicon_wins_over_its_logo(self, tmp_path, sections):
        _png(tmp_path / "logo.png")
        _png(tmp_path / "fav.png", (16, 16), "blue")
        (tmp_path / PROJECT_FILE).write_text("theme:\n  logo: logo.png\n  favicon: fav.png\n")
        _, data = _decode(_app(tmp_path)._page.favicon)
        assert data == (tmp_path / "fav.png").read_bytes()

    def test_a_project_file_favicon_that_is_not_an_image_falls_back_to_the_logo(
        self, tmp_path, sections
    ):
        _png(tmp_path / "logo.png")
        (tmp_path / PROJECT_FILE).write_text(
            "theme:\n  logo: logo.png\n  favicon: flowdash.yaml\n"
        )
        # The loader refuses the file's settings, and pages, admin included, still render.
        app = _app(tmp_path)
        assert app._page.favicon is None
        assert _theme(app) is not None

    def test_a_missing_project_file_favicon_falls_back_to_the_logo(self, tmp_path, sections):
        logo = _png(tmp_path / "logo.png")
        (tmp_path / PROJECT_FILE).write_text("theme:\n  logo: logo.png\n  favicon: gone.png\n")
        assert _app(tmp_path)._page.favicon == generated_icons(str(logo.resolve())).favicon

    def test_the_project_files_logo_gives_the_favicon(self, tmp_path, sections):
        _png(tmp_path / "logo.png")
        (tmp_path / PROJECT_FILE).write_text("theme:\n  logo: logo.png\n")
        assert _app(tmp_path)._page.favicon.startswith("data:image/png")

    def test_a_favicon_in_code_wins_over_the_project_file(self, tmp_path, sections):
        _png(tmp_path / "fav.png")
        (tmp_path / PROJECT_FILE).write_text("theme:\n  favicon: fav.png\n")
        app = _app(tmp_path, page_options={"favicon": "https://x.org/f.ico"})
        assert app._page.favicon == "https://x.org/f.ico"
        assert _theme(app).locks["favicon"] == "page_options set in code"

    def test_a_favicon_outside_the_project_directory_is_not_used(self, tmp_path, sections):
        (tmp_path / PROJECT_FILE).write_text("theme:\n  favicon: ../../etc/passwd\n")
        assert _app(tmp_path)._page.favicon is None

    def test_saving_the_theme_updates_the_open_pages_icons(self, tmp_path, sections):
        _png(tmp_path / "fav.png")
        app = _app(tmp_path)
        assert app._page.favicon is None
        assert app._page.apple_touch_icon is None
        form = _theme(app)
        form._widgets["favicon"].value = "fav.png"
        assert app._admin_view(f"{ADMIN_ROUTE}/theme").save("theme")
        assert load_project(tmp_path / PROJECT_FILE).get("theme") == {"favicon": "fav.png"}
        _, data = _decode(app._page.favicon)
        assert data == (tmp_path / "fav.png").read_bytes()
        assert app._page.apple_touch_icon.startswith("data:image/png")
        assert _app(tmp_path)._page.favicon == app._page.favicon


class TestAdmin:
    def test_a_favicon_outside_the_project_directory_is_refused(self, tmp_path, sections):
        page = _app(tmp_path)._admin_view(f"{ADMIN_ROUTE}/theme")
        form = page.view("theme")
        form._widgets["favicon"].value = "../outside.png"
        assert not page.save("theme")
        assert "inside the project directory" in form._texts["favicon"].object

    @pytest.mark.parametrize("name", ["notes.txt", "flowdash.yaml"])
    def test_a_favicon_that_is_not_an_image_is_refused(self, tmp_path, sections, name):
        (tmp_path / "notes.txt").write_text("hello")
        (tmp_path / "flowdash.yaml").write_text("theme: {}\n")
        page = _app(tmp_path)._admin_view(f"{ADMIN_ROUTE}/theme")
        form = page.view("theme")
        form._widgets["favicon"].value = name
        assert not page.save("theme")
        assert name in form._texts["favicon"].object

    def test_generating_again_from_a_changed_logo_says_it_replaced_the_file(
        self, tmp_path, sections
    ):
        _png(tmp_path / "logo.png")
        form = _theme(_app(tmp_path))
        form._widgets["logo"].value = "logo.png"
        tools = _find_tools(form)
        tools._on_generate()
        assert not tools._message.visible
        _png(tmp_path / "logo.png", color="blue")
        tools._on_generate()
        assert tools._message.object == "Replaced favicon.png."

    def test_generate_from_logo_writes_the_favicon_and_fills_the_field(self, tmp_path, sections):
        _png(tmp_path / "logo.png")
        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        assert tools._generate.disabled
        form._widgets["logo"].value = "logo.png"
        assert not tools._generate.disabled
        assert "Made from the logo" in tools._preview.object
        tools._on_generate()
        assert form._widgets["favicon"].value == "favicon.png"
        assert _image((tmp_path / "favicon.png").read_bytes()).size == (32, 32)
        assert "The favicon above" in tools._preview.object
        assert "<img" in tools._preview.object

    def test_generate_from_an_svg_logo_writes_an_svg_favicon(self, tmp_path, sections):
        (tmp_path / "logo.svg").write_text(SVG)
        form = _theme(_app(tmp_path))
        form._widgets["logo"].value = "logo.svg"
        _find_tools(form)._on_generate()
        assert form._widgets["favicon"].value == "favicon.svg"
        assert (tmp_path / "favicon.svg").read_text() == SVG

    def test_an_uploaded_favicon_is_written_and_named_in_the_field(self, tmp_path, sections):
        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), "blue").save(buffer, format="PNG")
        tools._upload.filename = "mine.png"
        tools._upload.value = buffer.getvalue()
        assert form._widgets["favicon"].value == "favicon.png"
        assert (tmp_path / "favicon.png").read_bytes() == buffer.getvalue()

    def test_an_upload_that_is_not_an_image_is_refused(self, tmp_path, sections):
        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        tools._upload.filename = "<notes>.png"
        tools._upload.value = b"hello"
        assert form._widgets["favicon"].value == ""
        assert tools._message.visible
        assert not (tmp_path / "favicon.png").exists()
        assert "&lt;notes&gt;" in tools._message.object

    def test_an_upload_larger_than_the_limit_is_refused(self, tmp_path, sections, monkeypatch):
        from panel_flowdash.admin import sections as admin_sections

        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        assert tools._upload.max_file_size == MAX_ICON_BYTES
        monkeypatch.setattr(admin_sections, "MAX_ICON_BYTES", 10)
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), "blue").save(buffer, format="PNG")
        tools._upload.filename = "mine.png"
        tools._upload.value = buffer.getvalue()
        assert form._widgets["favicon"].value == ""
        assert "larger than" in tools._message.object
        assert not (tmp_path / "favicon.png").exists()

    def test_an_oversize_base64_upload_is_refused_before_it_is_decoded(
        self, tmp_path, sections, monkeypatch
    ):
        from panel_flowdash.admin import sections as admin_sections

        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        monkeypatch.setattr(admin_sections, "MAX_ICON_BYTES", 30)
        monkeypatch.setattr(admin_sections.base64, "b64decode", lambda *a: pytest.fail("decoded"))
        tools._upload.filename = "mine.png"
        tools._upload.value = "data:image/png;base64," + "A" * 44
        assert "larger than" in tools._message.object
        assert not (tmp_path / "favicon.png").exists()

    @pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges")
    def test_an_upload_is_not_written_through_a_symbolic_link(self, tmp_path, sections):
        outside = tmp_path.parent / f"{tmp_path.name}-outside.png"
        outside.write_bytes(b"keep")
        (tmp_path / "favicon.png").symlink_to(outside)
        form = _theme(_app(tmp_path))
        tools = _find_tools(form)
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16), "blue").save(buffer, format="PNG")
        tools._upload.filename = "mine.png"
        tools._upload.value = buffer.getvalue()
        assert "symbolic link" in tools._message.object
        assert outside.read_bytes() == b"keep"

    def test_a_favicon_set_in_code_locks_the_actions(self, tmp_path, sections):
        _png(tmp_path / "logo.png")
        app = _app(tmp_path, page_options={"favicon": "https://x.org/f.ico"})
        form = _theme(app)
        form._widgets["logo"].value = "logo.png"
        tools = _find_tools(form)
        assert tools._upload.disabled and tools._generate.disabled
        tools._on_generate()
        tools._upload.filename = "mine.svg"
        tools._upload.value = SVG.encode()
        assert not list(tmp_path.glob("favicon.*"))

    def test_the_wizards_branding_step_has_the_favicon(self, tmp_path, sections):
        from panel_flowdash.admin.wizard import theme_step

        project = project_module.Project(str(tmp_path / PROJECT_FILE), {})
        form = theme_step(project).forms[0]
        assert "favicon" in form._widgets
        # Nothing is written before Finish, so the step has no upload or generate actions.
        assert "favicon" not in form._below_views
