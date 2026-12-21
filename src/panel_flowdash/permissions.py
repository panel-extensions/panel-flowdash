"""The project file's ``permissions`` section: who may do what, layered under the code's rules.

```yaml
permissions:
  default_allow: true
  admin_groups: [admins]
  people:
    ana: {groups: [analysts]}
    priya: {groups: [field-ops], assistant: false}
  assistant_groups: [analysts, admins]
  sensitive_components: ["Lumen/deckgl"]
  approval_rules:
    - tool: run_command
      when: {command: "action:refresh"}
```

``default_allow``, ``admin_groups``, ``group_claims``, ``group_map``,
``unmapped_groups``, ``entra_graph`` and ``group_header`` are those of
`AuthConfig` and only apply when the project's ``__init__.py`` (or the app's
``auth_config``) does not set them. ``people`` adds groups to people, as
``AuthConfig.user_groups`` does, and with ``assistant: false`` keeps the
assistant from someone. ``assistant_groups`` limits the assistant to their
members, unless the app has an ``agent_authorize``. The
``sensitive_components`` and ``approval_rules`` are added to the app's
``agent_sensitive_components`` and ``agent_approval_rules``; a rule's
``when`` matches calls whose arguments have those values (text may use
``*`` wildcards), and ``enabled: false`` keeps a rule without applying it.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import logging
import os
import threading
import typing as t
from collections.abc import Mapping
from pathlib import Path

from panel_flowdash.auth import (
    DEFAULT_GRAPH_CACHE_TTL,
    DEFAULT_GRAPH_TIMEOUT,
    ENTRA_GRAPH_KEYS,
    UNMAPPED_GROUPS_MODES,
    AuthConfig,
    EntraGraphConfig,
    Identity,
    is_valid_entra_tenant,
    is_valid_graph_cache_ttl,
    is_valid_graph_timeout,
    normalize_group_map,
)
from panel_flowdash.project import (
    Project,
    ProjectError,
    Section,
    SectionError,
    _parse,
    file_present,
    file_seen,
    note_file,
)
from panel_flowdash.secret_store import check_scope, check_secret

logger = logging.getLogger(__name__)

KEYS = (
    "default_allow",
    "admin_groups",
    "group_claims",
    "group_map",
    "unmapped_groups",
    "entra_graph",
    "group_header",
    "people",
    "assistant_groups",
    "sensitive_components",
    "approval_rules",
)

# The AuthConfig fields the section may set.
AUTH_FIELDS = (
    "default_allow",
    "admin_groups",
    "group_claims",
    "group_map",
    "unmapped_groups",
    "entra_graph",
    "group_header",
)

_RULE_KEYS = ("tool", "when", "enabled")

_NAMES = {"type": "array", "items": {"type": "string"}}

#: The ``permissions`` section as JSON Schema, for ``ProjectSection.schema``.
SCHEMA: dict[str, t.Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "default_allow": {
            "type": "boolean",
            "description": (
                "Whether dashboards nobody shared are open to everyone; applies when the "
                "app's `auth_config` does not set it."
            ),
        },
        "admin_groups": {
            **_NAMES,
            "description": (
                "Groups whose members administer the app; applies when the app's "
                "`auth_config` does not set them."
            ),
        },
        "group_claims": {
            **_NAMES,
            "default": ["groups", "roles"],
            "description": (
                "OIDC/OAuth `user_info` claim keys to read group values from; applies when "
                "the app's `auth_config` does not set them."
            ),
        },
        "group_map": {
            "type": "object",
            "description": (
                "Maps identity provider group values (such as Entra ID object-ID GUIDs or "
                "Okta group names) to one FlowDash group name or a list of them; applies "
                "when the app's `auth_config` does not set it."
            ),
            "additionalProperties": {
                "type": ["string", "array"],
                "items": {"type": "string"},
            },
        },
        "unmapped_groups": {
            "enum": list(UNMAPPED_GROUPS_MODES),
            "default": "pass",
            "description": (
                "What to do with identity provider groups not listed in `group_map`: "
                "`pass` keeps them as-is; `drop` ignores them. Applies when the app's "
                "`auth_config` does not set it."
            ),
        },
        "entra_graph": {
            "type": "object",
            "additionalProperties": False,
            "description": (
                "Microsoft Graph credentials for resolving Microsoft Entra ID group overage "
                "(`_claim_names` for over 200 groups in a JWT, or `hasgroups` for implicit "
                "flow); applies when the app's `auth_config` does not set it."
            ),
            "properties": {
                "tenant_id": {
                    "type": "string",
                    "description": "Microsoft Entra tenant ID (GUID) or tenant domain.",
                },
                "client_id": {
                    "type": "string",
                    "description": (
                        "App registration client ID granted read access to group memberships."
                    ),
                },
                "client_secret": {
                    "description": (
                        "App registration client secret, as a `${VARIABLE}` reference or an "
                        "encrypted secret; never written in plain text."
                    ),
                },
                "timeout": {
                    "type": "number",
                    "exclusiveMinimum": 0,
                    "default": DEFAULT_GRAPH_TIMEOUT,
                    "x-unit": "s",
                    "description": "Total timeout budget for a Microsoft Graph overage lookup.",
                },
                "cache_ttl": {
                    "type": "number",
                    "minimum": 0,
                    "default": DEFAULT_GRAPH_CACHE_TTL,
                    "x-unit": "s",
                    "description": "How long a user's fetched overage groups stay cached per login.",
                },
            },
        },
        "group_header": {
            "type": "string",
            "description": (
                "HTTP request header carrying comma- or semicolon-separated group values "
                "(e.g. `X-Forwarded-Groups`). Read only from peers listed in `trusted_proxies`; "
                "applies when the app's `auth_config` does not set it."
            ),
        },
        "people": {
            "type": "object",
            "description": "Settings per user name.",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "groups": {
                        **_NAMES,
                        "description": "Groups added to the ones from code and sign-in.",
                    },
                    "assistant": {
                        "type": "boolean",
                        "description": "`false` takes the assistant away from this person.",
                    },
                },
            },
        },
        "assistant_groups": {
            **_NAMES,
            "description": "Who gets the assistant, unless the app sets `agent_authorize`.",
        },
        "sensitive_components": {
            **_NAMES,
            "description": (
                "Component ids or patterns the agent may only add with approval, added to "
                "`agent_sensitive_components`."
            ),
        },
        "approval_rules": {
            "type": "array",
            "description": "Tool calls that need approval, added to `agent_approval_rules`.",
            "items": {
                "type": "object",
                "required": ["tool"],
                "additionalProperties": False,
                "properties": {
                    "tool": {
                        "type": "string",
                        "description": "A tool name, or a pattern such as `delete_*`.",
                    },
                    "when": {
                        "type": "object",
                        "description": (
                            "Argument values that need approval; text may use `*` wildcards. "
                            "Without it every call does."
                        ),
                    },
                    "enabled": {
                        "type": "boolean",
                        "default": True,
                        "description": "`false` turns the tool off instead.",
                    },
                },
            },
        },
    },
}


def _names(value: t.Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


#: The variables a project file's ``entra_graph.client_secret`` may name besides ``FLOWDASH_ENTRA_*``.
ENTRA_SECRET_ENV = ("ENTRA_CLIENT_SECRET", "ENTRA_GRAPH_CLIENT_SECRET")


def entra_secret_problem(secret: t.Any) -> str | None:
    """Return why the project file's ``entra_graph.client_secret`` may not be used, or None.

    A reference may name only ``FLOWDASH_ENTRA_*``, `ENTRA_SECRET_ENV` or the
    variables the operator lists in ``FLOWDASH_ENTRA_ENV_VARS``, so whoever
    edits the file cannot send the server's other secrets to Microsoft.
    """
    return check_secret(secret, "entra_graph.client_secret") or check_scope(
        secret, "ENTRA", ENTRA_SECRET_ENV
    )


def _entra_graph_problems(item: t.Any) -> list[tuple[tuple, str, bool]]:
    """Return validation problems for a ``permissions.entra_graph`` mapping."""
    if not isinstance(item, Mapping):
        return [
            (
                (),
                "`entra_graph` is a mapping with `tenant_id`, `client_id` and `client_secret`.",
                False,
            )
        ]
    problems: list[tuple[tuple, str, bool]] = []
    for key in item:
        if key not in ENTRA_GRAPH_KEYS:
            known = ", ".join(f"`{k}`" for k in ENTRA_GRAPH_KEYS)
            problems.append(((key,), f"Unknown key {key!r}; known: {known}.", True))
    tenant_id = item.get("tenant_id")
    if not is_valid_entra_tenant(tenant_id):
        problems.append(
            (("tenant_id",), "`tenant_id` is a Microsoft Entra tenant ID or domain.", False)
        )
    client_id = item.get("client_id")
    if not isinstance(client_id, str) or not client_id.strip():
        problems.append(
            (("client_id",), "`client_id` is the app registration's client ID.", False)
        )
    secret = item.get("client_secret")
    if secret is None:
        problems.append(
            (
                ("client_secret",),
                "`client_secret` is required as a `${VARIABLE}` reference or an encrypted secret.",
                False,
            )
        )
    else:
        secret_error = entra_secret_problem(secret)
        if secret_error is not None:
            problems.append((("client_secret",), secret_error, False))
    if "timeout" in item and not is_valid_graph_timeout(item["timeout"]):
        problems.append((("timeout",), "`timeout` is a finite positive number of seconds.", False))
    if "cache_ttl" in item and not is_valid_graph_cache_ttl(item["cache_ttl"]):
        problems.append(
            (("cache_ttl",), "`cache_ttl` is a finite non-negative number of seconds.", False)
        )
    return problems


def load_permissions(section: Section) -> dict[str, t.Any]:
    """Check the ``permissions`` section and return it as plain data."""
    value = section.value
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SectionError("`permissions` is a mapping, e.g. `default_allow: true`.")
    problems = []

    def problem(path, message, key=False):
        problems.append(section.problem(path, message, key))

    for key, item in value.items():
        if key not in KEYS:
            known = ", ".join(f"`{k}`" for k in KEYS)
            problem((key,), f"Unknown setting {key!r}; known: {known}.", True)
        elif key == "default_allow" and not isinstance(item, bool):
            problem((key,), "`default_allow` is true or false.")
        elif key in ("admin_groups", "assistant_groups") and not _names(item):
            problem((key,), f"`{key}` is a list of group names.")
        elif key == "group_claims" and (not _names(item) or not item):
            problem((key,), "`group_claims` is a non-empty list of claim names.")
        elif key == "group_map":
            if not isinstance(item, Mapping):
                problem(
                    (key,),
                    "`group_map` maps identity provider group values to FlowDash group names.",
                )
                continue
            for raw_group, target in item.items():
                if not isinstance(raw_group, str) or not raw_group.strip():
                    problem((key, raw_group), "Mapped group keys must be non-empty text.", True)
                elif isinstance(target, str):
                    if not target.strip():
                        problem(
                            (key, raw_group),
                            "Mapped group value is a group name or a list of group names.",
                        )
                elif not _names(target):
                    problem(
                        (key, raw_group),
                        "Mapped group value is a group name or a list of group names.",
                    )
        elif key == "unmapped_groups" and item not in UNMAPPED_GROUPS_MODES:
            choices = ", ".join(f"`{m}`" for m in UNMAPPED_GROUPS_MODES)
            problem((key,), f"`unmapped_groups` is one of {choices}.")
        elif key == "entra_graph":
            for path, message, at_key in _entra_graph_problems(item):
                problem((key, *path), message, at_key)
        elif key == "group_header" and (not isinstance(item, str) or not item.strip()):
            problem((key,), "`group_header` is a non-empty HTTP header name.")
        elif key == "sensitive_components" and not _names(item):
            problem((key,), "`sensitive_components` is a list of component ids or patterns.")
        elif key == "people":
            if not isinstance(item, Mapping):
                problem((key,), "`people` maps a user name to their `groups` and `assistant`.")
                continue
            for user, person in item.items():
                if not isinstance(person, Mapping):
                    problem((key, user), "A person is a mapping, e.g. `{groups: [analysts]}`.")
                    continue
                for field, setting in person.items():
                    if field == "groups" and not _names(setting):
                        problem((key, user, field), "`groups` is a list of group names.")
                    elif field == "assistant" and not isinstance(setting, bool):
                        problem((key, user, field), "`assistant` is true or false.")
                    elif field not in ("groups", "assistant"):
                        problem(
                            (key, user, field),
                            f"Unknown key {field!r}; known: `groups`, `assistant`.",
                            True,
                        )
        elif key == "approval_rules":
            if not isinstance(item, list):
                problem((key,), "`approval_rules` is a list of rules, e.g. `- tool: run_sql`.")
                continue
            for i, rule in enumerate(item):
                for path, message in rule_problems(rule):
                    problem((key, i, *path), message)
    if problems:
        raise ProjectError(problems)
    return dict(value)


def rule_problems(rule: t.Any) -> list[tuple[tuple, str]]:
    """Return the problems of an approval rule, each with its path inside it."""
    if not isinstance(rule, Mapping):
        return [((), "A rule is a mapping with a `tool`.")]
    problems = []
    for key in rule:
        if key not in _RULE_KEYS:
            problems.append(((key,), f"Unknown key {key!r}; known: `tool`, `when`, `enabled`."))
    if not isinstance(rule.get("tool"), str) or not rule["tool"].strip():
        problems.append((("tool",), "`tool` names a tool, or a pattern such as `delete_*`."))
    when = rule.get("when")
    if when is not None and (
        not isinstance(when, Mapping)
        or not all(isinstance(v, (str, int, float, bool)) for v in when.values())
    ):
        problems.append(
            (("when",), "`when` maps argument names to the values that need approval.")
        )
    if "enabled" in rule and not isinstance(rule["enabled"], bool):
        problems.append((("enabled",), "`enabled` is true or false."))
    return problems


# ---------------------------------------------------------------------------
# Reading the section, failing closed
# ---------------------------------------------------------------------------


class PermissionsUnavailable(RuntimeError):
    """The project file's permissions cannot be read and none were read from it before."""


# The permissions last read from each project file, with the file's modification stamp.
_LAST_GOOD: dict[str, tuple[int, dict[str, t.Any]]] = {}
_LAST_GOOD_LOCK = threading.Lock()


def project_permissions(path: str | os.PathLike, strict: bool = False) -> dict[str, t.Any]:
    """Return the ``permissions`` section of the project file at *path*, read again when it changes.

    A file that cannot be read or parsed, or whose section is invalid, does
    not loosen anything: the permissions last read from it stay in force,
    logged as an error, and with none read before `PermissionsUnavailable`
    is raised, so callers deny access rather than fall back to defaults.
    With *strict* it is raised whenever the file can't be read now, for
    decisions such as handing out the first admin that must see the file
    as it is. No file at all sets nothing.
    """
    file = Path(path)
    key = str(file.resolve())
    try:
        if not file_present(file):
            if not file_seen(file):
                return {}
            raise FileNotFoundError(file)
        note_file(file)
        stamp = file.stat().st_mtime_ns
    except OSError as exc:
        return _last_good(key, exc, strict)
    with _LAST_GOOD_LOCK:
        cached = _LAST_GOOD.get(key)
    # A strict read sees the file as it is: an edit may keep the timestamp.
    if not strict and cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        data, positions = _parse(file.read_text(encoding="utf-8"), key)
        value = (
            load_permissions(
                Section("permissions", data["permissions"], Project(key, data, positions))
            )
            if "permissions" in data
            else {}
        )
    except (ProjectError, SectionError, OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return _last_good(key, exc, strict)
    with _LAST_GOOD_LOCK:
        _LAST_GOOD[key] = (stamp, value)
    return value


def _last_good(key: str, exc: Exception, strict: bool = False) -> dict[str, t.Any]:
    with _LAST_GOOD_LOCK:
        cached = _LAST_GOOD.get(key)
    if strict:
        raise PermissionsUnavailable(f"The permissions in the project file cannot be read: {exc}")
    if cached is None:
        logger.error("Denying access: the permissions in %s cannot be read: %s", key, exc)
        raise PermissionsUnavailable(
            f"The permissions in the project file cannot be read, so access is denied until "
            f"it is fixed: {exc}"
        )
    logger.error(
        "Keeping the permissions last read from %s; the file cannot be read now: %s", key, exc
    )
    return cached[1]


# ---------------------------------------------------------------------------
# Applying the section
# ---------------------------------------------------------------------------


def auth_code_fields(
    auth_config: AuthConfig | None, sources: Mapping[str, str], explicit: bool
) -> dict[str, str]:
    """Return the `AuthConfig` fields set in code, each with where.

    `flowdash serve` names the fields the project's ``__init__.py`` sets
    in ``settings_sources`` as ``auth_config.<field>`` (and the config
    itself as ``auth_config``); an ``auth_config`` given otherwise sets
    every field that differs from the default.
    """
    fields = (*AUTH_FIELDS, "user_groups")
    if "auth_config" in sources or any(k.startswith("auth_config.") for k in sources):
        return {
            name: f"{name} in {sources[f'auth_config.{name}']}"
            for name in fields
            if f"auth_config.{name}" in sources
        }
    if not explicit or auth_config is None:
        return {}
    default = AuthConfig()
    return {
        name: f"{name} set in code"
        for name in fields
        if getattr(auth_config, name) != getattr(default, name)
    }


def effective_auth_config(
    auth_config: AuthConfig | None,
    permissions: Mapping[str, t.Any] | None,
    in_code: t.Collection[str],
) -> AuthConfig:
    """Return *auth_config* with the section's settings for the fields not set in code."""
    config = auth_config or AuthConfig()
    permissions = permissions or {}
    changes: dict[str, t.Any] = {}
    if "default_allow" in permissions and "default_allow" not in in_code:
        changes["default_allow"] = permissions["default_allow"]
    if "admin_groups" in permissions and "admin_groups" not in in_code:
        changes["admin_groups"] = frozenset(permissions["admin_groups"])
    if "group_claims" in permissions and "group_claims" not in in_code:
        changes["group_claims"] = tuple(permissions["group_claims"])
    if "group_map" in permissions and "group_map" not in in_code:
        changes["group_map"] = normalize_group_map(permissions["group_map"])
    if "unmapped_groups" in permissions and "unmapped_groups" not in in_code:
        changes["unmapped_groups"] = permissions["unmapped_groups"]
    if "entra_graph" in permissions and "entra_graph" not in in_code:
        graph = permissions["entra_graph"]
        problem = entra_secret_problem(graph.get("client_secret")) if graph else None
        if problem:
            logger.warning("Microsoft Graph group lookups are off: %s", problem)
        else:
            changes["entra_graph"] = EntraGraphConfig.from_mapping(graph)
    if "group_header" in permissions and "group_header" not in in_code:
        changes["group_header"] = permissions["group_header"]
    people = permissions.get("people") or {}
    if people:
        user_groups = {user: frozenset(groups) for user, groups in config.user_groups.items()}
        for user, person in people.items():
            extra = frozenset(person.get("groups") or ())
            if extra:
                user_groups[user] = user_groups.get(user, frozenset()) | extra
        changes["user_groups"] = user_groups
    return dataclasses.replace(config, **changes) if changes else config


def assistant_allowed(permissions: Mapping[str, t.Any] | None, identity: Identity) -> bool:
    """Whether the section gives *identity* the assistant."""
    permissions = permissions or {}
    people = permissions.get("people") or {}
    for name in identity.user_names:
        if (people.get(name) or {}).get("assistant") is False:
            return False
    groups = permissions.get("assistant_groups")
    return groups is None or identity.in_groups(groups)


def _matcher(when: Mapping[str, t.Any]):
    def match(args: dict[str, t.Any]) -> bool:
        for name, expected in when.items():
            actual = args.get(name)
            if isinstance(expected, str):
                if not isinstance(actual, str) or not fnmatch.fnmatchcase(actual, expected):
                    return False
            elif actual != expected:
                return False
        return True

    return match


def approval_rules(permissions: Mapping[str, t.Any] | None) -> list:
    """Return the section's enabled approval rules as ``panel_agents.ApprovalRule`` objects."""
    from panel_agents import ApprovalRule

    rules = []
    for rule in (permissions or {}).get("approval_rules") or []:
        if rule.get("enabled", True) is False:
            continue
        when = rule.get("when")
        rules.append(ApprovalRule(rule["tool"], when=_matcher(when) if when else None))
    return rules


def describe_rule(rule: t.Any) -> tuple[str, str]:
    """Return a rule given in code or the file as the tool it matches and when, for the admin view."""
    if isinstance(rule, str):
        return rule, "Always"
    if isinstance(rule, Mapping):
        when = rule.get("when") or {}
        text = ", ".join(f"{k} is {v}" for k, v in when.items())
        return rule.get("tool", ""), text or "Always"
    tool = getattr(rule, "tool", str(rule))
    return tool, "Always" if getattr(rule, "when", None) is None else "Some calls (set in code)"
