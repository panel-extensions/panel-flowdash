"""A run's "What I did" block and its notices, as one component fed with data.

The steps, the model calls and the notices travel as lists of dicts. Opening
and closing the block, showing the model calls or a notice's details and
copying SQL or an error happen in the browser, and the elapsed time of a
running step counts up there too. Python hears only about actions: the SQL
on the card, the trace and a notice's buttons.
"""

from __future__ import annotations

import pathlib
import typing as t
from collections.abc import Callable

import param
from panel_material_ui.base import MaterialUIComponent

_HERE = pathlib.Path(__file__).parent


class StepList(MaterialUIComponent):
    """The steps of one run: a sentence that opens to a row per step, then its notices.

    Each step is a dict with an ``id``, a ``status`` (``running``,
    ``pending``, ``success``, ``failed``, ``denied`` or ``stopped``), a
    ``title`` and optionally a ``detail``, an ``error``, an ``approval``
    line, ``sql`` shown while it runs, ``sql_link`` for a "SQL on the card"
    button, and its time: ``seconds`` once it ended or ``started`` (epoch
    seconds on the server's clock) while it runs.

    A notice is a dict with a ``severity`` (``info``, ``warning`` or
    ``error``), a ``title``, a ``text``, ``details`` and ``actions``, each
    ``{"label", "icon", "variant", "menu", "details"}``: *menu* lists the
    labels of a menu the button opens, and *details* makes the button show
    and hide the details in the browser.
    """

    summary = param.String(default="", doc="The sentence the block reads, without the time.")

    note = param.String(default="", doc="What failed, shown beside the sentence.")

    status = param.Selector(default="success", objects=["running", "success", "failed", "stopped"])

    open = param.Boolean(default=False, doc="Whether the block is open.")

    started = param.Number(
        default=None, allow_None=True, doc="When the run started, while it runs."
    )

    seconds = param.Number(default=None, allow_None=True, doc="How long the run took, once done.")

    clock = param.Number(default=0, doc="The server's time when the data was sent.")

    steps = param.List(default=[], doc="The steps, one dict each.")

    model_label = param.String(default="", doc="The models and the number of model calls.")

    model_calls = param.List(default=[], doc="A line per model call.")

    trace = param.Boolean(default=False, doc="Whether to offer Open the trace.")

    notices = param.List(default=[], doc="The notices under the block, one dict each.")

    placeholder = param.Boolean(default=False, doc="Whether to show where the answer will land.")

    show_steps = param.Boolean(default=True, doc="Whether to show the block, or only the notices.")

    _bundle = _HERE / "StepList.bundle.js"

    _esm = "step_list.jsx"

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._toggle_callbacks: list[Callable[[bool], t.Any]] = []
        self._action_callbacks: list[Callable[[str, dict], t.Any]] = []

    def on_toggle(self, callback: Callable[[bool], t.Any]):
        """Call ``callback(open)`` when the person opens or closes the block."""
        self._toggle_callbacks.append(callback)

    def on_action(self, callback: Callable[[str, dict], t.Any]):
        """Call ``callback(kind, msg)`` for ``sql`` (with ``step``), ``trace`` and ``notice``.

        A ``notice`` message carries the ``notice`` and ``action`` indices
        and, for a menu, the ``item`` index.
        """
        self._action_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "toggle":
            for callback in list(self._toggle_callbacks):
                callback(bool(msg.get("open")))
        elif kind in ("sql", "trace", "notice"):
            for callback in list(self._action_callbacks):
                callback(kind, msg)


__all__ = ["StepList"]
