"""Who may sign in: the user directory, invites, the access mode and the sign-in decision.

With sign-in (Panel's OAuth, e.g. Google), any account the provider accepts
gets in unless the project limits it. The ``users`` section of the project
file, or Admin → Users, picks the access mode:

- ``signed_in``: anyone who signs in, as before;
- ``invited``: only the people invited in Admin → Users;
- ``domains``: anyone with an email at the given domains, plus anyone invited.

Admins always get in: those the project file names (``general.admins``), the
members of its admin groups and the server admins of ``FLOWDASH_ADMINS``, so
the first sign-in of a new deployment works with an empty directory::

    users:
      access: invited
      contact: Philipp Rudiger <philipp@example.com>
      url: postgresql+psycopg://...   # optional; defaults to the project's database

The directory keeps people, their membership of this project (role, groups,
revoked) and the invites in the project's database, or in
``.flowdash/users.db`` without one, so every process and host sees them.
People are global and memberships, invites and the access settings carry a
workspace key (``"default"``), so a server serving several projects later
can share one directory. Values the project file sets win over those saved
from Admin, which shows them locked.

The decision runs in Panel's ``authorize_callback`` for every page and
websocket (see `AccessGate`), so someone not let in sees the app's "not
invited" page and no part of the app. An invite is matched on the signed-in
email, ignoring case, and the first sign-in uses it up; an invite link only
explains and pre-fills, the sign-in is the credential.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import logging
import os
import re
import secrets
import threading
import typing as t
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from panel_flowdash.project import SectionError, register_section

if t.TYPE_CHECKING:
    from panel_flowdash.audit import AuditTrail
    from panel_flowdash.sql_store import Database

logger = logging.getLogger(__name__)

#: The workspace of a server serving one project.
WORKSPACE = "default"

MEMBER = "member"
ADMIN = "admin"
ROLES = (MEMBER, ADMIN)

SIGNED_IN = "signed_in"
INVITED = "invited"
DOMAINS = "domains"

#: The access modes, with how Admin names them.
MODES = {
    INVITED: "Invited people only",
    DOMAINS: "Anyone with an email at these domains",
    SIGNED_IN: "Anyone who signs in",
}

#: The project file section with the access settings.
USERS_SECTION = "users"

#: The environment variable naming the user directory's database.
USERS_DATABASE_ENV = "FLOWDASH_USERS_DATABASE_URL"

#: The environment variable naming the server admins, e.g. ``philipp@example.com``.
ADMINS_ENV = "FLOWDASH_ADMINS"

#: Where the directory is kept without a database, under the project directory.
USERS_FILE = Path(".flowdash") / "users.db"

#: The audit log's kind for sign-in and user management.
AUDIT_KIND = "access"

#: How often a person's last visit is written, at most, in seconds.
SEEN_INTERVAL = 60

_EMAIL = re.compile(r"^[^@\s,;<>()\"']+@[^@\s,;<>()\"']+\.[^@\s,;<>()\"'.]{2,}$")
_ANGLE = re.compile(r"<([^<>]+)>")
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _utc(value: t.Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value)
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def normalize_email(value: t.Any) -> str:
    """Return *value* as the directory keys an email: trimmed and in lower case."""
    return str(value or "").strip().lower()


def is_email(value: t.Any) -> bool:
    """Whether *value* looks like an email address."""
    return bool(_EMAIL.match(normalize_email(value)))


def email_domain(email: t.Any) -> str:
    """Return the domain of *email*, in lower case."""
    return normalize_email(email).rpartition("@")[2]


def normalize_domain(value: t.Any) -> str:
    """Return a domain as typed (``@Example.com``) as the directory compares it (``example.com``)."""
    return str(value or "").strip().lstrip("@").strip().lower()


def is_domain(value: t.Any) -> bool:
    """Whether *value* looks like a domain name."""
    return bool(_DOMAIN.match(normalize_domain(value)))


def split_emails(text: str) -> list[str]:
    """Split a pasted list of addresses on commas, semicolons, spaces and new lines.

    ``Name <ada@example.com>`` gives the address in the brackets and words
    without an ``@`` are skipped. Repeats are dropped, ignoring case, and
    what has an ``@`` but is not an address is kept as typed, so the caller
    can point it out.
    """
    text = _ANGLE.sub(lambda m: f" {m.group(1)} ", str(text or ""))
    found: dict[str, str] = {}
    for part in re.split(r"[\s,;]+", text):
        part = part.strip().strip("<>\"'")
        if "@" not in part:
            continue
        value = normalize_email(part) if is_email(part) else part
        found.setdefault(value.lower(), value)
    return list(found.values())


def env_admins(environ: Mapping[str, str] | None = None) -> list[str]:
    """Return the server admins ``FLOWDASH_ADMINS`` names, as ``general.admins`` entries.

    Entries are separated by commas or spaces; one without a prefix is a
    signed-in user (``auth:``).
    """
    env = os.environ if environ is None else environ
    entries = []
    for part in re.split(r"[\s,]+", env.get(ADMINS_ENV, "")):
        part = part.strip()
        if not part:
            continue
        lowered = part.lower()
        entries.append(part if lowered.startswith(("auth:", "local:")) else f"auth:{part}")
    return entries


# ---------------------------------------------------------------------------
# The project file section
# ---------------------------------------------------------------------------

_KEYS = ("access", "domains", "contact", "url", "prefix")

SCHEMA: dict[str, t.Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "access": {
            "type": "string",
            "enum": list(MODES),
            "description": (
                "Who may sign in: `signed_in` (anyone the sign-in provider accepts), "
                "`invited` (only people invited in Admin → Users) or `domains` (anyone with "
                "an email at `domains`, plus anyone invited). Admins always may."
            ),
        },
        "domains": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The email domains `access: domains` lets in, e.g. `[example.com]`.",
        },
        "contact": {
            "type": "string",
            "description": 'Who the "not invited" page tells people to ask; defaults to the first admin.',
        },
        "url": {
            "type": "string",
            "description": (
                "The SQLAlchemy URL of the database keeping the user directory; defaults to "
                "`FLOWDASH_USERS_DATABASE_URL`, then the project's database, then "
                "`.flowdash/users.db`."
            ),
        },
        "prefix": {"type": "string", "description": "Starts the name of the directory's tables."},
    },
}


def _load(section) -> dict[str, t.Any]:
    value = section.value
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SectionError("`users` is a mapping, e.g. `access: invited`.")
    for key, item in value.items():
        if key not in _KEYS:
            raise SectionError(
                f"Unknown setting {key!r}; known: {', '.join(f'`{k}`' for k in _KEYS)}.",
                (key,),
                True,
            )
        if key == "access" and item not in MODES:
            raise SectionError(f"`access` is one of {', '.join(f'`{m}`' for m in MODES)}.", (key,))
        if key == "domains":
            if not isinstance(item, list) or not all(is_domain(d) for d in item):
                raise SectionError("`domains` is a list of domains, e.g. `[example.com]`.", (key,))
        elif key != "access" and (not isinstance(item, str) or not item):
            raise SectionError(f"`{key}` is text.", (key,))
    return dict(value)


USERS = register_section(
    USERS_SECTION,
    _load,
    title="Users",
    icon="group",
    description="Who can sign in and what they can do. Changes apply at once and go to the audit log.",
    group="App",
    schema=SCHEMA,
)


# ---------------------------------------------------------------------------
# The directory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Person:
    """Someone who signed in or was let in, and their membership of the workspace."""

    id: str
    email: str
    name: str | None = None
    last_seen: dt.datetime | None = None
    disabled_at: dt.datetime | None = None
    role: str | None = None
    groups: tuple[str, ...] = ()
    invited_by: str | None = None
    created_at: dt.datetime | None = None
    revoked_at: dt.datetime | None = None
    revoked_by: str | None = None

    @property
    def active(self) -> bool:
        """Whether the person is a member whose access was not revoked."""
        return self.role is not None and self.revoked_at is None and self.disabled_at is None


@dataclass(frozen=True)
class Invite:
    """An invite of an email address to the workspace, with the role and groups it gives."""

    id: str
    email: str
    workspace: str = WORKSPACE
    role: str = MEMBER
    groups: tuple[str, ...] = ()
    note: str | None = None
    invited_by: str | None = None
    created_at: dt.datetime | None = None
    consumed_at: dt.datetime | None = None
    consumed_by: str | None = None


@dataclass(frozen=True)
class AccessSettings:
    """Who may sign in to the workspace, and who the refused should ask.

    *locked* names the settings the project file sets, which Admin shows
    but cannot change.
    """

    mode: str = SIGNED_IN
    domains: tuple[str, ...] = ()
    contact: str = ""
    locked: frozenset[str] = field(default_factory=frozenset)


def _groups(value: t.Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = json.loads(value or "[]")
    return tuple(sorted(dict.fromkeys(str(g).strip() for g in (value or ()) if str(g).strip())))


class UserDirectory:
    """The people, memberships, invites and access settings of one workspace, in a database.

    *db* is a :class:`panel_flowdash.sql_store.Database`; every process and
    host using the same database sees the same directory.
    """

    def __init__(self, db: Database, workspace: str = WORKSPACE):
        self.db = db
        self.workspace = workspace
        self._users = db.tables["users"]
        self._members = db.tables["memberships"]
        self._invites = db.tables["invites"]
        self._access = db.tables["access"]

    def __repr__(self) -> str:  # noqa: D105
        return f"UserDirectory({self.db}, workspace={self.workspace!r})"

    # -- people ------------------------------------------------------------

    def _person(self, row: t.Any) -> Person:
        return Person(
            id=row.id,
            email=row.email,
            name=row.name,
            last_seen=_utc(row.last_seen_at),
            disabled_at=_utc(row.disabled_at),
            role=row.role,
            groups=_groups(row.groups_json) if row.role is not None else (),
            invited_by=row.invited_by,
            created_at=_utc(row.member_since),
            revoked_at=_utc(row.revoked_at),
            revoked_by=row.revoked_by,
        )

    def _people_query(self):
        import sqlalchemy as sa

        users, members = self._users, self._members
        join = users.outerjoin(
            members,
            sa.and_(members.c.user_id == users.c.id, members.c.workspace == self.workspace),
        )
        return sa.select(
            users.c.id,
            users.c.email,
            users.c.name,
            users.c.last_seen_at,
            users.c.disabled_at,
            members.c.role,
            members.c.groups_json,
            members.c.invited_by,
            members.c.created_at.label("member_since"),
            members.c.revoked_at,
            members.c.revoked_by,
        ).select_from(join)

    def people(self) -> list[Person]:
        """Return the workspace's members, revoked ones included."""
        query = self._people_query().where(self._members.c.role.is_not(None))
        rows = self.db.run(lambda conn: conn.execute(query).all(), write=False)
        return [self._person(row) for row in rows]

    def person(self, email: str) -> Person | None:
        """Return the person signed in as *email*, with their membership if any, or None."""
        query = self._people_query().where(self._users.c.email == normalize_email(email))
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        return self._person(row) if row is not None else None

    def _user_id(self, conn, email: str, **values: t.Any) -> str:
        """Return the id of the user *email*, adding them if new and updating *values* given."""
        import sqlalchemy as sa

        users = self._users
        email = normalize_email(email)
        row = conn.execute(sa.select(users.c.id).where(users.c.email == email)).first()
        values = {k: v for k, v in values.items() if v is not None}
        if row is None:
            user_id = str(uuid.uuid4())
            conn.execute(
                sa.insert(users).values(id=user_id, email=email, created_at=_now(), **values)
            )
            return user_id
        if values:
            conn.execute(sa.update(users).where(users.c.id == row.id).values(**values))
        return row.id

    def see(
        self,
        email: str,
        *,
        name: str | None = None,
        provider: str | None = None,
        subject: str | None = None,
    ) -> None:
        """Note that *email* signed in now, adding them to the directory if new.

        The visit is written at most every `SEEN_INTERVAL` seconds per person.
        """
        now = _now()
        person = self.person(email)
        if person is not None and person.last_seen is not None:
            if (now - person.last_seen).total_seconds() < SEEN_INTERVAL and (
                not name or name == person.name
            ):
                return
        self.db.run(
            lambda conn: self._user_id(
                conn, email, name=name, provider=provider, subject=subject, last_seen_at=now
            )
        )

    def add_member(
        self,
        email: str,
        role: str = MEMBER,
        groups: Iterable[str] = (),
        *,
        invited_by: str | None = None,
        name: str | None = None,
    ) -> None:
        """Make *email* a member with *role*, unless they are one already (revoked or not)."""
        import sqlalchemy as sa

        members = self._members

        def work(conn):
            user_id = self._user_id(conn, email, name=name)
            exists = conn.execute(
                sa.select(members.c.user_id).where(
                    members.c.user_id == user_id, members.c.workspace == self.workspace
                )
            ).first()
            if exists is None:
                conn.execute(
                    sa.insert(members).values(
                        user_id=user_id,
                        workspace=self.workspace,
                        role=_role(role),
                        groups_json=json.dumps(list(_groups(groups))),
                        invited_by=invited_by,
                        created_at=_now(),
                    )
                )

        self.db.run(work)

    def _update_member(self, email: str, **values: t.Any) -> bool:
        import sqlalchemy as sa

        users, members = self._users, self._members

        def work(conn):
            row = conn.execute(
                sa.select(users.c.id).where(users.c.email == normalize_email(email))
            ).first()
            if row is None:
                return False
            result = conn.execute(
                sa.update(members)
                .where(members.c.user_id == row.id, members.c.workspace == self.workspace)
                .values(**values)
            )
            return result.rowcount > 0

        return bool(self.db.run(work))

    def set_role(self, email: str, role: str) -> bool:
        """Give the member *email* *role*; False if they are not a member."""
        return self._update_member(email, role=_role(role))

    def set_groups(self, email: str, groups: Iterable[str]) -> bool:
        """Give the member *email* *groups*; False if they are not a member."""
        return self._update_member(email, groups_json=json.dumps(list(_groups(groups))))

    def revoke(self, email: str, by: str | None = None) -> bool:
        """Revoke the access of the member *email*; their sessions end on their next request."""
        return self._update_member(email, revoked_at=_now(), revoked_by=by)

    def restore(self, email: str) -> bool:
        """Give the member *email* their access back, with the role and groups they had."""
        return self._update_member(email, revoked_at=None, revoked_by=None)

    def remove(self, email: str) -> bool:
        """Drop *email*'s membership; the person stays in the directory, as people are global."""
        import sqlalchemy as sa

        users, members = self._users, self._members

        def work(conn):
            row = conn.execute(
                sa.select(users.c.id).where(users.c.email == normalize_email(email))
            ).first()
            if row is None:
                return False
            result = conn.execute(
                sa.delete(members).where(
                    members.c.user_id == row.id, members.c.workspace == self.workspace
                )
            )
            return result.rowcount > 0

        return bool(self.db.run(work))

    # -- invites -----------------------------------------------------------

    @staticmethod
    def _invite(row: t.Any) -> Invite:
        return Invite(
            id=row.id,
            email=row.email,
            workspace=row.workspace,
            role=row.role,
            groups=_groups(row.groups_json),
            note=row.note,
            invited_by=row.invited_by,
            created_at=_utc(row.created_at),
            consumed_at=_utc(row.consumed_at),
            consumed_by=row.consumed_by,
        )

    def invite(
        self,
        emails: Iterable[str],
        role: str = MEMBER,
        groups: Iterable[str] = (),
        *,
        note: str | None = None,
        invited_by: str | None = None,
    ) -> list[Invite]:
        """Invite each of *emails* with *role* and *groups*, replacing an open invite of theirs.

        Returns the invites made. Addresses are compared ignoring case.
        """
        import sqlalchemy as sa

        invites = self._invites
        role = _role(role)
        groups_json = json.dumps(list(_groups(groups)))
        addresses = list(dict.fromkeys(normalize_email(e) for e in emails if is_email(e)))

        def work(conn):
            made = []
            for email in addresses:
                conn.execute(
                    sa.delete(invites).where(
                        invites.c.email == email,
                        invites.c.workspace == self.workspace,
                        invites.c.consumed_at.is_(None),
                    )
                )
                values = {
                    "id": secrets.token_urlsafe(12),
                    "email": email,
                    "workspace": self.workspace,
                    "role": role,
                    "groups_json": groups_json,
                    "note": note or None,
                    "invited_by": invited_by,
                    "created_at": _now(),
                }
                conn.execute(sa.insert(invites).values(**values))
                made.append(values)
            return made

        rows = self.db.run(work)
        return [
            Invite(
                id=row["id"],
                email=row["email"],
                workspace=row["workspace"],
                role=row["role"],
                groups=_groups(row["groups_json"]),
                note=row["note"],
                invited_by=row["invited_by"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def invites(self) -> list[Invite]:
        """Return the open invites, newest first."""
        import sqlalchemy as sa

        invites = self._invites
        query = (
            sa.select(invites)
            .where(invites.c.workspace == self.workspace, invites.c.consumed_at.is_(None))
            .order_by(invites.c.created_at.desc())
        )
        rows = self.db.run(lambda conn: conn.execute(query).all(), write=False)
        return [self._invite(row) for row in rows]

    def invite_for(self, email: str) -> Invite | None:
        """Return the open invite of *email*, or None."""
        email = normalize_email(email)
        return next((i for i in self.invites() if i.email == email), None)

    def get_invite(self, invite_id: str) -> Invite | None:
        """Return the invite *invite_id*, open or used, or None."""
        import sqlalchemy as sa

        invites = self._invites
        query = sa.select(invites).where(
            invites.c.id == str(invite_id), invites.c.workspace == self.workspace
        )
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        return self._invite(row) if row is not None else None

    def remove_invite(self, invite_id: str) -> Invite | None:
        """Remove the open invite *invite_id*; return it, or None if there was none."""
        import sqlalchemy as sa

        invites = self._invites

        def work(conn):
            row = conn.execute(
                sa.select(invites).where(
                    invites.c.id == str(invite_id),
                    invites.c.workspace == self.workspace,
                    invites.c.consumed_at.is_(None),
                )
            ).first()
            if row is None:
                return None
            conn.execute(sa.delete(invites).where(invites.c.id == row.id))
            return self._invite(row)

        return self.db.run(work)

    def consume(self, email: str, *, name: str | None = None) -> Invite | None:
        """Use up the open invite of *email*: make them a member with its role and groups.

        A revoked member invited again gets their access back with the
        invite's role and groups. Returns the invite, or None if *email* has
        none. Of two sign-ins at once, only one uses it.
        """
        import sqlalchemy as sa

        invites, members = self._invites, self._members
        email = normalize_email(email)

        def work(conn):
            row = conn.execute(
                self.db.lock(
                    invites,
                    invites.c.email == email,
                    invites.c.workspace == self.workspace,
                    invites.c.consumed_at.is_(None),
                ).order_by(invites.c.created_at.desc())
            ).first()
            if row is None:
                return None
            user_id = self._user_id(conn, email, name=name)
            now = _now()
            done = conn.execute(
                sa.update(invites)
                .where(invites.c.id == row.id, invites.c.consumed_at.is_(None))
                .values(consumed_at=now, consumed_by=user_id)
            )
            if not done.rowcount:
                return None
            values = {
                "role": row.role,
                "groups_json": row.groups_json,
                "invited_by": row.invited_by,
                "revoked_at": None,
                "revoked_by": None,
            }
            updated = conn.execute(
                sa.update(members)
                .where(members.c.user_id == user_id, members.c.workspace == self.workspace)
                .values(**values)
            )
            if not updated.rowcount:
                conn.execute(
                    sa.insert(members).values(
                        user_id=user_id, workspace=self.workspace, created_at=now, **values
                    )
                )
            return self._invite(row)

        return self.db.run(work)

    # -- access settings ---------------------------------------------------

    def access(self) -> dict[str, t.Any]:
        """Return the access settings saved from Admin, e.g. ``{"mode": "invited"}``."""
        import sqlalchemy as sa

        access = self._access
        query = sa.select(access.c.data_json).where(access.c.workspace == self.workspace)
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        return json.loads(row.data_json) if row is not None else {}

    def set_access(self, by: str | None = None, **values: t.Any) -> dict[str, t.Any]:
        """Save access settings (``mode``, ``domains``, ``contact``) and return them all."""
        import sqlalchemy as sa

        access = self._access

        def work(conn):
            row = conn.execute(self.db.lock(access, access.c.workspace == self.workspace)).first()
            data = json.loads(row.data_json) if row is not None else {}
            data.update(values)
            payload = {"data_json": json.dumps(data), "updated_by": by, "updated_at": _now()}
            if row is None:
                conn.execute(sa.insert(access).values(workspace=self.workspace, **payload))
            else:
                conn.execute(
                    sa.update(access).where(access.c.workspace == self.workspace).values(**payload)
                )
            return data

        return self.db.run(work)


def _role(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"A role is one of {', '.join(ROLES)}, not {role!r}.")
    return role


def open_directory(
    url: str, prefix: str = "flowdash_", workspace: str = WORKSPACE
) -> UserDirectory:
    """Return the user directory in the database at *url*, its tables created when missing."""
    from panel_flowdash import sql_store

    return UserDirectory(sql_store.database(url, prefix), workspace)


def directory_url(
    section: Mapping[str, t.Any] | None,
    database: t.Any = None,
    project_dir: str | os.PathLike | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    create: bool = True,
) -> tuple[str, str] | None:
    """Return the URL and table prefix of the user directory's database, or None for none.

    The first of the ``users`` section's ``url``, ``FLOWDASH_USERS_DATABASE_URL``,
    the project's *database* (a :class:`~panel_flowdash.database.DatabaseConfig`)
    and ``.flowdash/users.db`` in *project_dir*, which is made only when
    *create*: a project that never kept anyone has no file.
    """
    from panel_flowdash.project import expand_env

    env = os.environ if environ is None else environ
    section = section or {}
    prefix = section.get("prefix") or getattr(database, "prefix", None) or "flowdash_"
    if section.get("url"):
        return expand_env(section["url"], env), prefix
    if env.get(USERS_DATABASE_ENV):
        return env[USERS_DATABASE_ENV], prefix
    if database is not None:
        return database.url, prefix
    if project_dir is not None:
        path = Path(project_dir).resolve() / USERS_FILE
        if not create and not path.is_file():
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}", prefix
    return None


def users_section(project: t.Any) -> dict[str, t.Any]:
    """Return the project file's ``users`` section as it is now, or nothing if it can't be read."""
    from panel_flowdash.project import ProjectError, current_section

    if project is None:
        return {}
    try:
        return dict(current_section(project, USERS_SECTION) or {})
    except (ProjectError, OSError, ValueError) as exc:
        logger.warning("Not reading the project file's users section: %s", exc)
        return {}


_NO_SQL_WARNED = False


def directory_for(
    project: t.Any = None,
    *,
    database_url: str | None = None,
    project_dir: str | os.PathLike | None = None,
    create: bool = True,
) -> UserDirectory | None:
    """Return the user directory of *project*: see `directory_url` for where it is kept.

    None when there is nowhere to keep it, or SQLAlchemy is not installed.
    Without *create*, None too when the project's own file is not made yet.
    """
    global _NO_SQL_WARNED
    from panel_flowdash.database import database_config

    if project is not None and getattr(project, "path", None):
        project_dir = Path(project.path).parent
    try:
        database = database_config(database_url, project)
    except ValueError as exc:
        logger.warning("Not using the project's database for the user directory: %s", exc)
        database = None
    where = directory_url(users_section(project), database, project_dir, create=create)
    if where is None:
        return None
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        if not _NO_SQL_WARNED:
            _NO_SQL_WARNED = True
            logger.warning(
                "The user directory needs SQLAlchemy: pip install 'panel-flowdash[sql]'. "
                "Until then only admins can sign in when access is limited."
            )
        return None
    return open_directory(*where)


def directory_admins(directory: UserDirectory | None) -> list[str]:
    """Return the members *directory* makes admin, as ``general.admins`` entries (``auth:<email>``)."""
    if directory is None:
        return []
    try:
        people = directory.people()
    except Exception:
        logger.exception("Could not read the admins in the user directory")
        return []
    return [f"auth:{p.email}" for p in people if p.active and p.role == ADMIN]


def access_settings(
    section: Mapping[str, t.Any] | None, saved: Mapping[str, t.Any] | None = None
) -> AccessSettings:
    """Return the access settings in force: the project file's *section* over those *saved* from Admin."""
    section = section or {}
    saved = saved or {}
    locked = frozenset(
        name
        for name, key in (("mode", "access"), ("domains", "domains"), ("contact", "contact"))
        if key in section
    )
    mode = section.get("access") or saved.get("mode") or SIGNED_IN
    if mode not in MODES:
        mode = SIGNED_IN
    domains = section.get("domains") if "domains" in section else saved.get("domains")
    contact = section.get("contact") if "contact" in section else saved.get("contact")
    return AccessSettings(
        mode=mode,
        domains=tuple(dict.fromkeys(normalize_domain(d) for d in domains or () if is_domain(d))),
        contact=str(contact or ""),
        locked=locked,
    )


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    """Whether someone signed in gets in, and why.

    *reason* is ``admin``, ``member``, ``invite``, ``signed_in`` or ``domain``
    when they do, and ``not_invited``, ``revoked``, ``disabled``, ``no_email``
    or ``unavailable`` when they don't.
    """

    allowed: bool
    reason: str
    role: str | None = None
    invite: Invite | None = None


def decide(
    email: str | None,
    settings: AccessSettings,
    *,
    admin: bool = False,
    person: Person | None = None,
    invite: Invite | None = None,
) -> Decision:
    """Decide whether the account *email* gets in.

    *admin* is whether the project or server names them admin (always in),
    *person* their entry in the directory and *invite* their open invite.
    """
    if admin:
        return Decision(True, "admin", ADMIN)
    if not email:
        return Decision(False, "no_email")
    if person is not None and person.disabled_at is not None:
        return Decision(False, "disabled")
    if person is not None and person.active:
        return Decision(True, "member", person.role)
    if invite is not None:
        return Decision(True, "invite", invite.role, invite)
    if person is not None and person.revoked_at is not None:
        return Decision(False, "revoked")
    if settings.mode == SIGNED_IN:
        return Decision(True, "signed_in", MEMBER)
    if settings.mode == DOMAINS and email_domain(email) in settings.domains:
        return Decision(True, "domain", MEMBER)
    return Decision(False, "not_invited")


def signed_in_email(user_info: Mapping[str, t.Any] | None, user: str | None = None) -> str | None:
    """Return the verified email of the signed-in account, or None.

    It is the provider's ``email`` claim, unless the provider says it is
    not verified; without one, the user name when it is an address.
    """
    info = user_info or {}
    email = info.get("email")
    if email:
        if (
            info.get("email_verified") is False
            or str(info.get("email_verified")).lower() == "false"
        ):
            return None
        return normalize_email(email)
    return normalize_email(user) if is_email(user) else None


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------

#: The page someone not let in sees, served without any part of the app.
NO_ACCESS_ROUTE = "/no-access"

#: The page an invite link opens.
INVITE_ROUTE = "/invite"

_REFUSED: dict[tuple[str, str], dt.date] = {}
_REFUSED_LOCK = threading.Lock()


def _refused_today(workspace: str, email: str) -> bool:
    """Whether a refusal of *email* was logged today already; notes this one if not."""
    today = _now().date()
    with _REFUSED_LOCK:
        if _REFUSED.get((workspace, email)) == today:
            return True
        if len(_REFUSED) > 10_000:
            _REFUSED.clear()
        _REFUSED[(workspace, email)] = today
        return False


def record(
    trail: AuditTrail | None,
    action: str,
    *,
    person: str | None,
    target: str | None = None,
    details: str | None = None,
    workspace: str = WORKSPACE,
    **fields: t.Any,
) -> None:
    """Log a sign-in or user management *action* in the audit log."""
    if trail is None:
        return
    try:
        trail.record(
            AUDIT_KIND,
            person=person,
            action=action,
            target=target,
            details=details,
            workspace=workspace,
            **fields,
        )
    except Exception:
        logger.exception("Could not log %s in the audit log", action)


class AccessGate:
    """Lets the signed-in people the access settings allow in, and sends the rest away.

    *directory* returns the `UserDirectory` (or None without one),
    *settings_section* the project file's ``users`` section, *is_admin*
    whether the current request's person is an admin the project or the
    server names, and *audit* the audit log. Each is called on every
    request, so changes apply to the next one.
    """

    def __init__(
        self,
        *,
        directory: Callable[[], UserDirectory | None],
        settings_section: Callable[[], Mapping[str, t.Any] | None] = dict,
        is_admin: Callable[[], bool] = lambda: False,
        audit: Callable[[], AuditTrail | None] = lambda: None,
        url_prefix: str = "",
        provider: str | None = None,
    ):
        self._directory = directory
        self._section = settings_section
        self._is_admin = is_admin
        self._audit = audit
        self.url_prefix = url_prefix.rstrip("/")
        self.provider = provider

    def directory(self) -> UserDirectory | None:
        try:
            return self._directory()
        except Exception:
            logger.exception("Could not open the user directory")
            return None

    def settings(self, directory: UserDirectory | None = None) -> AccessSettings:
        """Return the access settings in force."""
        try:
            section = self._section() or {}
        except Exception:
            logger.exception("Could not read the project file's users section")
            section = {}
        saved: Mapping[str, t.Any] = {}
        if directory is not None:
            try:
                saved = directory.access()
            except Exception:
                logger.exception("Could not read the access settings")
        return access_settings(section, saved)

    def decide(
        self, user_info: Mapping[str, t.Any] | None, user: str | None, *, consume: bool = True
    ) -> Decision:
        """Decide whether the person signed in as *user* gets in, using up an invite if they have one.

        Someone let in is noted in the directory (their last visit, and a
        membership when an open mode let them in); someone refused is
        logged in the audit log once a day.
        """
        email = signed_in_email(user_info, user)
        directory = self.directory()
        settings = self.settings(directory)
        try:
            admin = bool(self._is_admin())
        except Exception:
            logger.exception("Could not tell whether %s is an admin", user)
            admin = False
        person = invite = None
        if directory is not None and email:
            try:
                person = directory.person(email)
                if person is None or not person.active:
                    invite = directory.invite_for(email)
            except Exception:
                logger.exception("Could not read the user directory")
                directory = None
        if directory is None and not admin and settings.mode != SIGNED_IN:
            return Decision(False, "unavailable")
        decision = decide(email, settings, admin=admin, person=person, invite=invite)
        if directory is None or not email:
            return decision
        name = (user_info or {}).get("name")
        workspace = directory.workspace
        try:
            if decision.allowed:
                if decision.reason == "invite" and consume:
                    used = directory.consume(email, name=name)
                    if used is not None:
                        record(
                            self._audit(),
                            "invite used",
                            person=email,
                            target=email,
                            details=f"First sign-in, invited by {used.invited_by or 'an admin'}",
                            workspace=workspace,
                        )
                elif decision.reason in ("signed_in", "domain"):
                    directory.add_member(email, MEMBER, name=name)
                directory.see(email, name=name, provider=self.provider)
            elif not _refused_today(workspace, email):
                record(
                    self._audit(),
                    "sign-in refused",
                    person=email,
                    target=email,
                    details=_REFUSALS.get(decision.reason, decision.reason).format(
                        mode=MODES[settings.mode].lower()
                    ),
                    workspace=workspace,
                )
        except Exception:
            logger.exception("Could not update the user directory for %s", email)
        return decision

    def authorize(self, user_info: Mapping[str, t.Any] | None, path: str = "") -> bool | str:
        """Panel's ``authorize_callback``: True to let the request in, else where to send it."""
        import panel as pn

        if not pn.config.oauth_provider:
            return True
        route = path or "/"
        if self.url_prefix and route.startswith(self.url_prefix):
            route = route[len(self.url_prefix) :] or "/"
        if route.rstrip("/") == NO_ACCESS_ROUTE:
            return True
        decision = self.decide(user_info, pn.state.user)
        if decision.allowed or route == INVITE_ROUTE or route.startswith(f"{INVITE_ROUTE}/"):
            # The invite page explains a mismatch itself.
            return True
        return f"{self.url_prefix}{NO_ACCESS_ROUTE}"


_REFUSALS = {
    "not_invited": "Not invited (mode: {mode})",
    "revoked": "Access revoked",
    "disabled": "Account disabled",
    "no_email": "No verified email",
    "unavailable": "User directory unavailable",
}


_GATE_ATTR = "_flowdash_access_gate"


def install_gate(gate: AccessGate) -> None:
    """Make *gate* part of Panel's ``authorize_callback``, before any callback the host set.

    Installing again replaces the gate and keeps the host's callback.
    """
    import panel as pn

    current = pn.config.authorize_callback
    inner = getattr(current, "_flowdash_inner", current)

    def authorize(user_info, path=""):
        result = gate.authorize(user_info, path)
        if result is not True or inner is None:
            return result
        arity = len(inspect.signature(inner).parameters)
        return inner(user_info) if arity == 1 else inner(user_info, path)

    setattr(authorize, _GATE_ATTR, gate)
    authorize._flowdash_inner = inner  # type: ignore[attr-defined]
    pn.config.authorize_callback = authorize


def installed_gate() -> AccessGate | None:
    """Return the gate `install_gate` made part of Panel's ``authorize_callback``, if any."""
    import panel as pn

    return getattr(pn.config.authorize_callback, _GATE_ATTR, None)


__all__ = [
    "ADMIN",
    "ADMINS_ENV",
    "DOMAINS",
    "INVITED",
    "INVITE_ROUTE",
    "MEMBER",
    "MODES",
    "NO_ACCESS_ROUTE",
    "SIGNED_IN",
    "USERS_DATABASE_ENV",
    "USERS_SECTION",
    "WORKSPACE",
    "AccessGate",
    "AccessSettings",
    "Decision",
    "Invite",
    "Person",
    "UserDirectory",
    "access_settings",
    "decide",
    "directory_url",
    "env_admins",
    "install_gate",
    "installed_gate",
    "is_email",
    "normalize_email",
    "open_directory",
    "signed_in_email",
    "split_emails",
]
