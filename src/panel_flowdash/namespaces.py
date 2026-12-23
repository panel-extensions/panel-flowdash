"""Component namespaces: where each component comes from, and how its modules are imported.

Every component lives in one namespace: ``core`` for the built-in components,
a library's ``__flowdash_namespace__`` (else its top-level package) for a
component library, and a project directory's ``namespace`` (else its name as a
slug) for the components found in it. Ids are unique within a namespace;
``<namespace>:<Section>/<name>`` names a component in any of them, so two
directories may both define ``Views/map``.

A project directory is imported as the package ``flowdash_ns.<namespace>``
(:class:`_NamespaceFinder`), its ``__init__.py`` being the package's init, so
nothing is put on ``sys.path`` and two directories with a ``Views/`` section
don't share modules. A plain import of a helper module or a section at a directory's root
(``from _helpers import x``, ``from Sources.db import x``) still resolves
while only one directory has it (:class:`_HelperFinder`).

An app sees the components through a :class:`ComponentView`, which resolves
a plain id through the app's namespaces in order, then ``core``.
"""

from __future__ import annotations

import ast
import fnmatch
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import logging
import re
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from panel_flowdash.registry import RegistryEntry

logger = logging.getLogger("panel_flowdash")

#: The namespace of FlowDash's built-in components.
CORE = "core"
#: The namespace of components given in code when the app has no project directory.
DEFAULT_NAMESPACE = "app"
#: Names no library or directory may take.
RESERVED = frozenset({CORE, "flowdash"})
#: The package project directories are imported under.
ROOT_PACKAGE = "flowdash_ns"
#: A library module's attribute naming its namespace.
NAMESPACE_ATTRIBUTE = "__flowdash_namespace__"

_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class NamespaceError(ValueError):
    """A namespace name is invalid, reserved, or claimed by two sources."""


def is_namespace(name: Any) -> bool:
    """Whether *name* is a valid namespace name."""
    return isinstance(name, str) and _NAME.match(name) is not None


def slug(name: str) -> str:
    """Turn a directory or package name into a namespace name, e.g. ``Energy-Transition`` to ``energy_transition``."""
    text = re.sub(r"[^a-z0-9_]+", "_", name.lower())
    text = re.sub(r"^[^a-z]+", "", text).rstrip("_")
    return text or "project"


def check_namespace(name: Any, origin: str) -> str:
    """Return *name* if it may name a library's or a directory's namespace, else raise."""
    if not is_namespace(name):
        raise NamespaceError(
            f"{origin}: namespace {name!r} is not a lowercase name of letters, digits and "
            "underscores starting with a letter."
        )
    if name in RESERVED:
        raise NamespaceError(f"{origin}: the namespace {name!r} is reserved for FlowDash.")
    return name


def qualify(namespace: str, app_id: str) -> str:
    """Return the qualified id ``<namespace>:<app_id>``."""
    return f"{namespace}:{app_id}"


def split_id(component_id: str) -> tuple[str | None, str]:
    """Split a qualified id into its namespace and local id; a plain id has no namespace."""
    namespace, sep, local = component_id.partition(":")
    if sep and local and is_namespace(namespace):
        return namespace, local
    return None, component_id


def pattern_ids(*component_ids: str | None, entry: RegistryEntry | None = None) -> set[str]:
    """Return the ids a component pattern is matched against for *component_ids*.

    A qualified id also counts under its local id, so ``Sources/*`` covers the
    ``Sources/...`` components of every namespace and ``lib:Sources/*`` only
    those of ``lib``. The *entry* the ids resolve to adds its qualified and
    local id, so ``lib:Sources/*`` also covers a ``lib`` component named by
    its plain id.
    """
    ids = {cid for cid in component_ids if cid}
    if entry is not None:
        ids |= {entry.qualified_id, entry.app_id}
    return ids | {split_id(cid)[1] for cid in ids}


def matches_pattern(
    component_ids: Iterable[str | None],
    patterns: Iterable[str],
    *,
    entry: RegistryEntry | None = None,
) -> bool:
    """Whether one of *component_ids*, see :func:`pattern_ids`, matches one of the glob *patterns*."""
    ids = pattern_ids(*component_ids, entry=entry)
    return any(fnmatch.fnmatchcase(cid, pattern) for pattern in patterns for cid in ids)


def split_library(name: str) -> tuple[str | None, str]:
    """Split a ``component_libraries`` entry, ``[namespace=]module[:attribute]``."""
    namespace, sep, rest = name.partition("=")
    if not sep:
        return None, name
    return namespace.strip(), rest.strip()


def library_namespace(name: str, module: Any = None) -> str:
    """Return the namespace of the library *name* names, whose module is *module* if imported.

    An explicit ``namespace=`` prefix wins, then the module's
    ``__flowdash_namespace__``, then its top-level package as a slug.
    """
    explicit, spec = split_library(name)
    if explicit is not None:
        return check_namespace(explicit, f"Component library {name!r}")
    module_name = spec.partition(":")[0]
    declared = getattr(module, NAMESPACE_ATTRIBUTE, None)
    if declared is not None:
        return check_namespace(declared, f"{module_name}.{NAMESPACE_ATTRIBUTE}")
    return slug(module_name.split(".")[0])


def directory_namespace(directory: Path) -> str:
    """Return the namespace a project directory declares in its ``__init__.py``, else its name as a slug.

    The file is read, not executed: ``namespace`` must be assigned a string literal.
    """
    init = Path(directory) / "__init__.py"
    try:
        tree = ast.parse(init.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        tree = None
    for node in tree.body if tree is not None else ():
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "namespace" for t in targets):
            if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
                raise NamespaceError(f"{init}: `namespace` must be a string literal.")
            return check_namespace(value.value, str(init))
    name = slug(Path(directory).resolve().name)
    return f"{name}_project" if name in RESERVED else name


# ---------------------------------------------------------------------------
# Importing project directories
# ---------------------------------------------------------------------------

_lock = threading.RLock()
# Package name under ROOT_PACKAGE -> directory, and the reverse.
_PACKAGES: dict[str, Path] = {}
_DIRECTORIES: dict[Path, str] = {}


class _AliasLoader(importlib.abc.Loader):
    """Imports a module under its qualified name and makes a plain name an alias of it.

    Both names share one module object, so a helper imported either way is
    only executed once.
    """

    @staticmethod
    def spec(fullname: str, target: str) -> importlib.machinery.ModuleSpec:
        spec = importlib.machinery.ModuleSpec(fullname, _ALIAS_LOADER)
        spec.loader_state = {"target": target}
        return spec

    def create_module(self, spec):
        module = importlib.import_module(spec.loader_state["target"])
        spec.loader_state["spec"] = module.__spec__
        return module

    def exec_module(self, module):
        # Creating the alias replaced the module's own spec; give it back.
        state = getattr(module.__spec__, "loader_state", None)
        if isinstance(state, dict) and "spec" in state:
            module.__spec__ = state["spec"]


_ALIAS_LOADER = _AliasLoader()


class _NamespaceFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Finds ``flowdash_ns`` and ``flowdash_ns.<package>``; deeper modules come from their ``__path__``.

    It also resolves a submodule of a plain-name alias the helper finder
    made, ``Sources.db`` for ``flowdash_ns.<package>.Sources.db``, to an
    alias of the qualified module, before the path finder could import the
    file a second time under the plain name.
    """

    def find_spec(self, fullname, path=None, target=None):
        if fullname == ROOT_PACKAGE:
            spec = importlib.machinery.ModuleSpec(fullname, self, is_package=True)
            spec.submodule_search_locations = []
            return spec
        root, _, package = fullname.partition(".")
        if root != ROOT_PACKAGE:
            parent, _, child = fullname.rpartition(".")
            qualified = getattr(sys.modules.get(parent), "__name__", parent) if parent else ""
            if qualified != parent and qualified.startswith(f"{ROOT_PACKAGE}."):
                target = f"{qualified}.{child}"
                if target not in sys.modules and importlib.util.find_spec(target) is None:
                    return None
                return _AliasLoader.spec(fullname, target)
            return None
        if not package or "." in package:
            return None
        directory = _PACKAGES.get(package)
        if directory is None:
            return None
        init = directory / "__init__.py"
        if init.is_file():
            return importlib.util.spec_from_file_location(
                fullname, init, submodule_search_locations=[str(directory)]
            )
        spec = importlib.machinery.ModuleSpec(fullname, self, is_package=True)
        spec.submodule_search_locations = [str(directory)]
        return spec

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        pass


class AmbiguousImportError(ModuleNotFoundError):
    """A plain import names a module that several project directories have."""


def _helper_candidates(name: str) -> list[tuple[str, Path]]:
    with _lock:
        packages = list(_PACKAGES.items())
    return [
        (package, directory)
        for package, directory in packages
        if (directory / f"{name}.py").is_file() or (directory / name).is_dir()
    ]


class _HelperFinder(importlib.abc.MetaPathFinder):
    """Resolves a top-level name nothing else provides to the one project directory that has it.

    The name is a module (``_helpers.py``) or a package, with or without an
    ``__init__.py`` (``_helpers/``, or a section such as ``Sources/``), at a
    directory's root, as when the directory was on ``sys.path``. The plain
    name is an alias of the module imported under its qualified name.
    """

    def find_spec(self, fullname, path=None, target=None):
        if path is not None or "." in fullname or fullname == ROOT_PACKAGE:
            return None
        candidates = _helper_candidates(fullname)
        if not candidates:
            return None
        if len(candidates) > 1:
            places = " and ".join(f"'{directory}'" for _, directory in candidates)
            raise AmbiguousImportError(
                f"'{fullname}' is ambiguous: both {places} have it. Import it relatively "
                f"from the project's own modules, e.g. 'from .. import {fullname}' or "
                f"'from ..{fullname} import name'.",
                name=fullname,
            )
        package, _ = candidates[0]
        return _AliasLoader.spec(fullname, f"{ROOT_PACKAGE}.{package}.{fullname}")


_FINDER = _NamespaceFinder()
_HELPER_FINDER = _HelperFinder()


def _install() -> None:
    if _FINDER not in sys.meta_path:
        sys.meta_path.insert(0, _FINDER)
    if _HELPER_FINDER in sys.meta_path:
        if sys.meta_path[-1] is _HELPER_FINDER:
            return
        sys.meta_path.remove(_HELPER_FINDER)
    sys.meta_path.append(_HELPER_FINDER)


def register_directory(directory: Path, namespace: str | None = None) -> str:
    """Make *directory* importable and return its package, ``flowdash_ns.<name>``.

    The package is named after *namespace* (by default the directory's own,
    see :func:`directory_namespace`). A directory keeps the package it got
    first; another directory whose namespace has the same name gets a
    numbered package, so two apps of one process never share modules.
    """
    directory = Path(directory).resolve()
    with _lock:
        _install()
        package = _DIRECTORIES.get(directory)
        if package is None:
            base = namespace or directory_namespace(directory)
            package, number = base, 1
            while package in _PACKAGES:
                number += 1
                package = f"{base}_{number}"
            _PACKAGES[package] = directory
            _DIRECTORIES[directory] = package
    return f"{ROOT_PACKAGE}.{package}"


def import_directory(directory: Path, namespace: str | None = None) -> Any:
    """Import *directory*'s ``__init__.py`` as its package and return it, or None without one."""
    package = register_directory(directory, namespace)
    if not (Path(directory) / "__init__.py").is_file():
        return None
    return importlib.import_module(package)


def forget_directory(directory: Path) -> None:
    """Drop *directory*'s package and every module imported from it, e.g. between tests."""
    directory = Path(directory).resolve()
    with _lock:
        package = _DIRECTORIES.pop(directory, None)
        if package is None:
            return
        _PACKAGES.pop(package, None)
    prefix = f"{ROOT_PACKAGE}.{package}"
    for name, module in list(sys.modules.items()):
        if name == prefix or name.startswith(prefix + "."):
            del sys.modules[name]
        elif str(getattr(module, "__name__", "")).startswith(prefix + "."):
            # A plain-name alias the helper finder made.
            del sys.modules[name]


# ---------------------------------------------------------------------------
# Component sets and views
# ---------------------------------------------------------------------------


def with_namespace(entry: RegistryEntry, namespace: str) -> RegistryEntry:
    """Return *entry* in *namespace*: itself when it is there already or has none yet."""
    if entry.namespace == namespace:
        return entry
    if entry.namespace is None:
        entry.namespace = namespace
        return entry
    return replace(entry, namespace=namespace)


class ComponentSet:
    """The components of several namespaces, keyed by qualified id.

    Each namespace has one source, a directory, a library or the components
    given in code; libraries and code may share a namespace, a directory
    may not. Within a namespace an id is offered once.
    """

    def __init__(self):
        self.entries: dict[str, RegistryEntry] = {}
        self.sources: dict[str, tuple[str, bool]] = {}

    @property
    def namespaces(self) -> list[str]:
        return list(self.sources)

    def claim(self, namespace: str, origin: str, *, exclusive: bool) -> None:
        """Record that *origin* offers *namespace*, refusing a second source of a directory's."""
        current = self.sources.get(namespace)
        if current is None:
            self.sources[namespace] = (origin, exclusive)
            return
        if current[0] == origin:
            return
        if exclusive or current[1]:
            raise NamespaceError(
                f"{origin} and {current[0]} both use the namespace {namespace!r}. Give one of "
                "them another: `namespace = ...` in a directory's __init__.py, or "
                "'name=module' in component_libraries."
            )

    def add(self, namespace: str, entries: Iterable[RegistryEntry]) -> list[RegistryEntry]:
        """Add *entries* to *namespace*, returning them as added; an id taken by another component raises."""
        added = []
        for entry in entries:
            entry = with_namespace(entry, namespace)
            existing = self.entries.get(entry.qualified_id)
            if existing is not None and existing is not entry:
                from panel_flowdash.component_library import _same_component

                if not _same_component(existing, entry):
                    raise NamespaceError(
                        f"Two components have the id '{entry.app_id}' in the namespace "
                        f"{namespace!r}. Give them explicit ids with a mapping."
                    )
                entry = existing
            self.entries[entry.qualified_id] = entry
            added.append(entry)
        return added

    def view(self, order: Iterable[str] | None = None) -> ComponentView:
        """Return the components of the namespaces in *order* (default: all, as added), as an app sees them."""
        order = list(self.sources) if order is None else list(order)
        by_namespace: dict[str, list[RegistryEntry]] = {ns: [] for ns in order}
        for entry in self.entries.values():
            if entry.namespace in by_namespace:
                by_namespace[entry.namespace].append(entry)
        sources = {ns: self.sources[ns] for ns in order if ns in self.sources}
        return ComponentView((e for ns in order for e in by_namespace[ns]), sources=sources)


class ComponentView(Mapping):
    """The components an app offers, keyed by the id the app writes for each.

    The id is plain for a component whose plain id resolves to it (the first
    namespace in the app's order that has the id) and qualified,
    ``<namespace>:<Section>/<name>``, for a component another namespace
    shadows. Iterating yields each component once, under that id; lookups
    accept the qualified id of every component too.

    ``sources`` maps each namespace to where it comes from, as ``(origin,
    exclusive)``; without it a namespace of scanned modules comes from their
    project directory, which no other source may share.
    """

    def __init__(
        self,
        entries: Iterable[RegistryEntry] = (),
        *,
        default_namespace: str | None = None,
        sources: Mapping[str, tuple[str, bool]] | None = None,
    ):
        entries = list(entries)
        if default_namespace is None:
            default_namespace = next(
                (e.namespace for e in entries if e.namespace is not None), DEFAULT_NAMESPACE
            )
        self._ids: dict[str, RegistryEntry] = {}
        self._qualified: dict[str, str] = {}
        self.sources: dict[str, tuple[str, bool]] = dict(sources or {})
        for entry in entries:
            if entry.namespace is None:
                entry = with_namespace(entry, default_namespace)
            if entry.namespace not in self.sources:
                path = entry.module_path
                self.sources[entry.namespace] = (
                    (f"the project directory '{Path(path).parent.parent}'", True)
                    if path is not None and entry.namespace != CORE
                    else ("the components given in code", False)
                )
            qualified = entry.qualified_id
            if qualified in self._qualified:
                if self._ids[self._qualified[qualified]] is entry:
                    continue
                raise NamespaceError(
                    f"Two components have the id '{entry.app_id}' in the namespace "
                    f"{entry.namespace!r}."
                )
            cid = entry.app_id if entry.app_id not in self._ids else qualified
            self._ids[cid] = entry
            self._qualified[qualified] = cid

    @classmethod
    def _of(
        cls,
        ids: dict[str, RegistryEntry],
        qualified: dict[str, str],
        sources: Mapping[str, tuple[str, bool]],
    ) -> ComponentView:
        view = cls.__new__(cls)
        view._ids, view._qualified = ids, qualified
        namespaces = {entry.namespace for entry in ids.values()}
        view.sources = {ns: source for ns, source in sources.items() if ns in namespaces}
        return view

    def __getitem__(self, key: str) -> RegistryEntry:
        """Return the component a written or a qualified id names."""
        try:
            return self._ids[key]
        except KeyError:
            return self._ids[self._qualified[key]]

    def __contains__(self, key: object) -> bool:
        """Whether *key* is a written or a qualified id of a component."""
        return key in self._ids or key in self._qualified

    def __iter__(self) -> Iterator[str]:
        """Iterate over the written ids, in resolution order."""
        return iter(self._ids)

    def __len__(self) -> int:
        """Return the number of components."""
        return len(self._ids)

    def __repr__(self) -> str:
        """Show the written ids."""
        return f"ComponentView({list(self._ids)!r})"

    @property
    def namespaces(self) -> list[str]:
        """The namespaces of the components, in resolution order."""
        return list(dict.fromkeys(entry.namespace for entry in self._ids.values()))

    def canonical(self, component_id: str) -> str | None:
        """Return the id written for the component *component_id* names, or None if none."""
        if component_id in self._ids:
            return component_id
        return self._qualified.get(component_id)

    def id_of(self, entry: RegistryEntry) -> str | None:
        """Return the id written for *entry*, or None if the view does not hold it."""
        cid = self._qualified.get(entry.qualified_id)
        return cid if cid is not None and self._ids[cid] is entry else None

    def is_shadowed(self, component_id: str) -> bool:
        """Whether the component's plain id resolves to another namespace's component."""
        cid = self.canonical(component_id)
        return cid is not None and cid != self._ids[cid].app_id

    def filter(self, predicate: Callable[[RegistryEntry], bool]) -> ComponentView:
        """Return the entries *predicate* accepts, keeping the ids of this view."""
        ids = {cid: entry for cid, entry in self._ids.items() if predicate(entry)}
        qualified = {q: cid for q, cid in self._qualified.items() if cid in ids}
        return self._of(ids, qualified, self.sources)

    def extended(
        self, entries: Iterable[RegistryEntry], namespace: str, origin: str
    ) -> ComponentView:
        """Return this view with *entries* added in *namespace*, resolved after the others."""
        added = [with_namespace(entry, namespace) for entry in entries]
        sources = {**self.sources, namespace: (origin, False)}
        return ComponentView([*self._ids.values(), *added], sources=sources)

    def plain_matches(self, local_id: str) -> list[str]:
        """Return the ids of the components whose local id is *local_id*, in resolution order."""
        return [cid for cid, entry in self._ids.items() if entry.app_id == local_id]


def as_view(
    components: Mapping[str, RegistryEntry] | None, default_namespace: str | None = None
) -> ComponentView:
    """Return *components* as a view, keeping one already."""
    if isinstance(components, ComponentView):
        return components
    return ComponentView((components or {}).values(), default_namespace=default_namespace)
