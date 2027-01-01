"""Building an :class:`ExportDocument` from the report a dashboard reads as.

The builder reads :func:`~panel_flowdash.report.report_blocks`, so a
dashboard without a report of its own exports the one derived from its
groups and tiles. Each node is asked for its blocks in this order:

1. a node the user may not use becomes a :class:`Placeholder`, and nothing
   of it is read;
2. a block shown as a table, and a data node, gives its first output as a
   :class:`Table`;
3. the component's ``__export__(ctx)`` method, when it has one, returns a
   block, a list of blocks, or None to fall back to the next step;
4. the panes of the node's view, as its tile shows them, are read by type:
   Vega and Vega-Lite charts become images through vl-convert, tables
   their first rows, Markdown, HTML and text their text, images their
   bytes; anything else becomes a :class:`Placeholder`.

Values are written out only as plain data (text, numbers, dates); any other
object is named by its type, so a value holding a credential never shows it.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import datetime as dt
import enum
import logging
import math
import re
import time
import typing as t
from dataclasses import dataclass, field

from panel_flowdash.export.document import (
    KPI,
    Block,
    Chart,
    ExportDocument,
    Heading,
    Image,
    Placeholder,
    Provenance,
    Section,
    Table,
    Text,
)
from panel_flowdash.ui.tokens import WIDTH
from panel_flowdash.value_text import is_plain, object_label, redact_secrets, safe_str

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger("panel_flowdash")

#: The name of the method a component defines to give its own export blocks.
EXPORT_HOOK = "__export__"

#: Rows of a table an export shows by default.
MAX_ROWS = 50
MAX_CELL = 500
CHART_WIDTH = 640
CHART_HEIGHT = 320

RESTRICTED_TEXT = "You do not have access to this item, so it is not included."
MISSING_TEXT = "This item's component is not available, so it is not included."
PENDING_TEXT = "Not answered yet."
EMPTY_TEXT = "This output has nothing to show yet."
FAILED_TEXT = "This output failed to compute, so it is not included."
INTERACTIVE_TEXT = "{kind}, interactive only, not included in this export."
NO_CHARTS_TEXT = (
    "A chart is left out: rendering charts needs vl-convert-python "
    "(pip install 'panel-flowdash[export]')."
)
NO_MATPLOTLIB_TEXT = (
    "A chart is left out: drawing a HoloViews chart for an export needs matplotlib "
    "(pip install matplotlib)."
)
UNDRAWN_TEXT = "This chart could not be drawn, so it is not included."
REMOTE_DATA_TEXT = (
    "A chart that loads data or images from a URL is left out: exports fetch no URLs."
)


class ExportUnavailable(RuntimeError):
    """An export format needs a package that is not installed; the message says which."""


#: CSS pixels per inch, the unit a block's size is given in.
PX_PER_INCH = 96


@dataclass(frozen=True)
class Page:
    """The column a format lays blocks out in.

    Attributes
    ----------
    width
        The width a block fills, in inches.
    height
        The height a block can take at most, in inches, or None for a page that scrolls.
    dpi
        The resolution images are drawn at for this format.
    """

    width: float
    height: float | None
    dpi: int


_MM = 1 / 25.4

#: The column each format lays blocks out in: HTML's ``main``, the reading width inside its
#: gutters; a PDF's A4 page less the 16 mm and 18 mm margins of the HTML's ``@page`` rule;
#: a Word file's Letter page less python-docx's 1.25 in and 1 in margins, the width
#: :data:`panel_flowdash.export.docx.CHART_WIDTH` pictures are drawn at. Markdown and
#: notebooks are read on screen, as the HTML is.
PAGES = {
    "html": Page(WIDTH["reading"] / PX_PER_INCH, None, 144),
    "pdf": Page((210 - 2 * 16) * _MM, (297 - 2 * 18) * _MM, 200),
    "docx": Page(8.5 - 2 * 1.25, 11 - 2 * 1, 200),
}


def page_for(format: str | None) -> Page:
    """Return the :class:`Page` a document in *format* lays its blocks out in."""
    return PAGES.get(format or "html", PAGES["html"])


def _default_height() -> int:
    from panel_flowdash.ui.report_view import BLOCK_HEIGHT

    return BLOCK_HEIGHT


def block_size(format: str | None, height: float | None = None) -> tuple[int, int]:
    """Return a block's width and height, in CSS pixels, as a document in *format* shows it.

    *height* is the block's height in the report, which is
    :data:`~panel_flowdash.ui.report_view.COLUMN_WIDTH` wide; the block keeps
    its shape at the format's width, and is no taller than its page.
    """
    from panel_flowdash.ui.report_view import COLUMN_WIDTH

    page = page_for(format)
    width = page.width * PX_PER_INCH
    tall = (height or _default_height()) * width / COLUMN_WIDTH
    if page.height is not None:
        tall = min(tall, page.height * PX_PER_INCH)
    return round(width), max(1, round(tall))


@dataclass
class ExportContext:
    """What a component's ``__export__(ctx)`` is told about the export being built.

    A hook that draws an image sizes it from :attr:`width_in`,
    :attr:`height_in` and :attr:`dpi`, e.g. a Matplotlib figure with
    ``figsize=(ctx.width_in, ctx.height_in), dpi=ctx.dpi``, so the image
    fills its block at the format's resolution and its text is drawn at the
    size it is read at. :attr:`width`, :attr:`height` and :attr:`dpi` are
    always set by the time a hook is called.

    Attributes
    ----------
    format
        The format the document will be written as (``"html"``, ``"pdf"``,
        ``"docx"``, ``"md"``, ``"ipynb"``), or None when not known.
    max_rows
        How many rows of a table to include.
    node
        The name of the node being exported.
    width
        The width of the node's block, in CSS pixels (96 to an inch): the
        HTML page's column, or a PDF or Word page's width less its margins.
        By default the width of *format*'s page.
    height
        The height of the node's block, in CSS pixels: its height in the
        report, scaled to :attr:`width` so the block keeps its shape, and no
        taller than a PDF or Word page. By default the height of a chart
        whose tile gives none.
    dpi
        The resolution to draw images at: 144 for a document read on screen,
        200 for a PDF or Word file. By default *format*'s.
    """

    format: str | None = None
    max_rows: int = MAX_ROWS
    node: str | None = None
    warnings: list[str] = field(default_factory=list)
    width: int | None = None
    height: int | None = None
    dpi: int | None = None
    _defer_charts: bool = field(default=False, repr=False)

    def __post_init__(self):
        """Take the size and resolution not given from *format*'s page."""
        if self.width is None or self.height is None:
            width, height = block_size(self.format)
            self.width = width if self.width is None else self.width
            self.height = height if self.height is None else self.height
        if self.dpi is None:
            self.dpi = page_for(self.format).dpi

    @property
    def width_in(self) -> float:
        """The width of the node's block, in inches."""
        return self.width / PX_PER_INCH

    @property
    def height_in(self) -> float:
        """The height of the node's block, in inches."""
        return self.height / PX_PER_INCH

    def chart(self, spec: dict, title: str = "", caption: str = "") -> Chart | Placeholder:
        """Return a Vega or Vega-Lite *spec* as a :class:`Chart`, or a Placeholder if it cannot be drawn."""
        if self._defer_charts:
            block = _prepare_chart(spec, title, caption)
        else:
            block = render_chart(spec, self.format, title=title, caption=caption)
        block.node = self.node
        return block

    def failed(self) -> Placeholder:
        """Mark a failed output without exposing the backend error in the report."""
        return Placeholder(FAILED_TEXT, node=self.node)

    def table(self, frame: t.Any, caption: str = "") -> Table | Placeholder:
        """Return the first :attr:`max_rows` rows of a DataFrame as a :class:`Table`."""
        block = table_block(frame, self.max_rows, caption=caption)
        block.node = self.node
        return block


# --------------------------------------------------------------------------
# Values as text
# --------------------------------------------------------------------------


def _year(value: t.Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and float(value).is_integer()
        and 1000 <= value <= 2999
    )


def cell_text(value: t.Any, years: bool | None = None) -> str:
    """Return a table cell as text: plain data formatted, any other object named by its type.

    Numbers get thousands separators, except years: whole numbers from 1000
    to 2999, or all numbers of a column *years* says holds years.
    """
    if type(value).__module__ == "numpy" and getattr(value, "ndim", None) == 0:
        try:
            value = value.item()
        except Exception:
            pass
    if value is None:
        return ""
    if not is_plain(value) or isinstance(value, bytes):
        return object_label(value)
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)) and not isinstance(value, enum.Enum):
        if isinstance(value, float) and not math.isfinite(value):
            return "" if math.isnan(value) else str(value)
        if years or (years is None and _year(value)):
            return f"{value:.0f}" if float(value).is_integer() else f"{value:g}"
        if isinstance(value, int) or (value.is_integer() and abs(value) < 1e15):
            return f"{value:,.0f}"
        if 1000 <= abs(value) < 1e15:
            return f"{value:,.2f}".rstrip("0").rstrip(".")
        return f"{value:.6g}"
    try:
        text = str(value)
    except Exception:
        return type(value).__name__
    if text in ("NaT", "<NA>", "nan"):
        return ""
    text = strip_control(text)
    return text if len(text) <= MAX_CELL else text[: MAX_CELL - 1] + "…"


class _FrameFailed:
    pass


_FRAME_FAILED = _FrameFailed()


def _frame(value: t.Any, rows: int) -> tuple[t.Any, int | None] | _FrameFailed | None:
    """Return the first *rows* rows of a table-like or Queryable *value* as a Narwhals frame, with total length.

    Returns ``None`` when *value* is not a table and ``_FRAME_FAILED`` when
    reading it raises. A failed row count leaves the total ``None``.
    """
    import narwhals as nw

    from panel_flowdash.queryable import NarwhalsQueryable, queryable_frame, try_as_queryable

    if hasattr(value, "to_frame") and not isinstance(value, (nw.DataFrame, nw.LazyFrame)):
        if any(
            c.__name__ == "Series" and c.__module__.startswith("pandas")
            for c in type(value).__mro__
        ):
            value = value.to_frame()
    q = try_as_queryable(value)
    if q is None:
        return None
    try:
        head = queryable_frame(q, limit=rows)
    except Exception as exc:
        logger.warning("Could not read a table for an export: %s", redact_secrets(str(exc)))
        return _FRAME_FAILED
    total: int | None = len(head)
    if isinstance(q, NarwhalsQueryable):
        try:
            frame = q.frame
            if isinstance(frame, nw.LazyFrame):
                frame = frame.select(nw.len()).collect()
                total = int(frame.item())
            else:
                total = len(frame)
        except Exception as exc:
            logger.warning(
                "Could not count rows of a table for an export: %s", redact_secrets(str(exc))
            )
            total = len(head) if len(head) < rows else None
    elif hasattr(value, "__len__"):
        try:
            total = len(value)
        except Exception as exc:
            logger.warning(
                "Could not count rows of a table for an export: %s", redact_secrets(str(exc))
            )
            total = len(head) if len(head) < rows else None
    return head, total


def table_block(value: t.Any, max_rows: int = MAX_ROWS, caption: str = "") -> Table | Placeholder:
    """Return a DataFrame or Queryable's first *max_rows* rows as a :class:`Table`, or a Placeholder."""
    if value is None:
        return Placeholder(EMPTY_TEXT)
    frame = _frame(value, max_rows)
    if isinstance(frame, _FrameFailed):
        return Placeholder(FAILED_TEXT)
    if frame is None:
        name = type(value).__name__
        article = "An" if name[:1].lower() in "aeiou" else "A"
        return Placeholder(f"{article} {name} is not a table, so it is not included.")
    head, total = frame
    columns = [safe_str(c) for c in head.columns]
    years = []
    col_lists = []
    for c in head.columns:
        series = head[c]
        vals = series.to_list()
        col_lists.append(vals)
        non_null = [
            v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))
        ]
        years.append(
            bool(series.dtype.is_numeric())
            and str(series.dtype) != "Boolean"
            and bool(non_null)
            and all(_year(v) for v in non_null)
        )
    rows = (
        [
            [cell_text(v, y) for v, y in zip(row, years, strict=True)]
            for row in zip(*col_lists, strict=True)
        ]
        if col_lists
        else []
    )
    return Table(columns=columns, rows=rows, total_rows=total, caption=caption)


# Characters XML 1.0, and so a Word file, cannot hold.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")


def strip_control(text: str) -> str:
    """Return *text* without the control characters a Word or XML file cannot hold."""
    return _CONTROL.sub("", text)


_MD_INLINE = re.compile(r"([\\`*_\[\]~|$])")
_MD_BLOCK = re.compile(r"^([#+=>-])", re.MULTILINE)
_MD_ORDERED = re.compile(r"^(\d+)([.)])", re.MULTILINE)
# How escape_markdown keeps MathJax delimiters out of the app's panes, which exports do not need.
_MATH_SPAN = re.compile(r"<span>&#(36|92);</span>")


def markdown_text(text: t.Any, line_start: bool = True) -> str:
    """Escape plain *text* so Markdown shows it as written, without raw HTML.

    *line_start* False leaves the start of a line as it is, for text that
    cannot start a block, such as a table cell.
    """
    import html

    lines = "\n".join(line.strip() for line in str("" if text is None else text).splitlines())
    escaped = _MD_INLINE.sub(r"\\\1", html.escape(lines, quote=False))
    if not line_start:
        return escaped
    return _MD_ORDERED.sub(r"\1\\\2", _MD_BLOCK.sub(r"\\\1", escaped))


def clean_markdown(markdown: str) -> str:
    """Return Markdown the app escaped for its own panes as plain Markdown, a dollar sign escaped by a backslash."""
    return _MATH_SPAN.sub(lambda m: "\\" + chr(int(m.group(1))), markdown or "")


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------


def _fetches(value: t.Any) -> bool:
    """Whether a chart spec may load something: a ``url`` anywhere in it, or an image mark."""
    if isinstance(value, dict):
        if isinstance(value.get("url"), (str, dict)):
            return True
        mark = value.get("mark")
        if mark == "image" or (isinstance(mark, dict) and mark.get("type") == "image"):
            return True
        if value.get("type") == "image" and "encode" in value:
            return True
        return any(_fetches(v) for k, v in value.items() if k != "values")
    if isinstance(value, list):
        return any(_fetches(v) for v in value)
    return False


def _convert(function: t.Callable, spec: dict, **options: t.Any) -> t.Any:
    # vl-convert 1.x takes a per-call allowlist; 2.x only a global one, which other
    # users of vl-convert in the process rely on, so specs that fetch are refused first.
    try:
        return function(spec, allowed_base_urls=[], **options)
    except TypeError as exc:
        if "allowed_base_urls" not in str(exc):
            raise
    return function(spec, **options)


#: The font exported charts are measured and drawn in: vl-convert measures text with
#: Liberation Sans, which has Arial's metrics, so a browser drawing the SVG in Arial
#: fits labels in the space they were given.
CHART_FONT = "Arial, Helvetica, sans-serif"
LABEL_LIMIT = 160


def _sized(spec: dict) -> dict:
    spec = copy.deepcopy(spec)
    for key, default in (("width", CHART_WIDTH), ("height", CHART_HEIGHT)):
        if spec.get(key) == "container":
            spec[key] = default
    autosize = spec.get("autosize")
    if isinstance(autosize, dict) and str(autosize.get("type", "")).startswith("fit"):
        spec["autosize"] = {**autosize, "type": "pad"}
    elif isinstance(autosize, str) and autosize.startswith("fit"):
        spec["autosize"] = "pad"
    if not _is_vega(spec):
        config = spec["config"] = dict(spec.get("config") or {})
        config["font"] = CHART_FONT
        axis = config["axis"] = dict(config.get("axis") or {})
        axis.setdefault("labelLimit", LABEL_LIMIT)
        spec.setdefault("padding", 8)
    return spec


def _inline_frames(value: t.Any) -> t.Any:
    """Return *value* with each Narwhals frame or Queryable in it as JSON-safe records for vl-convert.

    Works natively across pandas, Polars, PyArrow, DuckDB, and Queryable
    inputs without materializing pandas. Dates become ISO strings, missing
    values null, and any other object its text.
    """
    if isinstance(value, dict):
        return {k: _inline_frames(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_inline_frames(v) for v in value]
    from panel_flowdash.queryable import try_as_queryable

    q = try_as_queryable(value)
    if q is None:
        return value
    from panel_flowdash.views.base import frame_to_records

    return frame_to_records(q.to_frame())


def _is_vega(spec: dict) -> bool:
    schema = str(spec.get("$schema", ""))
    return "/vega/" in schema and "vega-lite" not in schema


@dataclass(kw_only=True)
class _PendingChart(Chart):
    spec: dict
    fallback_caption: Text | None = None


def _prepare_chart(spec: dict, title: str, caption: str) -> _PendingChart | Placeholder:
    if not isinstance(spec, dict) or _fetches(spec):
        return Placeholder(REMOTE_DATA_TEXT, title=title)
    try:
        # Read live frames on the session thread before handing the spec to vl-convert.
        spec = _sized(_inline_frames(spec))
    except Exception as exc:
        logger.warning("Could not prepare a chart for an export: %s", redact_secrets(str(exc)))
        return Placeholder(UNDRAWN_TEXT, title=title)
    return _PendingChart(spec=spec, title=title, caption=caption)


def render_chart(
    spec: dict, format: str | None = None, title: str = "", caption: str = ""
) -> Chart | Placeholder:
    """Draw a Vega or Vega-Lite *spec* with vl-convert: as SVG for HTML and PDF, as PNG otherwise.

    A spec loading data from a URL is not drawn, since an export fetches nothing.
    """
    chart = _prepare_chart(spec, title, caption)
    return _draw_chart(chart, format) if isinstance(chart, _PendingChart) else chart


def _draw_chart(chart: _PendingChart, format: str | None) -> Chart | Placeholder:
    try:
        import vl_convert as vlc
    except ImportError:
        return Placeholder(NO_CHARTS_TEXT, title=chart.title, node=chart.node)
    spec = chart.spec
    svg = png = None
    try:
        vega = _is_vega(spec)
        if format in (None, "html", "pdf"):
            svg = _convert(vlc.vega_to_svg if vega else vlc.vegalite_to_svg, spec)
        if format not in ("html", "pdf"):
            png = _convert(vlc.vega_to_png if vega else vlc.vegalite_to_png, spec, scale=2)
    except Exception as exc:
        logger.warning("Could not draw a chart for an export: %s", redact_secrets(str(exc)))
        return Placeholder(UNDRAWN_TEXT, title=chart.title, node=chart.node)
    return Chart(svg=svg, png=png, title=chart.title, caption=chart.caption, node=chart.node)


# --------------------------------------------------------------------------
# Reading a node's view
# --------------------------------------------------------------------------

_HEADING_VARIANTS = ("h1", "h2", "h3", "h4", "h5", "h6", "subtitle1", "subtitle2")
_DATA_URL = re.compile(r"^data:(image/(?:png|jpeg|gif|webp|svg\+xml));base64,([A-Za-z0-9+/=\s]+)$")
_INTERACTIVE = {
    "DeckGL": "A map",
    "Bokeh": "A chart",
    "HoloViews": "A chart",
    "Plotly": "A chart",
    "ECharts": "A chart",
    "Perspective": "A table",
    "IPyWidget": "A widget",
    "ReactiveHTML": "A component",
    "JSComponent": "A component",
    "ReactComponent": "A component",
    "AnyWidgetComponent": "A component",
}


def data_url_image(url: str, alt: str = "", node: str | None = None) -> Image | None:
    """Return a base64 image data URL as an :class:`Image`, an http(s) URL as a linked one, else None."""
    url = (url or "").strip()
    match = _DATA_URL.match(url)
    if match:
        try:
            data = base64.b64decode(match.group(2), validate=False)
        except Exception:
            return None
        return Image(data=data, mime=match.group(1), alt=alt, node=node)
    if re.match(r"^https?://", url, re.IGNORECASE):
        return Image(url=url, alt=alt, node=node)
    return None


class _ViewReader:
    """Collect the blocks the visible panes of a view show, in order."""

    def __init__(self, ctx: ExportContext):
        self.ctx = ctx
        self.blocks: list[Block] = []
        self.texts: list[str] = []
        self.left_out: list[str] = []

    def text(self, markdown: str, strong: bool = False):
        markdown = markdown.strip()
        if markdown:
            self.texts.append(f"**{markdown}**" if strong else markdown)

    def flush(self):
        if self.texts:
            self.blocks.append(Text("\n\n".join(self.texts)))
            self.texts = []

    def add(self, block: Block):
        self.flush()
        self.blocks.append(block)

    def read(self, obj: t.Any, depth: int = 0):
        import panel as pn

        if depth > 30 or obj is None or getattr(obj, "visible", True) is False:
            return
        name = type(obj).__name__
        if isinstance(obj, pn.widgets.Tabulator) or isinstance(obj, pn.widgets.DataFrame):
            self.add(self.ctx.table(obj.value))
            return
        if isinstance(obj, pn.widgets.Widget):
            return
        if isinstance(obj, pn.pane.Vega):
            spec = obj.object
            if isinstance(spec, dict):
                self.add(self.ctx.chart(spec))
            elif spec is not None and callable(getattr(spec, "to_dict", None)):
                try:
                    self.add(self.ctx.chart(spec.to_dict()))
                except Exception:
                    self.add(Placeholder("This chart could not be drawn, so it is not included."))
            return
        if isinstance(obj, pn.pane.DataFrame):
            self.add(self.ctx.table(obj.object))
            return
        if isinstance(obj, pn.pane.Matplotlib):
            self.add(self._matplotlib(obj.object, dpi=self.ctx.dpi))
            return
        if isinstance(obj, pn.pane.HoloViews):
            self.add(self._holoviews(obj.object, dpi=self.ctx.dpi))
            return
        if isinstance(obj, pn.pane.image.ImageBase):
            self.add(self._image(obj))
            return
        if name == "Typography":
            value = obj.object
            if isinstance(value, str) and "material-icons" not in value:
                variant = str(getattr(obj, "variant", "") or "")
                self.text(clean_markdown(value), strong=variant in _HEADING_VARIANTS)
            return
        if isinstance(obj, pn.pane.Markdown):
            if isinstance(obj.object, str):
                self.text(clean_markdown(obj.object))
            return
        if isinstance(obj, pn.pane.HTML):
            self._markup(obj)
            return
        if isinstance(obj, pn.pane.Str):
            self.text(markdown_text(safe_str(obj.object)))
            return
        if isinstance(obj, pn.viewable.Viewer):
            self.read(obj.__panel__(), depth + 1)
            return
        inner = getattr(obj, "_inner_layout", None)
        if inner is not None:
            self.read(inner, depth + 1)
            return
        objects = getattr(obj, "objects", None)
        if isinstance(obj, pn.layout.Panel) and isinstance(objects, list):
            for child in objects:
                self.read(child, depth + 1)
            return
        if isinstance(obj, (pn.layout.Spacer, pn.layout.Divider)):
            return
        kind = next(
            (label for cls in type(obj).__mro__ if (label := _INTERACTIVE.get(cls.__name__))),
            "A component",
        )
        if kind not in self.left_out:
            self.left_out.append(kind)
            self.add(Placeholder(INTERACTIVE_TEXT.format(kind=kind)))

    def _markup(self, obj: t.Any):
        from panel_flowdash.text_components import html_to_text

        value = obj.object
        if not isinstance(value, str) or "material-icons" in value:
            return
        self.text(markdown_text(html_to_text(value)))

    def _image(self, obj: t.Any) -> Block:
        value = obj.object
        alt = getattr(obj, "alt_text", None) or ""
        mime = {
            "PNG": "image/png",
            "JPG": "image/jpeg",
            "GIF": "image/gif",
            "SVG": "image/svg+xml",
            "WebP": "image/webp",
        }.get(type(obj).__name__, "image/png")
        if isinstance(value, bytes):
            return Image(data=value, mime=mime, alt=alt)
        if isinstance(value, str):
            if mime == "image/svg+xml" and value.lstrip().startswith("<"):
                return Image(data=value.encode(), mime=mime, alt=alt)
            image = data_url_image(value, alt)
            if image is not None:
                return image
        return Placeholder("An image is left out: exports read no local files.")

    @staticmethod
    def _matplotlib(figure: t.Any, title: str = "", dpi: int = PAGES["html"].dpi) -> Block:
        import io

        if figure is None:
            return Placeholder(EMPTY_TEXT)
        try:
            buffer = io.BytesIO()
            figure.savefig(buffer, format="png", dpi=dpi, bbox_inches="tight")
        except Exception:
            return Placeholder(UNDRAWN_TEXT, title=title)
        return Chart(png=buffer.getvalue())

    @classmethod
    def _holoviews(cls, plot: t.Any, dpi: int = PAGES["html"].dpi) -> Block:
        """Draw a HoloViews object, e.g. a rasterized image, with matplotlib, as Bokeh needs a browser."""
        from panel_flowdash.ui.node_preview import describe_object, detached_holoviews

        if plot is None:
            return Placeholder(EMPTY_TEXT)
        title = describe_object(plot) or ""
        try:
            import holoviews as hv
            import holoviews.plotting.mpl
        except ImportError:
            return Placeholder(NO_MATPLOTLIB_TEXT, title=title)
        plot = detached_holoviews(plot)
        if plot.traverse(lambda e: e, [_fetches_urls]):
            return Placeholder(REMOTE_DATA_TEXT, title=title)
        try:
            # A raster's colors mean nothing without their scale.
            colorbars = [
                getattr(hv.opts, kind)(colorbar=True, backend="matplotlib")
                for kind in ("Image", "QuadMesh", "Raster", "HeatMap")
            ]
            figure = hv.render(plot.opts(*colorbars, clone=True), backend="matplotlib")
        except Exception as exc:
            logger.warning("Could not draw a chart for an export: %s", redact_secrets(str(exc)))
            return Placeholder(UNDRAWN_TEXT, title=title)
        try:
            return cls._matplotlib(figure, title, dpi=dpi)
        finally:
            from matplotlib import pyplot

            pyplot.close(figure)


# Elements drawn from downloads: web map tiles, and GeoViews features, which
# cartopy fetches from Natural Earth.
_REMOTE_ELEMENTS = {"Tiles", "WMTS", "Feature"}


def _fetches_urls(element: t.Any) -> bool:
    return any(cls.__name__ in _REMOTE_ELEMENTS for cls in type(element).__mro__)


def _kpi_from(blocks: list[Block]) -> list[Block]:
    """Read a KPI tile drawn as text, a label then a number, as a :class:`KPI`."""
    if len(blocks) != 1 or not isinstance(blocks[0], Text):
        return blocks
    from panel_flowdash.text_components import html_to_text, render_markdown

    lines = [
        html_to_text(render_markdown(part, None)) for part in blocks[0].markdown.split("\n\n")
    ]
    lines = [line for line in lines if line]
    if len(lines) < 2 or len(lines) > 4:
        return blocks
    return [KPI(label=lines[0], value=lines[1], detail=" ".join(lines[2:]))]


# --------------------------------------------------------------------------
# The builder
# --------------------------------------------------------------------------


def _call_hook(instance: t.Any, ctx: ExportContext) -> list[Block] | None:
    hook = getattr(instance, EXPORT_HOOK, None)
    if hook is None or not callable(hook):
        return None
    try:
        result = hook(ctx)
    except Exception as exc:
        logger.exception("The export hook of %s failed", type(instance).__name__)
        ctx.warnings.append(redact_secrets(str(exc)))
        return [Placeholder("This item could not be exported.")]
    if result is None:
        return None
    blocks = list(result) if isinstance(result, (list, tuple)) else [result]
    from panel_flowdash.export.document import BLOCK_TYPES

    if not all(isinstance(b, BLOCK_TYPES) for b in blocks):
        logger.warning(
            "The export hook of %s returned something other than export blocks",
            type(instance).__name__,
        )
        return [Placeholder("This item could not be exported.")]
    return blocks


class _Builder:
    def __init__(self, editor: FlowDash, format: str | None, include_pending: bool, max_rows: int):
        from panel_flowdash.agent.yaml_format import node_names

        self.editor = editor
        self.format = format
        self.defer_charts = False
        self.include_pending = include_pending
        self.max_rows = max_rows
        self.items = {item["instance_id"]: item for item in editor._tile_items}
        self.names = node_names(editor._tile_items)
        self.used: set[str] = set()
        self.warnings: list[str] = []

    def ctx(self, instance_id: str, block: t.Mapping | None = None) -> ExportContext:
        from panel_flowdash.ui.report_view import block_height

        item = self.items[instance_id]
        width, height = block_size(self.format, block_height(self.editor, item, block or {}))
        return ExportContext(
            format=self.format,
            max_rows=self.max_rows,
            node=self.names.get(instance_id),
            warnings=self.warnings,
            _defer_charts=self.defer_charts,
            width=width,
            height=height,
        )

    def node(self, instance_id: str, block: t.Mapping | None = None) -> list[Block]:
        from panel_flowdash.agent.preview import output_failures

        editor = self.editor
        block = block or {}
        item = self.items.get(instance_id)
        if item is None or instance_id in self.used:
            return []
        self.used.add(instance_id)
        name = self.names.get(instance_id)
        caption = block.get("caption") or ""
        if editor._node_restricted(instance_id):
            return [Placeholder(RESTRICTED_TEXT, node=name)]
        if "placeholder" in item:
            return [Placeholder(MISSING_TEXT, node=name)]
        skipped = editor.graph.skipped(instance_id)
        if skipped is not None:
            return [Placeholder(skipped.report or skipped.reason, node=name)]
        ctx = self.ctx(instance_id, block)
        spec = editor._component_specs.get(item["component_id"])
        blocks: list[Block] | None = None
        if self._shows_table(item, block):
            port = spec.outputs[0].name
            if port in output_failures(editor, instance_id):
                blocks = [Placeholder(FAILED_TEXT)]
            else:
                state = editor.graph.get_state(instance_id)
                blocks = [ctx.table(getattr(state, port, None))]
        if blocks is None:
            instance = editor._component_instances.get(instance_id)
            blocks = _call_hook(instance, ctx)
        if blocks is None:
            view = self._view(instance_id)
            if view is None:
                blocks = [Placeholder(EMPTY_TEXT)]
            else:
                reader = _ViewReader(ctx)
                reader.read(view)
                reader.flush()
                blocks = reader.blocks
                if editor._tile_box(item).kind == "kpi":
                    blocks = _kpi_from(blocks)
        for b in blocks:
            if isinstance(b, Heading) and instance_id not in self.compact_groups:
                continue
            if getattr(b, "node", None) is None and hasattr(b, "node"):
                b.node = name
        if (warning := editor.provenance_warning(instance_id)) is not None:
            caption = caption.rstrip()
            if caption and not caption.endswith((".", "!", "?")):
                caption += "."
            caption = " ".join(filter(None, [caption, f"Warning: {warning.note}"]))
        if caption:
            last = blocks[-1] if blocks else None
            node = name if instance_id in self.compact_groups else None
            if isinstance(last, (Chart, Table, Image)) and not last.caption:
                last.caption = caption
                if isinstance(last, _PendingChart):
                    last.fallback_caption = Text(f"*{markdown_text(caption)}*", node=node)
            else:
                blocks.append(Text(f"*{markdown_text(caption)}*", node=node))
        return blocks

    def _shows_table(self, item: dict, block: t.Mapping) -> bool:
        from panel_flowdash.report import shows_table

        return shows_table(self.editor, item, block)

    def _view(self, instance_id: str):
        editor = self.editor
        for index, item in enumerate(editor._tile_items):
            if item["instance_id"] == instance_id:
                return editor._tile_object(index)
        return None

    def build(self) -> ExportDocument:
        from panel_flowdash.report import (
            block_kind,
            compact_groups,
            group_members,
            report_blocks,
            turn_outputs,
        )

        editor = self.editor
        resolved = report_blocks(editor)
        self.compact_groups = (
            compact_groups(editor, resolved, static=True) if self.format in (None, "html") else {}
        )
        body = {b["node"] for b in resolved.blocks if "node" in b}
        filters = [iid for iid in resolved.filters if iid not in body]
        self.used.update(filters)
        turns = {turn.id: turn for turn in editor.turns}
        top: list[Block] = []
        section: Section | None = None

        def add(blocks: list[Block]):
            (section.blocks if section is not None else top).extend(blocks)

        def close():
            nonlocal section
            if section is not None and section.blocks:
                top.append(section)
            elif section is not None and section.title:
                top.append(Heading(section.title, section.level))
            section = None

        for block in resolved.blocks:
            kind = block_kind(block)
            page_break = bool(block.get("page_break"))
            if kind == "heading":
                close()
                section = Section(
                    block["heading"], level=block.get("level", 1), page_break_before=page_break
                )
                continue
            if page_break:
                close()
                section = Section("", page_break_before=True)
            if kind == "text":
                from panel_flowdash.report import fill_report_text

                add([Text(clean_markdown(fill_report_text(editor, block["text"])))])
            elif kind == "node":
                add(self.node(block["node"], block))
            elif kind == "group":
                group = editor._groups.get(block["group"])
                if group is None:
                    continue
                blocks = [
                    b for iid in group_members(editor, block["group"]) for b in self.node(iid)
                ]
                if blocks:
                    add([Section(group.label or block["group"], blocks)])
            else:
                turn = turns.get(block["turn"])
                if turn is None:
                    continue
                add(self.turn(turn, turn_outputs))
        close()
        return ExportDocument(
            title=resolved.title,
            provenance=self.provenance(filters),
            blocks=top,
            compact_groups={self.names[iid]: group for iid, group in self.compact_groups.items()},
        )

    def turn(self, turn, turn_outputs) -> list[Block]:
        editor = self.editor
        if turn.status == "pending":
            if not self.include_pending:
                return []
            return [Placeholder(PENDING_TEXT, title=turn.question or "A planned question")]
        redacted = editor.run_redacted(turn.run) if turn.run is not None else editor.read_only
        who = "Answered by the assistant" if turn.actor == "agent" else "Edited by hand"
        title = turn.question if turn.question and not redacted else who
        blocks = [b for iid in turn_outputs(editor, turn.id) for b in self.node(iid)]
        return [Section(title, blocks)] if blocks else []

    def provenance(self, filters: list[str]) -> Provenance:
        import panel_flowdash
        from panel_flowdash.global_filters import filter_label
        from panel_flowdash.report import control_text, placeholder_text
        from panel_flowdash.ui.tile_layout import tile_title

        editor = self.editor
        applied: list[tuple[str, str]] = []
        for iid in filters:
            if editor._node_restricted(iid) or iid not in self.items:
                continue
            item = self.items[iid]
            spec = editor._component_specs.get(item["component_id"])
            state = editor.graph.get_state(iid)
            if spec is None or not spec.outputs or state is None:
                continue
            text = control_text(editor, iid, spec.outputs[0].name)
            if text:
                label = (item.get("config") or {}).get("label")
                title = label.strip() if isinstance(label, str) and label.strip() else None
                applied.append((title or tile_title(editor, item), redact_secrets(text)))
        global_filters = editor._global_filters
        for column, keep in global_filters.active().items():
            entry = global_filters.entry(column) or {"column": column}
            if keep.op == "in":
                text = ", ".join(cell_text(v) for v in keep.values)
            else:
                text = " to ".join("…" if v is None else cell_text(v) for v in keep.values)
            applied.append((filter_label(entry), text))
        parameters = []
        for name, parameter in editor.parameters.items():
            item = self.items.get(parameter.node)
            if item is None or editor._node_restricted(parameter.node):
                continue
            value = _parameter_value(editor, item, parameter.field)
            text = redact_secrets(placeholder_text(value))
            parameters.append((name, text))
        current = editor.dashboard
        return Provenance(
            dashboard=current.title if current is not None else "Untitled",
            generated_at=dt.datetime.now(dt.UTC).replace(microsecond=0),
            generator=f"panel-flowdash {panel_flowdash.__version__}",
            parameters=parameters,
            filters=applied,
        )


def _parameter_value(editor: FlowDash, item: dict, path: str) -> t.Any:
    """Return the value at a parameter's *path* in a node's config, a field left at its default as it is live."""
    from panel_flowdash.config_check import node_config
    from panel_flowdash.parameters import ParameterError, get_field

    try:
        return get_field(item.get("config") or {}, path)
    except ParameterError:
        pass
    spec = editor._component_specs.get(item["component_id"])
    if spec is None:
        return None
    try:
        return get_field(node_config(editor, item["instance_id"], spec), path)
    except ParameterError:
        return None


def build_document(
    editor: FlowDash,
    format: str | None = None,
    *,
    include_pending: bool = False,
    max_rows: int = MAX_ROWS,
) -> ExportDocument:
    """Return the report *editor*'s dashboard reads as, as an :class:`ExportDocument`, as it is now.

    Parameters
    ----------
    editor
        The editor whose dashboard is exported, with the rights of its user.
    format
        The format the document is for, so charts are drawn only as the
        image type it needs; None draws both.
    include_pending
        Whether questions not answered yet are written, as "Not answered
        yet"; they are never run for an export.
    max_rows
        How many rows of each table to include.
    """
    return _Builder(editor, format, include_pending, max_rows).build()


async def build_document_async(
    editor: FlowDash,
    format: str | None = None,
    *,
    include_pending: bool = False,
    max_rows: int = MAX_ROWS,
) -> ExportDocument:
    """Snapshot the report on the session thread and draw its charts on a worker."""
    builder = _Builder(editor, format, include_pending, max_rows)
    builder.defer_charts = True
    document = builder.build()

    def draw(blocks: list[Block]) -> None:
        rendered: list[Block] = []
        for block in blocks:
            if isinstance(block, Section):
                draw(block.blocks)
            if not isinstance(block, _PendingChart):
                rendered.append(block)
                continue
            drawn = _draw_chart(block, format)
            rendered.append(drawn)
            if isinstance(drawn, Placeholder) and block.fallback_caption is not None:
                rendered.append(block.fallback_caption)
        blocks[:] = rendered

    if any(isinstance(block, _PendingChart) for block in document.walk()):
        await asyncio.to_thread(draw, document.blocks)
    return document


def _exported_nodes(editor: FlowDash) -> list[str]:
    from panel_flowdash.report import report_blocks

    resolved = report_blocks(editor)
    nodes = set(resolved.filters)
    for block in resolved.blocks:
        if "node" in block:
            nodes.add(block["node"])
    if any("group" in b or "turn" in b for b in resolved.blocks):
        nodes.update(item["instance_id"] for item in editor._tile_items)
    return [iid for iid in nodes if not editor._node_restricted(iid)]


def _snapshot(editor: FlowDash, nodes: list[str]) -> tuple:
    values = []
    for iid in nodes:
        state = editor.graph.get_state(iid)
        if state is None:
            continue
        for name in state.param:
            if name != "name":
                values.append(id(getattr(state, name, None)))
    return tuple(values)


async def wait_for_outputs(editor: FlowDash, timeout: float = 15.0, quiet: float = 0.3) -> bool:
    """Wait until the outputs an export reads stop changing for *quiet* seconds, at most *timeout*.

    Returns whether they settled. Outputs computed asynchronously, e.g. a
    query, arrive on the event loop, so this yields to it while waiting.
    """
    nodes = _exported_nodes(editor)
    deadline = time.monotonic() + timeout
    last = _snapshot(editor, nodes)
    still_since = time.monotonic()
    while time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        current = _snapshot(editor, nodes)
        if current != last or editor._global_filters.queries.pending_nodes:
            last, still_since = current, time.monotonic()
        elif time.monotonic() - still_since >= quiet:
            return True
    return False


__all__ = [
    "EXPORT_HOOK",
    "MAX_ROWS",
    "PAGES",
    "ExportContext",
    "ExportUnavailable",
    "Page",
    "block_size",
    "build_document",
    "cell_text",
    "data_url_image",
    "render_chart",
    "table_block",
    "wait_for_outputs",
]
