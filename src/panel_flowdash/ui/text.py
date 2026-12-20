r"""Render user- and data-supplied strings as literal text.

``pn.ui.Typography``, ``pn.ui.Alert`` and the Markdown panes render their object as
Markdown with raw HTML allowed, so a dashboard title, a column name or an error
message must be escaped before it reaches them. ``pn.pane.HTML`` takes HTML, so
text interpolated into its markup goes through ``html.escape`` instead.

Markdown panes also typeset TeX found between ``\(``, ``\[``, ``$$`` or
``\begin{...}`` with MathJax, whose ``\style`` and ``\href`` commands can load
remote resources or run script. FlowDash's own Markdown never contains math, so its
panes come from :func:`markdown_pane` with math turned off, and escaped text cannot
form a delimiter either.
"""

from __future__ import annotations

import html
import re
import typing as t
from urllib.parse import urlsplit

import panel as pn
import param
from markdown_it import MarkdownIt

from panel_flowdash.labels import acronym_case

# Underscores inside a word never emphasise, so names like ``wind_speed`` stay as typed.
# ``:`` starts links (``https:``), emoji (``:smile:``) and definition list items.
_INLINE = re.compile(r"([`*\[\]~|:]|(?<![^\W_])_|_(?![^\W_]))")
# A backslash or dollar sign is wrapped in its own element, so no MathJax delimiter
# (``\(``, ``\[``, ``\begin``, ``$$``) survives in the rendered HTML or in a text node.
_MATH = re.compile(r"[\\$]")
_RAW = re.compile(r"[\\$\r\n]")
_BLOCK = re.compile(r"^([ \t]*)([#+=-])", re.MULTILINE)
_ORDERED = re.compile(r"^([ \t]*\d+)([.)])", re.MULTILINE)
# Indentation would start a code block; as character references it is plain text.
_INDENT = re.compile(r"^[ \t]+", re.MULTILINE)


def field_label(parameter: param.Parameter) -> str:
    """Return the label a config field is shown under, with acronyms in capitals.

    Param derives ``Sql`` from ``sql``, so a label the parameter does not set
    itself is derived again from its name.
    """
    if parameter._label is not None:
        return parameter._label
    words = (parameter.name or "").replace("_", " ").split()
    words = acronym_case(words)
    return " ".join(words)[:1].upper() + " ".join(words)[1:]


def _math_char(match: re.Match) -> str:
    return f"<span>&#{ord(match.group(0))};</span>"


def escape_markdown(text: t.Any) -> str:
    """Escape ``text`` so a Markdown pane shows it verbatim, without HTML, formatting or math."""
    text = "" if text is None else str(text)
    text = html.escape(text, quote=False)
    text = _MATH.sub(_math_char, text)
    text = _INLINE.sub(r"\\\1", text)
    text = _BLOCK.sub(r"\1\\\2", text)
    text = _ORDERED.sub(r"\1\\\2", text)
    return _INDENT.sub(lambda m: "".join(f"&#{ord(c)};" for c in m.group(0)), text)


class _NoMathMarkdown(pn.pane.Markdown):
    # Panel's Markdown only applies disable_math to its own parser and never sends it
    # to the browser, where MathJax would still typeset \(...\), \[...\] and $$...$$.
    _rename: t.ClassVar[dict[str, str | None]] = {
        **pn.pane.Markdown._rename,
        "disable_math": "disable_math",
    }

    # Never chosen by pn.panel for arbitrary strings.
    priority = 0


class _NoMathAlert(pn.pane.Alert):
    _rename: t.ClassVar[dict[str, str | None]] = {
        **pn.pane.Alert._rename,
        "disable_math": "disable_math",
    }

    priority = 0


def escape_html(text: t.Any) -> str:
    """Escape ``text`` for raw HTML inside a Markdown pane, such as a ``<pre>`` block.

    Line breaks become character references too: a blank line would end the HTML
    block and hand the rest of the text to Markdown.
    """
    text = html.escape("" if text is None else str(text), quote=False)
    return _RAW.sub(lambda m: f"&#{ord(m.group(0))};", text)


def markdown_pane(object: t.Any = "", **params) -> pn.pane.Markdown:
    """Return a Markdown pane for FlowDash's own markup, with MathJax turned off in the browser.

    Interpolate user or data text into ``object`` only through :func:`escape_markdown`.
    """
    params.setdefault("disable_math", True)
    return _NoMathMarkdown(object, **params)


# Raster images inline in the text; SVG is left out, as it can load other resources.
_IMAGE_DATA = re.compile(r"^data:image/(png|gif|jpeg|webp);", re.IGNORECASE)


def image_allowed(url: str) -> bool:
    """Whether Markdown the app renders may load the image at *url* without a click.

    A raster data URL and a path on the app's own site may load, and so may
    an image from an origin trusted with
    :func:`panel_agents.security.set_trusted_image_origins`, the same list
    the assistant's replies use. Any other URL, e.g. one an injected
    instruction made an agent write with private data in it, may not.
    """
    url = url.strip()
    if _IMAGE_DATA.match(url) or _same_site(url):
        return True
    from panel_agents.security import trusted_image_origins

    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False
    trusted = trusted_image_origins()
    return "*" in trusted or f"{parts.scheme}://{parts.netloc}".lower() in trusted


def _same_site(url: str) -> bool:
    """Whether *url* is relative, and not one a browser reads as another host's, e.g. ``//host``."""
    if not url:
        # An empty src loads the page itself.
        return False
    parts = urlsplit(url)
    return not parts.scheme and not parts.netloc and not url.startswith("//") and "\\" not in url


def _linkable(url: str) -> bool:
    return urlsplit(url).scheme.lower() in ("http", "https") or _same_site(url)


def markdown_renderer(
    preset: str = "commonmark",
    new_tab: bool = True,
    *,
    breaks: bool = False,
    nofollow: bool = False,
) -> MarkdownIt:
    """Return a Markdown renderer that shows raw HTML as typed.

    With *new_tab* its links open in a new tab, since a link followed in the
    app's own tab would leave the dashboard and any unsaved edits behind; a
    link to an anchor on the page stays in it. Exported documents keep plain
    links. *breaks* turns each line break into ``<br>``, *nofollow* adds
    ``nofollow`` to the links' ``rel``.

    An image loads only when :func:`image_allowed` allows its URL; any other
    is a link labelled "image: <alt text>", since text an agent wrote could
    otherwise send data to another site in an image URL as soon as it shows.
    """
    md = MarkdownIt(preset, {"html": False, "breaks": breaks})
    image = md.renderer.rules["image"]
    target = ' target="_blank" rel="noopener noreferrer nofollow"' if new_tab else ""

    def guarded_image(renderer, tokens, idx, options, env):
        token = tokens[idx]
        src = str(token.attrGet("src") or "")
        if image_allowed(src):
            return image(tokens, idx, options, env)
        alt = renderer.renderInlineAsText(token.children or [], options, env)
        label = html.escape(f"image: {alt}" if alt else "image", quote=False)
        # A link inside a link is not valid HTML, so within one the label is plain text.
        in_link = sum(
            (tok.type == "link_open") - (tok.type == "link_close") for tok in tokens[:idx]
        )
        if in_link or not _linkable(src.strip()):
            return label
        return f'<a href="{html.escape(src)}"{target}>{label}</a>'

    md.add_render_rule("image", guarded_image)
    if not new_tab:
        return md

    def link_open(renderer, tokens, idx, options, env):
        token = tokens[idx]
        if not str(token.attrGet("href") or "").startswith("#"):
            token.attrSet("target", "_blank")
            token.attrSet("rel", rel)
        return renderer.renderToken(tokens, idx, options, env)

    rel = "noopener noreferrer nofollow" if nofollow else "noopener noreferrer"
    md.add_render_rule("link_open", link_open)
    return md


def alert_pane(object: t.Any = "", **params) -> pn.pane.Alert:
    """Return a Panel ``Alert`` pane with MathJax turned off in the browser, like :func:`markdown_pane`."""
    params.setdefault("disable_math", True)
    return _NoMathAlert(object, **params)


def _escaped(text: t.Any) -> t.Any:
    """Escape ``text``, or each value a reactive ``text`` takes, for a Markdown pane."""
    if isinstance(text, param.Parameter) or callable(text):
        # param.bind would reject a param.depends method on Param < 2.6.
        text = param.rx(text)
    if isinstance(text, param.rx):
        return text.rx.pipe(lambda value: escape_markdown(value))
    return escape_markdown(text)


def text_typography(text: t.Any, **params) -> pn.ui.Typography:
    """Return a ``pn.ui.Typography`` showing ``text`` as literal text.

    ``text`` is a string, or a reactive one: an ``rx``, a parameter or a function or
    ``param.depends`` method whose result it shows.
    """
    params.setdefault("disable_math", True)
    return pn.ui.Typography(_escaped(text), **params)


def text_alert(text: t.Any, **params) -> pn.ui.Alert:
    """Return a ``pn.ui.Alert`` whose message is ``text`` shown as literal text.

    The message goes to the alert's own ``object``: passed positionally a string
    becomes a child pane chosen by ``pn.panel``, which renders a string ending in
    ``.png`` as a remote image and other strings as Markdown with math. Like
    :func:`text_typography`, ``text`` may be reactive.
    """
    return pn.ui.Alert(object=_escaped(text), **params)


def code_span(text: t.Any) -> str:
    """Return ``text`` as inline Markdown code that it cannot close early.

    Line breaks become spaces, since a blank line would end the paragraph and
    with it the span.
    """
    text = re.sub(r"[\r\n]", " ", "" if text is None else str(text))
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    # Markdown strips one space from each end of a span that starts and ends with one.
    pad = (
        text.startswith("`")
        or text.endswith("`")
        or (text[:1] == text[-1:] == " " and bool(text.strip()))
    )
    space = " " if pad else ""
    return f"{fence}{space}{text}{space}{fence}"


def code_block(text: t.Any) -> str:
    """Return ``text`` as a fenced Markdown code block that it cannot close early."""
    text = "" if text is None else str(text)
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"
