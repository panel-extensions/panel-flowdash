"""The Schedules section of the admin view: scheduled reports and KPI alerts, and what was sent.

It lists every schedule (see :mod:`panel_flowdash.schedules`) with when it
runs, its channel and subscribers, its next run and how the last one went;
an admin adds and edits them in a dialog, pauses them with a switch, sends
one now and deletes it. Below, the delivery history says who got what, who
was left out and why. The email settings dialog writes the project file's
``delivery.smtp``, the password encrypted. Each change is a ``"schedule"``
entry in the audit log and each send a ``"delivery"`` entry. Like the rest
of Admin it is for admins only, and it checks again before it changes
anything.
"""

from __future__ import annotations

import logging
import types
import typing as t
import zoneinfo
from functools import partial

import panel as pn
from panel.viewable import Viewer

from panel_flowdash.admin.access import has_sign_in
from panel_flowdash.admin.ai import _redacted_log
from panel_flowdash.admin.audit import _when
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import (
    EDGE_BUTTON_SX,
    EDGE_INSET,
    caption,
    clear_text,
    heading,
    toolbar,
)
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, may_view
from panel_flowdash.delivery import (
    DELIVERY_SECTION,
    EMAIL,
    SECURITY,
    DeliverySettings,
    SMTPSettings,
    channel_label,
    delivery_settings,
    plaintext_login_refusal,
)
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.schedules import (
    ATTACHMENTS,
    FREQUENCIES,
    OPERATORS,
    WEEKDAYS,
    Schedule,
    ScheduleError,
    identity_of,
    run_schedule,
)
from panel_flowdash.secret_store import (
    SecretError,
    encrypt_secret,
    encryption_available,
    is_secret,
    storage_blocked,
)
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

NOT_ADMIN = "You are no longer an admin of this project, so this was not done."

#: How many deliveries the history table shows.
HISTORY_SHOWN = 100

_STATUS = {
    "sent": ("Sent", "success"),
    "partial": ("Partly sent", "warning"),
    "skipped": ("Nobody to send to", "warning"),
    "failed": ("Failed", "error"),
    "checked": ("Checked", "outlined"),
    "missed": ("Missed", "warning"),
}

_REASONS = {"schedule": "On schedule", "manual": "Sent now", "alert": "Alert"}

_ATTACH_LABELS = {"html": "HTML", "pdf": "PDF", "docx": "Word", "md": "Markdown"}

SCHEDULE_COLUMNS = [
    {"key": "report", "label": "Report", "width": "1.8fr"},
    {"key": "when", "label": "When", "width": "1.6fr"},
    {"key": "to", "label": "Sent to", "width": "1.6fr"},
    {"key": "next", "label": "Next run", "width": "1fr", "kind": "date"},
    {"key": "last", "label": "Last run", "width": "1fr", "kind": "chip"},
    {"key": "enabled", "label": "On", "width": "64px", "kind": "switch", "align": "center"},
    {"key": "send", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "edit", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "delete", "label": "", "width": "40px", "kind": "button", "sortable": False},
]

HISTORY_COLUMNS = [
    {"key": "time", "label": "When", "width": "1fr", "kind": "date"},
    {"key": "report", "label": "Report", "width": "1.6fr"},
    {"key": "reason", "label": "Why", "width": "0.9fr"},
    {"key": "status", "label": "Status", "width": "1fr", "kind": "chip"},
    {"key": "sent", "label": "Sent to", "width": "1.6fr"},
    {"key": "skipped", "label": "Left out", "width": "1.8fr"},
]


def _names(text: str) -> list[str]:
    parts = (p.strip() for line in (text or "").splitlines() for p in line.split(","))
    return [p for p in parts if p]


def _people(values: list[str], addresses: dict[str, str] | None = None) -> str:
    if not values:
        return ""
    addresses = addresses or {}
    values = [f"{v} <{addresses[v]}>" if v in addresses else v for v in values]
    shown = ", ".join(values[:3])
    return f"{shown} and {len(values) - 3} more" if len(values) > 3 else shown


def _skipped(entry: dict[str, t.Any]) -> str:
    seen = entry.get("last_seen")
    when = f" (last seen {seen[:10]})" if seen else ""
    return f"{entry.get('user')}: {entry.get('why')}{when}"


class ScheduleDialog(Viewer):
    """The dialog adding or editing one schedule."""

    def __init__(self, owner: SchedulesAdmin):
        super().__init__()
        self.owner = owner
        self.editing: Schedule | None = None
        self._report = pn.ui.Select(
            label="Report",
            options={},
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-schedule-report"],
        )
        self._kind = pn.ui.RadioButtonGroup(
            options={"Send the report": "report", "Alert on a value": "alert"},
            value="report",
            margin=0,
            sizing_mode="stretch_width",
            sx={"& .MuiToggleButton-root": {"flex": 1, "whiteSpace": "nowrap"}},
            css_classes=["flowdash-schedule-kind"],
        )
        self._frequency = pn.ui.Select(
            label="How often",
            options={label: key for key, label in FREQUENCIES.items()},
            value="weekly",
            width=170,
            margin=0,
            css_classes=["flowdash-schedule-frequency"],
        )
        self._weekday = pn.ui.Select(
            label="On",
            options={d: i for i, d in enumerate(WEEKDAYS)},
            value=0,
            width=150,
            margin=0,
        )
        self._day = pn.ui.IntInput(
            label="Day of the month", value=1, start=1, end=31, width=150, margin=0
        )
        self._time = pn.ui.TextInput(
            label="At",
            value="08:00",
            placeholder="HH:MM",
            width=110,
            margin=0,
            css_classes=["flowdash-schedule-time"],
        )
        self._timezone = pn.ui.AutocompleteInput(
            label="Timezone",
            options=sorted(zoneinfo.available_timezones()),
            value="UTC",
            restrict=True,
            width=220,
            margin=0,
        )
        self._channel = pn.ui.Select(
            label="Send by",
            options={},
            width=200,
            margin=0,
            css_classes=["flowdash-schedule-channel"],
        )
        self._attach = pn.ui.Select(
            label="Attach",
            options={"Nothing": "", **{_ATTACH_LABELS[a]: a for a in ATTACHMENTS}},
            value="",
            width=150,
            margin=0,
        )
        self._subscribers = pn.ui.TextAreaInput(
            label="Send to",
            placeholder="alice@example.com, Bob <bob@example.com>, group:sales",
            rows=2,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-schedule-subscribers"],
        )
        self._node = pn.ui.TextInput(label="Node", placeholder="kpi", width=150, margin=0)
        self._output = pn.ui.TextInput(label="Output", placeholder="value", width=150, margin=0)
        self._op = pn.ui.Select(
            label="When it is",
            options={label: op for op, label in OPERATORS.items()},
            value=">",
            width=150,
            margin=0,
        )
        self._threshold = pn.ui.FloatInput(label="Threshold", value=0.0, width=130, margin=0)
        self._alert_row = pn.Row(
            self._node,
            self._output,
            self._op,
            self._threshold,
            margin=0,
            styles={"gap": "8px", "flex-wrap": "wrap"},
            visible=False,
            css_classes=["flowdash-schedule-alert"],
        )
        self._message = pn.ui.Alert(
            object="",
            severity="error",
            visible=False,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-schedule-message"],
        )
        cancel = cancel_button()
        cancel.on_click(lambda _event: self.close())
        self._save = primary_button("Save schedule", css_classes=["flowdash-schedule-save"])
        self._save.on_click(lambda _event: self.save())
        self._kind.param.watch(lambda *_e: self._sync(), "value")
        self._frequency.param.watch(lambda *_e: self._sync(), "value")
        self._dialog = make_dialog(
            pn.Column(
                self._report,
                self._kind,
                pn.Row(
                    self._frequency,
                    self._weekday,
                    self._day,
                    self._time,
                    self._timezone,
                    margin=0,
                    styles={"gap": "8px", "flex-wrap": "wrap"},
                ),
                self._alert_row,
                pn.Row(self._channel, self._attach, margin=0, styles={"gap": "8px"}),
                self._subscribers,
                caption(
                    "People by address, or a user name with its address as Name &lt;address&gt;; "
                    "group:name for everyone the app has seen in that group. Each gets the "
                    "report only if they may open it, rendered with their own rights.",
                ),
                self._message,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "16px"},
                css_classes=["flowdash-schedule-dialog"],
            ),
            title="New schedule",
            primary=self._save,
            cancel=cancel,
        )
        self._sync()

    def _sync(self):
        frequency = self._frequency.value
        self._weekday.visible = frequency == "weekly"
        self._day.visible = frequency == "monthly"
        self._timezone.visible = frequency != "hourly"
        self._alert_row.visible = self._kind.value == "alert"

    def open(self, schedule: Schedule | None = None):
        """Open the dialog, empty or filled in from *schedule*."""
        self.editing = schedule
        self._report.options = self.owner.report_options()
        self._channel.options = {channel_label(c): c for c in self.owner.channel_names()}
        self._message.visible = False
        if schedule is None:
            self._dialog.title = "New schedule"
            if self._report.options:
                self._report.value = next(iter(self._report.options.values()))
            self._kind.value = "report"
            self._subscribers.value = ""
            self._channel.value = (
                EMAIL
                if EMAIL in self._channel.options.values()
                else (next(iter(self._channel.options.values()), None))
            )
        else:
            self._dialog.title = "Edit schedule"
            self._report.value = schedule.asset_id
            self._kind.value = "alert" if schedule.alert else "report"
            self._frequency.value = schedule.frequency
            self._weekday.value = schedule.weekday
            self._day.value = schedule.day
            self._time.value = schedule.time
            self._timezone.value = schedule.timezone
            self._channel.value = schedule.channel
            self._attach.value = schedule.attach or ""
            self._subscribers.value = ", ".join(schedule.subscribers)
            if schedule.alert:
                self._node.value = str(schedule.alert["node"])
                self._output.value = str(schedule.alert["output"])
                self._op.value = schedule.alert["op"]
                self._threshold.value = float(schedule.alert["threshold"])
        self._sync()
        self._dialog.open = True

    def close(self):
        """Close the dialog."""
        self._dialog.open = False
        self.editing = None

    def schedule(self) -> Schedule:
        """Return the schedule the dialog describes."""
        base = self.editing
        alert = None
        if self._kind.value == "alert":
            alert = {
                "node": self._node.value.strip(),
                "output": self._output.value.strip(),
                "op": self._op.value,
                "threshold": float(self._threshold.value or 0),
            }
        fields = {
            "asset_id": self._report.value or "",
            "channel": self._channel.value or "",
            "subscribers": _names(self._subscribers.value),
            "frequency": self._frequency.value,
            "time": self._time.value.strip(),
            "weekday": int(self._weekday.value or 0),
            "day": int(self._day.value or 1),
            "timezone": self._timezone.value or "UTC",
            "attach": self._attach.value or None,
            "alert": alert,
        }
        if base is None:
            return Schedule(owner=self.owner.user or "", **fields)
        changed = Schedule.from_dict({**base.to_dict(), **fields})
        if base.alert != alert:
            changed.alert_state = None
        return changed

    def save(self) -> Schedule | None:
        """Save the schedule; shows why when it cannot be."""
        if not self._report.value:
            self._message.param.update(object="Choose a report to send.", visible=True)
            return None
        if not self._channel.value:
            self._message.param.update(
                object="No channel is set up: add the email settings first.", visible=True
            )
            return None
        try:
            saved = self.owner.save(self.schedule(), new=self.editing is None)
        except (ScheduleError, PermissionError) as error:
            self._message.param.update(object=escape_markdown(error), visible=True)
            return None
        self.close()
        return saved

    def __panel__(self):
        """Render the dialog."""
        return self._dialog


class EmailSettingsDialog(Viewer):
    """The dialog writing the project file's ``delivery.smtp``, with the password encrypted."""

    def __init__(self, owner: SchedulesAdmin):
        super().__init__()
        self.owner = owner
        self._host = pn.ui.TextInput(
            label="SMTP server",
            placeholder="smtp.example.com",
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-smtp-host"],
        )
        self._port = pn.ui.IntInput(
            label="Port",
            value=587,
            start=1,
            end=65535,
            width=110,
            margin=0,
            css_classes=["flowdash-smtp-port"],
        )
        self._security = pn.ui.Select(
            label="Security",
            options={"STARTTLS": "starttls", "TLS (SSL)": "ssl", "None": "none"},
            value="starttls",
            width=140,
            margin=0,
            css_classes=["flowdash-smtp-security"],
        )
        self._username = pn.ui.TextInput(label="User name", width=220, margin=0)
        self._password = pn.ui.PasswordInput(
            label="Password",
            placeholder="or ${ENV_VAR}",
            width=220,
            margin=0,
            css_classes=["flowdash-smtp-password"],
        )
        # Panel's debug log records each value a widget receives; never this one's.
        self._password._log = types.MethodType(_redacted_log, self._password)
        self._sender = pn.ui.TextInput(
            label="From",
            placeholder="FlowDash <reports@example.com>",
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-smtp-sender"],
        )
        self._base_url = pn.ui.TextInput(
            label="App URL for links",
            placeholder="https://flowdash.example.com",
            sizing_mode="stretch_width",
            margin=0,
        )
        self._message = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        cancel = cancel_button()
        cancel.on_click(lambda _event: self.close())
        save = primary_button("Save settings", css_classes=["flowdash-smtp-save"])
        save.on_click(lambda _event: self.save())
        self._stored: SMTPSettings | None = None
        self._dialog = make_dialog(
            pn.Column(
                pn.Row(self._host, self._port, self._security, margin=0, styles={"gap": "8px"}),
                pn.Row(self._username, self._password, margin=0, styles={"gap": "8px"}),
                self._sender,
                self._base_url,
                self._message,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "16px"},
                css_classes=["flowdash-smtp-dialog"],
            ),
            title="Email settings",
            primary=save,
            cancel=cancel,
        )
        self._dialog.param.watch(self._on_dialog_open, "open")

    def _on_dialog_open(self, event):
        # Escape or a click beside the dialog closes it without `close`.
        if not event.new:
            clear_text(self._password)

    def open(self):
        """Open the dialog with the settings as stored."""
        settings = self.owner.settings()
        smtp = settings.smtp
        self._host.value = smtp.host if smtp else ""
        self._port.value = smtp.port if smtp else 587
        self._security.value = smtp.security if smtp else "starttls"
        self._username.value = (smtp.username or "") if smtp else ""
        self._sender.value = smtp.sender if smtp else ""
        self._base_url.value = settings.base_url or ""
        self._stored = smtp
        self._password.placeholder = (
            "Stored; leave empty to keep it" if smtp and smtp.password else "or ${ENV_VAR}"
        )
        clear_text(self._password)
        self._message.visible = False
        self._dialog.open = True

    def close(self):
        """Close the dialog, forgetting a typed password."""
        clear_text(self._password)
        self._dialog.open = False

    def _password_value(self, host: str, port: int, security: str) -> t.Any:
        typed = (self._password.value or "").strip()
        stored = self._stored
        if not typed:
            if stored is None or not stored.password:
                return None
            if (host.lower(), port, security) != (
                stored.host.lower(),
                stored.port,
                stored.security,
            ):
                # The stored password is only ever sent to the server it was entered for.
                raise SecretError("The server changed: enter its password again.")
            return stored.password
        if is_secret(typed):
            return typed
        blocked = storage_blocked(self.owner.signed_in())
        if blocked or not encryption_available():
            raise SecretError(
                blocked
                or "Storing the password needs `pip install 'panel-flowdash[secrets]'`; "
                "or type ${ENV_VAR} to read it from the environment."
            )
        return encrypt_secret(typed, signed_in=self.owner.signed_in())

    def save(self) -> bool:
        """Write the settings to the project file; shows why when it cannot."""
        host = self._host.value.strip()
        port = int(self._port.value or 587)
        security = self._security.value if self._security.value in SECURITY else "starttls"
        try:
            password = self._password_value(host, port, security) if host else None
        except SecretError as error:
            self._message.param.update(object=escape_markdown(error), visible=True)
            return False
        current = self.owner.settings()
        smtp = (
            SMTPSettings(
                host=host,
                port=port,
                security=security,
                username=self._username.value.strip() or None,
                password=password,
                sender=self._sender.value.strip() or SMTPSettings.sender,
            )
            if host
            else None
        )
        refusal = plaintext_login_refusal(smtp) if smtp else None
        if refusal:
            self._message.param.update(object=escape_markdown(refusal), visible=True)
            return False
        settings = DeliverySettings(
            base_url=self._base_url.value.strip() or None, smtp=smtp, webhooks=current.webhooks
        )
        try:
            self.owner.save_settings(settings)
        except (ProjectError, PermissionError) as error:
            self._message.param.update(object=escape_markdown(error_text(error)), visible=True)
            return False
        self.close()
        return True

    def __panel__(self):
        """Render the dialog."""
        return self._dialog


class SchedulesAdmin(Viewer):
    """The admin view's Schedules section: scheduled reports and alerts, and their deliveries."""

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._schedules: list[Schedule] = []
        self._titles: dict[str, str] = {}
        self._sending: set[str] = set()
        self._alert = pn.ui.Alert(
            object="",
            severity="error",
            visible=False,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-schedules-alert"],
        )
        self._new = pn.ui.Button(
            label="New schedule",
            icon="add",
            variant="contained",
            margin=0,
            disabled=not editable,
            css_classes=["flowdash-schedules-new"],
        )
        self._new.on_click(lambda _event: self.dialog.open())
        self._email = pn.ui.Button(
            label="Email settings",
            icon="mail",
            variant="outlined",
            margin=0,
            disabled=not editable,
            css_classes=["flowdash-schedules-email"],
        )
        self._email.on_click(lambda _event: self.email_dialog.open())
        refresh = pn.ui.Button(
            label="Refresh",
            icon="refresh",
            variant="text",
            margin=(0, -EDGE_INSET, 0, 0),
            sx=EDGE_BUTTON_SX,
            on_click=lambda _event: self.refresh(),
        )
        self._channels = caption("", styles={"white-space": "nowrap"})
        self._table = DataTable(
            columns=SCHEDULE_COLUMNS,
            empty="No schedules yet. Add one to send a report on a schedule or alert on a value.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-schedules"],
        )
        self._table.on_edit(self._on_edit)
        self._table.on_action(self._on_action)
        self._history = DataTable(
            columns=HISTORY_COLUMNS,
            empty="Nothing sent yet.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-deliveries"],
        )
        self.dialog = ScheduleDialog(self)
        self.email_dialog = EmailSettingsDialog(self)
        self._layout = pn.Column(
            self._alert,
            toolbar(
                self._new,
                self._email,
                pn.layout.HSpacer(),
                self._channels,
                refresh,
                margin=(0, 0, 16, 0),
                styles={"gap": "8px"},
            ),
            self._table,
            heading("Delivery history"),
            self._history,
            caption(
                "Schedules run in this server's process and are kept beside the usage ledger. "
                "Each delivery is also in the audit log.",
                margin=(8, 0, 0, 0),
            ),
            self.dialog,
            self.email_dialog,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-schedules-section"],
        )
        self.refresh()

    @property
    def user(self) -> str | None:
        """The admin's user name, which new schedules are owned by."""
        return self._app._identity.user if self._app is not None else None

    def signed_in(self) -> bool:
        """Whether people sign in, which decides where encrypted secrets may be kept."""
        return has_sign_in(self._app._identity) if self._app is not None else False

    def _allowed(self) -> bool:
        return self._app is not None and self._app._still_admin()

    def _store(self):
        return self._app._schedule_store() if self._app is not None else None

    def settings(self) -> DeliverySettings:
        """Return the delivery settings as the project file has them now."""
        return delivery_settings(self.project)

    def save_settings(self, settings: DeliverySettings) -> None:
        """Write *settings* to the project file's ``delivery`` section, and log it."""
        if not self.editable or not self._allowed():
            raise PermissionError(NOT_ADMIN)
        self.project.set(DELIVERY_SECTION, settings)
        self._app._audit("schedule", action="changed the email settings")
        self.refresh()

    def channel_names(self) -> list[str]:
        """Return the channels a schedule can use now."""
        return list(self._app._delivery_channels()) if self._app is not None else []

    def report_options(self) -> dict[str, str]:
        """Return the dashboards and reports a schedule can send, by title."""
        store = self._app.store if self._app is not None else None
        if store is None:
            return {}
        identity, allow = self._app._identity, self._app._default_allow()
        models = [
            m
            for kind in (REPORT_KIND, DASHBOARD_KIND)
            for m in store.all_assets(kind)
            if may_view(m, identity, default_allow=allow)
        ]
        self._titles = {m.asset_id: m.title for m in models}
        options: dict[str, str] = {}
        for model in sorted(models, key=lambda m: m.title.lower()):
            label = f"{model.title} ({'report' if model.kind == REPORT_KIND else 'dashboard'})"
            options[label if label not in options else f"{label} {model.asset_id}"] = (
                model.asset_id
            )
        return options

    def refresh(self):
        """Read the schedules and deliveries again and show them."""
        store = self._store()
        if not self._allowed() or store is None:
            self._schedules = []
            self._alert.param.update(object="Only admins can manage schedules.", visible=True)
            self._table.object, self._history.object = [], []
            return
        self._alert.visible = False
        self.report_options()
        self._schedules = store.all()
        self._table.object = [self._row(s) for s in self._schedules]
        self._history.object = [self._delivery_row(d) for d in store.history()[:HISTORY_SHOWN]]
        names = [channel_label(c) for c in self.channel_names()]
        self._channels.object = (
            f"Channels: {', '.join(escape_markdown(n) for n in names)}"
            if names
            else "No channel set up yet"
        )

    def _row(self, schedule: Schedule) -> dict[str, t.Any]:
        title = self._titles.get(schedule.asset_id) or schedule.title or schedule.asset_id
        when = schedule.describe()
        if schedule.alert:
            when = f"{when}, alert when {schedule.describe_alert()}"
        status = _STATUS.get(schedule.last_status or "")
        to = _people(schedule.subscribers) or channel_label(schedule.channel)
        sending = schedule.id in self._sending
        return {
            "id": schedule.id,
            "report": {
                "text": title,
                "secondary": f"by {schedule.owner}",
                "icon": "notifications_active" if schedule.alert else "schedule_send",
            },
            "when": when,
            "to": {"text": to, "secondary": channel_label(schedule.channel), "title": to},
            "next": {
                "value": schedule.next_run,
                "text": _when(schedule.next_run) if schedule.next_run else "Paused",
            },
            "last": (
                {"label": status[0], "tone": status[1], "title": _when(schedule.last_run)}
                if status
                else {"text": "Not run yet"}
            ),
            "enabled": {"value": schedule.enabled, "disabled": not self.editable},
            "send": {
                "icon": "send",
                "action": "send",
                "title": "Sending..." if sending else "Send now",
                "disabled": sending or not self.editable,
            },
            "edit": {
                "icon": "edit",
                "action": "edit",
                "title": "Edit",
                "disabled": not self.editable,
            },
            "delete": {
                "icon": "delete",
                "action": "delete",
                "title": "Delete",
                "disabled": not self.editable,
            },
        }

    def _delivery_row(self, delivery: dict[str, t.Any]) -> dict[str, t.Any]:
        status = _STATUS.get(delivery.get("status") or "", ("Unknown", "outlined"))
        asset = delivery.get("asset") or {}
        skipped = [_skipped(s) for s in delivery.get("skipped") or []]
        error = delivery.get("error")
        reason = _REASONS.get(delivery.get("reason") or "", delivery.get("reason"))
        if delivery.get("alert") and delivery.get("reason") == "schedule":
            reason = "Alert"
        return {
            "id": delivery.get("id") or delivery.get("at"),
            "time": {"value": delivery.get("at"), "text": _when(delivery.get("at"))},
            "report": {
                "text": asset.get("title") or asset.get("id") or "",
                "secondary": channel_label(delivery.get("channel") or ""),
            },
            "reason": {"text": reason or "", "secondary": delivery.get("by") or ""},
            "status": {"label": status[0], "tone": status[1], "title": error or ""},
            "sent": _people(delivery.get("sent") or [], delivery.get("addresses")),
            "skipped": (
                {"text": error, "tone": "error", "title": error}
                if error
                else {"text": "; ".join(skipped), "title": "\n".join(skipped)}
            ),
        }

    def _find(self, schedule_id: str) -> Schedule | None:
        return next((s for s in self._schedules if s.id == schedule_id), None)

    def save(self, schedule: Schedule, new: bool = False) -> Schedule:
        """Check and store *schedule*, and log it.

        Raises
        ------
        PermissionError
            If the section is read-only, the session is no longer an admin, or the
            admin or the owner may not open the report.
        ScheduleError
            If its settings are not valid.

        A schedule runs as its owner. When an admin other than the owner changes
        what it sends or to whom, it becomes theirs, so nobody sends a report
        with another person's rights to a place of their choosing.
        """
        if not self.editable or not self._allowed():
            raise PermissionError(NOT_ADMIN)
        model = self._app.store._load_any(schedule.asset_id)
        if model is None:
            raise ScheduleError("The report is gone.")
        allow = self._app._default_allow()
        if not may_view(model, self._app._identity, default_allow=allow):
            raise PermissionError("You may not open this report.")
        store = self._store()
        current = None if new else store.get(schedule.id)
        if current is not None:
            retargeted = any(
                getattr(current, name) != getattr(schedule, name)
                for name in ("asset_id", "channel", "subscribers", "alert", "attach")
            )
            schedule.owner = self.user if retargeted and self.user else current.owner
        owner = identity_of(schedule.owner, self._app._usage_ledger().people())
        if not may_view(model, owner, default_allow=allow):
            raise PermissionError(f"{schedule.owner} may not open this report.")
        schedule.title = model.title
        if current is not None:
            # Another admin may have paused or resumed it since this one loaded it.
            schedule.enabled = current.enabled
        saved = store.save(schedule)
        self._app._audit(
            "schedule",
            action="added" if new else "changed",
            schedule=saved.id,
            when=saved.describe(),
            channel=saved.channel,
            subscribers=len(saved.subscribers),
            alert=saved.describe_alert() or None,
        )
        self.refresh()
        return saved

    def set_enabled(self, schedule_id: str, enabled: bool) -> Schedule | None:
        """Pause or resume the schedule *schedule_id*."""
        schedule = self._store().get(schedule_id)
        if schedule is None or not self.editable or not self._allowed():
            self._table.reset_edits()
            return None
        schedule.enabled = enabled
        saved = self._store().save(schedule)
        self._app._audit(
            "schedule", action="resumed" if enabled else "paused", schedule=schedule_id
        )
        self.refresh()
        return saved

    def delete(self, schedule_id: str) -> bool:
        """Delete the schedule *schedule_id*; its deliveries stay in the history."""
        if not self.editable or not self._allowed():
            self._alert.param.update(object=NOT_ADMIN, visible=True)
            return False
        deleted = self._store().delete(schedule_id)
        if deleted:
            self._app._audit("schedule", action="deleted", schedule=schedule_id)
        self.refresh()
        return deleted

    async def send_now(self, schedule_id: str) -> dict[str, t.Any] | None:
        """Send the schedule *schedule_id* now, whatever its alert says."""
        schedule = self._store().get(schedule_id)
        if schedule is None or schedule_id in self._sending:
            return None
        if not self.editable or not self._allowed():
            self._alert.param.update(object=NOT_ADMIN, visible=True)
            return None
        model = self._app.store._load_any(schedule.asset_id)
        if model is not None and not may_view(
            model, self._app._identity, default_allow=self._app._default_allow()
        ):
            self._alert.param.update(object="You may not open this report.", visible=True)
            return None
        self._sending.add(schedule_id)
        self._table.object = [self._row(s) for s in self._schedules]
        try:
            record = await run_schedule(
                self._app._schedule_context(), schedule, reason="manual", by=self.user
            )
        except Exception as error:
            logger.exception("Send now failed")
            self._alert.param.update(
                object=f"Could not send: {escape_markdown(error_text(error))}", visible=True
            )
            record = None
        finally:
            self._sending.discard(schedule_id)
        self.refresh()
        return record

    def _on_edit(self, key: str, column: str, value: t.Any):
        if column == "enabled":
            self.set_enabled(key, bool(value))

    def _on_action(self, key: str, action: str):
        if action == "send":
            pn.state.execute(partial(self.send_now, key))
        elif action == "edit":
            schedule = self._find(key)
            if schedule is not None:
                self.dialog.open(schedule)
        elif action == "delete":
            self.delete(key)

    def __panel__(self):
        """Render the section."""
        return self._layout


def schedules_admin(project: Project, editable: bool) -> SchedulesAdmin:
    """Build the Schedules section of the admin view."""
    return SchedulesAdmin(project, editable)


def _no_section(section):
    raise ProjectError([Problem("`schedules` is not a project file section.")])


# Listed in the admin view, but not a section of the project file: it is not registered.
SCHEDULES = ProjectSection(
    "schedules",
    _no_section,
    title="Schedules",
    icon="schedule_send",
    description=(
        "Send dashboards and reports by email or webhook on a schedule, alert when a value "
        "crosses a threshold, and see what was sent to whom."
    ),
    settings_view=schedules_admin,
    group="Content",
)
