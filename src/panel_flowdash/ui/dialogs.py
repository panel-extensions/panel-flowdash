"""Builds FlowDash's dialogs so they share one size scale, layout and keyboard behaviour.

Every dialog made with :func:`make_dialog` gets:

- a width from :data:`DIALOG_SIZES` (small, medium or large) that does not
  depend on its content;
- the title, a close button at the top right and content aligned with the
  title's left edge;
- the actions in one order: optional extra actions on the left, then Cancel,
  then the primary action at the bottom right, named for what it does;
- a primary action in the error colour when it destroys something;
- Escape and the close button to cancel, Enter in a single-line field to run
  the primary action while it is enabled, and focus on the first field when it
  opens.

:mod:`panel_flowdash.ui.menus` holds the menu half of these conventions.
"""

from __future__ import annotations

import typing as t
import weakref
from collections.abc import Iterable

import panel as pn
import panel_material_ui as pmui
import param
from panel.custom import JSComponent

#: The three dialog widths, as panel-material-ui ``width_option`` values:
#: small (444 px) for confirmations and one-field prompts, medium (600 px) for
#: forms, large (900 px) for multi-section settings, editors and traces, and
#: xlarge (1200 px) for viewers of wide content such as a popped-out table.
DIALOG_SIZES: dict[str, str] = {"small": "xs", "medium": "sm", "large": "md", "xlarge": "lg"}

#: panel-material-ui's dialog insets its content by this much and expects each
#: object's own margin to add as much again; it is not a FlowDash spacing step.
_PMUI_OBJECT_INSET = 10

#: Styling and test hook on every dialog's primary action. Enter is wired server-side by
#: :func:`submit_on_enter`, not through this class.
PRIMARY_CLASS = "fd-dialog-primary"


class DialogFocus(JSComponent):
    """Focuses the first field of the dialog it sits in whenever :attr:`opened` is bumped.

    It renders nothing. A dialog without a field keeps the focus Material UI
    gives it, and a field that already has the focus keeps it.
    """

    opened = param.Integer(default=0, doc="Bumped each time the dialog opens.")

    _esm = "dialogs_focus.js"

    def __init__(self, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)


def cancel_button(label: str = "Cancel", **params) -> pmui.Button:
    """Make the dialog's dismissing action, a text button left of the primary action."""
    return pmui.Button(label=label, variant="text", **params)


def primary_button(label: str, *, destructive: bool = False, **params) -> pmui.Button:
    """Make the dialog's main action, named for what it does, red when *destructive*."""
    css_classes = [PRIMARY_CLASS, *params.pop("css_classes", [])]
    params.setdefault("variant", "contained")
    return pmui.Button(
        label=label,
        color="error" if destructive else "primary",
        css_classes=css_classes,
        **params,
    )


def dialog_actions(
    primary: t.Any = None, cancel: t.Any = None, extra: Iterable[t.Any] = ()
) -> list:
    """Order a dialog's actions: *extra* on the left, then *cancel*, then *primary* at the right."""
    extra = list(extra)
    right = [action for action in (cancel, primary) if action is not None]
    if extra and right:
        return [*extra, pn.layout.HSpacer(), *right]
    return [*extra, *right]


def _press(button: pmui.Button) -> None:
    if button.visible and not button.disabled:
        button.param.update(clicks=button.clicks + 1)


def _single_line_fields(objects: Iterable[t.Any]) -> Iterable[t.Any]:
    for obj in objects:
        if isinstance(obj, (pn.widgets.TextAreaInput, pmui.TextAreaInput)):
            continue
        if isinstance(obj, pn.viewable.Viewable) and "enter_pressed" in obj.param:
            yield obj
        children = getattr(obj, "objects", None)
        if isinstance(children, list):
            yield from _single_line_fields(children)


def submit_on_enter(button: pmui.Button, *objects: t.Any) -> None:
    """Run *button* when Enter is pressed in any single-line field in *objects* (searched recursively).

    Enter does nothing while the button is hidden or disabled, so a form that
    is not ready to submit stays open. Fields added to a layout later need
    their own call.
    """
    # Held weakly: with the button in the fields' watchers, an editor built in a
    # session outlived the session (test_session_callback_does_not_keep_the_editor_alive).
    ref = weakref.ref(button)

    def _enter_in(field):
        # The field's browser model sends "enter" before it commits the typed text, so
        # handlers reading ``value`` would otherwise see the previous input.
        field_ref = weakref.ref(field)

        def _enter(_event):
            target = ref()
            source = field_ref()
            if source is not None:
                typed = getattr(source, "value_input", None)
                if (
                    isinstance(source.param["value"], param.String)
                    and typed is not None
                    and source.value != typed
                ):
                    source.value = typed
            if target is not None:
                _press(target)

        return _enter

    for field in _single_line_fields(objects):
        field.param.watch(_enter_in(field), "enter_pressed")


def flush(obj: t.Any) -> t.Any:
    """Drop *obj*'s left and right margins so it lines up with the dialog's title.

    The dialog body adds the inset itself, so every object starts at the same
    edge whatever its own default margin.
    """
    if not isinstance(obj, pn.viewable.Viewable) or "margin" not in obj.param:
        return obj
    margin = obj.margin
    if margin is None:
        obj.margin = (5, 0)
    elif isinstance(margin, int):
        obj.margin = (margin, 0)
    elif len(margin) == 2:
        obj.margin = (margin[0], 0)
    elif len(margin) == 4:
        obj.margin = (margin[0], 0, margin[2], 0)
    return obj


def dialog_body(*objects: t.Any, gap: int | None = None, **params) -> pn.Column:
    """Lay out *objects* as a dialog's content, flush with the title's left edge."""
    styles = dict(params.pop("styles", {}) or {})
    if gap is not None:
        styles["gap"] = f"{gap}px"
    # The column adds the objects' share of the inset once, so objects without a
    # margin line up with the title too.
    return pn.Column(
        *(flush(obj) for obj in objects),
        margin=(0, _PMUI_OBJECT_INSET),
        sizing_mode="stretch_width",
        styles=styles,
        **params,
    )


_focusers: weakref.WeakKeyDictionary[pmui.Dialog, DialogFocus] = weakref.WeakKeyDictionary()


def register_focus(dialog: pmui.Dialog, focus: DialogFocus) -> None:
    """Remember *focus* as the helper that focuses *dialog*'s first field."""
    _focusers[dialog] = focus


def focus_of(dialog: pmui.Dialog) -> DialogFocus | None:
    """Return the helper registered for *dialog*, if any."""
    return _focusers.get(dialog)


def watch_open(dialog: pmui.Dialog, focus: DialogFocus) -> None:
    """Bump *focus* each time *dialog* opens."""
    register_focus(dialog, focus)

    def _opened(event):
        if event.new:
            focus.opened += 1

    dialog.param.watch(_opened, "open")


def make_dialog(
    *objects: t.Any,
    title: str = "",
    size: str = "medium",
    primary: pmui.Button | None = None,
    cancel: pmui.Button | None = None,
    extra: Iterable[t.Any] = (),
    actions: list | None = None,
    focus: bool = True,
    submit: bool = True,
    gap: int | None = None,
    body_classes: list[str] | None = None,
    **params,
) -> pmui.Dialog:
    """Build a dialog that follows FlowDash's conventions (see the module docstring).

    Parameters
    ----------
    objects
        The content, laid out in a column flush with the title.
    title
        Heading of the dialog, in sentence case.
    size
        ``"small"``, ``"medium"`` or ``"large"`` (see :data:`DIALOG_SIZES`).
    primary, cancel
        The main action (see :func:`primary_button`) and the dismissing one
        (see :func:`cancel_button`); either may be left out.
    extra
        Further actions, placed at the left of the footer.
    actions
        The footer's actions in full, for a footer :func:`dialog_actions` cannot
        order, such as one whose primary action is swapped for another.
    focus
        Whether the first field takes the focus when the dialog opens.
    submit
        Whether Enter in a single-line field runs *primary*.
    gap
        Space between the content's objects, in pixels.
    body_classes
        CSS classes of the content column.
    params
        Further :class:`panel_material_ui.Dialog` parameters, such as ``css_classes``.
    """
    body = dialog_body(*objects, gap=gap, css_classes=body_classes or [])
    content: list = [body]
    focuser = None
    if focus:
        focuser = DialogFocus()
        content.append(focuser)
    if submit and primary is not None:
        submit_on_enter(primary, body)
    params.setdefault("show_close_button", True)
    params.setdefault("close_on_escape", True)
    params.setdefault("close_on_click", False)
    params.setdefault("open", False)
    if not params.get("full_screen"):
        params.setdefault("width_option", DIALOG_SIZES[size])
        params.setdefault("sizing_mode", "stretch_width")
    actions = dialog_actions(primary, cancel, extra) if actions is None else actions
    for action in actions:
        # Buttons keep pmui's default margin, so the footer's edges line up with the content's.
        if isinstance(action, pmui.Button):
            action.margin = (5, _PMUI_OBJECT_INSET)
    dialog = pmui.Dialog(
        objects=content,
        actions=actions,
        title=title,
        **params,
    )
    if focuser is not None:
        watch_open(dialog, focuser)
    return dialog


def dialog_content(dialog: pmui.Dialog) -> pn.Column:
    """Return the content column of a dialog built by :func:`make_dialog`.

    Meant for tests and for code that extends a dialog after building it.
    """
    return dialog.objects[0]
