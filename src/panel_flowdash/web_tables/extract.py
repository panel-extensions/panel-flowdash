"""Turn static pages and their data downloads into ranked, portable snapshots."""

import csv
import datetime as dt
import json
import re
from html.parser import HTMLParser
from io import BytesIO, StringIO
from posixpath import basename
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import pandas as pd

from panel_flowdash._threads import import_without_extensions

from . import TableResult, preview_json
from .fetch import MAX_BYTES, file_kind

MAX_CELLS = 250_000
# Cells may repeat one long string (an XLSX shared string, a Parquet dictionary entry), which
# costs nothing until each cell is copied, so the text they decode to is bounded on its own.
MAX_DECODED_BYTES = 4 * MAX_BYTES

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "command",
        "embed",
        "hr",
        "img",
        "input",
        "keygen",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4"})
_ALL_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_TABLE_SECTION_TAGS = frozenset({"thead", "tbody", "tfoot"})
_CELL_TAGS = frozenset({"td", "th"})
_WHITESPACE = re.compile(r"\s+")


def _norm_text(parts):
    return " ".join("".join(parts).split())[:200]


def _is_hidden(attrs):
    style = attrs.get("style")
    return bool(style and "display:none" in style.replace(" ", "").lower())


class _HtmlCell:
    __slots__ = ("colspan", "has_link", "parts", "rowspan", "tag")

    def __init__(self, tag, rowspan, colspan):
        self.tag = tag
        self.parts = []
        self.rowspan = rowspan
        self.colspan = colspan
        self.has_link = False


class _HtmlRow:
    __slots__ = ("cells", "hidden", "section")

    def __init__(self, section, hidden=False):
        self.section = section
        self.cells = []
        self.hidden = hidden


class _HtmlTable:
    __slots__ = (
        "caption_parts",
        "cell",
        "has_caption",
        "has_nested_table",
        "has_th",
        "heading",
        "hidden",
        "in_caption",
        "index",
        "role",
        "row",
        "rows",
        "section",
        "td_count",
        "td_with_link_count",
    )

    def __init__(self, index, role, hidden, heading):
        self.index = index
        self.role = role
        self.hidden = hidden
        self.heading = heading
        self.caption_parts = []
        self.has_caption = False
        self.has_nested_table = False
        self.has_th = False
        self.td_count = 0
        self.td_with_link_count = 0
        self.rows = []
        self.section = "table"
        self.row = None
        self.cell = None
        self.in_caption = False


class _PageParser(HTMLParser):
    """Single-pass stdlib HTML parser extracting title, licence, tables and data links."""

    def __init__(self, *, collect_links=False):
        super().__init__(convert_charrefs=True)
        self._collect_links = collect_links
        self._stack = []
        self._skip_count = 0
        self.title = None
        self._in_title = False
        self._title_parts = []
        self.licence = None
        self._heading_tag = None
        self._heading_parts = []
        self._last_heading = ""
        self._table_stack = []
        self._table_count = 0
        self.tables = []
        self._anchor_href = None
        self._anchor_parts = []
        self.anchors = []

    def _pop_one(self):
        tag, skipped = self._stack.pop()
        if skipped:
            self._skip_count -= 1
        if tag == "title" and self._in_title:
            self._in_title = False
            if self.title is None:
                self.title = _norm_text(self._title_parts)
            self._title_parts.clear()
        elif self._heading_tag == tag:
            self._last_heading = _norm_text(self._heading_parts)
            self._heading_tag = None
            self._heading_parts.clear()
        elif tag == "a" and self._anchor_href is not None:
            self.anchors.append((self._anchor_href, _norm_text(self._anchor_parts)))
            self._anchor_href = None
            self._anchor_parts.clear()
        elif self._table_stack:
            tbl = self._table_stack[-1]
            if tag == "table":
                self._table_stack.pop()
            elif tag == "caption" and tbl.in_caption:
                tbl.in_caption = False
            elif tag in _TABLE_SECTION_TAGS and tbl.section == tag:
                tbl.section = "table"
                tbl.row = None
                tbl.cell = None
            elif tag == "tr":
                tbl.row = None
                tbl.cell = None
            elif tag in _CELL_TAGS:
                tbl.cell = None

    def _close_until(self, stop_tags, *, barrier=frozenset()):
        for idx in range(len(self._stack) - 1, -1, -1):
            t = self._stack[idx][0]
            if t in stop_tags:
                while len(self._stack) > idx:
                    self._pop_one()
                return True
            if t in barrier:
                return False
        return False

    def handle_starttag(self, tag, attrs_list):
        attrs = dict(attrs_list)
        void = tag in _VOID_TAGS

        # Auto-close elements whose HTML end tags are optional, even if an inline
        # skipped tag (such as <sup class="reference"> or <span class="sortkey">)
        # was left unclosed inside the previous cell or row.
        if tag in _CELL_TAGS:
            self._close_until(_CELL_TAGS, barrier=frozenset({"tr", "table"}))
        elif tag == "tr":
            self._close_until(frozenset({"tr", "caption"}), barrier=frozenset({"table"}))
        elif tag in _TABLE_SECTION_TAGS or tag == "caption":
            self._close_until(
                _TABLE_SECTION_TAGS | {"tr", "caption"}, barrier=frozenset({"table"})
            )
        elif self._skip_count == 0:
            if tag in _ALL_HEADINGS and self._heading_tag is not None:
                self._close_until(_ALL_HEADINGS, barrier=frozenset({"table"}))
            elif tag == "a" and self._anchor_href is not None:
                self._close_until(frozenset({"a"}), barrier=frozenset({"table"}))

        skip_here = (
            tag in ("script", "style")
            or (tag == "sup" and attrs.get("class") == "reference")
            or (tag == "span" and attrs.get("class") == "sortkey")
            or (bool(self._table_stack) and tag != "table" and _is_hidden(attrs))
        )

        if self._skip_count == 0 and not skip_here:
            if self.licence is None:
                if attrs.get("rel") == "license" and attrs.get("href") is not None:
                    self.licence = attrs["href"][:300]
                elif (
                    tag == "meta"
                    and attrs.get("name") == "license"
                    and attrs.get("content") is not None
                ):
                    self.licence = attrs["content"][:300]

            if tag == "title" and self.title is None and not self._in_title:
                self._in_title = True
                self._title_parts.clear()
            elif tag in _HEADING_TAGS:
                self._heading_tag = tag
                self._heading_parts.clear()
            elif tag == "table":
                for outer in self._table_stack:
                    outer.has_nested_table = True
                idx = self._table_count
                self._table_count += 1
                tbl = _HtmlTable(
                    index=idx,
                    role=attrs.get("role") or "",
                    hidden=_is_hidden(attrs),
                    heading=self._last_heading,
                )
                self._table_stack.append(tbl)
                if idx < 40:
                    self.tables.append(tbl)
            elif tag == "a":
                if self._table_stack:
                    cell = self._table_stack[-1].cell
                    if cell is not None and cell.tag == "td" and not cell.has_link:
                        cell.has_link = True
                        self._table_stack[-1].td_with_link_count += 1
                if self._collect_links and attrs.get("href") is not None:
                    self._anchor_href = attrs["href"]
                    self._anchor_parts.clear()
            elif tag == "br":
                if self._table_stack and self._table_stack[-1].cell is not None:
                    self._table_stack[-1].cell.parts.append("\n")
            elif self._table_stack:
                tbl = self._table_stack[-1]
                if tag == "caption" and tbl.row is None and not tbl.has_caption:
                    tbl.has_caption = True
                    tbl.in_caption = True
                elif tag in _TABLE_SECTION_TAGS:
                    tbl.section = tag
                    tbl.row = None
                    tbl.cell = None
                elif tag == "tr":
                    tbl.row = _HtmlRow(tbl.section)
                    tbl.rows.append(tbl.row)
                    tbl.cell = None
                elif tag in _CELL_TAGS:
                    if tbl.row is None:
                        tbl.row = _HtmlRow(tbl.section)
                        tbl.rows.append(tbl.row)
                    cell = _HtmlCell(tag, attrs.get("rowspan"), attrs.get("colspan"))
                    tbl.row.cells.append(cell)
                    tbl.cell = cell
                    if tag == "th":
                        tbl.has_th = True
                    else:
                        tbl.td_count += 1
        elif self._skip_count == 0 and skip_here and self._table_stack:
            tbl = self._table_stack[-1]
            if tag == "tr" and _is_hidden(attrs):
                row = _HtmlRow(tbl.section, hidden=True)
                tbl.rows.append(row)
                tbl.row = row
                tbl.cell = None

        if not void:
            self._stack.append((tag, skip_here))
            if skip_here:
                self._skip_count += 1

    def handle_startendtag(self, tag, attrs_list):
        self.handle_starttag(tag, attrs_list)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in _VOID_TAGS:
            return
        if tag == "table":
            self._close_until(frozenset({"table"}))
        else:
            self._close_until(frozenset({tag}), barrier=frozenset({"table"}))

    def handle_data(self, data):
        if self._skip_count > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
        if self._heading_tag is not None:
            self._heading_parts.append(data)
        if self._anchor_href is not None:
            self._anchor_parts.append(data)
        if self._table_stack:
            tbl = self._table_stack[-1]
            if tbl.in_caption:
                tbl.caption_parts.append(data)
            elif tbl.cell is not None:
                tbl.cell.parts.append(data)

    def close(self):
        super().close()
        while self._stack:
            self._pop_one()


def _clean(frame):
    names = []
    for i, column in enumerate(frame):
        parts = column if isinstance(column, tuple) else (column,)
        name = " ".join(
            dict.fromkeys(
                str(p) for p in parts if not pd.isna(p) and not str(p).startswith("Unnamed:")
            )
        )
        name = re.sub(r"\[(?:\d+|[a-z])\]", "", name).strip() or f"Column {i + 1}"
        values = frame.iloc[:, i]
        if values.dtype == object and any(isinstance(v, (list, dict)) for v in values):
            raise ValueError("Expected scalar cells")
        if pd.api.types.is_string_dtype(values.dtype) or values.dtype == object:
            text = (
                values.astype("string")
                .str.strip()
                .str.replace(r"(?:\s*\[(?:\d+|[a-z])\])+$", "", regex=True)
            )
            text = text.str.replace(r"(?<=\d)[,\u00a0\u202f](?=\d{3}\b)", "", regex=True)
            units = text.dropna().str.extract(r"^(-?\d+(?:\.\d+)?)\s*(%|kg|km²?|m²?|°C|USD|EUR)$")
            if not units.empty and units[1].notna().all() and units[1].nunique() == 1:
                name += f" ({units[1].iloc[0]})"
                text = units[0].reindex(frame.index)
            numeric = pd.to_numeric(text, errors="coerce")
            if numeric.notna().any() and numeric.count() == values.count():
                text = numeric
            elif text.dropna().str.fullmatch(r"\d{4}-\d\d-\d\d").all() and values.count():
                dates = pd.to_datetime(text, errors="coerce")
                if dates.count() == values.count():
                    text = dates
            frame.isetitem(i, text)
        base = name
        n = 1
        while name in names:
            n += 1
            name = f"{base} {n}"
        names.append(name)
    frame.columns = names
    return frame


def _download(kind, body):
    if kind in ("csv", "tsv"):
        data = StringIO(body.decode("utf-8-sig"))
        delim = "," if kind == "csv" else "\t"
        rows = csv.reader(data, delimiter=delim)
        width = len(next(rows, []))
        if width > 256 or any(
            len(row) > width or i * width > MAX_CELLS for i, row in enumerate(rows, 1)
        ):
            raise ValueError("Invalid dimensions")
        data.seek(0)
        return pd.read_csv(data, sep=delim)
    if kind == "json":
        rows = json.loads(body)
        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            keys = set().union(*rows)
            if len(keys) > 256 or len(keys) * len(rows) > MAX_CELLS:
                raise ValueError("Too many cells")
        elif not (
            isinstance(rows, dict)
            and len(rows) <= 256
            and all(
                isinstance(col, list) and len(col) * len(rows) <= MAX_CELLS
                for col in rows.values()
            )
        ):
            raise ValueError("Expected flat JSON records or columns")
        return pd.DataFrame(rows)
    if kind == "xlsx":
        try:
            with ZipFile(BytesIO(body)) as archive:
                members = archive.infolist()
        except BadZipFile as exc:
            raise ValueError("Invalid workbook") from exc
        # A workbook only stores or deflates its parts; Python's zipfile stops those at the
        # size a member declares, but decompresses others past it.
        if any(item.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for item in members):
            raise ValueError("Invalid workbook")
        if sum(item.file_size for item in members) > 4 * MAX_BYTES:
            raise ValueError("Workbook too large")
        openpyxl = import_without_extensions("openpyxl", ("lxml",))
        from openpyxl.utils.exceptions import InvalidFileException

        try:
            book = openpyxl.load_workbook(
                BytesIO(body), read_only=True, data_only=True, keep_links=False
            )
        except (InvalidFileException, ParseError) as exc:
            raise ValueError("Invalid workbook") from exc
        except SyntaxError as exc:
            if type(exc).__module__.startswith("lxml."):
                raise ValueError("Invalid workbook") from exc
            raise
        try:
            if not book.worksheets:
                raise ValueError("No worksheets")
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = []
            width = 0
            decoded = 0
            try:
                for row in sheet.values:
                    width = max(width, len(row))
                    if width > 256 or width * len(rows) > MAX_CELLS:
                        raise ValueError("Workbook too large")
                    decoded += sum(len(cell) for cell in row if isinstance(cell, str))
                    if decoded > MAX_DECODED_BYTES:
                        raise ValueError("Workbook too large")
                    rows.append(row)
            except ParseError as exc:
                raise ValueError("Invalid workbook") from exc
            except SyntaxError as exc:
                if type(exc).__module__.startswith("lxml."):
                    raise ValueError("Invalid workbook") from exc
                raise
            if not rows:
                raise ValueError("Empty workbook")
            rows = [row + (None,) * (width - len(row)) for row in rows]
            return pd.DataFrame(rows[1:], columns=rows[0])
        finally:
            book.close()
    import pyarrow as pa
    import pyarrow.parquet as pq

    file = pq.ParquetFile(BytesIO(body), arrow_extensions_enabled=False)
    meta = file.metadata
    if (
        meta.num_columns > 256
        or meta.num_rows * meta.num_columns > MAX_CELLS
        or sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups))
        > 4 * MAX_BYTES
    ):
        raise ValueError("Parquet file too large")
    schema = file.schema_arrow
    if any(pa.types.is_nested(field.type) for field in schema):
        raise ValueError("Expected a flat Parquet table")
    # pyarrow reads a fixed size column at its full width even when it is dictionary-encoded.
    fixed = sum(
        field.type.byte_width for field in schema if pa.types.is_fixed_size_binary(field.type)
    )
    if fixed * meta.num_rows > MAX_DECODED_BYTES:
        raise ValueError("Parquet file too large")
    # The footer's sizes are the file's own claims, and a dictionary-encoded column decodes
    # every cell to a copy of its entry, so text is read as dictionaries and what it would
    # decode to is counted before it is.
    text = [field.name for field in schema if _is_text(field.type)]
    file = pq.ParquetFile(BytesIO(body), arrow_extensions_enabled=False, read_dictionary=text)
    groups = []
    decoded = 0
    for i in range(meta.num_row_groups):
        group = file.read_row_group(i, use_threads=False)
        decoded += sum(_decoded_size(chunk) for column in group.columns for chunk in column.chunks)
        if decoded > MAX_DECODED_BYTES:
            raise ValueError("Parquet file too large")
        groups.append(group)
    if not groups:
        return schema.empty_table().to_pandas(ignore_metadata=True)
    table = pa.concat_tables(groups)
    table = table.cast(
        pa.schema([field.with_type(_decoded_type(field.type)) for field in table.schema])
    )
    return table.to_pandas(ignore_metadata=True)


def _is_text(type_):
    import pyarrow as pa

    return (
        pa.types.is_string(type_)
        or pa.types.is_large_string(type_)
        or pa.types.is_binary(type_)
        or pa.types.is_large_binary(type_)
        or pa.types.is_string_view(type_)
        or pa.types.is_binary_view(type_)
    )


def _decoded_type(type_):
    import pyarrow as pa

    return type_.value_type if pa.types.is_dictionary(type_) else type_


def _decoded_size(chunk):
    """Return the bytes *chunk* holds once a dictionary column is decoded."""
    import pyarrow as pa
    import pyarrow.compute as pc

    if not pa.types.is_dictionary(chunk.type):
        return chunk.nbytes
    lengths = pc.binary_length(chunk.dictionary).take(chunk.indices)
    return (pc.sum(lengths).as_py() or 0) + chunk.indices.nbytes + 8 * len(chunk)


def _expand_rows(rows, remainder=None, overflow=True):
    all_texts = []
    remainder = list(remainder) if remainder else []
    for row in rows:
        texts = []
        next_remainder = []
        index = 0
        for cell in row.cells:
            while remainder and remainder[0][0] <= index:
                prev_i, prev_text, prev_rowspan = remainder.pop(0)
                texts.append(prev_text)
                if prev_rowspan > 1:
                    next_remainder.append((prev_i, prev_text, prev_rowspan - 1))
                index += 1
            text = _WHITESPACE.sub(" ", "".join(cell.parts).strip())
            rowspan = int(cell.rowspan) if cell.rowspan is not None else 1
            colspan = int(cell.colspan) if cell.colspan is not None else 1
            for _ in range(colspan):
                texts.append(text)
                if rowspan > 1:
                    next_remainder.append((index, text, rowspan - 1))
                index += 1
        for prev_i, prev_text, prev_rowspan in remainder:
            texts.append(prev_text)
            if prev_rowspan > 1:
                next_remainder.append((prev_i, prev_text, prev_rowspan - 1))
        all_texts.append(texts)
        remainder = next_remainder
    if not overflow:
        while remainder:
            next_remainder = []
            texts = []
            for prev_i, prev_text, prev_rowspan in remainder:
                texts.append(prev_text)
                if prev_rowspan > 1:
                    next_remainder.append((prev_i, prev_text, prev_rowspan - 1))
            all_texts.append(texts)
            remainder = next_remainder
    return all_texts, remainder


def _table(table):
    rows = table.rows
    if (
        table.hidden
        or len(rows) < 3
        or not table.has_th
        or table.has_nested_table
        or table.role in ("presentation", "navigation")
        or table.td_with_link_count > table.td_count * 0.8
    ):
        return None
    # Bound expansion before allocating the rectangular result.
    widths = [0] * len(rows)
    expanded = 0
    for i, row in enumerate(rows):
        for cell in row.cells:
            height = int(cell.rowspan) if cell.rowspan is not None else 1
            width = int(cell.colspan) if cell.colspan is not None else 1
            if not 1 <= height <= len(rows) - i or not 1 <= width <= 256:
                return None
            text_len = sum(len(part) for part in cell.parts)
            expanded += height * width * max(1, text_len)
            if expanded > MAX_BYTES:
                return None
            for n in range(i, i + height):
                widths[n] += width
                if widths[n] > 256 or widths[n] * len(rows) > MAX_CELLS:
                    return None
    visible = [r for r in rows if not r.hidden]
    header_rows = [r for r in visible if r.section == "thead"]
    body_rows = [r for r in visible if r.section == "tbody"] + [
        r for r in visible if r.section == "table"
    ]
    footer_rows = [r for r in visible if r.section == "tfoot"]
    if not header_rows:
        while body_rows and all(c.tag == "th" for c in body_rows[0].cells):
            header_rows.append(body_rows.pop(0))
    header, rem = _expand_rows(header_rows)
    body, rem = _expand_rows(body_rows, remainder=rem, overflow=bool(footer_rows))
    footer, _ = _expand_rows(footer_rows, remainder=rem, overflow=False)
    col_header = None
    if header:
        body = header + body
        if len(header) == 1:
            col_header = 0
        else:
            col_header = [i for i, r in enumerate(header) if any(text for text in r)] or None
    if footer:
        body = body + footer
    if not body:
        return None
    width = max((len(r) for r in body), default=0)
    if width == 0:
        return None
    padded = [r + [""] * (width - len(r)) for r in body]
    buf = StringIO()
    csv.writer(buf).writerows(padded)
    buf.seek(0)
    try:
        return pd.read_csv(buf, header=col_header, thousands=",")
    except pd.errors.EmptyDataError:
        return None


def _preview(frame, snapshot):
    # Use the same ISO dates, nulls and float precision as the saved JSON.
    sample = frame.iloc[:5, :12]
    rows = json.loads(sample.to_json(orient="values", date_format="iso", double_precision=15))
    clipped = [[v[:120] if isinstance(v, str) else v for v in row] for row in rows]
    types = {name: snapshot["types"][name] for name in sample}
    # Count escaped text, including column names and dtypes. Keep complete columns.
    while types and len(preview_json([types, clipped])) > 2048:
        if len(types) == 1 and len(clipped) > 1:
            clipped.pop()
        else:
            types.popitem()
            for row in clipped:
                row.pop()
    if not types:
        clipped.clear()
    omissions = []
    for count, what in (
        (len(frame) - len(clipped), "row"),
        (len(frame.columns) - len(types), "column"),
    ):
        if count:
            omissions.append(f"{count} {what}{'s' if count != 1 else ''} omitted")
    if any(row != original[: len(types)] for row, original in zip(clipped, rows, strict=False)):
        omissions.append("cells truncated")
    return TableResult(snapshot, types, clipped, ", ".join(omissions))


def _candidate(frame, source, query, heading=""):
    if frame is None or frame.empty or frame.size > MAX_CELLS or len(frame.columns) > 256:
        return None
    frame = _clean(frame)
    if any(len(name) > 256 for name in frame):
        return None
    data = frame.to_json(orient="split", index=False, date_format="iso", double_precision=15)
    if len(data) > MAX_BYTES:
        return None
    description = (
        source["caption"]
        or heading
        or source.get("description")
        or source["title"]
        or source["url"]
    )
    words = set(re.findall(r"\w+", query.casefold()))
    context = " ".join([description, heading, *frame.columns]).casefold()
    score = 3 * len(words.intersection(re.findall(r"\w+", context)))
    score += (
        len(frame.select_dtypes("number").columns) / len(frame.columns)
        + min(frame.size, 1000) / 1000
    )
    snapshot = dict(
        source,
        description=description,
        retrieved=dt.datetime.now(dt.UTC).isoformat(),
        shape=list(frame.shape),
        types=frame.dtypes.astype(str).to_dict(),
        data=data,
    )
    return score, _preview(frame, snapshot)


def extract(fetcher, target, query, *, links=None, parent=None):
    """Yield scored snapshots and queue linked datasets for separate checked requests."""
    url, kind, body = fetcher.fetch(target)
    source = dict(url=url, page=url, title="", caption="", licence="", index=None)
    if kind != "html":
        if parent:
            source.update(parent, url=url)
        if candidate := _candidate(_download(kind, body), source, query):
            yield candidate
        return
    if parent:
        return
    parser = _PageParser(collect_links=links is not None)
    parser.feed(body.decode("utf-8", "replace"))
    parser.close()
    source.update(title=parser.title or "", licence=parser.licence or "")
    for table in parser.tables:
        info = dict(source, index=table.index, caption=_norm_text(table.caption_parts))
        try:
            candidate = _candidate(_table(table), info, query, table.heading)
        except (ValueError, IndexError):
            continue
        if candidate:
            yield candidate
    if links is not None:
        seen = set()
        for href, text in parser.anchors:
            if len(links) >= 10:
                break
            path = urlsplit(href).path
            if href not in seen and file_kind(path):
                seen.add(href)
                description = text or basename(path)[:200]
                links.append((urljoin(url, href), dict(source, description=description)))
