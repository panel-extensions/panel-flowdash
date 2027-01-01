"""Built-in deck.gl map spec view backed by Narwhals and :class:`Queryable`.

The spec uses deck.gl's JSON format (as pydeck writes it) without inline data:
every layer draws the input's rows, and column-based props use ``@@=``
expressions such as ``"getPosition": "@@=[lon, lat]"``. ``check_deckgl`` allows
only safe layer types, CARTO basemaps, plain string props, and column-only
expressions without URL loading or function calls.
"""

from __future__ import annotations

import copy
import difflib
import json
import math
import re
import typing as t
import weakref
from collections.abc import Mapping

import narwhals as nw
import numpy as np
import panel as pn
import param
from bokeh.events import DocumentReady
from bokeh.models import ColumnDataSource

from panel_flowdash.projection import Projection
from panel_flowdash.queryable import ColumnMeta, Queryable, _unwrap_scalar, vectorisable
from panel_flowdash.selection import EMPTY, SELECTION_TYPE, Selection
from panel_flowdash.ui.compiled import (
    AssetSheet,
    AssetStylesheets,
    CompiledJSComponent,
)
from panel_flowdash.value_text import is_finite_number
from panel_flowdash.views._geo import (
    LATITUDE_NAMES,
    LONGITUDE_NAMES,
    geometry_to_geojson,
    is_geodataframe,
)
from panel_flowdash.views._resident import highlight_rows, prepare_highlights, selection_callback
from panel_flowdash.views.base import (
    ChartView,
    frame_to_columns,
    register_view,
    spec_param,
)

DECKGL_ID = "Views/DeckGL"

#: Maximum rows serialized to deck.gl in the browser to avoid exhausting WebGL memory.
DECKGL_MAX_ROWS = 50_000

LAYER_TYPES = frozenset(
    {
        "ArcLayer",
        "ColumnLayer",
        "ContourLayer",
        "DatashaderLayer",
        "GeoJsonLayer",
        "GeohashLayer",
        "GreatCircleLayer",
        "GridCellLayer",
        "GridLayer",
        "H3ClusterLayer",
        "H3HexagonLayer",
        "HeatmapLayer",
        "HexagonLayer",
        "LineLayer",
        "PathLayer",
        "PointCloudLayer",
        "PolygonLayer",
        "QuadkeyLayer",
        "S2Layer",
        "ScatterplotLayer",
        "ScreenGridLayer",
        "SolidPolygonLayer",
        "TextLayer",
        "TripsLayer",
    }
)

SPEC_KEYS = ("layers", "initialViewState", "views", "mapStyle", "controller", "tooltip")
VIEW_TYPES = frozenset({"MapView"})

STRING_PROPS = frozenset(
    {
        "id",
        "fontFamily",
        "fontWeight",
        "textAnchor",
        "alignmentBaseline",
        "wordBreak",
        "characterSet",
        "colorScaleType",
        "elevationScaleType",
        "aggregation",
        "colorAggregation",
        "elevationAggregation",
        "positionFormat",
        "radiusUnits",
        "widthUnits",
        "sizeUnits",
        "lineWidthUnits",
        "getTextAnchor",
        "getAlignmentBaseline",
        "getText",
    }
)
_PLAIN = re.compile(r"[A-Za-z0-9_][\w ,'\-]*")
_CONSTANT = re.compile(r"@@#(?:COORDINATE_SYSTEM|GL)\.[A-Z0-9_]+")
POSITION_PROPS = ("getPosition", "getSourcePosition", "getTargetPosition")

COLOR_PROPS = {
    "ArcLayer": ("getSourceColor", "getTargetColor"),
    "GreatCircleLayer": ("getSourceColor", "getTargetColor"),
    "LineLayer": ("getColor",),
    "PathLayer": ("getColor",),
    "PointCloudLayer": ("getColor",),
    "TripsLayer": ("getColor",),
    **dict.fromkeys(
        (
            "ColumnLayer",
            "GeoJsonLayer",
            "GeohashLayer",
            "GridCellLayer",
            "H3HexagonLayer",
            "H3ClusterLayer",
            "PolygonLayer",
            "QuadkeyLayer",
            "S2Layer",
            "ScatterplotLayer",
            "SolidPolygonLayer",
        ),
        ("getFillColor",),
    ),
}

SCHEME_COLORS = {
    "tableau10": [76, 120, 168],
    "category10": [31, 119, 180],
    "set2": [102, 194, 165],
    "dark2": [27, 158, 119],
    "paired": [31, 119, 180],
    "observable10": [66, 105, 208],
    "blues": [49, 130, 189],
    "greens": [49, 163, 84],
    "teals": [42, 139, 150],
    "oranges": [230, 85, 13],
    "purples": [117, 107, 177],
    "viridis": [33, 145, 140],
    "magma": [183, 55, 121],
}

BASEMAPS = {
    "light": "https://basemaps.cartocdn.com/gl/positron-gl-style/style.json",
    "dark": "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json",
}

MAP_STYLES = frozenset(
    {
        *BASEMAPS.values(),
        *(
            f"https://basemaps.cartocdn.com/gl/{name}-gl-style/style.json"
            for name in (
                "positron-nolabels",
                "dark-matter-nolabels",
                "voyager",
                "voyager-nolabels",
            )
        ),
    }
)

WORLD_VIEW = {"longitude": 0, "latitude": 20, "zoom": 1, "pitch": 0, "bearing": 0}

EXAMPLE = {
    "layers": [
        {
            "@@type": "ScatterplotLayer",
            "getPosition": "@@=[longitude, latitude]",
            "getRadius": "@@=capacity * 10",
            "radiusMinPixels": 2,
            "pickable": True,
        }
    ],
    "tooltip": {"text": "{name}: {capacity}"},
}

_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
_SECOND_POINT = ("end", "dest", "destination", "dropoff", "to", "target", "arrival")

_EXPRESSION = "@@="
_TOKEN = re.compile(
    r"""\s*(?:
    (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
    |(?P<string>'[^'\\\n]*'|"[^"\\\n]*")
    |(?P<name>[A-Za-z_$][\w$]*)
    |(?P<update>\+\+|--)
    |(?P<op>===|!==|==|!=|<=|>=|&&|\|\||[-+*/%<>!?:,.()\[\]])
    )""",
    re.VERBOSE,
)
_BINARY = (
    ("||",),
    ("&&",),
    ("==", "!=", "===", "!=="),
    ("<", "<=", ">", ">="),
    ("+", "-"),
    ("*", "/", "%"),
)
_LITERALS = frozenset({"true", "false", "null"})
# Bounds the parser's recursion, so deeply nested input is refused instead of
# exhausting Python's stack.
_MAX_DEPTH = 32
_MAX_LENGTH = 2000
_HIDDEN = frozenset({"constructor", "prototype", "__proto__"})
_GLOBALS = frozenset(
    {
        "Math",
        "Number",
        "String",
        "Boolean",
        "Date",
        "JSON",
        "Object",
        "Array",
        "NaN",
        "Infinity",
        "undefined",
        "window",
        "document",
        "globalThis",
        "constructor",
        "__proto__",
        "prototype",
    }
)
_FEATURE_KEYS = frozenset({"properties", "geometry", "type", "id"})
_TEMPLATE = re.compile(r"\{([^{}]+)\}")


def layer_type(layer: Mapping[str, t.Any]) -> str | None:
    """Return a layer's ``@@type`` string, or None."""
    kind = layer.get("@@type")
    return kind if isinstance(kind, str) else None


def _layer_name(index: int, layer: Mapping[str, t.Any]) -> str:
    return f"Layer {layer['id']!r}" if isinstance(layer.get("id"), str) else f"Layer {index + 1}"


def _expressions(value: t.Any) -> list[str]:
    if isinstance(value, str):
        return [value[len(_EXPRESSION) :]] if value.startswith(_EXPRESSION) else []
    if isinstance(value, dict):
        return [e for item in value.values() for e in _expressions(item)]
    if isinstance(value, list):
        return [e for item in value for e in _expressions(item)]
    return []


class _ExpressionError(ValueError):
    pass


class _CallError(_ExpressionError):
    pass


class _Expression:
    """Parse a deck.gl ``@@=`` expression into the references it reads.

    Only a small part of JavaScript is allowed: number and string literals, true, false
    and null, ``[...]`` arrays, ``(...)``, the operators ``+ - * / % < <= > >= == != ===
    !== && || !`` and ``?:``, and references to the row: ``name``, ``name.member``,
    ``this.name``, ``properties.name``, ``this['name']``, ``properties['name']`` and
    ``reference[0][1]``. Anything else, such as calls, ``++``/``--``, template literals,
    comments or computed member access, raises ``_ExpressionError``.
    """

    def __init__(self, expression: str):
        self.tokens: list[tuple[str, str]] = []
        self.depth = 0
        pos = 0
        rest = expression.rstrip()
        if len(rest) > _MAX_LENGTH:
            raise _ExpressionError(f"it is longer than {_MAX_LENGTH} characters")
        while pos < len(rest):
            match = _TOKEN.match(rest, pos)
            if match is None or match.end() == pos:
                bad = rest[pos:].lstrip()[:1]
                raise _ExpressionError(f"`{bad}` is not allowed")
            kind = match.lastgroup or ""
            if kind == "update":
                raise _ExpressionError(f"`{match.group(kind)}` is not allowed")
            self.tokens.append((kind, match.group(kind)))
            pos = match.end()
        self.pos = 0
        self.references: list[list[str]] = []
        self.strings: list[str] = []
        if not self.tokens:
            raise _ExpressionError("it is empty")
        self._ternary()
        if self.pos < len(self.tokens):
            if self._peek() == "(":
                raise _CallError("it calls a function")
            raise _ExpressionError(f"`{self.tokens[self.pos][1]}` is unexpected")

    def _peek(self) -> str | None:
        return self.tokens[self.pos][1] if self.pos < len(self.tokens) else None

    def _take(self, *values: str) -> str | None:
        if self._peek() in values and self.tokens[self.pos][0] != "string":
            self.pos += 1
            return self.tokens[self.pos - 1][1]
        return None

    def _expect(self, value: str) -> None:
        if not self._take(value):
            found = self._peek()
            raise _ExpressionError(f"expected `{value}`" + (f", not `{found}`" if found else ""))

    def _nest(self) -> None:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise _ExpressionError("it is nested too deeply")

    def _ternary(self) -> None:
        self._nest()
        self._binary(0)
        if self._take("?"):
            self._ternary()
            self._expect(":")
            self._ternary()
        self.depth -= 1

    def _binary(self, level: int) -> None:
        if level == len(_BINARY):
            self._unary()
            return
        self._binary(level + 1)
        while self._take(*_BINARY[level]):
            self._binary(level + 1)

    def _unary(self) -> None:
        if self._take("-", "+", "!"):
            self._nest()
            self._unary()
            self.depth -= 1
        else:
            self._primary()
        if self._peek() == "(":
            raise _CallError("it calls a function")

    def _primary(self) -> None:
        if self.pos >= len(self.tokens):
            raise _ExpressionError("it ends early")
        kind, value = self.tokens[self.pos]
        self.pos += 1
        if kind == "number" or (kind == "name" and value in _LITERALS):
            return
        if kind == "string":
            self.strings.append(value[1:-1])
            return
        if value == "(":
            self._ternary()
            self._expect(")")
            return
        if value == "[":
            if not self._take("]"):
                self._ternary()
                while self._take(","):
                    self._ternary()
                self._expect("]")
            return
        if kind == "name":
            self._reference(value)
            return
        raise _ExpressionError(f"`{value}` is unexpected")

    def _reference(self, head: str) -> None:
        path = [head]
        indexed = False
        while True:
            if indexed and self._peek() != "[":
                break
            if self._take("."):
                kind, value = self.tokens[self.pos] if self.pos < len(self.tokens) else ("", "")
                if kind != "name":
                    raise _ExpressionError("`.` must be followed by a name")
                self.pos += 1
                path.append(value)
            elif self._peek() == "[" and self.pos + 2 < len(self.tokens):
                kind, value = self.tokens[self.pos + 1]
                closed = self.tokens[self.pos + 2] == ("op", "]")
                if not closed or kind not in ("string", "number"):
                    raise _ExpressionError(
                        "`[...]` after a name takes only a quoted name or a number"
                    )
                if kind == "string" and (
                    indexed or path not in (["this"], ["properties"], ["this", "properties"])
                ):
                    raise _ExpressionError(
                        "a quoted name in `[...]` may only follow this or properties"
                    )
                self.pos += 3
                if kind == "string":
                    path.append(value[1:-1])
                    self.strings.append(value[1:-1])
                else:
                    indexed = True
            else:
                break
        if path == ["this"]:
            raise _ExpressionError("`this` must be followed by a column")
        self.references.append(path)


def _references(expression: str) -> _Expression | None:
    try:
        return _Expression(expression)
    except _ExpressionError:
        return None


def expression_names(expression: str, feature: bool = False) -> tuple[set[str], set[str]]:
    """Return ``(columns, stray_names)`` read by a deck.gl ``@@=`` *expression*.

    An expression ``check_deckgl`` would reject reads nothing.
    """
    expression = expression.strip()
    parsed = None if expression == "-" else _references(expression)
    columns: set[str] = set()
    stray: set[str] = set()
    for path in parsed.references if parsed else []:
        if path[0] == "this":
            path = path[1:]
        name, member = path[0], path[1] if len(path) > 1 else ""
        if name in _GLOBALS:
            stray.add(name)
        elif not feature:
            columns.add(name)
        elif name == "properties" and member:
            columns.add(member)
        elif name not in _FEATURE_KEYS:
            stray.add(name)
    return columns, stray


def tooltip_fields(tooltip: t.Any) -> set[str]:
    """Return the column names interpolated in a ``{"text": "{col}"}`` tooltip."""
    return {name.removeprefix("properties.") for name in _tooltip_names(tooltip)}


def _tooltip_names(tooltip: t.Any) -> set[str]:
    text = tooltip.get("text") if isinstance(tooltip, dict) else None
    return {name.strip() for name in _TEMPLATE.findall(text)} if isinstance(text, str) else set()


def layer_fields(layer: Mapping[str, t.Any]) -> set[str]:
    """Return the columns read by a deck.gl layer's expressions."""
    feature = layer_type(layer) == "GeoJsonLayer"
    fields: set[str] = set()
    if layer_type(layer) == "DatashaderLayer":
        selection = layer.get("selectionFields")
        if isinstance(selection, list):
            fields.update(f for f in selection if isinstance(f, str))
        fields.update(layer[k] for k in ("category", "key") if isinstance(layer.get(k), str))
    for expression in _expressions(layer):
        fields |= expression_names(expression, feature)[0]
    return fields


def deckgl_fields(spec: t.Any) -> set[str]:
    """Return the columns read by a deck.gl spec's layers and tooltip."""
    if not isinstance(spec, dict):
        return set()
    layers = spec.get("layers")
    fields = tooltip_fields(spec.get("tooltip"))
    if isinstance(layers, list):
        fields |= {f for layer in layers if isinstance(layer, dict) for f in layer_fields(layer)}
    return fields


def _suggest(name: str, options: list[str]) -> str:
    close = difflib.get_close_matches(name, options, n=1)
    return f" Did you mean {close[0]!r}?" if close else ""


def _check_value(
    where: str, key: str, value: t.Any, *, top: bool = False, expressions: bool = True
) -> None:
    if isinstance(value, dict):
        if "@@function" in value:
            raise ValueError(
                f"{where} calls a function with `@@function`, which a map spec may not do."
            )
        if "@@type" in value and not top:
            raise ValueError(
                f"{where} builds a {value['@@type']!r} in `{key}`; a map spec may only name its "
                "layers' types, not extensions, loaders or other deck.gl classes."
            )
        for item_key, item in value.items():
            if item_key in ("loadOptions", "_subLayerProps", "fetch"):
                raise ValueError(f"{where} sets `{item_key}`, which a map spec may not set.")
            if top and item_key == "@@type":
                continue
            _check_value(where, item_key, item, expressions=expressions)
    elif isinstance(value, list):
        for item in value:
            _check_value(where, key, item, expressions=expressions)
    elif isinstance(value, str):
        if value.startswith(_EXPRESSION) and not expressions:
            raise ValueError(
                f"{where} sets `{key}` to {value!r}; views take fixed settings, not @@= expressions."
            )
        if value.startswith(_EXPRESSION) or _CONSTANT.fullmatch(value):
            return
        if key in STRING_PROPS and _PLAIN.fullmatch(value):
            return
        raise ValueError(
            f"{where} sets `{key}` to the string {value!r}; a map spec takes strings only as "
            "@@= expressions and as plain names for "
            f"{', '.join(sorted(STRING_PROPS))}, so it never loads URLs or files."
        )


def _check_columns(name: str, fields: set[str], columns: list[str]) -> None:
    if not columns:
        return
    if unknown := sorted(fields - set(columns)):
        raise ValueError(
            f"{name} reads {', '.join(unknown)}, which the data does not have."
            f"{_suggest(unknown[0], columns)} Its columns are: {', '.join(columns)}."
        )


def _check_expression(name: str, expression: str, feature: bool, columns: list[str]) -> None:
    if expression.strip() == "-":
        return
    try:
        parsed = _Expression(expression)
    except _CallError:
        raise ValueError(
            f'{name} calls a function in "@@={expression}"; deck.gl expressions take no function '
            'calls, so use arithmetic, comparisons and ?: instead, e.g. "@@=value * 10".'
        ) from None
    except _ExpressionError as exc:
        raise ValueError(
            f'{name} has "@@={expression}", which a map spec does not allow: {exc}. Expressions '
            "read the row's columns (name, this.name or properties.name) and combine them with "
            "numbers, quoted strings, [...] arrays, arithmetic, comparisons, && || ! and ?:."
        ) from None
    if any(re.search(r"[:/]", literal) for literal in parsed.strings):
        raise ValueError(
            f'{name} has a string with ":" or "/" in "@@={expression}"; a map spec may not name '
            "URLs or paths."
        )
    if hidden := sorted(
        {
            part
            for path in parsed.references
            for part in path
            if part in _HIDDEN or part.startswith("__")
        }
    ):
        raise ValueError(
            f'{name} reads {", ".join(hidden)} in "@@={expression}"; deck.gl expressions can only '
            "read the row's columns and their values, not object internals."
        )
    fields, stray = expression_names(expression, feature)
    if globals_read := sorted(stray & _GLOBALS):
        raise ValueError(
            f'{name} reads {", ".join(globals_read)} in "@@={expression}"; deck.gl expressions '
            "can only read the row's columns, so use arithmetic, comparisons and ?: instead."
        )
    if stray:
        raise ValueError(
            f"{name} is a GeoJsonLayer, whose accessors get a GeoJSON Feature: read columns "
            f"as properties.<column>, e.g. properties.{sorted(stray)[0]}."
        )
    _check_columns(name, fields, columns)


def _check_tooltip(tooltip: t.Any, columns: list[str], feature: bool = False) -> None:
    if isinstance(tooltip, bool):
        return
    if (
        not isinstance(tooltip, dict)
        or set(tooltip) != {"text"}
        or not isinstance(tooltip["text"], str)
    ):
        raise ValueError(
            '`tooltip` is true, false or {"text": "..."} naming columns in braces, '
            'e.g. {"text": "{name}: {value}"}.'
        )
    if feature and (
        bare := sorted(n for n in _tooltip_names(tooltip) if not n.startswith("properties."))
    ):
        raise ValueError(
            "The tooltip of a GeoJsonLayer picks a GeoJSON Feature, so read columns as "
            f"{{properties.<column>}}, e.g. {{properties.{bare[0]}}}, not {{{bare[0]}}}."
        )
    _check_columns("The tooltip", tooltip_fields(tooltip), columns)


def check_deckgl(spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
    """Validate a deck.gl *spec* against *columns*, returning a deep copy or raising ``ValueError``."""
    if not isinstance(spec, dict):
        raise ValueError("The spec must be a deck.gl JSON object.")
    try:
        json.dumps(spec, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"The spec must be plain JSON: {exc}.") from None
    if "map_style" in spec:
        raise ValueError(
            "Name the basemap with `mapStyle`, not `map_style`, or leave it out to follow the page's theme."
        )
    if unknown := [key for key in spec if key not in SPEC_KEYS]:
        raise ValueError(
            f"The spec may not set {', '.join(map(repr, unknown))}; its keys are {', '.join(SPEC_KEYS)}."
        )
    style = spec.get("mapStyle")
    if style is not None and (not isinstance(style, str) or style not in MAP_STYLES):
        raise ValueError(
            "`mapStyle` must be one of CARTO's basemaps or null for none; leave it out for one "
            f"that follows the page's theme. The basemaps are: {', '.join(sorted(MAP_STYLES))}."
        )
    state = spec.get("initialViewState", {})
    if not isinstance(state, dict) or not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in state.values()
    ):
        raise ValueError(
            '`initialViewState` must be an object of numbers, e.g. {"latitude": 40, "longitude": -100, "zoom": 3}.'
        )
    if not isinstance(spec.get("controller", True), bool):
        raise ValueError("`controller` must be true or false.")
    views = spec.get("views", [])
    if not isinstance(views, list) or not all(
        isinstance(v, dict) and v.get("@@type") in VIEW_TYPES for v in views
    ):
        raise ValueError(
            f"`views` must be a list of {', '.join(sorted(VIEW_TYPES))} objects, "
            'e.g. [{"@@type": "MapView", "controller": true}].'
        )
    for view in views:
        _check_value("A view", "views", view, top=True, expressions=False)
    layers = spec.get("layers")
    if not isinstance(layers, list) or not layers:
        raise ValueError("The spec needs a `layers` list with at least one layer.")
    if "tooltip" in spec:
        _check_tooltip(
            spec["tooltip"],
            columns,
            any(
                isinstance(layer, dict) and layer_type(layer) == "GeoJsonLayer" for layer in layers
            ),
        )
    known = sorted(LAYER_TYPES)
    for index, layer in enumerate(layers):
        if not isinstance(layer, dict):
            raise ValueError(f"Layer {index + 1} must be an object.")
        name = _layer_name(index, layer)
        kind = layer_type(layer)
        if kind is None:
            hint = " (`type` is pydeck's name for it)" if "type" in layer else ""
            raise ValueError(f'{name} needs an `@@type`{hint}, e.g. "ScatterplotLayer".')
        if kind not in LAYER_TYPES:
            raise ValueError(
                f"{name} has an unknown type {kind!r}.{_suggest(kind, known)} "
                f"The layer types that draw the data's rows are: {', '.join(known)}."
            )
        if kind == "DatashaderLayer":
            if len(layers) != 1 or "tooltip" in spec:
                raise ValueError("Use a single DatashaderLayer without a row tooltip.")
            if extra := set(layer) - {
                "@@type",
                "getPosition",
                "mode",
                "key",
                "category",
                "selectionFields",
                "coordinates",
            }:
                raise ValueError(f"Unsupported DatashaderLayer properties: {sorted(extra)}.")
            position = position_columns(spec)
            if not position or position[0] == position[1]:
                raise ValueError('DatashaderLayer requires "getPosition": "@@=[lon, lat]".')
            if layer.get("coordinates", "lnglat") not in ("lnglat", "cartesian"):
                raise ValueError("DatashaderLayer coordinates must be lnglat or cartesian.")
            if layer.get("coordinates") == "cartesian" and (style or views or state):
                raise ValueError("Omit mapStyle, views and initialViewState for Cartesian points.")
            if layer.get("category") in position:
                raise ValueError("DatashaderLayer needs a category distinct from its coordinates.")
            if layer.get("mode", "auto") not in ("auto", "resident", "server"):
                raise ValueError("DatashaderLayer mode must be auto, resident or server.")
            fields = layer.get("selectionFields", [])
            if not isinstance(fields, list) or not all(
                isinstance(f, str) and f
                for f in fields + [layer[k] for k in ("category", "key") if k in layer]
            ):
                raise ValueError(
                    "Use column names for category, key and the selectionFields list."
                )
            _check_columns(name, layer_fields(layer), columns)
            continue
        if "data" in layer:
            raise ValueError(f"{name} draws the rows of the node's input; remove its `data`.")
        for prop in POSITION_PROPS:
            value = layer.get(prop)
            if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
                raise ValueError(
                    f"{name}'s `{prop}` lists column names; write it as an expression, "
                    f'"@@=[{", ".join(value)}]".'
                )
        _check_value(name, "layers", layer, top=True)
        for expression in _expressions(layer):
            _check_expression(name, expression, kind == "GeoJsonLayer", columns)
    return copy.deepcopy(spec)


def position_columns(spec: Mapping[str, t.Any]) -> tuple[str, str] | None:
    """Return ``(lon, lat)`` of the first layer positioned by two columns."""
    for layer in spec.get("layers") or []:
        value = layer.get("getPosition") if isinstance(layer, dict) else None
        if not isinstance(value, str) or not value.startswith(_EXPRESSION):
            continue
        match = re.fullmatch(
            r"\s*\[\s*([A-Za-z_$][\w$]*)\s*,\s*([A-Za-z_$][\w$]*)\s*\]\s*",
            value[len(_EXPRESSION) :],
        )
        if match:
            return match.group(1), match.group(2)
    return None


def _coordinates(
    schema: Mapping[str, t.Any], names: tuple[str, ...], bound: float
) -> dict[str, str]:
    found: dict[str, str] = {}
    for column, entry in schema.items():
        if column == "__len__":
            continue
        if isinstance(entry, ColumnMeta):
            if entry.kind not in ("number", "integer"):
                continue
            bounds: list[t.Any] = []
        elif isinstance(entry, Mapping):
            if entry.get("type") not in ("number", "integer"):
                continue
            bounds = [entry[k] for k in ("inclusiveMinimum", "inclusiveMaximum") if k in entry]
        else:
            continue
        name = str(column).lower()
        if name in names:
            prefix = "xy" if name[0] in "xy" and name[1:].lstrip("_") in names else ""
        elif "_" in name and name.rsplit("_", 1)[1] in names:
            prefix = name.rsplit("_", 1)[0]
        else:
            continue
        if not _IDENTIFIER.fullmatch(str(column)) or prefix in found:
            continue
        if any(not is_finite_number(v) or abs(v) > bound for v in bounds):
            continue
        found[prefix] = str(column)
    return found


def deckgl_default(schema: Mapping[str, t.Any] | None) -> dict[str, t.Any] | None:
    """Prefer projected points to geographic coordinates retained from the input."""
    schema = schema or {}
    for meta in schema.values():
        projection = meta.attrs.get("projection") if isinstance(meta, ColumnMeta) else None
        if isinstance(projection, Projection):
            x, y = projection.position
            return {
                "layers": [
                    {
                        "@@type": "DatashaderLayer",
                        "getPosition": f"@@=[{x}, {y}]",
                        "coordinates": "cartesian",
                    }
                ]
            }
    lons = _coordinates(schema, LONGITUDE_NAMES, 180)
    lats = _coordinates(schema, LATITUDE_NAMES, 90)
    pairs = [prefix for prefix in lons if prefix in lats and lons[prefix] != lats[prefix]]
    if not pairs:
        return None
    prefix = min(
        pairs,
        key=lambda p: (
            p not in ("", "xy"),
            p != "",
            p.split("_")[-1] in _SECOND_POINT,
            pairs.index(p),
        ),
    )
    lon, lat = lons[prefix], lats[prefix]
    return {
        "layers": [
            {
                "@@type": "ScatterplotLayer",
                "getPosition": f"@@=[{lon}, {lat}]",
                "radiusUnits": "pixels",
                "getRadius": 3,
                "pickable": True,
            }
        ]
    }


def _position_arrays(
    frame: nw.DataFrame[t.Any], lon_col: str, lat_col: str
) -> tuple[np.ndarray, np.ndarray]:
    lon, lat = frame[lon_col], frame[lat_col]
    if vectorisable(lon.dtype) and vectorisable(lat.dtype):
        try:
            rows = frame.select(lon=nw.col(lon_col), lat=nw.col(lat_col)).drop_nulls()
            # NumPy converts integers beyond float precision, which Arrow's safe cast refuses.
            x = np.asarray(rows["lon"].to_numpy(), dtype=float)
            y = np.asarray(rows["lat"].to_numpy(), dtype=float)
            return x, y
        except Exception:
            pass
    # Other dtypes, e.g. decimals or objects, keep only plain finite numbers.
    valid_lon: list[float] = []
    valid_lat: list[float] = []
    for x, y in zip(
        [_unwrap_scalar(v) for v in lon.to_list()],
        [_unwrap_scalar(v) for v in lat.to_list()],
        strict=True,
    ):
        if is_finite_number(x) and is_finite_number(y) and -180 <= x <= 180 and -90 <= y <= 90:
            valid_lon.append(float(x))
            valid_lat.append(float(y))
    return np.asarray(valid_lon), np.asarray(valid_lat)


def fit_view_state(spec: Mapping[str, t.Any], frame: t.Any) -> dict[str, t.Any] | None:
    """Fit ``initialViewState`` to the 1%-99% bounding box of the first layer's lon/lat columns."""
    columns = position_columns(spec)
    if columns is None or frame is None:
        return None
    nw_frame = (
        frame if isinstance(frame, nw.DataFrame) else nw.from_native(frame, pass_through=True)
    )
    if not isinstance(nw_frame, nw.DataFrame) or not all(c in nw_frame.columns for c in columns):
        return None
    lon_col, lat_col = columns
    try:
        x, y = _position_arrays(nw_frame, lon_col, lat_col)
    except Exception:
        return None
    return _fit_positions(x, y)


def _fit_positions(x: np.ndarray, y: np.ndarray) -> dict[str, t.Any] | None:
    with np.errstate(invalid="ignore"):
        keep = (x >= -180) & (x <= 180) & (y >= -90) & (y <= 90)
    if not keep.any():
        return None
    # Boolean indexing makes a private copy. Partition one axis at a time, never the shared data.
    west, east = np.quantile(x[keep], [0.01, 0.99], overwrite_input=True)
    south, north = np.quantile(y[keep], [0.01, 0.99], overwrite_input=True)
    span = max(float(east - west), float(north - south) * 1.5, 1e-3)
    zoom = min(max(math.log2(400 / span), 0), 15)
    return {
        "longitude": round(float(west + east) / 2, 4),
        "latitude": round(float(south + north) / 2, 4),
        "zoom": round(zoom, 1),
        "pitch": 0,
        "bearing": 0,
    }


def map_summary(spec: Mapping[str, t.Any], frame: t.Any, truncated: bool = False) -> str:
    """Return a concise one-line summary of a deck.gl map and its row count."""
    layers = [layer for layer in spec.get("layers") or [] if isinstance(layer, dict)]
    kinds = list(
        dict.fromkeys(
            kind.removesuffix("Layer") for layer in layers if (kind := layer_type(layer))
        )
    )
    if len(layers) == 1 and kinds:
        text = f"{kinds[0]} map"
    elif layers:
        text = f"Map of {len(layers)} layers ({', '.join(kinds)})"
    else:
        text = "Map"
    position = position_columns(spec)
    fields = list(position) if position else sorted(deckgl_fields(spec))[:3]
    if fields:
        text += f" of {' and '.join(fields)}"
    if frame is not None and hasattr(frame, "__len__"):
        if truncated:
            text += f", first {len(frame):,} rows (more not shown)"
        else:
            text += f", {len(frame):,} row{'' if len(frame) == 1 else 's'}"
    return text


class _DeckGLPane(AssetStylesheets, pn.ui.DeckGL):
    __abstract = True

    # Keep AssetSheets on the pane, not the wrapper Row which expects strings.
    _skip_layoutable = (*pn.ui.DeckGL._skip_layoutable, "stylesheets")

    @property
    def _synced_params(self) -> list[str]:
        return [*super()._synced_params, "stylesheets"]

    # Tile actions and MapLibre controls live in different shadow roots.
    _asset_stylesheets = (AssetSheet("deckgl-controls"),)

    _columns = None

    def _update_sources(self, json_data, sources):
        if self._columns is None:
            return super()._update_sources(json_data, sources)
        if not sources:
            sources.append(ColumnDataSource(data=self._columns))
        else:
            # Bokeh wraps the mapping but shares the columns on a theme change.
            data = sources[0].data
            if data.keys() != self._columns.keys() or any(
                data[name] is not values for name, values in self._columns.items()
            ):
                sources[0].data = self._columns
        for layer in json_data.get("layers", ()):
            layer["data"] = 0

    def _get_model(self, doc, *args, **kwargs):
        model = super()._get_model(doc, *args, **kwargs)
        update = selection_callback(doc, control=model)
        model.js_on_change("tags", update)
        model.js_on_event(DocumentReady, update)
        return model


class WebGLGuard(CompiledJSComponent):
    """Lightweight browser-side WebGL availability check shown only when WebGL is unavailable."""

    available = param.Boolean(default=True)


def _structure(spec: dict[str, t.Any]) -> dict[str, t.Any]:
    """*spec* without its rows and camera, which a map on screen can take in place."""
    rest = {k: v for k, v in spec.items() if k not in ("layers", "initialViewState")}
    rest["layers"] = [
        {k: v for k, v in layer.items() if k != "data"} for layer in spec.get("layers") or []
    ]
    return rest


@register_view(
    title="DeckGL Map",
    icon="map",
    extensions=["deckgl"],
    description=(
        "A deck.gl map over any Narwhals frame or Queryable with global filter, column "
        "projection, and row-limit push-down, automatic basemap theming, GeoDataFrame "
        "GeoJSON serialization, and WebGL-unavailable guard. DatashaderLayer aggregates large point "
        "sets and links box, lasso, entity and legend selections."
    ),
    summary="deck.gl map with scatterplot, arc, hexagon, GeoJSON or linked datashaded points.",
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
    config=["row_limit", "filter_selections"],
    default_size={"height": 420},
    min_size={"height": 240},
)
class DeckGL(ChartView):
    """Built-in deck.gl map view over any Narwhals frame or :class:`Queryable`."""

    spec = spec_param(
        f"""
        The deck.gl JSON spec without inline data: each layer draws the input's
        rows with an `@@type` (e.g. ScatterplotLayer, HexagonLayer, ColumnLayer,
        ArcLayer, HeatmapLayer, GeoJsonLayer) and reads columns via `@@=`
        expressions. Omit `mapStyle` to follow the page's light/dark theme and
        `initialViewState` to fit the map to the data.
        For over 50,000 points, use a single DatashaderLayer with getPosition,
        optional category and key fields, and selectionFields listing other
        brush columns. Mode auto switches from resident to server at 16 MiB.
        For Embed and project, use coordinates: cartesian and getPosition: "@@=[x, y]".
        Example: {json.dumps(EXAMPLE)}"""
    )

    row_limit = param.Integer(
        default=DECKGL_MAX_ROWS,
        bounds=(1, DECKGL_MAX_ROWS),
        label="Row limit",
        doc="Maximum rows serialized to deck.gl in the browser.",
    )

    selection = param.ClassSelector(
        class_=Selection,
        default=EMPTY,
        doc="Current geometry, entity or category selected on a datashaded map.",
    )

    themed = True
    _empty = "No map yet"

    def __init__(self, **params: t.Any) -> None:
        self._dark: bool | None = None
        self._drawn_dark: bool | None = None
        self._pane: t.Any = None
        self._wrapper: t.Any = None
        self._points = None
        super().__init__(**params)

    check_spec = staticmethod(check_deckgl)
    spec_fields = staticmethod(deckgl_fields)
    default_spec = staticmethod(deckgl_default)

    def _plan_view(self, spec, source, schema):
        if layer_type(spec["layers"][0]) != "DatashaderLayer":
            self._points = None
            if not self.selection.empty:
                self.selection = EMPTY
            return super()._plan_view(spec, source, schema)
        from panel_flowdash.views._points import PointMap

        def build(q, result):
            self._drawn_dark = None
            self._wrapper = None
            self._points = PointMap(self, spec, result)
            self._pane = self._points.pane
            self._last_frame = self._points.data.frame
            self._last_spec = spec
            if not self.selection.empty:
                self._update_highlights()
            return self._points.layout

        return PointMap.reader(self, spec, source, schema), build

    def __flowdash_selects__(self) -> bool:
        """Only a DatashaderLayer map publishes selections; an invalid spec may."""
        layers = self.spec.get("layers") if isinstance(self.spec, Mapping) else None
        if not isinstance(layers, list) or not layers or not isinstance(layers[0], Mapping):
            return True
        return layer_type(layers[0]) in (None, "DatashaderLayer")

    def _sync_container(self):
        # A disconnected input skips _plan_view. Release the column cache too.
        if self._rendered is None:
            self._points = self._pane = self._wrapper = None
        super()._sync_container()

    def _update_highlights(self):
        if self._points is not None:
            self._highlight_errors = self._points.highlight(self._linked_selections)
        else:
            super()._update_highlights()

    def _needed_columns(
        self, spec: dict[str, t.Any], schema: Mapping[str, ColumnMeta]
    ) -> list[str] | None:
        if any(e.strip() == "-" for e in _expressions(spec.get("layers"))):
            return None
        keep_set = deckgl_fields(spec)
        if not keep_set:
            return None
        raw = self.data if is_geodataframe(self.data) else getattr(self.data, "frame", self.data)
        native = getattr(raw, "to_native", lambda: raw)()
        geom = (
            getattr(getattr(native, "geometry", None), "name", None)
            if is_geodataframe(native)
            else None
        )
        keep = [c for c in schema if c in keep_set or (geom is not None and c == geom)]
        return keep or None

    def _style(self, dark: bool) -> dict[str, t.Any]:
        # Panel's DeckGL only rerenders on a ``configuration`` change, so the value is
        # toggled between two equivalent settings to apply the new basemap.
        return {
            "configuration": "{}" if dark else "",
            "stylesheets": [AssetSheet("deckgl-dark")] if dark else [],
        }

    def _layer_data(self, frame: nw.DataFrame[t.Any], layers: list[dict[str, t.Any]]) -> t.Any:
        native = frame.to_native()
        if is_geodataframe(native):
            return geometry_to_geojson(native, clockwise=False)
        if any(layer_type(layer) == "GeoJsonLayer" for layer in layers):
            raise ValueError(
                "A GeoJsonLayer needs geometry to draw, but this table has none. "
                "Either supply a GeoDataFrame with a geometry column, or use a Vega-Lite "
                "choropleth for named regions."
            )
        return None

    def _build_pane(
        self,
        spec: dict[str, t.Any],
        frame: nw.DataFrame[t.Any],
        queryable: Queryable,
    ) -> t.Any:
        rendered_spec = copy.deepcopy(spec)
        tooltip = rendered_spec.pop("tooltip", True)
        self._drawn_dark = None
        dark = self._dark if self._dark is not None else pn.config.theme == "dark"
        if "mapStyle" not in rendered_spec:
            self._drawn_dark = dark
            rendered_spec["mapStyle"] = BASEMAPS["dark" if dark else "light"]
        if "initialViewState" not in rendered_spec:
            rendered_spec["initialViewState"] = fit_view_state(rendered_spec, frame) or dict(
                WORLD_VIEW
            )
        color = SCHEME_COLORS.get(self._color_scheme() or "", SCHEME_COLORS["tableau10"])
        layers = rendered_spec.get("layers") or []
        for layer in layers:
            kind = layer_type(layer) or ""
            for prop in COLOR_PROPS.get(kind, ()):
                layer.setdefault(prop, color)
        data = self._layer_data(frame, layers)
        if data is not None:
            for layer in layers:
                layer["data"] = data

        style = self._style(bool(self._drawn_dark))
        structure = (_structure(rendered_spec), tooltip)
        if self._updates_in_place(structure):
            # New rows for the map on screen: deck.gl swaps its layers' data and
            # moves the camera, keeping the MapLibre basemap it already loaded.
            pane = self._pane
            pane.tags = []
            pane._columns = frame_to_columns(frame) if data is None else None
            # Rows live outside the spec, so an identical spec would otherwise
            # be a no-op and leave the old rows on screen.
            same_spec = pane.object == rendered_spec
            pane.param.update(object=rendered_spec, tooltips=tooltip, **style)
            if same_spec:
                pane.param.trigger("object")
            return self._wrapper
        pane = _DeckGLPane(
            rendered_spec, tooltips=tooltip, sizing_mode="stretch_both", margin=0, **style
        )
        pane._fd_structure = structure
        if data is None:
            pane._columns = frame_to_columns(frame)
        self._pane = pane
        guard = WebGLGuard(margin=0)
        wrapper = pn.ui.Column(guard, pane, sizing_mode="stretch_both", margin=0)
        self._wrapper = wrapper
        node = weakref.ref(self)

        def _follow(event: t.Any) -> None:
            if (view := node()) is not None:
                view._follow_theme(bool(event.new))

        wrapper.param.watch(_follow, "dark_theme")
        self._follow_theme(bool(wrapper.dark_theme))
        return wrapper

    def _updates_in_place(self, structure: tuple[t.Any, t.Any]) -> bool:
        """Whether the map on screen can take a spec with *structure* by swapping its rows.

        Only a plain deck.gl map this view built and still shows, with the same
        layers, basemap and tooltip. Once linked highlights have replaced its
        layers in the browser, Panel no longer maps them to their column sources,
        so new rows need a new map.
        """
        pane = self._pane
        return (
            self._wrapper is not None
            and self._rendered is self._wrapper
            and type(pane) is _DeckGLPane
            and not getattr(pane, "_fd_linked", False)
            and getattr(pane, "_fd_structure", None) == structure
        )

    def _highlight(self, predicates, filters):
        if self._pane is None or self._last_frame is None:
            return {}
        # Ordinary deck.gl layers only receive peer brushes.
        ready, remote, errors = prepare_highlights(self, filters or predicates)

        def update(masks):
            tags = [p.to_dict() for p in ready] + masks
            if tags:
                self._pane._fd_linked = True
            self._pane.tags = [dict(tag, filter=True) for tag in tags] if filters else tags

        highlight_rows(self, remote, update)
        return errors

    def _follow_theme(self, dark: bool) -> None:
        self._dark = dark
        pane = self._pane
        if self._drawn_dark is None or self._drawn_dark == dark or pane is None:
            return
        self._drawn_dark = dark
        if isinstance(pane.object, dict):
            style = self._style(dark)
            pane.param.update(
                object={**pane.object, "mapStyle": BASEMAPS["dark" if dark else "light"]},
                stylesheets=style["stylesheets"],
            )
            pane.configuration = style["configuration"]
            if (structure := getattr(pane, "_fd_structure", None)) is not None:
                pane._fd_structure = (
                    {**structure[0], "mapStyle": pane.object["mapStyle"]},
                    structure[1],
                )

    def _summary(self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any] | None) -> str:
        return map_summary(spec, frame, truncated=bool(self._truncated))


__all__ = [
    "BASEMAPS",
    "COLOR_PROPS",
    "DECKGL_ID",
    "DECKGL_MAX_ROWS",
    "EXAMPLE",
    "LATITUDE_NAMES",
    "LAYER_TYPES",
    "LONGITUDE_NAMES",
    "MAP_STYLES",
    "POSITION_PROPS",
    "SCHEME_COLORS",
    "SPEC_KEYS",
    "STRING_PROPS",
    "VIEW_TYPES",
    "WORLD_VIEW",
    "DeckGL",
    "check_deckgl",
    "deckgl_default",
    "deckgl_fields",
    "expression_names",
    "fit_view_state",
    "layer_fields",
    "layer_type",
    "map_summary",
    "position_columns",
    "tooltip_fields",
]
