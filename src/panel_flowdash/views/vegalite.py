"""Built-in Vega-Lite spec view backed by Narwhals and :class:`~panel_flowdash.queryable.Queryable`."""

from __future__ import annotations

import copy
import math
import re
import typing as t
from collections.abc import Mapping

import narwhals as nw
import numpy as np
import panel as pn
import param
from bokeh.events import DocumentReady
from bokeh.models import ColumnDataSource
from bokeh.util.serialization import convert_datetime_type, is_datetime_type
from panel.pane.vega import ds_as_cds

from panel_flowdash.queryable import (
    ColumnMeta,
    NarwhalsQueryable,
    Queryable,
    apply_predicates,
    queryable_frame,
)
from panel_flowdash.selection import DEBOUNCE, EMPTY, SELECTION_TYPE, Selection, link_selection
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.ui.node_preview import PREVIEW_KIND_KEY, preview_kinds
from panel_flowdash.ui.text import markdown_pane
from panel_flowdash.ui.tokens import m
from panel_flowdash.value_text import is_finite_number
from panel_flowdash.views._bins import Aggregate, Bins, plan_aggregate, plan_bins
from panel_flowdash.views._geo import geometry_to_geojson, is_geodataframe
from panel_flowdash.views._resident import highlight_rows, prepare_highlights, selection_callback
from panel_flowdash.views.base import (
    PREVIEW_ROWS,
    ChartView,
    _clean_cell,
    frame_to_columns,
    frame_to_records,
    register_view,
    spec_param,
)
from panel_flowdash.views.chart_design import (
    _DESIGN_HOOKS,
    TOP_CATEGORIES,
    YEARS,
    derived_title,
    drawn as drawn_chart,
    field_column,
    label_channels,
    vega_field,
)

VEGALITE_ID = "Views/VegaLite"
_BRUSHES = "__flowdash_brushes"
_SHAPES = "__flowdash_shapes"
_FILTERS = "__flowdash_filters"

COLOR_SCHEMES = [
    "tableau10",
    "category10",
    "set2",
    "dark2",
    "paired",
    "observable10",
    "blues",
    "greens",
    "teals",
    "oranges",
    "purples",
    "viridis",
    "magma",
]

MARKS = {"Bar": "bar", "Line": "line", "Area": "area", "Point": "point"}
FIELD_TYPES = ["nominal", "ordinal", "quantitative", "temporal", "geojson"]
AGGREGATES = {
    "None": None,
    "Sum": "sum",
    "Mean": "mean",
    "Median": "median",
    "Min": "min",
    "Max": "max",
    "Count": "count",
}
SORT = {
    "Default": None,
    "Largest first": "-y",
    "Smallest first": "y",
    "A to Z": "ascending",
    "Z to A": "descending",
}
LEGEND = {
    "Auto": "auto",
    "Top": "top",
    "Bottom": "bottom",
    "Left": "left",
    "Right": "right",
    "Off": "off",
}
SIZE = {"Fill tile": "fill", "Fixed": "fixed"}
FIXED_SIZE = {"width": 400, "height": 300}

VIEW_COMPOSITION_KEYS = ("concat", "hconcat", "vconcat", "facet", "repeat")
FACET_CHANNELS = ("row", "column", "facet")
URL_KEYS = ("url", "href", "baseURL")
_FIXED_AUTOSIZE = ("pad", "none")
_VIEW_SIZES = {
    "width": ("width", "continuousWidth", "discreteWidth"),
    "height": ("height", "continuousHeight", "discreteHeight"),
}
_COORDINATES = ("lon", "lng", "long", "longitude", "xlong", "lat", "latitude", "ylat")
_TEMPORAL_FORMATS = ("date", "datetime", "date-time")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?")


def is_compound_vegalite(spec: Mapping[str, t.Any]) -> bool:
    """Return whether *spec* lays out multiple views (composition or facet channels)."""
    if any(key in spec for key in VIEW_COMPOSITION_KEYS):
        return True
    views = [spec, *(layer for layer in spec.get("layer") or [] if isinstance(layer, Mapping))]
    return any(
        isinstance(view.get("encoding"), Mapping)
        and any(channel in view["encoding"] for channel in FACET_CHANNELS)
        for view in views
    )


def responsive_spec(spec: dict[str, t.Any]) -> dict[str, t.Any]:
    """Default omitted width/height to ``'container'`` unless fixed or compound."""
    autosize = spec.get("autosize")
    if isinstance(autosize, dict):
        autosize = autosize.get("type")
    if autosize in _FIXED_AUTOSIZE or is_compound_vegalite(spec):
        return spec
    config = spec.get("config")
    view = config.get("view") if isinstance(config, dict) else None
    view = view if isinstance(view, dict) else {}
    defaults = {
        dimension: "container"
        for dimension, keys in _VIEW_SIZES.items()
        if not any(key in view for key in keys)
    }
    return {**defaults, **spec}


def themed_spec(spec: dict[str, t.Any], scheme: str | None = None) -> dict[str, t.Any]:
    """Apply transparent background and optional dashboard colour *scheme* without mutating *spec*."""
    config = copy.deepcopy(spec.get("config")) if isinstance(spec.get("config"), dict) else {}
    config.setdefault("background", "transparent")
    if scheme:
        ranges = config.setdefault("range", {})
        for key in ("category", "ramp"):
            ranges.setdefault(key, {"scheme": scheme})
    return {**spec, "config": config}


#: Output fields Vega-Lite creates when a transform omits ``as``.
_DEFAULT_TRANSFORM_OUTPUTS = {
    "density": ("value", "density"),
    "fold": ("key", "value"),
    "quantile": ("prob", "value"),
}
_DATUM_REFERENCE = re.compile(
    r"""datum\s*(?:\.\s*([A-Za-z_$][\w$]*)|\[\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")\s*\])"""
)
_BARE_DATUM = re.compile(r"\bdatum\b(?!\s*(?:\.|\[\s*['\"]))")
_EXPRESSION_KEYS = ("calculate", "filter", "test", "expr")


def _extract_as_keys(transforms: list[t.Any]) -> set[str]:
    names: set[str] = set()
    for step in transforms:
        if not isinstance(step, dict):
            continue
        for key, outputs in _DEFAULT_TRANSFORM_OUTPUTS.items():
            if key in step and "as" not in step:
                names.update(outputs)
        as_val = step.get("as")
        if isinstance(as_val, str):
            names.add(as_val)
        elif isinstance(as_val, list):
            names.update(str(v) for v in as_val if isinstance(v, str))
        for key in ("aggregate", "window", "joinaggregate"):
            ops = step.get(key)
            if isinstance(ops, list):
                for op in ops:
                    if isinstance(op, dict) and isinstance(op.get("as"), str):
                        names.add(op["as"])
    return names


def _transform_fields(spec: t.Any) -> set[str]:
    fields: set[str] = set()
    if isinstance(spec, dict):
        if isinstance(spec.get("transform"), list):
            fields |= _extract_as_keys(spec["transform"])
        for value in spec.values():
            fields |= _transform_fields(value)
    elif isinstance(spec, list):
        for item in spec:
            fields |= _transform_fields(item)
    return fields


def _raw_field_references(spec: t.Any) -> set[str]:
    refs: set[str] = set()

    def walk(node: t.Any) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                if key == "field" and isinstance(val, str):
                    refs.add(val)
                elif key in ("fold", "groupby", "fields") and isinstance(val, list):
                    refs.update(item for item in val if isinstance(item, str))
                else:
                    walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(spec)
    return refs


def _all_strings(value: t.Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _all_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _all_strings(v)]
    return []


def _expression_strings(spec: t.Any) -> list[str]:
    found: list[str] = []
    if isinstance(spec, dict):
        for key, value in spec.items():
            if key in _EXPRESSION_KEYS:
                found.extend(_all_strings(value))
            else:
                found.extend(_expression_strings(value))
    elif isinstance(spec, list):
        for item in spec:
            found.extend(_expression_strings(item))
    return found


def expression_fields(spec: t.Any) -> set[str] | None:
    """Return columns read through ``datum`` in expressions, or None if they can't be known."""
    names: set[str] = set()
    for text in _expression_strings(spec):
        if _BARE_DATUM.search(text):
            return None
        for ident, single, double in _DATUM_REFERENCE.findall(text):
            names.add(ident or single or double)
    return names


def _has_transform(spec: t.Any, key: str) -> bool:
    if isinstance(spec, dict):
        steps = spec.get("transform")
        if isinstance(steps, list) and any(isinstance(s, dict) and key in s for s in steps):
            return True
        return any(_has_transform(v, key) for v in spec.values())
    if isinstance(spec, list):
        return any(_has_transform(v, key) for v in spec)
    return False


def _transform_strings(spec: t.Any) -> set[str]:
    """Return every string a transform step holds (except ``as``), as candidate column names."""
    names: set[str] = set()
    if isinstance(spec, dict):
        steps = spec.get("transform")
        if isinstance(steps, list):

            def collect(node: t.Any) -> None:
                if isinstance(node, str):
                    names.add(node)
                elif isinstance(node, dict):
                    for key, value in node.items():
                        if key != "as":
                            collect(value)
                elif isinstance(node, list):
                    for item in node:
                        collect(item)

            collect(steps)
        for value in spec.values():
            names |= _transform_strings(value)
    elif isinstance(spec, list):
        for item in spec:
            names |= _transform_strings(item)
    return names


def vegalite_fields(spec: t.Any) -> set[str]:
    """Return the unescaped input column names referenced by a Vega-Lite *spec*."""
    if not isinstance(spec, dict):
        return set()
    derived = _transform_fields(spec)
    return {field_column(name) for name in _raw_field_references(spec)} - derived


def _has_key(spec: t.Any, keys: tuple[str, ...]) -> bool:
    if isinstance(spec, dict):
        return any(key in keys or _has_key(value, keys) for key, value in spec.items())
    if isinstance(spec, list):
        return any(_has_key(item, keys) for item in spec)
    return False


def _fix_comma_number_formats(spec: t.Any) -> None:
    if isinstance(spec, dict):
        for key, value in spec.items():
            if key in ("format", "numberFormat") and value == ",":
                spec[key] = ",~r"
            else:
                _fix_comma_number_formats(value)
    elif isinstance(spec, list):
        for item in spec:
            _fix_comma_number_formats(item)


def check_vegalite(spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
    """Validate and normalize a Vega-Lite *spec* against *columns*, or raise ``ValueError``."""
    if not isinstance(spec, dict):
        raise ValueError("The spec must be a Vega-Lite JSON object.")
    spec = copy.deepcopy(spec)
    if isinstance(spec.get("data"), dict) and set(spec["data"]) <= {"name"}:
        spec.pop("data")
    spec.pop("usermeta", None)
    if _has_key(spec, ("data", "datasets")):
        raise ValueError(
            "The chart's data comes from the data input; remove `data` and `datasets` from the spec."
        )
    if _has_key(spec, URL_KEYS):
        raise ValueError(
            "Charts may not load or link to URLs; remove `url`, `href`, and `baseURL` from the spec."
        )
    if any(isinstance(view.get("selection"), dict) for view in _all_views(spec)):
        raise ValueError(
            "`selection` is Vega-Lite v4 syntax; define selections with `params` and `select` instead."
        )
    if not any(
        key in spec for key in ("mark", "layer", "concat", "hconcat", "vconcat", "facet", "repeat")
    ):
        raise ValueError(
            "The Vega-Lite spec must define a `mark`, `layer`, or composition (`hconcat`, `vconcat`, `concat`, `facet`, `repeat`)."
        )
    if columns and not _has_transform(spec, "pivot"):
        derived = _transform_fields(spec)
        references = {field_column(name) for name in _raw_field_references(spec)}
        # Allow GeoJSON property paths like properties.value when a geoshape mark is used.
        unknown = {
            name
            for name in references - set(columns) - derived
            if not name.startswith("properties.")
        }
        if unknown:
            raise ValueError(
                f"The spec references fields the data does not have: {', '.join(sorted(unknown))}. "
                f"Its columns are: {', '.join(columns)}."
            )
    _fix_comma_number_formats(spec)
    return spec


def _all_views(spec: t.Any) -> list[dict[str, t.Any]]:
    if not isinstance(spec, dict):
        return []
    views = [spec]
    for key in ("layer", "concat", "hconcat", "vconcat"):
        for view in spec.get(key) or []:
            views.extend(_all_views(view))
    views.extend(_all_views(spec.get("spec")))
    return views


def _select_params(spec: t.Any) -> list[dict[str, t.Any]]:
    return [
        p
        for view in _all_views(spec)
        for p in view.get("params") or ()
        if isinstance(p, dict) and p.get("select")
    ]


def _aggregates(view: dict[str, t.Any]) -> bool:
    encoding = view.get("encoding") or {}
    if any(isinstance(c, dict) and c.get("aggregate") for c in encoding.values()):
        return True
    return any(
        isinstance(step, dict) and "aggregate" in step for step in view.get("transform") or ()
    )


def _repeating_time_unit(unit: t.Any) -> bool:
    unit = unit.get("unit") if isinstance(unit, dict) else unit
    if not isinstance(unit, str):
        return False
    return not unit.removeprefix("binned").removeprefix("utc").startswith("year")


def selection_warnings(spec: dict[str, t.Any]) -> list[str]:
    """Return warnings for selection params that cannot filter other views exactly."""
    params = _select_params(spec)
    if not params:
        return []
    warnings_list: list[str] = []
    kinds = {
        p["select"] if isinstance(p["select"], str) else p["select"].get("type") for p in params
    }
    if "interval" in kinds:
        for view in _all_views(spec):
            for channel in (view.get("encoding") or {}).values():
                if not isinstance(channel, dict) or not isinstance(channel.get("field"), str):
                    continue
                field, bins = channel["field"], channel.get("bin")
                if (
                    bins
                    and _aggregates(view)
                    and not (isinstance(bins, dict) and bins.get("step"))
                ):
                    warnings_list.append(
                        f"The brush on the binned field {field!r} cannot select whole bins, since "
                        "Vega derives them from the data; give the bin a fixed step, e.g. "
                        '`"bin": {"step": 10}`, so a filter keeps the bins the chart highlights.'
                    )
                if _repeating_time_unit(channel.get("timeUnit")):
                    warnings_list.append(
                        f"A brush on {field!r} by a repeating time unit selects the same period of "
                        "every year, which a filter cannot apply; use a unit that starts with the "
                        "year, e.g. 'yearmonth'."
                    )
    for p in params:
        select = p["select"]
        if (
            isinstance(select, dict)
            and select.get("type") == "point"
            and not (select.get("fields") or select.get("encodings"))
        ):
            warnings_list.append(
                f"The point selection {p.get('name')!r} names no fields, so it selects rows by "
                "position and no filter can use it; give it `fields`."
            )
    return list(dict.fromkeys(warnings_list))


def _is_id(name: str) -> bool:
    lowered = name.lower()
    if lowered in ("id", "index") or lowered.endswith("_id"):
        return True
    return lowered in _COORDINATES or lowered.rsplit("_", 1)[-1] in _COORDINATES


def _named_year_meta(name: str, kind: str, hi: t.Any = None) -> bool:
    lowered = name.lower()
    if not (
        lowered in ("year", "yr")
        or lowered.endswith(("_year", "_yr"))
        or lowered.startswith("year_")
    ):
        return False
    return kind == "integer" or not is_finite_number(hi) or hi <= YEARS[1]


def _is_date_text_enum(enum: t.Any) -> bool:
    values = [
        v for v in (enum or []) if v is not None and not (isinstance(v, float) and math.isnan(v))
    ]
    return bool(values) and all(
        isinstance(v, str) and _ISO_DATE.fullmatch(v.strip()) for v in values
    )


def schema_kinds(schema: Mapping[str, t.Any] | None) -> dict[str, list[str]]:
    """Classify columns of a Queryable or JSON *schema* into temporal, year, numeric, categorical."""
    kinds: dict[str, list[str]] = {"temporal": [], "year": [], "numeric": [], "categorical": []}
    integers: list[str] = []
    in_range: list[str] = []
    for name, entry in (schema or {}).items():
        if name == "__len__":
            continue
        col = str(name)
        if isinstance(entry, ColumnMeta):
            kind = entry.kind or "other"
            if kind in ("datetime", "date"):
                kinds["temporal"].append(col)
            elif kind in ("integer", "number") and _named_year_meta(col, kind):
                kinds["year"].append(col)
            elif kind == "number" and not _is_id(col):
                kinds["numeric"].append(col)
            elif kind == "integer" and not _is_id(col):
                integers.append(col)
            elif kind in ("boolean", "categorical", "string"):
                kinds["categorical"].append(col)
            continue
        if not isinstance(entry, Mapping):
            continue
        enum = entry.get("enum")
        if (
            isinstance(enum, list)
            and enum
            and all(v is None or (isinstance(v, float) and math.isnan(v)) for v in enum)
        ):
            continue
        bounds = [entry[k] for k in ("inclusiveMinimum", "inclusiveMaximum") if k in entry]
        jtype = entry.get("type")
        if jtype in ("number", "integer") and any(not is_finite_number(v) for v in bounds):
            continue
        if entry.get("format") in _TEMPORAL_FORMATS or (
            jtype == "string" and _is_date_text_enum(enum)
        ):
            kinds["temporal"].append(col)
        elif jtype in ("number", "integer") and _named_year_meta(
            col, str(jtype), entry.get("inclusiveMaximum")
        ):
            kinds["year"].append(col)
        elif (
            jtype == "integer"
            and is_finite_number(entry.get("inclusiveMinimum"))
            and is_finite_number(entry.get("inclusiveMaximum"))
            and YEARS[0] <= entry["inclusiveMinimum"] <= entry["inclusiveMaximum"] <= YEARS[1]
            and not _is_id(col)
        ):
            in_range.append(col)
        elif jtype == "number" and not _is_id(col):
            kinds["numeric"].append(col)
        elif jtype == "integer" and not _is_id(col):
            integers.append(col)
        elif jtype == "boolean" or (jtype == "string" and not entry.get("format")):
            kinds["categorical"].append(col)
    kinds["numeric"] += integers
    kinds["year" if kinds["numeric"] else "numeric"] += in_range
    return kinds


def _line(x: str, x_type: str, y: str) -> dict[str, t.Any]:
    return {
        "mark": "line",
        "encoding": {
            "x": {"field": vega_field(x), "type": x_type},
            "y": {"field": vega_field(y), "aggregate": "sum", "type": "quantitative"},
        },
    }


def _vega_lite_default_raw(schema: Mapping[str, t.Any] | None) -> dict[str, t.Any] | None:
    kinds = schema_kinds(schema)
    numeric = kinds["numeric"]
    if not numeric:
        return None
    y = numeric[0]
    if kinds["temporal"]:
        return _line(kinds["temporal"][0], "temporal", y)
    if kinds["year"]:
        return _line(kinds["year"][0], "ordinal", y)
    if kinds["categorical"]:
        category = kinds["categorical"][0]
        if schema:
            for name in kinds["categorical"]:
                entry = schema.get(name)
                if isinstance(entry, Mapping) and entry.get("enum"):
                    category = name
                    break
        spec: dict[str, t.Any] = {
            "mark": "bar",
            "encoding": {
                "x": {"field": vega_field(category), "type": "nominal", "sort": "-y"},
                "y": {"field": vega_field(y), "aggregate": "sum", "type": "quantitative"},
            },
        }
        entry = (schema or {}).get(category)
        is_bool = (isinstance(entry, ColumnMeta) and entry.kind == "boolean") or (
            isinstance(entry, Mapping) and entry.get("type") == "boolean"
        )
        enum = entry.get("enum") if isinstance(entry, Mapping) else None
        if not is_bool and not (isinstance(enum, list) and len(enum) <= TOP_CATEGORIES):
            spec["transform"] = [
                {
                    "aggregate": [{"op": "sum", "field": vega_field(y), "as": y}],
                    "groupby": [vega_field(category)],
                },
                {
                    "window": [{"op": "row_number", "as": "_rank"}],
                    "sort": [{"field": vega_field(y), "order": "descending"}],
                },
                {"filter": f"datum._rank <= {TOP_CATEGORIES}"},
            ]
        return spec
    if len(numeric) > 1:
        return {
            "mark": "point",
            "encoding": {
                "x": {"field": vega_field(numeric[0]), "type": "quantitative"},
                "y": {"field": vega_field(numeric[1]), "type": "quantitative"},
            },
        }
    return {
        "mark": "bar",
        "encoding": {
            "x": {"field": vega_field(y), "bin": True, "type": "quantitative"},
            "y": {"aggregate": "count", "type": "quantitative"},
        },
    }


def vega_lite_default(schema: Mapping[str, t.Any] | None) -> dict[str, t.Any] | None:
    """Build a sensible default Vega-Lite spec from a Queryable or JSON *schema*."""
    spec = _vega_lite_default_raw(schema)
    if spec is not None and (title := derived_title(spec)):
        spec["title"] = title
    return spec


def _mark_obj(spec: dict[str, t.Any]) -> dict[str, t.Any]:
    mark = spec.get("mark")
    if not isinstance(mark, dict):
        mark = spec["mark"] = {} if mark is None else {"type": mark}
    return mark


def _drop_from_mark(spec: dict[str, t.Any], key: str) -> None:
    mark = spec.get("mark")
    if not isinstance(mark, dict):
        return
    mark.pop(key, None)
    if set(mark) == {"type"}:
        spec["mark"] = mark["type"]


def _get_mark_type(spec: dict[str, t.Any]) -> t.Any:
    mark = spec.get("mark")
    return mark.get("type") if isinstance(mark, dict) else mark


def _set_mark_type(spec: dict[str, t.Any], value: t.Any) -> None:
    if isinstance(spec.get("mark"), dict):
        spec["mark"]["type"] = value
    else:
        spec["mark"] = value


def _get_points(spec: dict[str, t.Any]) -> bool:
    mark = spec.get("mark")
    return isinstance(mark, dict) and bool(mark.get("point"))


def _set_points(spec: dict[str, t.Any], value: bool) -> None:
    if value:
        _mark_obj(spec)["point"] = True
    else:
        _drop_from_mark(spec, "point")


def _get_tooltip(spec: dict[str, t.Any]) -> t.Any:
    encoding = spec.get("encoding")
    if isinstance(encoding, dict) and encoding.get("tooltip") is not None:
        return encoding["tooltip"]
    mark = spec.get("mark")
    return mark.get("tooltip") if isinstance(mark, dict) else None


def _set_tooltip(spec: dict[str, t.Any], value: bool) -> None:
    if value:
        _mark_obj(spec)["tooltip"] = True
    else:
        _drop_from_mark(spec, "tooltip")


def _get_size(spec: dict[str, t.Any]) -> str:
    fixed = any(isinstance(spec.get(key), (int, float)) for key in FIXED_SIZE)
    return "fixed" if fixed else "fill"


def _set_size(spec: dict[str, t.Any], value: str) -> None:
    for key, default in FIXED_SIZE.items():
        if value == "fill":
            spec.pop(key, None)
        elif not isinstance(spec.get(key), (int, float)):
            spec[key] = default


def _pixels(key: str):
    def get(spec: dict[str, t.Any]) -> t.Any:
        value = spec.get(key)
        return value if isinstance(value, (int, float)) else None

    def set_(spec: dict[str, t.Any], value: t.Any) -> None:
        if value is None:
            spec.pop(key, None)
        else:
            spec[key] = value

    return get, set_


def _single_view(spec: dict[str, t.Any]) -> bool | str:
    if is_compound_vegalite(spec):
        return "This chart is faceted, repeated or concatenated, so its size, mark and fields are set in the spec."
    if "layer" in spec:
        return "This chart has layers, so its mark and fields are set in the spec."
    return True


def _unsized(spec: dict[str, t.Any]) -> bool | str:
    if is_compound_vegalite(spec):
        return _single_view(spec)
    return True


def _fixed(spec: dict[str, t.Any]) -> bool | str:
    unsized = _unsized(spec)
    return unsized if unsized is not True else _get_size(spec) == "fixed"


def _points_enabled(spec: dict[str, t.Any]) -> bool | str:
    single = _single_view(spec)
    return single if single is not True else _get_mark_type(spec) in ("line", "area")


def _get_title(spec: dict[str, t.Any]) -> t.Any:
    value = spec.get("title")
    return value.get("text") if isinstance(value, dict) else value


def _set_title(spec: dict[str, t.Any], value: t.Any) -> None:
    current = spec.get("title")
    if isinstance(current, dict):
        if value is None:
            current.pop("text", None)
        else:
            current["text"] = value
    elif value is None:
        spec.pop("title", None)
    else:
        spec["title"] = value


def _obj(value: t.Any) -> dict[str, t.Any]:
    return value if isinstance(value, dict) else {}


def _get_color_scheme(spec: dict[str, t.Any]) -> t.Any:
    category = _obj(_obj(spec.get("config")).get("range")).get("category")
    if isinstance(category, dict) and set(category) == {"scheme"}:
        return category["scheme"]
    return category


def _set_color_scheme(spec: dict[str, t.Any], value: t.Any) -> None:
    if not isinstance(spec.get("config"), dict):
        spec["config"] = {}
    config = spec["config"]
    if not isinstance(config.get("range"), dict):
        config["range"] = {}
    ranges = config["range"]
    for key in ("category", "ramp"):
        if value is None:
            ranges.pop(key, None)
        else:
            ranges[key] = {"scheme": value}
    if not ranges:
        config.pop("range")
    if not config:
        spec.pop("config")


def _get_legend(spec: dict[str, t.Any]) -> str:
    config = _obj(_obj(spec.get("config")).get("legend"))
    if config.get("disable"):
        return "off"
    return config.get("orient", "auto")


def _set_legend(spec: dict[str, t.Any], value: str) -> None:
    if not isinstance(spec.get("config"), dict):
        spec["config"] = {}
    config = spec["config"]
    if not isinstance(config.get("legend"), dict):
        config["legend"] = {}
    legend_cfg = config["legend"]
    legend_cfg.pop("disable", None)
    legend_cfg.pop("orient", None)
    if value == "off":
        legend_cfg["disable"] = True
    elif value != "auto":
        legend_cfg["orient"] = value
    if not legend_cfg:
        config.pop("legend")
    if not config:
        spec.pop("config")


def _build_vegalite_settings() -> list[SpecSetting]:
    width_get, width_set = _pixels("width")
    height_get, height_set = _pixels("height")
    return [
        SpecSetting(
            "mark.type",
            label="Mark",
            widget="radio",
            options=MARKS,
            group="Chart",
            get=_get_mark_type,
            set=_set_mark_type,
            restrict=False,
            enabled=_single_view,
        ),
        SpecSetting(
            "mark.point",
            label="Points",
            widget="switch",
            group="Chart",
            get=_get_points,
            set=_set_points,
            default=False,
            enabled=_points_enabled,
        ),
        SpecSetting(
            "encoding.x.field",
            label="X",
            widget="select",
            group="Chart",
            choices="columns",
            of="data",
            restrict=False,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.x.type",
            label="X type",
            widget="select",
            group="Chart",
            options=FIELD_TYPES,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.y.field",
            label="Y",
            widget="select",
            group="Chart",
            choices="columns",
            of="data",
            restrict=False,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.y.type",
            label="Y type",
            widget="select",
            group="Chart",
            options=FIELD_TYPES,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.y.aggregate",
            label="Aggregate",
            widget="select",
            group="Chart",
            options=AGGREGATES,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.x.sort",
            label="Sort X",
            widget="select",
            group="Chart",
            options=SORT,
            restrict=False,
            enabled=_single_view,
        ),
        SpecSetting(
            "encoding.color.field",
            label="Colour by",
            widget="select",
            group="Chart",
            choices="columns",
            of="data",
            restrict=False,
            enabled=_single_view,
        ),
        SpecSetting(
            "size",
            label="Size",
            widget="radio",
            options=SIZE,
            default="fill",
            group="Size and style",
            get=_get_size,
            set=_set_size,
            covers=("width", "height"),
            enabled=_unsized,
            doc="Fill the tile, or a fixed width and height in pixels.",
        ),
        SpecSetting(
            "width",
            label="Width",
            widget="integer",
            group="Size and style",
            get=width_get,
            set=width_set,
            enabled=_fixed,
        ),
        SpecSetting(
            "height",
            label="Height",
            widget="integer",
            group="Size and style",
            get=height_get,
            set=height_set,
            enabled=_fixed,
        ),
        SpecSetting(
            "config.range.category",
            label="Colours",
            widget="select",
            options={"Follow dashboard": None, **{s: s for s in COLOR_SCHEMES}},
            group="Size and style",
            get=_get_color_scheme,
            set=_set_color_scheme,
            covers=("config.range.ramp",),
            restrict=False,
        ),
        SpecSetting(
            "config.legend.orient",
            label="Legend",
            widget="select",
            options=LEGEND,
            default="auto",
            group="Size and style",
            get=_get_legend,
            set=_set_legend,
            covers=("config.legend.disable",),
        ),
        SpecSetting(
            "mark.tooltip",
            label="Tooltips",
            widget="switch",
            default=False,
            group="Size and style",
            get=_get_tooltip,
            set=_set_tooltip,
            enabled=_single_view,
        ),
        SpecSetting("title", label="Title", group="Labels", get=_get_title, set=_set_title),
        SpecSetting("encoding.x.title", label="X title", group="Labels", enabled=_single_view),
        SpecSetting("encoding.y.title", label="Y title", group="Labels", enabled=_single_view),
    ]


VEGA_LITE_SETTINGS: list[SpecSetting] = _build_vegalite_settings()


def _escape_field_names(spec: t.Any, columns: set[str]) -> t.Any:
    if isinstance(spec, list):
        return [_escape_field_names(item, columns) for item in spec]
    if not isinstance(spec, dict):
        return spec
    out = {k: _escape_field_names(v, columns) for k, v in spec.items()}
    for key, value in out.items():
        if key == "field" and isinstance(value, str) and value in columns:
            out[key] = re.sub(r"([.\[\]])", r"\\\1", value)
        elif key in ("fold", "groupby", "fields") and isinstance(value, list):
            out[key] = [
                re.sub(r"([.\[\]])", r"\\\1", item)
                if isinstance(item, str) and item in columns
                else item
                for item in value
            ]
    return out


def _detect_theme() -> str:
    if pn.config.theme == "dark":
        return "dark"
    curdoc = pn.state.curdoc
    template = pn.state._templates.get(curdoc) if curdoc else pn.state._template
    if template is not None:
        theme = getattr(template, "theme", None)
        if theme is not None and "dark" in getattr(theme, "__name__", "").lower():
            return "dark"
    return "light"


def _apply_dark_text_default(spec: dict[str, t.Any], theme: str | None) -> dict[str, t.Any]:
    config = spec.get("config") or {}
    text = config.get("text") or {}
    if theme != "dark" or "color" in text or "fill" in text:
        return spec
    return {**spec, "config": {**config, "text": {**text, "color": "#ffffff"}}}


def _chart_summary(
    spec: dict[str, t.Any], frame: nw.DataFrame[t.Any] | None, truncated: int | None = None
) -> str:
    title = _get_title(spec)
    mark = _get_mark_type(spec)
    prefix = (
        str(title)
        if isinstance(title, str) and title.strip()
        else (f"{str(mark).capitalize()} chart" if mark else "Vega-Lite chart")
    )
    if frame is None:
        return prefix
    n = len(frame)
    text = f"{prefix}, {n:,} row{'' if n == 1 else 's'}"
    return f"{prefix}, first {n:,} rows (more not shown)" if truncated else text


def _selection_tuple(predicates, geo, temporal=()):
    # One Vega selection tuple ANDs its fields, even repeated ranges on one field.
    fields, values, missed = [], [], {}
    for p in predicates:
        field = vega_field(p.field)
        if geo:
            field = f"properties.{field}"
        # Vega parses encoded temporal fields as dates and compares them in
        # epoch milliseconds. Other columns retain the original ISO strings.
        args = [
            convert_datetime_type(v)
            if p.field in temporal and is_datetime_type(v)
            else _clean_cell(v)
            for v in p.values
        ]
        if p.op == "range" and None not in args:
            kind = {"both": "R", "left": "R-RE", "right": "R-LE", "neither": "R-E"}[p.closed]
            value = args
        elif p.op in ("in", "eq"):
            kind, value = "E", args
        elif p.op in ("lt", "le", "gt", "ge"):
            kind = {"lt": "E-LT", "le": "E-LTE", "gt": "E-GT", "ge": "E-GTE"}[p.op]
            value = args[0]
        elif p.op == "range":
            if args[0] is None:
                kind, value = ("E-LTE" if p.closed in ("right", "both") else "E-LT"), args[1]
            else:
                kind, value = ("E-GTE" if p.closed in ("left", "both") else "E-GT"), args[0]
        else:
            missed[p.field] = f"cannot highlight a {p.op!r} predicate"
            continue
        fields.append({"type": kind, "field": field})
        values.append(value)
    return {"unit": [0], "fields": [fields], "values": [values], "active": [bool(fields)]}, missed


def _layer_sort(encoding):
    for axis, other in (("x", "y"), ("y", "x")):
        group, measure = encoding.get(axis, {}), encoding.get(other, {})
        if not group.get("field") or "aggregate" in group:
            continue
        sort = group.get("sort")
        if sort in (other, f"-{other}"):
            sort = {
                "encoding": other,
                "order": "descending" if sort.startswith("-") else "ascending",
            }
        if not isinstance(sort, dict):
            continue
        if sort.get("encoding") == other:
            sort = {**sort, "op": measure.get("aggregate", "sum"), "field": measure.get("field")}
        if "op" in sort:
            return group, measure, sort
    return None


def _filter_spec(spec):
    # Filter before the chart's transforms and shared sort keys, even when
    # the chart cannot display a separate highlight layer.
    spec["transform"] = [
        {"calculate": "0", "as": "__fd_key"},
        # Both masks index the original rows, before peer and chart filters.
        {"window": [{"op": "row_number", "as": "__fd_row"}]},
        {
            "lookup": "__fd_key",
            "from": {"data": {"name": _SHAPES}, "key": "unit", "fields": ["mask", "filterMask"]},
            "as": ["__fd_mask", "__fd_filter_mask"],
        },
        {"filter": "!datum.__fd_filter_mask || datum.__fd_filter_mask[datum.__fd_row - 1]"},
        {
            "lookup": "__fd_key",
            "from": {"data": {"name": _FILTERS}, "key": "unit", "fields": ["active"]},
            "as": ["__fd_filter"],
        },
        {"filter": f"!datum.__fd_filter || vlSelectionTest('{_FILTERS}', datum)"},
        *spec.get("transform", []),
    ]


def _highlight_spec(spec, columns) -> str | None:
    aggregate = _aggregates(spec)
    encoding = spec.setdefault("encoding", {})
    transforms = spec.get("transform", [])
    shared = []
    if aggregate and (layer_sort := _layer_sort(encoding)):
        group, measure, sort = layer_sort
        if "bin" in group and group["bin"] is not False:
            return "Cannot highlight a chart sorted by a measure on a binned axis."
        derived = _extract_as_keys(transforms)
        if derived.intersection((group["field"], measure.get("field"), sort.get("field"))) or any(
            "filter" not in step and "calculate" not in step for step in transforms
        ):
            return "Cannot highlight a sorted chart with these data transforms."
        # Vega-Lite unions the layers' domains. Compute one sort key per group
        # before the brush filter, so selected rows never count twice.
        shared.extend(transforms)
        used = derived.union(columns)
        groupby = group["field"]
        if unit := group.get("timeUnit"):
            # Rank the displayed periods, not the individual timestamps within them.
            period = "__fd_period"
            while period in used or f"{period}_end" in used:
                period += "_"
            shared.append({"timeUnit": unit, "field": groupby, "as": period})
            groupby = period
        name = "__fd_order"
        while name in used:
            name += "_"
        key = {"op": sort["op"], "as": name}
        if sort.get("field") and sort["op"] != "count":
            key["field"] = sort["field"]
        shared.append({"joinaggregate": [key], "groupby": [groupby]})
        group["sort"] = {"op": "max", "field": name, "order": sort.get("order", "ascending")}
        transforms = []
    # Vega-Lite drops unreferenced datasets at compile time. Look up the active
    # bit so a change to the single selection tuple also invalidates the marks.
    selected = (
        f"(!datum.__fd_active || vlSelectionTest('{_BRUSHES}', datum)) && "
        "(!datum.__fd_mask || datum.__fd_mask[datum.__fd_row - 1])"
    )
    spec["transform"] = [
        *shared,
        {
            "lookup": "__fd_key",
            "from": {"data": {"name": _BRUSHES}, "key": "unit", "fields": ["active"]},
            "as": ["__fd_active"],
        },
    ]
    if not aggregate and _get_mark_type(spec) not in ("line", "area", "trail"):
        spec["transform"].extend(transforms)
        # Leave the fallback to Vega-Lite so mark and theme opacity still apply.
        opacity = encoding.setdefault("opacity", {})
        dim = {"test": f"!({selected})", "value": 0.25}
        condition = opacity.get("condition")
        if condition:
            conditions = condition if isinstance(condition, list) else [condition]
            opacity["condition"] = [dim, *conditions]
        else:
            opacity["condition"] = dim
        return
    # Filter before reducing rows into aggregates or a single line path.
    mark = spec.pop("mark")
    # Do not darken translucent marks by painting the same rows twice.
    active = (
        f"(length(data('{_BRUSHES}')) && data('{_BRUSHES}')[0].active) || "
        f"(length(data('{_SHAPES}')) && data('{_SHAPES}')[0].mask)"
    )
    # Keep any opacity field in the group-by, even on the hidden layer, so
    # its totals do not change the shared axis domain.
    background = {
        **encoding.get("opacity", {}),
        "condition": [{"test": active, "value": 0.25}, {"test": "true", "value": 0}],
    }
    base = {"mark": mark, "encoding": {"opacity": background}, "transform": transforms}
    foreground = {"mark": mark, "transform": [{"filter": selected}, *transforms]}
    if params := spec.pop("params", None):
        base["params"] = params
    spec["layer"] = [base, foreground]


def _point_tuples(raw, select, encoding):
    if not isinstance(select, dict) or select.get("type") != "point":
        return []
    fields = set(select.get("fields", ()))
    for axis in select.get("encodings", ()):
        channel = encoding.get(axis)
        if not isinstance(channel, dict) or "field" not in channel:
            return []
        fields.add(channel["field"])
    if not fields:
        return []
    # Panel emits one object per field, in point order. Vega-Lite needs
    # one complete tuple per point, including after a change of projection.
    points, point = [], {}
    for item in raw:
        if (
            not isinstance(item, dict)
            or not item
            or point.keys() & item.keys()
            or not fields.issuperset(item)
        ):
            return []
        point.update(item)
        if point.keys() == fields:
            points.append(point)
            point = {}
    return [] if point else points


def _restore_brush(spec, previous):
    restored = {}
    if previous is None:
        return restored
    for param_spec in _select_params(spec):
        name = param_spec["name"]
        raw = getattr(previous.selection, name, None)
        if not raw:
            continue
        if isinstance(raw, dict):
            value = {
                axis: raw[channel["field"]]
                for axis, channel in spec.get("encoding", {}).items()
                if axis in ("x", "y") and isinstance(channel, dict) and channel.get("field") in raw
            }
        else:
            value = _point_tuples(raw, param_spec["select"], spec.get("encoding", {}))
        if value:
            param_spec["value"] = value
            restored[name] = raw
    return restored


def _records_only(spec: t.Any) -> bool:
    """Whether *spec* holds its rows as plain records under ``data.values`` and nowhere else."""
    if not isinstance(spec, dict) or "datasets" in spec:
        return False
    data = spec.get("data")
    if (
        not isinstance(data, dict)
        or set(data) != {"values"}
        or not isinstance(data["values"], list)
    ):
        return False
    first = data["values"][0] if data["values"] else None
    return not (isinstance(first, dict) and "geometry" in first)


_COMPACT_INTS = tuple(np.iinfo(d) for d in (np.int8, np.uint8, np.int16, np.uint16, np.int32))


def _compact_column(values: t.Any) -> t.Any:
    """Return ``values`` in the smallest dtype that holds every value exactly.

    Integer columns shrink to the narrowest integer type covering their range, and float64
    columns of whole numbers up to 2**24 (integers with missing values) to float32. Every
    other column is returned unchanged, so the browser reads the same numbers.
    """
    if not isinstance(values, np.ndarray) or values.ndim != 1 or not len(values):
        return values
    if values.dtype.kind in "iu":
        lo, hi = values.min(), values.max()
        for info in _COMPACT_INTS:
            if info.bits >= values.dtype.itemsize * 8:
                break
            if info.min <= lo and hi <= info.max:
                return values.astype(info.dtype)
        return values
    if values.dtype == np.float64:
        finite = values[np.isfinite(values)]
        if (np.abs(finite) <= 2**24).all() and (finite == np.trunc(finite)).all():
            return values.astype(np.float32)
    return values


def _compact(data: dict[str, t.Any]) -> dict[str, t.Any]:
    return {k: _compact_column(v) for k, v in data.items()}


class _LinkedVega(pn.pane.Vega):
    _columns = None
    brushes = None
    shapes = ()
    filters = None

    def _get_sources(self, json, sources=None):
        sources = {} if sources is None else dict(sources)
        if self._columns is not None and "data" not in sources:
            sources["data"] = ColumnDataSource(data=self._columns)
        sources = super()._get_sources(json, sources)
        if self.brushes is not None and _BRUSHES not in sources:
            sources[_BRUSHES] = ColumnDataSource(data=self.brushes)
        if self.filters is not None and _FILTERS not in sources:
            sources[_FILTERS] = ColumnDataSource(data=self.filters)
            sources[_SHAPES] = ColumnDataSource(
                data={"unit": [0], "mask": [None], "filterMask": [None]}, tags=list(self.shapes)
            )
        return sources

    def _get_model(self, doc, *args, **kwargs):
        model = super()._get_model(doc, *args, **kwargs)
        sources = model.data_sources
        if _SHAPES in sources and "data" in sources:
            control = sources[_SHAPES]
            update = selection_callback(doc, control=control, rows=sources["data"])
            control.js_on_change("tags", update)
            control.js_on_event(DocumentReady, update)
        return model

    def update_dataset(self, name, data):
        # Panel patches changed sources into the existing Vega View. Replacing
        # pane.object would reset the selection signals and redraw both axes.
        if name == _BRUSHES:
            if self.brushes == data:
                return
            self.brushes = data
        elif name == _FILTERS:
            if self.filters == data:
                return
            self.filters = data
        elif name == "data" and self._columns is not None:
            self._columns = data = _compact(data)
        for model, _ in self._models.values():
            model.data_sources[name].data = data


@register_view(
    title="Vega-Lite Chart",
    icon="bar_chart",
    extensions=["vega"],
    description=(
        "A Vega-Lite chart over any Narwhals frame or Queryable, with global filter, column "
        "projection, and row limit push-down, automatic chart design defaults, and selection "
        "linking."
    ),
    summary="Vega-Lite chart with linked highlighting and a selection output.",
    config=["debounce", "row_limit", "filter_selections"],
    provides=[{"key": "selection", "type": SELECTION_TYPE}],
    default_size={"height": 380},
    min_size={"height": 200},
)
class VegaLite(ChartView):
    """Built-in Vega-Lite chart view over any Narwhals frame or :class:`Queryable`."""

    labelled = True

    spec = spec_param(
        """
        The Vega-Lite JSON specification, without inline data. Omitted width
        and height fill the tile; omitted colours follow the dashboard colour
        scheme. A newly placed chart defaults from the input schema.""",
        settings=VEGA_LITE_SETTINGS,
    )

    debounce = param.Integer(
        default=DEBOUNCE,
        bounds=(0, None),
        label="Selection debounce (ms)",
        doc="Milliseconds to wait after a brush or click before emitting the selection.",
    )

    selection = param.ClassSelector(
        class_=Selection,
        default=EMPTY,
        doc="Current brush or point selection emitted from the chart's Vega-Lite params.",
    )

    themed = True
    _empty = "No chart yet"

    def __init__(self, **params: t.Any) -> None:
        self._link = None
        self._pane: _LinkedVega | None = None
        self._emptied = False
        self._bins: Bins | None = None
        self._aggregate: Aggregate | None = None
        self._extremes: dict[str, float | None] = {}
        # Whether a selection has reached the chart, which then keeps its highlight layers.
        self._selected = False
        self._layered = False
        super().__init__(**params)

    check_spec = staticmethod(check_vegalite)
    spec_warnings = staticmethod(selection_warnings)
    spec_fields = staticmethod(vegalite_fields)
    default_spec = staticmethod(vega_lite_default)

    def _plan_view(self, spec, source, schema):
        read_rows, build_rows = super()._plan_view(spec, source, schema)
        compound = "layer" in spec or is_compound_vegalite(spec)
        aggregate = not compound and _aggregates(spec)
        limit = self.row_limit
        # Rows joined with selection flags by position keep the raw rows, as do
        # charts restyled by design hooks that read them.
        grouped = aggregate and not self._selectable(spec) and not _DESIGN_HOOKS
        labels = self._labels_for(schema or ()) if grouped else {}

        def read(q):
            if not aggregate or not isinstance(q, NarwhalsQueryable):
                return None, read_rows(q)
            if bins := plan_bins(spec, q):
                return bins, bins.collect(q, None, limit)
            plan = plan_aggregate(spec, q, labels) if grouped else None
            if plan is not None and (result := plan.collect(q, limit)) is not None:
                return plan, result
            return None, read_rows(q)

        def build(q, result):
            self.highlight_fallback = (
                "Layered and multi-view charts cannot display linked highlights."
                if compound
                else None
            )
            plan, data = result
            self._bins = plan if isinstance(plan, Bins) else None
            self._aggregate = plan if isinstance(plan, Aggregate) else None
            if self._aggregate is None:
                self._extremes = {}
            if plan is None:
                return build_rows(q, data)
            self._projected_out.clear()
            if self._aggregate is not None:
                data, self._extremes = data
                self._flag_source = None
                self._layered = False
                self._last_spec = self._aggregate.spec
            else:
                self._last_spec = self._bins.layers(spec)
            self._truncated = limit if len(data) > limit else None
            self._last_frame = data.head(limit)
            return self._build_pane(self._last_spec, self._last_frame, q)

        return read, build

    def _highlight(self, predicates, filters):
        if self._emptied:
            # Peer filters emptied the chart; rebuild it now they may have changed.
            self._emptied = False
            self._highlight_errors = {}
            self._refresh(from_selections=True)
            return self._highlight_errors
        if self._pane is None or self._last_frame is None:
            return {}
        if not self._layered and self._bins is None and (predicates or filters):
            # Rebuild with the highlight layers the first time a selection arrives.
            self._selected = True
            self._highlight_errors = {}
            self._refresh(from_selections=True)
            return self._highlight_errors
        if self._pane.filters is not None:
            ready, remote, errors = prepare_highlights(self, predicates)
            peers, remote_filters, missed = prepare_highlights(self, filters)
            temporal = {
                channel.get("field")
                for view in _all_views(self._last_spec)
                for channel in view.get("encoding", {}).values()
                if isinstance(channel, dict) and channel.get("type") == "temporal"
            }
            geo = is_geodataframe(self._last_frame.to_native())
            shapes = []
            datasets = {}
            for name, items in ((_FILTERS, peers), (_BRUSHES, ready)):
                if name == _BRUSHES and self.highlight_fallback:
                    continue
                shapes.extend(
                    dict(p.to_dict(), filter=True) if name == _FILTERS else p.to_dict()
                    for p in items
                    if p.op == "within"
                )
                data, unsupported = _selection_tuple(
                    [p for p in items if p.op != "within"], geo, temporal
                )
                missed.update(unsupported)
                datasets[name] = data

            def update(masks):
                pane = self._pane
                for name, data in datasets.items():
                    pane.update_dataset(name, data)
                pane.shapes = shapes + masks
                for model, _ in pane._models.values():
                    model.data_sources[_SHAPES].tags = pane.shapes

            highlight_rows(self, remote, update, remote_filters)
            return errors | missed
        source, bins, limit = self._last_queryable, self._bins, self.row_limit
        if bins is None and not filters and not self._filtered:
            return {}
        source, unapplied = apply_predicates(source, filters)
        if bins is None:
            # A truncated fallback chart cannot filter just the rows in the browser.
            # Apply the peer predicates before the limit and patch the existing pane.
            columns = self._last_frame.columns
            self._filtered = True

            def apply(frame):
                self._filtered = bool(filters)
                self._update_data(frame)

            self._query(
                source,
                lambda: queryable_frame(source, columns=columns, limit=limit + 1),
                apply,
            )
            return {e.column: e.reason for e in unapplied}
        prepared, errors = source._prepare_predicates(predicates)
        self._query(source, lambda: bins.collect(source, prepared, limit), self._update_data)
        return {e.column: e.reason for e in (*unapplied, *errors)}

    def _update_data(self, frame):
        truncated = self.row_limit if len(frame) > self.row_limit else None
        if self._truncated != truncated:
            self._truncated = truncated
            self._sync_container()
        self._last_frame = frame.head(self.row_limit)
        if len(frame) == 0:
            self._rendered = self._no_rows()
            self._emptied = True
            self._sync_container()
            return
        drawn = self._last_frame
        if self._bins is None:
            _, drawn = drawn_chart(self._last_spec, drawn)
        if self._pane._columns is None:
            records = geometry_to_geojson(drawn.to_native(), clockwise=True)["features"]
            self._pane.object["data"]["values"] = records
            columns = ds_as_cds(records)
        else:
            columns = frame_to_columns(drawn)
        self._pane.update_dataset("data", columns)

    def _needed_columns(
        self, spec: dict[str, t.Any], schema: Mapping[str, ColumnMeta]
    ) -> list[str] | None:
        fields = vegalite_fields(spec)
        if not fields:
            return None
        # Only project when every field is a concrete column (skip geoshape/properties.*).
        if any(f.startswith("properties.") for f in fields):
            return None
        # Columns read inside expressions, or created by pivot, can't be told apart from
        # derived fields, so a spec using them keeps every column.
        in_expressions = expression_fields(spec)
        if in_expressions is None or _has_transform(spec, "pivot"):
            return None
        fields = fields | in_expressions | _transform_strings(spec)
        keep = [c for c in schema if c in fields]
        return keep or None

    def _selectable(self, spec: dict[str, t.Any]) -> bool:
        """Return whether a selection can reach the chart, from its own params or a peer."""
        if self._selected or self._linked_selections or _select_params(spec):
            return True
        state = getattr(self.editor, "_global_filters", None)
        return state is None or state.selection_may_reach(self.node_id())

    def __flowdash_selects__(self) -> bool:
        """Only a spec with selection params can publish a selection."""
        return not self.spec or bool(_select_params(self.spec))

    def _render_spec(
        self,
        spec: dict[str, t.Any],
        frame: nw.DataFrame[t.Any],
        *,
        for_export: bool = False,
    ) -> tuple[dict[str, t.Any], dict[str, t.Any] | None]:
        extremes = self._extremes if self._aggregate is not None else None
        drawn_spec, drawn_frame = drawn_chart(spec, frame, extremes)
        label_channels(drawn_spec, self._labels_for(drawn_frame.columns))
        full_spec = themed_spec(responsive_spec(drawn_spec), self._color_scheme())
        if "$schema" not in full_spec:
            full_spec["$schema"] = "https://vega.github.io/schema/vega-lite/v5.json"
        full_spec = _escape_field_names(full_spec, set(drawn_frame.columns))

        native = drawn_frame.to_native()
        if not for_export and self._bins is None and self._aggregate is None:
            if self._truncated and not self.highlight_fallback and _aggregates(spec):
                self.highlight_fallback = (
                    "This aggregation cannot be pushed down and exceeds the row limit."
                )
            self._layered = self._selectable(spec)
            if not self.highlight_fallback:
                # Without a selection, only find out whether the chart could highlight one.
                target = full_spec if self._layered else copy.deepcopy(full_spec)
                self.highlight_fallback = _highlight_spec(target, drawn_frame.columns)
            if self._layered and not (self._truncated and self.highlight_fallback):
                _filter_spec(full_spec)
        if is_geodataframe(native):
            records = geometry_to_geojson(native, clockwise=True)["features"]
        elif for_export:
            records = frame_to_records(drawn_frame)
        else:
            return {**full_spec, "data": {"name": "data"}}, frame_to_columns(drawn_frame)
        return {**full_spec, "data": {"values": records}}, None

    def _no_rows(self) -> pn.viewable.Viewable:
        # Vega has no extent to scale without rows: it draws axes at +-Number.MAX_VALUE
        # and logs SVG and infinite-extent errors. Show a placeholder instead and drop
        # the brush, which the user can no longer see or clear.
        self._pane = None
        if self._link is not None:
            self._link.unlink()
            self._link.clear()
        return pn.ui.Column(
            markdown_pane("No rows to chart", margin=m(0, 1)),
            sizing_mode="stretch_both",
            styles={"align-items": "center", "justify-content": "center"},
        )

    def _build_pane(
        self,
        spec: dict[str, t.Any],
        frame: nw.DataFrame[t.Any],
        queryable: Queryable,
    ) -> pn.pane.Vega | pn.viewable.Viewable:
        self._emptied = False
        if len(frame) == 0:
            return self._no_rows()
        encoded, columns = self._render_spec(spec, frame)
        theme_name = _detect_theme()
        pane_theme = None if theme_name == "light" else theme_name
        encoded = _apply_dark_text_default(encoded, pane_theme)
        restored = _restore_brush(encoded, self._pane)
        filters = brushes = None
        if self._truncated and self.highlight_fallback:
            # The source can filter on columns that the marks don't use.
            self._projected_out.clear()
        elif self._bins is None and self._layered:
            filters, _ = _selection_tuple([], False)
            if not self.highlight_fallback:
                brushes, _ = _selection_tuple([], False)
        self._filtered = False
        # A brush the new spec cannot restore is dropped by building the chart again.
        dropped = not restored and self._link is not None and not self._link.value.empty
        if not dropped and self._updates_in_place(
            encoded, columns, pane_theme, filters, brushes, restored
        ):
            # Only the rows changed: Panel pushes them into the Vega view on
            # screen, which keeps its compiled spec and its selections.
            pane = self._pane
            # Panel clears the selection of a new object, while the brush stays on screen.
            with param.parameterized.discard_events(pane.selection):
                if columns is None:
                    pane.object = encoded
                else:
                    pane.update_dataset("data", columns)
                pane.selection.param.update(restored)
            if filters is not None:
                pane.update_dataset(_FILTERS, filters)
                pane.shapes = ()
                for model, _ in pane._models.values():
                    model.data_sources[_SHAPES].tags = []
            if brushes is not None:
                pane.update_dataset(_BRUSHES, brushes)
        else:
            pane = self._new_pane(encoded, columns, pane_theme, restored, filters, brushes)
        self._link = link_selection(
            self,
            pane,
            debounce=self.debounce,
            link=self._link,
            spec=self.spec,
            source=self.node_id,
        )
        return pane

    def _new_pane(self, encoded, columns, theme, restored, filters, brushes) -> _LinkedVega:
        pane = _LinkedVega(
            encoded,
            theme=theme,
            sizing_mode="stretch_both",
            debounce=self.debounce,
            margin=0,
        )
        if columns is not None:
            pane._columns = _compact(columns)
        if restored:
            # Initialization does not emit a Vega change event. Keep the raw
            # values for a subsequent rebuild and for the next clear event.
            pane.selection.param.update(restored)
        elif self._link is not None and not self._link.value.empty:
            self._link.clear()
        pane.filters, pane.brushes = filters, brushes
        self._pane = pane
        return pane

    def _updates_in_place(self, encoded, columns, theme, filters, brushes, restored) -> bool:
        """Whether the chart on screen can take *encoded* by replacing only its rows.

        Only a chart this view built and still shows, whose spec apart from its
        inline records, theme and linked-selection datasets are unchanged, and
        whose every brush carries over.
        """
        pane = self._pane
        if (
            pane is None
            or self._rendered is not pane
            # Shape and mask predicates are evaluated per row in the browser and
            # only recomputed when they change, so new rows need a new chart.
            or pane.shapes
            or pane.theme != theme
            or (pane.filters is None) != (filters is None)
            or (pane.brushes is None) != (brushes is None)
        ):
            return False
        selection = pane.selection
        if selection is not None and any(
            getattr(selection, name) and name not in restored
            for name in selection.param
            if name != "name"
        ):
            return False
        old = pane.object
        if columns is not None:
            if pane._columns is None or old.get("data") != {"name": "data"}:
                return False
            return old == encoded
        if pane._columns is not None or not (_records_only(old) and _records_only(encoded)):
            return False
        return {k: v for k, v in old.items() if k != "data"} == {
            k: v for k, v in encoded.items() if k != "data"
        }

    @param.depends("debounce", watch=True)
    def _update_debounce(self) -> None:
        if self._link is not None:
            self._link.debounce = self.debounce
        if self._pane is not None:
            self._pane.debounce = self.debounce

    def __export__(self, ctx: t.Any) -> t.Any:
        """Export the chart via vl-convert in light theme without materializing pandas."""
        if self._error:
            return ctx.failed()
        if self._last_spec is None or self._last_frame is None:
            return None
        export_spec, _ = self._render_spec(self._last_spec, self._last_frame, for_export=True)
        title = _get_title(self._last_spec)
        return ctx.chart(
            export_spec,
            title=title if isinstance(title, str) else "",
            caption=self.truncation_note or "",
        )

    def _truncated_caption(self, spec: dict[str, t.Any]) -> str:
        title = _get_title(spec)
        note = f"first {self._truncated:,} rows"
        return (
            f"{title} · {note}" if isinstance(title, str) and title.strip() else note.capitalize()
        )

    def __flowdash_preview__(self, output: str | None = None) -> t.Any:
        """Return a chart preview dict when the host supports it, else a one-line summary."""
        if self._error:
            return None
        if self._rendered is None:
            return self._empty if self._connected else self._waiting
        spec = self._last_spec or self.spec
        frame = self._last_frame
        if "chart" not in preview_kinds() or frame is None or len(frame) == 0:
            return _chart_summary(spec, frame, self._truncated)
        return {
            PREVIEW_KIND_KEY: "chart",
            "format": "vega-lite",
            "spec": copy.deepcopy(spec),
            "data": frame_to_records(frame.head(PREVIEW_ROWS)),
            **({"caption": self._truncated_caption(spec)} if self._truncated else {}),
        }


__all__ = [
    "COLOR_SCHEMES",
    "VEGALITE_ID",
    "VEGA_LITE_SETTINGS",
    "VegaLite",
    "check_vegalite",
    "is_compound_vegalite",
    "responsive_spec",
    "schema_kinds",
    "selection_warnings",
    "themed_spec",
    "vega_lite_default",
    "vegalite_fields",
]
