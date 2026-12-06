"""The arguments form of a Tool node: one input per property of the tool's JSON schema.

Each argument is typed in, or wired to one of the node's inputs, which
stores it as a placeholder such as ``{{ data }}`` (see
:mod:`panel_flowdash.tool_node`). A wired argument shows where its value
comes from instead of an input.
"""

from __future__ import annotations

import json
import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.widgets.base import CompositeWidget

from panel_flowdash.ui.number_widgets import _label

#: The inputs an argument can be wired to, as the select names them.
WIRES = {
    "Typed in": "",
    "From the table input": "{{ data }}",
    "From the text input": "{{ context }}",
    "From the value input": "{{ value }}",
}


def _placeholder(value: t.Any) -> str | None:
    from panel_flowdash.tool_node import _WHOLE

    if isinstance(value, str) and (match := _WHOLE.match(value)):
        port, key = match.groups()
        return "{{ " + port + (f".{key}" if key else "") + " }}"
    return None


def _kind(prop: t.Mapping[str, t.Any]) -> str:
    if "enum" in prop:
        return "enum"
    kind = prop.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    return kind if kind in ("string", "integer", "number", "boolean") else "json"


class ToolArguments(CompositeWidget):
    """A form for a Tool node's arguments, built from its tool's JSON schema."""

    value = param.Dict(default={}, allow_None=True)

    schema = param.Dict(default=None, allow_None=True, doc="The JSON schema of the arguments.")

    description = param.String(
        default=None,
        allow_None=True,
        doc="""
        The field's doc, shown as a tooltip beside its name.""",
    )

    _composite_type: t.ClassVar[type] = pmui.Column

    def __init__(self, **params):
        super().__init__(**params)
        self._syncing = False
        self._label = _label(self.label or "", self.description)
        self.param.watch(self._on_value, "value")
        self.param.watch(lambda _e: self._render(), "schema")
        self._composite.margin = (5, 10)
        self._render()

    def _properties(self) -> dict[str, t.Any]:
        schema = self.schema or {}
        properties = dict(schema.get("properties") or {})
        for name in self.value or {}:
            properties.setdefault(name, {})
        return properties

    def _on_value(self, _event):
        if not self._syncing:
            self._render()

    def _set(self, name: str, value: t.Any):
        current = dict(self.value or {})
        if value is None or value == "":
            current.pop(name, None)
        else:
            current[name] = value
        self._syncing = True
        try:
            self.value = current
        finally:
            self._syncing = False

    def _render(self):
        properties = self._properties()
        if not properties:
            empty = pmui.Typography(
                "Pick a tool to set its arguments."
                if self.schema is None
                else "The tool takes no arguments.",
                variant="caption",
                margin=(2, 0, 0, 0),
            )
            self._composite[:] = [self._label, empty]
            return
        required = set((self.schema or {}).get("required") or ())
        rows = [self._row(name, prop, name in required) for name, prop in properties.items()]
        self._composite[:] = [self._label, *rows]

    def _row(self, name: str, prop: t.Mapping[str, t.Any], required: bool) -> pn.viewable.Viewable:
        current = (self.value or {}).get(name)
        wired = _placeholder(current)
        options = dict(WIRES)
        if wired is not None and wired not in options.values():
            options[f"From {wired.strip('{} ')}"] = wired
        wire = pmui.Select(
            options=options,
            value=wired or "",
            size="small",
            margin=(0, 0, 0, 8),
            width=180,
            label="Source",
            css_classes=["fd-tool-arg-wire"],
        )
        typed = self._typed(name, prop, None if wired else current)
        typed.visible = wired is None
        chip = pmui.Chip(
            label=f"Wired: {(wired or '').strip('{} ')}",
            size="small",
            color="primary",
            variant="outlined",
            margin=(4, 0),
            visible=wired is not None,
            css_classes=["fd-tool-arg-wired"],
        )

        def rewired(event):
            if event.new:
                self._set(name, event.new)
                chip.label = f"Wired: {event.new.strip('{} ')}"
            else:
                self._set(name, None)
            typed.visible = not event.new
            chip.visible = bool(event.new)

        wire.param.watch(rewired, "value")
        title = name + (" *" if required else "")
        return pmui.Column(
            pn.Row(
                _label(title, prop.get("description")),
                pn.Spacer(sizing_mode="stretch_width"),
                wire,
                margin=0,
                sizing_mode="stretch_width",
            ),
            typed,
            chip,
            margin=(4, 0),
            sizing_mode="stretch_width",
            css_classes=["fd-tool-arg"],
            name=name,
        )

    def _typed(self, name: str, prop: t.Mapping[str, t.Any], current: t.Any):
        kind = _kind(prop)
        common = {"size": "small", "margin": 0, "sizing_mode": "stretch_width"}
        default = prop.get("default")
        if kind == "enum":
            widget = pmui.Select(
                options=["", *prop["enum"]], value=current if current is not None else "", **common
            )
        elif kind == "boolean":
            widget = pmui.Checkbox(
                label=name, value=bool(current if current is not None else default), margin=0
            )
        elif kind == "integer" and (current is None or _is_int(current)):
            widget = pmui.IntInput(value=current, placeholder=_hint(default), **common)
        elif kind == "number" and (current is None or _is_number(current)):
            widget = pmui.FloatInput(value=current, placeholder=_hint(default), **common)
        elif kind == "string":
            widget = pmui.TextInput(
                value=current if isinstance(current, str) else "",
                placeholder=_hint(default),
                **common,
            )
        else:
            text = "" if current is None else json.dumps(current)
            widget = pmui.TextInput(value=text, placeholder=_hint(default) or "JSON", **common)

            def parsed(event):
                try:
                    self._set(name, json.loads(event.new) if event.new.strip() else None)
                except ValueError:
                    self._set(name, event.new)

            widget.param.watch(parsed, "value")
            return widget
        widget.param.watch(lambda event: self._set(name, event.new), "value")
        return widget


def _is_int(value: t.Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: t.Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _hint(default: t.Any) -> str:
    return "" if default is None else f"Default: {json.dumps(default)}"
