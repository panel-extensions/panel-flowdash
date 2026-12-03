"""Deprecated: the stores moved to :mod:`panel_flowdash.asset_store`."""

from __future__ import annotations

import importlib
from typing import Any

from panel_flowdash._deprecated import RENAMED_CLASSES, warn_renamed

_OLD_NAMES = {old: new for new, old in RENAMED_CLASSES.items() if new != "JSONFolderAssetStore"}


def __getattr__(name: str) -> Any:
    store = importlib.import_module("panel_flowdash.asset_store")
    new = _OLD_NAMES.get(name, name)
    if not hasattr(store, new):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    warn_renamed(f"panel_flowdash.dashboard_store.{name}", f"panel_flowdash.asset_store.{new}")
    return getattr(store, new)
