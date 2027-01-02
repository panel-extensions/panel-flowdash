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

import asyncio
import concurrent.futures
import contextvars
import dataclasses
import functools
import getpass
import hashlib
import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.request
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, urlencode, urlsplit

import panel as pn
from bokeh.server.auth_provider import AuthProvider
from panel.auth import decode_token
from tornado.web import decode_signed_value

from panel_flowdash._request import parse_ip, real_request, request_header, socket_peer
from panel_flowdash._threads import SharedThreadPool
from panel_flowdash.secret_store import SecretError, is_secret, resolve_secret
from panel_flowdash.value_text import redact_secrets

if TYPE_CHECKING:
    from panel_flowdash.registry import RegistryEntry

logger = logging.getLogger("panel_flowdash")

ANONYMOUS_USER = "anonymous"

# Claim keys commonly used by IdPs to carry group/role membership. Projects can
# extend or replace this via ``AuthConfig.group_claims``.
DEFAULT_GROUP_CLAIMS: tuple[str, ...] = ("groups", "roles")

# How IdP group values absent from ``AuthConfig.group_map`` are handled.
UNMAPPED_GROUPS_MODES: tuple[str, ...] = ("pass", "drop")

# Defaults and safety bounds for Microsoft Graph overage lookups.
DEFAULT_GRAPH_TIMEOUT = 5.0
DEFAULT_GRAPH_CACHE_TTL = 3600.0
_GRAPH_FAILURE_CACHE_TTL = 60.0
_GRAPH_INFLIGHT_WAIT_GRACE = 1.0
_MAX_GRAPH_PAGES = 20
_MAX_GRAPH_RESPONSE_BYTES = 10 * 1024 * 1024
_MAX_GROUP_CACHE_ENTRIES = 4096
_MAX_WARNED_KEYS = 4096
_ENTRA_TOKEN_HOST = "login.microsoftonline.com"
_ENTRA_GRAPH_HOST = "graph.microsoft.com"
_SAFE_TENANT_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*$")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
ENTRA_GRAPH_KEYS: tuple[str, ...] = (
    "tenant_id",
    "client_id",
    "client_secret",
    "timeout",
    "cache_ttl",
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so credentials and bearer tokens never leave the target host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"Refused HTTP {code} redirect during Microsoft Graph request.",
            headers,
            fp,
        )


_GRAPH_HTTP_OPENER = urllib.request.build_opener(_NoRedirectHandler())
_GRAPH_EXECUTOR_WORKERS = 8


@dataclass
class _InflightGraphLookup:
    event: threading.Event
    result_box: list[frozenset[str]]
    waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[frozenset[str]]]]


_EntraCacheKey = tuple[str, str, str, tuple[Any, ...]]

_GRAPH_CACHE_LOCK = threading.Lock()
_GRAPH_TOKEN_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}
_GRAPH_GROUP_CACHE: dict[_EntraCacheKey, tuple[float, frozenset[str]]] = {}
_GRAPH_INFLIGHT: dict[_EntraCacheKey, _InflightGraphLookup] = {}
_REQUEST_GRAPH_CACHE: weakref.WeakKeyDictionary[Any, dict[_EntraCacheKey, frozenset[str]]] = (
    weakref.WeakKeyDictionary()
)
_WARNED_LOCK = threading.Lock()
_WARNED_KEYS: dict[Any, None] = {}


_GRAPH_EXECUTOR: concurrent.futures.ThreadPoolExecutor | None = None
_GRAPH_EXECUTOR_LOCK = threading.Lock()


def _entra_graph_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Return the dedicated bounded thread pool for Microsoft Graph lookups."""
    global _GRAPH_EXECUTOR
    with _GRAPH_EXECUTOR_LOCK:
        if _GRAPH_EXECUTOR is None:
            _GRAPH_EXECUTOR = SharedThreadPool(
                max_workers=_GRAPH_EXECUTOR_WORKERS,
                thread_name_prefix="flowdash-entra-graph",
            )
        return _GRAPH_EXECUTOR


def _warn_once(key: Any, msg: str, *args: Any) -> None:
    """Log *msg* at WARNING level once per process for *key*."""
    with _WARNED_LOCK:
        if key in _WARNED_KEYS:
            return
        if len(_WARNED_KEYS) >= _MAX_WARNED_KEYS:
            _WARNED_KEYS.pop(next(iter(_WARNED_KEYS)))
        _WARNED_KEYS[key] = None
    logger.warning(msg, *args)


def _clear_auth_warnings() -> None:
    """Reset the per-process warning deduplication cache (for tests)."""
    with _WARNED_LOCK:
        _WARNED_KEYS.clear()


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
class GroupSources:
    """Where `resolve_identity` found a session's groups, besides its sign-in claims.

    *graph* are the raw groups Microsoft Graph gave for an Entra overage,
    *header* the name of the trusted proxy's group header with the raw groups
    it carried, *callback* those ``resolve_groups`` added and *directory* those
    the user directory gives (see `panel_flowdash.users.AccessGate.groups_for`).
    """

    graph: frozenset[str] = frozenset()
    header: tuple[str, frozenset[str]] | None = None
    callback: frozenset[str] = frozenset()
    directory: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Identity:
    """The resolved principal for a session."""

    user: str
    oauth_user: str | None = None
    system_user: str | None = None
    groups: frozenset[str] = field(default_factory=frozenset)
    user_info: dict[str, Any] = field(default_factory=dict)
    #: The groups the sign-in provider (claims, Graph, a trusted header, as
    #: mapped) and the ``resolve_groups`` callback give: those Admin > Users
    #: can't take away.
    provider_groups: frozenset[str] = field(default_factory=frozenset, repr=False, compare=False)
    # What `resolve_identity` built `groups` from, so `regroup` can build them
    # again under another `AuthConfig`. None for an identity made otherwise.
    sources: GroupSources | None = field(default=None, repr=False, compare=False)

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
        return bool(groups) and not self.groups.isdisjoint(groups)

    def is_user(self, users: Iterable[str]) -> bool:
        """Whether the identity matches any of *users* (OAuth or system name)."""
        return bool(users) and not self.user_names.isdisjoint(users)


def is_valid_entra_tenant(value: Any) -> bool:
    """Whether *value* is a valid Microsoft Entra tenant GUID or domain name."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and bool(_SAFE_TENANT_RE.fullmatch(value.strip()))
    )


def is_valid_graph_timeout(value: Any) -> bool:
    """Whether *value* is a finite positive number of seconds."""
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value > 0
    )


def is_valid_graph_cache_ttl(value: Any) -> bool:
    """Whether *value* is a finite non-negative number of seconds."""
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value >= 0
    )


def normalize_group_map(value: Any) -> dict[str, frozenset[str]]:
    """Validate and normalize a mapping from IdP group values to FlowDash group names."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("group_map must map IdP group values to FlowDash group names.")
    normalized: dict[str, frozenset[str]] = {}
    for raw_key, target in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise TypeError(f"group_map keys must be non-empty strings, got {raw_key!r}.")
        if isinstance(target, str):
            if not target.strip():
                raise ValueError(
                    f"group_map[{raw_key!r}] must be a non-empty group name or list of group names."
                )
            normalized[raw_key] = frozenset({target})
        elif isinstance(target, Iterable) and not isinstance(target, (Mapping, bytes, bytearray)):
            targets: set[str] = set()
            for item in target:
                if not isinstance(item, str) or not item.strip():
                    raise TypeError(
                        f"group_map[{raw_key!r}] entries must be non-empty strings, got {item!r}."
                    )
                targets.add(item)
            normalized[raw_key] = frozenset(targets)
        else:
            raise TypeError(
                f"group_map[{raw_key!r}] must be a group name or list of group names, "
                f"got {type(target).__name__}."
            )
    return normalized


@dataclass(frozen=True)
class EntraGraphConfig:
    """Microsoft Graph credentials for resolving Microsoft Entra ID group overage.

    Entra ID omits the ``groups`` claim and sends ``_claim_names`` (over 200
    groups in a JWT) or ``hasgroups: true`` (implicit flow) when groups exceed
    token limits. With this config set, FlowDash exchanges the app credentials
    for a Microsoft Graph token and fetches the user's transitive group object
    IDs, cached in memory for ``cache_ttl`` seconds, with brief failure caching
    and single-flight coalescing per login. Under ``flowdash serve`` the lookup
    runs on a background thread pool, off the Tornado IOLoop; served any other
    way it runs synchronously on the IOLoop, bounded by ``timeout``.

    ``client_secret`` may be a plain string (in Python code) or a
    ``${VARIABLE}`` / Fernet-encrypted secret from ``panel_flowdash.secret_store``.
    """

    tenant_id: str
    client_id: str
    client_secret: Any = field(repr=False)
    timeout: float = DEFAULT_GRAPH_TIMEOUT
    cache_ttl: float = DEFAULT_GRAPH_CACHE_TTL

    def __post_init__(self) -> None:
        """Validate credentials and timing bounds."""
        if not is_valid_entra_tenant(self.tenant_id):
            raise ValueError(
                "entra_graph.tenant_id must be a Microsoft Entra tenant ID or domain."
            )
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("entra_graph.client_id must be a non-empty string.")
        if not (
            (isinstance(self.client_secret, str) and self.client_secret.strip())
            or is_secret(self.client_secret)
        ):
            raise ValueError(
                "entra_graph.client_secret must be a non-empty secret string, "
                "${VARIABLE} reference, or encrypted secret."
            )
        if not is_valid_graph_timeout(self.timeout):
            raise ValueError("entra_graph.timeout must be a finite positive number of seconds.")
        if not is_valid_graph_cache_ttl(self.cache_ttl):
            raise ValueError(
                "entra_graph.cache_ttl must be a finite non-negative number of seconds."
            )
        object.__setattr__(self, "tenant_id", self.tenant_id.strip())
        object.__setattr__(self, "client_id", self.client_id.strip())
        object.__setattr__(self, "timeout", float(self.timeout))
        object.__setattr__(self, "cache_ttl", float(self.cache_ttl))

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> EntraGraphConfig:
        """Build an :class:`EntraGraphConfig` from a mapping (e.g. YAML or ``__init__.py``)."""
        if not isinstance(data, Mapping):
            raise TypeError(
                "entra_graph must be a mapping with tenant_id, client_id, client_secret."
            )
        allowed = set(ENTRA_GRAPH_KEYS)
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise ValueError(
                f"Unknown entra_graph setting(s): {', '.join(unknown)}; "
                f"known: {', '.join(sorted(allowed))}."
            )
        missing = [k for k in ("tenant_id", "client_id", "client_secret") if k not in data]
        if missing:
            raise ValueError(f"entra_graph is missing required setting(s): {', '.join(missing)}.")
        return cls(
            tenant_id=data["tenant_id"],
            client_id=data["client_id"],
            client_secret=data["client_secret"],
            timeout=data.get("timeout", DEFAULT_GRAPH_TIMEOUT),
            cache_ttl=data.get("cache_ttl", DEFAULT_GRAPH_CACHE_TTL),
        )


def clear_entra_graph_cache() -> None:
    """Clear the in-memory Microsoft Graph token and overage group caches."""
    with _GRAPH_CACHE_LOCK:
        _GRAPH_TOKEN_CACHE.clear()
        _GRAPH_GROUP_CACHE.clear()
        _REQUEST_GRAPH_CACHE.clear()


@dataclass(frozen=True)
class AuthConfig:
    """Project-level authorization configuration.

    Loaded from the project's ``__init__.py`` by the serve command and layered
    with the project file's ``permissions`` section. All fields are optional;
    the defaults reproduce the pre-auth behavior (allow by default, groups read
    from the standard claim keys, unmapped groups passed through, no admin groups).
    """

    group_claims: tuple[str, ...] = DEFAULT_GROUP_CLAIMS
    user_groups: dict[str, frozenset[str]] = field(default_factory=dict)
    resolve_groups: Callable[[Identity], Iterable[str]] | None = None
    admin_groups: frozenset[str] = field(default_factory=frozenset)
    default_allow: bool = True
    group_map: dict[str, frozenset[str]] = field(default_factory=dict)
    unmapped_groups: Literal["pass", "drop"] = "pass"
    entra_graph: EntraGraphConfig | None = None
    group_header: str | None = None

    def __post_init__(self) -> None:
        """Normalize group mapping, overage config and proxy header settings."""
        object.__setattr__(self, "group_map", normalize_group_map(self.group_map))
        if self.unmapped_groups not in UNMAPPED_GROUPS_MODES:
            raise ValueError(
                f"unmapped_groups must be one of {UNMAPPED_GROUPS_MODES!r}, "
                f"got {self.unmapped_groups!r}."
            )
        if isinstance(self.entra_graph, Mapping):
            object.__setattr__(
                self, "entra_graph", EntraGraphConfig.from_mapping(self.entra_graph)
            )
        elif self.entra_graph is not None and not isinstance(self.entra_graph, EntraGraphConfig):
            raise TypeError(
                f"entra_graph must be an EntraGraphConfig or mapping, "
                f"got {type(self.entra_graph).__name__}."
            )
        if self.group_header is not None:
            if not isinstance(self.group_header, str):
                raise TypeError(
                    f"group_header must be a header name string, "
                    f"got {type(self.group_header).__name__}."
                )
            stripped = self.group_header.strip()
            object.__setattr__(self, "group_header", stripped or None)
        if self.group_map and self.unmapped_groups == "pass" and self.admin_groups:
            mapped_targets = frozenset().union(*self.group_map.values())
            overlapping = sorted(mapped_targets & frozenset(self.admin_groups))
            if overlapping:
                _warn_once(
                    ("admin_group_map_collision", tuple(overlapping)),
                    "group_map maps IdP groups to admin_groups (%s) while unmapped_groups is "
                    "'pass'. Any unmapped IdP group, role, or trusted header literally named %s "
                    "will also grant admin access; set unmapped_groups='drop' to restrict admin "
                    "access to mapped IdP groups.",
                    ", ".join(overlapping),
                    ", ".join(repr(g) for g in overlapping),
                )

    @classmethod
    def from_module(cls, module: Any) -> AuthConfig:
        """Build an :class:`AuthConfig` from names on a project ``__init__``.

        Reads ``group_claims``, ``user_groups``, ``resolve_groups``,
        ``admin_groups``, ``default_allow``, ``group_map``,
        ``unmapped_groups``, ``entra_graph`` and ``group_header`` if present,
        falling back to the defaults otherwise. Missing module or names yield
        a default config.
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
        raw_entra = getattr(module, "entra_graph", None)
        entra_graph = (
            EntraGraphConfig.from_mapping(raw_entra)
            if isinstance(raw_entra, Mapping)
            else raw_entra
        )
        return cls(
            group_claims=tuple(group_claims) if group_claims else DEFAULT_GROUP_CLAIMS,
            user_groups=user_groups,
            resolve_groups=getattr(module, "resolve_groups", None),
            admin_groups=_names(getattr(module, "admin_groups", None), "admin_groups"),
            default_allow=_flag(getattr(module, "default_allow", True), "default_allow"),
            group_map=normalize_group_map(getattr(module, "group_map", None)),
            unmapped_groups=getattr(module, "unmapped_groups", "pass"),
            entra_graph=entra_graph,
            group_header=getattr(module, "group_header", None),
        )


def _system_user() -> str | None:
    """Return the OS account running the server, or ``None`` if undetermined."""
    try:
        return getpass.getuser()
    except Exception:
        return None


def _groups_from_claims(user_info: Mapping[str, Any], group_claims: Iterable[str]) -> set[str]:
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
        elif isinstance(value, Iterable) and not isinstance(value, (Mapping, bytes, bytearray)):
            groups.update(str(v) for v in value if v)
    return groups


def _map_groups(
    raw_groups: Iterable[str],
    group_map: Mapping[str, frozenset[str]],
    unmapped_groups: str = "pass",
) -> set[str]:
    """Translate IdP group values through *group_map* per *unmapped_groups*."""
    mapped: set[str] = set()
    for raw in raw_groups:
        if raw in group_map:
            mapped.update(group_map[raw])
        elif unmapped_groups == "pass":
            mapped.add(raw)
    return mapped


def _has_entra_group_overage(user_info: Mapping[str, Any]) -> bool:
    """Whether *user_info* carries Microsoft Entra ID's group overage indicator.

    Entra ID omits ``groups`` and sends ``_claim_names: {"groups": ...}`` (over
    200 groups in a JWT) or ``hasgroups: true`` (implicit flow).
    """
    claim_names = user_info.get("_claim_names")
    if isinstance(claim_names, Mapping) and "groups" in claim_names:
        return True
    return user_info.get("hasgroups") is True and not user_info.get("groups")


def _entra_user_id(user_info: Mapping[str, Any]) -> str | None:
    """Return the immutable Entra ID object ID (``oid``) from *user_info*, or ``None``.

    Mutable claims such as ``upn``, ``preferred_username``, and ``email`` are
    deliberately never used to key Microsoft Graph authorization lookups.
    """
    value = user_info.get("oid")
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and stripped not in (".", ".."):
            return stripped
    return None


def _hashable_claim(value: Any) -> str | int | float | bool | None:
    """Return *value* if it is a hashable JSON scalar, otherwise ``None``."""
    return value if isinstance(value, (str, int, float, bool)) else None


def _entra_login_marker(user_info: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    """Return token-specific claims that stay constant within one login and change on re-login."""
    token_id = _hashable_claim(user_info.get("uti")) or _hashable_claim(user_info.get("jti"))
    return (
        token_id,
        _hashable_claim(user_info.get("iat")),
        _hashable_claim(user_info.get("exp")),
    )


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Microsoft Graph group lookup exceeded timeout.")
    return remaining


def _resolve_graph_secret(secret: Any) -> str:
    # No FLOWDASH_ENTRA_* scope check here: a config built in the host's own
    # code is the operator's and may name any variable. The project file's is
    # checked where it is read (permissions.entra_secret_problem).
    if is_secret(secret):
        resolved = resolve_secret(secret)
        if not resolved:
            raise SecretError("entra_graph.client_secret resolved to an empty value.")
        return resolved
    if isinstance(secret, str) and secret.strip():
        return secret
    raise SecretError("entra_graph.client_secret is not configured.")


def _http_json(
    url: str,
    *,
    data: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_GRAPH_TIMEOUT,
    deadline: float | None = None,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=data,
        headers=dict(headers or {}),
        method="POST" if data is not None else "GET",
    )
    # urllib's timeout applies per socket operation rather than across the whole
    # read; checking *deadline* after reading bounds slow or trickling responses.
    try:
        with _GRAPH_HTTP_OPENER.open(request, timeout=timeout) as response:
            raw = response.read(_MAX_GRAPH_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    if deadline is not None:
        _remaining_timeout(deadline)
    if len(raw) > _MAX_GRAPH_RESPONSE_BYTES:
        raise ValueError("Microsoft Graph response exceeded the size limit.")
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Microsoft Graph response was not a JSON object.")
    return parsed


def _evict_graph_token(cache_key: tuple[str, str, str], token: str) -> None:
    with _GRAPH_CACHE_LOCK:
        cached = _GRAPH_TOKEN_CACHE.get(cache_key)
        if cached is not None and cached[1] == token:
            _GRAPH_TOKEN_CACHE.pop(cache_key, None)


def _graph_access_token(
    config: EntraGraphConfig,
    *,
    timeout: float | None = None,
    deadline: float | None = None,
    force_refresh: bool = False,
) -> tuple[str, bool, tuple[str, str, str]]:
    secret = _resolve_graph_secret(config.client_secret)
    secret_fingerprint = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:16]
    cache_key = (config.tenant_id, config.client_id, secret_fingerprint)
    now = time.monotonic()
    if not force_refresh:
        with _GRAPH_CACHE_LOCK:
            cached = _GRAPH_TOKEN_CACHE.get(cache_key)
            if cached is not None and now < cached[0]:
                return cached[1], True, cache_key
    token_url = f"https://{_ENTRA_TOKEN_HOST}/{quote(config.tenant_id, safe='')}/oauth2/v2.0/token"
    body = urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": config.client_id,
            "client_secret": secret,
            "scope": f"https://{_ENTRA_GRAPH_HOST}/.default",
        }
    ).encode("utf-8")
    payload = _http_json(
        token_url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        timeout=config.timeout if timeout is None else timeout,
        deadline=deadline,
    )
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("Microsoft Entra token response did not include an access_token.")
    try:
        expires_in = float(payload.get("expires_in", 3600))
        if not math.isfinite(expires_in):
            expires_in = 3600.0
    except (TypeError, ValueError):
        expires_in = 3600.0
    expires_at = time.monotonic() + max(0.0, expires_in - 60.0)
    with _GRAPH_CACHE_LOCK:
        _GRAPH_TOKEN_CACHE[cache_key] = (expires_at, token)
    return token, False, cache_key


def _resolve_graph_future(future: asyncio.Future[frozenset[str]], value: frozenset[str]) -> None:
    if not future.done():
        future.set_result(value)


def _entra_lookup_key(
    user_info: Mapping[str, Any],
    config: EntraGraphConfig,
    *,
    warn: bool = True,
) -> tuple[str, _EntraCacheKey] | None:
    """Validate ``oid`` and ``tid`` claims and return ``(oid, cache_key)`` or ``None``."""
    login_marker = _entra_login_marker(user_info)
    user_id = _entra_user_id(user_info)
    if not user_id:
        if warn:
            _warn_once(
                (
                    "entra_missing_oid",
                    _hashable_claim(user_info.get("sub")),
                    _hashable_claim(user_info.get("upn")),
                    _hashable_claim(user_info.get("email")),
                    login_marker,
                ),
                "Entra ID group overage detected, but user_info has no 'oid' claim "
                "(ensure the 'profile' scope is requested); falling back to no overage groups.",
            )
        return None

    if _UUID_RE.fullmatch(config.tenant_id):
        tid = user_info.get("tid")
        if not isinstance(tid, str) or tid.strip().lower() != config.tenant_id.lower():
            if warn:
                _warn_once(
                    ("entra_tid_mismatch", user_id, _hashable_claim(tid), login_marker),
                    "Entra ID group overage detected for %r, but token 'tid' claim (%r) does not "
                    "match entra_graph.tenant_id (%r); falling back to no overage groups.",
                    user_id,
                    tid,
                    config.tenant_id,
                )
            return None

    return user_id, (config.tenant_id, config.client_id, user_id, login_marker)


def _finish_entra_inflight(
    cache_key: _EntraCacheKey,
    inflight: _InflightGraphLookup,
    resolved: frozenset[str],
    ttl: float,
) -> None:
    with _GRAPH_CACHE_LOCK:
        if ttl > 0:
            if (
                cache_key not in _GRAPH_GROUP_CACHE
                and len(_GRAPH_GROUP_CACHE) >= _MAX_GROUP_CACHE_ENTRIES
            ):
                _GRAPH_GROUP_CACHE.pop(next(iter(_GRAPH_GROUP_CACHE)))
            _GRAPH_GROUP_CACHE[cache_key] = (time.monotonic() + ttl, resolved)
        inflight.result_box.append(resolved)
        _GRAPH_INFLIGHT.pop(cache_key, None)
        inflight.event.set()
        waiters = list(inflight.waiters)
        inflight.waiters.clear()
    for waiter_loop, future in waiters:
        if not waiter_loop.is_closed():
            try:
                waiter_loop.call_soon_threadsafe(_resolve_graph_future, future, resolved)
            except RuntimeError:
                pass


def _run_entra_graph_leader(
    user_id: str,
    config: EntraGraphConfig,
    cache_key: _EntraCacheKey,
    inflight: _InflightGraphLookup,
    started_at: float,
) -> frozenset[str]:
    """Execute the Microsoft Graph token + pagination sequence as single-flight leader."""
    resolved: frozenset[str] = frozenset()
    ttl = 0.0
    try:
        deadline = started_at + config.timeout
        token, token_from_cache, token_cache_key = _graph_access_token(
            config, timeout=_remaining_timeout(deadline), deadline=deadline
        )
        url: str | None = (
            f"https://{_ENTRA_GRAPH_HOST}/v1.0/users/{quote(user_id, safe='')}"
            "/transitiveMemberOf/microsoft.graph.group?$select=id&$top=999"
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        groups: set[str] = set()
        pages = 0
        while url is not None:
            if pages >= _MAX_GRAPH_PAGES:
                logger.warning(
                    "Stopped fetching Entra ID overage groups for %r after %d Graph pages.",
                    user_id,
                    _MAX_GRAPH_PAGES,
                )
                break
            pages += 1
            try:
                payload = _http_json(
                    url, headers=headers, timeout=_remaining_timeout(deadline), deadline=deadline
                )
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    _evict_graph_token(token_cache_key, token)
                    if token_from_cache:
                        token, token_from_cache, token_cache_key = _graph_access_token(
                            config,
                            timeout=_remaining_timeout(deadline),
                            deadline=deadline,
                            force_refresh=True,
                        )
                        headers["Authorization"] = f"Bearer {token}"
                        payload = _http_json(
                            url,
                            headers=headers,
                            timeout=_remaining_timeout(deadline),
                            deadline=deadline,
                        )
                    else:
                        raise
                else:
                    raise
            items = payload.get("value")
            if not isinstance(items, list):
                raise ValueError("Microsoft Graph group response did not include a list 'value'.")
            for item in items:
                if isinstance(item, Mapping):
                    gid = item.get("id")
                    if isinstance(gid, str) and gid:
                        groups.add(gid)
                elif isinstance(item, str) and item:
                    groups.add(item)
            next_link = payload.get("@odata.nextLink")
            if next_link is None:
                url = None
            elif isinstance(next_link, str):
                parts = urlsplit(next_link)
                if parts.scheme != "https" or parts.netloc.lower() != _ENTRA_GRAPH_HOST:
                    raise ValueError(
                        "Microsoft Graph @odata.nextLink pointed outside graph.microsoft.com."
                    )
                url = next_link
            else:
                url = None
        resolved = frozenset(groups)
        ttl = config.cache_ttl
    except Exception as exc:
        logger.warning(
            "Failed to fetch Entra ID overage groups for %r from Microsoft Graph (%s: %s); "
            "falling back to no overage groups.",
            user_id,
            type(exc).__name__,
            redact_secrets(str(exc)),
        )
        resolved = frozenset()
        ttl = min(_GRAPH_FAILURE_CACHE_TTL, config.cache_ttl)
    finally:
        _finish_entra_inflight(cache_key, inflight, resolved, ttl)
    return resolved


def _claim_entra_lookup(
    cache_key: _EntraCacheKey,
    ttl: float,
    loop: asyncio.AbstractEventLoop | None = None,
) -> tuple[
    frozenset[str] | None,
    _InflightGraphLookup | None,
    bool,
    asyncio.Future[frozenset[str]] | None,
    float,
]:
    """Read the cache, then claim or join the in-flight lookup for *cache_key*.

    Returns ``(cached, inflight, is_leader, waiter, now)``. On a cache hit only
    ``cached`` is set. A follower that passes *loop* gets ``waiter``, a future
    registered on the in-flight entry under the same lock that
    :func:`_finish_entra_inflight` pops it with, so no wake-up is lost.
    """
    with _GRAPH_CACHE_LOCK:
        now = time.monotonic()
        if ttl > 0:
            cached = _GRAPH_GROUP_CACHE.get(cache_key)
            if cached is not None and now < cached[0]:
                return cached[1], None, False, None, now
        inflight = _GRAPH_INFLIGHT.get(cache_key)
        if inflight is None:
            inflight = _InflightGraphLookup(event=threading.Event(), result_box=[], waiters=[])
            _GRAPH_INFLIGHT[cache_key] = inflight
            return None, inflight, True, None, now
        waiter = None
        if loop is not None:
            waiter = loop.create_future()
            inflight.waiters.append((loop, waiter))
        return None, inflight, False, waiter, now


def _follower_timed_out(user_id: str) -> frozenset[str]:
    logger.warning(
        "Timed out waiting for in-flight Microsoft Graph group lookup for %r; "
        "falling back to no overage groups.",
        user_id,
    )
    return frozenset()


def _fetch_entra_groups(
    user_info: Mapping[str, Any],
    config: EntraGraphConfig,
) -> frozenset[str]:
    """Fetch a user's transitive Entra ID group object IDs from Microsoft Graph.

    Lookups key users exclusively by their immutable ``oid`` claim (and verify
    that ``tid`` matches ``config.tenant_id`` when configured as a GUID).
    Lookups coalesce via single-flight per cache key (shared with
    :func:`_fetch_entra_groups_async`), share a single ``config.timeout``
    deadline across token exchange and pagination, cache successful results for
    ``config.cache_ttl`` seconds, and cache failures briefly
    (``min(60, cache_ttl)`` seconds) as an empty set so an outage does not
    stall subsequent requests.
    """
    lookup = _entra_lookup_key(user_info, config)
    if lookup is None:
        return frozenset()
    user_id, cache_key = lookup
    cached, inflight, is_leader, _, started_at = _claim_entra_lookup(cache_key, config.cache_ttl)
    if cached is not None:
        return cached
    assert inflight is not None
    if is_leader:
        return _run_entra_graph_leader(user_id, config, cache_key, inflight, started_at)
    inflight.event.wait(timeout=config.timeout + _GRAPH_INFLIGHT_WAIT_GRACE)
    if inflight.result_box:
        return inflight.result_box[0]
    return _follower_timed_out(user_id)


async def _fetch_entra_groups_async(
    user_info: Mapping[str, Any],
    config: EntraGraphConfig,
    *,
    lookup: tuple[str, _EntraCacheKey] | None = None,
) -> frozenset[str]:
    """Asynchronously fetch Entra ID overage groups off the Tornado IOLoop.

    Uses the same ``oid``-only lookup, ``tid`` check, shared timeout deadline,
    single-flight coalescing, and success/failure caches as
    :func:`_fetch_entra_groups`, while running the blocking HTTP calls on a
    dedicated bounded thread pool so concurrent requests are never blocked.
    Async followers await a future rather than occupying extra pool threads.
    *lookup* is a precomputed :func:`_entra_lookup_key` result.
    """
    if lookup is None:
        lookup = _entra_lookup_key(user_info, config)
        if lookup is None:
            return frozenset()
    user_id, cache_key = lookup
    loop = asyncio.get_running_loop()
    cached, inflight, is_leader, waiter, started_at = _claim_entra_lookup(
        cache_key, config.cache_ttl, loop
    )
    if cached is not None:
        return cached
    assert inflight is not None

    if not is_leader:
        assert waiter is not None
        try:
            return await asyncio.wait_for(
                waiter, timeout=config.timeout + _GRAPH_INFLIGHT_WAIT_GRACE
            )
        except TimeoutError:
            pass
        finally:
            with _GRAPH_CACHE_LOCK:
                try:
                    inflight.waiters.remove((loop, waiter))
                except ValueError:
                    pass
        if inflight.result_box:
            return inflight.result_box[0]
        return _follower_timed_out(user_id)

    try:
        # Unlike asyncio.to_thread, run_in_executor drops the contextvars, among them
        # the app's environment the Graph client secret is read from.
        work = loop.run_in_executor(
            _entra_graph_executor(),
            contextvars.copy_context().run,
            _run_entra_graph_leader,
            user_id,
            config,
            cache_key,
            inflight,
            started_at,
        )
    except BaseException:
        _finish_entra_inflight(cache_key, inflight, frozenset(), 0.0)
        raise
    # Shield so a cancelled caller (e.g. dropped HTTP request) lets the
    # leader thread finish cleanly and wake any other waiting callers.
    return await asyncio.shield(work)


def _store_request_entra_groups(
    request: Any,
    cache_key: _EntraCacheKey,
    groups: frozenset[str],
) -> None:
    real = real_request(request)
    if real is None:
        return
    with _GRAPH_CACHE_LOCK:
        try:
            bucket = _REQUEST_GRAPH_CACHE.get(real)
            if bucket is None:
                bucket = {}
                _REQUEST_GRAPH_CACHE[real] = bucket
            bucket[cache_key] = groups
        except TypeError:
            pass


def _get_request_entra_groups(
    request: Any,
    user_info: Mapping[str, Any],
    config: EntraGraphConfig,
) -> frozenset[str] | None:
    real = _resolve_real_request(request)
    if real is None:
        return None
    lookup = _entra_lookup_key(user_info, config, warn=False)
    if lookup is None:
        return None
    _, cache_key = lookup
    with _GRAPH_CACHE_LOCK:
        try:
            bucket = _REQUEST_GRAPH_CACHE.get(real)
        except TypeError:
            return None
        if bucket is None:
            return None
        return bucket.get(cache_key)


async def prefetch_entra_groups(
    user_info: Mapping[str, Any] | None,
    auth_config: AuthConfig | Callable[[], AuthConfig] | None,
    *,
    request: Any = None,
) -> frozenset[str]:
    """Pre-populate Entra ID overage groups off the Tornado IOLoop.

    Safe to call from async Tornado handlers before Panel's synchronous
    ``authorize_callback`` or session creation runs. Stores the resolved set on
    *request* as well as in the process cache so even ``cache_ttl == 0`` avoids
    a synchronous Graph lookup on the event loop for that request.
    """
    if not user_info:
        return frozenset()
    config = _resolve_auth_config(auth_config)
    if (
        config is None
        or config.entra_graph is None
        or "groups" not in config.group_claims
        or not _has_entra_group_overage(user_info)
    ):
        return frozenset()
    lookup = _entra_lookup_key(user_info, config.entra_graph)
    if lookup is None:
        return frozenset()
    groups = await _fetch_entra_groups_async(user_info, config.entra_graph, lookup=lookup)
    if request is not None:
        _store_request_entra_groups(request, lookup[1], groups)
    return groups


def _raw_cookie_value(cookies: Any, name: str) -> str | None:
    if not cookies:
        return None
    morsel = cookies.get(name)
    if morsel is None:
        return None
    value = getattr(morsel, "value", morsel)
    return value if isinstance(value, str) else None


def _decode_id_token(signed: bytes) -> dict[str, Any]:
    if pn.state.encryption is not None:
        signed = pn.state.encryption.decrypt(signed)
    decoded = decode_token(signed.decode("utf-8"))
    return decoded if isinstance(decoded, dict) else {}


def _handler_user_info(handler: Any) -> dict[str, Any]:
    """Decode Panel's signed (and optionally encrypted) ``id_token`` cookie on *handler*."""
    request = getattr(handler, "request", None)
    cookies = getattr(request, "cookies", None)
    if not cookies:
        return {}
    app = getattr(handler, "application", None)
    settings = getattr(app, "settings", None)
    cookie_secret = pn.config.cookie_secret or (
        settings.get("cookie_secret") if isinstance(settings, Mapping) else None
    )
    if not cookie_secret:
        return {}
    max_age = max(31, pn.config.oauth_expiry)
    guest_raw = _raw_cookie_value(cookies, "is_guest")
    if guest_raw is not None:
        try:
            if decode_signed_value(cookie_secret, "is_guest", guest_raw, max_age_days=max_age):
                return {}
        except Exception:
            pass
    raw_id_token = _raw_cookie_value(cookies, "id_token")
    if not raw_id_token:
        return {}
    try:
        signed = decode_signed_value(cookie_secret, "id_token", raw_id_token, max_age_days=max_age)
        return _decode_id_token(signed) if signed else {}
    except Exception:
        return {}


@functools.cache
def _prefetch_handler_types() -> tuple[type, ...]:
    """Return the Bokeh handlers that run ``authorize_callback`` or create sessions."""
    from bokeh.server.views.autoload_js_handler import AutoloadJsHandler
    from bokeh.server.views.doc_handler import DocHandler
    from bokeh.server.views.ws import WSHandler

    return (DocHandler, AutoloadJsHandler, WSHandler)


def _resolve_auth_config(
    auth_config: AuthConfig | Callable[[], AuthConfig] | None,
) -> AuthConfig | None:
    try:
        return auth_config() if callable(auth_config) else auth_config
    except Exception:
        return None


class _EntraGraphAuthProvider(AuthProvider):
    """Delegates to *inner* and prefetches Entra overage groups in ``get_user_async``."""

    def __init__(self, inner: Any, cfg: AuthConfig | Callable[[], AuthConfig]) -> None:
        self._inner = inner
        self._auth_config = cfg
        super().__init__()

    @property
    def get_user(self):
        return None

    @property
    def get_user_async(self):
        return self._get_user

    async def _get_user(self, handler: Any) -> Any:
        inner = self._inner
        request = getattr(handler, "request", None)
        if getattr(request, "method", None) == "OPTIONS":
            if inner.get_user_async is not None:
                return await inner.get_user_async(handler)
            return None
        if inner.get_user_async is not None:
            user = await inner.get_user_async(handler)
        elif inner.get_user is not None:
            user = await asyncio.to_thread(inner.get_user, handler)
        else:
            return None
        if not user or user == "guest" or not isinstance(handler, _prefetch_handler_types()):
            return user
        config = _resolve_auth_config(self._auth_config)
        if config is None or config.entra_graph is None or "groups" not in config.group_claims:
            return user
        user_info = _handler_user_info(handler)
        if user_info:
            await prefetch_entra_groups(user_info, config, request=request)
        return user

    @property
    def login_url(self):
        return self._inner.login_url

    @property
    def get_login_url(self):
        return self._inner.get_login_url

    @property
    def login_handler(self):
        return self._inner.login_handler

    @property
    def logout_url(self):
        return self._inner.logout_url

    @property
    def logout_handler(self):
        return self._inner.logout_handler

    @property
    def endpoints(self):
        return self._inner.endpoints

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def wrap_auth_provider(
    auth_provider: Any,
    auth_config: AuthConfig | Callable[[], AuthConfig],
) -> Any:
    """Wrap a Bokeh/Panel ``AuthProvider`` to prefetch Entra overage groups off the IOLoop.

    Bokeh's ``AuthRequestHandler.prepare()`` awaits ``auth_provider.get_user_async``
    before Panel's synchronous ``authorize_callback`` runs on ``DocHandler``,
    ``WSHandler``, and ``AutoloadJsHandler``. Wrapping the provider runs any
    Microsoft Graph overage lookup for those handlers on a background thread
    pool during ``prepare()`` so slow or failing Graph responses never stall
    other requests.

    Providers without authentication hooks (such as Bokeh's ``NullAuth``) are
    returned unchanged.
    """
    if auth_provider is None:
        return None
    if auth_provider.get_user is None and auth_provider.get_user_async is None:
        return auth_provider
    return _EntraGraphAuthProvider(auth_provider, auth_config)


def _parse_group_header_value(raw: str) -> set[str]:
    """Split a proxy groups header on commas or semicolons, keeping spaces inside names."""
    return {part.strip() for part in re.split(r"[,;]", raw) if part.strip()}


def _resolve_real_request(request: Any = None) -> Any:
    """Return the underlying HTTPServerRequest for *request* or the active Panel doc."""
    if request is None:
        doc = getattr(pn.state, "curdoc", None)
        context = getattr(doc, "session_context", None) if doc is not None else None
        if context is None:
            return None
        try:
            request = context.request
        except Exception:
            return None
    return real_request(request)


def _groups_from_trusted_header(
    header_name: str | None,
    trusted_proxies: Iterable[str],
    request: Any = None,
) -> set[str]:
    """Read group names from *header_name* when the request came from a trusted proxy.

    Headers are read from the real HTTP request (never Bokeh's session-token
    proxy) and ignored unless the TCP socket peer is listed in *trusted_proxies*.
    """
    if not header_name:
        return set()

    trusted = {ip for ip in (parse_ip(p) for p in trusted_proxies) if ip is not None}
    if not trusted:
        _warn_once(
            ("group_header_without_trusted_proxies", header_name),
            "Ignoring group_header %r because trusted_proxies is not configured.",
            header_name,
        )
        return set()
    real = _resolve_real_request(request)
    if real is None:
        return set()
    peer = socket_peer(real)
    peer_ip = parse_ip(peer) if peer else None
    if peer_ip is None or peer_ip not in trusted:
        return set()
    headers = getattr(real, "headers", None) or {}
    raw = request_header(headers, header_name)
    if not raw:
        return set()
    return _parse_group_header_value(raw)


def resolve_identity(
    auth_config: AuthConfig | None = None,
    *,
    trusted_proxies: Iterable[str] = (),
    request: Any = None,
    gate: Any = None,
    with_directory: bool = True,
) -> Identity:
    """Resolve the current session's :class:`Identity`.

    Prefers the OAuth login (``pn.state.user``) when a real provider populated
    it; otherwise falls back to the system user, then to ``"anonymous"``. The
    system user is only part of the identity when there is no OAuth login, so a
    signed-in user never inherits the server account's dashboards or groups.

    Groups from OIDC/OAuth claims (including Microsoft Graph overage lookups
    when configured) and from a trusted proxy's ``group_header`` are mapped
    through ``auth_config.group_map`` according to ``auth_config.unmapped_groups``.
    The result is unioned with the static ``user_groups`` entry for the
    resolved user, any dynamic ``resolve_groups`` callback and, for a
    signed-in account, the groups the user directory gives it (through
    *gate*, by default the installed `~panel_flowdash.users.AccessGate`,
    unless *with_directory* is false).
    """
    auth_config = auth_config or AuthConfig()

    oauth_user = pn.state.user or None
    # Panel sets pn.state.user to a non-None placeholder when no provider is
    # configured; treat the well-known anonymous sentinel as "no OAuth user".
    if str(oauth_user or "").strip().lower() in ("", ANONYMOUS_USER, "guest"):
        oauth_user = None

    return _identity_from_login(
        oauth_user,
        dict(pn.state.user_info or {}),
        auth_config,
        request=request,
        trusted_proxies=trusted_proxies,
        gate=gate,
        directory_groups=None if with_directory else frozenset(),
    )


def _identity_from_login(
    oauth_user: str | None,
    user_info: dict[str, Any],
    auth_config: AuthConfig,
    *,
    request: Any,
    trusted_proxies: Iterable[str],
    gate: Any = None,
    directory_groups: frozenset[str] | None = None,
    strict: bool = False,
) -> Identity:
    """Apply the same group policy to a Panel session and a verified HTTP login."""
    system_user = None if oauth_user or pn.config.oauth_provider else _system_user()
    user = oauth_user or system_user or ANONYMOUS_USER

    raw_idp_groups = _groups_from_claims(user_info, auth_config.group_claims)
    graph: set[str] = set()
    if "groups" in auth_config.group_claims and _has_entra_group_overage(user_info):
        if auth_config.entra_graph is not None:
            prefetched = _get_request_entra_groups(request, user_info, auth_config.entra_graph)
            if prefetched is not None:
                graph |= prefetched
            else:
                graph |= _fetch_entra_groups(user_info, auth_config.entra_graph)
        else:
            _warn_once(
                ("entra_overage_unconfigured", user, _entra_login_marker(user_info)),
                "Entra ID group overage detected for %r (_claim_names/hasgroups), "
                "but entra_graph credentials are not configured; no overage groups "
                "were resolved. Configure entra_graph or switch to Entra App Roles.",
                user,
            )
    header = None
    if auth_config.group_header:
        header = (
            auth_config.group_header,
            frozenset(
                _groups_from_trusted_header(
                    auth_config.group_header, trusted_proxies, request=request
                )
            ),
        )
    raw_idp_groups |= graph | (header[1] if header else set())

    provider = _map_groups(raw_idp_groups, auth_config.group_map, auth_config.unmapped_groups)
    groups = provider | set(auth_config.user_groups.get(user, ()))
    sources = GroupSources(graph=frozenset(graph), header=header)

    identity = Identity(
        user=user,
        oauth_user=oauth_user,
        system_user=system_user,
        groups=frozenset(groups),
        user_info=user_info,
        provider_groups=frozenset(provider),
        sources=sources,
    )

    if auth_config.resolve_groups is not None:
        try:
            # Taken once: the callback may give an iterator.
            extra = frozenset(auth_config.resolve_groups(identity) or ())
        except Exception:
            if strict:
                raise
            logger.exception("resolve_groups callback failed")
            extra = frozenset()
        if extra:
            identity = dataclasses.replace(
                identity,
                groups=identity.groups | extra,
                provider_groups=identity.provider_groups | extra,
                sources=dataclasses.replace(sources, callback=extra),
            )

    # Host handlers already read the member's groups when checking admission.
    if directory_groups is None and oauth_user is not None and pn.config.oauth_provider:
        from panel_flowdash.users import installed_gate

        gate = gate if gate is not None else installed_gate()
        if gate is not None:
            directory_groups = gate.groups_for(user_info, oauth_user)
    if directory_groups:
        identity = dataclasses.replace(
            identity,
            groups=identity.groups | directory_groups,
            sources=dataclasses.replace(identity.sources, directory=directory_groups),
        )

    return identity


def regroup(
    identity: Identity, auth_config: AuthConfig, directory: Iterable[str] | None = None
) -> Identity:
    """Return *identity* with its groups built again as *auth_config* gives them now.

    The sign-in claims are read again under its ``group_claims``, the Graph
    groups count only while ``entra_graph`` is set up and the header's only
    while ``group_header`` names the same header, all mapped by its
    ``group_map`` and joined with its ``user_groups`` entry, so a grant
    the configuration no longer trusts, or a membership taken away, no
    longer counts. What the ``resolve_groups`` callback added is kept, and
    the directory's groups are *directory* when given. An identity
    `resolve_identity` did not make keeps the groups it was given.
    """
    sources = identity.sources
    if sources is None:
        return identity
    raw = _groups_from_claims(identity.user_info, auth_config.group_claims)
    if "groups" in auth_config.group_claims and auth_config.entra_graph is not None:
        raw |= sources.graph
    if (
        sources.header is not None
        and auth_config.group_header
        and sources.header[0].lower() == auth_config.group_header.lower()
    ):
        raw |= sources.header[1]
    provider = (
        _map_groups(raw, auth_config.group_map, auth_config.unmapped_groups) | sources.callback
    )
    in_directory = sources.directory if directory is None else frozenset(directory)
    groups = provider | set(auth_config.user_groups.get(identity.user, ())) | in_directory
    return dataclasses.replace(
        identity,
        groups=frozenset(groups),
        provider_groups=frozenset(provider),
        sources=dataclasses.replace(sources, directory=in_directory),
    )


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
        return identity.is_user(permission.allow_users) or identity.in_groups(
            permission.allow_groups
        )

    return default_allow


def evaluate_permission(
    permission: Permission | None,
    identity: Identity | None,
    *,
    is_admin: bool | Callable[[], bool] = False,
    default_allow: bool = True,
) -> bool:
    """Evaluate a resource *permission* against *identity* with admin bypass for allowlists.

    Order of precedence:

    1. An empty or ``None`` permission defers to *default_allow*.
    2. A non-empty permission without an *identity* fails closed (False).
    3. Explicit deny (``deny_users`` / ``deny_groups``) denies, even for admins.
    4. :func:`is_authorized` with *default_allow* allows.
    5. Otherwise admins pass, so an allowlist that does not name them still
       lets them in.

    *is_admin* may be a callable, asked only in step 5, so an admin check
    that reads the project file runs only when the rules alone refuse. A
    check that raises counts as not admin.
    """
    if permission is None or permission.is_empty:
        return default_allow
    if identity is None:
        return False
    if permission.deny_users and identity.is_user(permission.deny_users):
        return False
    if permission.deny_groups and identity.in_groups(permission.deny_groups):
        return False
    if is_authorized(permission, identity, default_allow=default_allow):
        return True
    return _admin_value(is_admin)


def _admin_value(is_admin: bool | Callable[[], bool]) -> bool:
    """*is_admin*, called when it is a check, and False when the check raises."""
    if not callable(is_admin):
        return bool(is_admin)
    try:
        return bool(is_admin())
    except Exception as exc:
        logger.warning(
            "Could not check whether this session is an admin: %s", redact_secrets(str(exc))
        )
        return False


#: The ``editor.context`` keys under which `FlowDashApp` gives components the
#: session's identity and its admin status; read them with `session_identity`
#: and `session_is_admin`. Either may hold a value or a callable returning it.
SESSION_IDENTITY_KEY = "flowdash.identity"
SESSION_ADMIN_KEY = "flowdash.is_admin"


def _session_context(context: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if context is not None:
        return context
    from panel_flowdash.editor import dashboard_context

    return dashboard_context()


def session_identity(context: Mapping[str, Any] | None = None) -> Identity | None:
    """Return the identity of the session showing the current component, or None.

    Reads ``context`` (by default :func:`panel_flowdash.dashboard_context`),
    so call it where that works: while a component is created or one of its
    outputs runs. None without an editor, an identity or when it can't be read.
    """
    value = _session_context(context).get(SESSION_IDENTITY_KEY)
    if callable(value):
        try:
            value = value()
        except Exception as exc:
            logger.warning("Could not read the session identity: %s", redact_secrets(str(exc)))
            return None
    return value if isinstance(value, Identity) else None


def session_is_admin(context: Mapping[str, Any] | None = None) -> bool:
    """Whether the session showing the current component administers the project.

    Reads ``context`` like :func:`session_identity`. The check is the
    session's cached admin status, fit for deciding what it may read; a
    privileged write should check again. False without an editor or when
    the check fails.
    """
    return _admin_value(_session_context(context).get(SESSION_ADMIN_KEY, False))


def permission_lockout_reason(
    permission: Permission | None,
    identity: Identity | None,
    *,
    is_admin: bool | Callable[[], bool] = True,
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


def make_authorize_callback(
    registry: dict[str, RegistryEntry],
    auth_config: AuthConfig | Callable[[], AuthConfig],
    *,
    denied_route: str | None = None,
    url_prefix: str = "",
    trusted_proxies: Iterable[str] = (),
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

    ``trusted_proxies`` forwards the trusted reverse-proxy peer IPs so a
    configured ``AuthConfig.group_header`` is honoured on HTTP-gated pages too.

    With ``denied_route``, a refused request is redirected there (under
    ``url_prefix``) with the page's path in the ``page`` query parameter, so
    the app can explain the refusal in its own page rather than Panel's
    generic authorization error.
    """
    pages = {entry.page_path: entry for entry in registry.values() if entry.metadata.page}
    proxies = tuple(trusted_proxies)

    def authorize(user_info: dict[str, Any] | None, path: str = "") -> bool | str:
        route = path or ""
        if url_prefix and (route == url_prefix or route.startswith(url_prefix.rstrip("/") + "/")):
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
        identity = resolve_identity(config, trusted_proxies=proxies)
        if entry_authorized(entry, identity, default_allow=config.default_allow):
            return True
        if denied_route is None:
            return False
        return f"{url_prefix}{denied_route}?{urlencode({'page': route})}"

    return authorize
