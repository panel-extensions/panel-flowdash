"""A type icon beside every column name FlowDash lists.

:func:`column_type` reads the type of a column from whatever describes it,
a pandas, NumPy, Polars or Narwhals dtype, a :class:`~panel_flowdash.queryable.ColumnMeta`
or its kind, a DuckDB or SQLite type name, a Lumen JSON schema or the short
names :class:`~panel_flowdash.config_choices.Choices` carries, and returns one
of a few column types, each with a Material icon and a name for its tooltip.

Selects and menus show the icon through panel-material-ui's
``:material/<icon>:`` tokens in an option's label (:func:`column_label`);
elsewhere :func:`column_icon_html` renders it as HTML with a tooltip. A column
whose type is unknown gets no icon: a question mark says nothing about it.
"""

from __future__ import annotations

import datetime as dt
import html
import re
import typing as t
from collections.abc import Mapping

ColumnType = t.Literal[
    "number",
    "text",
    "categorical",
    "boolean",
    "date",
    "datetime",
    "time",
    "duration",
    "geometry",
    "list",
    "struct",
    "unknown",
]

#: The Material icon and the name shown for each column type.
COLUMN_TYPES: Mapping[ColumnType, tuple[str, str]] = {
    "number": ("numbers", "Number"),
    "text": ("text_fields", "Text"),
    "categorical": ("category", "Category"),
    "boolean": ("toggle_on", "Boolean"),
    "date": ("calendar_today", "Date"),
    "datetime": ("event", "Date and time"),
    "time": ("schedule", "Time"),
    "duration": ("timer", "Duration"),
    "geometry": ("public", "Geometry"),
    "list": ("data_array", "List"),
    "struct": ("data_object", "Struct"),
    "unknown": ("help_outline", "Unknown type"),
}

# The icon tokens name a colour MUI's Icon has no style for, so it only gets the
# class ``MuiIcon-colorFdmuted``, which COLUMN_ICON_CSS mutes.
_TOKEN_COLOR = "fdmuted"

#: Mutes the icons of column labels: add it to the stylesheets of a widget showing them.
COLUMN_ICON_CSS = """
.MuiIcon-colorFdmuted, .fd-column-icon {
  color: var(--mui-palette-text-secondary, rgba(127, 127, 127, 0.95));
}
/* In a widget's label the icon and name are an inline-flex box, whose baseline is the
   icon's, so the colon after it and the value sat lower: make them plain inline text. */
.MuiFormLabel-root > span:has(.MuiIcon-colorFdmuted),
.MuiFormLabel-root > span:has(.MuiIcon-colorFdmuted) > span {
  display: inline !important;
}
.MuiFormLabel-root .MuiIcon-colorFdmuted {
  vertical-align: -0.125em;
  margin-right: 0.25em;
  line-height: 1;
}
.fd-column-icon {
  font-family: "Material Icons";
  font-weight: normal;
  font-style: normal;
  font-size: inherit;
  line-height: 1;
  letter-spacing: normal;
  text-transform: none;
  white-space: nowrap;
  font-feature-settings: "liga";
  -webkit-font-smoothing: antialiased;
  vertical-align: -0.125em;
  margin-right: 0.25em;
  user-select: none;
}
"""

# Exact names, lowercased, as the backends spell them.
_NAMES: dict[str, ColumnType] = {}
for _type, _names in {
    "number": (
        "floating mixed-integer-float integer-na decimal128 decimal256 "
        "integer int int16 int32 int64 int128 uint8 uint16 uint32 uint64 uint128 "
        "tinyint smallint mediumint bigint hugeint utinyint usmallint uinteger ubigint "
        "uhugeint varint long short byte float float16 float32 float64 double real "
        "decimal numeric number complex complex64 complex128 money serial bigserial "
        "smallserial int2 int4 int8 float4 float8 quantitative"
    ),
    "text": (
        "string str text varchar char nvarchar nchar bpchar clob character utf8 large_string "
        "large_utf8 unicode bytes_ uuid citext name nominal"
    ),
    "categorical": "categorical category enum dictionary ordinal",
    "boolean": "boolean bool bit logical",
    "date": "date date32 date64 period",
    "datetime": (
        "datetime datetime64 timestamp timestamptz timestamp_s timestamp_ms timestamp_ns "
        "timestamp_us smalldatetime datetime2 datetimeoffset temporal"
    ),
    "time": "time timetz time64 time32",
    "duration": "duration timedelta timedelta64 interval",
    "geometry": "geometry geography geo point linestring polygon multipolygon wkb",
    "list": "list array large_list fixed_size_list tuple set",
    "struct": "struct map json jsonb dict record row variant mapping",
    "unknown": "object other unknown null void none mixed empty binary blob bytea bytes",
}.items():
    for _name in _names.split():
        _NAMES[_name] = t.cast(ColumnType, _type)

# NumPy's dtype kinds.
_KINDS: dict[str, ColumnType] = {
    "b": "boolean",
    "i": "number",
    "u": "number",
    "f": "number",
    "c": "number",
    "M": "datetime",
    "m": "duration",
    "U": "text",
    "S": "text",
}

# Prefixes of parameterised names, e.g. ``Datetime(time_unit='us')``,
# ``DECIMAL(18,3)``, ``datetime64[ns, UTC]`` or ``TIMESTAMP WITH TIME ZONE``.
_HEAD = re.compile(r"^[a-z_][a-z0-9_]*")

# Sized or prefixed spellings not listed in _NAMES, e.g. ``uint256``, ``float128``,
# ``varchar2``, ``longtext`` or ``timestamp_tz``.
_SHAPES: tuple[tuple[re.Pattern[str], ColumnType], ...] = (
    (re.compile(r"^u?(?:tiny|small|medium|big|huge)?int\d*$"), "number"),
    (re.compile(r"^(?:float|decimal|numeric)\d*$"), "number"),
    (re.compile(r"^(?:datetime|timestamp)(?:\d+|_[a-z]+)?$"), "datetime"),
    (re.compile(r"^(?:n?var|bp|n)?char\d*$"), "text"),
    (re.compile(r"^(?:tiny|medium|long)?text$"), "text"),
    (re.compile(r"^(?:large_)?string(?:_view)?$"), "text"),
)


def _from_name(name: str) -> ColumnType | None:
    text = name.strip().lower()
    if not text:
        return None
    if text in _NAMES:
        return _NAMES[text]
    if text.endswith("[]"):
        return "list"
    head = _HEAD.match(text)
    if head is None:
        return None
    word = head.group(0)
    found = _NAMES.get(word)
    if found is not None:
        return found
    return next((kind for shape, kind in _SHAPES if shape.match(word)), None)


def _from_schema(schema: Mapping[str, t.Any]) -> ColumnType | None:
    """Read a JSON schema property, as Lumen describes a column."""
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    fmt = str(schema.get("format") or "").lower()
    if fmt in ("datetime", "date-time"):
        return "datetime"
    if fmt in ("date", "time", "duration"):
        return t.cast(ColumnType, fmt)
    if kind == "string" and schema.get("enum"):
        return "categorical"
    if kind == "object":
        return "struct"
    if isinstance(kind, str):
        return _from_name(kind)
    return None


def column_type(value: t.Any) -> ColumnType:
    """Return the column type *value* describes, ``"unknown"`` if it does not tell.

    *value* may be a dtype (pandas, NumPy, Polars, Narwhals), a type name
    (``"BIGINT"``, ``"Datetime(time_unit='us')"``, ``"float64"``), a Lumen JSON
    schema property, a :class:`~panel_flowdash.queryable.ColumnMeta` or a
    pandas Series.
    """
    found = _column_type(value)
    return found or "unknown"


def known_type(value: t.Any) -> ColumnType | None:
    """Return the column type *value* names, None when it names none, e.g. ``"table"``."""
    return _column_type(value)


def _column_type(value: t.Any) -> ColumnType | None:
    if value is None:
        return None
    if isinstance(value, str):
        return _from_name(value)
    if isinstance(value, Mapping):
        return _from_schema(value)
    if isinstance(value, type):
        # A Python type, or a dtype class such as Polars' ``pl.Int32``.
        return _from_python_type(value) or _from_name(value.__name__)
    kind = getattr(value, "kind", None)
    dtype = getattr(value, "dtype", None)
    if isinstance(kind, str) and hasattr(value, "role") and hasattr(value, "dtype"):
        # A ColumnMeta: its kind is set from the dtype, which says more when it is "other".
        found = _from_name(kind) if kind != "other" else None
        return found or _from_name(str(value.dtype)) or _from_name(kind)
    if dtype is not None and not isinstance(dtype, str) and hasattr(value, "__len__"):
        # A Series or column: its dtype describes it, else a sample of its values.
        if getattr(dtype, "kind", None) == "O" and str(dtype) == "object":
            return _sampled(value)
        return _column_type(dtype)
    if _is_geometry(value):
        return "geometry"
    if _is_categorical(value):
        return "categorical"
    name = str(value)
    found = _from_name(name)
    if isinstance(kind, str) and len(kind) == 1:
        # A NumPy or pandas dtype, where "object" mostly holds text.
        if found is not None and name != "object":
            return found
        return _KINDS.get(kind, "text" if kind == "O" else "unknown")
    return found


def _sampled(series: t.Any) -> ColumnType:
    """Return the type of the first values of a pandas Series of Python objects."""
    try:
        import pandas as pd

        sample = series.iloc[:50] if hasattr(series, "iloc") else series[:50]
        inferred = pd.api.types.infer_dtype(sample, skipna=True)
    except (TypeError, ValueError, AttributeError):
        return "text"
    return _from_name(inferred) or "unknown"


def _from_python_type(cls: type) -> ColumnType | None:
    if issubclass(cls, bool):
        return "boolean"
    if issubclass(cls, (int, float, complex)):
        return "number"
    if issubclass(cls, str):
        return "text"
    if issubclass(cls, dt.datetime):
        return "datetime"
    if issubclass(cls, dt.date):
        return "date"
    if issubclass(cls, dt.time):
        return "time"
    if issubclass(cls, dt.timedelta):
        return "duration"
    if issubclass(cls, (list, tuple, set, frozenset)):
        return "list"
    if issubclass(cls, dict):
        return "struct"
    return None


def _is_categorical(dtype: t.Any) -> bool:
    return type(dtype).__name__ in ("CategoricalDtype", "Categorical", "Enum")


def _is_geometry(dtype: t.Any) -> bool:
    return type(dtype).__name__ in ("GeometryDtype",)


def type_name(kind: ColumnType) -> str:
    """Return the name of a column type, as its tooltip shows it."""
    return COLUMN_TYPES[kind][1]


def type_icon(kind: ColumnType) -> str:
    """Return the Material icon of a column type."""
    return COLUMN_TYPES[kind][0]


def icon_token(kind: ColumnType) -> str:
    """Return the panel-material-ui icon token of a column type, muted by :data:`COLUMN_ICON_CSS`."""
    return f":material/{type_icon(kind)}@color={_TOKEN_COLOR}:"


def column_label(name: t.Any, dtype: t.Any) -> str:
    """Return the label of the column *name*, its type's icon before it, for a select or menu.

    Without a known type the label is the name alone. A widget showing it
    needs :data:`COLUMN_ICON_CSS` among its stylesheets to mute the icon.
    """
    kind = column_type(dtype)
    if kind == "unknown":
        return str(name)
    return f"{icon_token(kind)} {name}"


def column_icon_html(dtype: t.Any) -> str:
    """Return the icon of a column's type as HTML, named and titled by the type, "" if unknown."""
    kind = column_type(dtype)
    if kind == "unknown":
        return ""
    label = html.escape(type_name(kind))
    return (
        f'<span class="fd-column-icon" role="img" '
        f'aria-label="{label}" title="{label}">{type_icon(kind)}</span>'
    )


def column_html(name: t.Any, dtype: t.Any) -> str:
    """Return the column *name*, escaped, after its type's icon, as HTML."""
    return f"{column_icon_html(dtype)}{html.escape(str(name))}"
