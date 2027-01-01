"""The Sources section of the admin view: the data sources the host app reads, and connecting more.

It lists every source ``FlowDashApp.source_registry`` (see
`panel_flowdash.sources`) reports: those connected here, and those defined
in code or a file as locked rows that can be checked or refreshed but not
edited or disconnected. Its dialog builds each kind's form from its JSON
schema, tests the connection and connects it, edits a source or rotates its
credentials, and disconnects one, saying what uses it. Each action is
logged in the audit log as a ``"source"`` entry. Typed secrets are cleared
when the dialog connects or closes, and never logged.

The registry's kinds and sources are read in a worker thread when the
section opens and after each action, and kept: the form checks each
keystroke against that copy, never against the registry.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import typing as t
import weakref

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import freshness
from panel_flowdash.admin.kit import (
    AdminSection,
    caption,
    clear_text,
    heading,
    redact_log,
    virtual_section,
)
from panel_flowdash.project import Project
from panel_flowdash.sources import (
    ConnectedSource,
    FormField,
    SourceCheck,
    SourceError,
    SourceKind,
    SourceRegistry,
    SourceRequest,
    call,
    can_refresh,
    form_fields,
    reference_problems,
    validate_values,
)
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.lineage import show, used_by_icons, what_breaks_markup, what_breaks_pane
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.util import run_locked
from panel_flowdash.value_text import ago, error_text, redact_secrets

logger = logging.getLogger(__name__)

NOT_ADMIN = "You are no longer an admin of this project, so this was not done."

KEEP_SECRET = "Stored; leave empty to keep it, or type a new one to replace it."

_STATUS = {
    "connected": ("Connected", "success"),
    "error": ("Error", "error"),
    "unknown": ("Not checked", "outlined"),
}

# How many table names a row shows before it says how many more there are.
_TABLES_SHOWN = 3


SOURCE_COLUMNS = [
    {"key": "source", "label": "Source", "width": "2fr"},
    {"key": "kind", "label": "Kind", "width": "1fr"},
    {"key": "status", "label": "Status", "width": "100px", "kind": "chip"},
    {"key": "tables", "label": "Tables", "width": "1.5fr"},
    {"key": "checked", "label": "Last checked", "width": "110px", "kind": "date"},
    {"key": "refreshed", "label": "Refreshed", "width": "120px", "kind": "text"},
    {"key": "added_by", "label": "Added by", "width": "2fr"},
    {"key": "used", "label": "Used by", "width": "1fr", "kind": "icons", "sortable": False},
    {"key": "refresh", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "check", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "edit", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "disconnect", "label": "", "width": "40px", "kind": "button", "sortable": False},
]


def _when(text: str | None) -> str:
    return ago(text, days=0, year=True) if text else "Never"


def _tables(tables: t.Sequence[str]) -> dict[str, t.Any]:
    if not tables:
        return {"text": "None", "muted": True}
    shown = ", ".join(tables[:_TABLES_SHOWN])
    more = len(tables) - _TABLES_SHOWN
    return {
        "text": shown,
        "secondary": f"and {more} more" if more > 0 else None,
        "title": ", ".join(tables),
        "sort": len(tables),
    }


def _refreshed(
    source: str, policy: freshness.FreshnessPolicy | None, log: freshness.FreshnessLog
) -> dict[str, t.Any]:
    """Return the Refreshed cell of *source*: how long ago, whether stale, and its tables and schedule on hover."""
    state = freshness.check(source, None, policy, log=log)
    tables = log.refreshed_tables(source)
    when = state.refreshed_at
    lines = []
    if policy and policy.stale_after:
        lines.append(f"Stale after {freshness.duration_text(policy.stale_after)}.")
    if policy and policy.refresh_every:
        lines.append(f"Refreshed every {freshness.duration_text(policy.refresh_every)}.")
    stale_tables = []
    for table, at in sorted(tables.items()):
        lines.append(f"{table}: {ago(at, days=None, yesterday=False)}")
        table_state = freshness.check(source, table, policy, log=log)
        if table_state.stale:
            stale_tables.append(table)
    latest = max([w for w in (when, *tables.values()) if w is not None], default=None)
    if latest is None:
        return {"text": "Unknown", "muted": True, "title": "\n".join(lines) or None, "sort": 0}
    stale = state.stale if when is not None else bool(stale_tables)
    cell: dict[str, t.Any] = {
        "text": ago(latest if when is None else when, days=None, yesterday=False),
        "title": "\n".join(lines) or None,
        "sort": latest.timestamp(),
    }
    if stale or stale_tables:
        cell["badges"] = [{"label": "Stale", "tone": "warning"}]
        if stale_tables and not stale:
            cell["secondary"] = ", ".join(stale_tables)
    return cell


def _locked_text(source: ConnectedSource) -> str:
    return f"Defined in {source.defined_in}" if source.defined_in else "Managed by the app"


def _locked_reason(source: ConnectedSource) -> str:
    where = f"in {source.defined_in}" if source.defined_in else "by the app"
    return f"{source.name} is defined {where}, so it is changed there and cannot be edited or disconnected here."


def _message(exc: BaseException) -> str:
    if isinstance(exc, SourceError):
        return str(exc)
    return redact_secrets(error_text(exc))


class SourceForm(Viewer):
    """The form of one kind of source, built from its JSON schema.

    It shows a field for each property of *kind*'s schema (a `SourceKind`, or
    the schema itself) that its ``x-when`` condition asks for, filled in from
    *values*. Secret fields are password inputs that keep what is typed out
    of Panel's debug log; with *editing*, an empty one keeps the secret
    stored before. `validated` checks the values as the registry will, with
    ``${VARIABLE}`` references limited to *allowed_env*. ``changed`` is
    triggered on every edit.
    """

    changed = param.Event(doc="Triggered when a value is typed or picked.")

    def __init__(
        self,
        kind: SourceKind | t.Mapping[str, t.Any],
        values: t.Mapping[str, t.Any] | None = None,
        *,
        editing: bool = False,
        allowed_env: t.Sequence[str] = (),
        **params,
    ):
        super().__init__(**params)
        self.schema = kind.schema if isinstance(kind, SourceKind) else kind
        self.editing = editing
        self.allowed_env = tuple(allowed_env)
        self.fields = form_fields(self.schema)
        self.widgets = {f.name: self._widget(f, (values or {}).get(f.name)) for f in self.fields}
        self._layout = pn.ui.Column(
            margin=0,
            sizing_mode="stretch_width",
            styles={"gap": "16px"},
            css_classes=["flowdash-source-form"],
        )
        self._shown: list[str] = []
        self._sync()

    def _widget(self, f: FormField, value: t.Any) -> t.Any:
        params = {
            "label": f.title + ("" if f.required else " (optional)"),
            "sizing_mode": "stretch_width",
            "margin": 0,
            "css_classes": [f"flowdash-sources-field-{f.name}"],
        }
        if f.description:
            params["helper_text"] = f.description
        if f.options is not None:
            options = dict(f.options)
            widget = pn.ui.Select(
                options=options, value=value if value in options.values() else f.default, **params
            )
        elif f.type == "boolean":
            params.pop("helper_text", None)
            widget = pn.ui.Checkbox(
                label=f.title,
                value=bool(f.default if value is None else value),
                margin=0,
                css_classes=params["css_classes"],
            )
        elif f.secret:
            if self.editing and not value:
                params["helper_text"] = KEEP_SECRET
            if f.multiline:
                widget = pn.ui.TextAreaInput(value=str(value or ""), rows=4, **params)
            else:
                widget = pn.ui.PasswordInput(value=str(value or ""), **params)
            # Panel's debug log records each value a widget receives; never a secret's.
            redact_log(widget)
        elif f.multiline:
            widget = pn.ui.TextAreaInput(value=str(value or ""), rows=4, **params)
        else:
            default = "" if f.default is None else str(f.default)
            widget = pn.ui.TextInput(value=str(value) if value is not None else default, **params)
        names = ["value", "value_input"] if hasattr(widget, "value_input") else ["value"]
        widget.param.watch(lambda *_events: self._on_change(), names)
        return widget

    @staticmethod
    def _value(widget) -> t.Any:
        if isinstance(widget, (pn.ui.Checkbox, pn.ui.Select)):
            return widget.value
        value = getattr(widget, "value_input", None)
        return value if value is not None else widget.value

    def _visible(self) -> list[str]:
        values = self.values()
        return [f.name for f in self.fields if f.shown(values, self.fields)]

    def _sync(self) -> None:
        self._shown = self._visible()
        self._layout[:] = [self.widgets[name] for name in self._shown]

    def _on_change(self) -> None:
        if self._visible() != self._shown:
            self._sync()
        self.param.trigger("changed")

    @property
    def shown(self) -> list[str]:
        """The names of the fields shown, as their ``x-when`` conditions ask for them."""
        return list(self._shown)

    def values(self) -> dict[str, t.Any]:
        """Return the values typed or picked, secrets included, including typing not yet committed."""
        return {name: self._value(widget) for name, widget in self.widgets.items()}

    def validated(self) -> tuple[dict[str, t.Any], list[str]]:
        """Return the values as the registry takes them, and the problems that stop them.

        The values are checked against the schema; with *editing*, an empty
        secret keeps the stored one. A ``${VARIABLE}`` reference that
        *allowed_env* does not allow is a problem.
        """
        values, problems = validate_values(self.schema, self.values(), keep_secrets=self.editing)
        return values, problems + reference_problems(self.schema, values, self.allowed_env)

    def clear_secrets(self) -> None:
        """Empty the secret fields, including what the browser last reported typing."""
        for f in self.fields:
            if f.secret:
                clear_text(self.widgets[f.name])

    def __panel__(self):
        """Render the fields shown."""
        return self._layout


class SourcesAdmin(AdminSection):
    """The admin view's Sources section, backed by the app's `SourceRegistry`."""

    def __init__(
        self,
        project: Project | None = None,
        editable: bool = True,
        *,
        app: t.Any = None,
        **params,
    ):
        super().__init__(project, editable, app=app, **params)
        self._registry = getattr(self._app, "source_registry", None)
        self._editing: str | None = None
        self._passed: str | None = None
        self._kinds: list[SourceKind] = []
        self._read = False
        self._sources: list[ConnectedSource] = []
        self._usage: dict[str, list] = {}
        self._source_form: SourceForm | None = None
        self._removing: str | None = None
        self._refreshing: set[str] = set()

        self._alert.margin = (0, 0, 8, 0)
        self._connect_button = pn.ui.Button(
            label="Connect a source",
            icon="add",
            variant="contained",
            size="small",
            margin=0,
            visible=self.editable and self._registry is not None,
            css_classes=["flowdash-sources-connect"],
        )
        self._connect_button.on_click(lambda _event: self.open_dialog())
        self._table = DataTable(
            columns=SOURCE_COLUMNS,
            row_class="flowdash-admin-row",
            empty="No sources are connected yet. Connect a source to add one.",
            css_classes=["flowdash-admin-table", "flowdash-sources-table"],
        )
        self._table.on_action(self._on_action)
        self._build_dialog()
        self._build_remove_dialog()
        self._layout = pn.Column(
            self._alert,
            heading("Sources", self._connect_button, margin=(8, 0, 12, 0)),
            self._table,
            self._dialog,
            self._remove_dialog,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-sources"],
        )
        self.refresh()
        if self._registry is not None:
            self._execute(self.reload)
            self._follow_refreshes()

    def _execute(self, method: t.Callable[..., t.Awaitable], *args: t.Any) -> None:
        """Run async *method* with its changes to the page made under the document's lock.

        A task started with ``pn.state.execute`` alone changes the page without
        the lock, so its changes can reach the browser after ones made later
        under the lock, on any Panel version. On Panels before holoviz/panel#9282
        (1.12.0rc0) it was worse: Bokeh may handle a click in a locked callback
        on a worker thread, and a change the task made while that thread still
        held the document came back as if the browser had sent it, so
        "Testing the connection…" stayed after the result.
        """
        doc = pn.state.curdoc

        async def run():
            await run_locked(doc, method(*args))

        pn.state.execute(run)

    def _follow_refreshes(self) -> None:
        """Redraw the list when a source is refreshed elsewhere, on a schedule or by the data layer."""
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            return
        ref = weakref.ref(self)

        def redraw():
            view = ref()
            if view is not None:
                view.refresh()

        def refreshed(source, table):
            if ref() is None:
                remove()
                return
            try:
                doc.add_next_tick_callback(redraw)
            except Exception:
                remove()

        remove = freshness.log_for(self._registry).add_listener(refreshed)
        doc.on_session_destroyed(lambda _context: remove())

    def _audit(self, action: str, name: str, kind: str | None, ok: bool = True) -> None:
        self.audit(
            "source", action=action, source=name, source_kind=kind, status="ok" if ok else "failed"
        )

    def kinds(self) -> list[SourceKind]:
        """Return the kinds of source the registry offered when last read."""
        return list(self._kinds)

    def sources(self) -> list[ConnectedSource]:
        """Return the connected sources as the registry listed them when last read."""
        return list(self._sources)

    async def _list(self, method: t.Callable[[], t.Any], what: str) -> list:
        try:
            return list(await call(method))
        except Exception as exc:
            logger.exception("The source registry could not list its %s", what)
            self.show_problems(f"The {what} could not be listed: {_message(exc)}")
            return []

    async def reload(self) -> None:
        """Read the kinds and sources from the registry, in a worker thread, and redraw the list."""
        if self._registry is not None:
            self._kinds = await self._list(self._registry.kinds, "kinds of source")
            self._read = True
            self._sources = await self._list(self._registry.sources, "sources")
            self._usage = await asyncio.to_thread(self._source_usage)
        self.refresh()

    def _lineage(self):
        try:
            return getattr(self._app, "lineage", None)
        except Exception:
            logger.exception("Could not read the lineage of the assets")
            return None

    def _source_usage(self) -> dict[str, list]:
        lineage = self._lineage()
        if lineage is None:
            return {}
        try:
            return lineage.source_usage()
        except Exception:
            logger.exception("Could not work out what uses each source")
            return {}

    def _source(self, name: str) -> ConnectedSource | None:
        return next((s for s in self._sources if s.name == name), None)

    def _can_check(self) -> bool:
        return type(self._registry).check is not SourceRegistry.check

    def _can_refresh(self) -> bool:
        return can_refresh(self._registry)

    def _can_disconnect(self) -> bool:
        return type(self._registry).disconnect is not SourceRegistry.disconnect

    def refresh(self) -> None:
        """Redraw the list from the kinds and sources last read from the registry."""
        if self._registry is None:
            self._table.object = []
            self.show_problems(
                "This app has no source registry, so sources cannot be connected here."
            )
            return
        labels = {k.name: k.label for k in self.kinds()}
        if self._read:
            self._connect_button.visible = self.editable and bool(self._kinds)
        self._table.empty = (
            "No sources are connected yet. Connect a source to add one."
            if self._connect_button.visible
            else "This app reads no sources yet."
        )
        can_check = self.editable and self._can_check()
        can_refresh = self.editable and self._can_refresh()
        source_policies = freshness.policies(self.project)
        log = freshness.log_for(self._registry)
        can_disconnect = self._can_disconnect()
        rows = []
        for source in self.sources():
            label, tone = _STATUS.get(source.status, (source.status, "outlined"))
            editable = self.editable and not source.locked
            rows.append(
                {
                    "id": source.name,
                    "source": {
                        "text": source.name,
                        "secondary": source.location or None,
                        "mono_secondary": True,
                        "title": source.location or None,
                    },
                    "kind": labels.get(source.kind, source.kind),
                    "status": {"label": label, "tone": tone, "title": source.message or None},
                    "tables": _tables(source.tables),
                    "checked": {"value": source.checked_at, "text": _when(source.checked_at)},
                    "refreshed": _refreshed(source.name, source_policies.get(source.name), log),
                    "refresh": (
                        {
                            "icon": "refresh",
                            "action": "refresh",
                            "title": f"Refresh {source.name} now",
                            "disabled": source.name in self._refreshing,
                        }
                        if can_refresh and source.can_refresh
                        else None
                    ),
                    "added_by": self._added_by_cell(source),
                    "used": self._used_cell(source.name),
                    "check": (
                        {
                            "icon": "network_check",
                            "action": "check",
                            "title": f"Check {source.name}",
                        }
                        if can_check and source.can_check
                        else None
                    ),
                    "edit": self._edit_cell(source, editable),
                    "disconnect": (
                        {
                            "icon": "link_off",
                            "action": "disconnect",
                            "title": f"Disconnect {source.name}",
                            "color": "error",
                        }
                        if editable and can_disconnect
                        else None
                    ),
                }
            )
        self._table.object = rows

    @staticmethod
    def _added_by_cell(source: ConnectedSource):
        if not source.locked:
            return source.added_by or ""
        return {
            "text": _locked_text(source),
            "secondary": source.added_by or None,
            "muted": True,
            "title": _locked_reason(source),
            "sort": _locked_text(source),
        }

    def _edit_cell(self, source: ConnectedSource, editable: bool):
        if editable:
            return {"icon": "edit", "action": "edit", "title": f"Edit {source.name}"}
        if self.editable and source.locked:
            return {
                "icon": "lock",
                "action": "locked",
                "title": _locked_reason(source),
                "disabled": True,
            }
        return None

    def _used_cell(self, name: str):
        uses = self._usage.get(name, [])
        chats = [u for u in uses if u.kind == "chat"]
        mine = [u for u in chats if u.owner == self.user]
        return used_by_icons([u for u in uses if u.kind != "chat"] + mine, len(chats) - len(mine))

    def _on_action(self, name: str, action: str) -> None:
        if action == "check":
            self._execute(self.check, name)
        elif action == "refresh":
            self._execute(self.refresh_now, name)
        elif action == "edit":
            self.open_dialog(name)
        elif action == "disconnect":
            self.ask_disconnect(name)

    async def check(self, name: str) -> SourceCheck:
        """Test source *name* again and redraw the list."""
        if not self.allowed():
            self.notify("error", NOT_ADMIN)
            return SourceCheck(False, NOT_ADMIN)
        source = self._source(name)
        if source is None:
            self.notify("error", f"There is no source called {name}.")
            return SourceCheck(False, f"There is no source called {name}.")
        if not source.can_check:
            self.notify("error", f"{name} cannot be checked from here.")
            return SourceCheck(False, f"{name} cannot be checked from here.")
        try:
            result = await call(self._registry.check, name)
        except Exception as exc:
            result = SourceCheck(False, _message(exc))
        self._audit("checked", name, source.kind, result.ok)
        await self.reload()
        self.notify(
            "success" if result.ok else "error", f"{name}: {result.message or 'Connected'}"
        )
        return result

    async def refresh_now(self, name: str) -> bool:
        """Reload the data of source *name* now, through the registry, and redraw the list."""
        if not self.allowed():
            self.notify("error", NOT_ADMIN)
            return False
        source = self._source(name)
        if source is None:
            self.notify("error", f"There is no source called {name}.")
            return False
        if not source.can_refresh:
            self.notify("error", f"{name} cannot be refreshed from here.")
            return False
        self._refreshing.add(name)
        self.refresh()
        try:
            await freshness.refresh_source(self._registry, name, self.user)
        except Exception as exc:
            if not isinstance(exc, SourceError):
                logger.exception("Refreshing the source %r failed", name)
            self._audit("refreshed", name, source.kind, ok=False)
            self.notify("error", f"{name} could not be refreshed: {_message(exc)}")
            return False
        finally:
            self._refreshing.discard(name)
            self.refresh()
        self._audit("refreshed", name, source.kind)
        await self.reload()
        self.notify("success", f"{name} is refreshed.")
        return True

    def _build_dialog(self) -> None:
        self._kind = pn.ui.Select(
            label="Kind of source",
            options={},
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-sources-kind"],
        )
        self._kind.param.watch(lambda _event: self._show_kind(), "value")
        self._unavailable = caption(
            "", visible=False, css_classes=["flowdash-sources-unavailable"]
        )
        self._kind_description = caption("", visible=False)
        self._name = pn.ui.TextInput(
            label="Name",
            placeholder="e.g. warehouse",
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-sources-name"],
        )
        self._name.param.watch(lambda *_events: self._sync_dialog(), ["value", "value_input"])
        self._form = pn.Column(margin=0, sizing_mode="stretch_width", styles={"gap": "16px"})
        self._result = pn.ui.Alert(
            object="",
            severity="info",
            visible=False,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-sources-result"],
        )
        self._test_button = pn.ui.Button(
            label="Test connection",
            icon="network_check",
            variant="outlined",
            margin=0,
            css_classes=["flowdash-sources-test"],
        )
        self._test_button.on_click(lambda _event: self._execute(self.test))
        cancel = cancel_button()
        cancel.on_click(lambda _event: self.close_dialog())
        self._save_button = primary_button(
            "Connect", disabled=True, css_classes=["flowdash-sources-save"]
        )
        self._save_button.on_click(lambda _event: self._execute(self.save))
        self._dialog = make_dialog(
            pn.Column(
                self._kind,
                self._kind_description,
                self._unavailable,
                self._name,
                self._form,
                self._result,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "16px"},
                css_classes=["flowdash-sources-dialog"],
            ),
            title="Connect a source",
            primary=self._save_button,
            cancel=cancel,
            extra=[self._test_button],
        )
        self._dialog.param.watch(self._on_dialog_open, "open")

    def _on_dialog_open(self, event) -> None:
        if not event.new:
            self._clear_secrets()

    def _clear_secrets(self) -> None:
        if self._source_form is not None:
            self._source_form.clear_secrets()

    def _show_kind(self, values: t.Mapping[str, t.Any] | None = None) -> None:
        kind = self._current_kind()
        if kind is None:
            self._source_form = None
            self._form[:] = []
        else:
            self._source_form = SourceForm(
                kind,
                values,
                editing=self._editing is not None,
                allowed_env=getattr(self._registry, "allowed_env", ()),
            )
            self._source_form.param.watch(lambda _event: self._sync_dialog(), "changed")
            self._form[:] = [self._source_form]
        self._kind_description.param.update(
            object=escape_markdown(kind.description if kind else ""),
            visible=bool(kind and kind.description),
        )
        self._passed = None
        self._result.visible = False
        self._sync_dialog()

    def _current_kind(self) -> SourceKind | None:
        return next((k for k in self._kinds if k.name == self._kind.value), None)

    def values(self) -> dict[str, t.Any]:
        """Return the values typed into the dialog's form, secrets included."""
        return self._source_form.values() if self._source_form is not None else {}

    def _typed_name(self) -> str:
        return (
            self._name.value_input
            if self._name.value_input is not None
            else self._name.value or ""
        ).strip()

    def _request(self) -> tuple[SourceRequest | None, list[str]]:
        kind = self._current_kind()
        if kind is None or self._source_form is None:
            return None, ["Choose the kind of source."]
        values, problems = self._source_form.validated()
        name = self._typed_name()
        if not name:
            problems.insert(0, "Name is required.")
        elif name != self._editing and any(s.name == name for s in self._sources):
            problems.insert(0, f"There is already a source named {name!r}.")
        request = SourceRequest(
            kind=kind.name,
            name=name,
            values=values,
            person=self.user,
            replaces=self._editing,
            signed_in=self.signed_in(),
        )
        return request, problems

    def _fingerprint(self, request: SourceRequest) -> str:
        # A digest, so the session never holds another copy of the typed secrets.
        details = (
            request.kind,
            request.name,
            tuple(sorted((k, repr(v)) for k, v in request.values.items())),
        )
        return hashlib.sha256(repr(details).encode()).hexdigest()

    def _sync_dialog(self) -> None:
        request, problems = self._request()
        passed = request is not None and self._passed == self._fingerprint(request)
        self._test_button.disabled = bool(problems)
        self._save_button.disabled = bool(problems) or not passed
        if request is not None and self._passed and not passed:
            self._passed = None
            self._result.param.update(
                object="The details changed; test the connection again.",
                severity="info",
                visible=True,
            )

    def open_dialog(self, name: str | None = None) -> None:
        """Open the dialog to connect a new source, or to edit connected source *name*."""
        if not self.editable or self._registry is None:
            return
        kinds = self._kinds
        source = self._source(name) if name else None
        if name and source is None:
            self.show_problems(f"There is no source {name!r} any more.")
            self._execute(self.reload)
            return
        if source is not None and source.locked:
            self.show_problems(_locked_reason(source))
            return
        self._editing = name
        available = {k.label: k.name for k in kinds if not k.missing}
        missing = [k for k in kinds if k.missing]
        if source is not None:
            kind = next((k for k in kinds if k.name == source.kind), None)
            available = {kind.label if kind else source.kind: source.kind}
            missing = []
        with pn.io.hold():
            self._kind.param.update(options=available, disabled=source is not None)
            self._kind.value = source.kind if source else next(iter(available.values()), None)
            self._unavailable.param.update(
                object="Not available here: "
                + escape_markdown("; ".join(f"{k.label} ({k.missing})" for k in missing)),
                visible=bool(missing),
            )
            clear_text(self._name)
            self._name.value = source.name if source else ""
            self._show_kind(dict(source.values) if source else None)
            self._dialog.title = f"Edit {source.name}" if source else "Connect a source"
            self._save_button.label = "Save" if source else "Connect"
            self._dialog.open = True

    def close_dialog(self) -> None:
        """Close the dialog, clearing the secrets typed into it."""
        self._clear_secrets()
        self._dialog.open = False
        self._editing = None
        self._passed = None

    async def test(self) -> SourceCheck:
        """Test the connection the dialog describes."""
        if not self.allowed():
            self._result.param.update(object=NOT_ADMIN, severity="error", visible=True)
            return SourceCheck(False, NOT_ADMIN)
        request, problems = self._request()
        if request is None or problems:
            message = " ".join(problems)
            self._result.param.update(
                object=escape_markdown(message), severity="error", visible=True
            )
            return SourceCheck(False, message)
        kind = self._current_kind()
        self._test_button.loading = True
        self._result.param.update(object="Testing the connection…", severity="info", visible=True)
        try:
            result = await call(kind.test, request)
        except Exception as exc:
            result = SourceCheck(False, _message(exc))
        finally:
            self._test_button.loading = False
        self._audit("tested", request.name, request.kind, result.ok)
        if result.ok:
            self._passed = self._fingerprint(request)
            found = f"{len(result.tables)} table{'' if len(result.tables) == 1 else 's'}"
            message = result.message or "Connected."
            if result.tables:
                message += f" Found {found}: {', '.join(result.tables[:5])}"
                message += "…" if len(result.tables) > 5 else "."
            self._result.param.update(
                object=escape_markdown(message), severity="success", visible=True
            )
        else:
            self._passed = None
            self._result.param.update(
                object=escape_markdown(result.message or "The connection failed."),
                severity="error",
                visible=True,
            )
        self._sync_dialog()
        return result

    async def save(self) -> ConnectedSource | None:
        """Connect the source the dialog describes, after a test of these details passed."""
        if not self.allowed():
            self._result.param.update(object=NOT_ADMIN, severity="error", visible=True)
            return None
        request, problems = self._request()
        if request is None or problems or self._passed != self._fingerprint(request):
            self._result.param.update(
                object=escape_markdown(" ".join(problems))
                or "Test the connection before you connect it.",
                severity="error",
                visible=True,
            )
            return None
        kind = self._current_kind()
        self._save_button.loading = True
        try:
            source = await call(kind.connect, request)
        except Exception as exc:
            self._audit(
                "updated" if request.replaces else "connected", request.name, request.kind, False
            )
            self._result.param.update(
                object=escape_markdown(_message(exc)), severity="error", visible=True
            )
            return None
        finally:
            self._save_button.loading = False
        action = "updated" if request.replaces else "connected"
        self._audit(action, request.name, request.kind)
        logger.info(
            "Admin: %s %s the source %r (%s).", request.person, action, request.name, request.kind
        )
        self.close_dialog()
        self.show_problems(None)
        await self.reload()
        self.notify(
            "success", f"{request.name} is {'saved' if request.replaces else 'connected'}."
        )
        return source

    def _build_remove_dialog(self) -> None:
        self._remove_text = pn.ui.Typography(
            "", margin=0, css_classes=["flowdash-sources-remove-text"]
        )
        self._used_by = what_breaks_pane(css_classes=["flowdash-sources-used-by"])
        cancel = cancel_button()
        cancel.on_click(lambda _event: setattr(self._remove_dialog, "open", False))
        self._remove_button = primary_button(
            "Disconnect", destructive=True, css_classes=["flowdash-sources-remove"]
        )
        self._remove_button.on_click(lambda _event: self._execute(self.disconnect, self._removing))
        self._remove_dialog = make_dialog(
            self._remove_text,
            self._used_by,
            title="Disconnect the source?",
            size="small",
            primary=self._remove_button,
            cancel=cancel,
            gap=12,
        )

    def used_by(self, name: str) -> list[str]:
        """Return what uses source *name*, as the registry says."""
        try:
            return list(self._registry.used_by(name))
        except Exception:
            logger.exception("The source registry could not say what uses %r", name)
            return []

    def dependents(self, name: str):
        """Return what the stored assets read from source *name*, see `panel_flowdash.lineage`."""
        lineage = self._lineage()
        if lineage is None:
            return None
        try:
            return lineage.used_by_source(name)
        except Exception:
            logger.exception("Could not work out what uses the source %r", name)
            return None

    def ask_disconnect(self, name: str) -> None:
        """Ask whether to disconnect source *name*, saying what uses it."""
        if not self.editable:
            return
        source = self._source(name)
        if source is not None and source.locked:
            self.show_problems(_locked_reason(source))
            return
        self._removing = name
        dependents = self.dependents(name)
        uses, hidden = (
            dependents.visible_to(getattr(self._app, "_identity", None)) if dependents else ([], 0)
        )
        titles = {u.title for u in uses}
        extra = [u for u in self.used_by(name) if u not in titles]
        self._remove_text.object = f"{escape_markdown(name)} is removed for everyone. Its credentials are deleted; connect it again to bring it back."
        show(
            self._used_by,
            what_breaks_markup(uses, hidden, "These will no longer find its tables.", extra=extra),
        )
        self._remove_dialog.open = True

    async def disconnect(self, name: str | None) -> bool:
        """Disconnect source *name* for everyone."""
        if not name:
            return False
        self._remove_dialog.open = False
        if not self.allowed():
            self.show_problems(NOT_ADMIN)
            return False
        source = self._source(name)
        if source is not None and source.locked:
            self.show_problems(_locked_reason(source))
            return False
        kind = source.kind if source else None
        try:
            await call(self._registry.disconnect, name, self.user)
        except Exception as exc:
            self._audit("disconnected", name, kind, False)
            self.show_problems(f"{name} could not be disconnected: {_message(exc)}")
            return False
        self._audit("disconnected", name, kind)
        logger.info("Admin: %s disconnected the source %r.", self.user, name)
        self._removing = None
        self.show_problems(None)
        await self.reload()
        self.notify("success", f"{name} is disconnected.")
        return True

    def __panel__(self):
        """Render the section."""
        return self._layout


# Listed in the admin view when the app has a source registry; the registry keeps the sources.
SOURCES = virtual_section(
    "data_sources",
    SourcesAdmin,
    title="Sources",
    icon="storage",
    description=(
        "The databases, warehouses and files this app reads. Connect more here, without YAML or "
        "code; their credentials are stored encrypted and never shown again. Sources defined in "
        "code or the project file are listed locked."
    ),
    group="Data",
)
