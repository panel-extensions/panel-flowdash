"""Per-page and per-dashboard authorization.

The module defines a small, self-contained authorization model shared by both
code-authored pages (permissions declared on the ``@register`` decorator) and
runtime-created dashboards (permissions persisted in the store):

- :class:`Identity` — the resolved principal for a session (OAuth user, system
  user, resolved ``user`` and the set of ``groups`` it belongs to).
- :class:`Permission` — an allow/deny rule set keyed on users and groups.
- :class:`AuthConfig` — project-level configuration controlling how groups are
  discovered and which groups may administer any dashboard.
- :func:`resolve_identity` — builds an :class:`Identity` from the live Panel
  session plus the ``AuthConfig``.
- :func:`is_authorized` — evaluates a :class:`Permission` against an
  :class:`Identity`.

The same :func:`is_authorized` evaluator serves pages, dashboards and (in the
future) components, so the semantics only ever live in one place.
"""

from __future__ import annotations

import getpass
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import panel as pn

if TYPE_CHECKING:
    from panel_flowdash.registry import RegistryEntry

logger = logging.getLogger("panel_flowdash")

ANONYMOUS_USER = "anonymous"

# Claim keys commonly used by IdPs to carry group/role membership. Projects can
# extend or replace this via ``AuthConfig.group_claims``.
DEFAULT_GROUP_CLAIMS: tuple[str, ...] = ("groups", "roles")


def _names(value: Any, label: str) -> frozenset[str]:
    """Normalize a configured name list, treating a lone string as one name.

    Iterating a string would otherwise turn ``"bob"`` into ``{"b", "o"}``.
    """
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value}) if value else frozenset()
    if not isinstance(value, Iterable) or isinstance(value, dict):
        raise TypeError(f"{label} must be a list of names, got {type(value).__name__}.")
    return frozenset(str(v) for v in value if v)


def _flag(value: Any, label: str) -> bool:
    """Read a configured boolean, refusing values whose truthiness is misleading."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise TypeError(f"{label} must be True or False, got {value!r}.")


@dataclass(frozen=True)
class Permission:
    """An allow/deny rule set evaluated against an :class:`Identity`.

    The rule fields match either the resolved ``user`` (OAuth login *or* system
    user) or one of the identity's ``groups``. An empty ``Permission`` declares
    no constraints and defers entirely to the caller's default policy.

    ``allow_edit_users`` and ``allow_edit_groups`` only apply to dashboards:
    they grant editing (which includes viewing) on top of the view rules,
    without restricting who else may view.
    """

    allow_users: frozenset[str] = field(default_factory=frozenset)
    allow_groups: frozenset[str] = field(default_factory=frozenset)
    deny_users: frozenset[str] = field(default_factory=frozenset)
    deny_groups: frozenset[str] = field(default_factory=frozenset)
    allow_edit_users: frozenset[str] = field(default_factory=frozenset)
    allow_edit_groups: frozenset[str] = field(default_factory=frozenset)

    @property
    def is_empty(self) -> bool:
        """Whether the permission declares no allow, deny or edit rules."""
        return not (
            self.allow_users
            or self.allow_groups
            or self.deny_users
            or self.deny_groups
            or self.allow_edit_users
            or self.allow_edit_groups
        )

    @classmethod
    def from_spec(
        cls,
        *,
        allow_users: Iterable[str] | None = None,
        allow_groups: Iterable[str] | None = None,
        deny_users: Iterable[str] | None = None,
        deny_groups: Iterable[str] | None = None,
        allow_edit_users: Iterable[str] | None = None,
        allow_edit_groups: Iterable[str] | None = None,
    ) -> Permission:
        """Build a :class:`Permission` from loosely-typed iterables."""
        return cls(
            allow_users=_names(allow_users, "allow_users"),
            allow_groups=_names(allow_groups, "allow_groups"),
            deny_users=_names(deny_users, "deny_users"),
            deny_groups=_names(deny_groups, "deny_groups"),
            allow_edit_users=_names(allow_edit_users, "allow_edit_users"),
            allow_edit_groups=_names(allow_edit_groups, "allow_edit_groups"),
        )

    def to_dict(self) -> dict[str, list[str]]:
        """Serialize to sorted lists for JSON persistence."""
        return {
            "allow_users": sorted(self.allow_users),
            "allow_groups": sorted(self.allow_groups),
            "deny_users": sorted(self.deny_users),
            "deny_groups": sorted(self.deny_groups),
            "allow_edit_users": sorted(self.allow_edit_users),
            "allow_edit_groups": sorted(self.allow_edit_groups),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Permission:
        """Deserialize from a (possibly ``None`` or partial) mapping."""
        data = data or {}
        return cls.from_spec(
            allow_users=data.get("allow_users"),
            allow_groups=data.get("allow_groups"),
            deny_users=data.get("deny_users"),
            deny_groups=data.get("deny_groups"),
            allow_edit_users=data.get("allow_edit_users"),
            allow_edit_groups=data.get("allow_edit_groups"),
        )

    def grants_edit(self, identity: Identity) -> bool:
        """Whether an edit rule names *identity*; deny rules are not consulted."""
        return identity.is_user(self.allow_edit_users) or identity.in_groups(
            self.allow_edit_groups
        )


@dataclass(frozen=True)
class Identity:
    """The resolved principal for a session."""

    user: str
    oauth_user: str | None = None
    system_user: str | None = None
    groups: frozenset[str] = field(default_factory=frozenset)
    user_info: dict[str, Any] = field(default_factory=dict)

    @property
    def user_names(self) -> frozenset[str]:
        """All names this identity may be referenced by in a rule."""
        names = {self.user}
        if self.oauth_user:
            names.add(self.oauth_user)
        if self.system_user:
            names.add(self.system_user)
        return frozenset(names)

    def in_groups(self, groups: Iterable[str]) -> bool:
        """Whether the identity belongs to any of *groups*."""
        return bool(self.groups & frozenset(groups))

    def is_user(self, users: Iterable[str]) -> bool:
        """Whether the identity matches any of *users* (OAuth or system name)."""
        return bool(self.user_names & frozenset(users))


@dataclass(frozen=True)
class AuthConfig:
    """Project-level authorization configuration.

    Loaded from the project's ``__init__.py`` by the serve command. All fields
    are optional; the defaults reproduce the pre-auth behavior (allow by
    default, groups read from the standard claim keys, no admin groups).
    """

    group_claims: tuple[str, ...] = DEFAULT_GROUP_CLAIMS
    user_groups: dict[str, frozenset[str]] = field(default_factory=dict)
    resolve_groups: Callable[[Identity], Iterable[str]] | None = None
    admin_groups: frozenset[str] = field(default_factory=frozenset)
    default_allow: bool = True

    @classmethod
    def from_module(cls, module: Any) -> AuthConfig:
        """Build an :class:`AuthConfig` from names on a project ``__init__``.

        Reads ``group_claims``, ``user_groups``, ``resolve_groups``,
        ``admin_groups`` and ``default_allow`` if present, falling back to the
        defaults otherwise. Missing module or names yield a default config.
        """
        if module is None:
            return cls()
        group_claims = getattr(module, "group_claims", None)
        if isinstance(group_claims, str):
            group_claims = [group_claims]
        _names(group_claims, "group_claims")
        raw_user_groups = getattr(module, "user_groups", None) or {}
        if not isinstance(raw_user_groups, dict):
            raise TypeError("user_groups must map user names to lists of groups.")
        user_groups = {
            user: _names(groups, f"user_groups[{user!r}]")
            for user, groups in raw_user_groups.items()
        }
        return cls(
            group_claims=tuple(group_claims) if group_claims else DEFAULT_GROUP_CLAIMS,
            user_groups=user_groups,
            resolve_groups=getattr(module, "resolve_groups", None),
            admin_groups=_names(getattr(module, "admin_groups", None), "admin_groups"),
            default_allow=_flag(getattr(module, "default_allow", True), "default_allow"),
        )


def _system_user() -> str | None:
    """Return the OS account running the server, or ``None`` if undetermined."""
    try:
        return getpass.getuser()
    except Exception:
        return None


def _groups_from_claims(user_info: dict[str, Any], group_claims: Iterable[str]) -> set[str]:
    """Extract group names from the user_info claims dict.

    A claim value may be a list of strings or a single comma/space-delimited
    string; both shapes are normalized to a set of names.
    """
    groups: set[str] = set()
    for claim in group_claims:
        value = user_info.get(claim)
        if value is None:
            continue
        if isinstance(value, str):
            groups.update(part for part in value.replace(",", " ").split() if part)
        elif isinstance(value, Iterable):
            groups.update(str(v) for v in value if v)
    return groups


def resolve_identity(auth_config: AuthConfig | None = None) -> Identity:
    """Resolve the current session's :class:`Identity`.

    Prefers the OAuth login (``pn.state.user``) when a real provider populated
    it; otherwise falls back to the system user, then to ``"anonymous"``. The
    system user is only part of the identity when there is no OAuth login, so a
    signed-in user never inherits the server account's dashboards or groups.
    Groups are the union of claim-derived groups, the static ``user_groups``
    entry for the resolved user and any dynamic ``resolve_groups`` callback.
    """
    auth_config = auth_config or AuthConfig()

    oauth_user = pn.state.user or None
    # Panel sets pn.state.user to a non-None placeholder when no provider is
    # configured; treat the well-known anonymous sentinel as "no OAuth user".
    if oauth_user in (ANONYMOUS_USER, "anonymous"):
        oauth_user = None

    system_user = None if oauth_user else _system_user()
    user = oauth_user or system_user or ANONYMOUS_USER

    user_info = dict(pn.state.user_info or {})
    groups = _groups_from_claims(user_info, auth_config.group_claims)
    groups |= set(auth_config.user_groups.get(user, ()))

    identity = Identity(
        user=user,
        oauth_user=oauth_user,
        system_user=system_user,
        groups=frozenset(groups),
        user_info=user_info,
    )

    if auth_config.resolve_groups is not None:
        try:
            extra = auth_config.resolve_groups(identity)
        except Exception:
            logger.exception("resolve_groups callback failed")
            extra = None
        if extra:
            groups |= set(extra)
            identity = Identity(
                user=user,
                oauth_user=oauth_user,
                system_user=system_user,
                groups=frozenset(groups),
                user_info=user_info,
            )

    return identity


def is_authorized(
    permission: Permission | None,
    identity: Identity,
    *,
    default_allow: bool = True,
    owner: str | None = None,
) -> bool:
    """Evaluate *permission* against *identity*.

    Order of precedence:

    1. A matching ``deny_users``/``deny_groups`` rule denies access (deny always
       wins, even for the owner).
    2. The *owner*, if given and matching, is allowed.
    3. An identity granted editing (``allow_edit_users``/``allow_edit_groups``)
       is allowed, since editing includes viewing.
    4. Any ``allow_users``/``allow_groups`` rule present: allowed iff the
       identity matches at least one of them.
    5. No allow/deny rules at all: fall back to *default_allow*.
    """
    if permission is None:
        permission = Permission()

    if permission.deny_users and identity.is_user(permission.deny_users):
        return False
    if permission.deny_groups and identity.in_groups(permission.deny_groups):
        return False

    if owner is not None and owner in identity.user_names:
        return True

    if permission.grants_edit(identity):
        return True

    if permission.allow_users or permission.allow_groups:
        if permission.allow_users and identity.is_user(permission.allow_users):
            return True
        if permission.allow_groups and identity.in_groups(permission.allow_groups):
            return True
        return False

    return default_allow


def evaluate_permission(
    permission: Permission | None,
    identity: Identity | None,
    *,
    is_admin: bool = False,
    default_allow: bool = True,
) -> bool:
    """Evaluate a resource *permission* against *identity* with admin bypass for allowlists.

    Order of precedence:

    1. An empty or ``None`` permission defers to *default_allow*.
    2. A non-empty permission without an *identity* fails closed (False).
    3. Explicit deny (``deny_users`` / ``deny_groups``) denies, even for admins.
    4. Admins (``is_admin=True``) pass allowlists unless denied in step 3.
    5. Otherwise delegates to :func:`is_authorized` with *default_allow*.
    """
    if permission is None or permission.is_empty:
        return default_allow
    if identity is None:
        return False
    if permission.deny_users and identity.is_user(permission.deny_users):
        return False
    if permission.deny_groups and identity.in_groups(permission.deny_groups):
        return False
    if is_admin:
        return True
    return is_authorized(permission, identity, default_allow=default_allow)


def permission_lockout_reason(
    permission: Permission | None,
    identity: Identity | None,
    *,
    is_admin: bool = True,
) -> str | None:
    """Return why saving *permission* would lock out *identity*, or None if allowed."""
    if permission is None or permission.is_empty:
        return None
    if evaluate_permission(permission, identity, is_admin=is_admin):
        return None
    if identity is None:
        return "This rule cannot be saved because your user identity is unknown."
    if permission.deny_users and identity.is_user(permission.deny_users):
        matched = sorted(identity.user_names & permission.deny_users)
        return (
            f"Saving this rule would lock you out because deny_users includes "
            f"{', '.join(matched)} (deny rules apply even to admins)."
        )
    if permission.deny_groups and identity.in_groups(permission.deny_groups):
        matched = sorted(identity.groups & permission.deny_groups)
        return (
            f"Saving this rule would lock you out because deny_groups includes "
            f"{', '.join(matched)} (deny rules apply even to admins)."
        )
    return "Saving this rule would lock you out of this resource."


def can_administer(identity: Identity, owner: str, admin_groups: Iterable[str]) -> bool:
    """Whether *identity* may administer a resource owned by *owner*.

    The owner and members of *admin_groups* may administer a resource; nobody
    else may. In an auth-less deployment every session resolves to the same
    system user, which owns every dashboard it creates, so such a deployment
    stays fully editable without configuring admin groups.
    """
    if owner in identity.user_names:
        return True
    return identity.in_groups(admin_groups)


def can_edit(
    permission: Permission | None,
    identity: Identity,
    owner: str,
    admin_groups: Iterable[str],
) -> bool:
    """Whether *identity* may edit the contents of a dashboard owned by *owner*.

    Everyone who may administer it may edit it. Otherwise the identity must
    match an ``allow_edit_users``/``allow_edit_groups`` rule and no deny rule.
    Editing covers changing and saving the canvas and the dashboard settings,
    not renaming, deleting or sharing it, which stay administration.
    """
    if can_administer(identity, owner, admin_groups):
        return True
    permission = permission or Permission()
    if identity.is_user(permission.deny_users) or identity.in_groups(permission.deny_groups):
        return False
    return permission.grants_edit(identity)


def entry_authorized(
    entry: RegistryEntry,
    identity: Identity,
    *,
    default_allow: bool = True,
    load: bool = True,
) -> bool:
    """Whether *identity* may access a code-authored page or component.

    A ``@register`` call whose rules could not be read from the source without
    importing it (``allow_groups=ADMINS``, ``authorize=...``) leaves the entry's
    rules pending. With *load* such an entry is imported here so its decorator
    supplies the real rules; pass ``load=False`` on paths that must not import
    synchronously (listings rendered on the event loop), which treats a
    pending entry as denied until something else imports it. A pending entry
    whose import already failed is denied without importing it again.
    """
    if entry.metadata.auth_pending:
        if not load or entry.load_error is not None:
            return False
        try:
            entry.load()
        except Exception:
            logger.exception("Could not import '%s' to resolve its permissions", entry.app_id)
            return False
        if entry.metadata.auth_pending:
            logger.error(
                "'%s' declares permissions that could not be resolved; denying access",
                entry.app_id,
            )
            return False
    authorize = entry.metadata.authorize
    if authorize is not None:
        try:
            return bool(authorize(identity))
        except Exception:
            logger.exception("authorize callback failed for '%s'", entry.app_id)
            return False
    return is_authorized(entry.metadata.permission, identity, default_allow=default_allow)


def path_permission_lookup(
    registry: dict[str, RegistryEntry],
) -> dict[str, Permission]:
    """Map each page's URL path to its declared :class:`Permission`.

    A snapshot of the declared rule fields; use :func:`entry_authorized` to
    evaluate an entry, which also honors ``authorize`` and pending rules.
    """
    lookup: dict[str, Permission] = {}
    for entry in registry.values():
        if not entry.metadata.page:
            continue
        lookup[entry.page_path] = entry.metadata.permission
    return lookup


def make_authorize_callback(
    registry: dict[str, RegistryEntry],
    auth_config: AuthConfig | Callable[[], AuthConfig],
    *,
    denied_route: str | None = None,
    url_prefix: str = "",
) -> Callable[[dict[str, Any] | None, str], bool | str]:
    """Build a Panel ``config.authorize_callback`` gating page routes.

    The returned callback authorizes direct HTTP access to code-authored page
    URLs against the resolved identity. Non-page routes (``/components``,
    ``/asset/...`` and unknown paths) always pass here and are gated in-app,
    where per-dashboard permissions and richer denied views live.

    Rules are read from the registry entry on every request, so metadata
    refreshed by importing a module takes effect immediately.

    *auth_config* may be a callable returning the config in force, e.g. one
    the project file layers settings under, read on every request.

    ``url_prefix`` strips a server route prefix from the request path before
    matching against registry page paths.

    With ``denied_route``, a refused request is redirected there (under
    ``url_prefix``) with the page's path in the ``page`` query parameter, so
    the app can explain the refusal in its own page rather than Panel's
    generic authorization error.
    """
    pages = {entry.page_path: entry for entry in registry.values() if entry.metadata.page}

    def authorize(user_info: dict[str, Any] | None, path: str = "") -> bool | str:
        route = path or ""
        if url_prefix and route.startswith(url_prefix):
            route = route[len(url_prefix) :]
        route = "/" + route.strip("/") if route.strip("/") else "/"
        entry = pages.get(route)
        if entry is None:
            # Not a code-authored page route; gated in-app if at all.
            return True
        try:
            config = auth_config() if callable(auth_config) else auth_config
        except Exception:
            # An authorization config that cannot be read denies rather than allows.
            logger.exception("Denying %s: the authorization config cannot be read.", route)
            return False
        identity = resolve_identity(config)
        if entry_authorized(entry, identity, default_allow=config.default_allow):
            return True
        if denied_route is None:
            return False
        return f"{url_prefix}{denied_route}?{urlencode({'page': route})}"

    return authorize
