"""A tile overlay that explains, over the stale content, why a tile could not update."""

from __future__ import annotations

import typing as t
from dataclasses import dataclass, field
from functools import cached_property

import panel as pn

from panel_flowdash.ui.text import escape_markdown, text_typography
from panel_flowdash.value_text import is_restricted

if t.TYPE_CHECKING:
    from collections.abc import Callable

    from panel.viewable import Viewable

    from panel_flowdash.dataflow_engine import InputFailure, InputFailures

# The scrim fades stale content without taking part in layout, so a tile is
# sized by its content as it is without failure handling. It is derived from the
# theme to read in both light and dark mode, and lets the stale content show
# through so it is clear the message is about what is behind it.
_SCRIM_STYLES = {
    "position": "absolute",
    "inset": "0",
    "z-index": "10",
    "background": (
        "color-mix(in srgb, var(--mui-palette-background-paper, "
        "var(--panel-background-color, #fff)) 82%, transparent)"
    ),
    "overflow": "auto",
}

_OPAQUE = {
    "background": "var(--mui-palette-background-paper, var(--panel-background-color, #fff))"
}

_ICON_SX = {
    "alignItems": "center",
    "bgcolor": "color-mix(in srgb, currentColor 14%, transparent)",
    "borderRadius": "50%",
    "color": "error.main",
    "display": "flex",
    "height": 40,
    "justifyContent": "center",
    "width": 40,
}

_SIZING_PARAMS = (
    "sizing_mode",
    "width",
    "height",
    "min_width",
    "min_height",
    "max_width",
    "max_height",
)


def _wrapper_sizing(view: Viewable, **overrides) -> dict:
    """Return the sizing of the wrapper around *view*: the view's, as Panel resolves it with the scrim.

    A fixed size along an axis the view stretches or scales on becomes its
    minimum, and the scrim, which stretches both ways, makes a wrapper
    stretching or scaling one way do so both ways unless the other is fixed.
    Passed resolved, Panel has nothing to convert or override, and warns about
    neither on every tile.
    """
    sizing = {name: getattr(view, name) for name in _SIZING_PARAMS}
    sizing.update({k: v for k, v in overrides.items() if k in _SIZING_PARAMS})
    mode = sizing["sizing_mode"]
    if not isinstance(mode, str) or not mode.startswith(("stretch_", "scale_")):
        return sizing
    prefix, _, axes = mode.partition("_")
    for axis in ("width", "height"):
        if axes in (axis, "both") and sizing[axis] is not None:
            sizing[f"min_{axis}"] = sizing[axis]
            sizing[axis] = None
    other = "height" if axes == "width" else "width"
    if axes != "both" and sizing[other] is None:
        sizing["sizing_mode"] = f"{prefix}_both"
    return sizing


@dataclass(frozen=True)
class FailureMessage:
    """What a failure overlay says about the failed inputs of one tile.

    ``sources`` names the upstream components whose failure stopped the tile,
    in the words the user sees; ``details`` holds the technical explanation
    shown behind the Details disclosure.
    """

    sources: list[str] = field(default_factory=list)
    details: str = ""
    restricted: bool = False


# A refusal says only that the viewer may not see the data: naming the
# resource, or quoting the error, would tell them what they may not see.
RESTRICTED_TITLE = "Restricted"
RESTRICTED_TEXT = "You do not have access to the data behind this tile."
_RESTRICTED = FailureMessage(restricted=True)


def _sentence(sources: list[str]) -> str:
    if not sources:
        return "An upstream step failed, so this shows its last result."
    first = [f"**{escape_markdown(name)}**" for name in sources[:-1]]
    last = f"**{escape_markdown(sources[-1])}**"
    joined = f"{', '.join(first)} and {last}" if first else last
    return f"{joined} stopped the data, so this shows its last result."


def icon_badge(icon: str, color: str = "error.main") -> pn.ui.Typography:
    """Return a Material icon in a tinted circle, to lead a centred state message."""
    return pn.ui.Typography(
        f'<span class="material-icons" aria-hidden="true">{escape_markdown(icon)}</span>',
        align="center",
        margin=(0, 0, 8, 0),
        sx={**_ICON_SX, "color": color},
    )


def restricted_failures(failed: dict[str, InputFailure]) -> bool:
    """Return whether any of the failed inputs *failed* was refused access, see :func:`is_restricted`."""
    return any(is_restricted(getattr(failure, "error", None)) for failure in failed.values())


def restricted_placeholder(text: str = RESTRICTED_TEXT, **params) -> pn.Column:
    """Return the neutral message a tile shows in place of data the viewer may not access.

    For a component that receives failures itself (``handles_failures``) and
    finds one :func:`is_restricted`, so it looks like the tiles FlowDash covers.
    FlowDash also shows it, with its own *text*, for a component the viewer
    may not use.
    """
    return pn.Column(
        pn.layout.VSpacer(),
        icon_badge("lock", "text.secondary"),
        pn.ui.Typography(
            RESTRICTED_TITLE,
            variant="subtitle1",
            align="center",
            margin=(0, 16, 4, 16),
            sx={"fontWeight": 500, "textAlign": "center"},
        ),
        text_typography(
            text,
            variant="body2",
            align="center",
            margin=(0, 16),
            sx={"color": "text.secondary", "textAlign": "center"},
        ),
        pn.layout.VSpacer(),
        **{
            "css_classes": ["flowdash-restricted"],
            "margin": 0,
            "sizing_mode": "stretch_both",
            **params,
        },
    )


class FailureOverlay(pn.Column):
    """A view with a message that covers it while any of its inputs is failed.

    ``objects`` stays ``[view, overlay]``; the overlay is a sibling that is
    only visible while the failures are non-empty. Its children are mounted
    on the first failure. ``actions`` is available from the start to add
    buttons next to the Details toggle, e.g. a way to the editor.
    A failure that :func:`is_restricted` turns the message into a neutral
    "Restricted" one, without the names of the failed components or details,
    over an opaque scrim, whatever *describe* says. One refused input is
    enough: a genuine failure of another input then stays behind the neutral
    message, which fails closed.
    """

    @cached_property
    def summary(self):
        return pn.ui.Typography(
            self._message.rx.pipe(
                lambda m: RESTRICTED_TEXT if m.restricted else _sentence(m.sources)
            ),
            variant="body2",
            align="center",
            margin=(0, 16),
            max_width=560,
            sx={"color": "text.secondary", "textAlign": "center"},
        )

    @cached_property
    def details(self):
        return pn.ui.Typography(
            self._message.rx.pipe(lambda m: escape_markdown(m.details)),
            css_classes=["flowdash-failure-details"],
            variant="caption",
            align="center",
            margin=(4, 16, 0, 16),
            max_width=560,
            visible=False,
            sx={
                "color": "text.secondary",
                "fontFamily": "monospace",
                "overflowWrap": "anywhere",
                "textAlign": "left",
                "whiteSpace": "pre-line",
            },
        )

    @cached_property
    def details_toggle(self):
        toggle = pn.ui.Button(
            label="Details",
            icon="expand_more",
            size="small",
            variant="text",
            margin=(0, 4),
            visible=self._restricted.rx.not_(),
        )
        toggle.on_click(self._toggle_details)
        return toggle

    def __init__(
        self,
        view: Viewable,
        failures: InputFailures,
        describe: Callable[[dict[str, InputFailure]], FailureMessage | str],
        **params,
    ):
        self._message = failures.param.failed.rx.pipe(_describe, describe)
        restricted = self._message.rx.pipe(lambda m: m.restricted)
        self._restricted = restricted
        restricted.rx.watch(self._hide_details)
        self.actions = pn.Row(margin=0, align="center", visible=restricted.rx.not_())
        overlay = pn.Column(
            css_classes=restricted.rx.pipe(
                lambda r: (
                    ["flowdash-failure", "flowdash-restricted"] if r else ["flowdash-failure"]
                )
            ),
            margin=0,
            sizing_mode="stretch_both",
            # Opaque when restricted: what shows through may be what the viewer may not see.
            styles=restricted.rx.pipe(
                lambda r: {**_SCRIM_STYLES, **_OPAQUE} if r else _SCRIM_STYLES
            ),
            visible=False,
        )
        super().__init__(
            view,
            overlay,
            margin=0,
            styles={"position": "relative"},
            **{**params, **_wrapper_sizing(view, **params)},
        )

        def show(failed):
            if failed and not overlay.objects:
                overlay.param.update(objects=self._content(), visible=True)
            else:
                overlay.visible = bool(failed)

        failures.param.failed.rx.watch(show)
        if failures.failed:
            show(failures.failed)

    def _content(self):
        restricted = self._restricted
        return [
            pn.ui.VSpacer(),
            pn.ui.Typography(
                restricted.rx.pipe(
                    lambda r: (
                        '<span class="material-icons" aria-hidden="true">'
                        f"{'lock' if r else 'error_outline'}</span>"
                    )
                ),
                align="center",
                margin=(0, 0, 8, 0),
                sx=restricted.rx.pipe(
                    lambda r: {**_ICON_SX, "color": "text.secondary" if r else "error.main"}
                ),
            ),
            pn.ui.Typography(
                restricted.rx.pipe(
                    lambda r: RESTRICTED_TITLE if r else "This tile could not update"
                ),
                variant="subtitle1",
                align="center",
                margin=(0, 16, 4, 16),
                sx={"fontWeight": 500, "textAlign": "center"},
            ),
            self.summary,
            pn.Row(self.actions, self.details_toggle, align="center", margin=(8, 0, 0, 0)),
            self.details,
            pn.ui.VSpacer(),
        ]

    def _hide_details(self, restricted: bool):
        if restricted and self.details.visible:
            self._toggle_details()

    def _toggle_details(self, _event=None):
        shown = not self.details.visible
        self.details.visible = shown
        self.details_toggle.param.update(
            label="Hide details" if shown else "Details",
            icon="expand_less" if shown else "expand_more",
        )


def _describe(
    failed: dict[str, InputFailure],
    describe: Callable[[dict[str, InputFailure]], FailureMessage | str],
) -> FailureMessage:
    if not failed:
        return FailureMessage()
    if restricted_failures(failed):
        return _RESTRICTED
    return _as_message(describe(failed))


def _as_message(described: FailureMessage | str) -> FailureMessage:
    if isinstance(described, FailureMessage):
        return described
    return FailureMessage(details=described)


def with_failure_overlay(
    view: Viewable,
    failures: InputFailures,
    describe: Callable[[dict[str, InputFailure]], FailureMessage | str],
) -> FailureOverlay:
    """Wrap *view* so that it is covered by a message while any of its inputs is failed.

    The wrapper takes over the view's sizing so that it lays out the same way in
    a tile or on the canvas. The message says in plain language that the tile
    could not update and which upstream components stopped it; the technical
    explanation from *describe* sits behind a Details disclosure.
    """
    return FailureOverlay(view, failures, describe)
