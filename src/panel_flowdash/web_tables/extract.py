"""Turn static pages and their data downloads into ranked, portable snapshots."""

import csv
import datetime as dt
import json
import re
from io import BytesIO, StringIO
from posixpath import basename
from urllib.parse import urljoin, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import pandas as pd
from lxml import etree, html

from . import TableResult, preview_json
from .fetch import MAX_BYTES, file_kind

MAX_CELLS = 250_000
# Cells may repeat one long string (an XLSX shared string, a Parquet dictionary entry), which
# costs nothing until each cell is copied, so the text they decode to is bounded on its own.
MAX_DECODED_BYTES = 4 * MAX_BYTES


def _text(nodes):
    return " ".join(nodes[0].text_content().split())[:200] if nodes else ""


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
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException

        try:
            book = load_workbook(BytesIO(body), read_only=True, data_only=True, keep_links=False)
        except InvalidFileException as exc:
            raise ValueError("Invalid workbook") from exc
        try:
            if not book.worksheets:
                raise ValueError("No worksheets")
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = []
            width = 0
            decoded = 0
            for row in sheet.values:
                width = max(width, len(row))
                if width > 256 or width * len(rows) > MAX_CELLS:
                    raise ValueError("Workbook too large")
                decoded += sum(len(cell) for cell in row if isinstance(cell, str))
                if decoded > MAX_DECODED_BYTES:
                    raise ValueError("Workbook too large")
                rows.append(row)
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


def _table(table):
    rows = table.xpath(".//tr")
    if (
        len(rows) < 3
        or not table.xpath(".//th")
        or table.xpath(".//table")
        or table.get("role") in ("presentation", "navigation")
        or len(table.xpath(".//td[.//a]")) > len(table.xpath(".//td")) * 0.8
    ):
        return None
    # Bound expansion before read_html allocates the rectangular result.
    widths = [0] * len(rows)
    expanded = 0
    for i, row in enumerate(rows):
        for cell in row.xpath("./th|./td"):
            height, width = int(cell.get("rowspan", 1)), int(cell.get("colspan", 1))
            if not 1 <= height <= len(rows) - i or not 1 <= width <= 256:
                return None
            expanded += height * width * max(1, len(cell.text_content()))
            if expanded > MAX_BYTES:
                return None
            for n in range(i, i + height):
                widths[n] += width
                if widths[n] > 256 or widths[n] * len(rows) > MAX_CELLS:
                    return None
    return pd.read_html(StringIO(html.tostring(table, encoding="unicode")), flavor="lxml")[0]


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
    root = html.fromstring(body.decode("utf-8", "replace"))
    for node in root.xpath('//script|//style|//sup[@class="reference"]|//span[@class="sortkey"]'):
        node.drop_tree()
    licence = root.xpath('//*[@rel="license"]/@href|//meta[@name="license"]/@content')
    source.update(title=_text(root.xpath("//title")), licence=licence[0][:300] if licence else "")
    for i, table in enumerate(root.xpath("//table")[:40]):
        heading = _text(
            table.xpath("preceding::*[self::h1 or self::h2 or self::h3 or self::h4][1]")
        )
        info = dict(source, index=i, caption=_text(table.xpath("caption")))
        try:
            candidate = _candidate(_table(table), info, query, heading)
        except (ValueError, IndexError, etree.ParserError):
            continue
        if candidate:
            yield candidate
    if links is not None:
        seen = set()
        for anchor in root.xpath("//a[@href]"):
            if len(links) >= 10:
                break
            href = anchor.get("href")
            path = urlsplit(href).path
            if href not in seen and file_kind(path):
                seen.add(href)
                description = _text([anchor]) or basename(path)[:200]
                links.append((urljoin(url, href), dict(source, description=description)))
