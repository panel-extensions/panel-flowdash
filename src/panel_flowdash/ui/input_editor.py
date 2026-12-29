"""The inspector's editor of a literal value for an unconnected input."""

from __future__ import annotations

import ast
import typing as t
from functools import partial

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.input_literals import _plain, explain, literal_parameter, port_literal
from panel_flowdash.ui.choice_widgets import form_widgets, widgets_key
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.ui.tokens import m
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.component_spec import InputPort
    from panel_flowdash.config_choices import Choices

VALUE_LABEL = "Value"

# Every kind of field, typed or chosen, sits at the inset of the error under it. The
# fields pn.Param generates would otherwise keep Panel's default margin, so they get it
# explicitly.
_FIELD_MARGIN = m(2, 3)

_EXAMPLES = (
    (param.Range, "(2010, 2020)"),
    (param.Tuple, "(1, 2)"),
    (param.List, "[1, 2]"),
    (param.Dict, '{"name": 1}'),
)


def _typed_as_text(parameter: param.Parameter) -> bool:
    """Whether a value of *parameter* is typed as text, as a Python literal.

    A range with bounds gets a slider and a selector a dropdown; lists,
    tuples, mappings and untyped values are written out.
    """
    if isinstance(parameter, param.Selector):
        return False
    if isinstance(parameter, param.Range):
        return None in (parameter.bounds or (None, None))
    return isinstance(parameter, (param.List, param.Tuple, param.Dict)) or (
        type(parameter) is param.Parameter
    )


_NOT_A_LITERAL = object()


def _reads_as(text: str) -> t.Any:
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return _NOT_A_LITERAL


def _bare_text(text: str) -> bool:
    """Whether *text* reads as itself: no literal and nothing starting one, like ``TX``."""
    return bool(text) and text[0] not in "([{'\"" and _reads_as(text) is _NOT_A_LITERAL


def _as_text(value: t.Any) -> str:
    """Write *value* as it is typed, a string without quotes if it reads back as itself."""
    if value is None:
        return ""
    if isinstance(value, str) and value == value.strip() and _bare_text(value):
        return value
    return repr(value)


class LiteralEditor(Viewer):
    """A typed field editing the literal value of one input.

    The field follows the input's Parameter, or its port type, and offers the
    choices the component computes for the input, like a config field. Each
    edit calls *on_change* with the new value; *on_change* raises ValueError
    to refuse it, and the reason is shown under the field. Emptying the field
    keeps the value; :meth:`clear` removes it, calling *on_change* with None.
    ``is_set`` says whether a value is set, for the caller to offer removing it.
    """

    is_set = param.Boolean(default=False, doc="Whether a value is set on the input.")

    def __init__(
        self,
        port: InputPort,
        value: t.Any,
        is_set: bool,
        on_change: t.Callable[[t.Any], None],
        choices: Choices | None = None,
        style: t.Callable[[pn.viewable.Viewable], None] | None = None,
        live: param.Parameter | None = None,
    ):
        super().__init__(is_set=is_set)
        self.port = port
        self._live = live
        self._on_change = on_change
        self._style = style
        self._syncing = False
        parameter = literal_parameter(port, live)
        if parameter is None:
            raise ValueError(f"Input '{port.name}' cannot hold a literal value.")
        parameter.label = VALUE_LABEL
        self._parameter = parameter
        self._current = port_literal(port, value) if is_set else None
        self._options = _options(parameter) if isinstance(parameter, param.Selector) else None
        self._holder = type(f"Literal_{port.name}", (param.Parameterized,), {"value": parameter})()
        self._offer(self._current)
        self._holder.value = self._current if is_set else _initial(port, self._holder.param.value)
        self._text = None
        if _typed_as_text(parameter):
            self._text = pn.ui.TextInput(
                label=VALUE_LABEL,
                value=_as_text(self._holder.value),
                sizing_mode="stretch_width",
                margin=_FIELD_MARGIN,
                css_classes=["fd-literal-text"],
            )
            self._text.param.watch(self._typed, "value")
            if style is not None:
                style(self._text)
        self.choices_key = ()
        self._form = pn.Column(margin=0, sizing_mode="stretch_width")
        self.set_choices(choices)
        self._error = pn.ui.Typography(
            "",
            variant="caption",
            color="error",
            visible=False,
            margin=m(t=1, x=3),
            css_classes=["fd-literal-error"],
        )
        self._holder.param.watch(self._edited, "value")
        self._layout = pn.Column(
            self._form,
            self._error,
            margin=m(t=3),
            sizing_mode="stretch_width",
            css_classes=["fd-literal-editor"],
        )

    def set_choices(self, choices: Choices | None):
        """Offer *choices* in the field, rebuilding it only if its widget changes."""
        mapping = {"value": choices} if choices is not None else {}
        widgets = form_widgets(self._holder, ["value"], mapping)
        if self._text is not None and not widgets:
            if not self._form.objects:
                self._form[:] = [self._text]
            return
        key = widgets_key(widgets)
        if key == self.choices_key and self._form.objects:
            return
        current = self._form[0] if self._form.objects else None
        spec = widgets.get("value") or {}
        field = getattr(current, "_widgets", {}).get("value") if current is not None else None
        if field is not None and spec and type(field) is spec.get("type"):
            # The same kind of field with other options: update it, so text
            # being typed into it stays.
            field.param.update(**{k: v for k, v in spec.items() if k != "type"})
            self.choices_key = key
            return
        self.choices_key = key
        form = pn.Param(
            self._holder,
            parameters=["value"],
            widgets=widgets or None,
            show_name=False,
            expand_button=False,
            sizing_mode="stretch_width",
            margin=0,
        )
        for name, widget in form._widgets.items():
            if name != "_title":
                widget.margin = _FIELD_MARGIN
                if self._style is not None:
                    self._style(widget)
        self._form[:] = [form]

    def sync(self, value: t.Any, is_set: bool):
        """Show *value*, set elsewhere, e.g. by undo or the agent, without calling *on_change*."""
        self.is_set = is_set
        self._current = port_literal(self.port, value) if is_set else None
        self._offer(self._current)
        shown = self._current if is_set else _initial(self.port, self._holder.param.value)
        self._show(shown)
        self._error.visible = False

    def _offer(self, value: t.Any):
        """Offer the options of a Selector input, plus *value* if they lack it.

        The options are the ones the component's Selector has now, which it
        may change as it runs. A literal it does not offer (yet), e.g. one
        saved with the dashboard before the data that has it arrived, is
        held until it does (see `FlowDash`), so the field shows it too.
        """
        current = self._holder.param.value
        if self._options is None:
            return
        live = self._live
        if isinstance(live, param.Selector) and _plain(live.objects):
            options = _options(live)
        else:
            options = self._options
        if value is not None:
            held = (
                value
                if isinstance(current, param.ListSelector) and isinstance(value, list)
                else [value]
            )
            offered = list(options.values()) if isinstance(options, dict) else options
            missing = [v for v in held if v not in offered]
            if isinstance(options, dict):
                options = {**options, **{str(v): v for v in missing}}
            else:
                options = [*options, *missing]
        if _options(current) != options:
            current.objects = options

    def _show(self, value: t.Any):
        self._syncing = True
        try:
            if self._holder.value != value:
                self._holder.value = value
        finally:
            self._syncing = False
        if self._text is not None:
            _later(partial(self._show_text, _as_text(value)))

    def _show_text(self, text: str):
        if self._text.value == text:
            return
        self._syncing = True
        try:
            self._text.value = text
        finally:
            self._syncing = False

    def _refuse(self, reason: str):
        self._error.object = escape_markdown(reason)
        self._error.visible = True

    def _typed(self, event):
        if self._syncing:
            return
        text = event.new.strip()
        if not text:
            self._show(self._current if self._current is not None else self._holder.value)
            self._error.visible = False
            return
        value = _reads_as(text)
        if type(self._parameter) is param.Parameter and _bare_text(text):
            value = text
        if value is _NOT_A_LITERAL:
            example = next(
                (e for cls, e in _EXAMPLES if isinstance(self._parameter, cls)), '42 or "text"'
            )
            self._refuse(f"{text!r} is not a value. Write it like {example}.")
            return
        try:
            self._holder.value = port_literal(self.port, value)
        except (ValueError, TypeError) as exc:
            self._refuse(explain(self._holder.param.value, exc))

    def _edited(self, event):
        if self._syncing:
            return
        if event.new is None:
            # An emptied field, or text a number field cannot read, keeps the value;
            # clear() removes it.
            self._show(self._current if self._current is not None else event.old)
            self._error.visible = False
            return
        try:
            self._on_change(event.new)
        except ValueError as exc:
            self._refuse(error_text(exc))
            return
        self._current = event.new
        self._error.visible = False
        self.is_set = True
        if self._text is not None:
            self._show(event.new)

    def clear(self):
        """Remove the value set on the input and show the default again."""
        self._on_change(None)
        self.sync(None, False)

    def __panel__(self):
        """Render the editor."""
        return self._layout


def _later(callback: t.Callable[[], None]):
    """Run *callback* after the current change from the browser has been processed.

    A value written back to a field from within the callback of the change
    the browser sent for it is not sent back, so the field would keep showing
    what was typed.
    """
    doc = pn.state.curdoc
    if doc is not None and doc.session_context is not None:
        doc.add_next_tick_callback(callback)
    else:
        callback()


def _options(parameter: param.Selector) -> list | dict:
    return dict(parameter.names) if parameter.names else list(parameter.objects)


def _initial(port: InputPort, parameter: param.Parameter) -> t.Any:
    """Return the value an input shows while nothing is set: its default or its component's."""
    for default in (
        port.default,
        port.parameter.default if port.parameter is not None else None,
    ):
        if default is None:
            continue
        try:
            parameter._validate(default)
        except Exception:
            continue
        return default
    return None
