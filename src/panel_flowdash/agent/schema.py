"""JSON Schema of the dashboard YAML format, generated from the component specs."""

from __future__ import annotations

import copy
import typing as t
from collections import defaultdict
from urllib.parse import quote

import param

from panel_flowdash.component_spec import ComponentSpec
from panel_flowdash.global_filters import (
    MAX_LABEL_LENGTH as FILTER_LABEL_LENGTH,
    WIDGETS as FILTER_WIDGETS,
)
from panel_flowdash.groups import GROUP_ID_PATTERN, MAX_LABEL_LENGTH
from panel_flowdash.input_literals import literal_schema
from panel_flowdash.parameters import NAME_PATTERN as PARAMETER_NAME, PARAMETER_TYPES
from panel_flowdash.port_types import ANY, conversion_targets, normalize_port_type
from panel_flowdash.report import (
    HEADING_LEVELS,
    MAX_CAPTION_LENGTH,
    MAX_TITLE_LENGTH,
    SHOW_CHOICES,
)
from panel_flowdash.settings import DashboardSettings
from panel_flowdash.transforms import TRANSFORMS
from panel_flowdash.turns import TURN_ACTORS, TURN_ID_PATTERN, TURN_STATUSES

from .yaml_format import FORMAT_VERSION, NAME_PATTERN

SCHEMA_ID = (
    f"https://panel-extensions.github.io/panel-flowdash/schema/dashboard-{FORMAT_VERSION}.json"
)

# "<node>.<port>", or a bare "<node>" for the hidden end of a restricted node's connection.
_PORT_REF = r"^[A-Za-z_][A-Za-z0-9_-]*(\.[^.]+)?$"
# Keys starting with "x-" are accepted, and ignored, in the format's own mappings.
_EXTENSIONS = {"^x-": {}}


def _class_schema(cls: type[param.Parameterized], scope: str, names=None) -> dict[str, t.Any]:
    params = cls.param.objects("existing")
    if names is None:
        names = [name for name in params if name != "name"]
    document = cls.param.schema(mode="dict", safe=False, subset=names, properties_only=False)
    properties = document["properties"]
    for name, schema in properties.items():
        p = params[name]
        schema["x-flowdash-type"] = type(p).__name__
        flowdash = (p.metadata or {}).get("flowdash", {})
        if flowdash.get("agent") is False:
            schema["x-flowdash-hidden"] = True
        if flowdash.get("catalogue") is False:
            schema["x-flowdash-catalogue"] = False
    result = {"type": "object", "properties": properties}
    if "$defs" in document:
        # A local schema resource keeps Param's recursive refs relative to
        # this class even when two components define types with the same name.
        result["$id"] = f"{SCHEMA_ID}/{quote(scope, safe='')}"
        result["$defs"] = document["$defs"]
    return result


def config_schema(spec: ComponentSpec) -> dict[str, t.Any]:
    """Return the JSON Schema of a component's ``config`` mapping."""
    state = spec.config_state_class
    if state is None:
        schema = {"type": "object", "properties": {}}
    else:
        schema = _class_schema(state, f"config/{spec.component_id}", [f.name for f in spec.config])
    for field in spec.config:
        if state is None or field.name not in state.param:
            entry: dict[str, t.Any] = {"title": field.label or field.name}
            if field.default is not None:
                entry["default"] = copy.deepcopy(field.default)
            schema["properties"][field.name] = entry
    schema["additionalProperties"] = False
    return schema


def inputs_schema(spec: ComponentSpec) -> dict[str, t.Any]:
    """Return the JSON Schema of a node's ``inputs``: literal values of its unconnected inputs."""
    properties = {}
    for port in spec.inputs:
        schema = literal_schema(port)
        if schema is not None:
            properties[port.name] = schema
    return {"type": "object", "properties": properties, "additionalProperties": False}


def _port(port, kind: str) -> dict[str, t.Any]:
    canonical = normalize_port_type(port.type)
    entry: dict[str, t.Any] = {
        "name": port.name,
        "type": port.type if canonical not in (None, ANY) else ANY,
    }
    if port.label:
        entry["label"] = port.label
    if kind == "input":
        entry["required"] = port.required
        if port.multiple:
            entry["multiple"] = True
    elif converts := conversion_targets(port.type):
        entry["converts_to"] = converts
    return entry


def component_schema(spec: ComponentSpec, *, control: bool = False) -> dict[str, t.Any]:
    """Describe a component for someone writing a dashboard: what it is, its ports and config.

    Parameters
    ----------
    spec
        The component's spec.
    control
        Whether the component is a control, shown in the controls bar instead of a tile.

    Returns
    -------
    dict
        ``component`` (its id), ``title``, ``description``, ``summary`` (the
        short form the agent's catalogue lists, empty without one), ``tags``,
        ``control``, ``inputs`` and ``outputs`` (each a list of ``name``,
        ``type`` and, for inputs, ``required``; an output lists the types
        FlowDash converts it to for inputs of those types as
        ``converts_to``) and ``config``, the JSON Schema of its config
        mapping.
    """
    return {
        "component": spec.component_id,
        "title": spec.title,
        "description": spec.description or "",
        "summary": spec.summary or "",
        "tags": list(spec.tags or []),
        "control": control,
        "inputs": [_port(p, "input") for p in spec.inputs],
        "outputs": [_port(p, "output") for p in spec.outputs],
        "config": config_schema(spec),
    }


def _tile_schema(names: dict[str, t.Any], *, framed: bool = True) -> dict[str, t.Any]:
    properties = {
        "node": names,
        "width": {"type": "number", "exclusiveMinimum": 0, "maximum": 100},
        "max_width": {"type": ["number", "null"], "exclusiveMinimum": 0},
        "height": {"type": "number", "exclusiveMinimum": 0},
        "visible": {"type": "boolean"},
    }
    if framed:
        properties["framed"] = {"type": ["boolean", "null"]}
        properties["area"] = {"enum": ["grid", "top", "sidebar"]}
    return {
        "type": "object",
        "required": ["node"],
        "properties": properties,
        "patternProperties": _EXTENSIONS,
        "additionalProperties": False,
    }


def _transform_schema() -> dict[str, t.Any]:
    steps = []
    for op, cls in sorted(TRANSFORMS.items()):
        schema = _class_schema(cls, f"transform/{op}")
        schema["properties"] = {"op": {"const": op}, **schema["properties"]}
        steps.append(
            {
                "title": cls.label or op,
                "description": " ".join((cls.__doc__ or "").split()),
                **schema,
                "required": ["op"],
                "additionalProperties": False,
            }
        )
    return {"type": "array", "items": {"oneOf": steps}}


# A parameter's field: config field names and list indexes joined by dots, starting with a name.
FIELD_PATTERN = r"^[A-Za-z_][A-Za-z0-9_-]*(?:\.(?:[A-Za-z_][A-Za-z0-9_-]*|[0-9]+))*$"


def _report_block_schema(names: dict) -> dict:
    """Return the schema of a report block: exactly one kind key, its keys and the common ones."""
    common = {
        "origin": {"$ref": "#/$defs/turn_id"},
        "page_break": {"type": "boolean"},
    }
    kinds = {
        "heading": {
            "heading": {"type": "string", "minLength": 1, "pattern": "\\S"},
            "level": {"enum": list(HEADING_LEVELS)},
        },
        "text": {"text": {"type": "string"}},
        "node": {
            "node": names,
            "show": {"enum": list(SHOW_CHOICES)},
            "caption": {"type": "string", "maxLength": MAX_CAPTION_LENGTH},
            "height": {"type": "number", "exclusiveMinimum": 0},
        },
        "group": {"group": {"$ref": "#/$defs/group_id"}},
        "turn": {"turn": {"$ref": "#/$defs/turn_id"}},
    }
    return {
        "oneOf": [
            {
                "type": "object",
                "required": [kind],
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {**properties, **common},
            }
            for kind, properties in kinds.items()
        ]
    }


def dashboard_schema(
    specs: t.Mapping[str, ComponentSpec],
    settings_class: type[DashboardSettings] = DashboardSettings,
    *,
    controls: t.Collection[str] = (),
    aliases: t.Mapping[str, str] | None = None,
) -> dict[str, t.Any]:
    """Return the JSON Schema (draft 2020-12) of dashboards built from *specs*.

    Each node's ``config`` is checked against its component's config fields.
    Port names and types and the dataflow itself are beyond JSON Schema; the
    ports of each component are listed under ``x-flowdash-components`` and
    :func:`~panel_flowdash.agent.validation.validate_dashboard` checks them.

    Parameters
    ----------
    specs
        The components a dashboard may place, keyed by component id.
    settings_class
        The class of the dashboard settings.
    controls
        The ids of the components shown in the controls bar.
    aliases
        Former component ids mapped to current ones, accepted like the current ids.
    """
    former = defaultdict(list)
    for old, new in (aliases or {}).items():
        former[new].append(old)
    copied_from_schema = {
        "type": "object",
        "required": ["asset", "uid"],
        "properties": {
            "asset": {"type": "string", "minLength": 1},
            "uid": {"type": "string", "minLength": 1},
        },
        "additionalProperties": False,
    }
    node_variants = [
        {
            "type": "object",
            "required": ["component"],
            "properties": {
                "component": {"enum": [component_id, *sorted(former[component_id])]},
                "description": {"type": "string"},
                "uid": {"type": "string", "minLength": 1},
                "copied_from": copied_from_schema,
                "origin": {"$ref": "#/$defs/turn_id"},
                "group": {"$ref": "#/$defs/group_id"},
                "config": config_schema(spec),
                "inputs": inputs_schema(spec),
                "position": {"$ref": "#/$defs/position"},
                "preview_output": {"type": "string", "minLength": 1},
                "collapsed": {"type": "boolean"},
            },
            "patternProperties": _EXTENSIONS,
            "additionalProperties": False,
        }
        for component_id, spec in sorted(specs.items())
    ]
    node_variants.append(
        {
            "description": "A component the exporting user may not use, kept as stored.",
            "type": "object",
            "required": ["component"],
            "properties": {
                "component": {"const": "flowdash:restricted"},
                "uid": {"type": "string", "minLength": 1},
                "origin": {"$ref": "#/$defs/turn_id"},
                "group": {"$ref": "#/$defs/group_id"},
                "position": {"$ref": "#/$defs/position"},
                "preview_output": {"type": "string", "minLength": 1},
                "collapsed": {"type": "boolean"},
            },
            "patternProperties": _EXTENSIONS,
            "additionalProperties": False,
        }
    )
    names = {"type": "string", "pattern": NAME_PATTERN.pattern}
    tile = _tile_schema(names)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "FlowDash dashboard",
        "type": "object",
        "required": ["flowdash"],
        "patternProperties": _EXTENSIONS,
        "additionalProperties": False,
        "properties": {
            "flowdash": {"const": FORMAT_VERSION},
            "title": {"type": "string"},
            "settings": _class_schema(settings_class, "settings"),
            "parameters": {
                "type": "object",
                "propertyNames": {"type": "string", "pattern": PARAMETER_NAME.pattern},
                "additionalProperties": {"$ref": "#/$defs/parameter"},
            },
            "turns": {"type": "array", "items": {"$ref": "#/$defs/turn"}},
            "groups": {
                "type": "object",
                "description": "Nodes framed together on the canvas, by name; each node names its group.",
                "propertyNames": {"$ref": "#/$defs/group_id"},
                "additionalProperties": {
                    "type": "object",
                    "patternProperties": _EXTENSIONS,
                    "additionalProperties": False,
                    "properties": {
                        "label": {"type": "string", "maxLength": MAX_LABEL_LENGTH},
                        "collapsed": {"type": "boolean"},
                    },
                },
            },
            "nodes": {
                "type": "object",
                "propertyNames": names,
                "additionalProperties": {"$ref": "#/$defs/node"},
            },
            "edges": {"type": "array", "items": {"$ref": "#/$defs/edge"}},
            "layout": {
                "type": "object",
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {
                    "tiles": {"type": "array", "items": tile},
                    "reference_width": {"type": ["number", "null"], "exclusiveMinimum": 0},
                    "breakpoints": {"type": "array", "items": {"type": "number"}},
                    "responsive": {
                        "type": "object",
                        "additionalProperties": {
                            "type": "array",
                            "items": _tile_schema(names, framed=False),
                        },
                    },
                },
            },
            "selections": {
                "type": "array",
                "description": "Linked selection groups. Without groups, all dashboard views are linked.",
                "items": {
                    "type": "object",
                    "patternProperties": _EXTENSIONS,
                    "additionalProperties": False,
                    "properties": {
                        "group": {"type": "string", "pattern": "\\S"},
                        "exclude": {"type": "array", "items": names},
                    },
                },
            },
            "filters": {
                "type": "array",
                "description": (
                    "Global filters: each filters every view the dashboard shows whose data "
                    "has the column, unless the view is in exclude."
                ),
                "items": {
                    "type": "object",
                    "required": ["column"],
                    "patternProperties": _EXTENSIONS,
                    "additionalProperties": False,
                    "properties": {
                        "column": {"type": "string", "minLength": 1, "pattern": "\\S"},
                        "label": {"type": "string", "maxLength": FILTER_LABEL_LENGTH},
                        "widget": {"enum": list(FILTER_WIDGETS)},
                        "value": {
                            "type": "array",
                            "items": {"type": ["string", "number", "boolean", "null"]},
                        },
                        "exclude": {"type": "array", "items": names},
                    },
                },
            },
            "report": {
                "type": "object",
                "description": "The dashboard read as a document: a title and an ordered list of blocks.",
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string", "maxLength": MAX_TITLE_LENGTH},
                    "blocks": {"type": "array", "items": _report_block_schema(names)},
                },
            },
        },
        "$defs": {
            "position": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 2,
                "maxItems": 2,
            },
            "node": {"oneOf": node_variants},
            "turn_id": {"type": "string", "pattern": TURN_ID_PATTERN.pattern},
            "parameter": {
                "type": "object",
                "required": ["node", "field"],
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {
                    "node": names,
                    "field": {"type": "string", "pattern": FIELD_PATTERN},
                    "type": {"enum": list(PARAMETER_TYPES)},
                    "description": {"type": "string"},
                    "expects": {"type": "object"},
                },
            },
            "group_id": {"type": "string", "pattern": GROUP_ID_PATTERN.pattern},
            "turn": {
                "type": "object",
                "required": ["id"],
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {
                    "id": {"$ref": "#/$defs/turn_id"},
                    "actor": {"enum": list(TURN_ACTORS)},
                    "at": {"type": "string", "format": "date-time"},
                    "run": {"type": "string"},
                    "question": {"type": "string"},
                    "summary": {"type": "string"},
                    "status": {"enum": list(TURN_STATUSES)},
                },
                "if": {"not": {"required": ["status"]}},
                "then": {"required": ["id", "actor", "at"]},
                "else": {"required": ["id", "question"]},
            },
            "edge": {
                "type": "object",
                "required": ["from", "to"],
                "patternProperties": _EXTENSIONS,
                "additionalProperties": False,
                "properties": {
                    "from": {"type": "string", "pattern": _PORT_REF},
                    "to": {"type": "string", "pattern": _PORT_REF},
                    "transform": _transform_schema(),
                },
            },
        },
        "x-flowdash-components": {
            component_id: {
                key: value
                for key, value in component_schema(spec, control=component_id in controls).items()
                if key not in ("config", "summary")
            }
            for component_id, spec in sorted(specs.items())
        },
    }


__all__ = ["SCHEMA_ID", "component_schema", "dashboard_schema"]
