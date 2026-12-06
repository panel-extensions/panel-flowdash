"""Deprecated names and paths, each kept until :data:`REMOVAL_VERSION` with a warning."""

from __future__ import annotations

import functools
import importlib
import inspect
import warnings
from collections.abc import Callable
from typing import Any

#: Old public class names, by the new name in the same module.
RENAMED_CLASSES = {
    "AssetModel": "DashboardModel",
    "AssetItem": "DashboardItem",
    "AssetEdge": "DashboardEdge",
    "AssetTurn": "DashboardTurn",
    "BaseAssetStore": "BaseDashboardStore",
    "AssetStore": "DashboardStore",
    "MemoryAssetStore": "MemoryDashboardStore",
    "JSONFolderAssetStore": "JSONFolderDashboardStore",
    "AssetStoreError": "DashboardStoreError",
    "AssetConflictError": "DashboardConflictError",
}

#: Old store method names and the new ones they call.
RENAMED_METHODS = {
    "save_dashboard": "save_asset",
    "load_dashboard": "load_asset",
    "all_dashboards": "all_assets",
    "_all_dashboards": "_all_assets",
    "list_dashboards": "list_assets",
    "create_dashboard": "create_asset",
    "delete_dashboard": "delete_asset",
    "rename_dashboard": "rename_asset",
}


#: The release that removes every deprecated name and path in this module's care.
REMOVAL_VERSION = "0.2.0"

# What has warned in this process, so each deprecated name warns only once.
_WARNED: set[tuple[type[Warning], str]] = set()


def reset_warnings() -> None:
    """Let every deprecated name warn again, for test suites asserting on these warnings."""
    _WARNED.clear()


def warn_deprecated(
    old: str,
    new: str,
    *,
    category: type[Warning] = DeprecationWarning,
    stacklevel: int = 3,
) -> None:
    """Warn, once per process, that *old* goes in :data:`REMOVAL_VERSION` and *new* replaces it.

    Python API names warn with ``DeprecationWarning``; routes, settings and
    files that operators and users see warn with ``FutureWarning``.
    """
    key = (category, old)
    if key in _WARNED:
        return
    _WARNED.add(key)
    warnings.warn(
        f"{old} is deprecated and will be removed in panel-flowdash {REMOVAL_VERSION}; "
        f"use {new} instead.",
        category,
        stacklevel=stacklevel,
    )


def warn_renamed(old: str, new: str, stacklevel: int = 3) -> None:
    warn_deprecated(old, new, stacklevel=stacklevel + 1)


def renamed_kwarg(
    kwargs: dict[str, Any],
    old: str = "dashboard_id",
    new: str = "asset_id",
    *,
    where: str = "",
) -> None:
    """Move a deprecated keyword argument *old* of *where* in *kwargs* to *new*, warning once."""
    if old not in kwargs:
        return
    if new in kwargs:
        raise TypeError(f"Pass {new} only; {old} is its deprecated name.")
    of = f" of {where}" if where else ""
    warn_renamed(f"The {old} argument{of}", new, stacklevel=4)
    kwargs[new] = kwargs.pop(old)


def accepts_old_keyword(old: str, new: str) -> Callable[[Callable], Callable]:
    """Return a decorator letting a function taking *new* also accept the deprecated keyword *old*."""

    def decorate(func: Callable) -> Callable:
        if old in getattr(func, "_flowdash_keywords", ()):
            return func

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if old in kwargs:
                renamed_kwarg(kwargs, old, new, where=func.__qualname__)
            return func(*args, **kwargs)

        wrapper._flowdash_keywords = (*getattr(func, "_flowdash_keywords", ()), old)  # type: ignore[attr-defined]
        return wrapper

    return decorate


accepts_dashboard_id = accepts_old_keyword("dashboard_id", "asset_id")


def module_getattr(module: str, names: dict[str, str]) -> Callable[[str], Any]:
    """Return a module ``__getattr__`` resolving deprecated *names* (old to new) with a warning."""

    def __getattr__(name: str) -> Any:
        if name in names:
            new = names[name]
            warn_renamed(f"{module}.{name}", f"{module}.{new}")
            return getattr(importlib.import_module(module), new)
        raise AttributeError(f"module {module!r} has no attribute {name!r}")

    return __getattr__


def old_names(module_globals: dict[str, Any]) -> dict[str, str]:
    """Return the deprecated class names a module keeps, old to new, for its own new classes."""
    return {old: new for new, old in RENAMED_CLASSES.items() if new in module_globals}


def add_legacy_methods(cls: type) -> None:
    """Keep a store class working with the method names stores had before the rename.

    Every public method taking ``asset_id`` also accepts the deprecated
    ``dashboard_id=`` keyword. A subclass written against the old names overrides, say, ``save_dashboard``:
    its override then also serves as ``save_asset``, which the app calls. For
    each new method the class implements itself, the old name is kept as a
    deprecated alias calling it.
    """
    own = cls.__dict__
    for name, value in list(own.items()):
        if (
            not name.startswith("_")
            and inspect.isfunction(value)
            and "asset_id" in inspect.signature(value).parameters
        ):
            setattr(cls, name, accepts_dashboard_id(value))
    for old, new in RENAMED_METHODS.items():
        if old in own and not getattr(own[old], "_flowdash_alias", False) and new not in own:
            warn_renamed(f"{cls.__qualname__}.{old}", new, stacklevel=4)
            setattr(cls, new, _legacy_override(own[old]))
    for old, new in RENAMED_METHODS.items():
        if new in own and old not in own and not getattr(own[new], "_flowdash_legacy", False):
            setattr(cls, old, _alias(old, new, own[new]))


def _legacy_override(func: Callable) -> Callable:
    @functools.wraps(func)
    def method(self, *args, **kwargs):
        return func(self, *args, **kwargs)

    method._flowdash_legacy = True  # type: ignore[attr-defined]
    method.__isabstractmethod__ = False  # type: ignore[attr-defined]
    return method


def _alias(old: str, new: str, impl: Callable) -> Callable:
    def method(self, *args, **kwargs):
        warn_renamed(f"{type(self).__name__}.{old}", new)
        renamed_kwarg(kwargs, where=f"{type(self).__name__}.{old}")
        current = getattr(type(self), new)
        # A subclass that overrides the old name reaches here through super(),
        # so call this class's own implementation rather than its override.
        if getattr(current, "_flowdash_legacy", False):
            return impl(self, *args, **kwargs)
        return current(self, *args, **kwargs)

    method.__name__ = method.__qualname__ = old
    method.__doc__ = f"Deprecated alias of :meth:`{new}`."
    method._flowdash_alias = True  # type: ignore[attr-defined]
    return method
