"""Read and write the project file, ``flowdash.yaml``.

The project file is one YAML 1.2 file of named sections that configure a
FlowDash app, e.g. the admin settings or an extension's ``metrics:``. Every
key and value keeps the line and column it is written at, so a problem is
reported where it is.

``flowdash serve`` reads ``flowdash.yaml`` (``PROJECT_FILE``), given with
``--project`` or found in the served directory (``find_project``). Each
top-level section is read by the loader registered for it
(``register_section``); a section no one registered is ignored with a
warning, so a file written for a newer app or for an extension that is not
installed still loads.

A ``ProjectSection`` is the unit an extension registers, programmatically
or through the ``panel_flowdash.project_sections`` entry point group: the
section's loader, its ``dump`` for writing it back and, optionally, the
factory of its admin settings tab.
"""

from __future__ import annotations

import collections
import contextlib
import contextvars
import copy
import hashlib
import importlib.metadata
import io
import logging
import os
import re
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from panel_flowdash._threads import import_without_extensions

import_without_extensions("ruamel.yaml", ("_ruamel_yaml", "_ruamel_yaml_clibz"))

from ruamel.yaml import YAML
from ruamel.yaml.constructor import ConstructorError
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from panel_flowdash.value_text import error_text

__all__ = [
    "ENTRY_POINT_GROUP",
    "FILE_LOCK",
    "HOST_STORAGE_SECTIONS",
    "KEY",
    "PROJECT_FILE",
    "HostStorage",
    "Problem",
    "Project",
    "ProjectEnviron",
    "ProjectError",
    "ProjectSection",
    "Section",
    "SectionError",
    "bind_environ",
    "current_raw_section",
    "current_section",
    "environ_for",
    "expand_env",
    "find_project",
    "host_directory",
    "host_storage",
    "load_entry_points",
    "load_project",
    "parse_project",
    "parse_project_data",
    "refuse_host_storage",
    "register_section",
    "resolve_project",
    "restrict_env",
    "sections",
    "unregister_section",
    "use_environ",
]

PROJECT_FILE = "flowdash.yaml"

ENTRY_POINT_GROUP = "panel_flowdash.project_sections"

logger = logging.getLogger(__name__)

# The last element of a path that names where a key is written rather than its value.
KEY = object()

_NOT_A_MAPPING = "A project file is a mapping of sections, e.g. `metrics:`."


def resolve_project(
    project: Project | None, project_dir: str | os.PathLike | None = None
) -> tuple[Project | None, Path | None]:
    """Bind a relative project file to its directory for both rereads and storage paths."""
    if project is None or not project.path:
        return project, Path(project_dir).resolve() if project_dir is not None else None
    path = Path(project.path)
    if path.is_absolute():
        return project, path.parent.resolve()
    # Keep the filename, as in _file_key: a broken symlink must not look like a missing file.
    directory = (Path(project_dir or ".") / path.parent).resolve()
    return replace(project, path=str(directory / path.name)), directory


@dataclass(frozen=True)
class Problem:
    """A problem in a project file.

    ``path``, ``line`` and ``column`` say where it is written; ``section``
    and ``keys`` say which value it concerns, e.g. ``"metrics"`` and
    ``("capacity", "table")``, so a settings form can show it at its field.
    """

    message: str
    path: str | None = None
    line: int | None = None
    column: int | None = None
    section: str | None = None
    keys: tuple[str | int, ...] = ()

    def __str__(self) -> str:  # noqa: D105
        where = ":".join(
            str(part) for part in (self.path, self.line, self.column) if part is not None
        )
        return f"{where}: {self.message}" if where else self.message


class ProjectError(ValueError):
    """The problems of a project file, each with the file, line and column it concerns."""

    def __init__(self, problems: Sequence[Problem]):
        self.problems = list(problems)
        super().__init__("\n".join(map(str, self.problems)))


class SectionError(ValueError):
    """A section loader's problem at ``path`` inside its section.

    ``path`` is e.g. ``("capacity", "table")``. With ``key=True`` the problem
    is reported where the last key of ``path`` is written instead of its value.
    """

    def __init__(self, message: str, path: Sequence[str | int] = (), key: bool = False):
        super().__init__(message)
        self.message = message
        self.path = tuple(path)
        self.key = key


Loader = Callable[["Section"], Any]
Dumper = Callable[[Any], Any]
# Builds the admin settings tab of a section: ``settings_view(project, editable)``.
SettingsView = Callable[["Project", bool], Any]
# Builds the section's step of the setup wizard: ``wizard_view(project)``.
WizardView = Callable[["Project"], Any]


@dataclass(frozen=True)
class ProjectSection:
    """A top-level section of the project file, as an extension registers it.

    ``loader`` turns the section's raw YAML data (``Section.value``) into
    the typed value ``Project.get(name)`` gives, reporting problems by
    raising ``SectionError`` (one problem at a path in the section) or
    ``ProjectError`` (several, made with ``Section.problem``) and warnings
    with ``Section.warn``; a ``ValueError`` or ``TypeError`` is reported at
    the section's key. ``dump`` turns a typed value back into plain YAML
    data for ``Project.set``; without it the value is written as it is.
    ``settings_view(project, editable)``, if given, builds the section's page
    in the admin view, listed under the heading ``group``, e.g. ``"Data"``.
    ``wizard_view(project)``, if given, builds the section's step of the setup
    wizard (a ``panel_flowdash.admin.wizard.WizardStep`` or a ``SettingsForm``);
    a ``"Data"`` section's step takes the place of the wizard's Data step,
    any other comes after People. The wizard writes nothing until its Review.
    ``schema``, if given, describes the section's YAML data as JSON Schema,
    each property with a ``description`` and, where it has one, its
    ``default``; the generated Project File Schema reference is made from it.
    The loader still does the checking.
    ``applies(app)``, if given, says whether the section's admin page and
    setup step are offered in the ``FlowDashApp`` *app*: sections are
    registered for the whole process, which may serve several apps. Its
    loader still reads the section from every project file.
    """

    name: str
    loader: Loader
    title: str = ""
    icon: str | None = None
    description: str = ""
    dump: Dumper | None = None
    settings_view: SettingsView | None = None
    group: str = "Extensions"
    wizard_view: WizardView | None = None
    schema: Mapping[str, Any] | None = None
    applies: Callable[[Any], bool] | None = None

    def applies_to(self, app: Any) -> bool:
        """Whether the section's admin page and setup step are offered in *app*.

        A section with ``applies`` is offered only in an app it returns a
        true value for, never without an app, and not when it raises.
        """
        if self.applies is None:
            return True
        if app is None:
            return False
        try:
            return bool(self.applies(app))
        except Exception:
            logger.exception("Could not tell whether section %r applies to the app", self.name)
            return False

    @property
    def label(self) -> str:
        """Return the title, or one made from the name."""
        return self.title or self.name.replace("_", " ").capitalize()


_SECTIONS: dict[str, ProjectSection] = {}
_REGISTRY_LOCK = threading.RLock()
_entry_points_loaded = False
_entry_points_loading = False

# Serializes reads and the read-modify-write of project files within the
# process: on Windows a file another handle has open cannot be replaced.
# Reentrant, since a section loader run inside Project.set may load a project file.
# Hold it around a read-modify-write of your own, or use `Project.update`.
FILE_LOCK = threading.RLock()
_FILE_LOCK = FILE_LOCK

# How long a Windows sharing violation is retried, e.g. while another process
# or a virus scanner has the file open.
_SHARING_RETRY_SECONDS = 2.0


def register_section(
    section: ProjectSection | str, loader: Loader | None = None, **fields: Any
) -> ProjectSection:
    """Register a section of the project file and return it.

    The section is a ``ProjectSection``, or its name with its loader and
    other ``ProjectSection`` fields. Registering a name again replaces it,
    so a module that is reloaded can register again.
    """
    if isinstance(section, str):
        if loader is None:
            raise TypeError(f"register_section({section!r}) needs a loader.")
        section = ProjectSection(section, loader, **fields)
    elif loader is not None or fields:
        raise TypeError("Pass either a ProjectSection or a name with its loader and fields.")
    with _REGISTRY_LOCK:
        previous = _SECTIONS.get(section.name)
        if previous is not None and _qualname(previous.loader) != _qualname(section.loader):
            logger.warning(
                "The project file section %r is registered again; %s replaces %s.",
                section.name,
                _qualname(section.loader),
                _qualname(previous.loader),
            )
        _SECTIONS[section.name] = section
    return section


def unregister_section(name: str) -> None:
    """Remove the section ``name`` from the registry, if it is registered."""
    with _REGISTRY_LOCK:
        _SECTIONS.pop(name, None)


def sections() -> dict[str, ProjectSection]:
    """Return the registered sections by name, including those of installed extensions."""
    load_entry_points()
    with _REGISTRY_LOCK:
        return dict(_SECTIONS)


def load_entry_points(force: bool = False) -> None:
    """Register the sections installed packages declare as entry points, once.

    The group is ``panel_flowdash.project_sections``. Each entry point names
    a ``ProjectSection``, a sequence of them, or a callable returning either.
    One that fails to load is skipped with a warning. Concurrent callers
    wait until every entry point is registered.
    """
    global _entry_points_loaded, _entry_points_loading
    with _REGISTRY_LOCK:
        # An entry point that looks up the sections while it loads sees those registered so far.
        if _entry_points_loading or (_entry_points_loaded and not force):
            return
        _entry_points_loading = True
        try:
            for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
                _register_entry_point(entry_point)
            _entry_points_loaded = True
        finally:
            _entry_points_loading = False


def _register_entry_point(entry_point: importlib.metadata.EntryPoint) -> None:
    try:
        found = entry_point.load()
        if callable(found) and not isinstance(found, ProjectSection):
            found = found()
        for section in [found] if isinstance(found, ProjectSection) else list(found):
            if not isinstance(section, ProjectSection):
                raise TypeError(f"expected a ProjectSection, got {type(section).__name__}")
            register_section(section)
    except Exception as exc:
        logger.warning(
            "Skipping the project file sections of entry point %r (%s): %s",
            entry_point.name,
            entry_point.value,
            exc,
        )


def _qualname(loader: Loader) -> str:
    module = getattr(loader, "__module__", "?")
    return f"{module}.{getattr(loader, '__qualname__', repr(loader))}"


_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ProjectEnviron(Mapping[str, str]):
    """The environment as a project file in workspace mode sees it: only the variables *allowed* names.

    `expand_env` refuses a ``${NAME}`` reference to any other variable with
    an error that names the variable and never reads its value; plain
    lookups (``get``, ``in``) find nothing, so an operator setting such as
    ``FLOWDASH_DATABASE_URL`` is not read either.
    """

    def __init__(self, allowed: Iterable[str], environ: Mapping[str, str] | None = None):
        self.allowed = frozenset(allowed)
        self._environ = os.environ if environ is None else environ

    def __getitem__(self, name: str) -> str:  # noqa: D105
        if name not in self.allowed:
            raise KeyError(name)
        return self._environ[name]

    def __iter__(self):  # noqa: D105
        return (name for name in self.allowed if name in self._environ)

    def __len__(self) -> int:  # noqa: D105
        return sum(1 for _ in self)

    def refuses(self, name: str) -> bool:
        """Whether a reference to *name* is refused."""
        return name not in self.allowed


_ENV_LOCK = threading.Lock()
_RESTRICTED: dict[Path, ProjectEnviron] = {}
_CURRENT_ENVIRON: contextvars.ContextVar[Mapping[str, str] | None] = contextvars.ContextVar(
    "flowdash_environ", default=None
)
_DOCUMENT_ENVIRON = "_flowdash_environ"


def restrict_env(
    directory: str | os.PathLike, allowed: Iterable[str] | ProjectEnviron | None
) -> ProjectEnviron | None:
    """Let the project file in *directory* read only the environment variables *allowed* names.

    This is workspace mode: several apps share the process's environment,
    so a project file must not read another's secrets or the server's.
    None lifts the restriction; a `ProjectEnviron` is used as it is, so
    several directories of one app share it. Returns the restricted
    environment.
    """
    key = Path(directory).resolve()
    with _ENV_LOCK:
        if allowed is None:
            _RESTRICTED.pop(key, None)
            return None
        environ = allowed if isinstance(allowed, ProjectEnviron) else ProjectEnviron(allowed)
        _RESTRICTED[key] = environ
        return environ


#: The project file sections choosing where the assets, ledger and audit log live.
HOST_STORAGE_SECTIONS = ("database", "stores", "store_routing")


class HostStorage:
    """The asset store, usage ledger and audit log a host keeps for the project files of one directory.

    A workspace's runtime opens them in its state directory and registers
    them with `host_directory`: from then on every reader of a project file
    there refuses a ``database``, ``stores`` or ``store_routing`` section
    (`parse_project_data`), and every lookup of the project's storage
    (`~panel_flowdash.database.database_config`, ``ledger_for``,
    ``trail_for``, the user directory) finds these, never the project's
    or the environment's. Once ``closed``, such lookups raise ``ValueError``
    rather than open anything.
    """

    def __init__(self, db: Any, store: Any, ledger: Any, audit: Any):
        self.db = db
        self.store = store
        self.ledger = ledger
        self.audit = audit
        self.closed = False

    @property
    def stores(self) -> tuple[Any, Any, Any]:
        """The asset store, usage ledger and audit log."""
        return (self.store, self.ledger, self.audit)

    @property
    def config(self) -> Any:
        """The `~panel_flowdash.database.DatabaseConfig` naming this database."""
        from panel_flowdash.database import DatabaseConfig

        url = self.db.url.render_as_string(hide_password=False)
        return DatabaseConfig(url, self.db.prefix, storage=self)


_HOSTED_LOCK = threading.Lock()
_HOSTED: dict[str, HostStorage] = {}


def _directory_key(directory: str | os.PathLike) -> str:
    return os.path.realpath(os.path.abspath(os.fspath(directory)))


def host_directory(directory: str | os.PathLike, storage: HostStorage) -> None:
    """Keep the data of the project files in *directory* in *storage*, see `HostStorage`.

    The directory stays host-owned once *storage* is closed, so nothing
    reads its project files' storage sections after the host let go.
    """
    with _HOSTED_LOCK:
        _HOSTED[_directory_key(directory)] = storage


def host_storage(directory: str | os.PathLike | None) -> HostStorage | None:
    """Return the storage the host keeps for *directory*, None if it keeps none.

    Raises ``ValueError`` when the host closed it.
    """
    if directory is None or not _HOSTED:
        return None
    with _HOSTED_LOCK:
        storage = _HOSTED.get(_directory_key(directory))
    if storage is not None and storage.closed:
        raise ValueError(
            f"The workspace keeping its data in {directory} is closed: nothing is read there."
        )
    return storage


def _host_owned(source: str | None) -> bool:
    if source is None or not _HOSTED:
        return False
    with _HOSTED_LOCK:
        return _directory_key(os.path.dirname(os.path.abspath(source))) in _HOSTED


def _storage_problems(
    data: Mapping[str, Any], positions: Mapping[tuple, tuple[int, int]], source: str | None
) -> list[Problem]:
    problems = []
    for section in HOST_STORAGE_SECTIONS:
        if section in data:
            line, column = positions.get((section, KEY)) or positions.get((section,), (None, None))
            problems.append(
                _problem(
                    f"{section}: the server decides where this workspace keeps its assets, "
                    "ledger and audit log (its state directory): remove this section.",
                    source,
                    line,
                    column,
                    (section,),
                )
            )
    return problems


def refuse_host_storage(project: Project | None) -> None:
    """Raise a `ProjectError` at each section of *project* choosing storage the host owns."""
    if project is not None:
        problems = _storage_problems(project.data, project.positions, project.path)
        if problems:
            raise ProjectError(problems)


@contextlib.contextmanager
def use_environ(environ: Mapping[str, str]):
    """Make *environ* what ``${NAME}`` references read inside the block and the tasks started from it."""
    token = _CURRENT_ENVIRON.set(environ)
    try:
        yield environ
    finally:
        _CURRENT_ENVIRON.reset(token)


def bind_environ(doc: Any, environ: Mapping[str, str] | None) -> None:
    """Make *environ* what ``${NAME}`` references read in the session of *doc*."""
    if doc is not None:
        # Kept on the document, as `users.set_session_mount` does, so it goes with the session.
        setattr(doc, _DOCUMENT_ENVIRON, environ)


def environ_for(directory: str | os.PathLike | None = None) -> Mapping[str, str]:
    """Return the environment a project file reads: *directory*'s restricted one, the current app's, or the process's.

    The current app's is the one `use_environ` set, else its session's
    (`bind_environ`).
    """
    if directory is not None and _RESTRICTED:
        with _ENV_LOCK:
            restricted = _RESTRICTED.get(Path(directory).resolve())
        if restricted is not None:
            return restricted
    environ = _CURRENT_ENVIRON.get()
    if environ is not None:
        return environ
    try:
        import panel as pn

        doc = pn.state.curdoc
    except Exception:
        doc = None
    if doc is not None and (environ := getattr(doc, _DOCUMENT_ENVIRON, None)) is not None:
        return environ
    return os.environ


def expand_env(
    value: Any,
    environ: Mapping[str, str] | None = None,
    *,
    directory: str | os.PathLike | None = None,
) -> Any:
    """Replace ``${NAME}`` and ``${NAME:-default}`` references with environment values.

    Text in ``value``, or in the lists and mappings it holds, is expanded;
    other values are returned as they are. Raises ``ValueError`` naming a
    variable that is not set and has no default. A loader keeps the
    reference and expands it where it is used, so ``dump`` writes the
    reference back and never the secret. Without *environ* the references
    read `environ_for` *directory*: in workspace mode a reference to a
    variable the workspace does not allow raises ``ValueError`` naming it,
    default or not.
    """
    env = environ_for(directory) if environ is None else environ
    if isinstance(value, str):
        refuses = getattr(env, "refuses", None)

        def replace(match: re.Match) -> str:
            name, default = match.group(1), match.group(2)
            if refuses is not None and refuses(name):
                raise ValueError(
                    f"The project file may not read the environment variable {name}: "
                    "list it in the workspace's env allowlist."
                )
            if name in env:
                return env[name]
            if default is not None:
                return default
            raise ValueError(f"The environment variable {name} is not set.")

        return _ENV_REFERENCE.sub(replace, value)
    if isinstance(value, Mapping):
        return {key: expand_env(item, env) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [expand_env(item, env) for item in value]
    return value


@dataclass(frozen=True)
class Section:
    """One top-level section of a project file, as a loader receives it."""

    name: str
    value: Any
    project: Project

    @property
    def context(self) -> Mapping[str, Any]:
        """Return what the app loaded the project with, e.g. its data sources."""
        return self.project.context

    def position(self, path: Sequence[str | int] = ()) -> tuple[int | None, int | None]:
        """Return the line and column of the value at ``path`` in this section."""
        return self.project.position((self.name, *path))

    def problem(self, path: Sequence[str | int], message: str, key: bool = False) -> Problem:
        """Return a problem at the value at ``path`` in this section (with ``key``, at its key)."""
        return self.project.problem((self.name, *path), message, key=key)

    def warn(self, path: Sequence[str | int], message: str, key: bool = False) -> Problem:
        """Report a problem at ``path`` that does not stop the section from loading."""
        problem = self.problem(path, message, key=key)
        self.project.warnings.append(problem)
        logger.warning("%s", problem)
        return problem


@dataclass
class Project:
    """A loaded project file.

    It holds the raw data, where each key and value is written, by path
    (e.g. ``("metrics", "capacity", "table")``), the value each registered
    loader made of its section, the warnings found while loading and the
    ``context`` the loaders were given.
    """

    path: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    positions: dict[tuple, tuple[int, int]] = field(default_factory=dict)
    context: Mapping[str, Any] = field(default_factory=dict)
    warnings: list[Problem] = field(default_factory=list)
    _values: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def directory(self) -> Path | None:
        """Return the directory the file is in, against which paths it names resolve."""
        return Path(self.path).parent if self.path is not None else None

    def __contains__(self, name: str) -> bool:  # noqa: D105
        return name in self.data

    def get(self, name: str, default: Any = None) -> Any:
        """Return the value of section ``name``, or ``default`` if the file has none.

        The value is what the section's loader returned. A section whose loader
        was registered after the file was loaded is loaded now (raising
        ``ProjectError``); a section no loader is registered for gives its
        raw data.
        """
        if name not in self.data:
            return default
        if name not in self._values:
            section = sections().get(name)
            if section is None:
                return self.data[name]
            problems: list[Problem] = []
            self._load(name, section, problems)
            if problems:
                raise ProjectError(problems)
        return self._values[name]

    def raw(self, name: str, default: Any = None) -> Any:
        """Return the raw YAML data of section ``name``."""
        return self.data.get(name, default)

    def position(self, path: Sequence) -> tuple[int | None, int | None]:
        """Return the 1-based line and column of the value at ``path``.

        A path that is not in the file gives the position of its nearest
        enclosing value.
        """
        path = tuple(path)
        while path:
            if path in self.positions:
                return self.positions[path]
            path = path[:-1]
        return self.positions.get((), (None, None))

    def problem(self, path: Sequence, message: str, key: bool = False) -> Problem:
        """Return a problem at the value at ``path`` (with ``key``, at the key naming it)."""
        path = tuple(path)
        line, column = self.position((*path, KEY) if key and path else path)
        return _problem(message, self.path, line, column, path)

    def set(self, name: str, value: Any) -> None:
        """Set section ``name`` to ``value`` and write it to the project's file.

        The value goes through the section's ``dump`` and the result through
        its loader, so a value the loader rejects raises ``ProjectError``,
        positioned where it would be written, and the file is left alone.
        Only the lines of this section change in the file; comments inside it
        are not kept. Text a YAML 1.1 reader would take for something else,
        such as ``no`` or ``1:20``, is quoted.
        """
        with self._write_lock():
            self._set(name, value)

    @contextlib.contextmanager
    def _write_lock(self):
        with FILE_LOCK, contextlib.ExitStack() as stack:
            if self.path is not None:
                target = Path(self.path).resolve()
                stack.enter_context(file_lock(target.with_name(target.name + ".lock")))
            yield

    def _set(self, name, value):
        section = sections().get(name)
        data = section.dump(value) if section is not None and section.dump is not None else value
        target = Path(self.path).resolve() if self.path is not None else None
        text = _read(target) if target is not None else (_dump(self.data) if self.data else "")
        old_data, old_positions = parse_project_data(text, self.path)
        new_text = _replace_section(text, old_data, old_positions, name, data, self.path)
        new_data, new_positions = parse_project_data(new_text, self.path)
        _check_written(name, data, old_data, new_data, self.path)
        candidate = Project(self.path, new_data, new_positions, self.context)
        if section is not None:
            problems: list[Problem] = []
            candidate._load(name, section, problems)
            if problems:
                raise ProjectError(problems)
        if target is not None:
            _write_atomically(target, new_text)
            note_file(target)
        for key in list(self._values):
            if key != name and new_data.get(key) != self.data.get(key):
                del self._values[key]
        self.data, self.positions = new_data, new_positions
        self.warnings = [w for w in self.warnings if w.section != name] + candidate.warnings
        self._values[name] = candidate._values.get(name, value)

    def _load(self, name: str, section: ProjectSection, problems: list[Problem]) -> None:
        try:
            self._values[name] = section.loader(Section(name, self.data[name], self))
        except ProjectError as exc:
            problems.extend(exc.problems)
        except SectionError as exc:
            problems.append(self.problem((name, *exc.path), exc.message, key=exc.key))
        except (TypeError, ValueError) as exc:
            problems.append(
                self.problem((name,), f"Section {name!r}: {error_text(exc)}", key=True)
            )

    def update(self, name: str, change: Callable[[Any], Any]) -> Any:
        """Change section ``name`` from its raw data as the file has it now, and write it.

        ``change`` is called with a copy of the section's raw YAML data, read
        again from the file (None when the file has no such section), and
        returns the new value, which is written as `set` writes it. The read,
        ``change`` and the write happen under `FILE_LOCK`, so no other write
        from this process comes in between. An exception from ``change``
        leaves the file alone. Returns the value written.
        """
        with self._write_lock():
            value = change(current_raw_section(self, name))
            self._set(name, value)
        return value

    def load_all(self) -> None:
        """Load every section a loader is registered for, warning about the others.

        Raises ``ProjectError`` with every problem the loaders found.
        """
        problems: list[Problem] = []
        registered = sections()
        for name in self.data:
            section = registered.get(name)
            if section is None:
                known = ", ".join(f"`{s}`" for s in sorted(registered)) or "none"
                warning = self.problem(
                    (name,),
                    f"Ignoring the unknown section {name!r}; the known sections are: {known}.",
                    key=True,
                )
                self.warnings.append(warning)
                logger.warning("%s", warning)
                continue
            self._load(name, section, problems)
        if problems:
            raise ProjectError(problems)


def _problem(
    message: str, source: str | None, line: int | None, column: int | None, path: Sequence
) -> Problem:
    keys = tuple(part for part in path if part is not KEY)
    return Problem(message, source, line, column, keys[0] if keys else None, keys[1:])


def _mark(node: Node) -> tuple[int, int]:
    return node.start_mark.line + 1, node.start_mark.column + 1


#: How many values a YAML file's aliases and merge keys may repeat in all, how many
#: characters of text they may repeat, and how deeply the file may nest, so a few lines of
#: anchors cannot expand into millions of values or gigabytes of text.
MAX_ALIASED_VALUES = 100_000
MAX_ALIASED_CHARS = 4_000_000
MAX_DEPTH = 100
#: The most digits an integer may have, Python's limit on converting integers to text.
MAX_INT_DIGITS = 4300
#: The smallest integer with more than MAX_INT_DIGITS digits; a hex, octal or binary literal
#: shorter than MAX_INT_DIGITS can still build one.
INT_LIMIT = 10**MAX_INT_DIGITS

_MERGE_TAG = "tag:yaml.org,2002:merge"

#: The YAML tags of JSON-shaped values, the only ones a project file or spec may use; any
#: other (``!!set``, ``!!omap``, ``!!pairs``, ``!!binary``, a local or python tag) is refused.
#: A date is kept as YAML reads it.
JSON_TAGS = frozenset(
    f"tag:yaml.org,2002:{name}"
    for name in ("map", "seq", "str", "int", "float", "bool", "null", "timestamp")
)


def tag_problem(node: Node) -> str | None:
    """Return why *node* is not a JSON-shaped YAML value, or None if it is."""
    if node.tag not in JSON_TAGS:
        tag = node.tag.replace("tag:yaml.org,2002:", "!!")
        return f"Values must be text, numbers, booleans, lists or mappings, not {tag}"
    if node.tag == "tag:yaml.org,2002:int" and len(node.value) > MAX_INT_DIGITS:
        return f"Integers may have at most {MAX_INT_DIGITS:,} digits"
    return None


def int_digits(value: int) -> int:
    """Return how many decimal digits *value* has, or one more, without converting it to text."""
    return value.bit_length() * 30103 // 100_000 + 1


class _Budget:
    """The nodes a project file was read from so far, and how much its aliases repeated."""

    def __init__(self, source: str | None):
        self.source = source
        self.seen: set[int] = set()
        self.repeated = 0
        self.chars = 0

    def _refuse(self, message: str, node: Node):
        raise ProjectError([Problem(message, self.source, *_mark(node))])

    def check_depth(self, node: Node, depth: int):
        if depth > MAX_DEPTH:
            self._refuse(f"Nested deeper than {MAX_DEPTH} levels.", node)

    def check_tag(self, node: Node):
        problem = tag_problem(node)
        if problem:
            self._refuse(f"{problem}.", node)

    def construct(self, constructor, node: Node):
        """Build the scalar *node*, refusing an integer Python could not turn into text."""
        value = constructor.construct_object(node, deep=True)
        if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= INT_LIMIT:
            self._refuse(f"Integers may have at most {MAX_INT_DIGITS:,} digits.", node)
        return value

    def repeat(self, node: Node, values: int = 1, chars: int = 0):
        """Count *values* and *chars* an alias or merge key repeats at *node*."""
        self.repeated += values
        self.chars += chars
        if self.repeated > MAX_ALIASED_VALUES:
            self._refuse(f"Aliases repeat more than {MAX_ALIASED_VALUES:,} values.", node)
        if self.chars > MAX_ALIASED_CHARS:
            self._refuse(f"Aliases repeat more than {MAX_ALIASED_CHARS:,} characters.", node)

    def visit(self, node: Node, depth: int, shared: bool) -> bool:
        """Count *node*; return whether it is reached again, through an alias."""
        self.check_depth(node, depth)
        self.check_tag(node)
        shared = shared or id(node) in self.seen
        self.seen.add(id(node))
        if shared:
            text = node.value if isinstance(node, ScalarNode) else ""
            self.repeat(node, 1, len(text) if isinstance(text, str) else 0)
        return shared


def _flatten(node: MappingNode, budget: _Budget, depth: int = 0):
    """Merge the mappings *node*'s ``<<`` key names into it, as ruamel's ``flatten_mapping`` does.

    ruamel copies every merged entry with no limit, so a chain of merge keys
    expands exponentially; here each copied entry counts against *budget*.
    """
    budget.check_depth(node, depth)
    merged: list = []
    own: list = []
    found_merge = False
    for key_node, value_node in node.value:
        if key_node.tag != _MERGE_TAG:
            if key_node.tag == "tag:yaml.org,2002:value":
                key_node.tag = "tag:yaml.org,2002:str"
            own.append((key_node, value_node))
            continue
        if found_merge:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                'found duplicate merge key "<<"',
                key_node.start_mark,
            )
        found_merge = True
        budget.check_tag(value_node)
        sources = value_node.value if isinstance(value_node, SequenceNode) else [value_node]
        for source in reversed(sources):
            if not isinstance(source, MappingNode):
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"expected a mapping or list of mappings for merging, but found {source.id}",
                    source.start_mark,
                )
            budget.check_tag(source)
            _flatten(source, budget, depth + 1)
            budget.repeat(node, len(source.value) or 1)
            merged.extend(source.value)
    if found_merge:
        node.value = merged + own


def _build(
    yaml: YAML,
    node: Node,
    path: tuple,
    positions: dict,
    problems: list,
    source,
    budget: _Budget | None = None,
    shared: bool = False,
):
    budget = budget or _Budget(source)
    shared = budget.visit(node, len(path), shared)
    positions[path] = _mark(node)
    constructor = yaml.constructor
    if isinstance(node, MappingNode):
        _flatten(node, budget)
        result: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            # A mapping or list key is never text, and ruamel would build it without a budget.
            key = None
            if isinstance(key_node, ScalarNode):
                budget.visit(key_node, len(path) + 1, shared)
                key = budget.construct(constructor, key_node)
            if key is None or not isinstance(key, (str, int, float, bool)):
                problems.append(_problem("Keys must be text.", source, *_mark(key_node), path))
                continue
            if key in result:
                problems.append(
                    _problem(f"{key!r} is given twice.", source, *_mark(key_node), (*path, key))
                )
                continue
            result[key] = _build(
                yaml, value_node, (*path, key), positions, problems, source, budget, shared
            )
            # A mapping, list or empty value is reported where its key is, a scalar where its value is.
            if (
                isinstance(value_node, (MappingNode, SequenceNode))
                or value_node.tag == "tag:yaml.org,2002:null"
            ):
                positions[(*path, key)] = _mark(key_node)
            positions[(*path, key, KEY)] = _mark(key_node)
        return result
    if isinstance(node, SequenceNode):
        return [
            _build(yaml, item, (*path, i), positions, problems, source, budget, shared)
            for i, item in enumerate(node.value)
        ]
    return budget.construct(constructor, node)


# The project files parsed last, by source and a hash of the text: every access check
# reads the file again, mostly to find it unchanged, so only its parse is saved.
_PARSED: collections.OrderedDict[
    tuple[str | None, bytes], tuple[dict[str, Any], dict[tuple, tuple[int, int]]]
] = collections.OrderedDict()
_PARSED_SIZE = 16
_PARSED_LOCK = threading.Lock()


def parse_project_data(
    text: str, source: str | None = None
) -> tuple[dict[str, Any], dict[tuple, tuple[int, int]]]:
    """Parse the project file in ``text`` into its raw data and the positions of its values.

    Nothing is loaded: the data is the YAML as written, and the positions map
    each value's path (see `Project.positions`) to its 1-based line and
    column. ``source`` names the file in problems. Raises ``ProjectError``
    for invalid YAML, a file that is not a mapping or a key given twice.

    The same text was likely parsed before, so the last few parses are kept:
    the data returned is always a copy the caller may change, and the
    positions, which no one changes, are shared.
    """
    key = (source, hashlib.blake2b(text.encode("utf-8", "surrogatepass")).digest())
    with _PARSED_LOCK:
        parsed = _PARSED.get(key)
        if parsed is not None:
            _PARSED.move_to_end(key)
    if parsed is None:
        parsed = _parse_text(text, source)
        with _PARSED_LOCK:
            _PARSED[key] = parsed
            while len(_PARSED) > _PARSED_SIZE:
                _PARSED.popitem(last=False)
    data, positions = parsed
    if _host_owned(source):
        # Whoever reads a workspace's project file, it can't choose where its data lives.
        problems = _storage_problems(data, positions, source)
        if problems:
            raise ProjectError(problems)
    return copy.deepcopy(data), positions


def _parse_text(
    text: str, source: str | None
) -> tuple[dict[str, Any], dict[tuple, tuple[int, int]]]:
    yaml = YAML(typ="safe", pure=True)
    positions: dict[tuple, tuple[int, int]] = {}
    problems: list[Problem] = []
    try:
        node = yaml.compose(text)
        if node is None:
            return {}, positions
        data = _build(yaml, node, (), positions, problems, source)
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        line, column = (mark.line + 1, mark.column + 1) if mark else (None, None)
        message = f"Not valid YAML: {getattr(exc, 'problem', None) or exc}"
        raise ProjectError([Problem(message, source, line, column)]) from None
    except RecursionError:
        raise ProjectError([Problem(f"Nested deeper than {MAX_DEPTH} levels.", source)]) from None
    except ProjectError:
        raise
    except (ValueError, AssertionError, KeyError, IndexError) as exc:
        # A scalar its tag cannot read, e.g. ``!!bool maybe`` or ``!!int ''``.
        raise ProjectError(
            [Problem(f"Not valid YAML: {exc or type(exc).__name__}", source)]
        ) from None
    if not isinstance(data, dict):
        raise ProjectError([Problem(_NOT_A_MAPPING, source, 1, 1)])
    if problems:
        raise ProjectError(problems)
    return data, positions


_parse = parse_project_data


# Text a YAML 1.1 reader resolves to a boolean, null or sexagesimal number.
_AMBIGUOUS = re.compile(
    r"^(?:y|Y|yes|Yes|YES|n|N|no|No|NO|true|True|TRUE|false|False|FALSE"
    r"|on|On|ON|off|Off|OFF|~|null|Null|NULL"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?)$"
)


def _plain(value: Any, quote: bool = False) -> Any:
    """Return ``value`` with tuples as lists and, with ``quote``, ambiguous text quoted."""
    if isinstance(value, Mapping):
        return {_plain(key, quote): _plain(item, quote) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item, quote) for item in value]
    if quote and isinstance(value, str) and _AMBIGUOUS.match(value):
        return DoubleQuotedScalarString(value)
    return value


def _dump(document: Mapping[str, Any]) -> str:
    yaml = YAML()
    yaml.width = 4096
    buffer = io.StringIO()
    yaml.dump(_plain(document, quote=True), buffer)
    return buffer.getvalue()


_COMMENT = re.compile(r"(?:^|\s)(#.*)$", re.MULTILINE)


def _rewrite(text: str, data: dict, name: str, value: Any, source: str | None) -> str:
    """Return ``text`` written whole with section ``name`` set to ``value``.

    ruamel's round trip keeps the comments and merge keys it can; whatever it
    cannot keep, or a file it does not read back the same, is logged.
    """
    expected = _plain({**data, name: value})
    yaml = YAML()
    yaml.width = 4096
    try:
        document = yaml.load(text)
        document[name] = _plain(value, quote=True)
        buffer = io.StringIO()
        yaml.dump(document, buffer)
        new_text = buffer.getvalue()
        kept = parse_project_data(new_text, source)[0] == expected
    except (YAMLError, ProjectError, TypeError):
        kept = False
    if not kept:
        new_text = _dump({**data, name: value})
    dropped = [c for c in dict.fromkeys(_COMMENT.findall(text)) if c not in new_text]
    if dropped:
        logger.warning(
            "Writing section %r rewrote %s whole and dropped %d comment(s), e.g. %r.",
            name,
            source or "the project file",
            len(dropped),
            dropped[0],
        )
    return new_text


def _anchor_owners(node: Node, owner: str, owners: dict[int, str], shared: list) -> None:
    """Record the top-level key that first holds each node under ``node``.

    A node met again under another key is an alias of an anchor defined
    earlier; it is added to ``shared`` with its anchor and both keys.
    """
    if id(node) in owners:
        if owners[id(node)] != owner:
            shared.append((node.anchor, owners[id(node)], owner))
        return
    owners[id(node)] = owner
    if isinstance(node, MappingNode):
        children = [child for pair in node.value for child in pair]
    elif isinstance(node, SequenceNode):
        children = node.value
    else:
        return
    for child in children:
        _anchor_owners(child, owner, owners, shared)


def _check_anchors(text: str, name: str, source: str | None) -> None:
    """Refuse to replace section ``name`` when another key aliases an anchor defined in it."""
    root = YAML(typ="safe", pure=True).compose(text)
    if not isinstance(root, MappingNode):
        return
    owners: dict[int, str] = {}
    shared: list[tuple[str, str, str]] = []
    for key_node, value_node in root.value:
        _anchor_owners(value_node, str(key_node.value), owners, shared)
    aliases = [(anchor, user) for anchor, owner, user in shared if owner == name]
    if aliases:
        anchor, user = aliases[0]
        where = "the merge key '<<'" if user == "<<" else repr(user)
        message = (
            f"Section {name!r} defines the anchor &{anchor}, which {where} refers to with "
            f"the alias *{anchor}; writing the section would leave that alias undefined, "
            "so edit the file by hand."
        )
        raise ProjectError([Problem(message, source, section=name)])


def _replace_section(
    text: str, data: dict, positions: dict, name: str, value: Any, source: str | None = None
) -> str:
    """Return ``text`` with section ``name`` set to ``value`` and its other lines untouched."""
    if any(positions[(key, KEY)][1] != 1 for key in data):
        # A flow mapping, or a document that starts on a key's line: write it whole.
        return _rewrite(text, data, name, value, source)
    if name in data:
        _check_anchors(text, name, source)
    section_text = _dump({name: value})
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    stop = next(
        (
            i
            for i, line in enumerate(lines)
            if line.startswith("...") and line.split()[:1] == ["..."]
        ),
        len(lines),
    )
    if name not in data:
        return "".join([*lines[:stop], section_text, *lines[stop:]])
    starts = {key: positions[(key, KEY)][0] - 1 for key in data}
    start = starts[name]
    end = min((line for line in starts.values() if line > start), default=stop)
    # Comments and blank lines before the next section belong to it.
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1
    return "".join([*lines[:start], section_text, *lines[end:]])


def _check_written(name: str, value: Any, old: dict, new: dict, source: str | None) -> None:
    if new.get(name) != _plain(value):
        message = f"Section {name!r} does not read back as written."
        raise ProjectError([Problem(message, source, section=name)])
    changed = sorted(key for key in old if key != name and old[key] != new.get(key))
    if changed:
        message = (
            f"Writing section {name!r} would change {', '.join(map(repr, changed))}, "
            "which refer to it with an alias; edit the file by hand."
        )
        raise ProjectError([Problem(message, source, section=name)])


def _retry_sharing(operation: Callable[[], Any]) -> Any:
    """Run ``operation``, retrying a Windows sharing violation for a bounded time."""
    if os.name != "nt":
        return operation()
    deadline = time.monotonic() + _SHARING_RETRY_SECONDS
    delay = 0.005
    while True:
        try:
            return operation()
        except PermissionError:
            if time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)


@contextlib.contextmanager
def file_lock(path: Path):
    """Hold an exclusive lock on *path* (``fcntl`` on POSIX, ``msvcrt`` on Windows), across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            for attempt in range(6):
                try:
                    # Each attempt retries for about ten seconds before raising.
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    if attempt == 5:
                        raise
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read(path: Path) -> str:
    try:
        if not path.exists():
            return ""
        return _retry_sharing(lambda: path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ProjectError([Problem(f"Cannot read the project file: {exc}", str(path))]) from None


def _write_atomically(target: Path, text: str) -> None:
    """Replace ``target`` with ``text`` through a temporary file in its directory."""
    if target.exists():
        mode = stat.S_IMODE(target.stat().st_mode)
    else:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        _retry_sharing(lambda: os.replace(temporary, target))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def parse_project(
    text: str,
    path: str | os.PathLike | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    lazy: bool = False,
) -> Project:
    """Parse the project file in ``text`` and load each registered section.

    ``context`` is handed to the loaders as ``Section.context``. Raises
    ``ProjectError`` with every problem found: invalid YAML, a file that is
    not a mapping, a key given twice or a section its loader rejects.
    Unknown sections and loader warnings are logged and kept in
    ``Project.warnings``.

    With ``lazy``, no section is loaded now: each is loaded when first asked
    for with `Project.get`, so a section the file gets wrong is reported
    where it is used rather than stopping whoever reads the file.
    """
    name = str(path) if path is not None else None
    data, positions = parse_project_data(text, name)
    project = Project(name, data, positions, dict(context or {}))
    if not lazy:
        project.load_all()
    return project


def load_project(
    path: str | os.PathLike, context: Mapping[str, Any] | None = None, *, lazy: bool = False
) -> Project:
    """Read and parse the project file at ``path``, see ``parse_project``."""
    path = Path(path)
    try:
        with FILE_LOCK:
            text = _retry_sharing(lambda: path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProjectError(
            [Problem(f"Cannot read the project file: {exc.strerror or exc}", str(path))]
        ) from None
    except UnicodeDecodeError as exc:
        raise ProjectError(
            [Problem(f"The project file is not UTF-8 text: {exc.reason}", str(path))]
        ) from None
    project = parse_project(text, path, context, lazy=lazy)
    note_file(path)
    return project


#: The project files this process read or wrote, by `_file_key`. Once one
#: of them is gone, strict reads refuse rather than take it for a project
#: with no settings: deleting it must not lift the limits it set.
_SEEN_FILES: set[str] = set()


def _file_key(path: str | os.PathLike) -> str:
    # The directory resolved, the name kept: the same key whether the file is there or not.
    absolute = os.path.abspath(os.fspath(path))
    return os.path.join(os.path.realpath(os.path.dirname(absolute)), os.path.basename(absolute))


def note_file(path: str | os.PathLike) -> None:
    """Remember that the project file at *path* was read or written by this process."""
    _SEEN_FILES.add(_file_key(path))


def file_seen(path: str | os.PathLike) -> bool:
    """Whether this process read or wrote a project file at *path* (see `note_file`)."""
    return _file_key(path) in _SEEN_FILES


def find_project(places: Iterable[Any] = (), cwd: str | os.PathLike | None = None) -> Path | None:
    """Find the project file an app reads when none is given.

    It is ``PROJECT_FILE`` in the first of ``places`` that has one (a local
    directory, or a local file whose directory is used; URLs and other
    values are skipped), else in ``cwd`` (the working directory by default).
    None if there is none.
    """
    candidates: list[Path] = []
    for item in places:
        if not isinstance(item, (str, os.PathLike)) or "://" in str(item):
            continue
        place = Path(item)
        if place.exists():
            candidates.append((place if place.is_dir() else place.parent).resolve() / PROJECT_FILE)
    candidates.append(Path(cwd or Path.cwd()).resolve() / PROJECT_FILE)
    return next(
        (candidate for candidate in dict.fromkeys(candidates) if candidate.is_file()), None
    )


def file_present(path: str | os.PathLike) -> bool:
    """Whether a regular file is at *path*; False only when nothing is there.

    Raises `OSError` when that can't be told (a directory on the way that
    can't be read) or something other than a file is there, unlike
    `Path.is_file`, which takes both for absence. A link to nothing, at
    *path* or at a directory on the way to it (a mount that is gone), is
    not absence either.
    """
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        # The nearest part of the path that is there must be a real directory.
        for part in (Path(path), *Path(path).parents):
            if os.path.lexists(part):
                if part == Path(path) or not os.path.isdir(part):
                    raise OSError(f"{part} is a link to nothing") from None
                break
        return False
    if not stat.S_ISREG(mode):
        raise OSError(f"{path} is not a regular file")
    return True


def current_section(project: Project, name: str, *, strict: bool = False) -> Any:
    """Return section *name* as the project file has it now, loaded by its loader.

    The file is read again, so what another process wrote since the project
    was loaded counts; without a file, or if it cannot be read, the loaded
    value is returned, unless *strict*, which raises when the file is there
    but can't be read or this process read or wrote it before and it is
    gone (`file_seen`). None when the section is not in the file.
    """
    path = Path(project.path) if project.path else None
    section = sections().get(name)
    if path is not None and section is not None:
        try:
            if not file_present(path):
                if strict and file_seen(path):
                    raise OSError(f"The project file {path} is gone")
                return project.get(name)
            with FILE_LOCK:
                text = _retry_sharing(lambda: path.read_text(encoding="utf-8"))
                data, positions = parse_project_data(text, str(path))
                note_file(path)
                if name not in data:
                    return None
                fresh = Project(project.path, data, positions, project.context)
                return section.loader(Section(name, data[name], fresh))
        except (OSError, UnicodeDecodeError, ProjectError, SectionError, TypeError, ValueError):
            if strict:
                raise
            logger.warning("Could not read %s again; using the loaded values.", path)
    return project.get(name)


def current_raw_section(project: Project, name: str, default: Any = None) -> Any:
    """Return a copy of the raw YAML data of section *name* as the project file has it now.

    The file is read again under `FILE_LOCK`, so what another process wrote
    since the project was loaded counts; without a file it is the project's
    own data. *default* when the section is not there. Raises
    ``ProjectError`` when the file cannot be read or parsed.
    """
    path = Path(project.path).resolve() if project.path else None
    if path is not None and path.is_file():
        with FILE_LOCK:
            try:
                text = _retry_sharing(lambda: path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise ProjectError(
                    [Problem(f"Cannot read the project file: {exc.strerror or exc}", str(path))]
                ) from None
            except UnicodeDecodeError as exc:
                raise ProjectError(
                    [Problem(f"The project file is not UTF-8 text: {exc.reason}", str(path))]
                ) from None
        data, _ = parse_project_data(text, project.path)
    else:
        data = project.data
    return copy.deepcopy(data[name]) if name in data else default
