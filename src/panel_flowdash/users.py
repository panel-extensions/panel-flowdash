"""Who may sign in: the user directory, invites, the access mode and the sign-in decision.

With sign-in (Panel's OAuth, e.g. Google), any account the provider accepts
gets in unless the project limits it. The ``users`` section of the project
file, or Admin → Users, picks the access mode:

- ``signed_in``: anyone who signs in, the default;
- ``invited``: only the people invited in Admin → Users;
- ``domains``: anyone with an email at the given domains, plus anyone invited.

Admins always get in: those the project file names (``general.admins``), the
server admins of ``FLOWDASH_ADMINS`` and the members made admin in Admin →
Users, so the first sign-in of a new deployment works with an empty
directory::

    users:
      access: invited
      contact: Philipp Rudiger <philipp@example.com>
      url: postgresql+psycopg://...   # optional; defaults to the project's database

The directory keeps people, their membership of this project (role,
revoked) and the invites in the project's database, or in
``.flowdash/users.db`` without one, so every process and host sees them.
People are global and memberships, invites and the access settings carry a
workspace key (``"default"``), so a server serving several projects later
can share one directory. Values the project file sets win over those saved
from Admin, which shows them locked.

The decision runs in Panel's ``authorize_callback`` for every page load,
``autoload.js`` and websocket connection (see `AccessGate`), so someone not
let in sees the app's "not invited" page and no part of the app. A change
applies to someone's next page load or connection. An invite is matched on
the signed-in email, ignoring case, and the first sign-in uses it up; an
invite link only explains and pre-fills, the sign-in is the credential.

Everything the decision reads is read again for every request, and anything
that can't be read refuses everyone but the admins the project file and
``FLOWDASH_ADMINS`` name.

Several apps can share a process, each on its own mount (``/a``, ``/b``):
`install_gate` registers each app's gate and page rules under its mount in
one `GateDispatcher`, which sends a request to the app whose mount its path
is under.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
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
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from panel_flowdash.database import project_sqlite_url
from panel_flowdash.project import SectionError, register_section, resolve_project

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

#: Providers that only hand out email addresses they verified, without an
#: ``email_verified`` claim. Any other provider's address counts only with one.
EMAIL_VERIFIED_PROVIDERS = frozenset({"github", "gitlab"})

#: Providers whose accounts always come with an email: a sign-in there without
#: a verified one is refused rather than let in as a login only.
EMAIL_REQUIRED_PROVIDERS = frozenset({"google"})

#: The user names Panel gives someone who did not sign in.
_NO_USER = frozenset({"", "anonymous", "guest"})


class DirectoryUnavailable(RuntimeError):
    """The user directory is configured but could not be opened or read."""


class LastAdmin(RuntimeError):
    """A change would leave the workspace without the admins it must keep."""


class AccessChanged(RuntimeError):
    """The access settings were changed since the change was started from them."""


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
    removed_at: dt.datetime | None = None
    login: str | None = None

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


def clean_groups(groups: Iterable[t.Any]) -> tuple[str, ...]:
    """Return the group names in *groups*, stripped, without blanks or repeats, sorted."""
    return tuple(sorted(dict.fromkeys(str(g).strip() for g in groups or () if str(g).strip())))


def _groups(value: t.Any, whose: str) -> tuple[str, ...]:
    """Return the groups saved as *value*, raising `DirectoryUnavailable` when they aren't a list."""
    try:
        value = json.loads(value or "[]") if isinstance(value, str) else value
    except ValueError:
        value = None
    if not isinstance(value, list) or not all(isinstance(g, str) for g in value):
        raise DirectoryUnavailable(f"The saved groups of {whose} are not a list of names.")
    return clean_groups(value)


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
        self._refusals = db.tables["refusals"]

    def __repr__(self) -> str:  # noqa: D105
        return f"UserDirectory({self.db}, workspace={self.workspace!r})"

    # -- people ------------------------------------------------------------

    def _person(self, row: t.Any) -> Person:
        if row.role is not None and row.role not in ROLES:
            raise DirectoryUnavailable(f"The saved role {row.role!r} of {row.email} is not valid.")
        return Person(
            id=row.id,
            email=row.email,
            name=row.name,
            last_seen=_utc(row.last_seen_at),
            disabled_at=_utc(row.disabled_at),
            role=row.role,
            groups=_groups(row.groups_json, row.email) if row.role is not None else (),
            invited_by=row.invited_by,
            created_at=_utc(row.member_since),
            revoked_at=_utc(row.revoked_at),
            revoked_by=row.revoked_by,
            removed_at=_utc(row.removed_at),
            login=row.login,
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
            users.c.login,
            members.c.role,
            members.c.groups_json,
            members.c.invited_by,
            members.c.created_at.label("member_since"),
            members.c.revoked_at,
            members.c.revoked_by,
            members.c.removed_at,
        ).select_from(join)

    def people(self) -> list[Person]:
        """Return the workspace's members, revoked ones included unless removed from the list."""
        query = self._people_query().where(
            self._members.c.role.is_not(None), self._members.c.removed_at.is_(None)
        )
        rows = self.db.run(lambda conn: conn.execute(query).all(), write=False)
        return [self._person(row) for row in rows]

    def everyone(self) -> list[Person]:
        """Return everyone who signed in or was made a member, unless removed from the list.

        Someone an open mode let in has no membership: their `Person.role` is None.
        """
        query = self._people_query().where(self._members.c.removed_at.is_(None))
        rows = self.db.run(lambda conn: conn.execute(query).all(), write=False)
        return [self._person(row) for row in rows]

    def person(self, email: str) -> Person | None:
        """Return the person signed in as *email*, with their membership if any, or None."""
        query = self._people_query().where(self._users.c.email == normalize_email(email))
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        return self._person(row) if row is not None else None

    def account_refused(
        self, provider: str | None, subject: str | None = None, login: str | None = None
    ) -> bool:
        """Whether the account *subject* or *login* of *provider* was seen before and is refused here.

        Matched on what `see` recorded of an earlier sign-in, never on an
        email, for a sign-in that comes without a verified one. A standalone
        scheduler may know only the login, so check it across providers.
        """
        import sqlalchemy as sa

        users, members = self._users, self._members
        accounts = [users.c.login == login] if login else []
        if provider and subject:
            accounts.append(users.c.subject == subject)
        if not accounts:
            return False
        join = users.outerjoin(
            members,
            sa.and_(members.c.user_id == users.c.id, members.c.workspace == self.workspace),
        )
        query = (
            sa.select(members.c.revoked_at, users.c.disabled_at)
            .select_from(join)
            .where(sa.or_(*accounts))
        )
        if provider:
            query = query.where(users.c.provider == provider)
        rows = self.db.run(lambda conn: conn.execute(query).all(), write=False)
        return any(r.revoked_at is not None or r.disabled_at is not None for r in rows)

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
        login: str | None = None,
    ) -> None:
        """Note that *email* signed in now as *login*, adding them to the directory if new.

        The visit is written at most every `SEEN_INTERVAL` seconds per person.
        """
        now = _now()
        person = self.person(email)
        if person is not None and person.last_seen is not None:
            if (
                (now - person.last_seen).total_seconds() < SEEN_INTERVAL
                and (not name or name == person.name)
                and (not login or login == person.login)
            ):
                return
        self.db.run(
            lambda conn: self._user_id(
                conn,
                email,
                name=name,
                provider=provider,
                subject=subject,
                login=login,
                last_seen_at=now,
            ),
            retry_unique=True,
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
        """Make *email* a member with *role* and *groups*, unless they are one already (revoked or not)."""
        import sqlalchemy as sa

        members = self._members

        def work(conn):
            self._lock_email(conn, email)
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
                        groups_json=json.dumps(list(clean_groups(groups))),
                        invited_by=invited_by,
                        created_at=_now(),
                    )
                )

        self.db.run(work, retry_unique=True)

    def _update_member(self, email: str, **values: t.Any) -> bool:
        import sqlalchemy as sa

        users, members = self._users, self._members

        def work(conn):
            self._lock_email(conn, email)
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

        return bool(self.db.run(work, retry_unique=True))

    def set_role(self, email: str, role: str, *, keep_admins: int = 0) -> bool:
        """Give the member *email* *role*; False if they are not a member.

        Raises `LastAdmin`, changing nothing, when demoting them would leave
        fewer than *keep_admins* active admins.
        """
        import sqlalchemy as sa

        users, members = self._users, self._members
        role = _role(role)

        def work(conn):
            if keep_admins and role != ADMIN:
                self._keep_admins(conn, email, keep_admins)
            self._lock_email(conn, email)
            row = conn.execute(
                sa.select(users.c.id).where(users.c.email == normalize_email(email))
            ).first()
            if row is None:
                return False
            result = conn.execute(
                sa.update(members)
                .where(members.c.user_id == row.id, members.c.workspace == self.workspace)
                .values(role=role)
            )
            return result.rowcount > 0

        return bool(self.db.run(work, retry_unique=True))

    def _keep_admins(self, conn, email: str, keep: int) -> None:
        """Raise `LastAdmin` if taking *email*'s admin role away leaves fewer than *keep* admins.

        Holds the workspace's admins until the transaction *conn* ends, so of
        two such changes at once the second counts after the first.
        """
        import sqlalchemy as sa

        users, members = self._users, self._members
        dialect = self.db.dialect
        if dialect == "postgresql":
            key = f"flowdash-admins|{self.db.prefix}|{self.workspace}"
            conn.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
            )
        elif dialect != "sqlite":
            conn.execute(
                self.db.lock(
                    members, members.c.workspace == self.workspace, members.c.role == ADMIN
                )
            ).all()
        rows = conn.execute(
            sa.select(users.c.email)
            .select_from(users.join(members, members.c.user_id == users.c.id))
            .where(
                members.c.workspace == self.workspace,
                members.c.role == ADMIN,
                members.c.revoked_at.is_(None),
                members.c.removed_at.is_(None),
                users.c.disabled_at.is_(None),
            )
        ).all()
        admins = {r.email for r in rows}
        email = normalize_email(email)
        if email in admins and len(admins - {email}) < keep:
            raise LastAdmin(f"{email} is the last admin.")

    def _lock_email(self, conn, email: str) -> None:
        """Hold *email*'s access in this workspace until the transaction *conn* ends.

        Invite, revoke, remove, withdraw, consume, role changes and restore
        take it before they read or write the address's invites or
        membership, so they run one after the other per address, even
        when the invite rows they would lock come and go meanwhile. SQLite
        holds the whole database for a write transaction already.
        """
        import sqlalchemy as sa

        dialect = self.db.dialect
        key = f"flowdash-access|{self.db.prefix}|{self.workspace}|{normalize_email(email)}"
        if dialect == "postgresql":
            conn.execute(
                sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
            )
        elif dialect != "sqlite":
            users = self._users
            user_id = self._user_id(conn, email)
            conn.execute(sa.select(users.c.id).where(users.c.id == user_id).with_for_update())

    def _withdraw_invites(self, conn, email: str) -> int:
        """Delete *email*'s pending invites in the transaction *conn*; return how many.

        Callers hold `_lock_email`, so a sign-in or a replacement invite at
        the same time either finishes first (and what is written after it
        holds) or runs after this transaction commits.
        """
        import sqlalchemy as sa

        invites = self._invites
        return conn.execute(
            sa.delete(invites).where(
                invites.c.email == normalize_email(email),
                invites.c.workspace == self.workspace,
                invites.c.consumed_at.is_(None),
            )
        ).rowcount

    def revoke(self, email: str, by: str | None = None, *, keep_admins: int = 0) -> bool:
        """Revoke the access of *email*; their sessions end on their next request.

        Someone with no membership yet gets a revoked one in the same
        transaction, so the revocation holds even in an open mode. Their
        pending invites are withdrawn in it too, so an invite made before
        the revocation can't undo it; one made after it can. Raises when it
        can't be saved, and `LastAdmin` when it would leave fewer than
        *keep_admins* active admins; True once it is.
        """
        import sqlalchemy as sa

        members = self._members

        def work(conn):
            if keep_admins:
                self._keep_admins(conn, email, keep_admins)
            self._lock_email(conn, email)
            self._withdraw_invites(conn, email)
            user_id = self._user_id(conn, email)
            now = _now()
            done = conn.execute(
                sa.update(members)
                .where(members.c.user_id == user_id, members.c.workspace == self.workspace)
                .values(revoked_at=now, revoked_by=by)
            )
            if not done.rowcount:
                conn.execute(
                    sa.insert(members).values(
                        user_id=user_id,
                        workspace=self.workspace,
                        role=MEMBER,
                        groups_json="[]",
                        revoked_at=now,
                        revoked_by=by,
                        created_at=now,
                    )
                )
            return True

        return bool(self.db.run(work, retry_unique=True))

    def set_groups(self, email: str, groups: Iterable[str]) -> bool:
        """Give the member *email* *groups* in place of theirs; False if they are not a member."""
        return self._update_member(email, groups_json=json.dumps(list(clean_groups(groups))))

    def restore(self, email: str) -> bool:
        """Give the member *email* their access back, with the role and groups they had."""
        return self._update_member(email, revoked_at=None, revoked_by=None, removed_at=None)

    def remove(self, email: str, by: str | None = None) -> bool:
        """Drop the revoked *email* from the list of people, keeping them refused.

        Their membership stays as a revoked one, so an open access mode does
        not let them back in; only an invite or `restore` does. Someone whose
        access was restored meanwhile is left alone and False returned: only
        `revoke` takes access away, so the last admin is never removed. Their
        pending invites are withdrawn only when the removal is made.
        """
        import sqlalchemy as sa

        members, users = self._members, self._users
        now = _now()

        def work(conn):
            self._lock_email(conn, email)
            row = conn.execute(
                sa.select(users.c.id).where(users.c.email == normalize_email(email))
            ).first()
            if row is None:
                return False
            result = conn.execute(
                sa.update(members)
                .where(
                    members.c.user_id == row.id,
                    members.c.workspace == self.workspace,
                    members.c.revoked_at.is_not(None),
                )
                .values(removed_at=now)
            )
            if not result.rowcount:
                return False
            self._withdraw_invites(conn, email)
            return True

        return bool(self.db.run(work, retry_unique=True))

    # -- invites -----------------------------------------------------------

    @staticmethod
    def _invite(row: t.Any) -> Invite:
        if row.role not in ROLES:
            raise DirectoryUnavailable(f"The saved role {row.role!r} of an invite is not valid.")
        return Invite(
            id=row.id,
            email=row.email,
            workspace=row.workspace,
            role=row.role,
            groups=_groups(row.groups_json, f"the invite of {row.email}"),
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
        groups = clean_groups(groups)
        addresses = list(dict.fromkeys(normalize_email(e) for e in emails if is_email(e)))

        def work(conn):
            made = []
            for email in sorted(addresses):
                self._lock_email(conn, email)
            for email in addresses:
                self._withdraw_invites(conn, email)
                values = {
                    "id": secrets.token_urlsafe(12),
                    "email": email,
                    "workspace": self.workspace,
                    "role": role,
                    "groups_json": json.dumps(list(groups)),
                    "note": note or None,
                    "invited_by": invited_by,
                    "created_at": _now(),
                }
                conn.execute(sa.insert(invites).values(**values))
                made.append(values)
            return made

        rows = self.db.run(work, retry_unique=True)
        return [
            Invite(
                id=row["id"],
                email=row["email"],
                workspace=row["workspace"],
                role=row["role"],
                groups=groups,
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
        import sqlalchemy as sa

        invites = self._invites
        query = (
            sa.select(invites)
            .where(
                invites.c.workspace == self.workspace,
                invites.c.email == normalize_email(email),
                invites.c.consumed_at.is_(None),
            )
            .order_by(invites.c.created_at.desc())
        )
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        return self._invite(row) if row is not None else None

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
            self._lock_email(conn, row.email)
            # Only while still pending: a sign-in using it meanwhile wins.
            done = conn.execute(
                sa.delete(invites).where(invites.c.id == row.id, invites.c.consumed_at.is_(None))
            )
            return self._invite(row) if done.rowcount else None

        return self.db.run(work, retry_unique=True)

    def consume(self, email: str, *, name: str | None = None) -> Invite | None:
        """Use up the open invite of *email*: make them a member with its role and groups.

        A revoked or removed member invited again gets their access back
        with the invite's role and groups. Someone whose membership became active since
        the invite was made (made admin or restored meanwhile) keeps it: the
        invite is retired unused and None returned, as when *email* has no
        open invite. Of two sign-ins at once, only one uses it.
        """
        import sqlalchemy as sa

        invites, members = self._invites, self._members
        email = normalize_email(email)

        def work(conn):
            # Role changes, restores and revocations of *email* take the same lock,
            # so the membership read here is the one written below replaces.
            self._lock_email(conn, email)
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
            member = conn.execute(
                sa.select(members.c.role, members.c.revoked_at, members.c.removed_at).where(
                    members.c.user_id == user_id, members.c.workspace == self.workspace
                )
            ).first()
            if (
                member is not None
                and member.role is not None
                and member.revoked_at is None
                and member.removed_at is None
            ):
                return None
            values = {
                "role": row.role,
                "groups_json": json.dumps(
                    list(_groups(row.groups_json, f"the invite of {email}"))
                ),
                "invited_by": row.invited_by,
                "revoked_at": None,
                "revoked_by": None,
                "removed_at": None,
            }
            if member is not None:
                conn.execute(
                    sa.update(members)
                    .where(members.c.user_id == user_id, members.c.workspace == self.workspace)
                    .values(**values)
                )
            else:
                conn.execute(
                    sa.insert(members).values(
                        user_id=user_id, workspace=self.workspace, created_at=now, **values
                    )
                )
            return self._invite(row)

        return self.db.run(work, retry_unique=True)

    def retire_invites(self, email: str) -> int:
        """Use up the open invites of *email* if their membership is active; return how many.

        An invite made before someone was given access another way (made admin
        or restored in Users) has nothing left to give, so it stops showing as
        pending. Their role is left as it is.
        """
        import sqlalchemy as sa

        invites, members = self._invites, self._members
        email = normalize_email(email)

        def work(conn):
            self._lock_email(conn, email)
            user_id = self._user_id(conn, email)
            member = conn.execute(
                sa.select(members.c.role, members.c.revoked_at, members.c.removed_at).where(
                    members.c.user_id == user_id, members.c.workspace == self.workspace
                )
            ).first()
            if (
                member is None
                or member.role is None
                or member.revoked_at is not None
                or member.removed_at is not None
            ):
                return 0
            done = conn.execute(
                sa.update(invites)
                .where(
                    invites.c.email == email,
                    invites.c.workspace == self.workspace,
                    invites.c.consumed_at.is_(None),
                )
                .values(consumed_at=_now(), consumed_by=user_id)
            )
            return done.rowcount

        return self.db.run(work, retry_unique=True)

    def note_refusal(self, account: str, day: str) -> bool:
        """Note that *account* was refused on *day*; False if a process noted it already."""
        import sqlalchemy as sa
        from sqlalchemy.exc import IntegrityError

        refusals = self._refusals
        key = {"workspace": self.workspace, "account": normalize_email(account), "day": day}

        def work(conn):
            found = conn.execute(
                sa.select(refusals.c.day).where(*(refusals.c[k] == v for k, v in key.items()))
            ).first()
            if found is not None:
                return False
            conn.execute(sa.insert(refusals).values(**key))
            return True

        try:
            return bool(self.db.run(work))
        except IntegrityError:
            return False

    # -- access settings ---------------------------------------------------

    def access(self) -> dict[str, t.Any]:
        """Return the access settings saved from Admin, e.g. ``{"mode": "invited"}``.

        Raises `DirectoryUnavailable` when what is saved is not valid settings,
        so it is never taken for none.
        """
        import sqlalchemy as sa

        access = self._access
        query = sa.select(access.c.data_json).where(access.c.workspace == self.workspace)
        row = self.db.run(lambda conn: conn.execute(query).first(), write=False)
        if row is None:
            return {}
        try:
            data = json.loads(row.data_json)
        except (TypeError, ValueError) as exc:
            raise DirectoryUnavailable(f"The saved access settings are not JSON: {exc}") from exc
        return saved_access(data)

    def set_access(
        self,
        by: str | None = None,
        *,
        expected: Mapping[str, t.Any] | None = None,
        **values: t.Any,
    ) -> dict[str, t.Any]:
        """Save access settings (``mode``, ``domains``, ``contact``) and return them all.

        With *expected*, the saved settings (`AccessSettings` field names and
        values) the change was made from: raises `AccessChanged`, saving
        nothing, when one of them is no longer what is saved.
        """
        import sqlalchemy as sa

        access = self._access

        def work(conn):
            row = conn.execute(self.db.lock(access, access.c.workspace == self.workspace)).first()
            try:
                data = saved_access(json.loads(row.data_json)) if row is not None else {}
            except (TypeError, ValueError) as exc:
                raise DirectoryUnavailable(
                    f"The saved access settings are not JSON: {exc}"
                ) from exc
            if expected is not None:
                now = access_settings({}, data)
                changed = [k for k, v in expected.items() if getattr(now, k) != v]
                if changed:
                    raise AccessChanged(f"Changed meanwhile: {', '.join(changed)}.")
            data.update(values)
            payload = {"data_json": json.dumps(data), "updated_by": by, "updated_at": _now()}
            if row is None:
                conn.execute(sa.insert(access).values(workspace=self.workspace, **payload))
            else:
                conn.execute(
                    sa.update(access).where(access.c.workspace == self.workspace).values(**payload)
                )
            return data

        return self.db.run(work, retry_unique=True)


def saved_access(data: t.Any) -> dict[str, t.Any]:
    """Return *data*, access settings saved from Admin, checked; raises `DirectoryUnavailable` if invalid.

    A key that is there must hold a valid value: a ``mode`` of ``None`` or
    ``""`` is invalid, not the default.
    """
    if not isinstance(data, Mapping):
        raise DirectoryUnavailable("The saved access settings are not a mapping.")
    unknown = set(data) - {"mode", "domains", "contact"}
    if unknown:
        raise DirectoryUnavailable(f"Unknown saved access settings: {', '.join(sorted(unknown))}.")
    if "mode" in data and data["mode"] not in MODES:
        raise DirectoryUnavailable(
            f"The saved access mode {data['mode']!r} is not one of {', '.join(MODES)}."
        )
    domains = data.get("domains", [])
    if not isinstance(domains, list) or not all(is_domain(d) for d in domains):
        raise DirectoryUnavailable("The saved access domains are not a list of domains.")
    if not isinstance(data.get("contact", ""), str):
        raise DirectoryUnavailable("The saved access contact is not text.")
    return dict(data)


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
        url = expand_env(section["url"], environ, directory=project_dir)
        return project_sqlite_url(url, project_dir), prefix
    if env.get(USERS_DATABASE_ENV):
        return env[USERS_DATABASE_ENV], prefix
    if database is not None:
        return database.url, prefix
    if project_dir is not None:
        path = Path(project_dir).resolve() / USERS_FILE
        if not _users_file_present(path) and not create:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}", prefix
    return None


def users_section(project: t.Any, *, strict: bool = False) -> dict[str, t.Any]:
    """Return the project file's ``users`` section as it is now.

    One that can't be read is empty, or raises `DirectoryUnavailable` when *strict*.
    """
    from panel_flowdash.project import ProjectError, current_section

    if project is None:
        return {}
    try:
        return dict(current_section(project, USERS_SECTION, strict=strict) or {})
    except (ProjectError, OSError, ValueError) as exc:
        if strict:
            raise DirectoryUnavailable(
                f"The project file's users section can't be read: {exc}"
            ) from exc
        logger.warning("Not reading the project file's users section: %s", exc)
        return {}


_NO_SQL_WARNED = False


def _configured(
    project: t.Any,
    database: t.Any,
    database_url: str | None,
    project_dir: str | os.PathLike | None = None,
) -> bool:
    """Whether a directory exists to be read: a database or users URL is set, or the local file is made."""
    section = users_section(project) if project is not None else {}
    return bool(
        database is not None
        or database_url
        or section.get("url")
        or os.environ.get(USERS_DATABASE_ENV)
        or (
            project_dir is not None
            and _users_file_present(Path(project_dir).resolve() / USERS_FILE)
        )
    )


def _users_file_present(path: Path) -> bool:
    """Whether the local directory file is there; raises `DirectoryUnavailable` when that can't be told."""
    from panel_flowdash.project import file_present

    try:
        return file_present(path)
    except OSError as exc:
        raise DirectoryUnavailable(f"The user directory file can't be read: {exc}") from exc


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
    A database or ``users`` section that is configured but can't be read
    raises `DirectoryUnavailable` rather than falling back to another store.
    """
    global _NO_SQL_WARNED
    from panel_flowdash.database import database_config
    from panel_flowdash.project import ProjectError

    try:
        project, project_dir = resolve_project(project, project_dir)
        # As the file has it now: another process may have pointed it elsewhere.
        database = database_config(database_url, project, fresh=True, project_dir=project_dir)
    except (ValueError, OSError, ProjectError) as exc:
        raise DirectoryUnavailable(f"The project's database setting is invalid: {exc}") from exc
    where = directory_url(
        users_section(project, strict=True), database, project_dir, create=create
    )
    if where is None:
        return None
    storage = getattr(database, "storage", None)
    if storage is not None and where == (database.url, database.prefix):
        # The host's own database, not a second pool on it.
        return UserDirectory(storage.db, WORKSPACE)
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        if _configured(project, database, database_url, project_dir):
            raise DirectoryUnavailable(
                "The user directory needs SQLAlchemy: pip install 'panel-flowdash[sql]'."
            ) from None
        if not _NO_SQL_WARNED:
            _NO_SQL_WARNED = True
            logger.warning(
                "The user directory needs SQLAlchemy: pip install 'panel-flowdash[sql]'. "
                "Until then only admins can sign in when access is limited."
            )
        return None
    try:
        return open_directory(*where)
    except Exception as exc:
        raise DirectoryUnavailable(f"The user directory can't be opened: {exc}") from exc


def directory_admins(directory: UserDirectory | None) -> list[str]:
    """Return the emails of the members *directory* makes admin.

    The saved access settings are checked too, so a directory whose settings
    can't be read does not count as one without admins. Raises
    `DirectoryUnavailable` when anything can't be read, so a caller can
    fail closed.
    """
    if directory is None:
        return []
    try:
        directory.access()
        people = directory.people()
    except DirectoryUnavailable:
        raise
    except Exception as exc:
        raise DirectoryUnavailable(
            f"The admins in the user directory can't be read: {exc}"
        ) from exc
    return [p.email for p in people if p.active and p.role == ADMIN]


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
    if "access" in section:
        mode = section["access"]
    else:
        mode = saved.get("mode", SIGNED_IN)
    if mode not in MODES:
        raise DirectoryUnavailable(f"The access mode {mode!r} is not one of {', '.join(MODES)}.")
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
    or ``unavailable`` when they don't. *email* is the verified address the
    decision used, if any.
    """

    allowed: bool
    reason: str
    role: str | None = None
    invite: Invite | None = None
    email: str | None = None
    #: The access mode the decision was made under, when it was read.
    mode: str | None = None


def decide(
    email: str | None,
    settings: AccessSettings,
    *,
    admin: bool = False,
    person: Person | None = None,
    invite: Invite | None = None,
    user: str | None = None,
) -> Decision:
    """Decide whether the account *email* gets in.

    *admin* is whether the project or server names them admin (always in),
    *person* their entry in the directory and *invite* their open invite.
    Someone signed in as *user* without a verified email gets in only while
    anyone who signs in may; `AccessGate.check` refuses them first when the
    account was seen before and is revoked.
    """
    if admin:
        return Decision(True, "admin", ADMIN, email=email)
    if not email:
        if settings.mode == SIGNED_IN and str(user or "").strip().lower() not in _NO_USER:
            return Decision(True, "signed_in", MEMBER)
        return Decision(False, "no_email")
    if person is not None and person.disabled_at is not None:
        return Decision(False, "disabled", email=email)
    if person is not None and person.active:
        return Decision(True, "member", person.role, email=email)
    if invite is not None:
        return Decision(True, "invite", invite.role, invite, email=email)
    if person is not None and person.revoked_at is not None:
        return Decision(False, "revoked", email=email)
    if settings.mode == SIGNED_IN:
        return Decision(True, "signed_in", MEMBER, email=email)
    if settings.mode == DOMAINS and email_domain(email) in settings.domains:
        return Decision(True, "domain", MEMBER, email=email)
    return Decision(False, "not_invited", email=email)


def _verified_flag(info: Mapping[str, t.Any]) -> bool | None:
    flag = info.get("email_verified")
    if isinstance(flag, str):
        return {"true": True, "false": False}.get(flag.strip().lower())
    return flag if isinstance(flag, bool) else None


def email_unverified(user_info: Mapping[str, t.Any] | None) -> bool:
    """Whether the provider says the account's email is not verified."""
    return _verified_flag(user_info or {}) is False


def signed_in_email(
    user_info: Mapping[str, t.Any] | None, user: str | None = None, provider: str | None = None
) -> str | None:
    """Return the verified email of the signed-in account, or None.

    It is the provider's ``email`` claim when the provider vouches for it:
    with ``email_verified`` true, or without that claim for the providers in
    `EMAIL_VERIFIED_PROVIDERS`. The user name is never taken for an email.
    """
    info = user_info or {}
    email = info.get("email")
    if not email or not is_email(email):
        return None
    flag = _verified_flag(info)
    if flag is None:
        flag = str(provider or "").strip().lower() in EMAIL_VERIFIED_PROVIDERS
    return normalize_email(email) if flag else None


def _subject(info: Mapping[str, t.Any]) -> str | None:
    for key in ("sub", "oid", "id"):
        if info.get(key) not in (None, ""):
            return str(info[key])
    return None


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------

#: The page someone not let in sees, served without any part of the app.
NO_ACCESS_ROUTE = "/no-access"

#: The page an invite link opens.
INVITE_ROUTE = "/invite"

#: The routes the gate lets anyone signed in open: its own pages.
RESERVED_ROUTES = (NO_ACCESS_ROUTE, INVITE_ROUTE, f"{INVITE_ROUTE}/[^/]+")

_EXEMPT = re.compile(rf"(?:{'|'.join(RESERVED_ROUTES)})/?")

_REFUSED: dict[tuple[str, str], dt.date] = {}
_REFUSED_LOCK = threading.Lock()


def sign_in_route(path: str) -> str | None:
    """Return the route to serve without admitting the visitor to the app, if any."""
    return path.rstrip("/") if _EXEMPT.fullmatch(path) else None


def _refused_today(workspace: str, email: str) -> bool:
    """Whether this process logged a refusal of *email* today; notes this one if not."""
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
) -> bool:
    """Log a sign-in or user management *action* in the audit log; False when it couldn't be written."""
    if trail is None:
        return False
    try:
        trail.record(
            AUDIT_KIND,
            person=person,
            action=action,
            target=target,
            details=details,
            workspace=workspace,
            strict=True,
            **fields,
        )
    except Exception:
        logger.exception("Could not log %s in the audit log", action)
        return False
    return True


# The directories each gate opened in the current `AccessGate.one_check`, by gate and ``create``.
_CHECK_DIRECTORIES: contextvars.ContextVar[dict[tuple[t.Any, bool], t.Any] | None] = (
    contextvars.ContextVar("flowdash_check_directories", default=None)
)


class AccessGate:
    """Lets the signed-in people the access settings allow in, and sends the rest away.

    *directory* returns the `UserDirectory` (None when nowhere is configured)
    and is called with ``create``, *settings_section* the project file's ``users``
    section, *is_admin* whether the current request's person is an admin (named by the
    project file or the server, or in an admin group), and *audit* the audit log. Each is
    called on every request, so changes apply to the next one. *is_admin*
    raising refuses everyone; any other of them failing refuses everyone but
    those admins (``unavailable``). *key* names what the decision depends on
    (the app's project and database), so installing the gate of the same app
    again replaces it.
    """

    def __init__(
        self,
        *,
        directory: Callable[..., UserDirectory | None],
        settings_section: Callable[[], Mapping[str, t.Any] | None] = dict,
        is_admin: Callable[[], bool] = lambda: False,
        audit: Callable[[], AuditTrail | None] = lambda: None,
        url_prefix: str = "",
        provider: str | None = None,
        key: str | None = None,
    ):
        self._directory = directory
        self._section = settings_section
        self._is_admin = is_admin
        self._audit = audit
        self.url_prefix = url_prefix.rstrip("/")
        self.provider = provider
        self.key = key
        #: Set when another app's gate was installed on the same mount: then
        #: no one can be told which directory applies, and everyone is refused.
        self.conflict = False
        #: The path the app is served on below the server's prefix, set by `install_gate`.
        self.mount = ""

    @property
    def server_prefix(self) -> str:
        """The server's prefix: ``url_prefix`` without the mount."""
        return self.url_prefix[: len(self.url_prefix) - len(self.mount)]

    @contextlib.contextmanager
    def one_check(self) -> Iterator[None]:
        """Open the directory once for everything the block asks, e.g. one session's access check.

        Only what is opened is kept, for the block in this thread or task:
        what the directory holds is read on every call as before.
        """
        token = _CHECK_DIRECTORIES.set({})
        try:
            yield
        finally:
            _CHECK_DIRECTORIES.reset(token)

    def directory(self, create: bool = False) -> UserDirectory | None:
        """Return the user directory; raises `DirectoryUnavailable` when it can't be opened."""
        opened = _CHECK_DIRECTORIES.get()
        if opened is not None and (self, create) in opened:
            return opened[(self, create)]
        try:
            directory = self._directory(create=create)
        except DirectoryUnavailable:
            raise
        except Exception as exc:
            raise DirectoryUnavailable(f"The user directory can't be opened: {exc}") from exc
        if opened is not None:
            opened[(self, create)] = directory
            if create and directory is not None:
                # Made now, so it is also what a read without `create` finds.
                opened[(self, False)] = directory
        return directory

    def audit_trail(self) -> AuditTrail | None:
        """Return the audit log, or None when it can't be opened, so logging never stops a refusal."""
        try:
            return self._audit()
        except Exception:
            logger.exception("Could not open the audit log")
            return None

    def oauth_provider(self) -> str | None:
        """Return the sign-in provider, e.g. ``google``."""
        if self.provider:
            return self.provider
        import panel as pn

        return pn.config.oauth_provider or None

    def route(self, path: str) -> str:
        """Return *path* without the URL prefix."""
        route = path or "/"
        if self.url_prefix and (
            route == self.url_prefix or route.startswith(self.url_prefix + "/")
        ):
            route = route[len(self.url_prefix) :] or "/"
        return route

    def settings(self, directory: UserDirectory | None = None) -> AccessSettings:
        """Return the access settings in force; raises `DirectoryUnavailable` when they can't be read."""
        section = users_section_or_raise(self._section)
        saved: Mapping[str, t.Any] = {}
        if directory is not None:
            try:
                saved = directory.access()
            except DirectoryUnavailable:
                raise
            except Exception as exc:
                raise DirectoryUnavailable(f"The access settings can't be read: {exc}") from exc
        return access_settings(section, saved)

    def groups_for(
        self, user_info: Mapping[str, t.Any] | None, user: str | None, *, strict: bool = False
    ) -> frozenset[str]:
        """Return the groups the directory gives the account signed in as *user*.

        Only an active member has any. When the directory can't be read none
        are given, logged, or with *strict* `DirectoryUnavailable` is raised.
        """
        info = user_info or {}
        if email_unverified(info):
            return frozenset()
        email = signed_in_email(info, user, str(self.oauth_provider() or "").strip().lower())
        if not email or self.conflict:
            return frozenset()
        try:
            directory = self.directory()
            person = directory.person(email) if directory is not None else None
        except Exception as exc:
            if strict:
                raise DirectoryUnavailable(f"The groups of {email} can't be read: {exc}") from exc
            logger.exception("Could not read %s's groups from the user directory", email)
            return frozenset()
        return frozenset(person.groups) if person is not None and person.active else frozenset()

    def check(self, user_info: Mapping[str, t.Any] | None, user: str | None) -> Decision:
        """Decide whether the person signed in as *user* gets in, changing nothing."""
        info = user_info or {}
        if email_unverified(info):
            return Decision(False, "no_email")
        provider = str(self.oauth_provider() or "").strip().lower()
        email = signed_in_email(info, user, provider)
        if self.conflict:
            return Decision(False, "unavailable", email=email)
        try:
            admin = bool(self._is_admin())
        except Exception:
            logger.exception("Could not read who is an admin; refusing %s", user)
            return Decision(False, "unavailable", email=email)
        if admin:
            # Named admins are checked before any group, without the directory, so
            # they get in to repair one that can't be read; a directory read error
            # refuses only those an admin group would have let in.
            return Decision(True, "admin", ADMIN, email=email)
        if not email and provider in EMAIL_REQUIRED_PROVIDERS:
            return Decision(False, "no_email")
        try:
            directory = self.directory()
            settings = self.settings(directory)
            if directory is None and settings.mode != SIGNED_IN:
                # A local store not made yet is made now; one that can't be raises.
                directory = self.directory(create=True)
            person = invite = None
            refused = False
            if directory is not None and email:
                person = directory.person(email)
                if person is None or not person.active:
                    invite = directory.invite_for(email)
            if (
                directory is not None
                and (person is None or not person.active)
                and invite is None
                and not (person and person.disabled_at)
            ):
                refused = directory.account_refused(provider, _subject(info), user)
        except Exception:
            logger.exception("Could not read who may sign in; refusing %s", user)
            return Decision(False, "unavailable", email=email)
        if directory is None and settings.mode != SIGNED_IN:
            return Decision(False, "unavailable", email=email, mode=settings.mode)
        if refused:
            return Decision(False, "revoked", mode=settings.mode)
        decision = decide(email, settings, person=person, invite=invite, user=user)
        return dataclasses.replace(decision, mode=settings.mode)

    def admit(
        self, decision: Decision, user_info: Mapping[str, t.Any] | None, user: str | None
    ) -> Decision:
        """Record that *decision* let someone in: use up their invite and note the visit.

        Returns the decision, or a refusal when the invite was withdrawn or
        used up meanwhile and they have no access otherwise, or when the
        directory can't be written to use it.
        """
        email = decision.email
        if not decision.allowed or not email:
            return decision
        info = user_info or {}
        name = info.get("name")
        unavailable = Decision(False, "unavailable", email=email, mode=decision.mode)
        try:
            # Read as strictly as `check` did: a directory that can't be told
            # apart from none now refuses, but for the admins named outside it.
            directory = self.directory()
        except DirectoryUnavailable:
            logger.exception("Could not open the user directory to admit %s", email)
            return decision if decision.reason == "admin" else unavailable
        if decision.reason == "invite":
            if directory is None:
                return unavailable
            try:
                used = directory.consume(email, name=name)
                if used is None:
                    person = directory.person(email)
                    if person is None or not person.active:
                        return Decision(False, "not_invited", email=email, mode=decision.mode)
                    decision = Decision(
                        True, "member", person.role, email=email, mode=decision.mode
                    )
                else:
                    decision = dataclasses.replace(decision, role=used.role, invite=used)
            except Exception:
                logger.exception("Could not use the invite of %s", email)
                return unavailable
            if used is not None:
                record(
                    self.audit_trail(),
                    "invite used",
                    person=email,
                    target=email,
                    details=f"First sign-in, invited by {used.invited_by or 'an admin'}",
                    workspace=directory.workspace,
                )
        elif decision.reason == "member" and directory is not None:
            try:
                directory.retire_invites(email)
            except Exception:
                logger.exception("Could not retire the invites of %s", email)
        # Noting the visit is best effort: it decides nothing.
        try:
            if directory is None:
                directory = self.directory(create=True)
            if directory is not None:
                directory.see(
                    email,
                    name=name,
                    provider=str(self.oauth_provider() or "").strip().lower() or None,
                    subject=_subject(info),
                    login=str(user) if user else None,
                )
        except Exception:
            logger.exception("Could not note the visit of %s", email)
        return decision

    def refuse(self, decision: Decision, user: str | None) -> None:
        """Log *decision*'s refusal in the audit log, once a day per account across processes."""
        account = decision.email or str(user or "").strip() or "unknown"
        workspace = WORKSPACE
        try:
            directory = None if self.conflict else self.directory(create=True)
            if directory is not None:
                workspace = directory.workspace
                first = directory.note_refusal(account, _now().date().isoformat())
            else:
                first = not _refused_today(workspace, account)
        except Exception:
            first = not _refused_today(workspace, account)
        if not first:
            return
        mode = MODES[decision.mode].lower() if decision.mode in MODES else "unknown"
        record(
            self.audit_trail(),
            "sign-in refused",
            person=account,
            target=account,
            details=_REFUSALS.get(decision.reason, decision.reason).format(mode=mode),
            workspace=workspace,
        )

    def decide(
        self, user_info: Mapping[str, t.Any] | None, user: str | None, *, consume: bool = True
    ) -> Decision:
        """Decide whether *user* gets in; with *consume*, admit them or log the refusal."""
        decision = self.check(user_info, user)
        if not consume:
            return decision
        if decision.allowed:
            decision = self.admit(decision, user_info, user)
        if not decision.allowed:
            self.refuse(decision, user)
        return decision

    def authorize(
        self,
        user_info: Mapping[str, t.Any] | None,
        path: str = "",
        host: Callable[[], t.Any] | None = None,
    ) -> bool | str:
        """Panel's ``authorize_callback``: True to let the request in, else where to send it.

        *host* runs the host's own callback; someone is admitted (their
        invite used up) only once both let them in.
        """
        import panel as pn

        if not pn.config.oauth_provider:
            return True if host is None else host()
        if sign_in_route(self.route(path)) is not None:
            # The gate's own pages; they change nothing and explain a refusal themselves.
            return True
        user = pn.state.user
        decision = self.check(user_info, user)
        if not decision.allowed:
            self.refuse(decision, user)
            return f"{self.url_prefix}{NO_ACCESS_ROUTE}"
        if host is not None:
            result = host()
            if result is not True:
                return result
        decision = self.admit(decision, user_info, user)
        if not decision.allowed:
            self.refuse(decision, user)
            return f"{self.url_prefix}{NO_ACCESS_ROUTE}"
        return True


def users_section_or_raise(section: Callable[[], Mapping[str, t.Any] | None]) -> dict[str, t.Any]:
    """Return what *section* returns as a dict; raises `DirectoryUnavailable` when it fails."""
    try:
        return dict(section() or {})
    except DirectoryUnavailable:
        raise
    except Exception as exc:
        raise DirectoryUnavailable(
            f"The project file's users section can't be read: {exc}"
        ) from exc


_REFUSALS = {
    "not_invited": "Not invited (mode: {mode})",
    "revoked": "Access revoked",
    "disabled": "Account disabled",
    "no_email": "No verified email",
    "unavailable": "User directory unavailable",
}


def _call_host(inner: Callable, user_info: t.Any, path: str) -> t.Any:
    arity = len(inspect.signature(inner).parameters)
    return inner(user_info) if arity == 1 else inner(user_info, path)


# A mount's segments: letters, digits and ``_ . ~ -``, never ``.`` or ``..`` alone.
_MOUNT = re.compile(r"(?:/(?!\.\.?(?:/|$))[A-Za-z0-9_.~-]+)*")


def check_mount(mount: str) -> str:
    """Return *mount*, the path an app is served on below the server's prefix; raises ValueError.

    It is ``""`` for an app on the server's root, else ``/segment[/segment…]``
    without a trailing slash, e.g. ``/a`` or ``/w/energy``. Its first
    segment can't be one of the server's or FlowDash's own routes
    (`~panel_flowdash.sidebar.RESERVED_ROUTE_PREFIXES`), which would shadow it.
    """
    from panel_flowdash.sidebar import RESERVED_ROUTE_PREFIXES

    if not isinstance(mount, str) or not _MOUNT.fullmatch(mount):
        raise ValueError(
            f"A mount is '' or a path such as '/a' or '/w/a' without a trailing slash, not {mount!r}"
        )
    if mount and mount.split("/")[1] in RESERVED_ROUTE_PREFIXES:
        raise ValueError(f"The mount {mount!r} starts with a reserved route")
    return mount


def _under(path: str, prefix: str) -> bool:
    return not prefix or path == prefix or path.startswith(f"{prefix}/")


@dataclass(frozen=True)
class _Mounted:
    gate: AccessGate
    pages: Callable[..., t.Any] | None = None


#: The mount whose gate and page rules decide the request being authorized.
_DECIDING: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "flowdash_deciding_mount", default=None
)
#: The attribute of a session's Document holding the mount its app is served on.
_SESSION_MOUNT = "_flowdash_mount"
_INSTALL_LOCK = threading.Lock()


class GateDispatcher:
    """Panel's ``authorize_callback`` for every FlowDash app of the process.

    Each app registers its gate and page rules under its mount with
    `install_gate`. A request goes to the gate of the longest mount its path
    is under (``""`` is under every path); the gate decides, then the app's
    page rules and the host's own callback, then an invite is used up. A path
    under no mount goes to the host's callback alone.
    """

    def __init__(self, inner: Callable[..., t.Any] | None):
        #: The callback the host set before, run after an app's gate and page rules.
        self._flowdash_inner = inner
        self._mounts: dict[str, _Mounted] = {}

    @property
    def mounts(self) -> dict[str, _Mounted]:
        return dict(self._mounts)

    def entry_for(self, path: str) -> tuple[str, _Mounted] | None:
        """Return the mount *path* is under and what it registered, or None."""
        found = None
        for mount, entry in self._mounts.items():
            if (not mount or _under(path, entry.gate.url_prefix)) and (
                found is None or len(mount) > len(found[0])
            ):
                found = (mount, entry)
        return found

    def __call__(self, user_info: t.Any, path: str = "") -> bool | str:
        inner = self._flowdash_inner
        found = self.entry_for(path or "/")
        if found is None:
            return True if inner is None else _call_host(inner, user_info, path)
        mount, entry = found

        def host() -> t.Any:
            if entry.pages is not None:
                result = _call_host(entry.pages, user_info, path)
                if result is not True:
                    return result
            return True if inner is None else _call_host(inner, user_info, path)

        token = _DECIDING.set(mount)
        try:
            return entry.gate.authorize(user_info, path, host)
        finally:
            _DECIDING.reset(token)


def _dispatcher() -> GateDispatcher | None:
    import panel as pn

    current = pn.config.authorize_callback
    return current if isinstance(current, GateDispatcher) else None


def install_gate(
    gate: AccessGate, mount: str = "", *, pages: Callable[..., t.Any] | None = None
) -> None:
    """Register *gate*, and the app's *pages* rules, for the requests under *mount*.

    The first call makes a `GateDispatcher` Panel's ``authorize_callback``,
    keeping the callback the host set to run after the gate. *gate*'s
    ``url_prefix`` is the server's prefix followed by *mount*. Apps on
    different mounts each decide for their own requests. Installing the gate
    of the same app on its mount again (the same *key*) replaces it; the gate
    of another app on the same mount, which may read another directory, can't
    decide for the first one's requests or the other way around, so then both
    refuse everyone until the process is restarted; it is logged as an error.
    """
    import panel as pn

    check_mount(mount)
    if mount and not gate.url_prefix.endswith(mount):
        raise ValueError(f"The gate's URL prefix {gate.url_prefix!r} does not end with {mount!r}")
    gate.mount = mount
    with _INSTALL_LOCK:
        dispatcher = _dispatcher()
        if dispatcher is None:
            dispatcher = GateDispatcher(pn.config.authorize_callback)
        installed = dispatcher._mounts.get(mount)
        if installed is not None and (
            installed.gate.conflict or installed.gate.key is None or installed.gate.key != gate.key
        ):
            logger.error(
                "Two FlowDash apps with different projects or databases are served on %r "
                "in one process and sign-in limits who gets in: everyone is refused there. "
                "Serve each app on its own path.",
                mount or "/",
            )
            installed.gate.conflict = gate.conflict = True
        dispatcher._mounts = {**dispatcher._mounts, mount: _Mounted(gate, pages)}
        pn.config.authorize_callback = dispatcher


def set_session_mount(doc: t.Any, mount: str) -> None:
    """Record that the app of the session *doc* is served on *mount*."""
    setattr(doc, _SESSION_MOUNT, check_mount(mount))


def session_mount(doc: t.Any = None) -> str | None:
    """Return the mount of the session *doc* (the current one by default), if recorded."""
    if doc is None:
        import panel as pn

        doc = pn.state.curdoc
    return None if doc is None else getattr(doc, _SESSION_MOUNT, None)


def mount_gate(mount: str | None) -> AccessGate | None:
    """Return the gate installed on *mount*; with None, the only one installed, if any."""
    dispatcher = _dispatcher()
    if dispatcher is None:
        return None
    mounts = dispatcher.mounts
    if mount is None and len(mounts) == 1:
        mount = next(iter(mounts))
    entry = mounts.get(mount) if mount is not None else None
    return None if entry is None else entry.gate


def gate_for(doc: t.Any = None) -> AccessGate | None:
    """Return the gate of the session *doc*'s app.

    Without *doc*: the gate deciding the request being authorized, else the
    gate of the current session's app, else the only gate installed.
    """
    mount = None if doc is not None else _DECIDING.get()
    if mount is None:
        mount = session_mount(doc)
    return mount_gate(mount)


def request_gate(path: str) -> tuple[AccessGate | None, Callable[..., t.Any] | None]:
    """Return the gate deciding requests to *path* and the host's own ``authorize_callback``."""
    import panel as pn

    dispatcher = _dispatcher()
    if dispatcher is None:
        return None, pn.config.authorize_callback
    found = dispatcher.entry_for(path or "/")
    return (None if found is None else found[1].gate), dispatcher._flowdash_inner


def mounted_gate(mount: str) -> tuple[AccessGate | None, Callable[..., t.Any] | None]:
    """Return the gate installed on *mount* and the host's own ``authorize_callback``.

    Raises LookupError when FlowDash apps are installed but none on *mount*,
    so routes served with an app that was never built refuse everyone.
    """
    import panel as pn

    dispatcher = _dispatcher()
    if dispatcher is None:
        return None, pn.config.authorize_callback
    entry = dispatcher.mounts.get(check_mount(mount))
    if entry is None:
        raise LookupError(f"No FlowDash app is installed on {mount or '/'!r}")
    return entry.gate, dispatcher._flowdash_inner


def installed_gate() -> AccessGate | None:
    """Return the gate of the current session or request, or the only one installed (`gate_for`)."""
    return gate_for()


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
    "DirectoryUnavailable",
    "GateDispatcher",
    "Invite",
    "Person",
    "UserDirectory",
    "access_settings",
    "check_mount",
    "decide",
    "directory_admins",
    "directory_url",
    "email_unverified",
    "env_admins",
    "gate_for",
    "install_gate",
    "installed_gate",
    "is_email",
    "mount_gate",
    "mounted_gate",
    "normalize_email",
    "open_directory",
    "request_gate",
    "saved_access",
    "session_mount",
    "set_session_mount",
    "signed_in_email",
    "split_emails",
]
