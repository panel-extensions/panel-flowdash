"""Resolve former component ids and edge ports in stored and imported graphs."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from threading import Lock
from weakref import WeakKeyDictionary

from panel_flowdash.asset_store import (
    AssetConflictError,
    AssetEdge,
    AssetModel,
    AssetStore,
    BaseAssetStore,
)
from panel_flowdash.component_spec import (
    ComponentSpec,
    InputPort,
    build_component_spec,
    declared_port_aliases,
)
from panel_flowdash.dataflow_engine import connection_type
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.port_types import ANY, normalize_port_type
from panel_flowdash.registry import RegistryEntry

logger = logging.getLogger("panel_flowdash")

_file_migrations: dict[tuple[type, Path], _Migration] = {}
_store_migrations: WeakKeyDictionary = WeakKeyDictionary()


def component_aliases(components: Mapping[str, RegistryEntry | ComponentSpec]) -> dict[str, str]:
    """Prefer registered ids over aliases, then the first claimant in registry order."""
    aliases: dict[str, str] = {}
    for cid, component in components.items():
        metadata = component.metadata if isinstance(component, RegistryEntry) else component
        for alias in metadata.aliases:
            if alias in components:
                continue
            owner = aliases.setdefault(alias, cid)
            if owner != cid:
                logger.warning(
                    "Component alias '%s' is claimed by both '%s' and '%s'; using '%s'.",
                    alias,
                    owner,
                    cid,
                    owner,
                )
    return aliases


def form_transform(form: str, target: InputPort | None, transform: list[dict] | None):
    """Keep the former output type for untyped inputs. Typed inputs convert themselves."""
    if target is not None and normalize_port_type(connection_type(target)) in (None, ANY):
        return [{"op": "as", "type": form}]
    return transform


def resolve_edge(
    edge: AssetEdge, source: ComponentSpec | None, target: ComponentSpec | None
) -> AssetEdge:
    """Resolve each endpoint against its own component, preserving any output conversion."""
    source_port = source.resolve_name(edge.source_port) if source else edge.source_port
    target_port = target.resolve_name(edge.target_port) if target else edge.target_port
    if (source_port, target_port) == (edge.source_port, edge.target_port):
        return edge
    transform = edge.transform
    form = source.output_form(edge.source_port) if source else None
    if form and not transform:
        port = next((p for p in target.inputs if p.name == target_port), None) if target else None
        if port is None:
            # Keep the form until the missing input's type is known.
            source_port = edge.source_port
        else:
            transform = form_transform(form, port, transform)
    return replace(edge, source_port=source_port, target_port=target_port, transform=transform)


def _migration_for(store: BaseAssetStore) -> _Migration:
    # Embedded editors may reopen the same file in every session.
    path = None
    if isinstance(store, AssetStore) and store._db_path not in ("", ":memory:"):
        path = Path(store._db_path)
    elif isinstance(store, JSONFolderAssetStore):
        path = store.path
    try:
        if path is not None:
            return _file_migrations.setdefault((type(store), path.resolve()), _Migration())
        # SQLAssetStore shares a Database per URL and table prefix. Don't retain
        # session-local stores or conflate independent in-memory databases.
        return _store_migrations.setdefault(getattr(store, "db", store), _Migration())
    except (OSError, TypeError):
        # A custom store may not support weak references or hashing.
        return _Migration()


class _Migration:
    def __init__(self):
        self.lock = Lock()
        self.signature: tuple | None = None


class ComponentAliases:
    """The aliases declared by the libraries and project available to an app."""

    def __init__(self, entries: Mapping[str, RegistryEntry]):
        self.entries = {cid: entry for cid, entry in entries.items() if entry.metadata.component}
        self.ids = component_aliases(self.entries)
        self.ports = {
            cid: ports
            for cid, entry in self.entries.items()
            if (ports := declared_port_aliases(entry))
        }

    def _spec(self, cid: str | None) -> ComponentSpec | None:
        if cid is None or cid not in self.entries:
            return None
        entry = self.entries[cid]
        entry.load()
        return build_component_spec(entry)

    def resolve(self, model: AssetModel) -> AssetModel:
        """Copy only changed nodes and edges. Store listings can return shared models."""
        nodes = model.nodes()
        original_edges = model.all_edges()
        items = [
            replace(item, component_id=self.ids[item.component_id])
            if item.component_id in self.ids
            else item
            for item in nodes
        ]
        ids = {item.instance_id: item.component_id for item in items}
        edges = []
        for edge in original_edges:
            source, target = ids.get(edge.source), ids.get(edge.target)
            # Don't import lazy project modules just to inspect unrelated edges.
            output = self.ports.get(source, {}).get(edge.source_port)
            renamed = edge.target_port in self.ports.get(target, {})
            if not output and not renamed:
                edges.append(edge)
                continue
            edges.append(
                resolve_edge(
                    edge,
                    self._spec(source) if output else None,
                    self._spec(target) if renamed or isinstance(output, tuple) else None,
                )
            )
        if items == nodes and edges == original_edges:
            return model
        updated = replace(model)
        updated.replace_nodes(items, edges)
        return updated

    def migrate(self, store: BaseAssetStore) -> None:
        """Scan once per store and alias set, not once per browser session."""
        if not (self.ids or self.ports) or getattr(store, "read_only", False):
            return
        signature = (self.ids, self.ports)
        migration = _migration_for(store)
        with migration.lock:
            if migration.signature == signature:
                return
            try:
                models = store.all_assets()
            except Exception:
                logger.exception("Could not list assets for component alias migration")
                return
            self._migrate_assets(store, models)
            migration.signature = signature

    def _migrate_assets(self, store: BaseAssetStore, models: list[AssetModel]) -> None:
        count = denied = 0
        # Save oldest first to preserve relative order where timestamps are precise enough.
        for model in reversed(models):
            try:
                updated = self.resolve(model)
                if updated is not model:
                    store.save_asset(updated)
                    count += 1
            except AssetConflictError:
                # Another writer saved a newer revision. Never overwrite it.
                continue
            except PermissionError:
                denied += 1
            except Exception:
                logger.exception("Could not migrate component aliases in asset %r", model.asset_id)
        if denied:
            logger.warning("Skipped alias migration for %d assets: permission denied", denied)
        logger.info("Migrated component aliases in %d assets", count)
