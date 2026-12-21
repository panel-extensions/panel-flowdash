"""The widgets the inspector's config form uses for fields that offer choices."""

from __future__ import annotations

import typing as t

import panel as pn
import param

from panel_flowdash.component_spec import widget_hint
from panel_flowdash.spec_settings import declared_settings
from panel_flowdash.ui.code_field import CodeField, code_language
from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.multi_choice import ChipsMultiChoice
from panel_flowdash.ui.number_widgets import (
    FORMAT_WIDGET,
    THRESHOLDS_WIDGET,
    FormatInput,
    ThresholdsInput,
)
from panel_flowdash.ui.spec_field import SpecEditor

#: The widget hint of a Tool node's arguments, a form built from its tool's JSON schema.
ARGUMENTS_WIDGET = "tool_arguments"

if t.TYPE_CHECKING:
    from panel_flowdash.config_choices import Choices

EMPTY = "Not set"
# More options than this make a dropdown searchable.
_SEARCHABLE = 8


class _KeepValue:
    """Keeps a value the options do not hold instead of resetting it.

    Panel's selects reset such a value to their default while rendering it,
    which would write that default into the node's config through the form's
    link. The form is rebuilt with the value among its options once the
    choices are asked for again.
    """

    def _process_param_change(self, msg):
        value = self.value
        with param.parameterized.discard_events(self):
            props = super()._process_param_change(msg)
            self.value = value
        return props


class _ColumnIcons:
    """Mutes the type icons of the column choices among the options, see :mod:`.column_types`."""

    def __init__(self, **params):
        params["stylesheets"] = [*params.get("stylesheets", []), stylesheet("column-icon")]
        super().__init__(**params)


class ChoiceSelect(_ColumnIcons, _KeepValue, pn.ui.Select):
    """A dropdown of a field's choices."""


class ChoiceMultiSelect(_ColumnIcons, _KeepValue, ChipsMultiChoice):
    """A multi-select of a list field's choices."""


class SuggestInput(_KeepValue, pn.ui.AutocompleteInput):
    """A text field suggesting a field's choices."""


class _ShowsNone:
    """Shows None as an empty field.

    The plain number inputs format their value with a default formatter,
    which renders None as 0, so without a format of their own these show
    the value unformatted.
    """

    def _get_properties(self, doc):
        props = super()._get_properties(doc)
        if self.format is None:
            props["data"].format = None
        return props


class OptionalIntInput(_ShowsNone, pn.ui.IntInput):
    """An integer field that may be left empty."""

    value = param.Integer(default=None, allow_None=True)


class OptionalFloatInput(_ShowsNone, pn.ui.FloatInput):
    """A number field that may be left empty."""

    value = param.Number(default=None, allow_None=True)


def _missing(value: t.Any) -> str:
    return f"{value} (not available)"


def _empty_value(parameter: param.Parameter, current: t.Any) -> tuple[bool, t.Any]:
    """Return whether *parameter* can be left empty and the value that leaves it so.

    A text field is empty as None when it allows None and defaults to it,
    and as ``""`` otherwise; any other field only as None, if it allows None.
    """
    if isinstance(parameter, param.String):
        return True, None if parameter.allow_None and parameter.default is None else ""
    return bool(parameter.allow_None), None


def _select(parameter: param.Parameter, options: dict[str, t.Any], current: t.Any) -> dict:
    """Return a dropdown spec over *options*, with an empty option and the current value."""
    values = list(options.values())
    can_be_empty, empty = _empty_value(parameter, current)
    if current not in values and current not in (None, ""):
        options = {_missing(current): current, **options}
    if can_be_empty and empty not in values:
        options = {EMPTY: empty, **options}
    return {"type": ChoiceSelect, "options": options, "searchable": len(options) > _SEARCHABLE}


def choice_widget(
    parameter: param.Parameter, choices: Choices, current: t.Any
) -> dict[str, t.Any]:
    """Return the ``pn.ui.Param`` widget spec for a field with *choices* holding *current*.

    A list field gets a multi-select, a field restricted to its choices a
    dropdown, and any other a text field suggesting them. A dropdown offers
    an empty option when the field may be left empty. A current value that
    is not among the choices stays selectable, marked as not available, so
    showing the form never changes the config.
    """
    options = choices.labelled()
    values = list(options.values())
    if isinstance(parameter, (param.List, param.ListSelector)):
        extra = [value for value in current or [] if value not in values]
        options.update({_missing(value): value for value in extra})
        return {"type": ChoiceMultiSelect, "options": options}
    if choices.restrict or not isinstance(parameter, param.String):
        return _select(parameter, options, current)
    return {
        "type": SuggestInput,
        "options": [str(value) for value in values],
        "restrict": False,
        "min_characters": 0,
        "case_sensitive": False,
        "search_strategy": "includes",
    }


def plain_widget(parameter: param.Parameter, current: t.Any) -> dict[str, t.Any] | None:
    """Return the widget spec for a field without choices, or None for Panel's default.

    A list selector is a multi-select and a selector a dropdown, either
    keeping a value its objects no longer hold, marked as not available, and
    a dropdown offering an empty option if the selector allows None. An
    optional number shows None as empty rather than as 0 or its lower bound. A
    number format, a list of thresholds, a text field marked as code and a
    spec with settings get their own editors, see
    :mod:`panel_flowdash.ui.number_widgets`, :mod:`panel_flowdash.ui.code_field`
    and :mod:`panel_flowdash.ui.spec_field`.
    """
    if isinstance(parameter, param.ListSelector):
        options = dict(parameter.get_range())
        extra = [value for value in current or [] if value not in options.values()]
        options.update({_missing(value): value for value in extra})
        return {"type": ChoiceMultiSelect, "options": options}
    if isinstance(parameter, param.Selector):
        return _select(parameter, dict(parameter.get_range()), current)
    if (settings := declared_settings(parameter)) is not None:
        return {"type": SpecEditor, "settings": settings}
    if (language := code_language(parameter)) is not None:
        return {"type": CodeField, "language": language}
    hint = widget_hint(parameter)
    if hint == FORMAT_WIDGET and isinstance(parameter, param.String):
        return {"type": FormatInput}
    if hint == THRESHOLDS_WIDGET and isinstance(parameter, param.List):
        return {"type": ThresholdsInput}
    if isinstance(parameter, param.Number) and parameter.allow_None:
        widget = OptionalIntInput if isinstance(parameter, param.Integer) else OptionalFloatInput
        return {"type": widget, "placeholder": EMPTY}
    return None


def form_widgets(
    state: param.Parameterized, names: t.Iterable[str], choices: t.Mapping[str, Choices]
) -> dict[str, dict[str, t.Any]]:
    """Return the widget specs of the fields of *state* among *names* that need one.

    Fields with *choices* get :func:`choice_widget`, others :func:`plain_widget`
    where Panel's default would not let them be left empty.
    """
    widgets = {}
    for name in names:
        parameter, current = state.param[name], getattr(state, name)
        if widget_hint(parameter) == ARGUMENTS_WIDGET and isinstance(parameter, param.Dict):
            from panel_flowdash.ui.tool_arguments import ToolArguments

            schema = choices[name].schema if name in choices else None
            widgets[name] = {"type": ToolArguments, "schema": schema}
        elif (settings := declared_settings(parameter)) is not None:
            widgets[name] = {
                "type": SpecEditor,
                "settings": settings,
                "choices": setting_choices(choices, name),
            }
        elif name in choices:
            widgets[name] = choice_widget(parameter, choices[name], current)
        elif (spec := plain_widget(parameter, current)) is not None:
            widgets[name] = spec
    return widgets


def setting_choices(choices: t.Mapping[str, Choices], name: str) -> dict[str, Choices]:
    """Return the choices of the settings of the spec field *name*, by setting path."""
    prefix = f"{name}."
    return {key[len(prefix) :]: value for key, value in choices.items() if key.startswith(prefix)}


def widgets_key(widgets: t.Mapping[str, dict[str, t.Any]]) -> tuple:
    """Return a comparable summary of widget specs, to tell whether a form must be rebuilt.

    A spec field takes new choices in place, so they are left out.
    """
    widgets = {
        name: {k: v for k, v in spec.items() if k != "choices"}
        if spec.get("type") is SpecEditor
        else spec
        for name, spec in widgets.items()
    }

    def freeze(value):
        if isinstance(value, dict):
            return tuple((k, freeze(v)) for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return tuple(freeze(v) for v in value)
        try:
            hash(value)
        except TypeError:
            return repr(value)
        return value

    return tuple(sorted((name, freeze(spec)) for name, spec in widgets.items()))
