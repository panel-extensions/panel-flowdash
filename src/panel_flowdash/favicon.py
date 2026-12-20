"""The page's favicon and Apple touch icon, given or generated from the logo.

A favicon given in code or the project file wins, as long as it is an
image: a local file that isn't one is dropped, as the page could not be
rendered with it. Without one, a logo
stands in: an SVG logo is the favicon as it is, a raster logo is padded to
a square and scaled to 32 px. The Apple touch icon is a 180 px PNG made
from the logo (or else the favicon) on a white square, as iOS shows
transparent pixels black. Generated icons are embedded in the page as
data URIs, so they need no route, CDN or network access, and so are
given local files.
"""

from __future__ import annotations

import base64
import functools
import io
import mimetypes
import os
import tempfile
import typing as t
from dataclasses import dataclass
from pathlib import Path

FAVICON_SIZE = 32
IMAGE_SUFFIXES = (".png", ".svg", ".ico", ".jpg", ".jpeg", ".gif", ".webp")
APPLE_TOUCH_SIZE = 180
#: The largest icon FlowDash writes, as a project archive's files may be.
MAX_ICON_BYTES = 5 * 1024 * 1024
# Space around the logo in the Apple touch icon, as a fraction of its side.
_APPLE_PADDING = 0.1
_SVG_RENDER_WIDTH = 512


@dataclass(frozen=True)
class PageIcons:
    """The favicon and Apple touch icon a page links to; None leaves the template's own."""

    favicon: str | None = None
    apple_touch_icon: str | None = None


def logo_source(logo: t.Any) -> str | None:
    """Return the one image a logo setting names; a light/dark or breakpoint dict gives one."""
    if isinstance(logo, dict):
        for key in ("light", "md", "lg", "sm"):
            if logo.get(key):
                return str(logo[key])
        return next((str(v) for v in logo.values() if v), None)
    return str(logo) if logo else None


def _is_url(source: str) -> bool:
    return "://" in source or source.startswith("data:")


def _is_svg(source: str) -> bool:
    return source.lower().split("?")[0].endswith(".svg")


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _render_svg(svg: bytes) -> bytes | None:
    """Return *svg* rendered to PNG with whichever renderer is installed, else None."""
    try:
        import vl_convert
        from PIL import Image

        text = svg.decode("utf-8")
        png = vl_convert.svg_to_png(text)
        with Image.open(io.BytesIO(png)) as image:
            side = max(image.size)
        if side < _SVG_RENDER_WIDTH:
            png = vl_convert.svg_to_png(text, scale=_SVG_RENDER_WIDTH / side)
        return png
    except Exception:
        pass
    try:
        import cairosvg

        return cairosvg.svg2png(bytestring=svg, output_width=_SVG_RENDER_WIDTH)
    except Exception:
        return None


def square_png(
    image: bytes, size: int, *, background: str | None = None, padding: float = 0
) -> bytes:
    """Return the raster *image* centred on a square of *size* px, as PNG.

    The image keeps its aspect ratio and fills the square less *padding* on
    each side; the rest is *background*, or transparent.
    """
    from PIL import Image

    with Image.open(io.BytesIO(image)) as source:
        img = source.convert("RGBA")
    box = max(1, round(size * (1 - 2 * padding)))
    scale = box / max(img.width, img.height)
    img = img.resize(
        (max(1, round(img.width * scale)), max(1, round(img.height * scale))),
        Image.Resampling.LANCZOS,
    )
    canvas = Image.new("RGBA", (size, size), background or (0, 0, 0, 0))
    canvas.alpha_composite(img, ((size - img.width) // 2, (size - img.height) // 2))
    if background:
        canvas = canvas.convert("RGB")
    out = io.BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def _raster(path: str) -> bytes | None:
    """Return the file at *path* as raster image bytes, rendering an SVG; None if unreadable."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return _render_svg(data) if _is_svg(path) else data


def is_image(content: bytes, suffix: str) -> bool:
    """Whether *content* is an image a browser can show as an icon; *suffix* is its file's."""
    if suffix.lower() == ".svg":
        return b"<svg" in content[:4096]
    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as image:
            image.verify()
    except Exception:
        return False
    return True


def favicon_bytes(source: str) -> tuple[bytes, str] | None:
    """Return the favicon file made from the local image *source* and its MIME type."""
    if _is_svg(source):
        try:
            return Path(source).read_bytes(), "image/svg+xml"
        except OSError:
            return None
    raster = _raster(source)
    if raster is None:
        return None
    try:
        return square_png(raster, FAVICON_SIZE), "image/png"
    except Exception:
        return None


def apple_touch_bytes(source: str) -> bytes | None:
    """Return the Apple touch icon made from the local image *source*, or None."""
    raster = _raster(source)
    if raster is None:
        return None
    try:
        return square_png(raster, APPLE_TOUCH_SIZE, background="#ffffff", padding=_APPLE_PADDING)
    except Exception:
        return None


def _mtime(path: str) -> float | None:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


@functools.lru_cache(maxsize=32)
def _generated(source: str, mtime: float | None) -> PageIcons:
    favicon = favicon_bytes(source)
    apple = apple_touch_bytes(source)
    return PageIcons(
        favicon=_data_uri(*favicon) if favicon else None,
        apple_touch_icon=_data_uri(apple, "image/png") if apple else None,
    )


def generated_icons(source: str | None) -> PageIcons:
    """Return the icons generated from the image *source*: a local path or a URL."""
    if not source:
        return PageIcons()
    if _is_url(source):
        # A remote logo is linked as it is; fetching it would need the network.
        return PageIcons(favicon=source)
    mtime = _mtime(source)
    if mtime is None:
        return PageIcons()
    return _generated(source, mtime)


@functools.lru_cache(maxsize=32)
def _inlined(source: str, mtime: float) -> str | None:
    try:
        data = Path(source).read_bytes()
    except OSError:
        return None
    suffix = Path(source).suffix
    if not is_image(data, suffix):
        return None
    mime = "image/svg+xml" if _is_svg(source) else mimetypes.guess_type(source)[0] or "image/png"
    return _data_uri(data, mime)


def given_icon(source: str | None) -> str | None:
    """Return the icon *source* names as the page links it: a URL as it is, an image file inlined.

    None for a local file that is missing or isn't an image.
    """
    if not source or _is_url(source):
        return source or None
    mtime = _mtime(source)
    return None if mtime is None else _inlined(source, mtime)


def page_icons(
    favicon: t.Any = None, apple_touch_icon: t.Any = None, logo: t.Any = None
) -> PageIcons:
    """Return the icons a page links to, from those given and the logo.

    The favicon is the one given, else one generated from the logo, else
    None; a given local file is inlined, and dropped when it isn't an image. The Apple touch icon is the one given, else one generated from
    the logo, else from the favicon.
    """
    given = str(favicon) if favicon else None
    favicon = given_icon(given)
    apple = given_icon(str(apple_touch_icon) if apple_touch_icon else None)
    from_logo = generated_icons(logo_source(logo))
    if apple is None:
        apple = from_logo.apple_touch_icon
    if apple is None and favicon and given and not _is_url(given):
        apple = generated_icons(given).apple_touch_icon
    return PageIcons(favicon=favicon or from_logo.favicon, apple_touch_icon=apple)


def write_favicon(logo: str, directory: Path) -> tuple[str, bool] | None:
    """Write the favicon made from the local *logo* into *directory*.

    Returns the file's name, ``favicon.svg`` for an SVG logo else a 32 px
    ``favicon.png``, and whether it replaced a different file of that name.
    None when the logo cannot be read.
    """
    made = favicon_bytes(logo)
    if made is None:
        return None
    data, mime = made
    name = "favicon.svg" if mime == "image/svg+xml" else "favicon.png"
    return name, write_icon(directory / name, data)


def write_icon(path: Path, data: bytes) -> bool:
    """Write *data* to *path* unless it already holds it; return whether other content was replaced.

    Raises
    ------
    OSError
        If *data* is larger than ``MAX_ICON_BYTES``, *path* is a symbolic link,
        or the file cannot be written.
    """
    if len(data) > MAX_ICON_BYTES:
        raise OSError(f"the icon is larger than {MAX_ICON_BYTES // 1024**2} MB")
    if path.is_symlink():
        raise OSError(f"{path.name} is a symbolic link")
    try:
        old = path.read_bytes() if path.stat().st_size <= MAX_ICON_BYTES else b""
    except OSError:
        old = None
    if old != data:
        # Written next to the icon and moved over it, so a reader never sees half a file.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
            # mkstemp makes the file private; an icon is served to every visitor.
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return old is not None and old != data


def image_uri(source: str | None) -> str | None:
    """Return a URL an ``<img>`` shows *source* with: a URL as it is, a local file inlined."""
    if not source or _is_url(source):
        return source
    try:
        data = Path(source).read_bytes()
    except OSError:
        return None
    mime = mimetypes.guess_type(source)[0] or "image/png"
    return _data_uri(data, mime)
