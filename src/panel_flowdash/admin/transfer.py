"""The Export and import section of the admin view: move a project between environments.

Export downloads the project as one archive (see
:mod:`panel_flowdash.project_archive`). Import reads an archive, shows what
it would change in a table (a dry run), lets the admin pick the conflict
policy and map the archive's data sources to the project's, and imports it
on Import. Both check again that the caller is an admin and are written to
the audit log and the admin log.
"""

from __future__ import annotations

import io
import logging
import re
import typing as t

import panel as pn
import panel_material_ui as pmui
from panel.viewable import Viewer

from panel_flowdash.admin.access import is_admin
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import caption, heading, toolbar
from panel_flowdash.permissions import effective_auth_config
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.project_archive import (
    CHANGED,
    CONFLICT,
    DEFAULT_KINDS,
    MISSING,
    POLICIES,
    ArchiveError,
    ImportPlan,
    apply_import,
    export_project,
    plan_import,
    read_archive,
)
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.users import env_admins
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

PLAN_COLUMNS = [
    {"key": "item", "label": "Item", "width": "2.4fr"},
    {"key": "kind", "label": "Kind", "width": "1fr", "kind": "chip"},
    {"key": "status", "label": "Status", "width": "1fr", "kind": "status"},
    {"key": "action", "label": "On import", "width": "1.2fr"},
]

_TONES = {
    "added": "primary",
    "unchanged": "success",
    CHANGED: "warning",
    CONFLICT: "error",
    MISSING: "error",
}

_ACTIONS = {"none": "No change"}

_KIND_LABELS = {
    "section": "Settings",
    "access": "Access",
    "file": "File",
    "source": "Source",
    "secret": "Secret",
}

_NO_SOURCE = "Keep the name"


def _filename(title: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower() or "flowdash"
    return f"{stem}-project.zip"


class ProjectTransfer(Viewer):
    """The section: export the project, or read an archive, show its dry run and import it."""

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._archive = None
        self.plan: ImportPlan | None = None
        self._source_selects: dict[str, pmui.Select] = {}
        self._alert = pmui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._chats = pmui.Checkbox(label="Include chats", value=False, margin=0)
        self._history = pmui.Checkbox(label="Include edit history", value=False, margin=0)
        self._export_button = pmui.Button(
            label="Export project",
            icon="download",
            variant="contained",
            margin=0,
            disabled=not editable,
            css_classes=["flowdash-export-project"],
        )
        self._export_button.on_click(lambda _event: self.export())
        self._upload = pmui.FileInput(
            label="Choose archive",
            accept=".zip",
            icon="upload_file",
            variant="outlined",
            margin=0,
            disabled=not editable,
            css_classes=["flowdash-import-archive"],
        )
        self._upload.param.watch(self._on_upload, "value")
        self._policy = pmui.RadioButtonGroup(
            options={label: key for key, label in POLICIES.items()},
            value="skip",
            margin=0,
            size="small",
            css_classes=["flowdash-import-policy"],
        )
        self._policy_help = caption(
            "When this project has an item in another form: Skip keeps the project's, "
            "Overwrite replaces it with the archive's, and Keep both imports the archive's "
            "beside it (for settings, both are merged and the project's values win)."
        )
        self._policy.param.watch(lambda _event: self.replan(), "value")
        self._include_access = pmui.Checkbox(
            label="Include access settings (admins, sign-in access and permissions)",
            value=False,
            margin=0,
            css_classes=["flowdash-import-access"],
        )
        self._include_access.param.watch(lambda _event: self.replan(), "value")
        self._sources = pn.Column(margin=0, sizing_mode="stretch_width")
        self._summary = pmui.Alert(
            object="", severity="info", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._table = DataTable(
            columns=PLAN_COLUMNS,
            label_key="item",
            searchable=True,
            search_placeholder="Search the archive",
            page_size=25,
            empty="Choose an archive to see what importing it would change.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-import-plan"],
        )
        self._import_button = pmui.Button(
            label="Import",
            icon="upload",
            variant="contained",
            margin=0,
            disabled=True,
            css_classes=["flowdash-import-apply"],
        )
        self._import_button.on_click(lambda _event: self.apply())
        self._layout = pn.Column(
            self._alert,
            heading("Export", margin=(8, 0, 4, 0)),
            caption(
                "Download the settings, theme, permissions, components, models and "
                "dashboards and reports as one archive. Secrets are never included: "
                "keys stored encrypted are left out and ${VARIABLE} references kept."
            ),
            toolbar(
                self._chats,
                self._history,
                pn.layout.HSpacer(),
                self._export_button,
                margin=(12, 0, 0, 0),
                styles={"gap": "16px"},
            ),
            heading("Import", margin=(32, 0, 4, 0)),
            caption(
                "Choose an archive exported from another project to see what it would add "
                "and change here. Nothing changes until you import it."
            ),
            toolbar(
                self._upload,
                sizing_mode=None,
                margin=(12, 0, 12, 0),
                styles={"gap": "16px"},
            ),
            self._policy_help,
            self._policy,
            self._include_access,
            self._sources,
            self._summary,
            self._table,
            pn.Row(
                pn.layout.HSpacer(),
                self._import_button,
                margin=(12, 0, 0, 0),
                sizing_mode="stretch_width",
            ),
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-transfer"],
        )
        self._sync()

    # ------------------------------------------------------------------
    # App
    # ------------------------------------------------------------------

    def _store(self):
        return self._app.store if self._app is not None else None

    def _registry(self):
        return getattr(self._app, "source_registry", None)

    def _person(self) -> str | None:
        identity = getattr(self._app, "_identity", None)
        return getattr(identity, "user", None)

    def _audit(self):
        return self._app._audit_trail() if self._app is not None else None

    def _allowed(self) -> bool:
        if self.editable and (self._app is None or self._app._still_admin()):
            return True
        self._show_error("Only admins can export or import the project.")
        return False

    def _show_error(self, message: str):
        self._alert.param.update(object=message, visible=True)

    def _log(self, action: str, assets: t.Sequence[t.Mapping[str, str]] = (), **details):
        if self._app is None:
            return
        try:
            self._app._usage_ledger().record(self._person(), action, assets, **details)
        except Exception:
            logger.exception("Could not write the project %s to the admin log", action)

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def archive(self) -> bytes:
        """Return the archive Export downloads, with the chosen options."""
        kinds = (*DEFAULT_KINDS, "chat") if self._chats.value else DEFAULT_KINDS
        return export_project(
            self.project,
            self._store(),
            kinds=kinds,
            history=self._history.value,
            source_registry=self._registry(),
            exported_by=self._person(),
            audit=self._audit(),
        )

    def export(self) -> bool:
        """Download the project's archive."""
        if not self._allowed():
            return False
        try:
            data = self.archive()
        except Exception as exc:
            logger.exception("Could not export the project")
            self._show_error(f"Could not export the project: {error_text(exc)}")
            return False
        self._alert.visible = False
        self._log("exported the project", chats=self._chats.value, history=self._history.value)
        if self._app is not None:
            title = self._app.title or "flowdash"
            downloader = self._app._downloader
            downloader.data = None
            downloader.param.update(callback=lambda: io.BytesIO(data), filename=_filename(title))
            downloader.transfer(download=True)
        return True

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------

    def _on_upload(self, event):
        if event.new:
            self.load(event.new)

    def load(self, data: bytes) -> bool:
        """Read the archive in *data* and show its dry run."""
        if not self._allowed():
            return False
        try:
            self._archive = read_archive(data)
        except ArchiveError as exc:
            self._archive = None
            self.plan = None
            self._show_error(str(exc))
            self._sync()
            return False
        self._alert.visible = False
        self._build_sources()
        self.replan()
        return True

    def _build_sources(self):
        registry = self._registry()
        names = [s.get("name") for s in self._archive.sources if isinstance(s.get("name"), str)]
        self._source_selects = {}
        if registry is None or not names:
            self._sources[:] = []
            return
        options = [_NO_SOURCE, *sorted(s.name for s in registry.sources())]
        for name in names:
            select = pmui.Select(
                label=f"Source {name}",
                options=options,
                value=name if name in options else _NO_SOURCE,
                width=240,
                margin=0,
                css_classes=["flowdash-import-source"],
            )
            select.param.watch(lambda _event: self.replan(), "value")
            self._source_selects[name] = select
        self._sources[:] = [
            caption("Use these of this project's sources for the archive's:"),
            pn.Row(
                *self._source_selects.values(),
                margin=(4, 0, 12, 0),
                sizing_mode="stretch_width",
                min_width=0,
                styles={"gap": "12px", "flex-wrap": "wrap"},
            ),
        ]

    def source_map(self) -> dict[str, str]:
        """Return the sources chosen for the archive's, by the archive's name."""
        return {
            name: select.value
            for name, select in self._source_selects.items()
            if select.value != _NO_SOURCE
        }

    def set_source(self, name: str, target: str) -> None:
        """Choose this project's source *target* for the archive's source *name*."""
        self._source_selects[name].value = target

    @property
    def policy(self) -> str:
        return self._policy.value

    @policy.setter
    def policy(self, value: str) -> None:
        self._policy.value = value

    @property
    def include_access(self) -> bool:
        return self._include_access.value

    @include_access.setter
    def include_access(self, value: bool) -> None:
        self._include_access.value = value

    def replan(self) -> None:
        """Make the dry run again with the chosen policy, sources and access setting.

        Imported assets are given to the admin importing them, as the
        archive's owners may not exist here.
        """
        if self._archive is None:
            self.plan = None
            self._sync()
            return
        try:
            self.plan = plan_import(
                self._archive,
                self.project,
                self._store(),
                policy=self.policy,
                source_map=self.source_map(),
                source_registry=self._registry(),
                owner=self._person(),
                include_access=self.include_access,
                database_url=getattr(self._app, "database_url", None) or None,
            )
        except (ArchiveError, ProjectError) as exc:
            self.plan = None
            self._show_error(error_text(exc))
        self._sync()

    def _sync(self):
        plan = self.plan
        self._policy.visible = self._policy_help.visible = plan is not None
        self._include_access.visible = plan is not None
        self._table.object = [] if plan is None else [self._row(r) for r in plan.rows]
        self._import_button.disabled = not (self.editable and plan is not None and plan.changes)
        if plan is None:
            self._summary.visible = False
            return
        counts = plan.counts()
        parts = [f"{n} {status}" for status, n in counts.items()]
        manifest = plan.archive.manifest
        text = (
            f"Exported from FlowDash {manifest.get('flowdash_version')} "
            f"by {manifest.get('exported_by') or 'someone'} on "
            f"{str(manifest.get('exported_at', ''))[:10]}: {', '.join(parts)}. "
            f"Importing writes {len(plan.changes)} of them."
        )
        needed = plan.secrets_needed()
        if needed:
            text += (
                f" {len(needed)} secret{'' if len(needed) == 1 else 's'} the archive left out "
                "must be set afterwards."
            )
        self._import_button.label = (
            f"Import {len(plan.changes)} item{'' if len(plan.changes) == 1 else 's'}"
        )
        self._summary.param.update(
            object=text,
            severity="warning" if needed or counts.get(CONFLICT) else "info",
            visible=True,
        )

    def _row(self, row) -> dict[str, t.Any]:
        kind = _KIND_LABELS.get(row.kind, row.kind.title())
        return {
            "id": row.key,
            "item": {"text": row.name, "secondary": row.detail or None},
            "kind": {"label": kind, "tone": "outlined"},
            "status": {"tone": _TONES.get(row.status, "default"), "text": row.status.title()},
            "action": _ACTIONS.get(row.action, row.action.capitalize()),
            "_search": f"{row.name} {row.kind} {row.status}",
        }

    def _keeps_admin(
        self, admins: list[str], permissions: dict[str, t.Any], directory_moves: bool = False
    ) -> bool:
        """Whether the person importing is still an admin once the import is written.

        Every admin source counts as it would be then: the imported admins
        and admin groups, ``FLOWDASH_ADMINS``, their groups resolved again,
        and the user directory, unless the import may move it elsewhere.
        """
        app = self._app
        if app is None or app._admin_by_token:
            return True
        try:
            config = effective_auth_config(
                app._code_auth_config, permissions, app._auth_code_fields()
            )
        except (TypeError, ValueError, AttributeError):
            # Permissions the section's loader rejects are not written, so they lock no one out.
            return True
        identity = app._fresh_identity(config)
        if directory_moves:
            # The groups the directory being left gives don't count at the new
            # one; those from the provider and the code do.
            identity = _without_directory_groups(app, config, identity)
            if identity is None:
                return False
        if is_admin(identity, config.admin_groups, [*admins, *env_admins()]):
            return True
        return not directory_moves and app._directory_admin(identity)

    def apply(self) -> bool:
        """Import the archive as the dry run shows; False if nothing was imported.

        The dry run is made again first; if it no longer matches the one
        shown, because the project changed meanwhile, the new one is shown
        and nothing is imported.
        """
        if self.plan is None or not self._allowed():
            return False
        shown = [(r.key, r.action) for r in self.plan.rows]
        self.replan()
        plan = self.plan
        if plan is None:
            return False
        if [(r.key, r.action) for r in plan.rows] != shown:
            self._show_error("The project changed since the dry run, check it again.")
            return False
        try:
            result = apply_import(
                plan,
                self.project,
                self._store(),
                imported_by=self._person(),
                audit=self._audit(),
                keeps_admin=self._keeps_admin,
            )
        except ArchiveError as exc:
            self._show_error(str(exc))
            return False
        assets = [
            {"id": r.target or r.key.split(":", 1)[1], "title": r.name}
            for r in result.written
            if r.key.startswith("asset:")
        ]
        self._log("imported the project", assets, policy=plan.policy, failed=len(result.failed))
        if result.failed:
            self._show_error(
                "Some items could not be imported: "
                + "; ".join(f"{row.name}: {reason}" for row, reason in result.failed)
            )
        else:
            self._alert.visible = False
        if self._app is not None:
            self._app._notify(
                "success" if result.ok else "warning",
                f"Imported {len(result.written)} item{'' if len(result.written) == 1 else 's'}. "
                "Reload to see imported settings everywhere.",
            )
        self.replan()
        return bool(result.written)

    def __panel__(self):
        """Render the section."""
        return self._layout


def transfer_admin(project: Project, editable: bool) -> ProjectTransfer:
    """Build the Export and import section of the admin view."""
    return ProjectTransfer(project, editable)


def _no_section(section):
    raise ProjectError([Problem("`transfer` is not a project file section.")])


# Listed in the admin view, but not a section of the project file: it is not registered.
TRANSFER = ProjectSection(
    "transfer",
    _no_section,
    title="Export and import",
    icon="import_export",
    description=(
        "Move this project to another environment, e.g. from dev to prod: export it as one "
        "archive, and import an archive with a dry run first."
    ),
    settings_view=transfer_admin,
    group="Content",
)


class _NoDirectory:
    """A gate giving no groups, to resolve an identity as it is without the user directory."""

    def groups_for(self, user_info, user):
        return frozenset()


def _without_directory_groups(app, config, identity):
    """Return *identity* with only the groups it has outside the user directory; None if unknown.

    Its groups are resolved again without the directory, so a group the
    provider or the code also gives is kept.
    """
    from panel_flowdash.auth import resolve_identity

    if app._access_gate_now() is None or identity.oauth_user is None:
        return identity
    try:
        if config.group_header:
            resolved = resolve_identity(
                config, trusted_proxies=app.trusted_proxies, gate=_NoDirectory()
            )
        else:
            resolved = resolve_identity(config, gate=_NoDirectory())
    except Exception:
        logger.exception("Could not resolve the importer's groups again")
        return None
    return resolved if resolved.user == identity.user else None
