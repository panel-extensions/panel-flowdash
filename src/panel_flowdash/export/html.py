"""The static HTML writer: one self-contained file with a print stylesheet, which the PDF writer prints."""

from __future__ import annotations

import base64
import html
import itertools
import math
from string import Template

from panel_flowdash.auto_layout import TILE_GUTTER
from panel_flowdash.export.document import (
    KPI,
    Block,
    Chart,
    Code,
    ExportDocument,
    Heading,
    Image,
    Placeholder,
    Section,
    Table,
    Text,
)
from panel_flowdash.report import CompactGroup
from panel_flowdash.ui.tokens import GUTTER, RADIUS, TYPE, WIDTH

# The document is a reading column: the reading width with a gutter either side.
# The file stands alone, without the token stylesheet, so the scales' values are
# written in.
STYLESHEET = Template("""
:root {
  color-scheme: light;
  --fd-text: #1f2328;
  --fd-muted: #5f6670;
  --fd-rule: #d8dce1;
  --fd-panel: #f6f8fa;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: #fff;
  color: var(--fd-text);
  font: 15px/1.6 Roboto, "Helvetica Neue", Arial, sans-serif;
}
main {
  max-width: ${main_width}px;
  margin: 0 auto;
  padding: 48px ${gutter}px 64px;
}
h1, h2, h3, h4 { font-weight: 500; line-height: 1.25; margin: 1.6em 0 0.5em; }
h1 { font-size: ${title_lg}; }
h1.fd-title { font-weight: 400; margin-top: 0; }
h2 { font-size: ${title_md}; }
h3 { font-size: ${title_sm}; }
h4 { font-size: 1em; }
p { margin: 0.6em 0; }
a { color: #0b62c4; }
.fd-provenance {
  color: var(--fd-muted);
  font-size: ${small};
  border-bottom: 1px solid var(--fd-rule);
  padding-bottom: 12px;
  margin-bottom: 24px;
}
.fd-provenance dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 12px; margin: 8px 0 0; }
.fd-provenance dt { font-weight: 500; }
.fd-provenance dd { margin: 0; }
.fd-block { margin: 16px 0; break-inside: avoid; }
.fd-text { overflow-wrap: anywhere; }
figure { margin: 16px 0; break-inside: avoid; }
figure img { max-width: 100%; height: auto; display: block; }
figcaption, .fd-caption { color: var(--fd-muted); font-size: ${small}; margin-top: 4px; }
.fd-kpis { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; }
.fd-kpi {
  flex: 1 1 160px;
  border: 1px solid var(--fd-rule);
  border-radius: 8px;
  padding: 12px 16px;
  break-inside: avoid;
}
.fd-compact { container-type: inline-size; margin: 16px 0; }
.fd-compact > div { display: grid; gap: ${tile_gap}px; }
.fd-compact > div > div { min-width: 0; overflow-wrap: anywhere; }
.fd-compact .fd-kpis { margin: 0; }
.fd-kpi-label { color: var(--fd-muted); font-size: ${small}; }
.fd-kpi-value { font-size: ${title_lg}; line-height: 1.2; }
.fd-kpi-detail { color: var(--fd-muted); font-size: ${small}; }
table { border-collapse: collapse; width: 100%; font-size: ${small}; }
th, td { text-align: left; padding: 4px 12px; border-bottom: 1px solid var(--fd-rule); vertical-align: top; }
th { font-weight: 500; border-bottom-width: 2px; }
.fd-table { overflow-x: auto; }
pre { background: var(--fd-panel); padding: 12px; border-radius: ${radius_sm}px; overflow-x: auto; font-size: ${small}; }
.fd-placeholder {
  border: 1px dashed var(--fd-rule);
  border-radius: 8px;
  padding: 12px 16px;
  color: var(--fd-muted);
}
.fd-placeholder strong { color: var(--fd-text); font-weight: 500; }
.fd-page-break { break-before: page; }
@page { size: A4; margin: 18mm 16mm; }
@media print {
  body { font-size: 11pt; }
  main { max-width: none; padding: 0; }
  a { color: inherit; text-decoration: none; }
  .fd-table { overflow: visible; }
  h2, h3, h4 { break-after: avoid; }
}
""").substitute(
    main_width=WIDTH["reading"] + 2 * GUTTER["wide"],
    tile_gap=TILE_GUTTER,
    gutter=GUTTER["wide"],
    title_lg=TYPE["title-lg"].size,
    title_md=TYPE["title-md"].size,
    title_sm=TYPE["title-sm"].size,
    small=TYPE["text-md"].size,
    radius_sm=RADIUS["sm"],
)


def safe_url(url: str | None) -> str | None:
    """Return *url* when it is an http(s) URL or a base64 image data URL, else None."""
    from panel_flowdash.export.markdown import safe_url

    return safe_url(url)


def markdown_html(text: str) -> str:
    """Render Markdown as HTML, raw HTML shown as text and unsafe link targets dropped."""
    from panel_flowdash.text_components import _MARKDOWN

    return _MARKDOWN.render(text or "")


def _e(text: str) -> str:
    return html.escape(text or "", quote=True)


def _data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _figure(src: str, alt: str, title: str, caption: str) -> str:
    parts = [f"<h4>{_e(title)}</h4>" if title else "", f'<img src="{_e(src)}" alt="{_e(alt)}">']
    if caption:
        parts.append(f"<figcaption>{_e(caption)}</figcaption>")
    return f"<figure>{''.join(parts)}</figure>"


def _kpi(block: KPI) -> str:
    detail = f'<div class="fd-kpi-detail">{_e(block.detail)}</div>' if block.detail else ""
    return (
        f'<div class="fd-kpi"><div class="fd-kpi-label">{_e(block.label)}</div>'
        f'<div class="fd-kpi-value">{_e(block.value)}</div>{detail}</div>'
    )


def _table(block: Table) -> str:
    head = "".join(f"<th>{_e(c)}</th>" for c in block.columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row) + "</tr>" for row in block.rows
    )
    notes = []
    if block.caption:
        notes.append(_e(block.caption))
    if block.total_rows > len(block.rows):
        notes.append(f"First {len(block.rows):,} of {block.total_rows:,} rows.")
    note = f'<div class="fd-caption">{" ".join(notes)}</div>' if notes else ""
    return (
        f'<div class="fd-block fd-table"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table>{note}</div>"
    )


def _block(block: Block, level: int, groups: dict[str, CompactGroup]) -> str:
    if isinstance(block, Heading):
        tag = f"h{min(block.level + 1, 4)}"
        return f"<{tag}>{_e(block.text)}</{tag}>"
    if isinstance(block, Text):
        return f'<div class="fd-block fd-text">{markdown_html(block.markdown)}</div>'
    if isinstance(block, KPI):
        return f'<div class="fd-kpis">{_kpi(block)}</div>'
    if isinstance(block, Chart):
        if block.svg:
            src = _data_url("image/svg+xml", block.svg.encode("utf-8"))
        elif block.png:
            src = _data_url("image/png", block.png)
        else:
            return ""
        return _figure(src, block.title or "Chart", block.title, block.caption)
    if isinstance(block, Image):
        if block.data:
            src = _data_url(block.mime, block.data)
        elif safe_url(block.url):
            src = block.url.strip()
        else:
            return ""
        return _figure(src, block.alt, "", block.caption)
    if isinstance(block, Table):
        return _table(block)
    if isinstance(block, Code):
        title = f"<h4>{_e(block.title)}</h4>" if block.title else ""
        language = f' class="language-{_e(block.language)}"' if block.language else ""
        return f'<div class="fd-block">{title}<pre><code{language}>{_e(block.source)}</code></pre></div>'
    if isinstance(block, Placeholder):
        title = f"<strong>{_e(block.title)}</strong><br>" if block.title else ""
        return f'<div class="fd-block fd-placeholder">{title}{_e(block.reason)}</div>'
    if isinstance(block, Section):
        return _section(block, level, groups)
    return ""


def _blocks(blocks: list[Block], level: int, groups: dict[str, CompactGroup]) -> str:
    def row_kind(block):
        if group := groups.get(getattr(block, "node", None)):
            return group
        if isinstance(block, KPI):
            return "kpi"
        return None

    parts = []
    for kind, group in itertools.groupby(blocks, key=row_kind):
        if isinstance(kind, CompactGroup):
            tiles = []
            for _, tile in itertools.groupby(group, key=lambda b: b.node):
                content = "".join(_block(b, level, groups) for b in tile)
                tiles.append(f"<div>{content}</div>")
            parts.append(
                f'<div class="fd-compact"><div class="fd-group-{kind.index}">{"".join(tiles)}</div></div>'
            )
        elif kind == "kpi":
            parts.append(f'<div class="fd-kpis">{"".join(_kpi(k) for k in group)}</div>')
        else:
            parts.extend(_block(block, level, groups) for block in group)
    return "\n".join(p for p in parts if p)


def _section(section: Section, level: int, groups: dict[str, CompactGroup]) -> str:
    classes = "fd-section fd-page-break" if section.page_break_before else "fd-section"
    tag = f"h{min(level + 1, 4)}"
    title = f"<{tag}>{_e(section.title)}</{tag}>" if section.title else ""
    return f'<section class="{classes}">{title}\n{_blocks(section.blocks, level + 1, groups)}</section>'


def provenance_html(document: ExportDocument) -> str:
    """Return the provenance line and list under the title."""
    p = document.provenance
    rows = [(label, value) for label, value in p.filters]
    rows += [(name, value) for name, value in p.parameters]
    details = ""
    if rows:
        details = "<dl>" + "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows) + "</dl>"
    source = f" from the dashboard {_e(p.dashboard)}" if p.dashboard != document.title else ""
    generator = f" by {_e(p.generator)}" if p.generator else ""
    return (
        f'<div class="fd-provenance">Generated {_e(p.generated_text)}{source}{generator}. '
        f"Values are as they were then.{details}</div>"
    )


def _compact_css(group: CompactGroup) -> str:
    """Match TileGrid's compactRows at each width of the reading column."""
    selector = f".fd-group-{group.index}"
    gap = TILE_GUTTER
    rules = []
    # Report blocks span the reading column. Saved dashboard percentages
    # determine which tiles share a row, not how wide the report draws them.
    columns = math.ceil((WIDTH["reading"] + gap) / (group.maximum + gap))
    for n in range(1, columns + 1):
        lower = max(group.maximum, (n - 1) * (group.maximum + gap) - gap)
        minimum = n * (group.minimum + gap) - gap
        # Counting from the end starts each full line in column one, so
        # only the first line can be short.
        rules.append(f"""
@container (width > {lower:g}px) and (width >= {minimum}px) {{
  {selector} {{
    grid-template-columns: repeat({n}, minmax(0, {group.maximum}px));
    justify-content: space-between;
  }}
  {selector} > * {{ grid-column: auto; }}
  {selector} > :where(:nth-last-child({n}n)) {{ grid-column: 1; }}
}}""")
    return "".join(rules)


def write_html(document: ExportDocument) -> str:
    """Return *document* as one self-contained HTML page, with a print stylesheet."""
    body = _blocks(document.blocks, 1, document.compact_groups)
    styles = STYLESHEET
    if document.compact_groups:
        css = "".join(
            _compact_css(group) for group in dict.fromkeys(document.compact_groups.values())
        )
        styles += f"@media screen {{{css}}}"
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta name="generator" content="{_e(document.provenance.generator)}">\n'
        f"<title>{_e(document.title)}</title>\n<style>{styles}</style>\n</head>\n"
        f'<body>\n<main>\n<h1 class="fd-title">{_e(document.title)}</h1>\n'
        f"{provenance_html(document)}\n{body}\n</main>\n</body>\n</html>\n"
    )
