"""The rating buttons of a chat's answer card: helpful, not helpful, and "This was wrong" with a note.

The buttons sit in the card's footer. Helpful and Not helpful rate the
answer at once; "This was wrong" asks for an optional note first. Pressing
the chosen rating again takes it back. What is stored and where is up to
the *on_rate* callable the feed hands in (see :mod:`panel_flowdash.feedback`).
"""

from __future__ import annotations

import typing as t

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.feedback import MAX_NOTE, RATINGS

# The icons of each rating, unrated and rated.
_ICONS = {
    "up": ("thumb_up_off_alt", "thumb_up"),
    "down": ("thumb_down_off_alt", "thumb_down"),
    "wrong": ("outlined_flag", "flag"),
}

_DESCRIPTIONS = {**RATINGS, "wrong": "This was wrong"}

_SHARED = "Admins see the question, this answer and your note, to improve the answers."

_BUTTON_SX = {
    "minWidth": "30px",
    "px": 0.5,
    "color": "text.secondary",
    "& .MuiButton-startIcon": {"m": 0},
}

_CHOSEN_COLOR = {"up": "primary.main", "down": "primary.main", "wrong": "error.main"}


class AnswerFeedback(Viewer):
    """The rating buttons of one answer, and the dialog asking what was wrong.

    *on_rate* is called with the rating (one of
    :data:`~panel_flowdash.feedback.RATINGS`, or None to take it back) and
    the note; it raises to refuse. *rating* and *note* are the answer's
    stored feedback.
    """

    rating = param.Selector(
        default=None, objects=[None, *RATINGS], doc="The answer's rating, or None."
    )

    note = param.String(default="", doc="The note that came with the rating.")

    def __init__(
        self,
        on_rate: t.Callable[[str | None, str], t.Any],
        *,
        rating: str | None = None,
        note: str = "",
        **params,
    ):
        super().__init__(rating=rating, note=note, **params)
        self._on_rate = on_rate
        self.buttons = {
            key: pmui.Button(
                label="",
                icon=_ICONS[key][0],
                variant="text",
                size="small",
                margin=0,
                description=_DESCRIPTIONS[key],
                css_classes=[f"answer-feedback-{key}"],
            )
            for key in RATINGS
        }
        for key, button in self.buttons.items():
            button.on_click(lambda _event, key=key: self._pressed(key))
        self.note_input = pmui.TextAreaInput(
            label="What was wrong? (optional)",
            placeholder="e.g. the total counts cancelled orders",
            rows=3,
            max_length=MAX_NOTE,
            sizing_mode="stretch_width",
            margin=(8, 0, 0, 0),
            css_classes=["answer-feedback-note"],
        )
        self.send = pmui.Button(
            label="Send", variant="contained", css_classes=["answer-feedback-send"]
        )
        self.cancel = pmui.Button(
            label="Cancel", variant="text", css_classes=["answer-feedback-cancel"]
        )
        self.send.on_click(lambda _event: self._send())
        self.cancel.on_click(lambda _event: self._close())
        self.dialog = pmui.Dialog(
            objects=[
                pmui.Typography(
                    _SHARED,
                    variant="body2",
                    sx={"color": "text.secondary"},
                    margin=0,
                ),
                self.note_input,
            ],
            actions=[self.cancel, self.send],
            title="This answer was wrong",
            open=False,
            css_classes=["answer-feedback-dialog"],
        )
        self._layout = pn.Row(
            *self.buttons.values(),
            self.dialog,
            margin=0,
            styles={"gap": "0px"},
            css_classes=["answer-feedback"],
        )
        self._show()

    def __panel__(self):
        """Render the buttons."""
        return self._layout

    @param.depends("rating", watch=True)
    def _show(self):
        for key, button in self.buttons.items():
            chosen = self.rating == key
            button.param.update(
                icon=_ICONS[key][1 if chosen else 0],
                sx={**_BUTTON_SX, "color": _CHOSEN_COLOR[key] if chosen else "text.secondary"},
                description=(
                    f"{_DESCRIPTIONS[key]} (press again to take it back). {_SHARED}"
                    if chosen
                    else f"{_DESCRIPTIONS[key]}. {_SHARED}"
                ),
            )

    def _pressed(self, key: str):
        if self.rating == key:
            self.rate(None)
        elif key == "wrong":
            self.note_input.value = ""
            self.dialog.open = True
        else:
            self.rate(key)

    def _send(self):
        self._close()
        typed = self.note_input.value_input
        self.rate("wrong", (typed if typed is not None else self.note_input.value) or "")

    def _close(self):
        self.dialog.open = False

    def rate(self, rating: str | None, note: str = ""):
        """Rate the answer *rating* with *note*, or take its rating back with None."""
        try:
            self._on_rate(rating, note)
        except Exception as error:
            if pn.state.notifications is not None:
                pn.state.notifications.error(f"Could not store your feedback: {error}")
            return
        self.param.update(rating=rating, note=note if rating else "")


__all__ = ["AnswerFeedback"]
