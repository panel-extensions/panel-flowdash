"""Deprecated names and paths, each kept until :data:`REMOVAL_VERSION` with a warning."""

from __future__ import annotations

import warnings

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
