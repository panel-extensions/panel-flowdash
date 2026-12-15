"""The Users section of the admin view: who may sign in, their roles and groups, and invites.

It shows the access mode with a Change button, the pending invites and
everyone in the user directory, and saves each change at once to the
directory (see :mod:`panel_flowdash.users`), logged in the audit log. The
admins the project file or ``FLOWDASH_ADMINS`` names, and those an admin
group given outside Users makes admin, show locked: they can't be demoted
or revoked here. A member made admin here opens Admin like any other
admin; what they may do with each dashboard is up to its own sharing rules
and the permissions, where the groups given here count like any other.

Every change checks again that this session is still an admin, so someone
demoted meanwhile can't finish one from a page they still have open.
"""

from __future__ import annotations

import html
import json
import logging
import typing as t
from dataclasses import replace

import panel as pn
from panel.viewable import Viewer

from panel_flowdash import users
from panel_flowdash.admin.access import admin_names
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import caption, cell, chip, esc, heading, toolbar
from panel_flowdash.admin.permissions import _AVATAR_COLORS
from panel_flowdash.admin.sections import project_admins
from panel_flowdash.project import Project, register_section, sections
from panel_flowdash.ui.access_page import provider_name
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.launcher import relative_time

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

SAVE_FAILED = "The change wasn't saved. See the server log."

CHANGED_MEANWHILE = (
    "Who can sign in was changed meanwhile, so nothing was saved. Open Change again to see it."
)

AUDIT_FAILED = "The change was saved but couldn't be written to the audit log. See the server log."

INVITE_COLUMNS = [
    {"key": "person", "label": "Invite", "width": "2.4fr", "kind": "person"},
    {"key": "role", "label": "Role", "width": "0.8fr", "kind": "chip"},
    {"key": "groups", "label": "Groups", "width": "1.6fr", "kind": "chip"},
    {"key": "link", "label": "", "width": "40px", "kind": "button", "sortable": False},
    {"key": "remove", "label": "", "width": "40px", "kind": "button", "sortable": False},
]

PEOPLE_COLUMNS = [
    {"key": "person", "label": "Person", "width": "2.2fr", "kind": "person"},
    {"key": "role", "label": "Role", "width": "1fr", "kind": "chip"},
    {"key": "groups", "label": "Groups", "width": "2fr", "kind": "tags"},
    {"key": "seen", "label": "Last seen", "width": "1fr", "kind": "date"},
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


def age(when) -> str:
    """Say how long ago *when* was, e.g. "5 hours ago"."""
    return relative_time(when) or ""


def _seen(when) -> dict[str, t.Any]:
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


def _role_chip(
    role: str | None, locked: str | None = None, visitor: bool = False, via: str | None = None
) -> t.Any:
    if role is None:
        return {"label": "Revoked", "tone": "outlined"}
    if visitor:
        return {
            "label": "Visitor",
            "title": "Let in by the access mode, not invited: invite them to keep access "
            "when it is limited",
        }
    label = {"label": "Admin" if role == users.ADMIN else "Member"}
    if role == users.ADMIN:
        label["tone"] = "primary"
    if via and not locked:
        label["title"] = via
    if locked:
        return [{**label, "title": locked}, {"lock": "", "title": locked}]
    return label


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
    return f"sign in with {provider_name()}" if pn.config.oauth_provider else "sign in"


def invite_message(inviter: str, title: str, url: str, note: str | None = None) -> str:
    """Return the text of an invite: who invites whom where, and how to get in."""
    text = (
        f"{inviter} invited you to {title}. Open {url} and {sign_in_with()} using the "
        "address this was sent to."
    )
    if note:
        text += f"\n\n{note}"
    return text


def _copy_button(text: str, label: str = "Copy link", **params) -> pn.ui.Button:
    params.setdefault("variant", "text")
    button = pn.ui.Button(label=label, icon="content_copy", margin=0, **params)
    button.js_on_click(code=f"navigator.clipboard?.writeText({json.dumps(text)})")
    return button


class UsersAdmin(Viewer):
    """The admin view's Users section."""

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._unreachable = False
        self._audit_failed = False
        self._admin_groups: frozenset[str] = frozenset()
        self._alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._invite_button = pn.ui.Button(
            label="Invite people",
            icon="person_add",
            variant="contained",
            margin=0,
            css_classes=["flowdash-users-invite"],
            on_click=lambda _e: self.open_invite(),
        )
        #: Shown in the admin page's header, at the right of the section's title.
        self.header_actions = [self._invite_button]
        self._summary = cell("", stylesheets=[_SUMMARY_CSS], css_classes=["flowdash-users-mode"])
        self._change = pn.ui.Button(
            label="Change",
            variant="text",
            margin=0,
            css_classes=["flowdash-users-change-mode"],
            on_click=lambda _e: self.open_access(),
        )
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
            self._invites_heading,
            self._invites,
            self._people_heading,
            self._people,
            caption(
                "Admins named in the project file (general.admins), in FLOWDASH_ADMINS or in an "
                "admin group given outside Users show a lock: they can't be demoted or revoked "
                "here. Groups from the sign-in, the code or the project file can't be removed "
                "here either.",
                margin=(12, 0, 0, 0),
            ),
            self._dialog_slot,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-users-section"],
        )
        self.refresh()

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    def _allowed(self) -> bool:
        return self._app is not None and self._app._manages_users()

    def _actor(self) -> str | None:
        return self._app._identity.user if self._app is not None else None

    def _actor_name(self) -> str:
        if self._app is None:
            return "An admin"
        info = self._app._identity.user_info or {}
        return str(info.get("name") or self._app._identity.user)

    def directory(self, create: bool = False) -> users.UserDirectory | None:
        """Return the user directory, made on the first write when *create*.

        None, with the error shown, when it can't be opened.
        """
        if self._app is None:
            return None
        self._unreachable = False
        try:
            return self._app._user_directory(create=create)
        except users.DirectoryUnavailable:
            self._unreachable = True
            logger.exception("The user directory can't be reached")
            self._show_error(
                "The user directory can't be reached, so access can't be changed. "
                "See the server log."
            )
            return None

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
            return users.access_settings(users.users_section(self.project, strict=True), saved)
        except Exception:
            logger.exception("The access settings can't be read")
            self._unreachable = True
            self._show_error(
                "The access settings can't be read, so who can sign in is not shown. "
                "See the server log."
            )
            return None

    def _locked_admins(self) -> dict[str, str] | None:
        """Return the sign-in names of the admins named outside the directory, each with where.

        None when the project file can't be read.
        """
        try:
            file_admins = project_admins(self.project, fresh=True, strict=True)
        except Exception:
            logger.exception("The admins in the project file can't be read")
            return None
        locked: dict[str, str] = {}
        for name in admin_names(file_admins, True):
            locked[name] = "general.admins in the project file"
        for name in admin_names(users.env_admins(), True):
            locked.setdefault(name, "FLOWDASH_ADMINS")
        return locked

    @staticmethod
    def _named(person: users.Person, name: str) -> bool:
        """Whether the admin entry *name* names *person*, as the sign-in gate matches it.

        The gate matches the sign-in name (`access.entry_matches`); someone
        who never signed in is matched on their email.
        """
        if person.login:
            return name == person.login
        return users.is_email(name) and users.normalize_email(name) == person.email

    def _group_policy(
        self,
    ) -> tuple[frozenset[str], dict[str, frozenset[str]], dict[str, dict[str, t.Any]]] | None:
        """Return the admin groups and the groups given outside Users, as they are now.

        That is the admin groups and each user name's groups by the code and
        the project file's permissions, read strictly, and the record of
        visits, which keeps the groups each account's sign-in gave. None
        when the permissions can't be read: who is admin can't be told then.
        """
        app = self._app
        if app is None:
            return frozenset(), {}, {}
        try:
            config = app._fresh_auth_config()
        except Exception:
            logger.exception("The permissions can't be read")
            return None
        try:
            seen = app._usage_ledger().people()
        except Exception:
            logger.exception("The record of visits can't be read")
            return None
        return frozenset(config.admin_groups), dict(config.user_groups), seen

    def people(self) -> dict[str, dict[str, t.Any]] | None:
        """Return everyone in the directory and every locked admin, by email; None when unreadable."""
        directory = self.directory()
        if self._unreachable:
            return None
        found: list[users.Person] = []
        if directory is not None:
            try:
                found = directory.everyone()
            except Exception:
                logger.exception("The user directory can't be read")
                self._show_error("The user directory can't be read. See the server log.")
                return None
        locked = self._locked_admins()
        if locked is None:
            self._unreachable = True
            self._show_error("The project file's admins can't be read. See the server log.")
            return None
        policy = self._group_policy()
        if policy is None:
            self._unreachable = True
            self._show_error(
                "The permissions can't be read, so who the admin groups make admin isn't known. "
                "See the server log."
            )
            return None
        admin_groups, user_groups, seen = policy
        self._admin_groups = admin_groups
        unmatched = dict(locked)
        result: dict[str, dict[str, t.Any]] = {}
        for person in found:
            name = next((n for n in locked if self._named(person, n)), None)
            where = locked.get(name) if name is not None else None
            unmatched.pop(name, None)
            login = person.login or person.email
            visit = seen.get(login) or seen.get(person.email) or {}
            # Kept apart from the groups given here, so taking one away here never hides
            # the same group from the sign-in.
            provider = set(visit.get("provider_groups") or ())
            configured = set(user_groups.get(login, ())) | set(user_groups.get(person.email, ()))
            mine = set(person.groups)
            if where is None and provider & admin_groups:
                where = (
                    f"the admin group {', '.join(sorted(provider & admin_groups))} from the "
                    "sign-in; remove them from it there"
                )
            if where is None and configured & admin_groups:
                where = (
                    f"the admin group {', '.join(sorted(configured & admin_groups))} given in "
                    "the code or the project file's permissions"
                )
            member = person.role is not None and person.revoked_at is None
            via = None
            if where is None and member and person.role != users.ADMIN and mine & admin_groups:
                via = f"Admin through the group {', '.join(sorted(mine & admin_groups))}"
            # Let in by an open mode, with no membership: they need an invite once it is limited.
            visitor = where is None and person.role is None
            if where is not None or via is not None:
                role = users.ADMIN
            elif visitor:
                role = users.MEMBER
            else:
                role = person.role if person.revoked_at is None else None
            result[person.email] = {
                "name": person.name or person.email,
                "role": role,
                "locked": where,
                "via": via,
                "visitor": visitor,
                "member": member,
                "groups": sorted(mine),
                "fixed_groups": sorted((provider | configured) - mine),
                "last_seen": person.last_seen,
            }
        for name, where in unmatched.items():
            key = users.normalize_email(name) if users.is_email(name) else name
            result.setdefault(
                key,
                {
                    "name": name,
                    "role": users.ADMIN,
                    "locked": where,
                    "via": None,
                    "visitor": False,
                    "member": False,
                    "groups": [],
                    "fixed_groups": [],
                    "last_seen": None,
                },
            )
        return result

    @staticmethod
    def _keep_admins(people: dict[str, dict[str, t.Any]]) -> int:
        """Return how many directory admins must stay: one unless admins are named elsewhere."""
        return 0 if any(p["locked"] for p in people.values()) else 1

    @staticmethod
    def _has_access(people: dict[str, dict[str, t.Any]]) -> set[str]:
        """Return the emails of the members and admins, who need no invite."""
        return {e for e, p in people.items() if p["role"] is not None and not p["visitor"]}

    @staticmethod
    def _admin_count(people: dict[str, dict[str, t.Any]]) -> int:
        return sum(1 for p in people.values() if p["role"] == users.ADMIN)

    def _known_groups(
        self,
        directory: users.UserDirectory | None = None,
        people: dict[str, dict[str, t.Any]] | None = None,
    ) -> list[str]:
        """Return the group names to offer: those the app knows of, the admin groups and any given here."""
        if people is None:
            people = self.people()
            directory = self.directory() if people is not None else None
        groups: set[str] = set(self._admin_groups)
        if self._app is not None:
            groups |= set(self._app._known_groups())
        for person in (people or {}).values():
            groups |= set(person["groups"]) | set(person["fixed_groups"])
        if directory is not None:
            try:
                for invite in directory.invites():
                    groups |= set(invite.groups)
            except Exception:
                logger.exception("The invites' groups can't be read")
        return sorted(groups)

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
        self._render()

    def _render_summary(self, settings: users.AccessSettings | None):
        if settings is None:
            self._summary.object = (
                f'<div class="k">{_LOCK_ICON}<div><span class="mode">Who can sign in '
                "can't be read.</span> Only admins get in until it can.</div></div>"
            )
            return
        mode, rest = _MODE_SUMMARY[settings.mode]
        mode = mode.format(domains=", ".join(settings.domains) or "no domains yet")
        sign_in = (
            ""
            if pn.config.oauth_provider
            else '<span class="sep">·</span> Sign-in isn\'t set up, so this applies once it is'
        )
        self._summary.object = (
            f'<div class="k">{_LOCK_ICON}<div><span class="mode">{esc(mode)}</span> {esc(rest)} '
            f"{sign_in}</div></div>"
        )

    def _render(self):
        if not self._guard():
            return
        settings = self.settings()
        self._render_summary(settings)
        people = self.people() if settings is not None else None
        # Without the people, who keeps admin rights can't be told: nothing may change.
        self._change.disabled = self._invite_button.disabled = not self.editable or people is None
        directory = None if settings is None else self.directory()
        invites: list[users.Invite] = []
        if directory is not None:
            try:
                invites = directory.invites()
            except Exception:
                logger.exception("The invites can't be read")
                self._show_error("The invites can't be read. See the server log.")
        locked = not self.editable
        self._invites.object = [
            {
                "id": invite.id,
                "person": {
                    "name": invite.email,
                    "secondary": f"Invited by {invite.invited_by or 'an admin'} · "
                    f"{age(invite.created_at)}",
                    "color": "#90a4ae",
                },
                "role": _role_chip(invite.role),
                "groups": _chips(invite.groups),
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
            for invite in invites
        ]
        self._invites_heading.visible = self._invites.visible = bool(invites)
        self._invites_heading[0].object = f"Pending invites · {len(invites)}"

        people = people or {}
        admins = self._admin_count(people)
        known = self._known_groups(directory, people) if people else []
        rows = []
        ordered = sorted(
            people.items(), key=lambda item: (item[1]["role"] is None, item[1]["name"].lower())
        )
        for index, (email, person) in enumerate(ordered):
            revoked = person["role"] is None
            rows.append(
                {
                    "id": email,
                    "name": person["name"],
                    "person": {
                        "name": person["name"],
                        "secondary": email if person["name"] != email else None,
                        "color": "#bdbdbd"
                        if revoked
                        else _AVATAR_COLORS[index % len(_AVATAR_COLORS)],
                    },
                    "role": _role_chip(
                        person["role"], person["locked"], person["visitor"], person["via"]
                    ),
                    "groups": {
                        "fixed": person["fixed_groups"],
                        "value": person["groups"],
                        "options": sorted(set(known) | set(person["groups"])),
                        "placeholder": "+ Group",
                        # Groups are kept on a membership: someone let in by an open
                        # mode, or revoked, has none to keep them on.
                        "disabled": locked or not person["member"],
                    },
                    "seen": _seen(person["last_seen"]),
                    "menu": self._menu(person, admins, locked),
                }
            )
        self._people.object = rows
        self._people_heading[0].object = f"People · {len(rows)}"

    @staticmethod
    def _menu(person: dict[str, t.Any], admins: int, locked: bool) -> list:
        if locked or person["locked"]:
            return []
        if person["role"] is None:
            return [
                {
                    "label": "Restore access",
                    "icon": "settings_backup_restore",
                    "action": "restore",
                },
                {"label": "Remove from list", "icon": "delete_outline", "action": "remove"},
            ]
        last_admin = person["role"] == users.ADMIN and admins <= 1
        items = []
        if person["role"] == users.ADMIN and not person["via"]:
            # Someone admin through a group given here has no role to change: taking
            # the group away makes them a member.
            if not last_admin:
                items.append({"label": "Make member", "icon": "person", "action": "member"})
        elif person["role"] != users.ADMIN:
            items.append(
                {"label": "Make admin", "icon": "admin_panel_settings", "action": "admin"}
            )
        if not last_admin:
            items.append({"label": "Revoke access…", "icon": "person_remove", "action": "revoke"})
        return items

    # ------------------------------------------------------------------
    # Changes
    # ------------------------------------------------------------------

    def _audit(self, action: str, target: str | None, details: str | None = None):
        """Log a change already saved; a log that fails warns but doesn't make it look unsaved."""
        try:
            trail = self._app._audit_trail() if self._app is not None else None
        except Exception:
            logger.exception("The audit log can't be opened to log a change to users (%s)", action)
            trail = None
        if not users.record(trail, action, person=self._actor(), target=target, details=details):
            self._audit_failed = True

    def _write(self, work: t.Callable[[users.UserDirectory], t.Any]) -> t.Any:
        """Run *work* on the directory if this session is still an admin; refresh either way."""
        if not self._guard():
            return None
        if not self.editable:
            self._show_error("Only admins can manage users.")
            return None
        if self.settings() is None or self.people() is None:
            # Who may sign in, or who has access and admin rights, can't be read:
            # nothing is changed until it can.
            self._render()
            return None
        directory = self.directory(create=True)
        if directory is None:
            if not self._unreachable:
                self._show_error(
                    "There is nowhere to keep users: give the app a project directory or a "
                    "database (and install panel-flowdash[sql])."
                )
            return None
        self._audit_failed = False
        self._alert.visible = False
        try:
            return work(directory)
        except Exception:
            logger.exception("A change to users wasn't saved")
            self._show_error(SAVE_FAILED)
            return None
        finally:
            self._render()
            if self._audit_failed:
                self._show_error(AUDIT_FAILED)

    def _person(self, email: str) -> dict[str, t.Any] | None:
        """Return *email*'s entry if it may be changed here, else None."""
        people = self.people() if self.settings() is not None else None
        person = (people or {}).get(email)
        if person is None or person["locked"]:
            return None
        return person

    def set_role(self, email: str, role: str) -> bool:
        """Make *email* a member or an admin."""
        if not self._guard():
            return False
        people = self.people() if self.settings() is not None else None
        person = (people or {}).get(email)
        if person is None or person["locked"] or person["role"] is None:
            return False
        if (
            person["role"] == users.ADMIN
            and role != users.ADMIN
            and self._admin_count(people) <= 1
        ):
            self._show_error("The last admin can't be made a member.")
            return False
        before = person["role"]
        keep = self._keep_admins(people)

        def work(directory):
            directory.add_member(email, users.MEMBER)
            try:
                changed = directory.set_role(email, role, keep_admins=keep)
            except users.LastAdmin:
                self._show_error("The last admin can't be made a member.")
                return False
            if not changed:
                raise RuntimeError(f"{email} has no membership to change")
            self._audit("role", email, f"{before} → {role}")
            return True

        return bool(self._write(work))

    def set_groups(self, email: str, groups: t.Iterable[str]) -> bool:
        """Give the member *email* *groups* in the directory, in place of those given here.

        Groups the sign-in, the code or the project file give them stay as
        they are. The last admin can't lose the admin group that makes them
        one.
        """
        if not self._guard():
            return False
        people = self.people() if self.settings() is not None else None
        person = (people or {}).get(email)
        if person is None or not person["member"]:
            return False
        fixed = set(person["fixed_groups"])
        wanted = [g for g in users.clean_groups(groups) if g not in fixed]
        before = person["groups"]
        if wanted == before:
            return True
        admin_groups = self._admin_groups
        if (
            person["via"]
            and not set(wanted) & admin_groups
            and not person["locked"]
            and self._admin_count(people) <= 1
        ):
            self._show_error("The last admin can't lose the group that makes them admin.")
            self._render()
            return False

        def work(directory):
            if not directory.set_groups(email, wanted):
                raise RuntimeError(f"{email} has no membership to change")
            plus = [f"+ {g}" for g in wanted if g not in before]
            minus = [f"- {g}" for g in before if g not in wanted]
            self._audit("groups", email, " ".join(plus + minus))
            return True

        return bool(self._write(work))

    def revoke(self, email: str) -> bool:
        """Revoke *email*'s access; their dashboards and chats stay theirs."""
        if not self._guard():
            return False
        people = self.people() if self.settings() is not None else None
        person = (people or {}).get(email)
        if person is None or person["locked"] or person["role"] is None:
            return False
        if person["role"] == users.ADMIN and self._admin_count(people) <= 1:
            self._show_error("The last admin's access can't be revoked.")
            return False
        keep = self._keep_admins(people)

        def work(directory):
            try:
                directory.revoke(email, by=self._actor(), keep_admins=keep)
            except users.LastAdmin:
                self._show_error("The last admin's access can't be revoked.")
                return False
            self._audit("revoke", email)
            return True

        return bool(self._write(work))

    def restore(self, email: str) -> bool:
        """Give *email* their access back, with the role they had."""
        if self._person(email) is None:
            return False

        def work(directory):
            if not directory.restore(email):
                raise RuntimeError(f"{email} has no membership to restore")
            self._audit("restore", email)
            return True

        return bool(self._write(work))

    def remove(self, email: str) -> bool:
        """Drop the revoked *email* from the list; they stay refused until invited again."""
        person = self._person(email)
        if person is None or person["role"] is not None:
            return False

        def work(directory):
            if not directory.remove(email, by=self._actor()):
                self._show_error(f"{email} wasn't removed: their access was restored meanwhile.")
                return False
            self._audit("remove", email)
            return True

        return bool(self._write(work))

    def invite(
        self,
        emails: t.Iterable[str],
        role: str = users.MEMBER,
        note: str | None = None,
        groups: t.Iterable[str] = (),
    ) -> tuple[list[users.Invite], list[str]]:
        """Invite *emails* with *role* and *groups*; return the invites made and the addresses skipped as having access."""
        if not self._guard():
            return [], []
        people = self.people() if self.settings() is not None else None
        if people is None:
            self._render()
            return [], []
        has_access = self._has_access(people)
        skipped, wanted = [], []
        for email in dict.fromkeys(users.normalize_email(e) for e in emails):
            if not users.is_email(email):
                continue
            if email in has_access:
                skipped.append(email)
            else:
                wanted.append(email)
        if not wanted:
            return [], skipped

        def work(directory):
            made = directory.invite(wanted, role, groups, note=note, invited_by=self._actor_name())
            for invite in made:
                self._audit(
                    "invite",
                    invite.email,
                    " · ".join(p for p in (role, ", ".join(invite.groups)) if p),
                )
            return made

        return self._write(work) or [], skipped

    def remove_invite(self, invite_id: str) -> bool:
        """Remove a pending invite."""

        def work(directory):
            invite = directory.remove_invite(invite_id)
            if invite is not None:
                self._audit("remove invite", invite.email)
            return invite is not None

        return bool(self._write(work))

    def save_access(
        self,
        settings: users.AccessSettings,
        mode: str,
        domains: t.Iterable[str] = (),
        contact: str = "",
    ) -> bool:
        """Save the mode, domains and contact over *settings*, those the dialog was opened with.

        What the project file sets stays as it says. Nothing is saved when
        the settings can't be read again, or when they or what the project
        file locks changed since the dialog was opened: it would undo that
        change unseen.
        """
        current = self.settings()
        if current is None:
            return False
        if current != settings:
            self._show_error(CHANGED_MEANWHILE)
            self._render()
            return False
        values: dict[str, t.Any] = {}
        if "mode" not in settings.locked and mode in users.MODES:
            values["mode"] = mode
        if "domains" not in settings.locked:
            values["domains"] = [users.normalize_domain(d) for d in domains if users.is_domain(d)]
        if "contact" not in settings.locked:
            values["contact"] = contact.strip()

        expected = {
            name: getattr(settings, name)
            for name in ("mode", "domains", "contact")
            if name not in settings.locked
        }

        def work(directory):
            try:
                directory.set_access(by=self._actor(), expected=expected, **values)
            except users.AccessChanged:
                self._show_error(CHANGED_MEANWHILE)
                return False
            if values.get("mode") and values["mode"] != settings.mode:
                self._audit(
                    "mode",
                    None,
                    f"{users.MODES[settings.mode].lower()} → {users.MODES[values['mode']].lower()}",
                )
            elif (
                values.get("domains", list(settings.domains)) != list(settings.domains)
                or values.get("contact", settings.contact) != settings.contact
            ):
                self._audit("mode", None, "domains or contact changed")
            return True

        return bool(self._write(work))

    def _title(self) -> str:
        if self._app is None:
            return "FlowDash"
        return str(getattr(self._app, "title", None) or "FlowDash")

    def _prefix(self) -> str:
        gate = users.installed_gate()
        return gate.url_prefix if gate is not None else ""

    # ------------------------------------------------------------------
    # Table actions
    # ------------------------------------------------------------------

    def _on_invite_action(self, invite_id: str, action: str):
        if not self._guard():
            return
        directory = self.directory()
        try:
            invite = directory.get_invite(invite_id) if directory is not None else None
        except Exception:
            logger.exception("The invite can't be read")
            invite = None
        if invite is None or invite.consumed_at is not None:
            self._render()
            return
        if action == "remove":
            self.remove_invite(invite_id)
        elif action == "link":
            self.open_links([invite])

    def _on_person_edit(self, email: str, key: str, value: t.Any):
        if not self._guard():
            return
        if key == "groups" and not self.set_groups(email, value or ()):
            # Show the groups as they are, not as the refused edit left them.
            self._people.reset_edits()

    def _on_person_action(self, email: str, action: str):
        if not self._guard():
            return
        if action in (users.ADMIN, users.MEMBER):
            self.set_role(email, action)
        elif action == "revoke":
            self.open_revoke(email)
        elif action == "restore":
            self.restore(email)
        elif action == "remove":
            self.remove(email)

    # ------------------------------------------------------------------
    # Dialogs
    # ------------------------------------------------------------------

    def _open(self, dialog: pn.ui.Dialog):
        self._dialog_slot[:] = [dialog]
        dialog.open = True

    def _close(self):
        for dialog in self._dialog_slot:
            dialog.open = False

    def open_invite(self) -> InviteDialog | None:
        """Open the Invite people dialog."""
        if not self._guard() or not self.editable:
            return None
        people = self.people() if self.settings() is not None else None
        if people is None:
            self._render()
            return None
        dialog = InviteDialog(self, self._has_access(people), self._known_groups(people=people))
        self._open(dialog.dialog)
        return dialog

    def open_links(
        self, invites: list[users.Invite], note: str | None = None
    ) -> pn.ui.Dialog | None:
        """Open the dialog listing *invites*' links to copy."""
        if not self._guard():
            return None
        prefix = self._prefix()
        rows = [
            pn.Row(
                pn.ui.Typography(invite.email, margin=0, sx={"flex": "1 1 auto"}),
                cell(chip("Admin" if invite.role == users.ADMIN else "Member"), sizing_mode=None),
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
            for invite in invites
        ]
        message = invite_message(self._actor_name(), self._title(), invite_url(None, prefix), note)
        text = pn.ui.TextAreaInput(
            label="Or copy one message for everyone",
            value=message,
            disabled=True,
            rows=4,
            sizing_mode="stretch_width",
        )
        count = len(invites)
        dialog = make_dialog(
            pn.ui.Typography(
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
            primary=primary_button("Done", on_click=lambda _e: self._close()),
            extra=[_copy_button(message, label="Copy message", variant="outlined")],
            focus=False,
            css_classes=["flowdash-users-links-dialog"],
        )
        self._open(dialog)
        return dialog

    def open_access(self) -> AccessDialog | None:
        """Open the Who can sign in dialog, with the settings as they are now."""
        if not self._guard() or not self.editable:
            return None
        settings = self.settings()
        if settings is None or self.people() is None:
            self._render()
            return None
        dialog = AccessDialog(self, settings)
        self._open(dialog.dialog)
        return dialog

    def open_revoke(self, email: str) -> RevokeDialog | None:
        """Open the confirmation for revoking *email*'s access."""
        if not self._guard():
            return None
        person = self._person(email)
        if person is None:
            return None
        dialog = RevokeDialog(self, email, person["name"])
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

    def __init__(self, section: UsersAdmin, has_access: set[str], groups: list[str]):
        self.section = section
        self._has_access = has_access
        self.emails = pn.ui.TextAreaInput(
            label="Email addresses",
            placeholder="ada@example.com, grace@example.org",
            rows=3,
            sizing_mode="stretch_width",
            css_classes=["flowdash-users-emails"],
        )
        self.preview = cell("", css_classes=["flowdash-users-email-chips"])
        self.role = pn.ui.RadioButtonGroup(
            options={"Member": users.MEMBER, "Admin": users.ADMIN},
            value=users.MEMBER,
            margin=0,
            css_classes=["flowdash-users-role"],
        )
        self.groups = pn.ui.MultiChoice(
            label="Groups",
            options=groups,
            value=[],
            placeholder="Add a group",
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-users-groups"],
        )
        self.note = pn.ui.TextAreaInput(
            label="Note (optional)", rows=2, sizing_mode="stretch_width"
        )
        self.submit = primary_button(
            "Create invites and copy links", disabled=True, css_classes=["flowdash-users-create"]
        )
        self.submit.on_click(lambda _e: self.create())
        self.emails.param.watch(self._update, "value_input")
        self.emails.param.watch(self._update, "value")
        self.dialog = make_dialog(
            pn.ui.Typography(
                f"They {sign_in_with()} as that address. The first sign-in uses up the invite.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=0,
            ),
            self.emails,
            self.preview,
            caption("Paste a list: commas, spaces and new lines split it. Matching ignores case."),
            pn.Row(
                pn.Column(
                    pn.ui.Typography("Role", variant="body2", margin=0), self.role, margin=0
                ),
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
        self.submit.label = f"Create {count} invite{'' if count == 1 else 's'} and copy links"
        self.submit.disabled = count == 0

    def create(self) -> list[users.Invite]:
        """Make the invites and show their links."""
        made, _skipped = self.section.invite(
            [a for a in self.addresses() if users.is_email(a)],
            self.role.value,
            self.note.value or None,
            self.groups.value,
        )
        if made:
            self.section.open_links(made, self.note.value or None)
        return made


class AccessDialog:
    """The Who can sign in dialog: the access mode, its domains and the contact for the refused."""

    def __init__(self, section: UsersAdmin, settings: users.AccessSettings):
        self.section = section
        self.settings = settings
        locked = settings.locked
        self.mode = pn.ui.RadioBoxGroup(
            options={label: mode for mode, label in users.MODES.items()},
            value=settings.mode,
            inline=False,
            disabled="mode" in locked,
            margin=0,
            css_classes=["flowdash-users-mode-choice"],
        )
        self.help = caption("")
        self.domains = pn.ui.TextInput(
            label="Domains",
            placeholder="example.com, example.org",
            value=", ".join(settings.domains),
            disabled="domains" in locked,
            sizing_mode="stretch_width",
            css_classes=["flowdash-users-domains"],
        )
        self.warning = pn.ui.Alert(
            object=(
                "Anyone with an account will get in and see every dashboard, report and data "
                'source shared with everyone. Check Permissions → "Without sharing rules" '
                "before you save."
            ),
            severity="warning",
            sizing_mode="stretch_width",
            margin=0,
        )
        self.contact = pn.ui.TextInput(
            label="Contact for people who are refused",
            placeholder="Ada Lovelace <ada@example.com>",
            value=settings.contact,
            disabled="contact" in locked,
            sizing_mode="stretch_width",
        )
        notes = []
        if locked:
            notes.append(caption(f"Set in the project file: {', '.join(sorted(locked))}."))
        if not pn.config.oauth_provider:
            notes.append(
                pn.ui.Alert(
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
            pn.ui.Typography(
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
        text = self.domains.value_input or self.domains.value or ""
        domains = [d for d in (p.strip() for p in text.replace(";", ",").split(",")) if d]
        if self.mode.value == users.DOMAINS and any(not users.is_domain(d) for d in domains):
            self.domains.param.update(error_state=True)
            return False
        saved = self.section.save_access(
            self.settings,
            self.mode.value,
            domains,
            self.contact.value_input or self.contact.value or "",
        )
        if saved:
            self.section._close()
        return saved


class RevokeDialog:
    """The confirmation of revoking someone's access."""

    def __init__(self, section: UsersAdmin, email: str, name: str):
        self.section = section
        self.email = email
        first = html.escape(str(name).split(" ")[0])
        title = html.escape(section._title())
        revoke = primary_button(
            "Revoke access", destructive=True, css_classes=["flowdash-users-revoke"]
        )
        revoke.on_click(lambda _e: self.confirm())
        self.dialog = make_dialog(
            cell(
                f"<p>{html.escape(email)} won't be able to sign in to {title}. Their pending "
                "invites are withdrawn.</p>"
                f"<p>A page {first} already has open keeps working until it is reloaded or "
                'its connection drops; then they see the "no access" page.</p>'
                f"<p>Nothing of {first}'s is deleted: their dashboards, reports and chats stay "
                "theirs, and private chats stay private.</p>"
            ),
            caption("Logged in Audit. You can restore access later."),
            title=f"Revoke access for {name}?",
            primary=revoke,
            cancel=cancel_button(on_click=lambda _e: section._close()),
            focus=False,
            css_classes=["flowdash-users-revoke-dialog"],
        )

    def confirm(self) -> bool:
        """Revoke the access and close."""
        done = self.section.revoke(self.email)
        self.section._close()
        return done


def users_admin(project: Project, editable: bool) -> UsersAdmin:
    """Build the Users section of the admin view."""
    return UsersAdmin(project, editable)


USERS_SECTION = replace(sections()[users.USERS_SECTION], settings_view=users_admin)
register_section(USERS_SECTION)
