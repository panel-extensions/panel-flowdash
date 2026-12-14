"""The Users section of the admin view: who may sign in, their roles and groups, and invites.

It shows the access mode with a Change button, the pending invites and
everyone who signed in, and saves each change at once to the user
directory (see :mod:`panel_flowdash.users`), logged in the audit log. The
admins the project file or ``FLOWDASH_ADMINS`` names show locked: they can't
be demoted or revoked here. Admin here is the same as everywhere: a member
made admin opens Admin and edits every dashboard.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import logging
import typing as t
from dataclasses import replace
from functools import partial

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash import users
from panel_flowdash.admin.access import admin_names
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import AVATAR_COLORS, caption, cell, chip, esc, heading, toolbar
from panel_flowdash.admin.sections import project_admins
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.project import Project, current_section, register_section, sections
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.util import call_locked
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

_UNAVAILABLE = getattr(users, "DirectoryUnavailable", ())

SAVE_FAILED = "The change wasn't saved. See the server log."

_PROVIDER_LABELS = {
    "google": "Google",
    "github": "GitHub",
    "gitlab": "GitLab",
    "azure": "Microsoft",
    "okta": "Okta",
    "auth0": "Auth0",
}

ROLE_FILTER = {"All roles": "", "Admins": users.ADMIN, "Members": users.MEMBER}
STATUS_FILTER = {"Active and pending": "active", "Revoked": "revoked", "All": "all"}

INVITE_COLUMNS = [
    {"key": "person", "label": "Invite", "width": "2.4fr", "kind": "person"},
    {"key": "role", "label": "Role", "width": "0.8fr", "kind": "chip"},
    {"key": "groups", "label": "Groups", "width": "1.6fr", "kind": "chip"},
    {"key": "resend", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "link", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "remove", "label": "", "width": "40px", "kind": "button", "sortable": False},
]

PEOPLE_COLUMNS = [
    {"key": "person", "label": "Person", "width": "2.2fr", "kind": "person"},
    {"key": "role", "label": "Role", "width": "1fr", "kind": "chip"},
    {"key": "groups", "label": "Groups", "width": "2fr", "kind": "tags"},
    {"key": "owns", "label": "Owns", "width": "56px", "kind": "number", "align": "left"},
    {"key": "seen", "label": "Last seen", "width": "1fr", "kind": "date"},
    {"key": "assistant", "label": "Assistant", "width": "88px", "kind": "switch"},
    {"key": "menu", "label": "", "width": "48px", "kind": "actions", "sortable": False},
]

_SUMMARY_CSS = """
.k { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-radius: 4px;
  border: 1px solid var(--mui-palette-divider); background: rgba(var(--mui-palette-text-primaryChannel) / 0.03); }
.k svg { width: 24px; height: 24px; flex: none; fill: var(--mui-palette-primary-main); }
.k .mode { font-weight: 500; }
.k .sep { color: var(--mui-palette-text-disabled); }
"""

_LOCK_ICON = (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6'
    "c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2m-6 9c-1.1 0-2-.9-2-2s.9-2 "
    '2-2 2 .9 2 2-.9 2-2 2m3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1s3.1 1.39 3.1 3.1z"/></svg>'
)

_MODE_SUMMARY = {
    users.INVITED: ("Invited people only.", 'Other accounts see a "not invited" page.'),
    users.DOMAINS: ("Anyone at {domains}.", "Plus anyone you invite."),
    users.SIGNED_IN: (
        "Anyone who signs in.",
        "Any account the sign-in accepts gets in as a member.",
    ),
}

_MODE_HELP = {
    users.INVITED: "People you invite in Users. Recommended for a shared demo or a team.",
    users.DOMAINS: "Plus anyone you invite from elsewhere.",
    users.SIGNED_IN: "Any account gets in as a member.",
}


def age(when: dt.datetime | None) -> str:
    """Say how long ago *when* was, e.g. "5 hours ago"."""
    if when is None:
        return ""
    seconds = (dt.datetime.now(dt.UTC) - when).total_seconds()
    if seconds < 120:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} minutes ago"
    if seconds < 2 * 3600:
        return "an hour ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} hours ago"
    if seconds < 2 * 86400:
        return "yesterday"
    return f"{int(seconds // 86400)} days ago"


def _seen(when: dt.datetime | str | None) -> dict[str, t.Any]:
    if isinstance(when, str):
        try:
            when = dt.datetime.fromisoformat(when)
        except ValueError:
            return {"value": when, "text": when, "muted": True}
        when = when if when.tzinfo else when.replace(tzinfo=dt.UTC)
    if when is None:
        return {"value": None, "text": "never", "muted": True}
    text = age(when)
    return {
        "value": when.isoformat(),
        "text": "now" if text == "just now" else text,
        "muted": True,
    }


def _chips(groups: t.Iterable[str]) -> list[dict[str, t.Any]] | dict[str, str]:
    groups = list(groups)
    return [{"label": g} for g in groups] if groups else {"text": "No groups"}


def _role_chip(role: str | None, locked: str | None = None) -> t.Any:
    if role is None:
        return {"label": "Revoked", "tone": "outlined"}
    chip = {"label": "Admin" if role == users.ADMIN else "Member"}
    if role == users.ADMIN:
        chip["tone"] = "primary"
    if locked:
        return [{**chip, "title": locked}, {"lock": "", "title": locked}]
    return chip


def invite_url(invite_id: str | None = None, prefix: str = "") -> str:
    """Return the address of an invite link, or of the shared invite page without *invite_id*."""
    location = pn.state.location
    origin = ""
    if location is not None and location.hostname:
        port = f":{location.port}" if location.port else ""
        origin = f"{location.protocol or 'https:'}//{location.hostname}{port}"
    path = f"{prefix.rstrip('/')}{users.INVITE_ROUTE}"
    return f"{origin}{path}/{invite_id}" if invite_id else f"{origin}{path}"


def sign_in_with() -> str:
    """Say how people sign in, e.g. "sign in with Google", from the configured provider."""
    provider = pn.config.oauth_provider
    if not provider:
        return "sign in"
    label = _PROVIDER_LABELS.get(str(provider).lower(), "your organization's sign-in")
    return f"sign in with {label}"


def invite_message(
    inviter: str, title: str, url: str, note: str | None = None, personal: bool = False
) -> str:
    """Return the text of an invite: who invites whom where, and how to get in."""
    how = (
        f"{sign_in_with()} using this address"
        if personal
        else f"{sign_in_with()} using the address this was sent to"
    )
    text = f"{inviter} invited you to {title}. Open {url} and {how}."
    if note:
        text += f"\n\n{note}"
    return text


def _copy_button(text: str, label: str = "Copy link", **params) -> pmui.Button:
    params.setdefault("variant", "text")
    button = pmui.Button(label=label, icon="content_copy", margin=0, **params)
    button.js_on_click(code=f"navigator.clipboard?.writeText({json.dumps(text)})")
    return button


class UsersAdmin(Viewer):
    """The admin view's Users section."""

    search = param.String(default="", doc="Only people and invites whose name or email has this.")

    role = param.String(default="", doc="Only people with this role; empty for every role.")

    status = param.String(default="active", doc="``active``, ``revoked`` or ``all``.")

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._unreachable = False
        self._alert = pmui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._invite_button = pmui.Button(
            label="Invite people",
            icon="person_add",
            variant="contained",
            margin=0,
            css_classes=["flowdash-users-invite"],
            on_click=lambda _e: self.open_invite(),
        )
        self._add_file_button = pmui.Button(
            label="Add by user name",
            icon="badge",
            variant="outlined",
            margin=0,
            css_classes=["flowdash-users-add-file"],
            on_click=lambda _e: self.open_add_file_person(),
        )
        #: Shown in the admin page's header, at the right of the section's title.
        self.header_actions = [self._add_file_button, self._invite_button]
        self._summary = cell("", stylesheets=[_SUMMARY_CSS], css_classes=["flowdash-users-mode"])
        self._change = pmui.Button(
            label="Change",
            variant="text",
            margin=0,
            css_classes=["flowdash-users-change-mode"],
            on_click=lambda _e: self.open_access(),
        )
        self._search = pmui.TextInput(
            placeholder="Search name or email",
            margin=0,
            width=320,
            css_classes=["flowdash-users-search"],
        )
        self._search.param.watch(lambda e: setattr(self, "search", e.new or ""), "value_input")
        self._role = pmui.Select(label="Role", options=ROLE_FILTER, value="", width=170, margin=0)
        self._role.link(self, value="role", bidirectional=True)
        self._status = pmui.Select(
            label="Status", options=STATUS_FILTER, value="active", width=200, margin=0
        )
        self._status.link(self, value="status", bidirectional=True)
        self._invites_heading = heading("Pending invites")
        self._invites = DataTable(
            columns=INVITE_COLUMNS,
            row_class="flowdash-admin-row",
            empty="No pending invites.",
            css_classes=["flowdash-admin-table", "flowdash-users-invites"],
        )
        self._invites.on_action(self._on_invite_action)
        self._people_heading = heading("People")
        self._people = DataTable(
            columns=PEOPLE_COLUMNS,
            row_class="flowdash-admin-row",
            label_key="name",
            empty="No one has signed in yet.",
            css_classes=["flowdash-admin-table", "flowdash-users-people"],
        )
        self._people.on_action(self._on_person_action)
        self._people.on_edit(self._on_person_edit)
        self._dialog_slot = pn.Column(margin=0, sizing_mode="stretch_width")
        self._layout = pn.Column(
            self._alert,
            toolbar(
                self._summary,
                self._change,
                margin=(0, 0, 16, 0),
                styles={"gap": "8px", "flex-wrap": "nowrap"},
            ),
            toolbar(self._search, self._role, self._status, styles={"gap": "12px"}),
            self._invites_heading,
            self._invites,
            self._people_heading,
            self._people,
            caption(
                "Admins named in the project file (general.admins), in FLOWDASH_ADMINS or in an "
                "admin group show a lock: they can't be demoted or revoked here.",
                margin=(12, 0, 0, 0),
            ),
            self._dialog_slot,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-users-section"],
        )
        self.param.watch(lambda *_: self._render(), ["search", "role", "status"])
        self.refresh()

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def _allowed(self) -> bool:
        return self._app is not None and self._app._still_admin()

    def _actor(self) -> str | None:
        return self._app._identity.user if self._app is not None else None

    def _actor_name(self) -> str:
        if self._app is None:
            return "An admin"
        info = self._app._identity.user_info or {}
        return str(info.get("name") or self._app._identity.user)

    def directory(self, create: bool = False) -> users.UserDirectory | None:
        """Return the user directory, made on the first write when *create*."""
        if self._app is None:
            return None
        self._unreachable = False
        try:
            return self._app._user_directory(create=create)
        except _UNAVAILABLE:
            self._unreachable = True
            logger.exception("The user directory can't be reached")
            self._show_error(
                "The user directory can't be reached, so access can't be changed. "
                "See the server log."
            )
            return None

    def _file_section(self) -> dict[str, t.Any]:
        return users.users_section(self.project, strict=True)

    def settings(self) -> users.AccessSettings | None:
        """Return the access settings in force, or None with the error shown when they can't be read.

        No mode is made up then: the gate refuses everyone but admins until
        they can be read again.
        """
        try:
            directory = self.directory()
            if self._unreachable:
                return None
            saved = directory.access() if directory is not None else {}
            return users.access_settings(self._file_section(), saved)
        except Exception:
            logger.exception("The access settings can't be read")
            self._unreachable = True
            self._show_error(
                "The access settings can't be read, so who can sign in is not shown. See the server log."
            )
            return None

    def _signed_in(self) -> bool:
        return bool(pn.config.oauth_provider)

    def _locked_admins(self) -> dict[str, str]:
        """Return the people named admin outside the directory, each with where."""
        locked: dict[str, str] = {}
        try:
            file_admins = project_admins(self.project, fresh=True)
        except Exception:
            file_admins = []
        for name in admin_names(file_admins, True):
            locked[name.lower() if users.is_email(name) else name] = (
                "general.admins in the project file"
            )
        for name in admin_names(users.env_admins(), True):
            locked.setdefault(name.lower() if users.is_email(name) else name, "FLOWDASH_ADMINS")
        if not self._signed_in():
            for name in admin_names(file_admins, False):
                locked.setdefault(name, "general.admins in the project file")
        return locked

    def _file_people(self) -> dict[str, dict[str, t.Any]]:
        try:
            permissions = current_section(self.project, "permissions") or {}
        except Exception:
            permissions = {}
        return dict(permissions.get("people") or {})

    def _known_groups(self) -> list[str]:
        groups: set[str] = set()
        if self._app is not None:
            groups |= set(self._app._known_groups())
        for person in self._file_people().values():
            groups |= set(person.get("groups") or ())
        directory = self.directory()
        if directory is not None:
            try:
                for person in directory.people():
                    groups |= set(person.groups)
                for invite in directory.invites():
                    groups |= set(invite.groups)
            except Exception:
                pass
        return sorted(groups)

    def people(self) -> dict[str, dict[str, t.Any]]:
        """Return everyone the app knows of, keyed by user name (their email when signed in)."""
        app = self._app
        directory = self.directory()
        members = {}
        gone: set[str] = set()
        # The verified email of each login that differs from it: one row per person.
        aliases: dict[str, str] = {}
        known_names: dict[str, str] = {}
        if directory is not None:
            try:
                members = {p.email: p for p in directory.people()}
                gone = directory.removed()
                aliases = directory.logins()
                known_names = directory.names()
            except Exception:
                logger.exception("The user directory can't be read")
                self._show_error("The user directory can't be read. See the server log.")
        seen: dict[str, dict[str, t.Any]] = {}
        owned: dict[str, int] = {}
        code_groups: dict[str, set[str]] = {}
        admin_groups: set[str] = set()
        if app is not None:
            try:
                for login, visit in app._usage_ledger().people().items():
                    key = aliases.get(login, login)
                    last = seen.get(key, {}).get("last_seen")
                    if key not in seen or (visit.get("last_seen") or "") > (last or ""):
                        seen[key] = visit
            except Exception:
                seen = {}
            try:
                for model in app.store.all_assets(DASHBOARD_KIND):
                    key = aliases.get(model.owner, model.owner)
                    owned[key] = owned.get(key, 0) + 1
            except Exception:
                pass
            config = app._code_auth_config
            for user, groups in (config.user_groups if config else {}).items():
                code_groups[user] = set(groups)
            admin_groups = set(app._admin_groups())
        # A login named admin in the file is the same person as its verified email.
        locked = {aliases.get(k, k): v for k, v in self._locked_admins().items()}
        principals = {email: login for login, email in aliases.items()}
        file_people = {aliases.get(k, k): v for k, v in self._file_people().items()}
        names = dict.fromkeys(
            [
                *members,
                *(n for n in seen if n not in gone),
                *locked,
                *(n for n in file_people if n not in gone),
            ]
        )
        names.pop("anonymous", None)
        result = {}
        for name in names:
            member = members.get(name)
            visit = seen.get(name) or {}
            principal = principals.get(name, name)
            fixed = code_groups.get(name, set()) | code_groups.get(principal, set())
            file_groups = set((file_people.get(name) or {}).get("groups") or ())
            mine = set(member.groups) if member is not None else set()
            where = locked.get(name)
            if where is None and (fixed | file_groups | mine) & admin_groups:
                where = "an admin group"
            if where is None and set(visit.get("groups") or ()) & admin_groups:
                # Only the sign-in provider can take this group away: revoking
                # here would report access removed while they stay admin.
                where = "an admin group from the sign-in provider; remove them from it there"
            if where is not None:
                role = users.ADMIN
            elif member is not None and member.role is not None:
                role = member.role if member.revoked_at is None else None
            else:
                role = users.MEMBER
            last = (
                member.last_seen
                if member is not None and member.last_seen
                else visit.get("last_seen")
            )
            result[name] = {
                "email": name if users.is_email(name) else None,
                # The user name assets and the project file's permissions go by.
                "principal": principal,
                "name": (member.name if member is not None else None)
                or known_names.get(name)
                or name,
                "role": role,
                "locked": where,
                "member": member is not None and member.role is not None,
                "groups": sorted(mine | file_groups),
                "directory_groups": sorted(mine),
                "file_groups": sorted(file_groups),
                "fixed_groups": sorted(fixed - mine - file_groups),
                "in_file": name in file_people,
                "owns": owned.get(name, 0),
                "last_seen": last,
                "assistant": (file_people.get(name) or {}).get("assistant", True),
            }
        return result

    def _admin_count(self, people: dict[str, dict[str, t.Any]]) -> int:
        return sum(1 for p in people.values() if p["role"] == users.ADMIN)

    # ------------------------------------------------------------------
    # Showing
    # ------------------------------------------------------------------

    def _show_error(self, message: str):
        self._alert.param.update(object=message, visible=True)

    def _deny(self):
        """Show that this session isn't an admin (any more): empty the views and close the dialogs."""
        self._show_error("Only admins can manage users.")
        self._summary.object = ""
        self._invites.object = []
        self._people.object = []
        self._invites_heading.visible = self._invites.visible = False
        self._invite_button.disabled = self._change.disabled = True
        self._close()
        self._dialog_slot[:] = []

    def _guard(self) -> bool:
        """Return whether this session is still an admin, denying it if not."""
        if self._allowed():
            return True
        self._deny()
        return False

    def refresh(self):
        """Read the directory again and show it."""
        if not self._guard():
            return
        self._alert.visible = False
        self._invite_button.disabled = not self.editable
        self._change.disabled = not self.editable
        self._render()

    def _matches(self, *texts: t.Any) -> bool:
        query = self.search.strip().lower()
        return not query or any(query in str(text or "").lower() for text in texts)

    def _render_summary(self, settings: users.AccessSettings | None):
        if settings is None:
            self._summary.object = (
                f'<div class="k">{_LOCK_ICON}<div><span class="mode">Who can sign in '
                "can't be read</span> Only admins get in until it can.</div></div>"
            )
            return
        mode, rest = _MODE_SUMMARY[settings.mode]
        mode = mode.format(domains=", ".join(settings.domains) or "no domains yet")
        email = (
            "Invites are sent by email"
            if self._smtp()
            else "Invites are links you copy (email isn't set up)"
        )
        sign_in = (
            ""
            if self._signed_in()
            else '<span class="sep">·</span> Sign-in isn\'t set up, so this applies once it is'
        )
        self._summary.object = (
            f'<div class="k">{_LOCK_ICON}<div><span class="mode">{esc(mode)}</span> {esc(rest)} '
            f'<span class="sep">·</span> {esc(email)} {sign_in}</div></div>'
        )

    def _render(self):
        if not hasattr(self, "_people") or not self._guard():
            return
        settings = self.settings()
        self._render_summary(settings)
        self._change.disabled = settings is None
        directory = self.directory()
        invites = []
        if directory is not None:
            try:
                invites = directory.invites()
            except Exception:
                logger.exception("The invites can't be read")
                self._show_error("The invites can't be read. See the server log.")
        smtp = self._smtp()
        locked = not self.editable
        invite_rows = []
        for invite in invites:
            if self.status == "revoked" or (self.role and invite.role != self.role):
                continue
            if not self._matches(invite.email):
                continue
            by = invite.invited_by or "an admin"
            invite_rows.append(
                {
                    "id": invite.id,
                    "person": {
                        "name": invite.email,
                        "secondary": f"Invited by {by} · {age(invite.created_at)}",
                        "color": "#90a4ae",
                    },
                    "role": _role_chip(invite.role),
                    "groups": _chips(invite.groups),
                    "resend": {
                        "icon": "send",
                        "action": "resend",
                        "title": f"Send {invite.email} the invite again",
                        "disabled": locked,
                    }
                    if smtp
                    else None,
                    "link": {
                        "icon": "link",
                        "action": "link",
                        "title": f"Copy {invite.email}'s invite link",
                    },
                    "remove": {
                        "icon": "close",
                        "action": "remove",
                        "title": f"Remove {invite.email}'s invite",
                        "disabled": locked,
                    },
                }
            )
        self._invites.object = invite_rows
        shown_invites = bool(invites) and self.status != "revoked"
        self._invites_heading.visible = self._invites.visible = shown_invites
        self._invites_heading[0].object = f"Pending invites · {len(invite_rows)}"

        people = self.people()
        admins = self._admin_count(people)
        groups = self._known_groups()
        assistant_locked = locked or bool(
            self._app is not None and self._app.agent_authorize is not None
        )
        rows = []
        ordered = sorted(
            people.items(), key=lambda item: (item[1]["role"] is None, item[1]["name"].lower())
        )
        for index, (user, person) in enumerate(ordered):
            revoked = person["role"] is None
            if (self.status == "active" and revoked) or (self.status == "revoked" and not revoked):
                continue
            if self.role and person["role"] != self.role:
                continue
            if not self._matches(user, person["name"]):
                continue
            rows.append(
                {
                    "id": user,
                    "name": person["name"],
                    "person": {
                        "name": person["name"],
                        "secondary": user if person["name"] != user else None,
                        "color": "#bdbdbd"
                        if revoked
                        else AVATAR_COLORS[index % len(AVATAR_COLORS)],
                    },
                    "role": _role_chip(person["role"], person["locked"]),
                    "groups": {
                        "fixed": person["fixed_groups"],
                        "value": person["groups"],
                        "options": sorted(set(groups) | set(person["groups"])),
                        "placeholder": "+ Group",
                        "disabled": locked or revoked,
                    },
                    "owns": person["owns"],
                    "seen": _seen(person["last_seen"]),
                    "assistant": {
                        "value": bool(person["assistant"]),
                        "disabled": assistant_locked or revoked,
                        "label": f"Assistant for {user}",
                    },
                    "menu": self._menu(user, person, admins, locked),
                }
            )
        self._people.object = rows
        self._people_heading[0].object = f"People · {len(rows)}"

    def _menu(self, user: str, person: dict[str, t.Any], admins: int, locked: bool) -> list:
        audit = {"label": "Activity in Audit", "icon": "manage_search", "action": "audit"}
        from_file = {
            "label": "Remove from project file",
            "icon": "delete_outline",
            "action": "unfile",
        }
        if locked or person["locked"]:
            return [audit]
        if not person["email"]:
            return [audit, from_file] if person["in_file"] else [audit]
        if person["in_file"] and not person["member"] and person["role"] is not None:
            # Someone seen signing in whom the file gives groups: still theirs to revoke.
            return [*self._menu(user, {**person, "in_file": False}, admins, locked), from_file]
        if person["role"] is None:
            return [
                {
                    "label": "Restore access",
                    "icon": "settings_backup_restore",
                    "action": "restore",
                },
                {"label": "Remove from list", "icon": "delete_outline", "action": "remove"},
                audit,
            ]
        items = []
        if person["role"] == users.ADMIN:
            if admins > 1:
                items.append({"label": "Make member", "icon": "person", "action": "member"})
        else:
            items.append(
                {"label": "Make admin", "icon": "admin_panel_settings", "action": "admin"}
            )
        items.append(audit)
        if not (person["role"] == users.ADMIN and admins <= 1):
            items.append({"label": "Revoke access…", "icon": "person_remove", "action": "revoke"})
        return items

    # ------------------------------------------------------------------
    # Changes
    # ------------------------------------------------------------------

    def _audit(self, action: str, target: str | None, details: str | None = None):
        """Log a change already saved; a log that fails doesn't make it look unsaved."""
        if self._app is None:
            return
        try:
            directory = self.directory()
            users.record(
                self._app._audit_trail(),
                action,
                person=self._actor(),
                target=target,
                details=details,
                workspace=directory.workspace if directory is not None else users.WORKSPACE,
            )
        except Exception:
            logger.exception(
                "A saved change to users (%s) wasn't written to the audit log", action
            )
            self._audit_failed = True

    def _write(self, work: t.Callable[[t.Any], t.Any], directory_needed: bool = True) -> t.Any:
        """Run *work* on the directory if this session is still an admin; refresh either way.

        Without *directory_needed*, *work* is also run with no directory, for changes the
        project file takes alone.
        """
        if not self._guard():
            return None
        if not self.editable:
            self._show_error("Only admins can manage users.")
            return None
        directory = self.directory(create=directory_needed)
        if directory is None and directory_needed:
            if self._unreachable:
                return None
            self._show_error(
                "There is nowhere to keep users: give the app a project directory or a database "
                "(and install panel-flowdash[sql])."
            )
            return None
        self._audit_failed = False
        try:
            return work(directory)
        except Exception:
            logger.exception("A change to users wasn't saved")
            self._show_error(SAVE_FAILED)
            return None
        finally:
            self._render()
            if self._audit_failed:
                self._show_error(
                    "The change was saved but couldn't be written to the audit log. "
                    "See the server log."
                )

    def _member(self, directory: users.UserDirectory, email: str):
        """Make sure *email* has a membership to change, as someone an open mode let in may not."""
        person = directory.person(email)
        if person is None or person.role is None:
            directory.add_member(email, users.MEMBER)

    def set_role(self, email: str, role: str) -> bool:
        """Make *email* a member or an admin."""
        if not self._guard():
            return False
        people = self.people()
        person = people.get(email)
        if person is None or person["locked"]:
            return False
        if (
            person["role"] == users.ADMIN
            and role != users.ADMIN
            and self._admin_count(people) <= 1
        ):
            self._show_error("The last admin can't be made a member.")
            return False
        before = person["role"] or users.MEMBER

        def work(directory):
            self._member(directory, email)
            directory.set_role(email, role)
            self._audit("role", email, f"{before} → {role}")
            return True

        return bool(self._write(work))

    def set_groups(self, user: str, groups: t.Iterable[str]) -> bool:
        """Give *user* *groups*: in the directory for an email account, else in the project file.

        Groups that the project file gave are kept there or dropped from it; groups from code
        and sign-in aren't changed here.
        """
        if not self._guard():
            return False
        groups = sorted(dict.fromkeys(str(g).strip() for g in groups if str(g).strip()))
        person = self.people().get(user)
        if person is None:
            return False
        wanted = set(groups)
        in_directory = set(person["directory_groups"])
        in_file = set(person["file_groups"])
        added = wanted - in_directory - in_file
        # Groups go to the membership of someone who has one, else to the project file.
        in_dir = bool(person["email"] and person["member"])
        file_groups = (in_file & wanted) | (set() if in_dir else added)
        directory_groups = (in_directory & wanted) | (added if in_dir else set())
        before = in_directory | in_file

        def work(directory):
            if directory_groups != in_directory:
                directory.set_groups(user, sorted(directory_groups))
            if file_groups != in_file:
                self._update_file_person(person["principal"], groups=sorted(file_groups) or None)
            plus = [f"+ {g}" for g in groups if g not in before]
            minus = [f"- {g}" for g in sorted(before) if g not in wanted]
            self._audit("groups", user, " ".join(plus + minus) or "unchanged")
            return True

        return bool(self._write(work, directory_needed=in_dir))

    def _update_file_person(self, user: str, **changes: t.Any):
        """Set *changes* on *user*'s entry in the file's permissions, dropping what's empty."""
        permissions = dict(current_section(self.project, "permissions") or {})
        people = {k: dict(v) for k, v in (permissions.get("people") or {}).items()}
        person = people.setdefault(user, {})
        for key, value in changes.items():
            if value is None:
                person.pop(key, None)
            else:
                person[key] = value
        if not person:
            people.pop(user)
        if people:
            permissions["people"] = people
        else:
            permissions.pop("people", None)
        self.project.set("permissions", permissions or None)

    def add_file_person(self, principal: str, groups: t.Iterable[str] = ()) -> bool:
        """Give *principal*, a user name that isn't an email (``local:ana``, a login), *groups* in the project file.

        It grants no membership: whether they get in stays the gate's decision.
        """
        principal = (principal or "").strip()
        if not self._guard() or not principal or users.is_email(principal):
            return False
        groups = sorted(dict.fromkeys(str(g).strip() for g in groups if str(g).strip()))
        if principal in self._file_people():
            return False

        def work(_directory):
            permissions = dict(current_section(self.project, "permissions") or {})
            people = {k: dict(v) for k, v in (permissions.get("people") or {}).items()}
            people[principal] = {"groups": groups}
            permissions["people"] = people
            self.project.set("permissions", permissions)
            self._audit("add to file", principal, " ".join(f"+{g}" for g in groups) or None)
            return True

        return bool(self._write(work, directory_needed=False))

    def open_add_file_person(self) -> FilePersonDialog | None:
        """Open the Add by user name dialog."""
        if not self._guard():
            return None
        dialog = FilePersonDialog(self)
        self._open(dialog.dialog)
        return dialog

    def set_assistant(self, user: str, allowed: bool) -> bool:
        """Give *user* the assistant or keep it from them, in the project file's permissions."""
        person = self.people().get(user) or {}
        principal = person.get("principal") or user

        def work(_directory):
            self._update_file_person(principal, assistant=None if allowed else False)
            self._audit("assistant", user, "assistant on" if allowed else "assistant off")
            return True

        return bool(self._write(work, directory_needed=False))

    def _take_over(self, email: str) -> int:
        """Make the actor the owner of *email*'s dashboards and reports; return how many moved."""
        me = self._actor()
        if self._app is None or not me:
            return 0
        owners = {email, (self.people().get(email) or {}).get("principal") or email}
        moved = 0
        for kind in (DASHBOARD_KIND, REPORT_KIND):
            try:
                for model in self._app.store.all_assets(kind):
                    if model.owner in owners and self._app.store.set_owner(model.asset_id, me):
                        moved += 1
            except Exception:
                logger.exception("Dashboards of %s couldn't all be moved", email)
                self._show_error("Their dashboards couldn't all be moved. See the server log.")
        return moved

    def revoke(self, email: str, take_ownership: bool = False) -> bool:
        """Revoke *email*'s access, keeping or taking over their dashboards and reports."""
        if not self._guard():
            return False
        person = self.people().get(email)
        if person is None or person["locked"]:
            return False

        def work(directory):
            if not directory.revoke(email, by=self._actor()):
                self._show_error(SAVE_FAILED)
                return False
            kept = "kept ownership"
            if take_ownership:
                kept = f"moved {self._take_over(email)} to {self._actor()}"
            self._audit("revoke", email, kept)
            return True

        return bool(self._write(work))

    def restore(self, email: str) -> bool:
        """Give *email* their access back."""

        def work(directory):
            directory.restore(email)
            self._audit("restore", email)
            return True

        return bool(self._write(work))

    def remove_from_file(self, user: str) -> bool:
        """Drop *user*'s groups and settings from the project file's permissions."""
        if not self._guard():
            return False
        person = self.people().get(user)
        if person is None or not person["in_file"]:
            return False

        def work(_directory):
            self._update_file_person(person["principal"], groups=None, assistant=None)
            self._audit("remove", user, "removed from the project file")
            return True

        return bool(self._write(work, directory_needed=False))

    def remove(self, email: str) -> bool:
        """Drop the revoked *email* from the list, or a person only the project file names from it."""
        if not self._guard():
            return False
        person = self.people().get(email)
        if person is not None and person["in_file"] and not person["member"]:
            return self.remove_from_file(email)

        def work(directory):
            directory.remove(email)
            self._audit("remove", email)
            return True

        return bool(self._write(work))

    def invite(
        self,
        emails: t.Iterable[str],
        role: str = users.MEMBER,
        groups: t.Iterable[str] = (),
        note: str | None = None,
    ) -> tuple[list[users.Invite], list[str]]:
        """Invite *emails*; return the invites made and the addresses skipped as having access."""
        if not self._guard():
            return [], []
        people = self.people()
        skipped = []
        wanted = []
        for email in emails:
            email = users.normalize_email(email)
            if not users.is_email(email):
                continue
            person = people.get(email)
            if (
                person is not None
                and person["role"] is not None
                and (person["member"] or person["locked"])
            ):
                skipped.append(email)
            else:
                wanted.append(email)
        groups = list(groups)

        def work(directory):
            made = directory.invite(wanted, role, groups, note=note, invited_by=self._actor_name())
            details = " · ".join(p for p in (role, ", ".join(groups)) if p)
            for invite in made:
                self._audit("invite", invite.email, details)
            return made

        made = self._write(work) if wanted else []
        made = made or []
        if made and self._smtp():
            self._send(made)
        return made, skipped

    def remove_invite(self, invite_id: str) -> bool:
        """Remove a pending invite."""

        def work(directory):
            invite = directory.remove_invite(invite_id)
            if invite is not None:
                self._audit("remove invite", invite.email)
            return invite is not None

        return bool(self._write(work))

    def save_access(self, mode: str, domains: t.Iterable[str] = (), contact: str = "") -> bool:
        """Save the access mode, domains and contact; those the project file sets stay as it says."""
        before = self.settings()
        if before is None:
            return False
        values: dict[str, t.Any] = {}
        if "mode" not in before.locked and mode in users.MODES:
            values["mode"] = mode
        if "domains" not in before.locked:
            values["domains"] = [users.normalize_domain(d) for d in domains if users.is_domain(d)]
        if "contact" not in before.locked:
            values["contact"] = contact.strip()

        def work(directory):
            directory.set_access(by=self._actor(), **values)
            if values.get("mode") and values["mode"] != before.mode:
                self._audit(
                    "mode",
                    None,
                    f"{users.MODES[before.mode].lower()} → {users.MODES[values['mode']].lower()}",
                )
            elif (
                values.get("domains", list(before.domains)) != list(before.domains)
                or values.get("contact", before.contact) != before.contact
            ):
                self._audit("mode", None, "domains or contact changed")
            return True

        return bool(self._write(work))

    # ------------------------------------------------------------------
    # Email
    # ------------------------------------------------------------------

    def _smtp(self):
        from panel_flowdash.delivery import delivery_settings

        try:
            return delivery_settings(self.project).smtp
        except Exception:
            return None

    def _title(self) -> str:
        if self._app is None:
            return "FlowDash"
        return str(getattr(self._app, "title", None) or "FlowDash")

    def _prefix(self) -> str:
        gate = users.installed_gate()
        return gate.url_prefix if gate is not None else ""

    def _send(self, invites: list[users.Invite]) -> None:
        """Email *invites* in the background; failed addresses are shown when it's done."""
        from panel_flowdash.delivery import DeliveryMessage, Recipient

        if self._smtp() is None:
            return
        sender, title = self._actor_name(), self._title()
        messages = []
        for invite in invites:
            url = invite_url(invite.id, self._prefix())
            messages.append(
                (
                    invite.email,
                    DeliveryMessage(
                        schedule_id="invite",
                        asset={},
                        subject=f"{sender} invited you to {title}",
                        text=invite_message(sender, title, url, invite.note, True),
                        html=None,
                        recipients=[Recipient(user=invite.email, email=invite.email)],
                        reason="invite",
                        url=url,
                    ),
                )
            )
        pn.state.execute(partial(self._deliver, messages, pn.state.curdoc))

    async def _deliver(self, messages: list[tuple[str, t.Any]], doc: t.Any = None) -> list[str]:
        from panel_flowdash.delivery import SMTPDelivery, send as deliver

        hook = SMTPDelivery(self._smtp())
        failed = []
        for email, message in messages:
            try:
                await deliver(hook, message)
            except Exception as exc:
                logger.error("Invite to %s wasn't sent: %s", email, error_text(exc))
                failed.append(email)
        if failed:
            call_locked(
                doc,
                partial(self._show_error, "Some invites weren't sent to: " + ", ".join(failed)),
            )
        return failed

    # ------------------------------------------------------------------
    # Table actions
    # ------------------------------------------------------------------

    def _on_invite_action(self, invite_id: str, action: str):
        if not self._guard():
            return
        directory = self.directory()
        invite = directory.get_invite(invite_id) if directory is not None else None
        if invite is None:
            self._render()
            return
        if action == "remove":
            self.remove_invite(invite_id)
        elif action == "link":
            self.open_links([invite])
        elif action == "resend":
            self._send([invite])
            self._audit("resend invite", invite.email)

    def _on_person_action(self, user: str, action: str):
        if not self._guard():
            return
        if action in (users.ADMIN, users.MEMBER):
            self.set_role(user, action)
        elif action == "revoke":
            self.open_revoke(user)
        elif action == "restore":
            self.restore(user)
        elif action == "remove":
            self.remove(user)
        elif action == "unfile":
            self.remove_from_file(user)
        elif action == "audit":
            self._show_activity(user)

    def _on_person_edit(self, user: str, key: str, value: t.Any):
        if not self._guard():
            return
        if key == "groups":
            self.set_groups(user, value)
        elif key == "assistant":
            self.set_assistant(user, bool(value))

    def _show_activity(self, user: str):
        app = self._app
        if app is None:
            return
        page = getattr(app, "_admin_page", None)
        if page is not None:
            try:
                page.view("audit").person = user
            except Exception:
                pass
        app._show_admin_section("audit")

    # ------------------------------------------------------------------
    # Dialogs
    # ------------------------------------------------------------------

    def _open(self, dialog: pmui.Dialog):
        self._dialog_slot[:] = [dialog]
        dialog.open = True

    def _close(self):
        for dialog in self._dialog_slot:
            dialog.open = False

    def open_invite(self) -> InviteDialog | None:
        """Open the Invite people dialog."""
        if not self._guard():
            return None
        dialog = InviteDialog(self)
        self._open(dialog.dialog)
        return dialog

    def open_links(
        self, invites: list[users.Invite], note: str | None = None
    ) -> pmui.Dialog | None:
        """Open the dialog listing *invites*' links to copy."""
        if not self._guard():
            return None
        prefix = self._prefix()
        rows = []
        for invite in invites:
            rows.append(
                pn.Row(
                    pmui.Typography(invite.email, margin=0, sx={"flex": "1 1 auto"}),
                    cell(
                        chip("Admin" if invite.role == users.ADMIN else "Member"),
                        sizing_mode=None,
                    ),
                    _copy_button(invite_url(invite.id, prefix)),
                    margin=0,
                    sizing_mode="stretch_width",
                    styles={
                        "align-items": "center",
                        "gap": "16px",
                        "padding": "8px 0",
                        "border-bottom": "1px solid var(--mui-palette-divider)",
                    },
                    css_classes=["flowdash-users-link-row"],
                )
            )
        message = invite_message(self._actor_name(), self._title(), invite_url(None, prefix), note)
        text = pmui.TextAreaInput(
            label="Or copy one message for everyone",
            value=message,
            disabled=True,
            rows=4,
            sizing_mode="stretch_width",
        )
        done = primary_button("Done", on_click=lambda _e: self._close())
        count = len(invites)
        dialog = make_dialog(
            pmui.Typography(
                "Send each person their link. The link explains who invited them and opens the "
                "sign-in; it isn't a password, so forwarding it lets no one else in.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=0,
            ),
            *rows,
            text,
            caption("You can copy any link again from Pending invites."),
            title=f"{count} invite{'' if count == 1 else 's'} ready",
            primary=done,
            extra=[_copy_button(message, label="Copy message", variant="outlined")],
            focus=False,
            css_classes=["flowdash-users-links-dialog"],
        )
        self._open(dialog)
        return dialog

    def open_access(self) -> AccessDialog | None:
        """Open the Who can sign in dialog."""
        if not self._guard() or self.settings() is None:
            return None
        dialog = AccessDialog(self)
        self._open(dialog.dialog)
        return dialog

    def open_revoke(self, email: str) -> RevokeDialog | None:
        """Open the confirmation for revoking *email*'s access."""
        if not self._guard():
            return None
        dialog = RevokeDialog(self, email)
        self._open(dialog.dialog)
        return dialog

    def __panel__(self):
        """Render the section."""
        return self._layout


def _email_chips(emails: list[str], has_access: set[str]) -> str:
    chips = []
    for email in emails:
        if not users.is_email(email):
            chips.append(
                f'<span class="chip error" title="Not an email address">{esc(email)}</span>'
            )
        elif email in has_access:
            chips.append(
                f'<span class="chip warning" title="Already has access">{esc(email)} · has access</span>'
            )
        else:
            chips.append(f'<span class="chip">{esc(email)}</span>')
    return " ".join(chips)


class InviteDialog:
    """The Invite people dialog: addresses, role, groups and an optional note."""

    def __init__(self, section: UsersAdmin):
        self.section = section
        people = section.people()
        self._has_access = {
            name
            for name, p in people.items()
            if p["role"] is not None and (p["member"] or p["locked"])
        }
        self.emails = pmui.TextAreaInput(
            label="Email addresses",
            placeholder="ada@example.com, grace@example.org",
            rows=3,
            sizing_mode="stretch_width",
            css_classes=["flowdash-users-emails"],
        )
        self.preview = cell("", css_classes=["flowdash-users-email-chips"])
        self.role = pmui.RadioButtonGroup(
            options={"Member": users.MEMBER, "Admin": users.ADMIN},
            value=users.MEMBER,
            margin=0,
            css_classes=["flowdash-users-role"],
        )
        self.groups = pmui.MultiChoice(
            label="Groups",
            options=section._known_groups(),
            value=[],
            placeholder="Add a group",
            sizing_mode="stretch_width",
            margin=0,
        )
        self.note = pmui.TextAreaInput(
            label="Note (optional)", rows=2, sizing_mode="stretch_width"
        )
        smtp = section._smtp() is not None
        info = pmui.Alert(
            object=(
                "Email isn't set up for this app, so you'll get a link per person to send "
                "yourself. Set up email under Admin → Schedules."
            ),
            severity="info",
            visible=not smtp,
            sizing_mode="stretch_width",
            margin=0,
        )
        self.submit = primary_button(
            "Create invites and copy links", disabled=True, css_classes=["flowdash-users-create"]
        )
        self.submit.on_click(lambda _e: self.create())
        self._smtp = smtp
        self.emails.param.watch(self._update, "value_input")
        self.emails.param.watch(self._update, "value")
        self.dialog = make_dialog(
            pmui.Typography(
                f"They {sign_in_with()} as that address. The first sign-in uses up the invite.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=0,
            ),
            self.emails,
            self.preview,
            caption("Paste a list: commas, spaces and new lines split it. Matching ignores case."),
            pn.Row(
                pn.Column(pmui.Typography("Role", variant="body2", margin=0), self.role, margin=0),
                self.groups,
                margin=0,
                sizing_mode="stretch_width",
                styles={"gap": "24px", "align-items": "flex-end"},
            ),
            caption(
                "Members open what's shared with them and ask questions. Admins also open Admin. "
                "Groups are the ones used in Permissions and AI."
            ),
            self.note,
            info,
            title="Invite people",
            primary=self.submit,
            cancel=cancel_button(on_click=lambda _e: section._close()),
            submit=False,
            gap=12,
            css_classes=["flowdash-users-invite-dialog"],
        )

    def addresses(self) -> list[str]:
        """Return the addresses typed or pasted, as `users.split_emails` reads them."""
        return users.split_emails(self.emails.value_input or self.emails.value or "")

    def _update(self, _event=None):
        addresses = self.addresses()
        self.preview.object = f'<div class="k">{_email_chips(addresses, self._has_access)}</div>'
        count = sum(1 for a in addresses if users.is_email(a) and a not in self._has_access)
        noun = f"{count} invite{'' if count == 1 else 's'}"
        self.submit.label = f"Send {noun}" if self._smtp else f"Create {noun} and copy links"
        self.submit.disabled = count == 0

    def create(self) -> list[users.Invite]:
        """Make the invites and show their links (or send them, with email set up)."""
        made, _skipped = self.section.invite(
            [a for a in self.addresses() if users.is_email(a)],
            self.role.value,
            self.groups.value,
            self.note.value or None,
        )
        if not made:
            return []
        if self._smtp:
            self.section._close()
        else:
            self.section.open_links(made, self.note.value or None)
        return made


class FilePersonDialog:
    """Add someone the project file names by user name, e.g. ``local:ana``, with their groups."""

    def __init__(self, section: UsersAdmin):
        self.section = section
        self.principal = pmui.TextInput(
            label="User name",
            placeholder="local:ana or a sign-in login",
            sizing_mode="stretch_width",
            css_classes=["flowdash-users-principal"],
        )
        self.groups = pmui.MultiChoice(
            label="Groups",
            options=section._known_groups(),
            value=[],
            placeholder="Add a group",
            sizing_mode="stretch_width",
            margin=0,
        )
        save = primary_button("Add", css_classes=["flowdash-users-add-file-save"])
        save.on_click(lambda _e: self.save())
        self.dialog = make_dialog(
            pmui.Typography(
                "For accounts without an email, such as a local user. This sets their groups "
                "in the project file; it doesn't let anyone in. Invite people by email instead.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=0,
            ),
            self.principal,
            self.groups,
            title="Add by user name",
            primary=save,
            cancel=cancel_button(on_click=lambda _e: section._close()),
            gap=12,
            css_classes=["flowdash-users-add-file-dialog"],
        )

    def save(self) -> bool:
        if self.section.add_file_person(self.principal.value, self.groups.value):
            self.section._close()
            return True
        if users.is_email((self.principal.value or "").strip()):
            self.section._show_error("That's an email address: invite them instead.")
        return False


class AccessDialog:
    """The Who can sign in dialog: the access mode, its domains and the contact for the refused."""

    def __init__(self, section: UsersAdmin):
        self.section = section
        settings = section.settings()
        locked = settings.locked
        where = "Set in the project file"
        self.mode = pmui.RadioBoxGroup(
            options={label: mode for mode, label in users.MODES.items()},
            value=settings.mode,
            inline=False,
            disabled="mode" in locked,
            margin=0,
            css_classes=["flowdash-users-mode-choice"],
        )
        self.help = caption("")
        self.domains = pmui.TextInput(
            label="Domains",
            placeholder="example.com, example.org",
            value=", ".join(settings.domains),
            disabled="domains" in locked,
            sizing_mode="stretch_width",
            css_classes=["flowdash-users-domains"],
        )
        self.warning = pmui.Alert(
            object=(
                "Anyone with an account will get in and see every dashboard, report and data "
                'source shared with everyone. Check Permissions → "Without sharing rules" '
                "before you save."
            ),
            severity="warning",
            sizing_mode="stretch_width",
            margin=0,
        )
        self.contact = pmui.TextInput(
            label="Contact for people who are refused",
            placeholder="Ada Lovelace <ada@example.com>",
            value=settings.contact,
            disabled="contact" in locked,
            sizing_mode="stretch_width",
        )
        notes = []
        if locked:
            notes.append(caption(f"{where}: {', '.join(sorted(locked))}."))
        if not section._signed_in():
            notes.append(
                pmui.Alert(
                    object=(
                        "Sign-in isn't set up for this server, so everyone is the same account. "
                        "These settings apply once it is (see the docs on signing in)."
                    ),
                    severity="info",
                    sizing_mode="stretch_width",
                    margin=0,
                )
            )
        save = primary_button("Save", css_classes=["flowdash-users-save-mode"])
        save.on_click(lambda _e: self.save())
        self.mode.param.watch(self._update, "value")
        self._update()
        self.dialog = make_dialog(
            pmui.Typography(
                "Everyone signs in first; this decides who gets in. Admins always do.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=0,
            ),
            self.mode,
            self.help,
            self.domains,
            self.warning,
            self.contact,
            caption('Shown on the "not invited" page. Defaults to the first admin.'),
            *notes,
            title="Who can sign in",
            primary=save,
            cancel=cancel_button(on_click=lambda _e: section._close()),
            gap=12,
            css_classes=["flowdash-users-access-dialog"],
        )

    def _update(self, _event=None):
        mode = self.mode.value
        self.help.object = _MODE_HELP.get(mode, "")
        self.domains.visible = mode == users.DOMAINS
        self.warning.visible = mode == users.SIGNED_IN

    def save(self) -> bool:
        """Save the choices and close."""
        domains = [
            d
            for d in (
                p.strip()
                for p in (self.domains.value_input or self.domains.value or "")
                .replace(";", ",")
                .split(",")
            )
            if d
        ]
        bad = [d for d in domains if not users.is_domain(d)]
        if bad and self.mode.value == users.DOMAINS:
            self.domains.param.update(error_state=True)
            return False
        saved = self.section.save_access(
            self.mode.value, domains, self.contact.value_input or self.contact.value or ""
        )
        if saved:
            self.section._close()
        return saved


class RevokeDialog:
    """The confirmation of revoking someone's access, with what happens to their dashboards."""

    def __init__(self, section: UsersAdmin, email: str):
        self.section = section
        self.email = email
        person = section.people().get(email) or {}
        name = person.get("name") or email
        owned = {DASHBOARD_KIND: 0, REPORT_KIND: 0, CHAT_KIND: 0}
        owners = {email, person.get("principal") or email}
        app = section._app
        if app is not None:
            for kind in owned:
                try:
                    owned[kind] = sum(1 for m in app.store.all_assets(kind) if m.owner in owners)
                except Exception:
                    pass
        first = html.escape(str(name).split(" ")[0])
        title = html.escape(section._title())
        dashboards = owned[DASHBOARD_KIND] + owned[REPORT_KIND]
        chats = owned[CHAT_KIND]
        self.ownership = pmui.RadioBoxGroup(
            options={f"Keep them under {name}'s name": "keep", "Make me the owner": "take"},
            value="keep",
            inline=False,
            margin=0,
            css_classes=["flowdash-users-ownership"],
        )
        revoke = primary_button(
            "Revoke access", destructive=True, css_classes=["flowdash-users-revoke"]
        )
        revoke.on_click(lambda _e: self.confirm())
        self.dialog = make_dialog(
            cell(
                f"<p>{html.escape(email)} won't be able to sign in to {title}.</p>"
                f'<p>Open sessions end at {first}\'s next navigation or change they make, or within about 15 seconds when idle; they see the "no access" page. '
                "Unsaved edits in open tabs are lost.</p>"
                f"<p>{first} owns <strong>{dashboards} dashboard{'' if dashboards == 1 else 's'} "
                f"and reports</strong> and <strong>{chats} chat{'' if chats == 1 else 's'}</strong>. "
                "Nothing is deleted. Dashboards shared with others keep working; private chats "
                "stay private.</p>"
            ),
            pmui.Typography("Their dashboards and reports", variant="body2", margin=0),
            self.ownership,
            caption("Logged in Audit. You can restore access later."),
            title=f"Revoke access for {name}?",
            primary=revoke,
            cancel=cancel_button(on_click=lambda _e: section._close()),
            focus=False,
            css_classes=["flowdash-users-revoke-dialog"],
        )

    def confirm(self) -> bool:
        """Revoke the access and close."""
        done = self.section.revoke(self.email, take_ownership=self.ownership.value == "take")
        self.section._close()
        return done


def users_admin(project: Project, editable: bool) -> UsersAdmin:
    """Build the Users section of the admin view."""
    return UsersAdmin(project, editable)


USERS_SECTION = replace(sections()[users.USERS_SECTION], settings_view=users_admin)
register_section(USERS_SECTION)
