"""Normalize heterogeneous component declarations into a registry.

The project-directory workflow discovers components by scanning the filesystem
(:func:`~panel_flowdash.registry.build_registry`). The programmatic workflow
hands them over directly: decorated functions, ``Viewer`` subclasses, a mapping
of explicit ids, a directory, or any mix of those. Both funnel into the same
``dict[str, RegistryEntry]`` that the spec builder and the editor consume.
"""

from __future__ import annotations

import dataclasses
import importlib
import logging
import pathlib
from collections.abc import Iterable, Mapping
from typing import Any

from panel_flowdash.namespaces import (
    ComponentSet,
    NamespaceError,
    as_view,
    library_namespace,
    qualify,
    split_library,
)
from panel_flowdash.registry import PanelAppMetadata, RegistryEntry, build_registry

logger = logging.getLogger("panel_flowdash")


def _is_directory(obj: Any) -> bool:
    return isinstance(obj, pathlib.Path) or (isinstance(obj, str) and pathlib.Path(obj).is_dir())


def _scan_directory(path: pathlib.Path) -> dict[str, RegistryEntry]:
    """Scan a project directory, whose modules are imported under its namespace's package."""
    return build_registry(path.resolve())


def _dedupe_id(app_id: str, taken: set[str]) -> str:
    """Return *app_id*, suffixed if needed, so it is unique within *taken*.

    Component ids are persisted as ``AssetItem.component_id``, so a silent
    collision would make two different components load each other's saved
    nodes. Suffixing keeps both usable; the warning tells the author to pass
    explicit ids if they care which is which.
    """
    if app_id not in taken:
        return app_id
    for suffix in range(2, 1000):
        candidate = f"{app_id}_{suffix}"
        if candidate not in taken:
            logger.warning(
                "Duplicate component id '%s'; registering as '%s'. Pass a dict of "
                "explicit ids to control this.",
                app_id,
                candidate,
            )
            return candidate
    raise ValueError(f"Could not find a unique id for component '{app_id}'.")


def _component_origin(entry: RegistryEntry) -> str:
    app = entry.app
    if app is None:
        return entry.module_name
    return f"{getattr(app, '__module__', None) or entry.module_name}.{entry.name}"


def _same_component(a: RegistryEntry, b: RegistryEntry) -> bool:
    """Whether two entries stand for the same component under the same id."""
    if a is b:
        return True
    if a.app_id != b.app_id:
        return False
    if a.app is not None or b.app is not None:
        return a.app is b.app
    return (a.module_name, a.module_path) == (b.module_name, b.module_path)


def _scanned_directory(entry: RegistryEntry) -> pathlib.Path | None:
    """Return the project directory a scanned entry comes from, ``<dir>/<Section>/<name>.py``."""
    if entry.app is not None or entry.module_path is None or entry.namespace is None:
        return None
    return pathlib.Path(entry.module_path).resolve().parent.parent


def _check_directory_namespace(registry: dict[str, RegistryEntry], entry: RegistryEntry) -> None:
    """Raise when *entry* comes from another project directory than its namespace's."""
    directory = _scanned_directory(entry)
    if directory is None:
        return
    for other in registry.values():
        if other.namespace != entry.namespace:
            continue
        claimed = _scanned_directory(other)
        if claimed is None:
            continue
        if claimed != directory:
            raise NamespaceError(
                f"The project directories '{claimed}' and '{directory}' both use the namespace "
                f"{entry.namespace!r}. Give one of them another with `namespace = ...` in its "
                "__init__.py."
            )
        return


def _add(registry: dict[str, RegistryEntry], entry: RegistryEntry, unique: bool = False) -> None:
    _check_directory_namespace(registry, entry)
    existing = registry.get(entry.app_id)
    if existing is not None and None not in (existing.namespace, entry.namespace):
        if existing.namespace != entry.namespace:
            # Another namespace's component with the same id, e.g. a second
            # project directory's: both are kept, this one under its qualified id.
            registry.setdefault(entry.qualified_id, entry)
            return
    if unique and existing is not None:
        if _same_component(existing, entry):
            return
        raise ValueError(
            f"'{_component_origin(existing)}' and '{_component_origin(entry)}' both have "
            f"the component id '{entry.app_id}'. Give them explicit ids with a mapping."
        )
    app_id = _dedupe_id(entry.app_id, set(registry))
    if app_id != entry.app_id:
        entry = dataclasses.replace(entry, app_id=app_id, page_path=f"/{app_id}")
    registry[app_id] = entry


def _normalize_one(
    registry: dict[str, RegistryEntry],
    obj: Any,
    *,
    app_id: str | None = None,
    unique: bool = False,
) -> None:
    """Fold a single declaration into *registry*."""
    if obj is None:
        return
    if isinstance(obj, RegistryEntry):
        _add(registry, obj, unique)
        return
    if _is_directory(obj):
        path = pathlib.Path(obj).resolve()
        for entry in _scan_directory(path).values():
            _add(registry, entry, unique)
        return
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if isinstance(value, RegistryEntry):
                _add(registry, value, unique)
            else:
                _normalize_one(registry, value, app_id=key, unique=unique)
        return
    if isinstance(obj, (str, bytes)):
        raise TypeError(
            f"Cannot register component from {obj!r}: strings are only accepted as "
            "paths to an existing project directory."
        )
    if isinstance(obj, Iterable) and not callable(obj):
        for item in obj:
            _normalize_one(registry, item, unique=unique)
        return
    _add(registry, RegistryEntry.from_app(obj, app_id=app_id), unique)


def normalize_components(components: Any, *, unique: bool = False) -> dict[str, RegistryEntry]:
    """Build a registry from any supported component declaration.

    Parameters
    ----------
    components
        One of, or a list mixing any of:

        - a decorated function or ``Viewer`` subclass
        - a :class:`~panel_flowdash.registry.RegistryEntry`
        - a mapping of explicit component id to any of the above
        - a path to a project directory to scan
        - an existing registry mapping
    unique
        Raise a ``ValueError`` when two components share an id, instead of
        suffixing the second one's id.

    Raises
    ------
    NamespaceError
        When two project directories use one namespace.

    Returns
    -------
    dict
        Registry entries keyed by component id.
    """
    registry: dict[str, RegistryEntry] = {}
    _normalize_one(registry, components, unique=unique)
    return registry


#: Module attribute a library sets to declare the components it offers.
LIBRARY_ATTRIBUTE = "__flowdash_components__"


class ComponentLibraryError(ValueError):
    """A component library named by ``FlowDashApp.component_libraries`` cannot be used."""


def _library_object(name: str) -> tuple[Any, list[str], str]:
    """Import the object a library name refers to: ``[namespace=]module[:attribute]``.

    Also returns the names of the components a module without ``__all__``
    imports from elsewhere, which it does not offer, and the library's namespace.
    """
    _, spec = split_library(name)
    module_name, _, attribute = spec.partition(":")
    if not module_name or (":" in spec and not attribute):
        raise ComponentLibraryError(
            f"Component library {name!r} is not a module name or 'module:attribute'."
        )
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise ComponentLibraryError(
            f"Cannot import component library {module_name!r}: {type(exc).__name__}: {exc}"
        ) from exc
    try:
        namespace = library_namespace(name, module)
    except NamespaceError as exc:
        raise ComponentLibraryError(str(exc)) from None
    if not attribute:
        if hasattr(module, LIBRARY_ATTRIBUTE):
            return getattr(module, LIBRARY_ATTRIBUTE), [], namespace
        names = getattr(module, "__all__", None)
        own_only = names is None
        if own_only:
            names = [n for n in vars(module) if not n.startswith("_")]
        components, imported = [], []
        for attr in names:
            obj = getattr(module, attr, None)
            if not PanelAppMetadata.from_app(obj).component or any(obj is c for c in components):
                continue
            defined_in = getattr(obj, "__module__", None) or ""
            if own_only and not (
                defined_in == module_name or defined_in.startswith(f"{module_name}.")
            ):
                imported.append(attr)
                continue
            components.append(obj)
        return components, imported, namespace
    obj = module
    for part in attribute.split("."):
        try:
            obj = getattr(obj, part)
        except AttributeError:
            raise ComponentLibraryError(
                f"Component library {name!r}: {module_name!r} has no attribute {attribute!r}."
            ) from None
    return obj, [], namespace


def library_components(name: str) -> dict[str, RegistryEntry]:
    """Return the components a library offers, keyed by component id.

    *name* is an importable module, or ``module:attribute`` naming a mapping
    of component id to component, a list of components or a single one. A
    module offers what its ``__flowdash_components__`` attribute holds, in
    any of those forms, and otherwise every object it exports that
    ``@register`` marks as a component: those named in its ``__all__``, or
    without one, its public names defined in the module or its submodules.
    Only components are taken: a library adds no pages. Every object a
    library names must carry ``@register`` metadata. The entries are in the
    library's namespace: a ``namespace=`` prefix of *name*, else the
    module's ``__flowdash_namespace__``, else its top-level package.

    Raises
    ------
    ComponentLibraryError
        If *name* does not import, names an object without ``@register``
        metadata, gives two components one id, or names nothing that holds
        a component.
    """
    obj, imported, namespace = _library_object(name)
    try:
        entries = normalize_components(obj, unique=True)
    except (TypeError, ValueError) as exc:
        raise ComponentLibraryError(f"Component library {name!r}: {exc}") from exc
    components = {}
    for app_id, entry in entries.items():
        if entry.app is not None and not PanelAppMetadata.is_registered(entry.app):
            raise ComponentLibraryError(
                f"Component library {name!r} offers {entry.name!r} as '{app_id}', but it "
                "has no @register metadata. Decorate it with @register(component=True)."
            )
        if not entry.metadata.component:
            continue
        metadata = entry.metadata
        if metadata.page:
            metadata = dataclasses.replace(metadata, page=False)
        components[app_id] = dataclasses.replace(entry, metadata=metadata, namespace=namespace)
    if not components and imported:
        verb, pronoun = ("is", "it") if len(imported) == 1 else ("are", "them")
        raise ComponentLibraryError(
            f"Component library {name!r} holds no FlowDash components of its own: "
            f"{', '.join(imported)} {verb} imported from other modules, which a module "
            f"without __all__ does not offer. List {pronoun} in its __all__ or "
            f"{LIBRARY_ATTRIBUTE} to offer {pronoun}."
        )
    if not components:
        raise ComponentLibraryError(
            f"Component library {name!r} holds no FlowDash components. Name a module that "
            f"defines {LIBRARY_ATTRIBUTE} or exports @register(component=True) objects, or "
            "'module:attribute' for a mapping, list or single component."
        )
    return components


def _already(owner: str) -> str:
    """Turn ``"the project offers"`` into ``"the project already offers"``."""
    subject, _, verb = owner.rpartition(" ")
    return f"{subject} already {verb}"


def merge_libraries(
    registry: Mapping[str, RegistryEntry],
    names: Iterable[str],
    *,
    default_namespace: str | None = None,
) -> Mapping[str, RegistryEntry]:
    """Return *registry* with the components of each library in *names* added, as a view.

    Each library's components are in its namespace (see
    :func:`library_components`), after the namespaces of *registry* in
    resolution order, so a library may offer an id the project or another
    library offers too: the plain id resolves to the first, the others are
    named by their qualified ids. Within a namespace an id that is already
    taken raises instead of letting one component replace another:
    dashboards store component ids, so either choice would silently change
    what saved dashboards load. The same holds for the former ids a
    component declares with ``aliases``. A library may share its namespace
    with another library or with the components given in code, not with a
    project directory. Adding a library whose components are already in
    *registry* is a no-op, so a registry can be merged again safely.

    Raises
    ------
    ComponentLibraryError
        If a library cannot be used (see :func:`library_components`), its
        namespace is a project directory's, or an id collides.
    """
    names = list(names)
    if not names:
        return registry
    view = as_view(registry, default_namespace)
    components = ComponentSet()
    for namespace, (origin, exclusive) in view.sources.items():
        components.claim(namespace, origin, exclusive=exclusive)
    owners: dict[str, str] = {}
    former: dict[str, str] = {}
    for entry in view.values():
        components.add(entry.namespace, [entry])
        owners[entry.qualified_id] = "the project offers"
        for alias in entry.metadata.aliases:
            former.setdefault(qualify(entry.namespace, alias), entry.app_id)
    order = view.namespaces
    for name in names:
        offered = library_components(name)
        namespace = next(iter(offered.values())).namespace
        try:
            components.claim(namespace, f"component library {name!r}", exclusive=False)
        except NamespaceError as exc:
            raise ComponentLibraryError(str(exc)) from None
        if namespace not in order:
            order.append(namespace)
        for app_id, entry in offered.items():
            qualified = qualify(namespace, app_id)
            existing = components.entries.get(qualified)
            if existing is not None and _same_component(existing, entry):
                continue
            if qualified in owners:
                raise ComponentLibraryError(
                    f"Component library {name!r} offers '{app_id}', which "
                    f"{_already(owners[qualified])} in the namespace {namespace!r}. Component "
                    "ids must be unique within a namespace; give the library another namespace "
                    "with 'name=module', or its components other ids with a mapping, e.g. "
                    "'module:COMPONENTS'."
                )
            if qualified in former:
                raise ComponentLibraryError(
                    f"Component library {name!r} offers '{app_id}', which is a former id "
                    f"of '{former[qualified]}'. Give the library's component another id."
                )
            for alias in entry.metadata.aliases:
                key = qualify(namespace, alias)
                if key in owners:
                    clash = f"an id {_already(owners[key])}"
                elif key in former:
                    clash = f"already a former id of '{former[key]}'"
                else:
                    continue
                raise ComponentLibraryError(
                    f"Component library {name!r} declares '{alias}' as a former id of "
                    f"'{app_id}', but it is {clash}."
                )
            owners[qualified] = f"library {name!r} offers"
            components.add(namespace, [entry])
            for alias in entry.metadata.aliases:
                former[qualify(namespace, alias)] = app_id
    return components.view(order)
