"""The Audit section of the admin view: every approval, tool call, model call and data access.

It lists the project's audit log (see :mod:`panel_flowdash.audit`), newest
first, filtered by person, asset, kind, tool and time, and exports what the
filters keep as CSV. Like the rest of Admin it is for admins only, and it
checks again before it reads the log, so someone no longer an admin sees
nothing.
"""

from __future__ import annotations

import datetime as dt
import io
import typing as t

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import caption, toolbar
from panel_flowdash.audit import KINDS, MEMORY_SIZE, to_csv
from panel_flowdash.feedback import RATINGS
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.text import escape_markdown

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

ALL = ""

#: The time ranges offered, in hours (0 for any time).
SINCE = {"Any time": 0, "Last 24 hours": 24, "Last 7 days": 24 * 7, "Last 30 days": 24 * 30}

#: How many entries the table shows; the export has every entry the filters keep.
SHOWN = 200


def _parse(time: t.Any) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(time))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def _when(time: t.Any) -> str:
    parsed = _parse(time)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S") if parsed else str(time or "")


def describe(entry: t.Mapping[str, t.Any]) -> str:
    """Say in a few words what an entry records, e.g. "approved by ada" or "warehouse · orders"."""
    kind = entry.get("kind")
    if kind == "approval":
        text = f"{entry.get('decision') or 'decided'}"
        if entry.get("edited"):
            text += " with edits"
        if entry.get("decided_by"):
            text += f" by {entry['decided_by']}"
        if entry.get("reason"):
            text += f": “{entry['reason']}”"
        return text
    if kind == "tool_call":
        return str(entry.get("status") or "")
    if kind == "model_call":
        parts = [entry.get("model") or "model"]
        if entry.get("input_tokens") is not None:
            parts.append(f"{entry['input_tokens']:,} in · {entry.get('output_tokens') or 0:,} out")
        if entry.get("status") == "failed":
            parts.append("failed")
        return " · ".join(str(p) for p in parts)
    if kind == "data_access":
        return " · ".join(str(p) for p in (entry.get("source"), entry.get("table")) if p)
    if kind == "feedback":
        text = str(entry.get("action") or "rated")
        if entry.get("rating"):
            text += f" {RATINGS.get(entry['rating'], entry['rating']).lower()}"
        if entry.get("count") is not None:
            text += f" {entry['count']} item{'' if entry['count'] == 1 else 's'}"
        if entry.get("note"):
            text += f": “{entry['note']}”"
        return text
    if kind == "schedule":
        return " · ".join(
            str(p) for p in (entry.get("action") or "changed", entry.get("when")) if p
        )
    if kind == "delivery":
        count = entry.get("recipients") or 0
        text = f"{entry.get('status') or 'sent'} via {entry.get('channel') or 'a channel'}"
        text += f" to {count} recipient{'' if count == 1 else 's'}"
        if entry.get("skipped"):
            text += f", {entry['skipped']} skipped"
        if entry.get("action") == "manual":
            text += " · sent now"
        if entry.get("error"):
            text += f": {entry['error']}"
        return text
    if kind == "access":
        return " · ".join(str(p) for p in (entry.get("target"), entry.get("details")) if p)
    if kind == "source":
        text = f"{entry.get('action') or 'changed'} {entry.get('source') or ''}".strip()
        if entry.get("status") == "failed":
            text += " · failed"
        return text
    return ""


def _tool(entry: t.Mapping[str, t.Any]) -> str:
    """Return the tool an entry is about, or what was done for a sign-in or user management entry."""
    if entry.get("kind") == "access":
        return str(entry.get("action") or "")
    return str(entry.get("tool") or "")


AUDIT_COLUMNS = [
    {"key": "time", "label": "Time", "width": "1.3fr", "kind": "date"},
    {"key": "person", "label": "Person", "width": "1fr"},
    {"key": "asset", "label": "Asset", "width": "1.4fr"},
    {"key": "kind", "label": "Kind", "width": "0.9fr", "kind": "chip"},
    {"key": "tool", "label": "Tool", "width": "1.3fr"},
    {"key": "details", "label": "Details", "width": "2fr"},
]


class AuditAdmin(Viewer):
    """The admin view's Audit section: the audit log as a filterable table, with CSV export."""

    person = param.String(default=ALL, doc="Only entries by this person; empty for everyone.")

    asset = param.String(default=ALL, doc="Only entries on this asset id; empty for all.")

    kind = param.String(default=ALL, doc="Only entries of this kind; empty for every kind.")

    tool = param.String(default=ALL, doc="Only entries of this tool; empty for every tool.")

    since = param.Integer(
        default=0, doc="Only entries of the last this many hours; 0 for any time."
    )

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._entries: list[dict[str, t.Any]] = []
        self._selects = {
            name: pn.ui.Select(
                label=label,
                options={"All": ALL},
                value=ALL,
                width=170,
                margin=0,
                css_classes=[f"flowdash-audit-{name}"],
            )
            for name, label in (
                ("person", "Person"),
                ("asset", "Asset"),
                ("kind", "Kind"),
                ("tool", "Tool"),
            )
        }
        for name, widget in self._selects.items():
            widget.link(self, value=name, bidirectional=True)
        self._since = pn.ui.Select(
            label="Time",
            options=SINCE,
            value=0,
            width=150,
            margin=0,
            css_classes=["flowdash-audit-since"],
        )
        self._since.link(self, value="since", bidirectional=True)
        self._refresh = pn.ui.Button(
            label="Refresh",
            icon="refresh",
            variant="text",
            margin=0,
            on_click=lambda _e: self.refresh(),
        )
        self._download = pn.ui.FileDownload(
            callback=self._csv_file,
            filename="audit.csv",
            label="Export CSV",
            icon="download",
            variant="outlined",
            margin=0,
            css_classes=["flowdash-audit-export"],
        )
        self._count = caption("", styles={"white-space": "nowrap"})
        self._alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        filters = toolbar(
            *self._selects.values(),
            self._since,
            pn.ui.HSpacer(),
            self._refresh,
            self._download,
            margin=(0, 0, 16, 0),
            styles={"gap": "8px"},
        )
        self._table = DataTable(
            columns=AUDIT_COLUMNS,
            empty="Nothing in the audit log matches.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-audit"],
        )
        where = self._where()
        self._layout = pn.ui.Column(
            self._alert,
            filters,
            self._table,
            pn.ui.Row(self._count, margin=(8, 0, 0, 0)),
            caption(where, margin=(4, 0, 0, 0)),
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-audit-section"],
        )
        self.param.watch(
            lambda *_events: self._show(), ["person", "asset", "kind", "tool", "since"]
        )
        self.refresh()

    def _allowed(self) -> bool:
        app = self._app
        return app is not None and app._still_admin()

    def _where(self) -> str:
        if self._app is None:
            return ""
        trail = self._app._audit_trail()
        if trail.path is not None:
            return f"Kept in {trail.path}."
        database = getattr(trail, "database", None)
        if database is not None:
            return f"Kept in the database {database}."
        if trail.sink is not None:
            return "Sent to the app's audit sink; this lists the entries since the server started."
        return "Kept in memory until the server stops: the app has no project directory."

    def refresh(self):
        """Read the log again and show it."""
        if not self._allowed():
            self._entries = []
            self._alert.param.update(object="Only admins can read the audit log.", visible=True)
        else:
            self._alert.visible = False
            # The latest entries are enough to browse; Export CSV reads the whole log.
            self._entries = self._app._audit_trail().entries(limit=MEMORY_SIZE)
        self._update_options()
        self._show()

    def _update_options(self):
        values: dict[str, dict[str, str]] = {name: {} for name in self._selects}
        for entry in self._entries:
            # `filtered` matches a person as actor or target, so both can be picked.
            for key in ("person", "target"):
                if entry.get(key):
                    values["person"][str(entry[key])] = str(entry[key])
            if entry.get("asset"):
                values["asset"][str(entry.get("asset_title") or entry["asset"])] = str(
                    entry["asset"]
                )
            if entry.get("kind"):
                values["kind"][KINDS.get(entry["kind"], entry["kind"])] = str(entry["kind"])
            if _tool(entry):
                values["tool"][_tool(entry)] = _tool(entry)
        for name, widget in self._selects.items():
            options = {
                "All": ALL,
                **dict(sorted(values[name].items(), key=lambda i: i[0].lower())),
            }
            current = getattr(self, name)
            if current not in options.values():
                options[current] = current
            widget.options = options

    def filtered(self, entries: list[dict[str, t.Any]] | None = None) -> list[dict[str, t.Any]]:
        """Return the entries the filters keep, newest first, of *entries* or those shown."""
        since = dt.datetime.now(dt.UTC) - dt.timedelta(hours=self.since) if self.since else None
        kept = []
        for entry in reversed(self._entries if entries is None else entries):
            # A sign-in or user management entry is about its target as much as its actor.
            if self.person and self.person not in (entry.get("person"), entry.get("target")):
                continue
            if self.asset and entry.get("asset") != self.asset:
                continue
            if self.kind and entry.get("kind") != self.kind:
                continue
            if self.tool and _tool(entry) != self.tool:
                continue
            if since is not None:
                when = _parse(entry.get("time"))
                if when is None or when < since:
                    continue
            kept.append(entry)
        return kept

    def _show(self):
        entries = self.filtered()
        rows = []
        for i, entry in enumerate(entries[:SHOWN]):
            asset = entry.get("asset_title") or entry.get("asset") or ""
            kind = entry.get("kind")
            rows.append(
                {
                    "id": f"{kind}-{i}",
                    "time": {"value": entry.get("time"), "text": _when(entry.get("time"))},
                    "person": entry.get("person") or "",
                    "asset": {
                        "text": asset,
                        "secondary": entry.get("asset_kind") if asset else None,
                    },
                    "kind": {"label": KINDS.get(kind, str(kind))},
                    "tool": {"text": _tool(entry), "code": kind != "access"},
                    "details": {"text": describe(entry), "title": describe(entry)},
                }
            )
        self._table.object = rows
        total = len(entries)
        shown = f"{total:,} entr{'y' if total == 1 else 'ies'}"
        if len(self._entries) >= MEMORY_SIZE:
            shown += f" among the latest {MEMORY_SIZE:,} in the log"
        if total > SHOWN:
            shown = f"Showing the latest {SHOWN} of {shown}"
        if total > SHOWN or len(self._entries) >= MEMORY_SIZE:
            shown += "; Export CSV has them all."
        self._count.object = escape_markdown(shown)

    def _csv_file(self) -> io.StringIO:
        if not self._allowed():
            return io.StringIO("")
        return io.StringIO(to_csv(self.filtered(self._app._audit_trail().entries())))

    def __panel__(self):
        """Render the section."""
        return self._layout


def audit_admin(project: Project, editable: bool) -> AuditAdmin:
    """Build the Audit section of the admin view."""
    return AuditAdmin(project, editable)


def _no_section(section):
    raise ProjectError([Problem("`audit` is not a project file section.")])


# Listed in the admin view, but not a section of the project file: it is not registered.
AUDIT = ProjectSection(
    "audit",
    _no_section,
    title="Audit",
    icon="policy",
    description=(
        "Every approval decision, tool call, model call and data access, with who, "
        "on which asset and when. Arguments are kept with their credentials masked, never results or rows."
    ),
    settings_view=audit_admin,
    group="Content",
)
