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
import panel as pn
import param
from bokeh.events import DocumentReady
from bokeh.models import CustomJS
from panel.custom import JSComponent

from panel_flowdash.queryable import ColumnMeta, NarwhalsQueryable, Queryable, _unwrap_scalar
from panel_flowdash.ui.compiled import AssetSheet, stylesheet
from panel_flowdash.views._geo import (
    LATITUDE_NAMES,
    LONGITUDE_NAMES,
    geometry_to_geojson,
    is_geodataframe,
)
from panel_flowdash.views._resident import PREDICATE_TESTS
from panel_flowdash.views.base import (
    ChartView,
    frame_to_records,
    register_view,
    spec_param,
)

DECKGL_ID = "Views/DeckGL"

# Tile actions and MapLibre controls live in different shadow roots.
_MAP_CONTROLS = """
.maplibregl-ctrl-top-right, .mapboxgl-ctrl-top-right {
  top: var(--fd-map-controls-top, 0px);
}
"""

#: Maximum rows serialized to deck.gl in the browser to avoid exhausting WebGL memory.
DECKGL_MAX_ROWS = 50_000

LAYER_TYPES = frozenset(
    {
        "ArcLayer",
        "ColumnLayer",
        "ContourLayer",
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

DARK_ATTRIBUTION = AssetSheet("deckgl-dark").text()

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
_STRINGS = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_BRACKETS = re.compile(
    r"(?<![\w$.])(this|properties)\s*\[\s*('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\s*\]"
)
_NAMES = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?:\s*\.\s*([A-Za-z_$][\w$]*))?")
_CALL = re.compile(r"[\w$)\]]\s*\(")
_LITERALS = frozenset({"true", "false", "null"})
_HIDDEN = re.compile(r"(?<![\w$])(constructor|prototype|__proto__)(?![\w$])")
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


_HIGHLIGHT_LAYERS = (
    PREDICATE_TESTS
    + """
const plot = control
// Panel has already expanded the local column sources into layer records.
// Keep the full layers for the next brush and never sync those records back.
if (plot.layers !== plot._highlighted) plot._original = plot.layers
if (!plot._original || (!tests.length && !plot._highlighted)) return
const layers = !tests.length ? plot._original : plot._original.flatMap((layer, i) => {
  const rows = layer.data
  const data = rows.features ? {...rows, features: rows.features.filter(f => tests.every(test => test(f.properties)))}
                             : rows.filter(row => tests.every(test => test(row)))
  // DeckGL emits no brush of its own, so all predicates share one mode.
  if (control.tags[0].filter) return [{...layer, data}]
  return [{...layer, opacity: (layer.opacity ?? 1)*0.25},
          {...layer, id: '__selected_' + i, data}]
})
plot._highlighted = layers
plot.setv({layers}, {sync: false})
"""
)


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


def _unquote(literal: str) -> str:
    return re.sub(r"\\(.)", r"\1", literal[1:-1])


def expression_names(expression: str, feature: bool = False) -> tuple[set[str], set[str]]:
    """Return ``(columns, stray_names)`` read by a deck.gl ``@@=`` *expression*."""
    expression = expression.strip()
    if expression == "-":
        return set(), set()
    columns: set[str] = set()
    stray: set[str] = set()
    for match in _BRACKETS.finditer(expression):
        if match.group(1) == "properties" or not feature:
            columns.add(_unquote(match.group(2)))
    expression = _STRINGS.sub("''", _BRACKETS.sub("0", expression))
    for name, member in _NAMES.findall(expression):
        if name == "this" and member:
            name, member = member, ""
        if name in _LITERALS or name == "this":
            continue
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


def _check_value(where: str, key: str, value: t.Any, *, top: bool = False) -> None:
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
            _check_value(where, item_key, item)
    elif isinstance(value, list):
        for item in value:
            _check_value(where, key, item)
    elif isinstance(value, str):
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
    if any(re.search(r"[:/]", literal) for literal in _STRINGS.findall(expression)):
        raise ValueError(
            f'{name} has a string with ":" or "/" in "@@={expression}"; a map spec may not name '
            "URLs or paths."
        )
    if _CALL.search(_STRINGS.sub("''", expression)):
        raise ValueError(
            f'{name} calls a function in "@@={expression}"; deck.gl expressions take no function '
            'calls, so use arithmetic, comparisons and ?: instead, e.g. "@@=value * 10".'
        )
    if hidden := sorted(set(_HIDDEN.findall(expression))):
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
        _check_value("A view", "views", view, top=True)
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
        if any(
            not isinstance(v, (int, float))
            or isinstance(v, bool)
            or not math.isfinite(v)
            or abs(v) > bound
            for v in bounds
        ):
            continue
        found[prefix] = str(column)
    return found


def deckgl_default(schema: Mapping[str, t.Any] | None) -> dict[str, t.Any] | None:
    """Build a default scatter deck.gl spec from a Queryable or JSON *schema* with lon/lat columns."""
    schema = schema or {}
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
        lons = [_unwrap_scalar(v) for v in nw_frame[lon_col].to_list()]
        lats = [_unwrap_scalar(v) for v in nw_frame[lat_col].to_list()]
        valid_lon: list[float] = []
        valid_lat: list[float] = []
        for x, y in zip(lons, lats, strict=True):
            if (
                isinstance(x, (int, float))
                and not isinstance(x, bool)
                and isinstance(y, (int, float))
                and not isinstance(y, bool)
                and math.isfinite(x)
                and math.isfinite(y)
                and -180 <= x <= 180
                and -90 <= y <= 90
            ):
                valid_lon.append(float(x))
                valid_lat.append(float(y))
    except Exception:
        return None
    if not valid_lon:
        return None
    import numpy as np

    west, east = np.quantile(valid_lon, [0.01, 0.99])
    south, north = np.quantile(valid_lat, [0.01, 0.99])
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


class _LinkedDeck(pn.pane.DeckGL):
    def _get_model(self, *args, **kwargs):
        model = super()._get_model(*args, **kwargs)
        update = CustomJS(args={"control": model}, code=_HIGHLIGHT_LAYERS)
        model.js_on_change("tags", update)
        model.js_on_event(DocumentReady, update)
        return model


class WebGLGuard(JSComponent):
    """Lightweight browser-side WebGL availability check shown only when WebGL is unavailable."""

    available = param.Boolean(default=True)

    _esm = """
    export function render({ model }) {
      let ok = false;
      try {
        const canvas = document.createElement("canvas");
        ok = !!(canvas.getContext("webgl2") || canvas.getContext("webgl"));
      } catch (e) {
        ok = false;
      }
      model.available = ok;
      const el = document.createElement("div");
      el.style.display = ok ? "none" : "block";
      el.style.padding = "8px 12px";
      el.style.fontSize = "var(--fd-text-md, 0.8125rem)";
      el.style.color = "var(--mui-palette-text-secondary, inherit)";
      el.textContent = "WebGL is unavailable in this browser; deck.gl maps require WebGL.";
      return el;
    }
    """


@register_view(
    title="DeckGL Map",
    icon="map",
    extensions=["deckgl"],
    description=(
        "A deck.gl map over any Narwhals frame or Queryable with global filter, column "
        "projection, and row-limit push-down, automatic basemap theming, GeoDataFrame "
        "GeoJSON serialization, and WebGL-unavailable guard."
    ),
    summary="deck.gl map from layer specs such as scatterplot, arc, hexagon or GeoJSON.",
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
        Example: {json.dumps(EXAMPLE)}"""
    )

    row_limit = param.Integer(
        default=DECKGL_MAX_ROWS,
        bounds=(1, DECKGL_MAX_ROWS),
        label="Row limit",
        doc="Maximum rows serialized to deck.gl in the browser.",
    )

    themed = True
    _empty = "No map yet"

    def __init__(self, **params: t.Any) -> None:
        self._dark: bool | None = None
        self._drawn_dark: bool | None = None
        self._pane: pn.pane.DeckGL | None = None
        super().__init__(**params)

    check_spec = staticmethod(check_deckgl)
    spec_fields = staticmethod(deckgl_fields)
    default_spec = staticmethod(deckgl_default)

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
        sheets = [_MAP_CONTROLS]
        if dark:
            sheets.append(stylesheet("deckgl-dark"))
        return {"configuration": "{}" if dark else "", "stylesheets": sheets}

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
        return frame_to_records(frame)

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
        for layer in layers:
            layer["data"] = data

        pane = _LinkedDeck(
            rendered_spec,
            tooltips=tooltip,
            sizing_mode="stretch_both",
            margin=0,
            **self._style(bool(self._drawn_dark)),
        )
        self._pane = pane
        from panel.ui import Column

        guard = WebGLGuard(margin=0)
        wrapper = Column(guard, pane, sizing_mode="stretch_both", margin=0)
        node = weakref.ref(self)

        def _follow(event: t.Any) -> None:
            if (view := node()) is not None:
                view._follow_theme(bool(event.new))

        wrapper.param.watch(_follow, "dark_theme")
        self._follow_theme(bool(wrapper.dark_theme))
        return wrapper

    def _highlight(self, predicates, filters):
        if self._pane is None or self._last_frame is None:
            return {}
        # DeckGL has no selection output, so all its brushes come from peers.
        prepared, errors = NarwhalsQueryable(self._last_frame)._prepare_predicates(
            filters or predicates
        )
        self._pane.tags = [
            dict(p.to_dict(), filter=True) if filters else p.to_dict() for p, _ in prepared
        ]
        return {e.column: e.reason for e in errors}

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

    def _summary(self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any] | None) -> str:
        return map_summary(spec, frame, truncated=bool(self._truncated))


__all__ = [
    "BASEMAPS",
    "COLOR_PROPS",
    "DARK_ATTRIBUTION",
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
