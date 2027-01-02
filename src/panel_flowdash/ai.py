"""The project file's ``ai`` section: model providers, the models people may pick and their limits.

```yaml
ai:
  default: openai:gpt-6-luna
  providers:
    openrouter:
      api_key: ${OPENROUTER_API_KEY}
    ollama:
      base_url: http://127.0.0.1:11434
  models:
    - id: openai:gpt-6-luna
      label: Luna
      offered_to: [assistant, explore]
      settings: {max_tokens: 1000}
      monthly_limit: 50
      person_limit: 5
      fallback: anthropic:claude-haiku-5.5
```

A provider's ``api_key`` is a secret (see `panel_flowdash.secret_store`): a
``${VARIABLE}`` reference or a value stored encrypted from the admin view.
A provider without one uses its usual environment variable, e.g.
``OPENAI_API_KEY``. A model is offered to Ask and/or Explore
(``offered_to``) and, with ``groups``, only to members of those groups.
``settings`` are pydantic-ai model settings merged over the app's
``agent_model_settings`` for that model's requests. When a model's spend
this month reaches ``monthly_limit`` (US dollars), or one person's spend on
it reaches ``person_limit``, requests use its ``fallback`` instead, or are
refused when it has none under its own limits.

Models given in code (``agent_models``, ``--agent-model``) come first; an
entry here with the same id adds its offer, settings and limit to them.
Needs nothing beyond panel-flowdash; the model objects are made with
pydantic-ai when the agent extra is installed.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import datetime as dt
import functools
import hashlib
import ipaddress
import json
import logging
import math
import os
import tempfile
import threading
import time
import typing as t
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from panel_flowdash import web_tables
from panel_flowdash.netguard import EndpointBlocked, url_problem
from panel_flowdash.project import (
    ProjectError,
    SectionError,
    _retry_sharing,
    file_lock,
    host_storage,
)
from panel_flowdash.secret_store import (
    SecretError,
    SecretInfo,
    check_scope,
    check_secret,
    describe_secret,
    env_reference,
    resolve_secret,
    valid_endpoint,
)
from panel_flowdash.value_text import is_finite_number

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity
    from panel_flowdash.project import Section

logger = logging.getLogger(__name__)

SURFACES = {"assistant": "Ask", "explore": "Explore"}

# The model settings an admin may set per model, with their bounds.
MODEL_SETTINGS: dict[str, tuple[str, float, float | None, bool]] = {
    # key: (label, low, high, integer)
    "temperature": ("Temperature", 0.0, 2.0, False),
    "max_tokens": ("Max tokens", 1, None, True),
    "timeout": ("Timeout", 1, None, False),
}

_SETTING_DESCRIPTIONS = {
    "temperature": "Sampling temperature, from 0 (most predictable) to 2.",
    "max_tokens": "The most tokens the model may write in one response.",
    "timeout": "How long to wait for a response, in seconds.",
}

_TOP_KEYS = ("default", "providers", "models", "web_tables")
_PROVIDER_KEYS = ("api_key", "base_url")


def _known(keys: t.Iterable[str]) -> str:
    return ", ".join(f"`{k}`" for k in keys)


@dataclass(frozen=True)
class Provider:
    """A model provider: how its key is found and how a key is tested."""

    name: str
    label: str
    env: str | None
    test_url: str
    auth: str = "bearer"
    blurb: str = ""
    local: bool = False
    models_url: str | None = None
    """Where the provider lists its models, if not at ``test_url``."""


PROVIDERS: dict[str, Provider] = {
    p.name: p
    for p in (
        Provider("openai", "OpenAI", "OPENAI_API_KEY", "https://api.openai.com/v1/models"),
        Provider(
            "anthropic",
            "Anthropic",
            "ANTHROPIC_API_KEY",
            "https://api.anthropic.com/v1/models",
            auth="x-api-key",
            models_url="https://api.anthropic.com/v1/models?limit=1000",
        ),
        Provider(
            "openrouter",
            "OpenRouter",
            "OPENROUTER_API_KEY",
            "https://openrouter.ai/api/v1/key",
            blurb="One key for models of many providers",
            models_url="https://openrouter.ai/api/v1/models",
        ),
        Provider(
            "google-gla",
            "Google",
            "GOOGLE_API_KEY",
            "https://generativelanguage.googleapis.com/v1beta/models",
            auth="x-goog-api-key",
            models_url="https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        ),
        Provider("groq", "Groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1/models"),
        Provider("mistral", "Mistral", "MISTRAL_API_KEY", "https://api.mistral.ai/v1/models"),
        Provider(
            "ollama",
            "Ollama",
            None,
            "/api/tags",
            auth="none",
            blurb="Models running on a local server",
            local=True,
        ),
    )
}

OLLAMA_URL = "http://127.0.0.1:11434"


def _guarded(name: str, base_url: str | None) -> bool:
    """Whether requests to *base_url* go through :mod:`panel_flowdash.netguard`.

    A provider's own servers and Ollama's usual local address are FlowDash's
    defaults, not something a project chose.
    """
    if base_url is None:
        return False
    parts, default = urlsplit(base_url), urlsplit(OLLAMA_URL)
    return not (
        name == "ollama"
        and parts.scheme == default.scheme
        and parts.hostname in (default.hostname, "localhost", "::1")
        and parts.port == default.port
    )


def _plain_http_to_the_internet(name: str, base_url: str) -> bool:
    """Whether a cloud provider's *base_url* would send its key unencrypted to a public host.

    Plain http is for a local server (Ollama) or a gateway on this machine
    or the private network, which `netguard` admits only when the operator
    allows it.
    """
    provider = PROVIDERS.get(name)
    parts = urlsplit(base_url)
    if (provider is not None and provider.local) or parts.scheme.lower() != "http":
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _base_url_problem(name: str, base_url: t.Any) -> str | None:
    if not valid_endpoint(base_url):
        return "`base_url` is an http(s) URL."
    if _plain_http_to_the_internet(name, base_url):
        return "`base_url` is an https URL: plain http would send the key unencrypted."
    if _guarded(name, base_url) and (problem := url_problem(base_url)):
        return f"`base_url`: {problem}"
    return None


def _ai_key_problem(value):
    return check_secret(value, "api_key") or check_scope(
        value, "AI", {p.env for p in PROVIDERS.values()}
    )


def ai_reference(variable: str) -> str:
    """Return a reference only if the operator allows it for AI providers."""
    reference = env_reference(variable)
    if problem := _ai_key_problem(reference):
        raise SecretError(problem)
    return reference


def resolve_provider_key(value):
    """Resolve an allowed AI key, including references typed into the admin form."""
    if problem := _ai_key_problem(value):
        raise SecretError(problem)
    return resolve_secret(value)


def provider_name(model_id: str) -> str | None:
    """Return the provider a pydantic-ai model id names, e.g. ``openai`` for ``openai:gpt-5``."""
    prefix, sep, _ = model_id.partition(":")
    return prefix if sep else None


def check_model_settings(settings: t.Any) -> list[tuple[tuple, str]]:
    """Return the problems of a model's ``settings``, each with its path inside them."""
    if settings is None:
        return []
    if not isinstance(settings, Mapping):
        return [((), "`settings` is a mapping, e.g. `{temperature: 0}`.")]
    problems = []
    for key, value in settings.items():
        if key not in MODEL_SETTINGS:
            known = ", ".join(f"`{k}`" for k in MODEL_SETTINGS)
            problems.append(((key,), f"Unknown model setting {key!r}; known: {known}."))
            continue
        _label, low, high, integer = MODEL_SETTINGS[key]
        if not is_finite_number(value) or (integer and not float(value).is_integer()):
            kind = "a whole number" if integer else "a number"
            problems.append(((key,), f"`{key}` is {kind}."))
        elif value < low or (high is not None and value > high):
            span = f"between {low:g} and {high:g}" if high is not None else f"at least {low:g}"
            problems.append(((key,), f"`{key}` is {span}."))
    return problems


def load_ai(section: Section) -> dict[str, t.Any]:
    """Check the ``ai`` section and return it as plain data."""
    value = section.value
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SectionError("`ai` is a mapping with `providers`, `models` and `default`.")
    problems = []
    if "web_tables" in value:
        try:
            web_tables.settings(value["web_tables"])
        except ValueError as exc:
            problems.append(section.problem(("web_tables",), str(exc)))
    for key in value:
        if key not in _TOP_KEYS:
            problems.append(
                section.problem((key,), f"Unknown key {key!r}; known: {_known(_TOP_KEYS)}.", True)
            )
    providers = value.get("providers") or {}
    if not isinstance(providers, Mapping):
        problems.append(section.problem(("providers",), "`providers` is a mapping by name."))
        providers = {}
    for name, config in providers.items():
        if name not in PROVIDERS:
            known = ", ".join(f"`{p}`" for p in PROVIDERS)
            problems.append(
                section.problem(
                    ("providers", name), f"Unknown provider {name!r}; known: {known}.", True
                )
            )
            continue
        if config is None:
            continue
        if not isinstance(config, Mapping):
            problems.append(
                section.problem(
                    ("providers", name), "A provider is a mapping, e.g. `api_key: ...`."
                )
            )
            continue
        for key, item in config.items():
            if key == "api_key":
                message = _ai_key_problem(item)
            elif key == "base_url":
                message = _base_url_problem(name, item)
            else:
                message = f"Unknown provider setting {key!r}; known: {_known(_PROVIDER_KEYS)}."
            if message:
                problems.append(
                    section.problem(("providers", name, key), message, key not in _PROVIDER_KEYS)
                )
    models = value.get("models") or []
    if not isinstance(models, list):
        problems.append(section.problem(("models",), "`models` is a list of models."))
        models = []
    seen: set[str] = set()
    for i, model in enumerate(models):
        problems.extend(_model_problems(section, i, model, seen))
    default = value.get("default")
    if default is not None and (not isinstance(default, str) or not default.strip()):
        problems.append(section.problem(("default",), "`default` is a model id."))
    if problems:
        raise ProjectError(problems)
    return {key: value[key] for key in _TOP_KEYS if key in value}


_MODEL_KEYS = (
    "id",
    "label",
    "description",
    "offered_to",
    "groups",
    "settings",
    "monthly_limit",
    "person_limit",
    "fallback",
)

#: The ``ai`` section as JSON Schema, for ``ProjectSection.schema``.
SCHEMA: dict[str, t.Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "web_tables": {
            "type": "object",
            "description": "Search and import public tables as snapshots. Off by default.",
            "additionalProperties": False,
            "properties": {
                "provider": {
                    "type": "string",
                    "enum": list(web_tables.PROVIDERS),
                    "description": "Use url for direct links only, or choose a search provider.",
                },
                "monthly_limit": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Provider requests allowed per UTC month across the project (default 100).",
                },
                "allow": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Domains to allow, including subdomains. Empty allows all public hosts.",
                },
                "deny": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Domains to block, including subdomains, even if allowed above.",
                },
            },
        },
        "default": {
            "type": "string",
            "description": "The id of the model sessions start with, e.g. `openai:gpt-5`.",
        },
        "providers": {
            "type": "object",
            "description": "The model providers, by name: "
            + ", ".join(f"`{p}`" for p in PROVIDERS)
            + ".",
            "propertyNames": {"enum": list(PROVIDERS)},
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "api_key": {
                        "description": (
                            "The provider's key: a `${VARIABLE}` reference, or a key stored "
                            "encrypted from the admin view. Never the key itself."
                        ),
                    },
                    "base_url": {
                        "type": "string",
                        "description": "The http(s) URL of the provider's API, e.g. a local Ollama.",
                    },
                },
            },
        },
        "models": {
            "type": "array",
            "description": (
                "The models people may pick in Ask and Explore, after the ones given "
                "in code; an entry with the id of a model given in code adds to it."
            ),
            "items": {
                "type": "object",
                "required": ["id"],
                "additionalProperties": False,
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "The model as pydantic-ai names it, e.g. `openai:gpt-5`.",
                    },
                    "label": {"type": "string", "description": "The name the model picker shows."},
                    "description": {
                        "type": "string",
                        "description": "A line the model picker shows under the label.",
                    },
                    "offered_to": {
                        "type": "array",
                        "items": {"enum": list(SURFACES)},
                        "default": list(SURFACES),
                        "description": "Where the model is offered; `[]` offers it nowhere.",
                    },
                    "groups": {
                        "type": "array",
                        "items": {"type": "string"},
                        "default": [],
                        "description": "Offer the model only to these groups; omit it for everyone.",
                    },
                    "settings": {
                        "type": "object",
                        "additionalProperties": False,
                        "description": "Model settings: "
                        + ", ".join(f"`{k}`" for k in MODEL_SETTINGS)
                        + ".",
                        "properties": {
                            key: {
                                "type": "integer" if integer else "number",
                                "minimum": low,
                                **({} if high is None else {"maximum": high}),
                                "description": _SETTING_DESCRIPTIONS[key],
                            }
                            for key, (_label, low, high, integer) in MODEL_SETTINGS.items()
                        },
                    },
                    "monthly_limit": {
                        "type": "number",
                        "minimum": 0,
                        "description": "What everyone together may spend on it a month, in US dollars.",
                    },
                    "person_limit": {
                        "type": "number",
                        "minimum": 0,
                        "description": "What each person may spend on it a month, in US dollars.",
                    },
                    "fallback": {
                        "type": "string",
                        "description": (
                            "The id of another model used at either limit; without one, "
                            "requests are refused."
                        ),
                    },
                },
            },
        },
    },
}


def _model_problems(section: Section, i: int, model: t.Any, seen: set[str]) -> list:
    path = ("models", i)
    if not isinstance(model, Mapping):
        return [section.problem(path, "A model is a mapping with an `id`.")]
    problems = []
    for key in model:
        if key not in _MODEL_KEYS:
            known = ", ".join(f"`{k}`" for k in _MODEL_KEYS)
            problems.append(
                section.problem((*path, key), f"Unknown key {key!r}; known: {known}.", True)
            )
    model_id = model.get("id")
    if not isinstance(model_id, str) or ":" not in model_id:
        problems.append(
            section.problem((*path, "id"), "`id` names the model, e.g. `openai:gpt-5`.")
        )
    elif model_id in seen:
        problems.append(section.problem((*path, "id"), f"{model_id!r} is listed twice."))
    else:
        seen.add(model_id)
    for key in ("label", "description"):
        if model.get(key) is not None and not isinstance(model[key], str):
            problems.append(section.problem((*path, key), f"`{key}` is text."))
    offered = model.get("offered_to", list(SURFACES))
    if not isinstance(offered, list) or any(s not in SURFACES for s in offered):
        problems.append(
            section.problem(
                (*path, "offered_to"), "`offered_to` lists `assistant` and/or `explore`."
            )
        )
    groups = model.get("groups", [])
    if not isinstance(groups, list) or not all(isinstance(g, str) and g for g in groups):
        problems.append(section.problem((*path, "groups"), "`groups` is a list of group names."))
    for sub, message in check_model_settings(model.get("settings")):
        problems.append(section.problem((*path, "settings", *sub), message))
    for key in ("monthly_limit", "person_limit"):
        limit = model.get(key)
        if limit is not None and (not is_finite_number(limit) or limit < 0):
            problems.append(section.problem((*path, key), f"`{key}` is an amount in US dollars."))
    fallback = model.get("fallback")
    if fallback is not None and (not isinstance(fallback, str) or fallback == model_id):
        problems.append(
            section.problem((*path, "fallback"), "`fallback` is the id of another model.")
        )
    return problems


@dataclass(frozen=True)
class ModelEntry:
    """A model as the admin view and the sessions see it: from code, the project file or both.

    ``locked`` names where a model given in code is set; its id, label
    and description are then read-only.
    """

    id: str
    label: str | None = None
    description: str | None = None
    offered_to: tuple[str, ...] = tuple(SURFACES)
    groups: tuple[str, ...] = ()
    settings: Mapping[str, t.Any] = field(default_factory=dict)
    monthly_limit: float | None = None
    person_limit: float | None = None
    fallback: str | None = None
    locked: str | None = None
    model: t.Any = None

    @property
    def name(self) -> str:
        """Return the label, or the id."""
        return self.label or self.id

    @property
    def provider(self) -> str | None:
        """Return the provider's name."""
        return provider_name(self.id)

    def offered(self, identity: Identity | None, surface: str) -> bool:
        """Whether the model is offered to *identity* in *surface*, ``assistant`` or ``explore``."""
        if surface not in self.offered_to:
            return False
        return not self.groups or (identity is not None and identity.in_groups(self.groups))

    def to_data(self) -> dict[str, t.Any]:
        """Return the project file entry of the model."""
        data: dict[str, t.Any] = {"id": self.id}
        if not self.locked:
            data.update(
                {k: v for k, v in (("label", self.label), ("description", self.description)) if v}
            )
        if tuple(self.offered_to) != tuple(SURFACES):
            data["offered_to"] = list(self.offered_to)
        if self.groups:
            data["groups"] = list(self.groups)
        if self.settings:
            data["settings"] = dict(self.settings)
        if self.monthly_limit is not None:
            data["monthly_limit"] = self.monthly_limit
        if self.person_limit is not None:
            data["person_limit"] = self.person_limit
        if self.fallback:
            data["fallback"] = self.fallback
        return data


def _entry(data: Mapping[str, t.Any], **extra) -> ModelEntry:
    return ModelEntry(
        id=data["id"],
        label=data.get("label"),
        description=data.get("description"),
        offered_to=tuple(data.get("offered_to", SURFACES)),
        groups=tuple(data.get("groups") or ()),
        settings=dict(data.get("settings") or {}),
        monthly_limit=data.get("monthly_limit"),
        person_limit=data.get("person_limit"),
        fallback=data.get("fallback"),
        **extra,
    )


def model_entries(
    ai: Mapping[str, t.Any] | None, code_models: Sequence[t.Any] = (), locked: str | None = None
) -> list[ModelEntry]:
    """Return the models: those given in code (*code_models*, ModelChoices) first, then the file's.

    A file entry with the id of a model given in code adds its offer,
    settings, limit and fallback to it.
    """
    listed = {m["id"]: m for m in (ai or {}).get("models") or []}
    entries = []
    for choice in code_models:
        data = listed.pop(choice.id, {"id": choice.id})
        entries.append(
            _entry(
                {**data, "label": choice.label, "description": choice.description},
                locked=locked or "set in code",
                model=choice.model,
            )
        )
    entries.extend(_entry(data) for data in listed.values())
    return entries


def default_model_id(
    ai: Mapping[str, t.Any] | None, entries: Sequence[ModelEntry], code_default: str | None
) -> str | None:
    """Return the default model: the one given in code, else the file's, else the first.

    The default is the assistant's model, so a model not offered to the
    assistant is passed over, for the first that is.
    """
    ids = [e.id for e in entries if "assistant" in e.offered_to] or [e.id for e in entries]
    for candidate in (code_default, (ai or {}).get("default")):
        if candidate and candidate in ids:
            return candidate
    return ids[0] if ids else None


def provider_config(ai: Mapping[str, t.Any] | None, name: str | None) -> dict[str, t.Any]:
    """Return the project file's settings of provider *name*."""
    return dict(((ai or {}).get("providers") or {}).get(name or "") or {})


def provider_key(ai: Mapping[str, t.Any] | None, name: str) -> t.Any:
    """Return how provider *name*'s key is written: the file's, else its usual variable."""
    configured = provider_config(ai, name).get("api_key")
    if configured is not None:
        return configured
    provider = PROVIDERS.get(name)
    return f"${{{provider.env}}}" if provider is not None and provider.env else None


def ollama_endpoint(base_url: str | None = None) -> str:
    """Resolve Ollama's OpenAI URL from the project, OLLAMA_BASE_URL, OLLAMA_HOST or localhost."""
    if base_url is None:
        base_url = os.getenv("OLLAMA_BASE_URL") or None
    if base_url is None and (host := os.getenv("OLLAMA_HOST")):
        base_url = host if "://" in host else f"http://{host}"
        if valid_endpoint(base_url):
            url = urlsplit(base_url)
            if url.port is None:
                base_url = url._replace(netloc=f"{url.netloc}:11434").geturl()
    base = (OLLAMA_URL if base_url is None else base_url).rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def model_base_url(name: str | None, base_url: str | None) -> str | None:
    """Return the URL the model client uses, including Ollama's environment defaults."""
    if name == "ollama":
        return ollama_endpoint(base_url)
    return base_url.rstrip("/") if base_url else None


def ollama_model(name: str, *, base_url: str | None = None, api_key: str | None = None) -> t.Any:
    """Build a local chat model with tool-call retries and a loaded-context check."""
    if not name.strip():
        raise SecretError("Ollama requires a model name after 'ollama:'.")
    base = ollama_endpoint(base_url)
    if problem := _base_url_problem("ollama", base):
        raise SecretError(f"Invalid Ollama {problem}")
    try:
        from panel_flowdash._ollama import LocalModel
    except ImportError as exc:
        raise SecretError("Ollama requires pydantic-ai-slim[openai].") from exc
    return LocalModel(name, base, api_key, guarded=_guarded("ollama", base))


def model_object(entry: ModelEntry, ai: Mapping[str, t.Any] | None) -> t.Any:
    """Build a pydantic-ai model for Ollama or a provider configured in the project.

    The key goes to the provider's client, never into ``os.environ``. None
    leaves the id to pydantic-ai, which reads the usual environment
    variable. An unusable explicit configuration raises `SecretError`.
    """
    if entry.model is not None:
        return entry.model
    name = entry.provider
    config = provider_config(ai, name)
    if name not in PROVIDERS or (not config and name != "ollama"):
        return None
    if "base_url" in config:
        if not valid_endpoint(config["base_url"]):
            raise SecretError("Invalid provider URL.")
        if _plain_http_to_the_internet(name, config["base_url"]):
            raise SecretError(f"The {name} provider URL must use https.")
    kwargs: dict[str, t.Any] = {}
    if "api_key" in config:
        kwargs["api_key"] = resolve_provider_key(config["api_key"])
        if not kwargs["api_key"]:
            raise SecretError(f"The configured {name} key is missing.")
    if name == "ollama":
        return ollama_model(entry.id.partition(":")[2], base_url=config.get("base_url"), **kwargs)
    try:
        from pydantic_ai.models import infer_model
        from pydantic_ai.providers import infer_provider_class
    except ImportError as exc:
        raise SecretError("The configured provider requires pydantic-ai.") from exc
    if "base_url" in config:
        base = model_base_url(name, config["base_url"])
        kwargs["base_url"] = base
        if _guarded(name, base):
            kwargs["http_client"] = _guarded_client(name, base)
    try:
        return infer_model(entry.id, provider_factory=lambda n: infer_provider_class(n)(**kwargs))
    except Exception as exc:
        raise SecretError(f"Could not make the model {entry.id}: {type(exc).__name__}.") from None


def _guarded_client(name: str, base_url: str) -> t.Any:
    """Return the provider's HTTP client for *base_url*, reaching only allowed addresses."""
    if problem := url_problem(base_url):
        raise SecretError(f"The {name} provider URL is not allowed: {problem}")
    try:
        import httpx2

        from panel_flowdash.netguard import async_client
    except ImportError as exc:
        raise SecretError("The configured provider URL requires httpx2.") from exc
    return async_client(timeout=httpx2.Timeout(600, connect=5))


def model_fingerprint(entry: ModelEntry, ai: Mapping[str, t.Any] | None) -> str:
    """Return a hash of what *entry*'s model object is made with: its provider's key and URL.

    Two fingerprints differ when an admin edited what the model is made
    with, e.g. its key, so a session can make it again. The key is resolved,
    so a key replaced under the same reference counts too, and only its hash
    is kept. The model's settings are left out: they go into every request.
    """
    if entry.model is not None:
        # A model object given in code ignores the provider config, and stays the same model for as long as it is the same object.
        data: dict[str, t.Any] = {"model": id(entry.model)}
    else:
        config = provider_config(ai, entry.provider)
        if entry.provider == "ollama":
            config["base_url"] = ollama_endpoint(config.get("base_url"))
        if "api_key" in config:
            try:
                config["api_key"] = resolve_provider_key(config["api_key"])
            except SecretError:
                pass
        data = {"provider": config}
    text = json.dumps(data, sort_keys=True, default=repr)
    return hashlib.sha256(text.encode()).hexdigest()


def model_choice(entry: ModelEntry, ai: Mapping[str, t.Any] | None, default: str | None = None):
    """Return the ``panel_agents.ModelChoice`` a session offers for *entry*.

    The project's *default* model is tagged as such in the model menus.
    """
    from panel_agents import ModelChoice

    from panel_flowdash.agent.models import DEFAULT_TAG

    tag = DEFAULT_TAG if default is not None and entry.id == default else None
    return ModelChoice(entry.id, entry.label, entry.description, model_object(entry, ai), tag=tag)


def check_cost(cost: float | None) -> None:
    """Reject amounts that could reduce spend or disable a budget check."""
    if cost is not None and (not math.isfinite(cost) or cost < 0):
        raise ValueError("Cost must be finite and non-negative.")


def check_requests(requests: int) -> None:
    """Reject request counts that could reduce the count or corrupt it."""
    if isinstance(requests, bool) or not isinstance(requests, int) or requests < 0:
        raise ValueError("Requests must be a non-negative integer.")


def sum_costs(costs: t.Iterable[float | None]) -> float | None:
    """Return the sum of the known *costs*, checking each, or None when none is known."""
    known = [cost for cost in costs if cost is not None]
    for cost in known:
        check_cost(cost)
    return sum(known) if known else None


def month_key(when: dt.datetime | None = None) -> str:
    """Return the month spend is counted in, e.g. ``2026-11`` (UTC)."""
    return (when or dt.datetime.now(dt.UTC)).strftime("%Y-%m")


# How many of the admins' destructive actions the ledger keeps.
ADMIN_LOG_SIZE = 500

# How often the dashboard opens noted in memory are written to the ledger.
OPENS_FLUSH_SECONDS = 60.0


class SpendSnapshot:
    """One budget decision's view of this month's spend: each model's total and one person's.

    *read* is called with the person on first use and returns the totals
    and the person's spend by model. While it fails, or an amount is not a
    valid cost, the spend is infinite, so a capped model falls back or
    refuses rather than spending without a limit.
    """

    def __init__(
        self,
        read: Callable[[str | None], tuple[Mapping[str, t.Any], Mapping[str, t.Any]]],
        user: str | None,
    ):
        self._load = read
        self.user = user
        self._spend: tuple[Mapping[str, t.Any], Mapping[str, t.Any]] | None = None
        self._failed = False

    def _amounts(self, which: int, model_id: str) -> float:
        if self._spend is None and not self._failed:
            try:
                self._spend = self._load(self.user)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                logger.warning("Could not read the spend of %s: %s", model_id, exc)
                self._failed = True
        if self._spend is None:
            return math.inf
        try:
            amount = float(self._spend[which].get(model_id, 0.0))
            check_cost(amount)
        except (ValueError, TypeError) as exc:
            logger.warning("Could not read the spend of %s: %s", model_id, exc)
            return math.inf
        return amount

    def spent(self, model_id: str) -> float:
        """Return this month's spend on *model_id* in US dollars, infinity if it cannot be read."""
        return self._amounts(0, model_id)

    def person_spent(self, model_id: str) -> float:
        """Return the person's spend on *model_id*, infinity on read failure, 0 without a person."""
        return self._amounts(1, model_id) if self.user else 0.0


class UsageLedger:
    """What models cost, who opened the app and its dashboards, and what admins did, by the project.

    It is a JSON file. Without a path everything is kept in memory for the process. Every
    process serving the project adds to the same file: each change is a
    read-modify-write under an OS file lock (``usage.json.lock``), so
    several workers, or people sharing the project on a network drive, do
    not lose each other's spend.

    A missing file means no usage yet. If the file is unreadable or corrupt,
    writes leave it intact. Budget checks treat the spend as infinite so a
    capped model falls back or refuses the request without resetting usage.
    """

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path is not None else None
        self._thread_lock = threading.Lock()
        self._memory: dict[str, t.Any] = {}
        self._opens: dict[str, str] = {}
        self._visits: dict[str, dict[str, t.Any]] = {}
        self._opens_lock = threading.Lock()
        self._opens_flushed = time.monotonic()
        # The file's bytes as last read, by its (inode, mtime, size), so reading
        # who visited does not take the lock while nobody wrote the file.
        self._seen: tuple[tuple[int, int, int], bytes] | None = None
        atexit.register(self.flush_opens)

    @contextlib.contextmanager
    def _lock(self):
        with self._thread_lock:
            if self.path is None:
                yield
                return
            with file_lock(self.path.with_name(self.path.name + ".lock")):
                yield

    def _read(self) -> dict[str, t.Any]:
        if self.path is None:
            return self._memory
        # Only a missing file reads as empty: a read failing for another reason,
        # e.g. a sharing violation on Windows, must not reset what the file holds
        # once a change to it is written back.
        try:
            before = _retry_sharing(self.path.stat)
            raw = _retry_sharing(self.path.read_bytes)
            after = _retry_sharing(self.path.stat)
        except FileNotFoundError:
            return {}
        signature = _signature(after)
        self._seen = (signature, raw) if signature == _signature(before) else None
        return self._parse(raw)

    def _parse(self, raw: bytes) -> dict[str, t.Any]:
        try:
            # A ValueError covers bytes that are not UTF-8 as well as text that is not JSON.
            data = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise OSError(f"Invalid usage ledger: {self.path}") from exc
        if not isinstance(data, dict):
            raise OSError(f"Invalid usage ledger: {self.path}")
        return _renamed_keys(data)

    def _write(self, data: dict[str, t.Any]) -> None:
        if self.path is None:
            self._memory = data
            return
        self._seen = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".usage.")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            _retry_sharing(lambda: os.replace(temporary, self.path))
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def add(
        self,
        model_id: str,
        cost: float | None,
        when: dt.datetime | None = None,
        user: str | None = None,
        requests: int = 1,
    ) -> None:
        """Count *requests* by *user* to *model_id* that cost *cost* US dollars together (None: unknown)."""
        check_cost(cost)
        check_requests(requests)
        try:
            with self._lock():
                self._add(model_id, cost, when, user, requests)
        except OSError as exc:
            logger.warning("Could not record the spend of %s: %s", model_id, exc)

    def reserve_request(self, model_id: str, limit: int) -> bool:
        """Count a request before dispatch, atomically refusing it at the monthly limit."""
        when = dt.datetime.now(dt.UTC)
        with self._lock():
            data = self._read()
            month = data.get("spend", {}).get(month_key(when), {})
            if month.get(model_id, {}).get("requests", 0) >= limit:
                return False
            self._add(model_id, None, when, None, data=data)
            return True

    def _add(
        self,
        model_id: str,
        cost: float | None,
        when: dt.datetime | None,
        user: str | None,
        requests: int = 1,
        data: dict[str, t.Any] | None = None,
    ) -> None:
        if data is None:
            data = self._read()
        month = data.setdefault("spend", {}).setdefault(month_key(when), {})
        spent = month.setdefault(model_id, {"usd": 0.0, "requests": 0})
        spent["usd"] = round(spent["usd"] + (cost or 0.0), 6)
        spent["requests"] += requests
        if user:
            people = spent.setdefault("people", {})
            people[user] = round(float(people.get(user, 0.0)) + (cost or 0.0), 6)
        self._write(data)

    def month(self, model_id: str, when: dt.datetime | None = None) -> tuple[float, int]:
        """Return the US dollars spent on *model_id* this month and the number of requests."""
        spent = self._locked_read().get("spend", {}).get(month_key(when), {}).get(model_id) or {}
        return float(spent.get("usd", 0.0)), int(spent.get("requests", 0))

    def spent(self, model_id: str) -> float:
        """Return this month's spend in US dollars, or infinity if it cannot be read."""
        return self.snapshot(None).spent(model_id)

    def people_spent(self, model_id: str, when: dt.datetime | None = None) -> dict[str, float]:
        """Return the US dollars each person spent on *model_id* this month, by user name."""
        spent = self._locked_read().get("spend", {}).get(month_key(when), {}).get(model_id) or {}
        people = spent.get("people")
        return {u: float(v) for u, v in people.items()} if isinstance(people, dict) else {}

    def person_spent(self, model_id: str, user: str | None) -> float:
        """Return *user*'s monthly spend in USD, infinity on read failure, or 0 without a user."""
        return self.snapshot(user).person_spent(model_id)

    def snapshot(self, user: str | None) -> SpendSnapshot:
        """Return this month's spend as one strict read sees it, for one budget decision.

        The ledger is read the first time the snapshot is asked, so a
        decision on models without limits reads nothing. A snapshot is never
        kept past the decision: the next one reads the spend again.
        """
        return SpendSnapshot(self._month_spend, user)

    def _month_spend(self, user: str | None) -> tuple[dict[str, t.Any], dict[str, t.Any]]:
        month = self._locked_read(strict=True).get("spend", {}).get(month_key(), {})
        totals, people = {}, {}
        for model_id, spent in month.items():
            totals[model_id] = spent.get("usd", 0.0)
            if user:
                people[model_id] = spent.get("people", {}).get(user, 0.0)
        return totals, people

    def see(
        self,
        user: str,
        groups: t.Iterable[str] = (),
        when: dt.datetime | None = None,
        *,
        provider_groups: t.Iterable[str] = (),
    ) -> None:
        """Note that *user*, a member of *groups*, opened the app.

        *provider_groups* are those of *groups* the sign-in provider and the
        ``resolve_groups`` callback gave, which Admin > Users can't take away.

        Like dashboard opens, a repeat visit to a ledger file is kept in memory
        and written with them (see `opened`), so opening the app neither waits
        for the file lock nor for the disk; `people` includes them meanwhile.
        A first visit, or one whose groups differ from those recorded, is
        written at once: scheduled reports and schedule edits authorize people
        by the groups recorded here, so other processes must see a change
        straight away.
        """
        visit = {
            "last_seen": (when or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds"),
            "groups": sorted(groups),
            "provider_groups": sorted(provider_groups),
        }
        if self.path is not None:
            with self._opens_lock:
                known = self._visits.get(user)
            if known is None:
                people = self._locked_read().get("people")
                known = people.get(user) if isinstance(people, dict) else None
            changed = not isinstance(known, dict) or any(
                known.get(key) != visit[key] for key in ("groups", "provider_groups")
            )
            with self._opens_lock:
                if _newer(visit, self._visits.get(user)):
                    self._visits[user] = visit
                due = changed or time.monotonic() - self._opens_flushed >= OPENS_FLUSH_SECONDS
            if due:
                self.flush_opens()
            return
        with self._lock():
            data = self._read()
            people = data.setdefault("people", {})
            people[user] = _with_visit(people.get(user), visit)
            self._write(data)

    def preference(self, user: str, key: str, default: t.Any = None) -> t.Any:
        """Return what *user* last chose for *key*, e.g. ``"rail"``, else *default*."""
        person = self.people().get(user)
        preferences = person.get("preferences") if isinstance(person, dict) else None
        if not isinstance(preferences, dict):
            return default
        return preferences.get(key, default)

    def set_preference(self, user: str, key: str, value: t.Any) -> None:
        """Remember *value* as what *user* chose for *key*, kept with their record of visits."""
        try:
            with self._lock():
                data = self._read()
                people = data.setdefault("people", {})
                person = people.get(user)
                if not isinstance(person, dict):
                    person = people[user] = {}
                preferences = person.get("preferences")
                if not isinstance(preferences, dict):
                    preferences = person["preferences"] = {}
                preferences[key] = value
                self._write(data)
        except OSError as exc:
            logger.warning("Could not remember a choice of %s: %s", user, exc)

    def _locked_read(self, *, strict: bool = False) -> dict[str, t.Any]:
        try:
            if self.path is not None:
                # Avoid creating a lock before the first write. Path.exists() can
                # also return False on permission errors, which must block spend.
                try:
                    stat = _retry_sharing(self.path.stat)
                except FileNotFoundError:
                    return {}
                seen = self._seen
                # Spend is always read under the lock, for the budget checks.
                if not strict and seen is not None and seen[0] == _signature(stat):
                    return self._parse(seen[1])
            with self._lock():
                return self._read()
        except OSError:
            if strict:
                raise
            try:
                return self._read()
            except OSError as exc:
                logger.warning("Could not read %s: %s", self.path, exc)
                return {}

    def people(self) -> dict[str, dict[str, t.Any]]:
        """Return who opened the app, with when they were last seen and their groups then."""
        people = self._locked_read().get("people")
        result = dict(people) if isinstance(people, dict) else {}
        with self._opens_lock:
            pending = dict(self._visits)
        for user, visit in pending.items():
            if _newer(visit, result.get(user)):
                result[user] = _with_visit(result.get(user), visit)
        return result

    def opened(self, asset_id: str, when: dt.datetime | None = None) -> None:
        """Note that someone opened the dashboard *asset_id*.

        Opens are kept in memory and written together at most every
        ``OPENS_FLUSH_SECONDS`` (and when the process exits), so opening a
        dashboard does not take the file lock each time.
        """
        stamp = (when or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds")
        with self._opens_lock:
            previous = self._opens.get(asset_id)
            if previous is None or stamp > previous:
                self._opens[asset_id] = stamp
            due = time.monotonic() - self._opens_flushed >= OPENS_FLUSH_SECONDS
        if due:
            self.flush_opens()

    def flush_opens(self) -> None:
        """Write the dashboard opens and visits noted since the last write, in one write."""
        with self._opens_lock:
            opens, self._opens = self._opens, {}
            visits, self._visits = self._visits, {}
            self._opens_flushed = time.monotonic()
        if not opens and not visits:
            return
        try:
            with self._lock():
                data = self._read()
                if opens:
                    known = data.setdefault("assets", {})
                    for asset_id, stamp in opens.items():
                        previous = (known.get(asset_id) or {}).get("last_opened")
                        if not isinstance(previous, str) or stamp > previous:
                            known[asset_id] = {"last_opened": stamp}
                if visits:
                    people = data.setdefault("people", {})
                    for user, visit in visits.items():
                        # A visit another process wrote since is newer, groups and all.
                        if _newer(visit, people.get(user)):
                            people[user] = _with_visit(people.get(user), visit)
                self._write(data)
        except OSError as exc:
            logger.warning("Could not record dashboard opens and visits: %s", exc)

    def dashboards(self) -> dict[str, dict[str, t.Any]]:
        """Return when each dashboard was last opened, by id, including opens not written yet."""
        dashboards = self._locked_read().get("assets")
        result = dict(dashboards) if isinstance(dashboards, dict) else {}
        with self._opens_lock:
            pending = dict(self._opens)
        for asset_id, stamp in pending.items():
            previous = (result.get(asset_id) or {}).get("last_opened")
            if not isinstance(previous, str) or stamp > previous:
                result[asset_id] = {"last_opened": stamp}
        return result

    def forget_dashboards(self, asset_ids: t.Iterable[str]) -> None:
        """Drop what is noted about the dashboards *asset_ids*, e.g. once deleted."""
        ids = set(asset_ids)
        with self._opens_lock:
            for asset_id in ids:
                self._opens.pop(asset_id, None)
        try:
            with self._lock():
                data = self._read()
                opened = data.get("assets")
                if isinstance(opened, dict) and ids & set(opened):
                    data["assets"] = {k: v for k, v in opened.items() if k not in ids}
                    self._write(data)
        except OSError as exc:
            logger.warning("Could not update the record of opened dashboards: %s", exc)

    def record(
        self,
        user: str,
        action: str,
        dashboards: t.Sequence[t.Mapping[str, str]] = (),
        when: dt.datetime | None = None,
        **details: t.Any,
    ) -> dict[str, t.Any]:
        """Add an admin's *action* on *dashboards* (each an ``id`` and ``title``) to the admin log."""
        entry = {
            "when": (when or dt.datetime.now(dt.UTC)).isoformat(timespec="seconds"),
            "user": user,
            "action": action,
            "assets": [dict(d) for d in dashboards],
            **details,
        }
        logger.info(
            "Admin %s: %s %s", user, action, ", ".join(d.get("id", "") for d in dashboards)
        )
        try:
            with self._lock():
                data = self._read()
                log = data.get("admin_log")
                log = log if isinstance(log, list) else []
                data["admin_log"] = [*log, entry][-ADMIN_LOG_SIZE:]
                self._write(data)
        except OSError as exc:
            logger.warning("Could not write the admin log: %s", exc)
        return entry

    def admin_log(self) -> list[dict[str, t.Any]]:
        """Return the admin log, oldest first."""
        log = self._locked_read().get("admin_log")
        return [e for e in log if isinstance(e, dict)] if isinstance(log, list) else []


def _renamed_keys(data: dict[str, t.Any]) -> dict[str, t.Any]:
    """Read a usage file written before dashboards became assets with today's keys."""
    if "dashboards" in data:
        data.setdefault("assets", data.pop("dashboards"))
    for entry in data.get("admin_log") or []:
        if isinstance(entry, dict) and "dashboards" in entry:
            entry.setdefault("assets", entry.pop("dashboards"))
    return data


def _newer(visit: dict[str, t.Any], person: t.Any) -> bool:
    """Whether *visit* is at least as recent as what *person* records."""
    previous = person.get("last_seen") if isinstance(person, dict) else None
    return not isinstance(previous, str) or visit["last_seen"] >= previous


def _with_visit(person: t.Any, visit: dict[str, t.Any]) -> dict[str, t.Any]:
    # The person's preferences, e.g. whether they keep the rail open, stay.
    return {
        **(person if isinstance(person, dict) else {}),
        **visit,
        "groups": list(visit["groups"]),
        "provider_groups": list(visit["provider_groups"]),
    }


def _signature(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


_LEDGERS: dict[str, UsageLedger] = {}
_LEDGERS_LOCK = threading.Lock()

USAGE_FILE = Path(".flowdash") / "usage.json"


def ledger_for(directory: str | os.PathLike | None) -> UsageLedger:
    """Return the spend ledger of the project in *directory* (in memory without one).

    A directory whose data a host keeps (`~panel_flowdash.project.host_directory`) gets the host's.
    """
    if (host := host_storage(directory)) is not None:
        return host.ledger
    key = str(Path(directory).resolve() / USAGE_FILE) if directory is not None else ""
    with _LEDGERS_LOCK:
        if key not in _LEDGERS:
            _LEDGERS[key] = UsageLedger(key or None)
        return _LEDGERS[key]


def _dollars(amount: float) -> str:
    return f"${amount:,.2f}"


def plan_model(
    entries: Mapping[str, ModelEntry],
    model_id: str,
    ledger: UsageLedger | None,
    user: str | None,
) -> tuple[str | None, str | None]:
    """`select_model` on one snapshot of *ledger*'s spend, read once for the whole decision."""
    if ledger is None:
        return select_model(entries, model_id, lambda _m: 0.0)
    spend = ledger.snapshot(user)
    return select_model(entries, model_id, spend.spent, spend.person_spent)


def select_model(
    entries: Mapping[str, ModelEntry],
    model_id: str,
    spent: Callable[[str], float],
    person_spent: Callable[[str], float] | None = None,
) -> tuple[str | None, str | None]:
    """Return the model a request picked as *model_id* runs with, and a note on why if another.

    A model whose spend this month (*spent*) reached its ``monthly_limit``,
    or whose spend by the person asking (*person_spent*) reached its
    ``person_limit``, gives way to its fallback, and that one to its own;
    None (with the reason) when none is under its limits.
    """
    first = entries.get(model_id)
    if first is None:
        return model_id, None

    def over(entry: ModelEntry) -> str | None:
        if entry.monthly_limit is not None and spent(entry.id) >= entry.monthly_limit:
            return f"its monthly limit of {_dollars(entry.monthly_limit)}"
        if (
            entry.person_limit is not None
            and person_spent is not None
            and person_spent(entry.id) >= entry.person_limit
        ):
            return f"your monthly limit of {_dollars(entry.person_limit)}"
        return None

    reason = over(first)
    current: str | None = model_id
    seen: set[str] = set()
    while current is not None and current not in seen:
        seen.add(current)
        entry = entries.get(current)
        if entry is None:
            # A fallback that is no longer a model.
            break
        if (reason if current == model_id else over(entry)) is None:
            if current == model_id:
                return current, None
            return current, f"{first.name} reached {reason}, so this request uses {entry.name}."
        current = entry.fallback
    return None, (
        f"{first.name} reached {reason}"
        + (" and its fallback is over its limit too." if first.fallback else ".")
        + " An admin can raise the limit under Admin, AI."
    )


@dataclass(frozen=True)
class KeyCheck:
    """How a provider answered a test of its key, never holding the key."""

    ok: bool
    message: str
    when: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.UTC))


# The last test of each provider's key in this process, shown on its card.
KEY_CHECKS: dict[str, KeyCheck] = {}

Fetch = Callable[[str, Mapping[str, str]], t.Awaitable[tuple[int, str]]]


@contextlib.asynccontextmanager
async def _http_client(guarded: bool) -> t.AsyncIterator[t.Any]:
    from tornado.httpclient import AsyncHTTPClient

    if not guarded:
        yield AsyncHTTPClient()
        return
    from tornado.simple_httpclient import SimpleAsyncHTTPClient

    from panel_flowdash.netguard import tornado_resolver

    # Not AsyncHTTPClient: a host may configure curl, which ignores the resolver and honors proxies.
    client = SimpleAsyncHTTPClient(
        force_instance=True, resolver=tornado_resolver(), max_body_size=MAX_LIST_BYTES
    )
    try:
        yield client
    finally:
        client.close()


async def _fetch(url: str, headers: Mapping[str, str], guarded: bool = False) -> tuple[int, str]:
    from tornado.httpclient import HTTPClientError

    try:
        async with _http_client(guarded) as client:
            response = await client.fetch(
                url,
                headers=dict(headers),
                request_timeout=15,
                raise_error=False,
                follow_redirects=False,
            )
    except HTTPClientError as exc:  # pragma: no cover - raise_error=False
        return exc.code, exc.message or ""
    return response.code, response.reason or ""


def _request(
    provider: Provider, key: str | None, base_url: str | None, url: str
) -> tuple[str, dict[str, str]]:
    """Return *url* (a path on a local server) and the headers that carry *key*."""
    headers: dict[str, str] = {}
    if provider.local:
        assert base_url is not None
        return base_url.removesuffix("/v1") + url, headers
    if key:
        if provider.auth == "bearer":
            headers["Authorization"] = f"Bearer {key}"
        else:
            headers[provider.auth] = key
    if provider.name == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    return url, headers


async def check_key(
    name: str, key: str | None = None, base_url: str | None = None, fetch: Fetch | None = None
) -> KeyCheck:
    """Ask provider *name* whether *key* is valid (or a local server whether it is up)."""
    provider = PROVIDERS[name]
    if not provider.local and not key:
        return KeyCheck(False, "No key is set.")
    if provider.local:
        base_url = ollama_endpoint(base_url)
    if base_url is not None and (problem := _base_url_problem(name, base_url)):
        return KeyCheck(False, problem)
    url, headers = _request(provider, key, base_url, provider.test_url)
    if fetch is None and _guarded(name, base_url):
        fetch = functools.partial(_fetch, guarded=True)
    try:
        status, reason = await asyncio.wait_for((fetch or _fetch)(url, headers), 20)
    except EndpointBlocked as exc:
        return KeyCheck(False, str(exc))
    except Exception as exc:
        message = f"{provider.label} could not be reached ({type(exc).__name__})."
        return KeyCheck(False, message)
    if 200 <= status < 300:
        return KeyCheck(True, f"{provider.label} accepted the key." if key else "Reachable.")
    if status in (401, 403):
        return KeyCheck(
            False,
            f"{provider.label} rejected the key ({status} {reason or 'Unauthorized'}). "
            "Check that it was copied in full and has not been revoked.",
        )
    if status == 599:
        return KeyCheck(False, f"{provider.label} could not be reached.")
    return KeyCheck(False, f"{provider.label} answered {status} {reason}.".rstrip() + ".")


@dataclass(frozen=True)
class ModelList:
    """The model ids a provider listed, as pydantic-ai ids (``openai:gpt-5``), or why it did not."""

    ids: tuple[str, ...]
    message: str = ""


# Listed models per provider and key, for MODEL_LIST_TTL seconds; keyed by a hash, never the key.
_MODEL_LISTS: dict[tuple[str, str], tuple[float, ModelList]] = {}
MODEL_LIST_TTL = 600

FetchBody = Callable[[str, Mapping[str, str]], t.Awaitable[tuple[int, str]]]

# Ids from OpenAI and Groq lists that are not chat models.
_NOT_CHAT = (
    "embedding",
    "whisper",
    "tts",
    "dall-e",
    "moderation",
    "transcribe",
    "babbage",
    "davinci",
    "guard",
    "image",
    "audio",
    "realtime",
    "gpt-live",
)


#: A model list is a few hundred kilobytes at most.
MAX_LIST_BYTES = 8_000_000


async def _fetch_body(
    url: str, headers: Mapping[str, str], guarded: bool = False
) -> tuple[int, str]:
    async with _http_client(guarded) as client:
        response = await client.fetch(
            url,
            headers=dict(headers),
            request_timeout=15,
            raise_error=False,
            follow_redirects=False,
        )
    body = response.body.decode("utf-8", "replace") if response.body else ""
    return response.code, body


def _created(entry: Mapping[str, t.Any]) -> float:
    """Return when a listed model was created, as a timestamp, or 0 if the list does not say."""
    value = entry.get("created", entry.get("created_at"))
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return dt.datetime.fromisoformat(value).timestamp()
    return 0.0


def _model_names(name: str, data: t.Any) -> list[str]:
    """Return the chat model names in provider *name*'s list response *data*, newest first."""
    if name == "google-gla":
        return [
            m["name"].removeprefix("models/")
            for m in data.get("models") or []
            if "generateContent" in (m.get("supportedGenerationMethods") or ["generateContent"])
        ]
    if name == "ollama":
        entries = [{"id": m.get("name") or m.get("model")} for m in data.get("models") or []]
    else:
        entries = data.get("data") or []
    if name == "mistral":
        entries = [
            m for m in entries if (m.get("capabilities") or {}).get("completion_chat", True)
        ]
    if name in ("openai", "groq"):
        entries = [
            m for m in entries if not any(part in (m.get("id") or "") for part in _NOT_CHAT)
        ]
    entries = sorted(entries, key=lambda m: (-_created(m), m.get("id") or ""))
    return [m.get("id") for m in entries]


async def list_models(
    name: str,
    key: str | None = None,
    base_url: str | None = None,
    fetch: FetchBody | None = None,
) -> ModelList:
    """Ask provider *name* which chat models *key* can use, as pydantic-ai ids, newest first.

    Answers for the same provider, key and server are reused for
    :data:`MODEL_LIST_TTL` seconds. A provider that cannot be reached or
    refuses the key gives no ids and a message saying why.
    """
    provider = PROVIDERS[name]
    if not provider.local and not key and name != "openrouter":
        return ModelList((), "No key is set.")
    if provider.local:
        base_url = ollama_endpoint(base_url)
    if base_url is not None and (problem := _base_url_problem(name, base_url)):
        return ModelList((), problem)
    token = hashlib.sha256(f"{key or ''}|{base_url or ''}".encode()).hexdigest()[:16]
    cached = _MODEL_LISTS.get((name, token))
    if cached is not None and time.monotonic() - cached[0] < MODEL_LIST_TTL:
        return cached[1]
    url, headers = _request(provider, key, base_url, provider.models_url or provider.test_url)
    if fetch is None and _guarded(name, base_url):
        fetch = functools.partial(_fetch_body, guarded=True)
    try:
        status, body = await asyncio.wait_for((fetch or _fetch_body)(url, headers), 20)
    except EndpointBlocked as exc:
        return ModelList((), str(exc))
    except Exception as exc:
        return ModelList((), f"{provider.label} could not be reached ({type(exc).__name__}).")
    if not 200 <= status < 300:
        return ModelList((), f"{provider.label} did not list its models ({status}).")
    try:
        names = _model_names(name, json.loads(body))
    except (ValueError, AttributeError, KeyError, TypeError):
        return ModelList((), f"{provider.label} answered with a list FlowDash cannot read.")
    result = ModelList(tuple(dict.fromkeys(f"{name}:{n}" for n in names if n)))
    _MODEL_LISTS[(name, token)] = (time.monotonic(), result)
    return result


def key_status(ai: Mapping[str, t.Any] | None, name: str) -> tuple[SecretInfo, KeyCheck | None]:
    """Return where provider *name*'s key comes from and the last test of it."""
    key = provider_key(ai, name)
    problem = _ai_key_problem(key)
    return (SecretInfo(None, error=problem) if problem else describe_secret(key)), KEY_CHECKS.get(
        name
    )
