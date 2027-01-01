"""Data sources an admin connects from the admin view, through the host app's registry.

panel-flowdash ships no database drivers. A host app (Lumen, say) gives
``FlowDashApp.source_registry`` a `SourceRegistry`, and the admin view's
Sources section lists every source the app reads and connects more. Each
`SourceKind` of the registry declares its form as a JSON schema, with the
secret fields marked ``"writeOnly": true``, and two functions:
``test(request)``, which tries the connection and lists its tables, and
``connect(request)``, which adds the source for every session and keeps it
so it is connected again after a restart.

The registry keeps its sources itself. Secrets are never kept in plain
text: `store_values` encrypts each secret field with
`panel_flowdash.secret_store`, as the admin view stores a model provider's
key (or keeps a ``${VARIABLE}`` reference the host allows), and
`resolve_values` reads them back. `request_values` gives ``test`` the
values to try, with references read from the environment and the stored
secrets of a source being edited, without storing anything.

A ``${VARIABLE}`` reference typed into any field is refused before
``test`` or ``connect`` sees it unless the variable matches a pattern of
`SourceRegistry.allowed_env`, so an admin cannot send the server's other
secrets to a database of their choosing.

The JSON schema is an object schema; each property may have ``title``,
``description``, ``type`` (``string``, ``integer``, ``number`` or
``boolean``), ``default``, ``enum`` (or ``oneOf`` of ``{const, title}``),
``format: "textarea"`` for multi-line text, ``writeOnly: true`` for a
secret, and the extension ``x-when: {field: value}`` to ask for it only
while another field has that value. ``required`` lists the fields that
must be filled in.
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import re
import typing as t
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

__all__ = [
    "ConnectedSource",
    "FormField",
    "SourceCheck",
    "SourceError",
    "SourceKind",
    "SourceRegistry",
    "SourceRequest",
    "call",
    "can_refresh",
    "form_fields",
    "public_values",
    "reference_problems",
    "request_values",
    "resolve_values",
    "secret_fields",
    "store_values",
    "validate_values",
]

_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


class SourceError(ValueError):
    """Why a source cannot be tested, connected or stored, to show the admin; never holds a secret."""


@dataclass(frozen=True)
class SourceCheck:
    """The outcome of testing a connection: whether it worked, a message and the tables it found."""

    ok: bool
    message: str = ""
    tables: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConnectedSource:
    """A source the app reads, as the admin view lists it.

    ``status`` is ``"connected"``, ``"error"`` (``message`` says why) or
    ``"unknown"``. ``location`` is a short description without secrets, e.g.
    ``postgresql://ana@db.example.com/sales``. ``values`` fills the edit form
    again: its fields, without any secret value written out (a ``${VARIABLE}``
    reference may stay). ``added_at`` and ``checked_at`` are ISO 8601 times.
    ``defined_in`` says where a source not connected from the admin view
    comes from, completing "Defined in ...": ``"code"`` or ``"the project
    file"``, say. It locks the source: the admin view lists it but does not
    edit or disconnect it, and explains why on hover. ``editable=False``
    locks a source too, shown as "Managed by the app"; prefer ``defined_in``
    for a source set up in code or a file. ``can_check`` and
    ``can_refresh`` turn off the Check and Refresh buttons for this source
    when the registry cannot check or refresh it.
    """

    name: str
    kind: str
    status: str = "connected"
    message: str = ""
    tables: tuple[str, ...] = ()
    location: str = ""
    added_by: str | None = None
    added_at: str | None = None
    checked_at: str | None = None
    values: Mapping[str, t.Any] = field(default_factory=dict)
    editable: bool = True
    defined_in: str | None = None
    can_check: bool = True
    can_refresh: bool = True

    @property
    def locked(self) -> bool:
        """Whether the admin view must not edit or disconnect the source."""
        return not self.editable or self.defined_in is not None


@dataclass(frozen=True)
class SourceRequest:
    """What the admin asked for: a source of *kind* named *name* with the form's *values*.

    Secret values are as typed. When an existing source is edited
    (*replaces* names it), a secret field left empty is missing from
    *values*: keep the stored one. *person* is who asked; *signed_in*
    whether people sign in to the app, which `store_values` needs.
    """

    kind: str
    name: str
    values: Mapping[str, t.Any]
    person: str | None = None
    replaces: str | None = None
    signed_in: bool = False


@dataclass(frozen=True)
class SourceKind:
    """A kind of source an admin may connect, e.g. PostgreSQL.

    ``test(request)`` returns a `SourceCheck`; ``connect(request)`` adds the
    source and returns the `ConnectedSource`, or raises `SourceError`. Either
    may be async; a plain function runs in a worker thread, as both may wait
    on a database. ``missing`` says why the kind cannot be used here, e.g.
    ``"Needs the psycopg package."``; the dialog shows it greyed out with
    that reason.
    """

    name: str
    label: str
    schema: Mapping[str, t.Any]
    test: Callable[[SourceRequest], t.Any]
    connect: Callable[[SourceRequest], t.Any]
    description: str = ""
    missing: str | None = None
    icon: str = "storage"


class SourceRegistry:
    """The sources a host app can connect: subclass it and give it to ``FlowDashApp.source_registry``.

    `sources` is required: it lists every source the app reads, those
    connected from the admin view and, with `ConnectedSource.defined_in`
    set, those defined in code or a file, so the admin sees them all.
    `kinds` lists what an admin may connect; without any the admin view
    only lists the sources. `disconnect` should be implemented for the
    admin view to offer it. `used_by` names what uses a source (its
    dashboards, say) so disconnecting can warn; `check` tests a connected
    source again with its stored credentials. `refresh` reloads a source's
    data, for "Refresh now" and the ``refresh_every`` schedules of
    `panel_flowdash.freshness`; report when data was refreshed with
    `panel_flowdash.freshness.record_refresh`.

    The admin view reads `kinds` and `sources` in a worker thread when it
    opens and after each action, but they should still be cheap: report the
    status last found rather than querying each database, and leave that
    to `check`. ``allowed_env`` lists the patterns of environment variables
    a ``${VARIABLE}`` reference may name; any other reference is refused
    before `SourceKind.test` or `SourceKind.connect` is called.
    ``freshness_log`` is the `~panel_flowdash.freshness.FreshnessLog` the
    app's refresh times go to; None shares the process's default log, which
    suits one app per process. Give each app its own when one process
    serves several whose sources may share names.
    """

    allowed_env: Sequence[str] = ()
    freshness_log: t.Any = None

    def kinds(self) -> Sequence[SourceKind]:
        """Return the kinds of source an admin may connect; none by default."""
        return ()

    def sources(self) -> Sequence[ConnectedSource]:
        """Return the sources the app reads: those connected here and those defined in code or a file."""
        raise NotImplementedError

    def disconnect(self, name: str, person: str | None = None) -> t.Any:
        """Remove source *name* for everyone; raise `SourceError` when it cannot be."""
        raise SourceError("This app cannot disconnect sources.")

    def used_by(self, name: str) -> Sequence[str]:
        """Return what uses source *name*, e.g. the titles of its dashboards; empty when unknown."""
        return ()

    def check(self, name: str) -> t.Any:
        """Test source *name* again with its stored credentials and return a `SourceCheck`."""
        raise SourceError("This app cannot check a connected source again.")

    def refresh(self, name: str, person: str | None = None) -> t.Any:
        """Reload the data of source *name* now; raise `SourceError` when it cannot be.

        It may be async; a plain function runs in a worker thread. *person*
        is the admin who asked, or None for a scheduled refresh. Unless it
        calls `panel_flowdash.freshness.record_refresh` itself, the time it
        finishes is recorded as the source's refresh.
        """
        raise SourceError("This app cannot refresh sources.")

    def kind(self, name: str) -> SourceKind | None:
        """Return the kind called *name*, or None."""
        return next((k for k in self.kinds() if k.name == name), None)


def can_refresh(registry: SourceRegistry) -> bool:
    """Whether *registry* implements `SourceRegistry.refresh`."""
    return type(registry).refresh is not SourceRegistry.refresh


async def call(function: Callable[..., t.Any], *args: t.Any) -> t.Any:
    """Call *function*: await it when it is async, otherwise run it in a worker thread."""
    if inspect.iscoroutinefunction(function):
        return await function(*args)
    result = await asyncio.to_thread(function, *args)
    if inspect.isawaitable(result):
        result = await result
    return result


@dataclass(frozen=True)
class FormField:
    """One field of a source kind's form, read from its JSON schema."""

    name: str
    title: str
    type: str = "string"
    description: str = ""
    default: t.Any = None
    options: Mapping[str, t.Any] | None = None
    required: bool = False
    secret: bool = False
    multiline: bool = False
    when: Mapping[str, t.Any] | None = None

    def shown(self, values: Mapping[str, t.Any], fields: Sequence[FormField] = ()) -> bool:
        """Whether the field is asked for, given the form's *values*."""
        if not self.when:
            return True
        defaults = {f.name: f.default for f in fields}
        return all(
            values.get(name, defaults.get(name)) == value for name, value in self.when.items()
        )


def form_fields(schema: Mapping[str, t.Any]) -> list[FormField]:
    """Return the fields of a source kind's JSON *schema*, in its order."""
    required = set(schema.get("required") or ())
    fields = []
    for name, spec in (schema.get("properties") or {}).items():
        spec = spec or {}
        options = None
        if "enum" in spec:
            options = {str(v): v for v in spec["enum"]}
        elif "oneOf" in spec:
            options = {str(o.get("title", o.get("const"))): o.get("const") for o in spec["oneOf"]}
        default = spec.get("default")
        if default is None and options:
            default = next(iter(options.values()))
        fields.append(
            FormField(
                name=name,
                title=spec.get("title") or name.replace("_", " ").capitalize(),
                type=spec.get("type", "string"),
                description=spec.get("description", ""),
                default=default,
                options=options,
                required=name in required,
                secret=bool(spec.get("writeOnly")),
                multiline=spec.get("format") == "textarea",
                when=spec.get("x-when"),
            )
        )
    return fields


def secret_fields(schema: Mapping[str, t.Any]) -> list[str]:
    """Return the names of the secret fields of *schema*."""
    return [f.name for f in form_fields(schema) if f.secret]


def _empty(value: t.Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def validate_values(
    schema: Mapping[str, t.Any],
    values: Mapping[str, t.Any],
    *,
    keep_secrets: bool = False,
) -> tuple[dict[str, t.Any], list[str]]:
    """Return *values* typed by *schema*, with the fields not asked for dropped, and the problems.

    With *keep_secrets* (editing a connected source) an empty secret field
    keeps the stored one, so it is not a problem.
    """
    fields = form_fields(schema)
    clean: dict[str, t.Any] = {}
    problems: list[str] = []
    for f in fields:
        if not f.shown(values, fields):
            continue
        value = values.get(f.name)
        if _empty(value):
            if f.required and not (keep_secrets and f.secret):
                problems.append(f"{f.title} is required.")
            continue
        if f.type in ("integer", "number") and not isinstance(value, (int, float)):
            try:
                value = int(value) if f.type == "integer" else float(value)
            except (TypeError, ValueError):
                problems.append(f"{f.title} is not a number.")
                continue
        elif f.type == "boolean":
            value = bool(value)
        elif isinstance(value, str) and not f.multiline:
            value = value.strip()
        if f.options is not None and value not in f.options.values():
            problems.append(f"{f.title} is not one of {', '.join(f.options)}.")
            continue
        clean[f.name] = value
    return clean, problems


def _allowed(name: str, allowed_env: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in allowed_env)


def _reference(value: t.Any) -> str | None:
    match = _REFERENCE.match(value.strip()) if isinstance(value, str) else None
    return match.group(1) if match else None


def _refused(variable: str) -> SourceError:
    return SourceError(f"${{{variable}}} is not an environment variable sources may read.")


def reference_problems(
    schema: Mapping[str, t.Any], values: Mapping[str, t.Any], allowed_env: Sequence[str] = ()
) -> list[str]:
    """Return a problem for each ``${VARIABLE}`` reference in *values* that *allowed_env* does not allow."""
    titles = {f.name: f.title for f in form_fields(schema)}
    problems = []
    for name, value in values.items():
        variable = _reference(value)
        if variable and not _allowed(variable, allowed_env):
            problems.append(f"{titles.get(name, name)}: {_refused(variable)}")
    return problems


def _shown_secrets(schema: Mapping[str, t.Any], values: Mapping[str, t.Any]) -> set[str]:
    fields = form_fields(schema)
    return {f.name for f in fields if f.secret and f.shown(values, fields)}


def _kept_secrets(
    schema: Mapping[str, t.Any], values: Mapping[str, t.Any], previous: Mapping[str, t.Any] | None
) -> dict[str, t.Any]:
    """Return the stored secrets of *previous* that *values* leaves empty but still asks for.

    A stored secret is only ever sent to where it was stored for: when
    *values* changes the source's host, port, URL or account, each of them
    must be entered again, or `SourceError` says which.
    """
    kept = {
        name: previous[name]
        for name in _shown_secrets(schema, values)
        if previous and name in previous and _empty(values.get(name))
    }
    if not kept:
        return kept
    from panel_flowdash.secret_store import changed_destinations

    fields = form_fields(schema)
    defaults = {f.name: f.default for f in fields if not f.secret}
    secrets = {f.name for f in fields if f.secret}

    def settings(given: Mapping[str, t.Any]) -> dict[str, t.Any]:
        return {**defaults, **{k: v for k, v in given.items() if k not in secrets}}

    changed = changed_destinations(settings(previous), settings(values))
    if changed:
        titles = {f.name: f.title for f in fields}
        changed_names = ", ".join(titles.get(k, k) for k in changed)
        secret = ", ".join(titles.get(k, k) for k in sorted(kept))
        raise SourceError(f"{changed_names} changed: enter {secret} again.")
    return kept


def store_values(
    schema: Mapping[str, t.Any],
    values: Mapping[str, t.Any],
    *,
    signed_in: bool = False,
    allowed_env: Sequence[str] = (),
    previous: Mapping[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    """Return *values* as a registry may keep them: each secret encrypted, never in plain text.

    A secret written as a ``${VARIABLE}`` reference is kept as written when
    the variable matches a pattern of *allowed_env*, and refused otherwise,
    so an admin cannot send the server's other secrets to a database of
    their choosing. A secret missing from *values* is taken from *previous*,
    the stored values of the source being edited, while its field is still
    asked for; a secret the form no longer asks for (another way to sign in
    was chosen) is dropped. Raises `SourceError`.
    """
    from panel_flowdash.secret_store import SecretError, encrypt_secret

    secrets = set(secret_fields(schema))
    stored: dict[str, t.Any] = _kept_secrets(schema, values, previous)
    for name, value in values.items():
        if name not in secrets:
            stored[name] = value
            continue
        if _empty(value):
            continue
        variable = _reference(value)
        if variable:
            if not _allowed(variable, allowed_env):
                raise _refused(variable)
            stored[name] = str(value).strip()
            continue
        try:
            stored[name] = encrypt_secret(str(value), signed_in=signed_in)
        except SecretError as exc:
            raise SourceError(f"Could not store the credentials: {exc}") from None
    return stored


def resolve_values(
    schema: Mapping[str, t.Any],
    stored: Mapping[str, t.Any],
    *,
    allowed_env: Sequence[str] = (),
    environ: Mapping[str, str] | None = None,
) -> dict[str, t.Any]:
    """Return what `store_values` stored, with each secret decrypted or read from the environment.

    Raises `SourceError` saying why a secret cannot be read, never its value.
    """
    from panel_flowdash.secret_store import SecretError, resolve_secret

    secrets = set(secret_fields(schema))
    values: dict[str, t.Any] = {}
    for name, value in stored.items():
        if name not in secrets or value is None:
            values[name] = value
            continue
        variable = _reference(value)
        if variable and not _allowed(variable, allowed_env):
            raise _refused(variable)
        try:
            values[name] = resolve_secret(value, environ)
        except SecretError as exc:
            raise SourceError(f"The credentials cannot be read: {exc}") from None
    return values


def public_values(schema: Mapping[str, t.Any], stored: Mapping[str, t.Any]) -> dict[str, t.Any]:
    """Return *stored* without the secrets, to fill the edit form in again; references stay."""
    secrets = set(secret_fields(schema))
    return {
        name: value
        for name, value in stored.items()
        if name not in secrets or (isinstance(value, str) and _REFERENCE.match(value))
    }


def request_values(
    schema: Mapping[str, t.Any],
    values: Mapping[str, t.Any],
    *,
    previous: Mapping[str, t.Any] | None = None,
    allowed_env: Sequence[str] = (),
    environ: Mapping[str, str] | None = None,
) -> dict[str, t.Any]:
    """Return a request's *values* ready to try, without storing anything.

    Each secret written as a ``${VARIABLE}`` reference is read from the
    environment when *allowed_env* allows it, and a secret missing from
    *values* is read from *previous* (what `store_values` stored for the
    source being edited) while its field is still asked for. Raises
    `SourceError`, never with a secret's value.
    """
    from panel_flowdash.secret_store import SecretError, resolve_secret

    secrets = set(secret_fields(schema))
    resolved: dict[str, t.Any] = {}
    for name, value in values.items():
        variable = _reference(value) if name in secrets else None
        if variable is None:
            resolved[name] = value
            continue
        if not _allowed(variable, allowed_env):
            raise _refused(variable)
        try:
            resolved[name] = resolve_secret(value.strip(), environ)
        except SecretError as exc:
            raise SourceError(f"The credentials cannot be read: {exc}") from None
    kept = _kept_secrets(schema, values, previous)
    resolved.update(resolve_values(schema, kept, allowed_env=allowed_env, environ=environ))
    return resolved
