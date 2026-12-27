"""Component specification with typed ports for the dataflow editor."""

from __future__ import annotations

import copy
import functools
import importlib.metadata
import logging
import typing as t
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import param
from panel.viewable import Viewable, Viewer
from param._jsonschema import parameter_from_schema
from param.parameterized import Comparator
from param.serializer import UnsafeserializableException

from panel_flowdash.port_types import conversion, convert_value
from panel_flowdash.registry import PanelAppMetadata, RegistryEntry
from panel_flowdash.util import is_failure, is_skipped
from panel_flowdash.value_text import error_text

logger = logging.getLogger("panel_flowdash")


def validate_native(p: param.Parameter, value: Any) -> None:
    """Check a Python value (e.g. a callback or live table) without deserializing it."""
    # Bind a copy with the current bounds, without running the owner's constructor or watchers.
    name = p.name or "value"
    owner = p.owner if isinstance(p.owner, type) else type(p.owner)
    cls = type(
        owner.__name__ if p.owner is not None else "Input",
        (param.Parameterized,),
        {name: copy.copy(p)},
    )
    cls(**{name: value})


def parameter_patch(owner, values: dict, *, apply=False, subset=None) -> None:
    """Check or apply a wire patch, including components with custom descriptors."""
    allowed = values.keys() if subset is None else subset
    try:
        if apply:
            owner.param.from_dict(values, subset=allowed)
        else:
            owner.param.deserialize_parameters(values, mode="dict", subset=allowed)
        return
    except UnsafeserializableException:
        # Param checks the whole subset before validating any values. Retry
        # per field to report every refusal and handle custom text fields.
        pass

    errors = []
    parsed = {}
    for key, value in values.items():
        try:
            parsed.update(
                owner.param.deserialize_parameters(
                    {key: value}, mode="dict", subset=[key] if key in allowed else []
                )
            )
        except param.ValidationError as exc:
            errors.extend(exc.errors)
        except UnsafeserializableException:
            p = owner.param[key]
            # Only direct String subclasses (e.g. MultilineText) take plain text.
            # Never run a refused path, file or other descriptor's native validator.
            if type(p).__bases__ != (param.String,) or (
                value is not None and type(value) is not str
            ):
                errors.append(
                    {
                        "loc": (key,),
                        "reason": f"Cannot load {type(p).__name__} from this value.",
                        "code": "type_error",
                    }
                )
                continue
            if p.secret and value == "***":
                continue
            if p.readonly or (not isinstance(owner, type) and p.constant):
                current = p.default if isinstance(owner, type) else getattr(owner, key)
                if not Comparator.is_equal(value, current):
                    code = "readonly" if p.readonly else "constant"
                    errors.append(
                        {
                            "loc": (key,),
                            "reason": f"Cannot change a {code} parameter.",
                            "code": code,
                        }
                    )
                continue
            try:
                validate_native(p, value)
                parsed[key] = value
            except (TypeError, ValueError) as exc:
                reason = "Invalid secret value." if p.secret else error_text(exc)
                errors.append({"loc": (key,), "reason": reason})
    if errors:
        raise param.ValidationError(errors)
    if not apply or not parsed:
        return
    before = {key: getattr(owner, key) for key in parsed}
    try:
        owner.param.update(parsed)
    except Exception as exc:
        with param.discard_events(owner):
            owner.param.update(before)
        if any(p.secret for p in owner.param.objects("existing").values()):
            raise param.ValidationError([{"reason": "Invalid secret value."}]) from None
        if isinstance(exc, (TypeError, ValueError)):
            raise param.ValidationError([{"reason": error_text(exc)}]) from None
        raise


@dataclass(frozen=True)
class OutputPort:
    """Describes a single output port on a component node."""

    name: str
    type: str | None = None
    label: str | None = None


@dataclass(frozen=True)
class InputPort:
    """Describes a single input port on a component node."""

    name: str
    type: str | None = None
    label: str | None = None
    required: bool = True
    blocking: bool = True
    default: Any = None
    multiple: bool | None = None
    handles_failures: bool = False
    # The component's own param, when introspected, so a connection can be
    # checked against the value the component would actually accept.
    parameter: param.Parameter | None = field(default=None, compare=False, repr=False)

    def check_value(self, value: Any) -> str | None:
        """Return why *value* would be rejected by this input, or None."""
        if self.parameter is None or value is None or is_failure(value) or is_skipped(value):
            return None
        from panel_flowdash.queryable import (
            accepts_queryable_delivery,
            as_queryable,
            is_queryable,
        )

        if is_queryable(value) and accepts_queryable_delivery(self.parameter, self.type):
            if isinstance(self.parameter, param.DataFrame) and self.parameter.columns is not None:
                cols = set(as_queryable(value).schema())
                required = self.parameter.columns
                if isinstance(required, (set, list, tuple)):
                    missing = [c for c in required if c not in cols]
                    if missing:
                        return f"missing required columns: {', '.join(map(str, missing))}."
            return None
        try:
            validate_native(self.parameter, value)
        except Exception as exc:
            return "Invalid secret value." if self.parameter.secret else error_text(exc)
        return None


@dataclass(frozen=True)
class Upstream:
    """The output a new edge into a component reads, as passed to its ``on_connect``.

    A Viewer or Viewable component may define
    ``on_connect(self, port: str, upstream: Upstream) -> dict | None``, a
    plain (sync) method. FlowDash calls it after a person, a palette drop or
    the agent wires a new edge into the input *port*, and applies the config
    changes it returns in the same edit as the connection, so they are saved
    and undone with it. Moving an edge onto a new node, as replacing the
    upstream node does, counts as connecting it. It is not called when a
    saved dashboard loads or an undo restores edges, nor on a component with
    no config fields.
    """

    node: str
    """The upstream node's name, as in the dashboard YAML."""
    component_id: str | None
    """The upstream node's component id."""
    port: str
    """The upstream output port."""
    type: str | None
    """The type of the upstream output port."""
    value: Any
    """The output's current value, before any transform on the edge."""


@dataclass(frozen=True)
class ConfigField:
    """Describes a single design-time configuration option on a component."""

    name: str
    type: str | None = None
    label: str | None = None
    default: Any = None
    # Choices the field declares, e.g. {"choices": "columns", "of": "data"}.
    choices: dict[str, Any] | None = None


@dataclass(frozen=True)
class ComponentSpec:
    """Full specification of a component's ports and metadata."""

    component_id: str
    title: str
    description: str | None
    icon: str | None
    tags: list[str]
    outputs: list[OutputPort]
    inputs: list[InputPort]
    default_size: dict[str, Any] | None
    max_size: dict[str, Any] | None = None
    min_size: dict[str, Any] | None = None
    # Whether the component's tile is framed: None follows the dashboard setting.
    framed: bool | None = None
    # Whether the grid sizes the component's tile to its content in every band.
    fit_content: bool = False
    config: list[ConfigField] = field(default_factory=list)
    config_state_class: type[param.Parameterized] | None = None
    config_editor: Callable | None = None
    check_config: Callable | None = None
    # What a value bound to a parameter on the component's config must satisfy,
    # see panel_flowdash.parameters.ParameterContract.
    contract: Any = None
    config_choices: Callable | None = None
    config_completions: Callable | None = None
    # Former port and config names mapped to current ones.
    port_aliases: dict[str, str] = field(default_factory=dict)
    # Former outputs that were another form of a current one, mapped to the
    # type they had; see ``port_aliases`` on ``register``.
    port_forms: dict[str, str] = field(default_factory=dict)
    # A short form of the description for the agent's component catalogue.
    summary: str | None = None
    aliases: list[str] = field(default_factory=list)

    def resolve_name(self, name: str) -> str:
        """Return the current name of a port or config field that may have been renamed.

        A name that is still a port or config field is never redirected, so an
        alias cannot shadow a live name.
        """
        current = {item.name for item in (*self.outputs, *self.inputs, *self.config)}
        if name in current:
            return name
        return self.port_aliases.get(name, name)

    def output_form(self, name: str) -> str | None:
        """Return the type a former output *name* gave its port in, or None.

        None too for a current port, which is never redirected.
        """
        if any(port.name == name for port in self.outputs):
            return None
        return self.port_forms.get(name)

    def read_output(self, name: str, value: t.Any, node: t.Any = None) -> t.Any:
        """Return *value*, of the output *name* resolves to, in the form *name* had.

        Unchanged for a current output's own name. A former form, e.g. a SQL
        node's ``value``, is converted to its type, raising ``ValueError``
        when the value does not fit it.
        """
        form = self.output_form(name)
        if form is None or value is None or is_failure(value):
            return value
        resolved = self.resolve_name(name)
        port = next((p for p in self.outputs if p.name == resolved), None)
        chain = conversion(port.type if port is not None else None, form)
        return convert_value(value, chain, node) if chain else value


_BASE_PARAMS: set[str] = set(param.Parameterized.param) | set(Viewable.param)


def _param_type_name(p: param.Parameter) -> str:
    return type(p).__name__


def _config_from_param_class(
    cls: type[param.Parameterized],
    names: list[str] | None = None,
) -> tuple[type[param.Parameterized], list[ConfigField]]:
    """Build a config state class and field list from a Parameterized subclass.

    When ``names`` is given, only those params are treated as config; otherwise
    every non-base param on the class is used.
    """
    fields: list[ConfigField] = []
    selected: dict[str, param.Parameter] = {}
    for pname, p in cls.param.objects("existing").items():
        if pname in _BASE_PARAMS or pname.startswith("_"):
            continue
        if names is not None and pname not in names:
            continue
        selected[pname] = p
        if not p.serializable:
            continue
        fields.append(
            ConfigField(
                name=pname,
                type=_param_type_name(p),
                label=p.label or pname,
                default=None if p.secret else p.default,
                choices=_declared_choices(getattr(p, "metadata", None)),
            )
        )

    params = {name: copy.copy(p) for name, p in selected.items()}
    state_cls = type(f"ConfigState_{cls.__name__}", (param.Parameterized,), params)
    return state_cls, fields


_JSON_TYPES = {
    param.Boolean: "boolean",
    param.Integer: "integer",
    param.Number: "number",
    param.String: "string",
    param.List: "array",
    param.Dict: "object",
}


def _field_schema(p: param.Parameter) -> dict[str, Any]:
    """Return the JSON schema the canvas validates one config field's value against.

    Only what JSON schema states plainly is kept: the basic type, nullability
    and numeric bounds. Anything else, such as a selector, a tuple, a nested
    model or an untyped param, gets a schema without a type, so its values are
    not checked by the canvas; the param still validates them.
    """
    prop: dict[str, Any] = {}
    if p.label:
        prop["title"] = p.label
    if p.doc:
        prop["description"] = " ".join(p.doc.split())
    if isinstance(p, param.Selector):
        return prop
    kind = next((k for cls, k in _JSON_TYPES.items() if type(p) is cls), None)
    if kind is None:
        return prop
    prop["type"] = [kind, "null"] if p.allow_None else kind
    if kind in ("integer", "number"):
        low, high = p.bounds or (None, None)
        if low is not None:
            prop["minimum"] = low
        if high is not None:
            prop["maximum"] = high
    return prop


def config_json_schema(cls: type[param.Parameterized] | None) -> dict[str, Any] | None:
    """Return the JSON schema of the config of a node of a component, for the canvas.

    The canvas validates the data of every node placed against it, so every
    field maps to a valid property, see :func:`_field_schema`.
    """
    if cls is None:
        return None
    properties = {
        name: _field_schema(p)
        for name, p in cls.param.objects("existing").items()
        if name not in _BASE_PARAMS and not name.startswith("_") and p.serializable
    }
    return {"type": "object", "properties": properties}


def config_value(parameter: param.Parameter, value: Any) -> Any:
    """Return *value* in the form *parameter* takes, e.g. a list read from JSON as a tuple."""
    if (
        parameter.owner is not None
        and isinstance(
            parameter, (param.Date, param.CalendarDate, param.DateRange, param.CalendarDateRange)
        )
        and isinstance(value, (str, list, tuple))
    ):
        return parameter.owner.param.deserialize_value(parameter.name, value, mode="dict")
    if isinstance(parameter, param.Tuple) and isinstance(value, list):
        return tuple(value)
    return value


def _declared_choices(metadata: Any) -> dict[str, Any] | None:
    """Return the choices a param's or schema property's FlowDash metadata declares."""
    flowdash = metadata.get("flowdash") if isinstance(metadata, dict) else None
    if not isinstance(flowdash, dict) or not flowdash.get("choices"):
        return None
    return {key: flowdash[key] for key in ("choices", "of") if key in flowdash}


def _schema_type(prop: dict[str, Any]) -> tuple[str | None, bool]:
    """Return the JSON type of a schema property and whether it allows null.

    ``{"type": ["integer", "null"]}`` and ``{"anyOf": [{"type": "integer"},
    {"type": "null"}]}`` both give ``("integer", True)``; a union of several
    types gives no type.
    """
    nullable = False
    kinds = prop.get("type")
    if kinds is None and isinstance(prop.get("anyOf"), list):
        kinds = [option.get("type") for option in prop["anyOf"] if isinstance(option, dict)]
    if isinstance(kinds, list):
        nullable = "null" in kinds
        kinds = [k for k in kinds if k != "null"]
        kinds = kinds[0] if len(kinds) == 1 else None
    return (kinds if isinstance(kinds, str) else None), nullable


def _enum_choices(prop: dict[str, Any]) -> dict[str, Any]:
    """Collapse a union only when every branch lists literal choices."""
    choices = []
    for branch in prop.get("anyOf", []):
        if not isinstance(branch, dict) or branch == {"const": "***"}:
            return prop
        if "const" in branch:
            choices.append(branch["const"])
        elif isinstance(branch.get("enum"), list):
            choices.extend(branch["enum"])
        elif branch.get("type") == "null":
            choices.append(None)
        else:
            return prop
    return {**prop, "enum": choices} if choices else prop


def _param_from_schema(prop: dict[str, Any]) -> param.Parameter:
    """Use Param's inverse mapping, allowing tool arguments to start unset."""
    default = prop.get("default")
    try:
        prop = _enum_choices(prop)
        if isinstance(prop.get("items"), dict):
            prop = {**prop, "items": _enum_choices(prop["items"])}
        cls, kwargs = parameter_from_schema(prop)
        if cls is param.ListSelector and "default" not in prop and not kwargs.get("allow_None"):
            default = kwargs["default"] = []
        if cls is param.Tuple and "prefixItems" in prop:
            # Pydantic tuple defaults are already JSON lists in a node's data.
            cls = param.List
            kwargs.pop("length", None)
            kwargs["default"] = default
        if cls is param.List and isinstance(default, tuple):
            cls = param.Tuple
            kwargs.pop("item_type", None)
            kwargs.pop("bounds", None)
            kwargs["length"] = len(default)
        if cls is param.Selector:
            objects = kwargs["objects"]
            if None in objects:
                objects.remove(None)
                kwargs["allow_None"] = True
            if default is not None and default not in objects:
                objects.append(default)
        if default is None:
            kwargs.update(default=None, allow_None=True)
        return cls(**kwargs)
    except (TypeError, ValueError, KeyError):
        # External tools may provide a default that doesn't match their schema.
        return param.Parameter(
            default=default,
            allow_None=True,
            label=prop.get("title"),
            doc=prop.get("description"),
            secret=bool(prop.get("writeOnly") or prop.get("format") == "password"),
        )


def _config_from_mapping(
    schema: dict[str, Any],
) -> tuple[type[param.Parameterized], list[ConfigField]]:
    """Build a config state class from a JSON-Schema-like properties dict.

    Properties are typed from their JSON ``type`` (``string``, ``integer``,
    ``number``, ``boolean``, ``array``, ``object``), with ``enum`` giving a
    selector and ``minimum``/``maximum`` bounds; an untyped property accepts
    any value. ``"x-flowdash"`` is the param's FlowDash ``metadata``, e.g.
    ``{"choices": "columns", "of": "<input>"}`` to declare choices or
    ``{"widget": "code", "language": "sql"}`` for a code editor.
    """
    properties = schema.get("properties", schema)
    fields: list[ConfigField] = []
    params: dict[str, param.Parameter] = {}
    for name, prop in properties.items():
        prop = prop if isinstance(prop, dict) else {}
        default = prop.get("default")
        p = _param_from_schema(prop)
        if isinstance(prop.get("x-flowdash"), dict):
            p.metadata = {**(p.metadata or {}), "flowdash": dict(prop["x-flowdash"])}
        params[name] = p
        kind, _ = _schema_type(prop)
        fields.append(
            ConfigField(
                name=name,
                type=kind,
                label=prop.get("title", name),
                default=None if p.secret else default,
                choices=_declared_choices({"flowdash": prop.get("x-flowdash")}),
            )
        )
    state_cls = type("ConfigState_schema", (param.Parameterized,), params)
    return state_cls, fields


def _config_from_metadata(
    metadata: PanelAppMetadata,
    viewer_cls: type | None = None,
) -> tuple[type[param.Parameterized] | None, list[ConfigField]]:
    """Resolve config into a state class and field list from component metadata."""
    schema = metadata.config_schema
    if isinstance(schema, type) and issubclass(schema, param.Parameterized):
        return _config_from_param_class(schema)
    if isinstance(schema, type) and _is_pydantic_model(schema):
        return _config_from_mapping(_pydantic_to_properties(schema))
    if isinstance(schema, dict):
        return _config_from_mapping(schema)
    if metadata.config and viewer_cls is not None:
        return _config_from_param_class(viewer_cls, names=metadata.config)
    return None, []


def _is_pydantic_model(cls: type) -> bool:
    return hasattr(cls, "model_fields") and hasattr(cls, "model_validate")


def _resolve_refs(prop: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Return *prop* with ``$ref`` pointers into *defs*, also in its ``anyOf``, replaced by their targets."""
    ref = prop.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        target = defs.get(ref.rsplit("/", 1)[-1])
        if isinstance(target, dict):
            # The target's title and description name its class, not this field.
            target = {k: v for k, v in target.items() if k not in ("title", "description")}
            prop = {**target, **{k: v for k, v in prop.items() if k != "$ref"}}
    if isinstance(prop.get("items"), dict):
        prop["items"] = _resolve_refs(dict(prop["items"]), defs)
    if isinstance(prop.get("anyOf"), list):
        prop["anyOf"] = [
            _resolve_refs(dict(o), defs) if isinstance(o, dict) else o for o in prop["anyOf"]
        ]
    return prop


def _json_default(annotation: Any, default: Any) -> Any:
    """Return a Pydantic field's default as JSON data, as a saved dashboard holds it.

    A nested model becomes a dict, an Enum member its value and a tuple a
    list, since node data must be JSON. A default that cannot be converted is
    kept as it is.
    """
    if default is None:
        return None
    try:
        from pydantic import TypeAdapter

        return TypeAdapter(annotation).dump_python(default, mode="json")
    except Exception:
        return default


def _pydantic_to_properties(cls: type) -> dict[str, Any]:
    """Return the JSON schema properties of a Pydantic model, with its Python defaults.

    The types come from the model's JSON schema, with ``$ref`` pointers such
    as an Enum's resolved, and the defaults from its fields, as JSON data. A
    model whose JSON schema cannot be generated gives untyped properties.
    """
    from pydantic_core import PydanticUndefined

    try:
        schema = cls.model_json_schema()
    except Exception:
        schema = {}
    described = schema.get("properties", {}) if isinstance(schema, dict) else {}
    defs = schema.get("$defs", {}) if isinstance(schema, dict) else {}
    properties = {}
    for name, fieldinfo in cls.model_fields.items():
        if getattr(fieldinfo, "default_factory_takes_data", False):
            default = None
        else:
            try:
                default = fieldinfo.get_default(call_default_factory=True)
            except Exception:
                default = None
        if default is ... or default is PydanticUndefined:
            default = None
        prop = _resolve_refs(
            dict(described.get(fieldinfo.alias or name) or described.get(name) or {}), defs
        )
        default = _json_default(fieldinfo.annotation, default)
        prop.setdefault("title", name.replace("_", " ").title())
        extra = (
            fieldinfo.json_schema_extra if isinstance(fieldinfo.json_schema_extra, dict) else {}
        )
        if "x-flowdash" in extra:
            prop["x-flowdash"] = extra["x-flowdash"]
        prop["default"] = default
        properties[name] = prop
    return {"properties": properties}


def _ports_from_metadata(
    metadata: PanelAppMetadata,
) -> tuple[list[OutputPort], list[InputPort]]:
    outputs = []
    for item in metadata.provides:
        if isinstance(item, str):
            outputs.append(OutputPort(name=item))
        elif isinstance(item, dict):
            outputs.append(
                OutputPort(
                    name=item["key"],
                    type=item.get("type"),
                    label=item.get("label"),
                )
            )

    inputs = []
    for item in metadata.requires:
        if isinstance(item, str):
            inputs.append(InputPort(name=item))
        elif isinstance(item, dict):
            inputs.append(
                InputPort(
                    name=item.get("key", ""),
                    type=item.get("type"),
                    label=item.get("label"),
                    required=item.get("required", True),
                    blocking=item.get("blocking", True),
                    default=item.get("fallback"),
                    multiple=item.get("multiple"),
                )
            )

    return outputs, inputs


def _type_from_parameter(viewer_cls: type, port: OutputPort) -> OutputPort:
    """Type an untyped output after the Parameter of the same name on the viewer.

    The base ``param.Parameter`` accepts anything, so it leaves the port untyped
    rather than refusing to connect to every typed input.
    """
    p = viewer_cls.param.objects("existing").get(port.name)
    if port.type is not None or p is None or type(p) is param.Parameter:
        return port
    return replace(port, type=type(p).__name__)


def widget_hint(p: param.Parameter) -> str | None:
    """Return the ``widget`` a param's FlowDash metadata asks the inspector for, or None.

    E.g. ``"code"``, ``"format"`` or ``"thresholds"`` from
    ``metadata={"flowdash": {"widget": "format"}}``.
    """
    hint = _flowdash_metadata(p).get("widget")
    return hint if isinstance(hint, str) else None


def _flowdash_metadata(p: param.Parameter) -> dict[str, Any]:
    """Return the ``"flowdash"`` namespace of a Parameter's metadata, or an empty dict."""
    namespace = (p.metadata or {}).get("flowdash")
    return namespace if isinstance(namespace, dict) else {}


def _parameter_outputs(viewer_cls: type) -> list[OutputPort]:
    """List the Parameters a viewer class declares as outputs through metadata."""
    outputs = []
    for pname, p in viewer_cls.param.objects("existing").items():
        declared = _flowdash_metadata(p)
        if not declared.get("output"):
            continue
        if pname in _BASE_PARAMS or pname.startswith("_"):
            raise ValueError(
                f"Parameter {pname!r} on {viewer_cls.__name__} is declared as a flowdash "
                "output but cannot be a port: base Viewable parameters and names "
                "starting with an underscore are not ports. Rename the Parameter."
            )
        outputs.append(
            _type_from_parameter(viewer_cls, OutputPort(pname, label=declared.get("label")))
        )
    return outputs


def _parameter_aliases(viewer_cls: type) -> dict[str, str]:
    """Map the former names a viewer's Parameters declare in metadata to their current names."""
    aliases = {}
    for pname, p in viewer_cls.param.objects("existing").items():
        former = _flowdash_metadata(p).get("aliases") or []
        if isinstance(former, str):
            former = [former]
        for old in former:
            aliases[old] = pname
    return aliases


def _root_package(cls: type) -> str:
    return cls.__module__.split(".", 1)[0]


def _from_panel(owner: type, own_root: str) -> bool:
    """Whether *owner* comes from Panel or an installed Panel extension such as panel-material-ui.

    The registered component's own top-level package never counts, so an
    extension named ``panel_<name>`` that ships FlowDash components keeps the
    ports it declares.
    """
    root = _root_package(owner)
    return root != own_root and _is_panel_package(root)


@functools.cache
def _is_panel_package(root: str) -> bool:
    if root == "panel":
        return True
    if not root.startswith("panel_"):
        return False
    # A project's own module may be called `panel_app`, so only installed
    # distributions count. Looked up by name rather than through
    # packages_distributions(), which leaves out editable installs.
    try:
        importlib.metadata.distribution(root.replace("_", "-"))
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def declared_outputs(obj: Any) -> dict[str, tuple[Any, Any, int]]:
    """Return ``param.outputs()`` of a Viewer or Viewable class or instance.

    A Viewable only declares outputs on its own classes. Those are read from
    the class dicts, since ``param.outputs()`` reads every attribute of the
    Panel classes too, and some of those (an ESM component's bundle paths)
    raise when read off a component defined outside a module file.
    """
    cls = obj if isinstance(obj, type) else type(obj)
    if issubclass(cls, Viewer):
        return obj.param.outputs()
    outputs = {}
    own_root = _root_package(cls)
    for klass in reversed([k for k in cls.__mro__ if not _from_panel(k, own_root)]):
        for name, attr in vars(klass).items():
            dinfo = getattr(attr, "_dinfo", None)
            if not isinstance(dinfo, dict) or "outputs" not in dinfo:
                continue
            method = getattr(obj, name)
            for override, otype, idx in dinfo["outputs"]:
                outputs[override or name] = (otype, method, idx)
    return outputs


def _ports_from_viewer_class(
    viewer_cls: type,
    exclude: set[str] | None = None,
) -> tuple[list[OutputPort], list[InputPort]]:
    exclude = exclude or set()
    # A Viewable inherits the many params of the Panel class it builds on
    # (`object`, `value`, `disabled`, ...), which are its view, not inputs. Its
    # own params, declared on the component's classes, are inputs as on a Viewer.
    own_only = not issubclass(viewer_cls, Viewer)
    own_root = _root_package(viewer_cls)
    # Introspected off the class rather than an instance: constructing every
    # registered Viewer just to read its ports would run each component's
    # __init__ on every session, so one component doing work there would slow
    # down dashboards that never place it.
    output_info = declared_outputs(viewer_cls)
    mro_dicts = [cls.__dict__ for cls in viewer_cls.__mro__]

    outputs = []
    for name, (ptype, _method, _index) in output_info.items():
        if not any(name in d for d in mro_dicts):
            continue
        if ptype is None:
            type_str = None
        elif isinstance(ptype, type):
            type_str = ptype.__name__
        else:
            type_str = type(ptype).__name__
        outputs.append(OutputPort(name=name, type=type_str))

    outputs += _parameter_outputs(viewer_cls)
    output_names = {port.name for port in outputs}

    inputs = []
    for pname, p in viewer_cls.param.objects("existing").items():
        if (
            pname in _BASE_PARAMS
            or pname.startswith("_")
            or not p.serializable
            or pname in exclude
            or pname in output_names
            or (own_only and _from_panel(p.owner, own_root))
        ):
            continue
        type_str = type(p).__name__ if p else None
        flowdash = _flowdash_metadata(p)
        required = bool(flowdash.get("required", False))
        inputs.append(
            InputPort(
                name=pname,
                type=type_str,
                required=required,
                blocking=bool(flowdash.get("blocking", required)),
                # Carried through so that disconnecting an edge resets the port
                # to a value the target param will actually accept.
                default=p.default,
                parameter=p,
            )
        )

    return outputs, inputs


def is_view_class(app: Any) -> bool:
    """Whether *app* is a Panel ``Viewer`` or ``Viewable`` class, whose params are its ports."""
    return isinstance(app, type) and issubclass(app, (Viewer, Viewable))


def _mark_failure_handlers(
    component_id: str, inputs: list[InputPort], names: list[str]
) -> list[InputPort]:
    """Flag the inputs a component declares it can receive a failure on."""
    unknown = set(names) - {port.name for port in inputs}
    if unknown:
        raise ValueError(
            f"'{component_id}' declares handles_failures for unknown inputs: "
            f"{', '.join(sorted(unknown))}."
        )
    marked = []
    for port in inputs:
        if port.name in names:
            if port.parameter is not None:
                try:
                    validate_native(port.parameter, param.ReactiveError(Exception()))
                except Exception as exc:
                    raise ValueError(
                        f"Input '{port.name}' of '{component_id}' declares handles_failures, "
                        f"but its parameter would reject a failure: {exc}"
                    ) from exc
            port = replace(port, handles_failures=True)
        marked.append(port)
    return marked


def _size_hint(component_id: str, name: str, hint: Any) -> dict[str, float] | None:
    """Keep the positive ``width`` and ``height`` pixel values of a tile size hint."""
    if hint is None:
        return None
    if not isinstance(hint, dict):
        logger.warning("Ignoring %s of '%s': expected a dict, got %r.", name, component_id, hint)
        return None
    size = {}
    for key, value in hint.items():
        valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        if key in ("width", "height") and valid:
            size[key] = value
        else:
            logger.warning(
                "Ignoring %s[%r] of '%s': size hints take positive 'width' and "
                "'height' values in pixels.",
                name,
                key,
                component_id,
            )
    return size or None


def declared_port_aliases(entry: RegistryEntry) -> dict[str, str | tuple[str, str]]:
    """Collect port renames without importing a lazily registered component."""
    params = _parameter_aliases(entry.app) if is_view_class(entry.app) else {}
    return {**params, **entry.metadata.port_aliases}


def build_component_spec(entry: RegistryEntry) -> ComponentSpec:
    """Build a ComponentSpec from a registry entry, caching it on the entry.

    A spec is derived purely from the component's class/metadata, so it does not
    vary between sessions. Registry entries are shared across sessions, which
    makes the cache process-wide.
    """
    if entry.spec is not None:
        return entry.spec

    app = entry.app
    metadata = entry.metadata

    is_viewer = is_view_class(app)
    config_state_class, config = _config_from_metadata(
        metadata, viewer_cls=app if is_viewer else None
    )
    config_names = {f.name for f in config}

    if is_viewer:
        outputs, inputs = _ports_from_viewer_class(app, exclude=config_names)
        dec_outputs, dec_inputs = _ports_from_metadata(metadata)
        if dec_outputs:
            outputs = [_type_from_parameter(app, port) for port in dec_outputs]
            # A node has one state param per port name, so a Parameter that is
            # produced as an output cannot also be consumed as an input.
            output_names = {port.name for port in outputs}
            inputs = [port for port in inputs if port.name not in output_names]
        if dec_inputs:
            # The component's own Parameter checks the values a declared input
            # takes, connected or set as a literal, as for an introspected one.
            params = app.param.objects("existing")
            inputs = [
                replace(p, parameter=params[p.name])
                if p.parameter is None and p.name in params
                else p
                for p in dec_inputs
                if p.name not in config_names
            ]
    else:
        outputs, inputs = _ports_from_metadata(metadata)
        inputs = [p for p in inputs if p.name not in config_names]

    if metadata.handles_failures:
        inputs = _mark_failure_handlers(entry.app_id, inputs, metadata.handles_failures)

    port_aliases = declared_port_aliases(entry)
    output_names = {port.name for port in outputs}
    for old, new in list(port_aliases.items()):
        if isinstance(new, tuple) and new[0] not in output_names:
            logger.warning(
                "%s: port alias %r names %r with a type, which is no output; ignoring it.",
                entry.app_id,
                old,
                new[0],
            )
            del port_aliases[old]
    port_forms = {old: new[1] for old, new in port_aliases.items() if isinstance(new, tuple)}
    port_aliases = {
        old: new[0] if isinstance(new, tuple) else new for old, new in port_aliases.items()
    }

    spec = ComponentSpec(
        component_id=entry.app_id,
        title=entry.title,
        description=metadata.description,
        summary=metadata.summary,
        aliases=list(metadata.aliases),
        icon=metadata.icon,
        tags=metadata.tags,
        outputs=outputs,
        inputs=inputs,
        default_size=_size_hint(entry.app_id, "default_size", metadata.default_size),
        max_size=_size_hint(entry.app_id, "max_size", metadata.max_size),
        min_size=_size_hint(entry.app_id, "min_size", metadata.min_size),
        framed=metadata.framed,
        fit_content=metadata.fit_content,
        config=config,
        config_state_class=config_state_class,
        config_editor=metadata.config_editor,
        check_config=metadata.check_config,
        contract=metadata.contract,
        config_choices=metadata.config_choices,
        config_completions=metadata.config_completions,
        port_aliases=port_aliases,
        port_forms=port_forms,
    )
    entry.spec = spec
    return spec


def build_component_specs(
    registry: dict[str, RegistryEntry],
    component_ids: t.Iterable[str] | None = None,
) -> dict[str, ComponentSpec]:
    """Build specs for component-enabled entries in a registry.

    Parameters
    ----------
    registry
        Registry entries keyed by component id; each spec's ``component_id``
        is its key.
    component_ids
        Restrict spec building to these ids. Entries outside the set are skipped
        without being introspected, so an unloaded component costs nothing.
    """
    wanted = None if component_ids is None else set(component_ids)
    specs = {}
    for app_id, entry in registry.items():
        if not entry.metadata.component:
            continue
        if wanted is not None and app_id not in wanted:
            continue
        spec = build_component_spec(entry)
        # A component another namespace shadows is offered under its qualified id.
        specs[app_id] = spec if spec.component_id == app_id else replace(spec, component_id=app_id)
    return specs
