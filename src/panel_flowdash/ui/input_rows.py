"""A node's input rows and the dashboard's issues in the inspector, each drawn as one component.

The rows and issues travel as lists of dicts and render in the browser.
Python hears what the person does to them: inspect a connection, jump to
its source, disconnect it, clear a value set here or open an issue. The
fields that edit an input's value stay Panel widgets, placed in their rows
as children, so typing into one keeps its text while the rows change.
"""

from __future__ import annotations

import typing as t
from collections.abc import Callable

import param
from panel.custom import Children

from .column_label import COLUMN_ICON_CSS
from .compiled import DIST_PATH, CompiledComponent

#: Styles the one-line value summaries of :func:`panel_flowdash.ui.inspector.summarize_input_html`.
INPUT_DATA_CSS = (
    """
.fd-inp-data {
  display: flex;
  align-items: center;
  gap: var(--fd-space-2, 4px);
  font-size: var(--fd-text-sm, 0.75rem);
  line-height: 16px;
  color: var(--mui-palette-text-secondary, #666);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.fd-inp-data .fd-mi {
  flex: none;
  font-family: "Material Icons";
  font-size: 0.875rem;
  line-height: 1;
  color: var(--mui-palette-text-disabled, #888);
  font-feature-settings: "liga";
}
.fd-inp-data .fd-inp-text {
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.fd-inp-data code {
  font-family: "Roboto Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: var(--fd-text-xs, 0.6875rem);
  color: var(--mui-palette-text-primary, inherit);
}
.fd-inp-chips {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  overflow: hidden;
  min-width: 0;
}
.fd-inp-chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 var(--fd-space-3, 8px);
  border-radius: var(--fd-radius-full, 999px);
  background: var(--mui-palette-action-selected, rgba(128, 128, 128, 0.14));
  color: var(--mui-palette-text-primary, inherit);
  font-size: var(--fd-text-xs, 0.6875rem);
  line-height: 18px;
  font-weight: 500;
  white-space: nowrap;
  max-width: 96px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.fd-inp-err { color: var(--mui-palette-error-main, #d32f2f); }
.fd-inp-data .fd-column-icon { margin-right: 2px; }
"""
    + COLUMN_ICON_CSS
)


def _offers(row: dict) -> frozenset[str]:
    """Return the actions the row of one input offers, by the state of that input."""
    if row["wired"]:
        offers = {"edge", "source"}
        if row.get("ignored") is not None:
            offers.add("disconnect")
        return frozenset(offers)
    return frozenset({"clear"}) if row.get("set") else frozenset()


class InputRows(CompiledComponent):
    """The Inputs heading and one row per input of a node, drawn as one component.

    Each row is a dict with ``name``, ``label`` and ``wired``. A connected
    input's row has ``origin`` (where its value comes from), ``summary`` (the
    escaped HTML of its value's summary) and ``ignored``, the value set on it
    that the connection overrides, or None. Any other row has ``optional``,
    ``caption`` and ``editor``, the index in ``editors`` of the field that
    edits its value, or None when it takes no value; ``set`` says whether a
    value is set here, which shows the button that removes it.

    Python hears the actions through :meth:`on_action` as ``(action, name)``:
    ``edge`` inspects a row's connection, ``source`` selects the component it
    comes from, ``disconnect`` removes it so the value set here applies, and
    ``clear`` removes the value set here. Set the rows with :meth:`show`,
    which also keeps on the server what each row offers: ``rows`` syncs
    with the browser, so an action is checked against that copy instead.
    """

    rows = param.List(default=[], doc="The rows, one dict per input in the node's order.")

    editors = Children(doc="The fields that edit the inputs' values, which rows place by index.")

    connected = param.String(default="", doc="How many of the inputs are connected.")

    top = param.Integer(default=16, doc="The room above the heading in px.")

    _bundle = DIST_PATH / "InputRows.bundle.js"

    _esm = "input_rows.jsx"

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        params.setdefault("css_classes", ["fd-input-rows"])
        params["stylesheets"] = [INPUT_DATA_CSS, *params.get("stylesheets", [])]
        super().__init__(**params)
        self._action_callbacks: list[Callable[[str, str], t.Any]] = []
        self._shown: list[dict] = list(self.rows)
        self._offered = {r["name"]: _offers(r) for r in self._shown}

    def show(self, rows: list[dict], **params):
        """Show *rows*, updating any other *params* at the same time."""
        self._shown = list(rows)
        self._offered = {r["name"]: _offers(r) for r in self._shown}
        self.param.update(rows=rows, **params)

    def update_row(self, name: str, **changes):
        """Show the row of input *name* with *changes*, from the rows last shown."""
        self.show([{**row, **changes} if row["name"] == name else row for row in self._shown])

    def on_action(self, callback: Callable[[str, str], t.Any]):
        """Call ``callback(action, name)`` when the person acts on the row of input *name*."""
        self._action_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict):
            return
        action, name = msg.get("type"), msg.get("name")
        if not isinstance(name, str) or action not in self._offered.get(name, ()):
            return
        for callback in list(self._action_callbacks):
            callback(action, name)


class IssueList(CompiledComponent):
    """The Issues heading and the dashboard's issues, drawn as one component.

    Each issue is a dict with ``label``, ``severity`` (error, warning or
    info) and ``target``, whether it names a component or a connection to
    select. ``more`` counts the issues left out. The issues are given when
    the list is made.
    """

    issues = param.List(default=[], doc="The issues shown, one dict each.")

    more = param.Integer(default=0, doc="How many issues are left out.")

    _bundle = DIST_PATH / "IssueList.bundle.js"

    _esm = "issue_list.jsx"

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_width")
        params.setdefault("margin", 0)
        params.setdefault("css_classes", ["fd-issue-list"])
        super().__init__(**params)
        self._select_callbacks: list[Callable[[int], t.Any]] = []
        # ``issues`` syncs with the browser; which can be opened is kept here.
        self._targets = [bool(issue.get("target")) for issue in self.issues]

    def on_select(self, callback: Callable[[int], t.Any]):
        """Call ``callback(index)`` when the person opens the issue at *index*."""
        self._select_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict) or msg.get("type") != "issue":
            return
        index = msg.get("index")
        if not isinstance(index, int) or not 0 <= index < len(self._targets):
            return
        if not self._targets[index]:
            return
        for callback in list(self._select_callbacks):
            callback(index)
