"""``workspaces.yaml``: the workspaces one FlowDash process serves, and what they share.

The file has three sections::

    server:
      title: Lumen demos
      state: /state            # server.db and one state directory per workspace
      idle_minutes: 30
      threads: 8
      ai:
        providers: {openrouter: {api_key: '${OPENROUTER_API_KEY}'}}
        monthly_cap: 500
    components:
      libraries: [lumen.flowdash, anndata=lumen_anndata.flowdash.app:COMPONENT_LIBRARY]
      directories:
        energy: /app/energy_transition
    workspaces:
      energy:
        title: Energy Transition
        directory: /app/energy_transition
        env: [ENERGY_FILES]

It is read with the project file's parser (`parse_project_data`), so every
problem names the file, the line and the key, and a value is never repeated
in a message: it may hold a secret. Relative paths resolve against the
file's directory; ``${NAME}`` in a path reads the environment, while the
``ai`` settings keep their references to be expanded where they are used.
Parsing imports nothing and opens nothing; see `panel_flowdash.workspaces`
for building what the file describes.
"""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from panel_flowdash.namespaces import (
    CORE,
    NAMESPACE_ATTRIBUTE,
    RESERVED,
    NamespaceError,
    check_namespace,
    directory_namespace,
    slug,
    split_library,
)
from panel_flowdash.project import (
    _ENV_REFERENCE,
    Problem,
    Project,
    ProjectError,
    parse_project_data,
)

#: The kinds of workspace FlowDash knows by name. ``flowdash`` is built here;
#: another kind is built by the runtime registered for it (`register_kind`).
FLOWDASH_KIND = "flowdash"
LUMEN_KIND = "lumen"
KNOWN_KINDS = (FLOWDASH_KIND, LUMEN_KIND)

#: The name of the server database in the state directory.
SERVER_DB = "server.db"

_KEY = re.compile(r"[a-z][a-z0-9_-]{0,62}\Z")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_HOOK = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_][\w.]*\Z")

_SECTIONS = ("server", "components", "workspaces")
_SERVER_KEYS = ("title", "state", "idle_minutes", "threads", "ai")
_AI_KEYS = ("providers", "monthly_cap")
_COMPONENT_KEYS = ("libraries", "directories")
_WORKSPACE_KEYS = (
    "title",
    "description",
    "kind",
    "directory",
    "app",
    "namespaces",
    "ai_budget",
    "idle_minutes",
    "threads",
    "env",
    "keep_awake",
)


def is_workspace_key(key: Any) -> bool:
    """Whether *key* may name a workspace: a lowercase slug, which is also its URL and state directory."""
    return isinstance(key, str) and _KEY.match(key) is not None


@dataclass(frozen=True)
class ServerSettings:
    """The ``server`` section. ``idle_minutes``, ``threads`` and ``ai`` are read, not yet acted on."""

    state: Path
    title: str = "FlowDash"
    idle_minutes: int | None = None
    threads: int | None = None
    ai: Mapping[str, Any] = field(default_factory=dict)

    @property
    def database(self) -> Path:
        """Return the server database: people, memberships, access and the workspace list."""
        return self.state / SERVER_DB


@dataclass(frozen=True)
class ComponentDirectory:
    """A project directory whose components the server offers under *namespace*."""

    namespace: str
    path: Path


@dataclass(frozen=True)
class WorkspaceEntry:
    """One workspace of ``workspaces.yaml``.

    ``namespaces`` is the order its plain component ids resolve in, without
    ``core``, which always comes last. ``ai_budget``, ``idle_minutes``,
    ``threads``, ``keep_awake`` and ``app`` are read, not yet acted on.
    """

    key: str
    directory: Path
    title: str
    namespaces: tuple[str, ...]
    kind: str = FLOWDASH_KIND
    description: str = ""
    app: str | None = None
    env: tuple[str, ...] = ()
    ai_budget: float | None = None
    idle_minutes: int | None = None
    threads: int | None = None
    keep_awake: bool = False
    #: The namespace of the workspace's own directory, if it offers components.
    namespace: str | None = None

    def settings(self) -> dict[str, Any]:
        """Return the settings the server database keeps with the workspace."""
        values = {
            "ai_budget": self.ai_budget,
            "idle_minutes": self.idle_minutes,
            "keep_awake": self.keep_awake,
        }
        return {name: value for name, value in values.items() if value is not None}


@dataclass(frozen=True)
class WorkspacesConfig:
    """A parsed and checked ``workspaces.yaml``.

    ``libraries`` are the ``components.libraries`` entries as written;
    ``directories`` every project directory offering components, those
    under ``components.directories`` and the directories of ``flowdash``
    workspaces. ``warnings`` are problems that don't stop the server.
    """

    path: Path
    server: ServerSettings
    libraries: tuple[str, ...]
    directories: tuple[ComponentDirectory, ...]
    workspaces: dict[str, WorkspaceEntry]
    warnings: list[Problem] = field(default_factory=list)

    def state_dir(self, key: str) -> Path:
        """Return the state directory of the workspace *key*, always inside the server's."""
        return workspace_state_dir(self.server.state, key)


def workspace_state_dir(state: Path, key: str) -> Path:
    """Return ``<state>/<key>``, refusing a key that is not a slug or a link.

    A link could lead outside *state* or into another workspace's state
    directory. The messages name no path: *state* may come from an
    environment variable.
    """
    if not is_workspace_key(key):
        raise ValueError(f"{key!r} is not a workspace key.")
    root = Path(state).resolve()
    if root.exists() and not root.is_dir():
        raise ValueError("The server's state directory is a file: it must be a directory.")
    path = root / key
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(
            f"The state directory of the workspace {key!r} is a link: it must be a directory "
            "of its own."
        )
    if path.exists() and not path.is_dir():
        raise ValueError(
            f"The state directory of the workspace {key!r} is a file: it must be a directory."
        )
    return path


class _Checker:
    """Collects the problems of one file, each at the line of the value it concerns."""

    def __init__(self, path: Path, data: dict, positions: dict):
        self.file = Project(str(path), data, positions)
        self.base = path.parent
        self.problems: list[Problem] = []
        self.warnings: list[Problem] = []

    def problem(self, keys: Sequence, message: str, key: bool = False) -> None:
        self.problems.append(self.file.problem(keys, f"{_name(keys)}: {message}", key=key))

    def warn(self, keys: Sequence, message: str, key: bool = False) -> None:
        self.warnings.append(self.file.problem(keys, f"{_name(keys)}: {message}", key=key))

    def mapping(self, value: Any, keys: Sequence, known: Sequence[str] | None = None) -> dict:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            self.problem(keys, "must be a mapping.")
            return {}
        if known is not None:
            for name in value:
                if name not in known:
                    self.problem(
                        (*keys, name),
                        f"unknown setting; known: {', '.join(known)}.",
                        key=True,
                    )
        return dict(value)

    def text(self, value: Any, keys: Sequence, default: str | None = None) -> str | None:
        if value is None:
            return default
        if not isinstance(value, str) or not value.strip():
            self.problem(keys, "must be text.")
            return default
        return value.strip()

    def number(
        self, value: Any, keys: Sequence, *, whole: bool = False, positive: bool = False
    ) -> Any:
        if value is None:
            return None
        kinds = (int,) if whole else (int, float)
        if (
            isinstance(value, bool)
            or not isinstance(value, kinds)
            or not math.isfinite(value)
            or value < (1 if positive else 0)
        ):
            what = "whole number" if whole else "number"
            self.problem(keys, f"must be a {'positive' if positive else 'non-negative'} {what}.")
            return None
        return value

    def flag(self, value: Any, keys: Sequence) -> bool:
        if value is None:
            return False
        if not isinstance(value, bool):
            self.problem(keys, "must be true or false.")
            return False
        return value

    def names(self, value: Any, keys: Sequence) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.problem(keys, "must be a list.")
            return []
        names = []
        for i, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                self.problem((*keys, i), "must be text.")
            elif item.strip() in names:
                self.problem((*keys, i), "is listed twice.")
            else:
                names.append(item.strip())
        return names

    def path(self, value: Any, keys: Sequence) -> Path | None:
        if value is None:
            self.problem(keys, "needs a path.")
            return None
        text = self.text(value, keys)
        if text is None:
            return None
        missing = [
            m.group(1)
            for m in _ENV_REFERENCE.finditer(text)
            if m.group(1) not in os.environ and m.group(2) is None
        ]
        if missing:
            self.problem(keys, f"the environment variable {missing[0]} is not set.")
            return None

        def expand(match: re.Match) -> str:
            return os.environ.get(match.group(1), match.group(2) or "")

        expanded = _ENV_REFERENCE.sub(expand, text).strip()
        if not expanded:
            self.problem(keys, "is empty once its environment variables are read.")
            return None
        path = Path(expanded).expanduser()
        return (path if path.is_absolute() else self.base / path).resolve()

    def references(self, value: Any, keys: Sequence) -> None:
        """Warn about ``${NAME}`` references to variables that are not set, naming the variable only."""
        if isinstance(value, str):
            for match in _ENV_REFERENCE.finditer(value):
                if match.group(1) not in os.environ and match.group(2) is None:
                    self.warn(keys, f"the environment variable {match.group(1)} is not set.")
        elif isinstance(value, Mapping):
            for name, item in value.items():
                self.references(item, (*keys, name))
        elif isinstance(value, list):
            for i, item in enumerate(value):
                self.references(item, (*keys, i))


def _name(keys: Sequence) -> str:
    return ".".join(str(k) for k in keys) or "file"


def parse_workspaces(text: str, path: str | os.PathLike) -> WorkspacesConfig:
    """Parse and check the ``workspaces.yaml`` in *text*, found at *path*.

    Raises `ProjectError` with every problem found. Directories must exist;
    nothing is imported, created or opened.
    """
    path = Path(path).resolve()
    data, positions = parse_project_data(text, str(path))
    check = _Checker(path, data, positions)
    for name in data:
        if name not in _SECTIONS:
            check.problem((name,), f"unknown section; known: {', '.join(_SECTIONS)}.", key=True)

    server = _server(check, data.get("server"))
    libraries, directories = _components(check, data.get("components"))
    library_namespaces = _library_namespaces(check, libraries)
    workspaces = _workspaces(check, data, directories, library_namespaces, server.state)
    taken = set(library_namespaces.values())
    for directory in directories.values():
        if directory.namespace in taken:
            check.problem(
                ("components",),
                f"the directory {directory.path} and a component library both use the "
                f"namespace {directory.namespace!r}: give the library another with 'name=module'.",
            )
    if check.problems:
        raise ProjectError(check.problems)
    return WorkspacesConfig(
        path=path,
        server=server,
        libraries=tuple(libraries),
        directories=tuple(directories.values()),
        workspaces=workspaces,
        warnings=check.warnings,
    )


def load_workspaces(path: str | os.PathLike) -> WorkspacesConfig:
    """Read and check the ``workspaces.yaml`` at *path*, see `parse_workspaces`."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectError(
            [Problem(f"Cannot read the file: {exc.strerror or exc}", str(path))]
        ) from None
    except UnicodeDecodeError as exc:
        raise ProjectError(
            [Problem(f"The file is not UTF-8 text: {exc.reason}", str(path))]
        ) from None
    return parse_workspaces(text, path)


def _server(check: _Checker, value: Any) -> ServerSettings:
    keys = ("server",)
    section = check.mapping(value, keys, _SERVER_KEYS)
    raw = section.get("state")
    state = check.path(raw, (*keys, "state")) if raw is not None else None
    if state is None:
        state = check.base / "state"
    if state.exists() and not state.is_dir():
        # No path: it may come from an environment variable.
        check.problem((*keys, "state"), "is not a directory.")
    ai = check.mapping(section.get("ai"), (*keys, "ai"), _AI_KEYS)
    providers = check.mapping(ai.get("providers"), (*keys, "ai", "providers"))
    for name, settings in providers.items():
        if not isinstance(settings, Mapping):
            check.problem((*keys, "ai", "providers", name), "must be a mapping.")
    check.number(ai.get("monthly_cap"), (*keys, "ai", "monthly_cap"))
    check.references(ai, (*keys, "ai"))
    return ServerSettings(
        state=state,
        title=check.text(section.get("title"), (*keys, "title"), "FlowDash"),
        idle_minutes=check.number(
            section.get("idle_minutes"), (*keys, "idle_minutes"), whole=True, positive=True
        ),
        threads=check.number(
            section.get("threads"), (*keys, "threads"), whole=True, positive=True
        ),
        ai=ai,
    )


def _components(check: _Checker, value: Any) -> tuple[list[str], dict[Path, ComponentDirectory]]:
    keys = ("components",)
    section = check.mapping(value, keys, _COMPONENT_KEYS)
    libraries = check.names(section.get("libraries"), (*keys, "libraries"))
    directories: dict[Path, ComponentDirectory] = {}
    listed = check.mapping(section.get("directories"), (*keys, "directories"))
    for namespace, raw in listed.items():
        where = (*keys, "directories", namespace)
        try:
            check_namespace(namespace, "the namespace")
        except NamespaceError as exc:
            check.problem(where, str(exc).removeprefix("the namespace: "), key=True)
            continue
        directory = check.path(raw, where)
        if directory is None:
            continue
        if _directory(check, directory, where, namespace, directories) is not None:
            directories[directory] = ComponentDirectory(namespace, directory)
    return libraries, directories


def _directory(
    check: _Checker,
    directory: Path,
    where: Sequence,
    namespace: str | None,
    directories: Mapping[Path, ComponentDirectory],
) -> str | None:
    """Return the namespace of the component *directory*, reporting a problem as None."""
    if not directory.is_dir():
        check.problem(where, "is not a directory.")
        return None
    try:
        declared = directory_namespace(directory)
    except NamespaceError as exc:
        check.problem(where, str(exc))
        return None
    init_declares = (directory / "__init__.py").is_file() and _declares(directory)
    if namespace is not None and init_declares and declared != namespace:
        check.problem(
            where,
            f"its __init__.py declares the namespace {declared!r}: list it under that name.",
            key=True,
        )
        return None
    name = namespace or declared
    for other in directories.values():
        if other.path == directory and other.namespace != name:
            check.problem(where, f"is already offered as the namespace {other.namespace!r}.")
            return None
        if other.namespace == name and other.path != directory:
            check.problem(where, f"another directory already has the namespace {name!r}.")
            return None
    return name


def _assigned(path: Path, name: str) -> ast.expr | None:
    """Return the value the module at *path* assigns to *name* at its top level, read without running it."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return value
    return None


def _declares(directory: Path) -> bool:
    """Whether the directory's ``__init__.py`` assigns ``namespace``, as `directory_namespace` reads it."""
    return _assigned(directory / "__init__.py", "namespace") is not None


def _library_namespaces(check: _Checker, libraries: list[str]) -> dict[str, str]:
    """Return the namespace of each library, as `library_namespace` names it, without importing it.

    An explicit ``name=module`` is taken as written; otherwise the
    ``__flowdash_namespace__`` the module's source assigns, else its
    top-level package as a slug.
    """
    namespaces = {}
    for i, name in enumerate(libraries):
        where = ("components", "libraries", i)
        explicit, spec = split_library(name)
        module = spec.partition(":")[0]
        if not module or not re.fullmatch(r"[A-Za-z_][\w.]*(:[A-Za-z_][\w.]*)?", spec):
            check.problem(where, "must be a module name, 'module:attribute' or 'name=module'.")
            continue
        namespace = explicit
        if namespace is None:
            namespace = _declared_library_namespace(module) or slug(module.split(".")[0])
        try:
            namespaces[name] = check_namespace(namespace, "the namespace")
        except NamespaceError as exc:
            hint = "" if explicit is not None else " Give the library another with 'name=module'."
            check.problem(where, str(exc).removeprefix("the namespace: ") + hint)
    return namespaces


def _module_source(module: str) -> Path | None:
    """Return the source file of *module*, found without importing it or its parent packages."""
    # A top-level package is found by every finder, editable installs' too, without running it;
    # its submodules are found on its path alone, since `find_spec` would import their parents.
    top, *parts = module.split(".")
    try:
        spec = importlib.util.find_spec(top)
    except (ImportError, ValueError):
        return None
    search = spec.submodule_search_locations if spec is not None else None
    for part in parts:
        if spec is None or search is None:
            return None
        try:
            spec = importlib.machinery.PathFinder.find_spec(part, list(search))
        except (ImportError, ValueError):
            return None
        if spec is None:
            return None
        search = spec.submodule_search_locations
    if spec is None or not spec.origin or not spec.origin.endswith(".py"):
        return None
    return Path(spec.origin)


def _declared_library_namespace(module: str) -> str | None:
    """Return the ``__flowdash_namespace__`` a library's source assigns, read without importing it."""
    source = _module_source(module)
    value = _assigned(source, NAMESPACE_ATTRIBUTE) if source is not None else None
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    return None


def _workspaces(
    check: _Checker,
    data: Mapping[str, Any],
    directories: dict[Path, ComponentDirectory],
    library_namespaces: Mapping[str, str],
    state: Path,
) -> dict[str, WorkspaceEntry]:
    if "workspaces" not in data:
        check.problem((), "has no `workspaces` section.")
        return {}
    listed = check.mapping(data["workspaces"], ("workspaces",))
    if not listed and (data["workspaces"] is None or isinstance(data["workspaces"], Mapping)):
        check.problem(("workspaces",), "lists no workspace.")
    drafts = []
    state_dirs: dict[Path, str] = {}
    # A state root that is not a directory is reported once, at `server.state`.
    root_usable = not (state.exists() and not state.is_dir())
    for key, value in listed.items():
        where = ("workspaces", key)
        if not is_workspace_key(key):
            check.problem(
                where,
                "a workspace key is a lowercase name of letters, digits, '-' and '_' starting "
                "with a letter, at most 63 characters: it names the workspace's URL and its "
                "state directory.",
                key=True,
            )
            continue
        if root_usable:
            try:
                state_dir = workspace_state_dir(state, key).resolve()
            except ValueError as exc:
                check.problem(where, str(exc), key=True)
                continue
            if state_dir in state_dirs:
                check.problem(
                    where,
                    f"its state directory is also that of {state_dirs[state_dir]!r}.",
                    key=True,
                )
                continue
            state_dirs[state_dir] = key
        entry = check.mapping(value, where, _WORKSPACE_KEYS)
        if value is not None and not isinstance(value, Mapping):
            continue
        if value is None:
            check.problem(where, "needs a `directory`.", key=True)
            continue
        kind = check.text(entry.get("kind"), (*where, "kind"), FLOWDASH_KIND)
        if kind not in KNOWN_KINDS and kind not in _registered_kinds():
            check.problem((*where, "kind"), f"unknown kind; known: {', '.join(KNOWN_KINDS)}.")
        if "directory" not in entry:
            check.problem(where, "needs a `directory`.", key=True)
            continue
        directory = check.path(entry["directory"], (*where, "directory"))
        if directory is None:
            continue
        if not directory.is_dir():
            check.problem((*where, "directory"), "is not a directory.")
            continue
        namespace = None
        if kind == FLOWDASH_KIND:
            # A FlowDash workspace's directory offers its components, as `flowdash serve` does.
            known = directories.get(directory)
            if known is not None:
                namespace = known.namespace
            else:
                # Named as under `flowdash serve`, so both write the same qualified ids.
                name = _directory(check, directory, (*where, "directory"), None, directories)
                if name is None:
                    continue
                namespace = name
                directories[directory] = ComponentDirectory(name, directory)
        app = check.text(entry.get("app"), (*where, "app"))
        if app is not None:
            if not _HOOK.match(app):
                check.problem((*where, "app"), "must be 'module:attribute'.")
            elif kind == FLOWDASH_KIND:
                check.problem(
                    (*where, "app"),
                    "only a workspace of another kind, e.g. `kind: lumen`, has an app hook.",
                    key=True,
                )
        env = check.names(entry.get("env"), (*where, "env"))
        for i, name in enumerate(env):
            if not _ENV_NAME.match(name):
                check.problem((*where, "env", i), "is not an environment variable name.")
        drafts.append((key, where, entry, kind, directory, namespace, app, env))

    offered = {d.namespace for d in directories.values()} | set(library_namespaces.values())
    workspaces = {}
    for key, where, entry, kind, directory, namespace, app, env in drafts:
        if "namespaces" in entry:
            order = check.names(entry["namespaces"], (*where, "namespaces"))
            for i, name in enumerate(order):
                if name == CORE:
                    check.problem(
                        (*where, "namespaces", i), "`core` is always offered, last: leave it out."
                    )
                elif name in RESERVED or name not in offered:
                    check.problem(
                        (*where, "namespaces", i),
                        "is not a namespace of `components` or of a workspace directory.",
                    )
        else:
            order = [namespace] if namespace else []
            order += [ns for ns in library_namespaces.values() if ns not in order]
        workspaces[key] = WorkspaceEntry(
            key=key,
            directory=directory,
            title=check.text(entry.get("title"), (*where, "title"), key),
            namespaces=tuple(order),
            kind=kind,
            description=check.text(entry.get("description"), (*where, "description"), ""),
            app=app,
            env=tuple(env),
            ai_budget=check.number(entry.get("ai_budget"), (*where, "ai_budget")),
            idle_minutes=check.number(
                entry.get("idle_minutes"), (*where, "idle_minutes"), whole=True, positive=True
            ),
            threads=check.number(
                entry.get("threads"), (*where, "threads"), whole=True, positive=True
            ),
            keep_awake=check.flag(entry.get("keep_awake"), (*where, "keep_awake")),
            namespace=namespace,
        )
    return workspaces


def _registered_kinds() -> set[str]:
    from panel_flowdash.workspaces import registered_kinds

    return set(registered_kinds(load=False))


__all__ = [
    "FLOWDASH_KIND",
    "KNOWN_KINDS",
    "LUMEN_KIND",
    "SERVER_DB",
    "ComponentDirectory",
    "ServerSettings",
    "WorkspaceEntry",
    "WorkspacesConfig",
    "is_workspace_key",
    "load_workspaces",
    "parse_workspaces",
    "workspace_state_dir",
]
