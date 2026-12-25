"""The content of an export: plain data built once from a report and handed to every writer."""

from __future__ import annotations

import base64
import datetime as dt
import typing as t
from dataclasses import asdict, dataclass, field, fields

from panel_flowdash.report import CompactGroup


@dataclass
class Heading:
    """A heading, level 1 to 3 below the document's title."""

    text: str
    level: int = 1
    node: str | None = None


@dataclass
class Text:
    """Prose as Markdown, raw HTML shown as text."""

    markdown: str
    node: str | None = None


@dataclass
class KPI:
    """A headline number: its label, the value as text and a muted line after it."""

    label: str
    value: str
    detail: str = ""
    node: str | None = None


@dataclass
class Chart:
    """A chart as an image: SVG markup, PNG bytes or both."""

    svg: str | None = None
    png: bytes | None = None
    title: str = ""
    caption: str = ""
    node: str | None = None


@dataclass
class Table:
    """The first rows of a table as text, and how many rows it has in all."""

    columns: list[str]
    rows: list[list[str]]
    total_rows: int
    caption: str = ""
    node: str | None = None


@dataclass
class Image:
    """An image, embedded as bytes of a *mime* type, or linked by an http(s) *url*."""

    data: bytes | None = None
    mime: str = "image/png"
    url: str | None = None
    alt: str = ""
    caption: str = ""
    node: str | None = None


@dataclass
class Code:
    """Source code, e.g. a node's SQL, shown verbatim."""

    source: str
    language: str = ""
    title: str = ""
    node: str | None = None


@dataclass
class Placeholder:
    """Something the export leaves out, and why: a restricted node or a question not answered yet."""

    reason: str
    title: str = ""
    node: str | None = None


@dataclass
class Section:
    """A titled run of blocks: a heading of the report and what follows it, a group or a question."""

    title: str
    blocks: list[Block] = field(default_factory=list)
    level: int = 1
    page_break_before: bool = False


Block = Heading | Text | KPI | Chart | Table | Image | Code | Placeholder | Section

BLOCK_TYPES: tuple[type, ...] = (
    Heading,
    Text,
    KPI,
    Chart,
    Table,
    Image,
    Code,
    Placeholder,
    Section,
)


@dataclass
class Provenance:
    """Where an export came from: the dashboard, when, and the values it was computed with.

    Attributes
    ----------
    dashboard
        The dashboard's title.
    generated_at
        When the export was built, in UTC.
    generator
        The package and version that built it, e.g. ``panel-flowdash 0.1.0``.
    parameters
        ``(name, value)`` of the dashboard's parameters, values as text.
    filters
        ``(label, value)`` of the controls and global filters applied, values as text.
    """

    dashboard: str
    generated_at: dt.datetime
    generator: str = ""
    parameters: list[tuple[str, str]] = field(default_factory=list)
    filters: list[tuple[str, str]] = field(default_factory=list)

    @property
    def generated_text(self) -> str:
        """The generation time as a reader sees it, e.g. ``2026-11-22 10:30 UTC``."""
        return self.generated_at.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


@dataclass
class ExportDocument:
    """A report as plain data: its title, provenance and blocks, which every writer reads."""

    title: str
    provenance: Provenance
    blocks: list[Block] = field(default_factory=list)
    compact_groups: dict[str, CompactGroup] = field(default_factory=dict)

    def walk(self) -> t.Iterator[Block]:
        """Yield every block, those in sections included, in document order."""

        def walk(blocks):
            for block in blocks:
                yield block
                if isinstance(block, Section):
                    yield from walk(block.blocks)

        return walk(self.blocks)

    def to_dict(self) -> dict[str, t.Any]:
        """Return the document as JSON-serializable data, bytes as base64 and each block with its ``type``."""
        data = {
            "title": self.title,
            "provenance": {
                **asdict(self.provenance),
                "generated_at": self.provenance.generated_at.isoformat(),
            },
            "blocks": [_block_dict(block) for block in self.blocks],
        }
        if self.compact_groups:
            data["compact_groups"] = {k: asdict(v) for k, v in self.compact_groups.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict[str, t.Any]) -> ExportDocument:
        """Rebuild an :class:`ExportDocument` from the mapping :meth:`to_dict` produced."""
        prov = data["provenance"]
        provenance = Provenance(
            dashboard=prov["dashboard"],
            generated_at=dt.datetime.fromisoformat(prov["generated_at"]),
            generator=prov.get("generator", ""),
            parameters=[tuple(pair) for pair in prov.get("parameters", ())],
            filters=[tuple(pair) for pair in prov.get("filters", ())],
        )
        blocks = [_block_from_dict(block) for block in data.get("blocks", ())]
        compact_groups = {k: CompactGroup(**v) for k, v in data.get("compact_groups", {}).items()}
        return cls(
            title=data["title"],
            provenance=provenance,
            blocks=blocks,
            compact_groups=compact_groups,
        )


_BLOCK_BY_NAME: dict[str, type] = {cls.__name__: cls for cls in BLOCK_TYPES}


def _block_from_dict(data: dict[str, t.Any]) -> Block:
    kind = data.get("type")
    cls = _BLOCK_BY_NAME.get(kind)
    if cls is None:
        raise ValueError(f"Unknown export block type: {kind!r}")
    kwargs: dict[str, t.Any] = {}
    for f in fields(cls):
        if f.name not in data:
            continue
        value = data[f.name]
        if f.name == "blocks":
            value = [_block_from_dict(child) for child in value]
        elif (
            (cls is Chart and f.name == "png") or (cls is Image and f.name == "data")
        ) and isinstance(value, str):
            value = base64.b64decode(value)
        kwargs[f.name] = value
    return cls(**kwargs)


def _block_dict(block: Block) -> dict[str, t.Any]:
    data: dict[str, t.Any] = {"type": type(block).__name__}
    for f in fields(block):
        value = getattr(block, f.name)
        if isinstance(block, Heading) and f.name == "node" and value is None:
            continue
        if isinstance(value, bytes):
            value = base64.b64encode(value).decode("ascii")
        elif f.name == "blocks":
            value = [_block_dict(child) for child in value]
        data[f.name] = value
    return data


__all__ = [
    "BLOCK_TYPES",
    "KPI",
    "Block",
    "Chart",
    "Code",
    "ExportDocument",
    "Heading",
    "Image",
    "Placeholder",
    "Provenance",
    "Section",
    "Table",
    "Text",
]
