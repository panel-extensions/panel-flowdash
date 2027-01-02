"""Persistence for dashboard graphs, backed by SQLite or an in-memory dict."""

from __future__ import annotations

import collections
import contextvars
import copy
import functools
import hashlib
import inspect
import json
import logging
import os
import random
import re
import sqlite3
import threading
import time
import uuid
import weakref
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from panel_flowdash._deprecated import warn_deprecated
from panel_flowdash.auth import Identity, Permission, can_administer, can_edit, is_authorized
from panel_flowdash.groups import DashboardGroup, decode_groups
from panel_flowdash.parameters import DashboardParameter, decode_parameters

if TYPE_CHECKING:
    from panel_flowdash.component_spec import ComponentSpec
    from panel_flowdash.turns import AssetTurn

logger = logging.getLogger(__name__)

#: The SQLite database ``flowdash serve`` keeps in the project folder unless told otherwise.
DEFAULT_DB_NAME = "assets.db"

#: The database name ``flowdash serve`` used before dashboards became assets; a
#: project folder that has one keeps using it.
LEGACY_DB_NAME = "dashboards.db"

# The ids `BaseAssetStore.create_asset` makes.
_RANDOM_ID = re.compile(r"[0-9a-f]{12}")

# Titles already warned about as ambiguous, so a home page visit does not log each time.
_AMBIGUOUS_TITLES: set[str] = set()

# The version of :class:`AssetModel` this release writes. Version 3 is the
# last released one; version 4 adds turns, node origins, parameters, groups,
# the report and global filters, which older models load without. Changes made before a release
# that ships them do not bump it: development builds wrote some version 4
# models as 5.
MODEL_VERSION = 4

# What decoding a stored dashboard raises when its data is malformed. Deeply
# nested JSON overflows the decoder with a RecursionError.
MALFORMED_ERRORS = (KeyError, TypeError, ValueError, AttributeError, RecursionError)


def decode_settings(value: Any, *, _copy: bool = True) -> dict[str, Any]:
    """Return a private copy of stored dashboard settings, which may be missing (None).

    Raises TypeError unless they are a mapping with string keys. Settings are
    optional, so the stores catch this and drop just the settings, with a
    warning, rather than skipping the whole dashboard.
    """
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise TypeError(f"settings must be a mapping, not {type(value).__name__}")
    if not value:
        return {}
    return copy.deepcopy(value) if _copy else value


DASHBOARD_KIND = "dashboard"
CHAT_KIND = "chat"
REPORT_KIND = "report"
KINDS = (DASHBOARD_KIND, CHAT_KIND, REPORT_KIND)

#: The largest dashboard file, a JSON export or the YAML format, an import reads.
MAX_DASHBOARD_FILE_BYTES = 10_000_000


def blank_report() -> dict[str, Any]:
    """Return the document a new report starts with: no blocks."""
    return {"blocks": []}


def decode_kind(value: Any) -> str:
    """Return the stored *value* as a dashboard kind; missing reads as a dashboard."""
    if value is None:
        return DASHBOARD_KIND
    if value not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, not {value!r}")
    return value


def decode_source(value: Any) -> str | None:
    """Return a stored source asset id, or None when it is missing or not a string."""
    return value if isinstance(value, str) and value else None


def _of_kind(models: list[AssetModel], kind: str | None) -> list[AssetModel]:
    return models if kind is None else [m for m in models if m.kind == kind]


def initial_permission(user_id: str, kind: str) -> Permission:
    """Return the permission a new dashboard of *kind* starts with.

    A chat starts allowed to its owner alone, so a store that drops ``kind``
    turns it into a dashboard only its owner may open rather than one
    everybody may.
    """
    return Permission(allow_users=frozenset({user_id})) if kind == CHAT_KIND else Permission()


def may_view(dashboard: AssetModel, identity: Identity, *, default_allow: bool = True) -> bool:
    """Whether *identity* may open *dashboard*.

    A chat is private to its owner: no sharing rule or default grants it to
    anyone else. Other dashboards follow their permission, see
    :func:`~panel_flowdash.auth.is_authorized`.
    """
    if dashboard.kind == CHAT_KIND:
        return dashboard.owner in identity.user_names
    return is_authorized(
        dashboard.permission, identity, default_allow=default_allow, owner=dashboard.owner
    )


class AssetStoreError(Exception):
    """A store refused an operation for a reason the user should see.

    Raise it from a :class:`BaseAssetStore` method to reject a request, for
    example a duplicate title, a name the backend cannot store or a missing
    permission. The app shows the message to the user as written and leaves
    its state unchanged, so phrase it for an end user. Any other exception is
    treated as a bug or an infrastructure failure and is logged with its
    traceback.
    """


class NewerModelError(AssetStoreError):
    """A model was saved by a newer FlowDash than this release, so it is not rewritten."""


class AssetConflictError(AssetStoreError):
    """A save was refused because the dashboard changed since it was loaded.

    Raised by :meth:`BaseAssetStore.save_asset` when the stored
    revision differs from the revision the saved model was loaded at, that is
    when another session saved the dashboard in the meantime.

    Attributes
    ----------
    asset_id
        The dashboard that was being saved.
    expected
        The revision the rejected model was based on.
    current
        The revision now stored.
    """

    def __init__(self, asset_id: str, expected: int | None, current: int | None):
        self.asset_id = asset_id
        self.expected = expected
        self.current = current
        super().__init__("This dashboard was changed in another session since you opened it.")


def check_revision(dashboard: AssetModel, stored: int | None) -> int:
    """Return the revision to store *dashboard* at, given the *stored* one.

    Raises :class:`AssetConflictError` if *dashboard* was loaded at a
    revision other than the stored one. A model with no revision
    (``None``) is saved unconditionally, and *stored* is ``None`` when the
    dashboard is not stored (new, or deleted since it was loaded).
    """
    expected = dashboard.revision
    if expected is not None and stored is not None and stored != expected:
        raise AssetConflictError(dashboard.asset_id, expected, stored)
    return max(stored or 0, expected or 0) + 1


def normalize_description(value: Any) -> str:
    """Normalize a node description to a single stripped line, or ``""``."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.splitlines()).strip()


def decode_output_schema(value: Any) -> dict[str, list[dict[str, str]]]:
    """Return a clean copy of a stored ``{port: [{"name", "type"}]}`` schema mapping."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, list[dict[str, str]]] = {}
    for port, cols in value.items():
        if not isinstance(port, str) or not isinstance(cols, list):
            continue
        parsed = [
            {"name": col["name"], "type": col["type"]}
            for col in cols
            if isinstance(col, dict)
            and isinstance(col.get("name"), str)
            and isinstance(col.get("type"), str)
        ]
        if parsed:
            out[port] = parsed
    return out


def extract_frame_schema(value: Any) -> list[dict[str, str]] | None:
    """Extract ``[{"name": ..., "type": ...}]`` from a dataframe-like *value*, or None.

    Uses ``narwhals`` when available (supporting pandas, polars, pyarrow, duckdb
    and lazy frames without collecting data), falling back to ``pandas`` dtypes.
    Returns None for non-dataframe values or frames with no columns.
    """
    if value is None or isinstance(
        value, (str, bytes, bytearray, int, float, bool, dict, list, tuple, set, frozenset)
    ):
        return None
    try:
        import narwhals as nw
    except ImportError:
        nw = None
    if nw is not None:
        try:
            wrapped = nw.from_native(value, pass_through=True)
            if isinstance(wrapped, (nw.DataFrame, nw.LazyFrame)):
                schema = (
                    wrapped.collect_schema()
                    if hasattr(wrapped, "collect_schema")
                    else wrapped.schema
                )
                cols = [{"name": str(col), "type": str(dtype)} for col, dtype in schema.items()]
                return cols or None
        except Exception:
            pass
    try:
        import pandas as pd
    except ImportError:
        pd = None
    if pd is not None and isinstance(value, pd.DataFrame):
        cols = [{"name": str(col), "type": str(dtype)} for col, dtype in value.dtypes.items()]
        return cols or None
    return None


#: Fixed namespace for deriving deterministic node uids when loading nodes saved
#: without one: ``uuid5(NODE_UID_NAMESPACE, f"{asset_id}\0{instance_id}")``.
NODE_UID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://panel-flowdash.holoviz.org/node-uid")


def default_node_uid(asset_id: str, instance_id: str) -> str:
    """Return the deterministic fallback uid for *instance_id* inside *asset_id*."""
    return str(uuid.uuid5(NODE_UID_NAMESPACE, f"{asset_id}\x00{instance_id}"))


def new_node_uid() -> str:
    """Return a fresh globally unique node uid (UUIDv4)."""
    return str(uuid.uuid4())


def _decode_copied_from(value: Any) -> dict[str, str] | None:
    """Return a validated ``{"asset": ..., "uid": ...}`` copy-provenance dict, or None."""
    if value is None:
        return None
    if (
        isinstance(value, dict)
        and isinstance(value.get("asset"), str)
        and value["asset"]
        and isinstance(value.get("uid"), str)
        and value["uid"]
    ):
        return {"asset": value["asset"], "uid": value["uid"]}
    return None


@dataclass
class AssetItem:
    """A component instance on the dashboard.

    x, y store the ReactFlow node canvas position.
    Grid layout (widths, heights, visibility) lives in AssetModel.tile_layout.
    origin is the id of the turn that created the item, see AssetModel.turns.
    inputs holds literal values of unconnected inputs, by port; a connection wins over them.
    description is an optional one-line description of what the node computes or shows.
    output_schema caches ``{port: [{"name", "type"}]}`` for dataframe-like outputs after a run.
    uid is a globally unique, stable id per node (uuid4 for new nodes, deterministic
    uuid5 on load for nodes persisted without one).
    copied_from records ``{"asset": asset_id, "uid": uid}`` when copied from another node.
    """

    instance_id: str
    component_id: str
    x: float = 0
    y: float = 0
    config: dict[str, Any] = field(default_factory=dict)
    origin: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    preview_output: str | None = None
    collapsed: bool = False
    description: str = ""
    output_schema: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    uid: str = field(default_factory=new_node_uid)
    copied_from: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "instance_id": self.instance_id,
            "component_id": self.component_id,
            "x": self.x,
            "y": self.y,
            "config": self.config,
        }
        if self.uid:
            data["uid"] = self.uid
        if self.copied_from is not None:
            data["copied_from"] = copy.deepcopy(self.copied_from)
        if self.origin is not None:
            data["origin"] = self.origin
        if self.inputs:
            data["inputs"] = copy.deepcopy(self.inputs)
        if self.preview_output is not None:
            data["preview_output"] = self.preview_output
        if self.collapsed:
            data["collapsed"] = True
        if self.description:
            data["description"] = self.description
        if self.output_schema:
            data["output_schema"] = copy.deepcopy(self.output_schema)
        return data

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], *, asset_id: str | None = None, _copy: bool = True
    ) -> AssetItem:
        origin = data.get("origin")
        inputs = data.get("inputs")
        if inputs is not None and (
            not isinstance(inputs, dict) or not all(isinstance(k, str) for k in inputs)
        ):
            raise TypeError(f"inputs must be a mapping, not {type(inputs).__name__}")
        preview_output = data.get("preview_output")
        collapsed = data.get("collapsed", False)
        instance_id = data["instance_id"]
        raw_uid = data.get("uid")
        if isinstance(raw_uid, str) and raw_uid:
            uid = raw_uid
        elif asset_id is not None:
            uid = default_node_uid(asset_id, instance_id)
        else:
            uid = new_node_uid()
        return cls(
            instance_id=instance_id,
            component_id=data["component_id"],
            x=data.get("x", 0),
            y=data.get("y", 0),
            config=data.get("config", {}),
            origin=origin if isinstance(origin, str) else None,
            inputs=(copy.deepcopy(inputs) if _copy else inputs) if inputs else {},
            preview_output=(
                preview_output if isinstance(preview_output, str) and preview_output else None
            ),
            collapsed=collapsed if isinstance(collapsed, bool) else False,
            description=normalize_description(data.get("description")),
            output_schema=decode_output_schema(data.get("output_schema")),
            uid=uid,
            copied_from=_decode_copied_from(data.get("copied_from")),
        )


@dataclass
class AssetEdge:
    """A connection between two component ports, with the transform steps it applies."""

    source: str
    source_port: str
    target: str
    target_port: str
    transform: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source": self.source,
            "source_port": self.source_port,
            "target": self.target,
            "target_port": self.target_port,
        }
        if self.transform:
            data["transform"] = copy.deepcopy(self.transform)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, _copy: bool = True) -> AssetEdge:
        transform = data.get("transform")
        return cls(
            source=data["source"],
            source_port=data["source_port"],
            target=data["target"],
            target_port=data["target_port"],
            transform=(copy.deepcopy(transform) if _copy else transform) if transform else [],
        )


def legacy_selection_edge(
    target: ComponentSpec | str | None, source_port: str | None, target_port: str | None
) -> bool:
    """Identify saved view links now supplied by the default selection group."""
    if source_port != "selection" or target_port != "filter_selection":
        return False
    if isinstance(target, str):
        # AssetModel has no registry. Leave custom components for the editor to resolve.
        return target in (
            "Views/VegaLite",
            "Views/Table",
            "Views/Grid",
            "Views/DeckGL",
            "Views/Perspective",
            "Views/GraphicWalker",
        )
    if target is None or "view" not in target.tags:
        return False
    port = target.resolve_name(target_port)
    return not any(p.name == port for p in target.inputs)


@dataclass
class AssetModel:
    """A persisted dashboard: nodes + edges + tile layout, and the turns that made them."""

    asset_id: str
    user_id: str
    title: str
    version: int = MODEL_VERSION
    items: list[AssetItem] = field(default_factory=list)
    edges: list[AssetEdge] = field(default_factory=list)
    tile_layout: list[dict[str, Any]] = field(default_factory=list)
    breakpoints: list[int] = field(default_factory=list)
    responsive_layouts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Container width the tile layout was authored at; narrower screens derive from it.
    reference_width: int | None = None
    permission: Permission = field(default_factory=Permission)
    # Dashboard-wide values, keyed by the parameter names of the editor's settings object.
    settings: dict[str, Any] = field(default_factory=dict)
    # The requests to the agent and batches of manual edits that changed the
    # dashboard, oldest first; each item's `origin` names one of them.
    turns: list[AssetTurn] = field(default_factory=list)
    # The config fields the dashboard can be run with, by name; each names an
    # item by instance id, see panel_flowdash.parameters.
    parameters: dict[str, DashboardParameter] = field(default_factory=dict)
    # Nodes framed together on the canvas, see panel_flowdash.groups.
    groups: list[DashboardGroup] = field(default_factory=list)
    # The dashboard read as a document, nodes by instance id, see
    # panel_flowdash.report; None reads as the report derived from the layout.
    report: dict[str, Any] | None = None
    # The dashboard's global filters, views they exclude by instance id, see
    # panel_flowdash.global_filters.
    filters: list[dict[str, Any]] = field(default_factory=list)
    # Bumped by the store on every save; None saves without a conflict check.
    revision: int | None = None
    # When the store first created the dashboard (UTC), filled in by the store
    # on load. Not part of the dashboard's content, so not serialized or compared.
    created_at: datetime | None = field(default=None, compare=False)
    # When the store last wrote the dashboard (UTC), filled in by the store on
    # load. Not part of the dashboard's content, so not serialized or compared.
    updated_at: datetime | None = field(default=None, compare=False)
    # DASHBOARD_KIND, CHAT_KIND for a chat (kept out of dashboard listings and
    # private to its owner, see `may_view`) or REPORT_KIND for a standalone
    # report, which is its graph and its report document, with no tile layout.
    kind: str = DASHBOARD_KIND
    # The asset this one was made from, e.g. the dashboard a standalone report
    # was cloned from; a link back only, nothing is shared with it.
    source: str | None = None
    selections: list[dict[str, Any]] = field(default_factory=list)
    # Store-only identity and optimistic checks, never part of a portable graph.
    _creation_id: str | None = field(default=None, compare=False, repr=False)
    _expected_metadata: tuple | None = field(default=None, compare=False, repr=False)

    def _metadata(self):
        return self.user_id, self.title, self.permission, self._creation_id

    def _check_metadata(self, metadata):
        if self._expected_metadata is not None and self._expected_metadata != (metadata or ()):
            raise AssetConflictError(self.asset_id, self.revision, self.revision)

    def __post_init__(self) -> None:  # noqa: D105
        if any(edge.target_port == "filter_selection" for edge in self.edges):
            components = {item.instance_id: item.component_id for item in self.items}
            self.edges = [
                edge
                for edge in self.edges
                if not legacy_selection_edge(
                    components.get(edge.target, ""), edge.source_port, edge.target_port
                )
            ]
        for item in self.items:
            if not item.uid:
                item.uid = default_node_uid(self.asset_id, item.instance_id)

    @property
    def dashboard_id(self) -> str:
        """Deprecated alias of :attr:`asset_id`."""
        warn_deprecated("AssetModel.dashboard_id", "asset_id")
        return self.asset_id

    @property
    def owner(self) -> str:
        """The owner principal: the creating user, unless an admin gave it to someone else."""
        return self.user_id

    def protected_turns(self) -> list[AssetTurn]:
        """Return chat markers in stored order, including ones no host recognizes."""
        if self.kind != CHAT_KIND:
            return []
        return [turn for turn in self.turns if turn.protected is not None]

    def nodes(self) -> list[AssetItem]:
        """Return a shallow list of this model's nodes, in stored order."""
        return list(self.items)

    def node(self, instance_id: str) -> AssetItem | None:
        """Return the node with *instance_id*, or None if it is not present."""
        return next((item for item in self.items if item.instance_id == instance_id), None)

    def node_by_uid(self, uid: str) -> AssetItem | None:
        """Return the node with globally unique *uid*, or None if it is not present."""
        return next((item for item in self.items if item.uid == uid), None)

    def all_edges(self) -> list[AssetEdge]:
        """Return a shallow list of this model's edges, in stored order."""
        return list(self.edges)

    def edges_into(self, instance_id: str) -> list[AssetEdge]:
        """Return every edge whose target is *instance_id*, in stored order."""
        return [edge for edge in self.edges if edge.target == instance_id]

    def edges_from(self, instance_id: str) -> list[AssetEdge]:
        """Return every edge whose source is *instance_id*, in stored order."""
        return [edge for edge in self.edges if edge.source == instance_id]

    def upstream(self, ids: str | Iterable[str]) -> set[str]:
        """Return *ids* and every node of this model that feeds one of them, directly or not."""
        sources: dict[str, set[str]] = {}
        for edge in self.edges:
            sources.setdefault(edge.target, set()).add(edge.source)
        found = {ids} if isinstance(ids, str) else set(ids)
        pending = list(found)
        while pending:
            for source in sources.get(pending.pop(), ()):
                if source not in found:
                    found.add(source)
                    pending.append(source)
        return found

    def downstream(self, ids: str | Iterable[str]) -> set[str]:
        """Return *ids* and every node of this model fed by them, directly or not."""
        targets: dict[str, set[str]] = {}
        for edge in self.edges:
            targets.setdefault(edge.source, set()).add(edge.target)
        found = {ids} if isinstance(ids, str) else set(ids)
        pending = list(found)
        while pending:
            for target in targets.get(pending.pop(), ()):
                if target not in found:
                    found.add(target)
                    pending.append(target)
        return found

    def add_node(self, item: AssetItem) -> AssetItem:
        """Append *item* to this model's nodes, raising ValueError if its instance id already exists."""
        if self.node(item.instance_id) is not None:
            raise ValueError(
                f"Node {item.instance_id!r} already exists in model {self.asset_id!r}."
            )
        if not item.uid:
            item.uid = default_node_uid(self.asset_id, item.instance_id)
        self.items.append(item)
        return item

    def remove_node(self, instance_id: str) -> AssetItem | None:
        """Remove the node with *instance_id* and any edges touching it; return the item, or None."""
        removed: AssetItem | None = None
        kept: list[AssetItem] = []
        for item in self.items:
            if removed is None and item.instance_id == instance_id:
                removed = item
            else:
                kept.append(item)
        if removed is None:
            return None
        self.items = kept
        if not any(item.instance_id == instance_id for item in kept):
            self.edges = [
                edge
                for edge in self.edges
                if edge.source != instance_id and edge.target != instance_id
            ]
        return removed

    def replace_nodes(
        self,
        nodes: Iterable[AssetItem],
        edges: Iterable[AssetEdge] | None = None,
    ) -> None:
        """Replace this model's nodes, and optionally its edges when *edges* is given."""
        new_items = list(nodes)
        for item in new_items:
            if not item.uid:
                item.uid = default_node_uid(self.asset_id, item.instance_id)
        self.items = new_items
        if edges is not None:
            self.edges = list(edges)

    def add_edge(self, edge: AssetEdge) -> AssetEdge:
        """Append *edge* to this model's edges and return it."""
        self.edges.append(edge)
        return edge

    def remove_edge(self, source: str, source_port: str, target: str, target_port: str) -> bool:
        """Remove any edge matching *(source, source_port, target, target_port)*; return whether any was removed."""
        before = len(self.edges)
        self.edges = [
            edge
            for edge in self.edges
            if (edge.source, edge.source_port, edge.target, edge.target_port)
            != (source, source_port, target, target_port)
        ]
        return len(self.edges) < before

    def to_dict(self) -> dict[str, Any]:
        data = {
            "version": self.version,
            "asset_id": self.asset_id,
            "user_id": self.user_id,
            "title": self.title,
            "items": [item.to_dict() for item in self.items],
            "edges": [edge.to_dict() for edge in self.edges],
            "tile_layout": self.tile_layout,
            "breakpoints": self.breakpoints,
            "responsive_layouts": self.responsive_layouts,
            "reference_width": self.reference_width,
            "permission": self.permission.to_dict(),
            "settings": copy.deepcopy(self.settings),
            "turns": [turn.to_dict() for turn in self.turns],
            "parameters": {name: p.to_dict() for name, p in self.parameters.items()},
            "groups": [group.to_dict() for group in self.groups],
            "revision": self.revision,
        }
        # Left out without one, so dashboards without a report are written as before.
        if self.report is not None:
            data["report"] = copy.deepcopy(self.report)
        if self.selections:
            data["selections"] = copy.deepcopy(self.selections)
        if self.filters:
            data["filters"] = copy.deepcopy(self.filters)
        if self.kind != DASHBOARD_KIND:
            data["kind"] = self.kind
        if self.source is not None:
            data["source"] = self.source
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AssetModel:
        """Read a model from its dict, including one written before the rename with ``dashboard_id``."""
        sections = {name: decode(data.get(name), False) for name, decode in _SECTIONS.items()}
        return cls._from_dict(data, sections)

    @classmethod
    def _from_dict(cls, data: Mapping[str, Any], sections: Mapping[str, Any]) -> AssetModel:
        """Read a model from its dict, with its optional *sections* already decoded."""
        if "asset_id" not in data and "dashboard_id" in data:
            data = {**data, "asset_id": data["dashboard_id"]}
        # These are compared and hashed by every access check, so a wrong type
        # must fail here rather than in the middle of a listing.
        for key in ("asset_id", "user_id", "title"):
            if not isinstance(data[key], str):
                raise TypeError(f"{key} must be a string, not {type(data[key]).__name__}")
        return cls(
            asset_id=data["asset_id"],
            user_id=data["user_id"],
            title=data["title"],
            version=_migrated(data.get("version", 1)),
            items=[
                AssetItem.from_dict(i, asset_id=data["asset_id"]) for i in data.get("items", [])
            ],
            edges=[AssetEdge.from_dict(e) for e in data.get("edges", [])],
            tile_layout=data.get("tile_layout", []),
            breakpoints=data.get("breakpoints", []),
            responsive_layouts=data.get("responsive_layouts", {}),
            reference_width=data.get("reference_width"),
            permission=Permission.from_dict(data.get("permission")),
            revision=_decode_revision(data.get("revision")),
            kind=decode_kind(data.get("kind")),
            source=decode_source(data.get("source")),
            **sections,
        )


# The turns, report and filter decoders live in modules that import panel_agents,
# pandas and narwhals; importing them on first use keeps the store light for the CLI.
def _decode_turns(value: Any) -> Any:
    from panel_flowdash.turns import decode_turns

    return decode_turns(value)


def _decode_report(value: Any) -> Any:
    from panel_flowdash.report import decode_report

    return decode_report(value)


def _decode_filters(value: Any) -> Any:
    from panel_flowdash.global_filters import decode_filters

    return decode_filters(value)


def _check_selections(value: Any) -> Any:
    from panel_flowdash.global_filters import check_selections

    return check_selections(value)


#: The optional sections of a stored dashboard and how each is decoded. Damage
#: to one drops just that section, with a warning, not the whole dashboard.
_SECTIONS: dict[str, Callable[[Any, bool], Any]] = {
    "settings": lambda value, fresh: decode_settings(value, _copy=not fresh),
    "turns": lambda value, fresh: _decode_turns(value),
    "parameters": lambda value, fresh: decode_parameters(value, _copy=not fresh),
    "groups": lambda value, fresh: decode_groups(value),
    "report": lambda value, fresh: _decode_report(value),
    "filters": lambda value, fresh: _decode_filters(value),
    "selections": lambda value, fresh: _check_selections(value),
}
OPTIONAL_SECTIONS = tuple(_SECTIONS)
#: How SQLite stores each section's default value, which needs no parsing.
_SECTION_DEFAULTS = {
    "settings": "{}",
    "turns": "[]",
    "parameters": "{}",
    "groups": "[]",
    "report": "null",
    "filters": "[]",
    "selections": "[]",
}


def decode_sections(
    sections: Mapping[str, Any],
    warn: Callable[[str, BaseException], None],
    *,
    fresh: bool = False,
) -> dict[str, Any]:
    """Decode a stored dashboard's optional *sections*, by name, leaving out malformed ones.

    Each malformed section is reported as ``warn(name, exc)``. With *fresh*
    the values were just parsed and nothing else holds them, so they are not
    copied.
    """
    decoded = {}
    for name, value in sections.items():
        try:
            decoded[name] = _SECTIONS[name](value, fresh)
        except MALFORMED_ERRORS as exc:
            warn(name, exc)
    return decoded


def decode_model(fields: Any, warn: Callable[[str, BaseException], None]) -> AssetModel:
    """Read a model from its stored dict, dropping malformed optional sections.

    Raises one of :data:`MALFORMED_ERRORS` when a required part is malformed.
    Only once the rest of the model has decoded is each dropped section
    reported as ``warn(name, exc)``, so a skipped dashboard is logged as
    skipped rather than as missing a section.
    """
    if not isinstance(fields, dict):
        raise TypeError("Expected a JSON object.")
    optional = {name: fields[name] for name in OPTIONAL_SECTIONS if name in fields}
    dropped: list[tuple[str, BaseException]] = []
    model = AssetModel._from_dict(
        fields, decode_sections(optional, lambda name, exc: dropped.append((name, exc)))
    )
    for name, exc in dropped:
        warn(name, exc)
    return model


def _migrated(version: Any) -> int:
    """Return the model version a stored one is read as: older ones are upgraded on load."""
    if isinstance(version, bool) or not isinstance(version, int) or version <= 5:
        return MODEL_VERSION
    return version


def check_model_version(model: AssetModel, stored_version: Any = None) -> None:
    """Refuse to write *model* if a newer FlowDash stored it or the asset it replaces.

    This release reads only the fields it knows, so writing such a model back would drop
    whatever the newer release added. *stored_version* is the version of the asset
    already stored under the same id, if any.
    """
    if _migrated(model.version) > MODEL_VERSION:
        raise NewerModelError(
            f"{model.title or model.asset_id!r} was saved by a newer FlowDash (stored "
            f"model version {model.version}, this release writes {MODEL_VERSION}). Upgrade "
            "FlowDash to change it."
        )
    if _migrated(stored_version) > MODEL_VERSION:
        raise NewerModelError(
            f"The stored asset {model.asset_id!r} was saved by a newer FlowDash (stored "
            f"model version {stored_version}, this release writes {MODEL_VERSION}). Upgrade "
            "FlowDash to change it."
        )


def _parse_sqlite_time(value: Any) -> datetime | None:
    """Parse a SQLite ``datetime('now')`` value, which is UTC without an offset."""
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def _decode_comments(value: Any) -> dict[str, Any]:
    """Return a stored comments document, an empty one when it is missing or malformed."""
    try:
        document = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    return document if isinstance(document, dict) else {}


def _decode_revision(value: Any) -> int | None:
    """Return a stored revision, or None (no conflict check) if it is not an integer."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


#: The store methods that change what is derived from the stored assets, such as their lineage.
CHANGING_METHODS = (
    "save_asset",
    "delete_asset",
    "delete_asset_unless_discussed",
    "rename_asset",
    "set_owner",
)


#: How many recent changes a store remembers by asset id, so what is derived
#: from its assets can re-read just those rather than every asset.
_CHANGES_KEPT = 64
_changes_lock = threading.Lock()


def shared_store(store: BaseAssetStore) -> BaseAssetStore:
    """Return the underlying store for caches shared by all session views."""
    return getattr(store, "_shared_store", store)


def changed(store: BaseAssetStore, asset_id: str | None = None) -> None:
    """Note that *store*'s assets changed, so what is derived from them is worked out again.

    With *asset_id*, only that asset changed; without it, any may have.
    """
    store = shared_store(store)
    with _changes_lock:
        generation = getattr(store, "_lineage_generation", 0) + 1
        changes = getattr(store, "_lineage_changes", None)
        if changes is None:
            changes = store._lineage_changes = collections.deque(maxlen=_CHANGES_KEPT)
        changes.append((generation, asset_id))
        store._lineage_generation = generation


def recent_changes(store: BaseAssetStore, since: int) -> tuple[int, set[str] | None]:
    """Return *store*'s generation and the ids of the assets it changed after generation *since*.

    The ids are None when a change named no asset or is too old to be
    remembered, so every asset has to be read again.
    """
    store = shared_store(store)
    with _changes_lock:
        generation = getattr(store, "_lineage_generation", 0)
        changes = [
            (gen, asset_id)
            for gen, asset_id in getattr(store, "_lineage_changes", ())
            if gen > since
        ]
    if len(changes) != generation - since or any(asset_id is None for _, asset_id in changes):
        return generation, None
    return generation, {asset_id for _, asset_id in changes}


def _changed_id(signature: inspect.Signature, args: tuple, kwargs: dict) -> str | None:
    """Return the id of the asset a changing store method was called on, if it names one."""
    try:
        bound = signature.bind(None, *args, **kwargs).arguments
    except TypeError:
        return None
    asset_id = bound.get("asset_id")
    if asset_id is None:
        asset_id = getattr(bound.get("dashboard"), "asset_id", None)
    return asset_id if isinstance(asset_id, str) else None


def _noting_changes(method: Callable) -> Callable:
    if getattr(method, "_flowdash_notes_changes", False):
        return method
    signature = inspect.signature(method)

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        finally:
            changed(self, _changed_id(signature, args, kwargs))

    wrapper._flowdash_notes_changes = True  # type: ignore[attr-defined]
    return wrapper


#: Store methods whose results a `reading_once` block reuses: an asset by id, listings and comments.
READING_METHODS = ("_load_any", "_all_assets", "all_assets", "load_comments")

#: Store methods that write. Each one empties the reads a `reading_once` block kept, and reads
#: made while one runs (a revision check inside a save, say) always go to the store.
WRITING_METHODS = (
    *CHANGING_METHODS,
    "create_asset",
    "import_asset",
    "_restore_metadata",
    "move",
    "set_permission",
    "update_comments",
    "delete_comments",
    "append_history",
    "replace_history",
    "delete_history",
    "rewrite_history",
)


class _Reads:
    """The store reads made in one `reading_once` block, shared by the threads it hands work to."""

    def __init__(self):
        self.lock = threading.Lock()
        self.results: dict[tuple, Any] = {}
        # Keeps the stores whose reads are kept alive, so their ids in the keys stay theirs.
        self.stores: dict[int, Any] = {}
        self.writing = 0
        # Bumped by every write, so a read that overlapped one is not kept.
        self.generation = 0
        self.open = True

    def forget(self) -> None:
        self.results.clear()
        self.stores.clear()


_reads: contextvars.ContextVar[_Reads | None] = contextvars.ContextVar(
    "flowdash_store_reads", default=None
)


@contextmanager
def reading_once():
    """Reuse each store read made in the block, so loading one page reads an asset once.

    Loading a dashboard asks the store for the same asset, listing and
    comments from several places (access checks, breadcrumb, comments badge,
    related reports). Inside the block each distinct read runs once per
    store; any write through a store empties what was kept. Single assets and
    comments are handed out as private copies, listings as new lists of the
    shared, read-only models, as outside the block. Nested blocks share the
    outer one. Keep a block to one page load: what another process writes
    meanwhile is seen by the next load.
    """
    outer = _reads.get()
    if outer is not None and outer.open:
        yield
        return
    reads = _Reads()
    token = _reads.set(reads)
    try:
        yield
    finally:
        # Tasks and threads started in the block copied its context; once it
        # ends, their reads go to the store again.
        with reads.lock:
            reads.open = False
            reads.forget()
        _reads.reset(token)


def _private(value: Any) -> Any:
    if isinstance(value, AssetModel):
        return _clone_asset_model(value)
    if isinstance(value, list):
        return list(value)
    return copy.deepcopy(value)


def _reading_once(method: Callable) -> Callable:
    if getattr(method, "_flowdash_reads_once", False):
        return method
    name = method.__name__

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        reads = _reads.get()
        if reads is None or not reads.open:
            return method(self, *args, **kwargs)
        key: tuple | None = (id(self), name, args, tuple(sorted(kwargs.items())))
        try:
            hash(key)
        except TypeError:
            return method(self, *args, **kwargs)
        with reads.lock:
            if reads.writing:
                key = None
            elif key in reads.results:
                return _private(reads.results[key])
            generation = reads.generation
        result = method(self, *args, **kwargs)
        if key is not None:
            with reads.lock:
                if reads.open and not reads.writing and reads.generation == generation:
                    reads.results[key] = _private(result)
                    reads.stores[id(self)] = self
        return result

    wrapper._flowdash_reads_once = True  # type: ignore[attr-defined]
    return wrapper


def _forgetting_reads(method: Callable) -> Callable:
    if getattr(method, "_flowdash_forgets_reads", False):
        return method

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        reads = _reads.get()
        if reads is None:
            return method(self, *args, **kwargs)
        with reads.lock:
            reads.forget()
            reads.writing += 1
            reads.generation += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            with reads.lock:
                reads.writing -= 1
                reads.forget()

    wrapper._flowdash_forgets_reads = True  # type: ignore[attr-defined]
    return wrapper


def _wrap_store_methods(cls: type) -> None:
    for name in READING_METHODS:
        if name in cls.__dict__:
            setattr(cls, name, _reading_once(cls.__dict__[name]))
    for name in WRITING_METHODS:
        if name in cls.__dict__:
            setattr(cls, name, _forgetting_reads(cls.__dict__[name]))


# Guards the comments the base store keeps in memory, see `BaseAssetStore.load_comments`.
_memory_comments_lock = threading.RLock()


class BaseAssetStore(ABC):
    """The persistence interface the editor and app shell depend on.

    Subclasses implement the six storage primitives below; the access-control
    and lookup helpers are backend-independent and inherited. Implement this to
    back dashboards with something other than SQLite.

    To refuse a create, save, rename, delete or permission change, raise
    :class:`AssetStoreError` with a message for the user.

    Stores that detect concurrent edits keep a revision per dashboard: every
    save stores ``dashboard.revision + 1`` (see :func:`check_revision`), and a
    save based on an older revision than the stored one raises
    :class:`AssetConflictError`. A store that does not support revisions
    simply ignores the field and saves last-writer-wins.

    Models returned by listings may be shared with a backend cache, so callers
    treat them as read-only; single-dashboard lookups return private copies.

    Set :attr:`random_ids` to False in a store whose ids can be guessed.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Track changes made by storage backends for the lineage index."""
        super().__init_subclass__(**kwargs)
        for name in CHANGING_METHODS:
            if name in cls.__dict__:
                setattr(cls, name, _noting_changes(cls.__dict__[name]))
        _wrap_store_methods(cls)

    random_ids: bool = True
    """Whether dashboard ids are random, so only someone given a link knows one.

    The default :meth:`create_asset` makes random ids. A store whose ids
    can be guessed (derived from titles, say) sets this to False, and the app
    then answers a dashboard someone may not open exactly like a missing one,
    rather than saying it exists and who owns it. Even with random ids, an id
    a caller chose when saving (see :meth:`guessable_id`) is treated so."""

    def guessable_id(self, asset_id: str) -> bool:
        """Whether *asset_id* could be guessed rather than only learned from a link.

        Only ids of the form :meth:`create_asset` makes count as random in
        a store with :attr:`random_ids`. Any store saves whatever id a model
        carries, so one chosen by the caller, like the slug an example seeds
        its dashboards under, can be guessed. A store whose own ids look
        different overrides this.
        """
        return not self.random_ids or _RANDOM_ID.fullmatch(asset_id) is None

    def save_dashboard(self, dashboard: AssetModel) -> None:
        """Use :meth:`save_asset` instead."""
        warn_deprecated(f"{type(self).__name__}.save_dashboard", "save_asset")
        self.save_asset(dashboard)

    def delete_dashboard(self, user_id: str, asset_id: str) -> bool:
        """Use :meth:`delete_asset` instead."""
        warn_deprecated(f"{type(self).__name__}.delete_dashboard", "delete_asset")
        return self.delete_asset(user_id, asset_id)

    @abstractmethod
    def save_asset(self, dashboard: AssetModel) -> None:
        """Insert or update a dashboard.

        Stores that support revisions refuse a *dashboard* whose ``revision``
        is not the stored one with :class:`AssetConflictError`, as one
        atomic check and write, and on success set ``dashboard.revision`` to
        the stored revision. Renaming a dashboard or changing its permission
        does not change its revision.
        """

    def _restore_metadata(self, model: AssetModel) -> None:
        """Restore timestamps and legacy revision zero after a move, if supported."""
        return None

    @abstractmethod
    def _load_any(self, asset_id: str) -> AssetModel | None:
        """Load a dashboard by id regardless of owner (for access checks)."""

    @abstractmethod
    def _all_assets(self) -> list[AssetModel]:
        """Every stored dashboard, most recently updated first."""

    @abstractmethod
    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        """Delete a dashboard owned by *user_id*. Returns whether one was removed."""

    def delete_asset_unless_discussed(
        self, user_id: str, asset_id: str, expected_revision: int | None = None
    ) -> bool:
        """Delete a dashboard owned by *user_id* unless it has comment threads.

        With *expected_revision*, a dashboard saved since is kept. Returns
        whether one was removed. Stores that can check and delete
        in one transaction override this, so a comment written meanwhile is
        never deleted unseen.
        """
        with _memory_comments_lock:
            document = self.load_comments(asset_id) or {}
            if any(not c.get("thread") for c in document.get("comments") or []):
                return False
            if expected_revision is not None:
                model = self._load_any(asset_id)
                if model is None or model.revision != expected_revision:
                    return False
            return self.delete_asset(user_id, asset_id)

    @abstractmethod
    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        """Retitle a dashboard owned by *user_id*. Returns whether one was updated."""

    @abstractmethod
    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        """Persist a new permission set on a dashboard. Returns success."""

    def set_owner(self, asset_id: str, owner: str) -> bool:
        """Give a dashboard to *owner*. Returns whether one was updated.

        Only the admin view calls it, after checking that the caller is an
        admin. Like renaming, it does not change the dashboard's revision. A
        store that cannot change owners raises :class:`AssetStoreError`,
        as this default does.
        """
        raise AssetStoreError("This dashboard store cannot change a dashboard's owner.")

    # ------------------------------------------------------------------
    # Edit history
    # ------------------------------------------------------------------
    #
    # The editor keeps every version of a dashboard as a list of JSON records
    # (see :mod:`panel_flowdash.history`). The defaults keep none, so a store
    # without them still offers undo within a session. A store that keeps the
    # history drops it in ``delete_asset``.

    def load_history(self, asset_id: str) -> list[dict[str, Any]]:
        """Return the edit history records of a dashboard, oldest first."""
        return []

    def append_history(self, asset_id: str, record: dict[str, Any]) -> None:
        """Add a record to the end of a dashboard's edit history.

        Does nothing when the dashboard is not stored, e.g. because it was
        deleted while an editor still had it open.
        """
        return None

    def replace_history(self, asset_id: str, records: list[dict[str, Any]]) -> None:
        """Replace a dashboard's edit history, e.g. with what retention keeps of it."""
        return None

    def delete_history(self, asset_id: str) -> None:
        """Drop a dashboard's edit history."""
        return None

    def rewrite_history(
        self,
        asset_id: str,
        rewrite: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """Replace a dashboard's history with what *rewrite* returns for it, and return that.

        *rewrite* returns its argument itself when nothing changes, which
        writes nothing. Stores used by several sessions at once override this
        to read and write in one transaction, so no record appended meanwhile
        is lost.
        """
        records = self.load_history(asset_id)
        kept = rewrite(records)
        if kept is not records:
            self.replace_history(asset_id, kept)
        return kept

    def get_asset(self, asset_id: str) -> AssetModel | None:
        """Load an asset by id whoever owns it; no access check is applied, as for `all_assets`."""
        return self._load_any(asset_id)

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------
    #
    # An asset's comments are one JSON document beside it, never inside the
    # model, so saving a dashboard never touches them and they add nothing to
    # the stored model's format (see :mod:`panel_flowdash.comments`). These
    # defaults keep them in memory for as long as the store lives; the stores
    # FlowDash ships keep them with the assets, and drop them in ``delete_asset``.

    def load_comments(self, asset_id: str) -> dict[str, Any]:
        """Return the comments document of an asset, an empty dict when it has none."""
        with _memory_comments_lock:
            return copy.deepcopy(self._memory_comments().get(asset_id, {}))

    def update_comments(
        self, asset_id: str, change: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Replace an asset's comments document with what *change* returns for it, and return that.

        Read and write are one step, so two people commenting at once both
        keep their comment. Returns None, writing nothing, when the asset is
        not stored. Stores used by several processes override this to do it
        in one transaction.
        """
        if self._load_any(asset_id) is None:
            return None
        with _memory_comments_lock:
            comments = self._memory_comments()
            document = change(copy.deepcopy(comments.get(asset_id, {})))
            comments[asset_id] = copy.deepcopy(document)
        return document

    def delete_comments(self, asset_id: str) -> None:
        """Drop an asset's comments."""
        with _memory_comments_lock:
            self._memory_comments().pop(asset_id, None)

    def _memory_comments(self) -> dict[str, dict[str, Any]]:
        comments = self.__dict__.get("_comments_in_memory")
        if comments is None:
            comments = self.__dict__["_comments_in_memory"] = {}
        return comments

    def load_asset(self, user_id: str, asset_id: str) -> AssetModel | None:
        """Load a dashboard, but only if *user_id* owns it."""
        model = self._load_any(asset_id)
        if model is None or model.user_id != user_id:
            return None
        return model

    def all_assets(self, kind: str | None = None) -> list[AssetModel]:
        """Every stored dashboard regardless of owner, most recently updated first.

        *kind* keeps only assets of that kind (``"dashboard"``, ``"report"``
        or ``"chat"``); ``None`` keeps every kind. No access check is applied: use
        :meth:`list_accessible` for what a user may open. Some stores hand out
        shared, cached models, so copy one (or load it with
        :meth:`load_asset`) before changing it. Custom stores implement
        :meth:`_all_assets`, not this method.
        """
        return _of_kind(self._all_assets(), kind)

    def list_assets(self, user_id: str, kind: str | None = DASHBOARD_KIND) -> list[AssetModel]:
        """Dashboards of *kind* owned by *user_id*, most recently updated first.

        Pass ``kind="chat"`` for the user's chats, ``kind="report"`` for their
        reports, or ``None`` for every kind.
        """
        return [m for m in self.all_assets(kind) if m.user_id == user_id]

    def title_exists(
        self,
        user_id: str,
        title: str,
        exclude_id: str | None = None,
        kind: str = DASHBOARD_KIND,
    ) -> bool:
        """Check if a dashboard of *kind* with the given title already exists for this user."""
        return any(
            m.title == title and m.asset_id != exclude_id for m in self.list_assets(user_id, kind)
        )

    def create_asset(self, user_id: str, title: str, kind: str = DASHBOARD_KIND) -> AssetModel:
        """Create, persist and return a new empty dashboard (or chat or report, with *kind*).

        A report starts with an empty document, so it never reads as the
        report a dashboard derives from its tiles.
        """
        kind = decode_kind(kind)
        dashboard = AssetModel(
            asset_id=uuid.uuid4().hex[:12],
            user_id=user_id,
            title=title,
            kind=kind,
            permission=initial_permission(user_id, kind),
            report=blank_report() if kind == REPORT_KIND else None,
        )
        self.save_asset(dashboard)
        return dashboard

    def list_accessible(
        self,
        identity: Identity,
        *,
        default_allow: bool = True,
        kind: str | None = DASHBOARD_KIND,
    ) -> list[AssetModel]:
        """List dashboards of *kind* the *identity* owns or has been granted access to.

        Chats are left out unless *kind* is ``"chat"`` or ``None``, and only
        the identity's own chats are ever listed. Owned dashboards sort first
        (both groups by recency), so a user's own dashboards stay visually
        grouped ahead of ones shared with them.
        """
        owned: list[AssetModel] = []
        shared: list[AssetModel] = []
        user_names = identity.user_names
        for model in self.all_assets(kind):
            if model.owner in user_names:
                owned.append(model)
            elif may_view(model, identity, default_allow=default_allow):
                shared.append(model)
        return owned + shared

    def load_for_access(
        self, identity: Identity, asset_id: str, *, default_allow: bool = True
    ) -> AssetModel | None:
        """Load a dashboard if *identity* is authorized, else ``None``.

        Returns ``None`` both when the dashboard does not exist and when access
        is denied, so callers render a single "not found / denied" view.
        """
        model = self._load_any(asset_id)
        if model is None:
            return None
        if may_view(model, identity, default_allow=default_allow):
            return model
        return None

    def find_by_id_or_title(
        self, ref: str, identity: Identity | None = None, *, default_allow: bool = True
    ) -> AssetModel | None:
        """Resolve a dashboard by its id first, then by title.

        Titles are only unique per user, so a title can match several
        dashboards. Without *identity* (trusted code, such as
        :meth:`FlowDash.load`) the most recently updated match is returned.

        With *identity*, as when resolving the operator-configured home
        dashboard, a dashboard the identity may not open is never returned.
        The identity's own dashboard with that title wins. Otherwise a title
        owned by a single user resolves to that user's most recently updated
        dashboard, while a title owned by several users is ambiguous and
        resolves to ``None`` (the app then shows the launcher) with an error
        logged asking for the dashboard id. Picking one of them instead would
        let any user take over everyone's home page by creating a dashboard
        with the same title.
        """
        model = self._load_any(ref)
        if model is not None:
            return self._viewable(model, identity, default_allow)
        match = self._pick_titled(self._titled(ref), identity, default_allow)
        # Listings may hand out shared, cached models; return a private copy.
        return None if match is None else self._load_any(match.asset_id)

    @staticmethod
    def _viewable(
        model: AssetModel, identity: Identity | None, default_allow: bool
    ) -> AssetModel | None:
        """Return *model* if *identity* may open it or none is given (trusted code), else None."""
        if identity is None or may_view(model, identity, default_allow=default_allow):
            return model
        return None

    def _titled(self, title: str) -> list[AssetModel]:
        """Return all candidates so ambiguity can be checked across stores."""
        return [m for m in self.all_assets(DASHBOARD_KIND) if m.title == title]

    @staticmethod
    def _pick_titled(
        matches: list[AssetModel], identity: Identity | None, default_allow: bool
    ) -> AssetModel | None:
        """Choose among same-titled dashboards, ordered most recently updated first."""
        if identity is None:
            return matches[0] if matches else None

        def allowed(model: AssetModel) -> bool:
            return may_view(model, identity, default_allow=default_allow)

        own = [m for m in matches if m.owner in identity.user_names]
        if own:
            return next((m for m in own if allowed(m)), None)
        if len({m.owner for m in matches}) > 1:
            title = matches[0].title
            if title not in _AMBIGUOUS_TITLES:
                _AMBIGUOUS_TITLES.add(title)
                logger.error(
                    "Several users own a dashboard titled %r, so it cannot be used as "
                    "the home dashboard; configure it by id instead.",
                    title,
                )
            return None
        return next((m for m in matches if allowed(m)), None)

    def get_owner(self, asset_id: str) -> str | None:
        """Return the owner (user_id) of a dashboard, or ``None`` if missing."""
        model = self._load_any(asset_id)
        return model.owner if model else None

    def can_administer(
        self, identity: Identity, asset_id: str, admin_groups: frozenset[str] = frozenset()
    ) -> bool:
        """Whether *identity* may administer (rename/delete/share) the dashboard.

        Administering includes editing, see :meth:`can_edit`.
        """
        model = self._load_any(asset_id)
        if model is None:
            return False
        return self.can_administer_model(identity, model, admin_groups)

    def can_administer_model(
        self,
        identity: Identity,
        dashboard: AssetModel,
        admin_groups: frozenset[str] = frozenset(),
    ) -> bool:
        """Like :meth:`can_administer`, for a dashboard that is already loaded.

        Listings use it to avoid loading every dashboard a second time.
        Override this method, not :meth:`can_administer`, to change who may
        administer a dashboard.
        """
        return can_administer(identity, dashboard.owner, admin_groups)

    def can_edit(
        self, identity: Identity, asset_id: str, admin_groups: frozenset[str] = frozenset()
    ) -> bool:
        """Whether *identity* may edit and save the dashboard's contents and settings."""
        model = self._load_any(asset_id)
        if model is None:
            return False
        return self.can_edit_model(identity, model, admin_groups)

    def can_edit_model(
        self,
        identity: Identity,
        dashboard: AssetModel,
        admin_groups: frozenset[str] = frozenset(),
    ) -> bool:
        """Like :meth:`can_edit`, for a dashboard that is already loaded.

        Administrators (see :meth:`can_administer_model`) may always edit;
        anyone else needs an ``allow_edit_users``/``allow_edit_groups`` grant
        on the dashboard's permission. Override this method, not
        :meth:`can_edit`, to change who may edit a dashboard. A chat is
        edited only by its owner, administrators included.
        """
        if dashboard.kind == CHAT_KIND:
            return dashboard.owner in identity.user_names
        if self.can_administer_model(identity, dashboard, admin_groups):
            return True
        return can_edit(dashboard.permission, identity, dashboard.owner, frozenset())


_wrap_store_methods(BaseAssetStore)


class MemoryAssetStore(BaseAssetStore):
    """Dict-backed store for notebooks, scripts and tests.

    Dashboards live for as long as the store does and are never written to disk.
    Models are deep-copied in and out so a caller mutating a dashboard it saved
    (or loaded) cannot retroactively change what is stored, matching how the
    SQLite store behaves.
    """

    def __init__(self, dashboards: dict[str, AssetModel] | None = None):
        self._dashboards: dict[str, AssetModel] = {}
        self._order: list[str] = []
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        for dashboard in (dashboards or {}).values():
            self.save_asset(copy.deepcopy(dashboard))

    def save_asset(self, dashboard: AssetModel) -> None:
        check_model_version(dashboard)
        with self._lock:
            stored = self._dashboards.get(dashboard.asset_id)
            dashboard._check_metadata(stored._metadata() if stored else None)
            check_model_version(dashboard, stored.version if stored else None)
            revision = check_revision(dashboard, None if stored is None else stored.revision)
            saved = copy.deepcopy(dashboard)
            saved._expected_metadata = None
            for item in saved.items:
                if not item.uid:
                    item.uid = default_node_uid(saved.asset_id, item.instance_id)
            now = datetime.now(UTC)
            self._dashboards[dashboard.asset_id] = saved
            self._dashboards[dashboard.asset_id].revision = revision
            if stored is not None:
                # Like the SQLite store, saving keeps the owner and creation time.
                self._dashboards[dashboard.asset_id].user_id = stored.user_id
                self._dashboards[dashboard.asset_id].created_at = stored.created_at
            elif self._dashboards[dashboard.asset_id].created_at is None:
                self._dashboards[dashboard.asset_id].created_at = now
            self._dashboards[dashboard.asset_id].updated_at = now
            # Re-inserting moves the dashboard to the front of the recency order.
            if dashboard.asset_id in self._order:
                self._order.remove(dashboard.asset_id)
            self._order.insert(0, dashboard.asset_id)
            created_at = self._dashboards[dashboard.asset_id].created_at
        dashboard.revision = revision
        if dashboard.created_at is None:
            dashboard.created_at = created_at

    def _restore_metadata(self, model: AssetModel) -> None:
        with self._lock:
            saved = self._dashboards[model.asset_id]
            saved.revision = model.revision
            saved.created_at = model.created_at or saved.created_at
            saved.updated_at = model.updated_at or saved.updated_at

    def _load_any(self, asset_id: str) -> AssetModel | None:
        with self._lock:
            model = self._dashboards.get(asset_id)
            return copy.deepcopy(model) if model is not None else None

    def _all_assets(self) -> list[AssetModel]:
        with self._lock:
            return [copy.deepcopy(self._dashboards[did]) for did in self._order]

    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        with self._lock:
            model = self._dashboards.get(asset_id)
            if model is None or model.user_id != user_id:
                return False
            del self._dashboards[asset_id]
            self._order.remove(asset_id)
            self._history.pop(asset_id, None)
        self.delete_comments(asset_id)
        return True

    def load_history(self, asset_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._history.get(asset_id, []))

    def append_history(self, asset_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            if asset_id in self._dashboards:
                self._history.setdefault(asset_id, []).append(copy.deepcopy(record))

    def replace_history(self, asset_id: str, records: list[dict[str, Any]]) -> None:
        with self._lock:
            if asset_id in self._dashboards:
                self._history[asset_id] = copy.deepcopy(records)

    def delete_history(self, asset_id: str) -> None:
        with self._lock:
            self._history.pop(asset_id, None)

    def rewrite_history(self, asset_id, rewrite):
        with self._lock:
            records = copy.deepcopy(self._history.get(asset_id, []))
            kept = rewrite(records)
            if kept is not records and asset_id in self._dashboards:
                self._history[asset_id] = copy.deepcopy(kept)
        return kept

    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        with self._lock:
            model = self._dashboards.get(asset_id)
            if model is None or model.user_id != user_id:
                return False
            model.title = new_title
            model.updated_at = datetime.now(UTC)
        return True

    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        with self._lock:
            model = self._dashboards.get(asset_id)
            if model is None:
                return False
            model.permission = copy.deepcopy(permission)
            model.updated_at = datetime.now(UTC)
        return True

    def set_owner(self, asset_id: str, owner: str) -> bool:
        with self._lock:
            model = self._dashboards.get(asset_id)
            if model is None:
                return False
            model.user_id = owner
        return True


# Connections a forked child inherited from its parent. The child must not close
# them (SQLite forbids touching a connection across fork(), and closing the last
# one may checkpoint and delete the parent's WAL), and dropping the last reference
# would close them, so they are kept alive here for the life of the process.
_INHERITED: list[sqlite3.Connection] = []

# How long a write waits for another process's transaction to commit before
# failing with "database is locked", in seconds. Several server processes on one
# host share the database file, and a write transaction takes milliseconds.
BUSY_TIMEOUT = 30.0


def _begin_immediate(conn: sqlite3.Connection) -> None:
    """Start a write transaction, waiting out connections that make SQLite refuse it at once.

    SQLite waits out another connection's write lock for the busy timeout, but
    not always: where waiting could deadlock it refuses at once with "database
    is locked", as it did to the schema transaction of processes opening a new
    database together on Windows. So, as in `_enable_wal`, the transaction is
    retried with jittered backoff for up to ``BUSY_TIMEOUT``.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT
    delay = 0.002
    while True:
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as e:
            if not _is_busy(e) or time.monotonic() >= deadline:
                raise
        time.sleep(delay * (1 + random.random()))
        delay = min(delay * 2, 0.1)


def _enable_wal(conn: sqlite3.Connection, path: str) -> None:
    """Switch the database to WAL mode, waiting out other connections that hold it.

    The switch needs an exclusive lock, and SQLite refuses it at once with
    "database is locked", without waiting for the busy timeout, when another
    connection is switching or reading too. That happens whenever several
    processes open a new database together, so the switch is retried with
    jittered backoff for up to ``BUSY_TIMEOUT``.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT
    delay = 0.002
    while True:
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.OperationalError as e:
            if not _is_busy(e) or time.monotonic() >= deadline:
                raise
        else:
            if mode.lower() == "wal" or path == ":memory:":
                return
            if time.monotonic() >= deadline:
                logger.warning("Could not switch %s to WAL mode, it stays in %s mode.", path, mode)
                return
        time.sleep(delay * (1 + random.random()))
        delay = min(delay * 2, 0.1)


def _is_busy(error: sqlite3.OperationalError) -> bool:
    message = str(error)
    return "locked" in message or "busy" in message


def _rename_dashboard_tables(conn: sqlite3.Connection) -> None:
    """Rename the tables and id columns of a database written before dashboards became assets.

    Runs in one transaction, so a database is either migrated whole or left
    as it was, and a second process opening it meanwhile waits and then
    finds nothing left to rename.
    """

    def tables() -> set[str]:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {row[0] for row in rows}

    if not {"dashboards", "dashboard_history"} & tables():
        return
    _begin_immediate(conn)
    try:
        found = tables()
        renames = (("dashboards", "assets"), ("dashboard_history", "asset_history"))
        for old, new in renames:
            if old in found and new in found:
                # Starting rc2 again after an upgrade creates an empty old table
                # beside the migrated one; it holds nothing, so it can go.
                if conn.execute(f"SELECT 1 FROM {old} LIMIT 1").fetchone() is None:
                    conn.execute(f"DROP TABLE {old}")
                    found.discard(old)
                    continue
                raise AssetStoreError(
                    f"This database has both a {old!r} and an {new!r} table, so its "
                    f"{old!r} table cannot be renamed to {new!r}. Move one of them "
                    "to another database file."
                )
        for old, new in renames:
            if old not in found:
                continue
            conn.execute(f"ALTER TABLE {old} RENAME TO {new}")
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({new})")}
            if "dashboard_id" in columns:
                conn.execute(f"ALTER TABLE {new} RENAME COLUMN dashboard_id TO asset_id")
        conn.execute("DROP INDEX IF EXISTS idx_dashboards_user")
        conn.execute("DROP INDEX IF EXISTS idx_dashboard_history")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


@dataclass(frozen=True)
class _OpenConnection:
    pid: int
    thread: threading.Thread
    conn: sqlite3.Connection


def _close_all(connections: list[_OpenConnection], lock: threading.Lock) -> None:
    pid = os.getpid()
    with lock:
        for entry in connections:
            if entry.pid == pid:
                entry.conn.close()
            else:
                _INHERITED.append(entry.conn)
        connections.clear()


_EMPTY_PERMISSION = Permission()

#: The columns of an asset row that tell whether its decoded model is still current.
#: `AssetStore` stamps `updated_at` to the second, so deleting an asset and
#: recreating it under the same id within that second in another process can
#: look unchanged; ids from `create_asset` are random, so only fixed ids can.
STAMP_COLUMNS = (
    "asset_id",
    "user_id",
    "title",
    "kind",
    "revision",
    "permission_json",
    "updated_at",
)


_FETCH_BATCH = 500


def _row_digest(row: Any) -> bytes:
    """Return a digest of every value of a full asset row."""
    hasher = hashlib.blake2b(digest_size=16)
    for val in row:
        if val is None:
            hasher.update(b"n")
            continue
        if type(val) is bytes:
            tag, encoded = b"b", val
        else:
            tag = b"s" if type(val) is str else b"o"
            encoded = str(val).encode("utf-8", "surrogatepass")
        hasher.update(tag)
        hasher.update(len(encoded).to_bytes(8, "little"))
        hasher.update(encoded)
    return hasher.digest()


class _ModelCache:
    """Decoded models of a database store's rows, by asset id, while their stamp holds.

    Every content change the store makes bumps an asset's revision, and its
    owner, title, kind, permission and update time are columns of their own,
    so listings select only `STAMP_COLUMNS` and fetch and decode the rows
    whose stamp changed, which another process's writes are seen through too.
    A caller that already holds the full row (loading one asset) checks a
    digest of all its values instead, so a write that bypasses the store
    without bumping the revision is decoded, and validated, again.
    """

    def __init__(self, size: int = 512):
        self.size = size
        self._models: collections.OrderedDict[str, tuple[tuple, bytes, AssetModel]] = (
            collections.OrderedDict()
        )
        self._lock = threading.Lock()

    @staticmethod
    def stamp(row: Any) -> tuple:
        # A sqlite3.Row, or a SQLAlchemy Row through its mapping.
        fields = getattr(row, "_mapping", row)
        return tuple(fields[name] for name in STAMP_COLUMNS)

    @staticmethod
    def _id(row: Any) -> str:
        return getattr(row, "_mapping", row)["asset_id"]

    def get(self, row: Any, *, full: bool = False) -> AssetModel | None:
        """Return a copy of the model cached for *row*, if it is still current.

        A *full* row is checked against the digest of the row the model was
        decoded from, a stamp-only row against its stamp.
        """
        asset_id = self._id(row)
        check = _row_digest(row) if full else self.stamp(row)
        with self._lock:
            cached = self._models.get(asset_id)
            if cached is None or cached[1 if full else 0] != check:
                return None
            self._models.move_to_end(asset_id)
        return _clone_asset_model(cached[2])

    def put(self, row: Any, model: AssetModel) -> AssetModel:
        """Cache *model*, decoded from the full *row*, and return a copy of it."""
        asset_id = self._id(row)
        entry = (self.stamp(row), _row_digest(row), model)
        with self._lock:
            self._models[asset_id] = entry
            self._models.move_to_end(asset_id)
            while len(self._models) > self.size:
                self._models.popitem(last=False)
        return _clone_asset_model(model)

    def discard(self, asset_id: str) -> None:
        with self._lock:
            self._models.pop(asset_id, None)

    def clear(self) -> None:
        with self._lock:
            self._models.clear()

    def listing(
        self,
        stamps: Sequence[Any],
        fetch: Callable[[list[str]], Iterable[Any]],
        decode: Callable[[Any], AssetModel | None],
    ) -> list[AssetModel]:
        """Return the models of the *stamps* rows in their order.

        The rows whose stamp changed are fetched with ``fetch(asset_ids)``
        and decoded (and cached) with ``decode(row)``.
        """
        ids = [self._id(row) for row in stamps]
        found: dict[str, AssetModel] = {}
        missing = []
        for asset_id, row in zip(ids, stamps, strict=True):
            if (model := self.get(row)) is None:
                missing.append(asset_id)
            else:
                found[asset_id] = model
        # Below SQLite's bound parameter limit (999 before 3.32).
        for start in range(0, len(missing), _FETCH_BATCH):
            for row in fetch(missing[start : start + _FETCH_BATCH]):
                if (model := decode(row)) is not None:
                    found[self._id(row)] = model
        return [found[asset_id] for asset_id in ids if asset_id in found]


def _clone_json(value: Any) -> Any:
    """Copy a JSON-decoded dict/list tree without copy.deepcopy memo overhead."""
    kind = type(value)
    if kind is dict:
        return {k: (_clone_json(v) if type(v) in (dict, list) else v) for k, v in value.items()}
    if kind is list:
        return [_clone_json(v) if type(v) in (dict, list) else v for v in value]
    return value


def _clone_item(item: AssetItem) -> AssetItem:
    cloned = AssetItem.__new__(AssetItem)
    d = item.__dict__.copy()
    cfg = d["config"]
    d["config"] = _clone_json(cfg) if cfg else ({} if type(cfg) is dict else cfg)
    inp = d["inputs"]
    d["inputs"] = _clone_json(inp) if inp else {}
    cf = d["copied_from"]
    if cf is not None:
        d["copied_from"] = cf.copy()
    schema = d["output_schema"]
    d["output_schema"] = _clone_json(schema) if schema else {}
    cloned.__dict__ = d
    return cloned


def _clone_edge(edge: AssetEdge) -> AssetEdge:
    cloned = AssetEdge.__new__(AssetEdge)
    d = edge.__dict__.copy()
    tr = d["transform"]
    d["transform"] = _clone_json(tr) if tr else ([] if type(tr) is list else tr)
    cloned.__dict__ = d
    return cloned


def _clone_parameter(param: DashboardParameter) -> DashboardParameter:
    cloned = DashboardParameter.__new__(DashboardParameter)
    d = param.__dict__.copy()
    if d["expects"] is not None:
        d["expects"] = _clone_json(d["expects"])
    cloned.__dict__ = d
    return cloned


def _clone_group(group: DashboardGroup) -> DashboardGroup:
    cloned = DashboardGroup.__new__(DashboardGroup)
    d = group.__dict__.copy()
    d["nodes"] = list(d["nodes"])
    cloned.__dict__ = d
    return cloned


def _clone_asset_model(model: AssetModel) -> AssetModel:
    """Return a caller-isolated copy of a cached AssetModel template."""
    cloned = AssetModel.__new__(AssetModel)
    d = model.__dict__.copy()
    d["items"] = [_clone_item(item) for item in d["items"]]
    d["edges"] = [_clone_edge(edge) for edge in d["edges"]]
    d["tile_layout"] = _clone_json(d["tile_layout"])
    d["responsive_layouts"] = _clone_json(d["responsive_layouts"])
    settings = d["settings"]
    d["settings"] = _clone_json(settings) if settings else {}
    for key in ("filters", "selections"):
        d[key] = _clone_json(d[key]) if d[key] else []
    bp = d["breakpoints"]
    d["breakpoints"] = list(bp) if type(bp) is list else _clone_json(bp)
    turns = d["turns"]
    if turns:
        from panel_flowdash.turns import _clone_turn

        d["turns"] = [_clone_turn(turn) for turn in turns]
    else:
        d["turns"] = []
    params = d["parameters"]
    d["parameters"] = {k: _clone_parameter(v) for k, v in params.items()} if params else {}
    groups = d["groups"]
    d["groups"] = [_clone_group(g) for g in groups] if groups else []
    if d["report"] is not None:
        d["report"] = _clone_json(d["report"])
    cloned.__dict__ = d
    return cloned


class AssetStore(BaseAssetStore):
    """SQLite-backed store for dashboard models.

    Each thread reuses one connection, so a ``_get_conn()`` block nested in
    another on the same thread (for example in a subclass) shares its
    transaction: the inner block's commit or rollback ends the outer one too.
    """

    def __init__(self, db_path: str | Path):
        self._db_path = str(db_path)
        # One connection per thread (and process, in case the server forks),
        # since opening one costs far more than the queries a listing runs.
        self._local = threading.local()
        self._connections: list[_OpenConnection] = []
        self._lock = threading.Lock()
        self._warned: set[tuple[Any, Any]] = set()
        self._models = _ModelCache()
        weakref.finalize(self, _close_all, self._connections, self._lock)
        self._init_db()

    def close(self) -> None:
        """Close the connections this process opened; later calls reopen them."""
        _close_all(self._connections, self._lock)
        self._local = threading.local()
        self._models.clear()

    def _invalidate_cache(self, asset_id: str) -> None:
        self._models.discard(asset_id)

    def _connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        pid = os.getpid()
        if conn is None or self._local.pid != pid:
            # Each connection is only used by the thread that opened it; the
            # flag lets close(), pruning and the finalizer close it elsewhere.
            conn = sqlite3.connect(self._db_path, timeout=BUSY_TIMEOUT, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            with self._lock:
                self._prune(pid)
                self._connections.append(_OpenConnection(pid, threading.current_thread(), conn))
            self._local.conn, self._local.pid = conn, pid
        return conn

    def _prune(self, pid: int) -> None:
        """Close connections of threads in this process that have exited."""
        keep = []
        for entry in self._connections:
            if entry.pid == pid and not entry.thread.is_alive():
                entry.conn.close()
            else:
                keep.append(entry)
        self._connections[:] = keep

    @contextmanager
    def _get_conn(self):
        conn = self._connection()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def _init_db(self):
        conn = self._connection()
        # WAL mode is a property of the database file, so setting it once is enough.
        _enable_wal(conn, self._db_path)
        _rename_dashboard_tables(conn)
        with self._get_conn() as conn:
            # One write transaction, so processes opening a new database together
            # create and migrate the schema one after another.
            _begin_immediate(conn)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS assets (
                    asset_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    items_json TEXT NOT NULL DEFAULT '[]',
                    edges_json TEXT NOT NULL DEFAULT '[]',
                    tile_layout_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_assets_user
                ON assets (user_id)
            """)
            migrations = [
                ("edges_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("tile_layout_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("breakpoints_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("responsive_layouts_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("permission_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("reference_width_json", "TEXT NOT NULL DEFAULT 'null'"),
                ("settings_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("turns_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("parameters_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("groups_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("report_json", "TEXT NOT NULL DEFAULT 'null'"),
                ("filters_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("selections_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("kind", "TEXT NOT NULL DEFAULT 'dashboard'"),
                ("source_json", "TEXT NOT NULL DEFAULT 'null'"),
                ("revision", "INTEGER NOT NULL DEFAULT 0"),
            ]
            columns = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
            for col, definition in migrations:
                if col not in columns:
                    conn.execute(f"ALTER TABLE assets ADD COLUMN {col} {definition}")
            # Added with the edit history; databases written before it gain the table here.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS asset_history (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_id TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_asset_history
                ON asset_history (asset_id, seq)
            """)
            # Added with comments, one document per asset beside it.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS asset_comments (
                    asset_id TEXT PRIMARY KEY,
                    document_json TEXT NOT NULL
                )
            """)

    def load_comments(self, asset_id: str) -> dict[str, Any]:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT document_json FROM asset_comments WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return _decode_comments(row["document_json"] if row else None)

    def update_comments(self, asset_id, change):
        with self._get_conn() as conn:
            if not conn.in_transaction:
                # Taken before reading, so no other process writes in between.
                _begin_immediate(conn)
            if (
                conn.execute("SELECT 1 FROM assets WHERE asset_id = ?", (asset_id,)).fetchone()
                is None
            ):
                return None
            row = conn.execute(
                "SELECT document_json FROM asset_comments WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            document = change(_decode_comments(row["document_json"] if row else None))
            conn.execute(
                "INSERT INTO asset_comments (asset_id, document_json) VALUES (?, ?) "
                "ON CONFLICT(asset_id) DO UPDATE SET document_json = excluded.document_json",
                (asset_id, json.dumps(document)),
            )
        return document

    def delete_comments(self, asset_id: str) -> None:
        with self._get_conn() as conn:
            conn.execute("DELETE FROM asset_comments WHERE asset_id = ?", (asset_id,))

    def load_history(self, asset_id: str) -> list[dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT record_json FROM asset_history WHERE asset_id = ? ORDER BY seq",
                (asset_id,),
            ).fetchall()
        records = []
        for row in rows:
            try:
                record = json.loads(row["record_json"])
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records

    def append_history(self, asset_id: str, record: dict[str, Any]) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO asset_history (asset_id, record_json) SELECT ?, ? "
                "WHERE EXISTS (SELECT 1 FROM assets WHERE asset_id = ?)",
                (asset_id, json.dumps(record), asset_id),
            )

    def replace_history(self, asset_id: str, records: list[dict[str, Any]]) -> None:
        with self._get_conn() as conn:
            conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))
            if (
                conn.execute("SELECT 1 FROM assets WHERE asset_id = ?", (asset_id,)).fetchone()
                is None
            ):
                return
            conn.executemany(
                "INSERT INTO asset_history (asset_id, record_json) VALUES (?, ?)",
                [(asset_id, json.dumps(record)) for record in records],
            )

    def delete_history(self, asset_id: str) -> None:
        with self._get_conn() as conn:
            conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))

    def rewrite_history(self, asset_id, rewrite):
        # Most loads drop nothing, so they read without taking the write lock.
        records = self.load_history(asset_id)
        kept = rewrite(records)
        if kept is records:
            return kept
        with self._get_conn() as conn:
            if not conn.in_transaction:
                # Taken before reading, so no other connection appends in between.
                _begin_immediate(conn)
            if (
                conn.execute("SELECT 1 FROM assets WHERE asset_id = ?", (asset_id,)).fetchone()
                is None
            ):
                return []
            rows = conn.execute(
                "SELECT record_json FROM asset_history WHERE asset_id = ? ORDER BY seq",
                (asset_id,),
            ).fetchall()
            records = []
            for row in rows:
                try:
                    record = json.loads(row["record_json"])
                except ValueError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
            kept = rewrite(records)
            if kept is not records:
                conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))
                conn.executemany(
                    "INSERT INTO asset_history (asset_id, record_json) VALUES (?, ?)",
                    [(asset_id, json.dumps(record)) for record in kept],
                )
        return kept

    def list_assets(self, user_id: str, kind: str | None = DASHBOARD_KIND) -> list[AssetModel]:
        query = "WHERE user_id = ?"
        args: tuple = (user_id,)
        if kind is not None:
            query += " AND kind = ?"
            args += (kind,)
        return self._listing(query, args)

    def all_assets(self, kind: str | None = None) -> list[AssetModel]:
        if kind is None:
            return self._all_assets()
        # Filtered in SQL rather than through _all_assets, so a subclass
        # overriding _all_assets also overrides this to honour *kind*.
        return self._listing("WHERE kind = ?", (kind,))

    def title_exists(
        self,
        user_id: str,
        title: str,
        exclude_id: str | None = None,
        kind: str = DASHBOARD_KIND,
    ) -> bool:
        """Check if a dashboard of *kind* with the given title already exists for this user."""
        query = "SELECT 1 FROM assets WHERE user_id = ? AND title = ? AND kind = ?"
        args: tuple = (user_id, title, kind)
        if exclude_id:
            query += " AND asset_id != ?"
            args += (exclude_id,)
        with self._get_conn() as conn:
            row = conn.execute(f"{query} LIMIT 1", args).fetchone()
        return row is not None

    def load_asset(self, user_id: str, asset_id: str) -> AssetModel | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM assets WHERE asset_id = ? AND user_id = ?",
                (asset_id, user_id),
            ).fetchone()
        return self._decode(row) if row is not None else None

    def _load_any(self, asset_id: str) -> AssetModel | None:
        """Load a dashboard by id regardless of owner (for access checks)."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM assets WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
        return self._decode(row) if row is not None else None

    def _all_assets(self) -> list[AssetModel]:
        return self._listing()

    def find_by_id_or_title(
        self, ref: str, identity: Identity | None = None, *, default_allow: bool = True
    ) -> AssetModel | None:
        model = self._load_any(ref)
        if model is not None:
            return self._viewable(model, identity, default_allow)
        return self._pick_titled(self._titled(ref), identity, default_allow)

    def _titled(self, title: str) -> list[AssetModel]:
        return self._listing("WHERE title = ? AND kind = ?", (title, DASHBOARD_KIND))

    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        """Persist a new permission set on a dashboard. Returns success."""
        with self._get_conn() as conn:
            cursor = conn.execute(
                "UPDATE assets SET permission_json = ?, updated_at = datetime('now') WHERE asset_id = ?",
                (json.dumps(permission.to_dict()), asset_id),
            )
        if cursor.rowcount > 0:
            self._invalidate_cache(asset_id)
        return cursor.rowcount > 0

    def save_asset(self, dashboard: AssetModel) -> None:
        check_model_version(dashboard)
        columns = {
            "title": dashboard.title,
            "version": dashboard.version,
            "items_json": json.dumps([item.to_dict() for item in dashboard.items]),
            "edges_json": json.dumps([edge.to_dict() for edge in dashboard.edges]),
            "tile_layout_json": json.dumps(dashboard.tile_layout),
            "breakpoints_json": json.dumps(dashboard.breakpoints),
            "responsive_layouts_json": json.dumps(dashboard.responsive_layouts),
            "reference_width_json": json.dumps(dashboard.reference_width),
            "permission_json": json.dumps(dashboard.permission.to_dict()),
            "settings_json": json.dumps(dashboard.settings),
            "turns_json": json.dumps([turn.to_dict() for turn in dashboard.turns]),
            "parameters_json": json.dumps(
                {name: p.to_dict() for name, p in dashboard.parameters.items()}
            ),
            "groups_json": json.dumps([group.to_dict() for group in dashboard.groups]),
            "report_json": json.dumps(dashboard.report),
            "filters_json": json.dumps(dashboard.filters),
            "selections_json": json.dumps(dashboard.selections),
            "kind": dashboard.kind,
            "source_json": json.dumps(dashboard.source),
        }
        with self._get_conn() as conn:
            # Writing first takes the database's write lock, so the revision
            # read below cannot change before this transaction commits.
            conn.execute(
                "UPDATE assets SET revision = revision WHERE asset_id = ?",
                (dashboard.asset_id,),
            )
            row = conn.execute(
                "SELECT revision, user_id, title, permission_json, version FROM assets "
                "WHERE asset_id = ?",
                (dashboard.asset_id,),
            ).fetchone()
            if dashboard._expected_metadata is not None:
                dashboard._check_metadata(
                    None
                    if row is None
                    else (
                        row["user_id"],
                        row["title"],
                        Permission.from_dict(json.loads(row["permission_json"])),
                        None,
                    )
                )
            check_model_version(dashboard, None if row is None else row["version"])
            revision = check_revision(dashboard, None if row is None else row["revision"])
            if row is None:
                names = ["asset_id", "user_id", *columns, "revision"]
                conn.execute(
                    f"INSERT INTO assets ({', '.join(names)}) "
                    f"VALUES ({', '.join('?' * len(names))})",
                    (dashboard.asset_id, dashboard.user_id, *columns.values(), revision),
                )
                # Rows left by an asset removed outside the store are not the new asset's.
                conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (dashboard.asset_id,))
                conn.execute(
                    "DELETE FROM asset_comments WHERE asset_id = ?", (dashboard.asset_id,)
                )
            else:
                assignments = ", ".join(f"{name} = ?" for name in columns)
                conn.execute(
                    f"UPDATE assets SET {assignments}, revision = ?, "
                    "updated_at = datetime('now') WHERE asset_id = ?",
                    (*columns.values(), revision, dashboard.asset_id),
                )
        self._invalidate_cache(dashboard.asset_id)
        dashboard.revision = revision

    def _restore_metadata(self, model: AssetModel) -> None:
        def timestamp(value):
            if value and value.tzinfo:
                value = value.astimezone(UTC).replace(tzinfo=None)
            return value.isoformat(" ") if value else None

        with self._get_conn() as conn:
            conn.execute(
                "UPDATE assets SET created_at = coalesce(?, created_at), "
                "updated_at = coalesce(?, updated_at), revision = coalesce(?, revision) WHERE asset_id = ?",
                (
                    timestamp(model.created_at or model.updated_at),
                    timestamp(model.updated_at),
                    model.revision,
                    model.asset_id,
                ),
            )
        self._invalidate_cache(model.asset_id)

    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        with self._get_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM assets WHERE asset_id = ? AND user_id = ?",
                (asset_id, user_id),
            )
            if cursor.rowcount > 0:
                conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))
                conn.execute("DELETE FROM asset_comments WHERE asset_id = ?", (asset_id,))
        if cursor.rowcount > 0:
            self._invalidate_cache(asset_id)
        return cursor.rowcount > 0

    def delete_asset_unless_discussed(
        self, user_id: str, asset_id: str, expected_revision: int | None = None
    ) -> bool:
        with self._get_conn() as conn:
            if not conn.in_transaction:
                _begin_immediate(conn)
            row = conn.execute(
                "SELECT document_json FROM asset_comments WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            document = _decode_comments(row["document_json"] if row else None)
            if any(not c.get("thread") for c in document.get("comments") or []):
                return False
            query = "DELETE FROM assets WHERE asset_id = ? AND user_id = ?"
            params: tuple = (asset_id, user_id)
            if expected_revision is not None:
                query += " AND revision = ?"
                params += (expected_revision,)
            cursor = conn.execute(query, params)
            if cursor.rowcount > 0:
                conn.execute("DELETE FROM asset_history WHERE asset_id = ?", (asset_id,))
                conn.execute("DELETE FROM asset_comments WHERE asset_id = ?", (asset_id,))
        if cursor.rowcount:
            self._invalidate_cache(asset_id)
        return cursor.rowcount > 0

    def set_owner(self, asset_id: str, owner: str) -> bool:
        with self._get_conn() as conn:
            cursor = conn.execute(
                "UPDATE assets SET user_id = ? WHERE asset_id = ?", (owner, asset_id)
            )
        if cursor.rowcount > 0:
            self._invalidate_cache(asset_id)
        return cursor.rowcount > 0

    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        with self._get_conn() as conn:
            cursor = conn.execute(
                "UPDATE assets SET title = ?, updated_at = datetime('now') WHERE asset_id = ? AND user_id = ?",
                (new_title, asset_id, user_id),
            )
        if cursor.rowcount > 0:
            self._invalidate_cache(asset_id)
        return cursor.rowcount > 0

    def _listing(self, where: str = "", args: tuple = ()) -> list[AssetModel]:
        """Return the models of the rows matching *where*, most recently updated first."""
        with self._get_conn() as conn:
            stamps = conn.execute(
                f"SELECT {', '.join(STAMP_COLUMNS)} FROM assets {where} ORDER BY updated_at DESC",
                args,
            ).fetchall()

            def fetch(asset_ids: list[str]) -> list[sqlite3.Row]:
                marks = ", ".join("?" * len(asset_ids))
                return conn.execute(
                    f"SELECT * FROM assets WHERE asset_id IN ({marks})", asset_ids
                ).fetchall()

            return self._models.listing(stamps, fetch, self._decode)

    def _decode(self, row: sqlite3.Row) -> AssetModel | None:
        """Decode one row, or log (once per revision) and return None if it is malformed."""
        asset_id = row["asset_id"]
        if isinstance(asset_id, str) and (model := self._models.get(row, full=True)) is not None:
            return model
        try:
            model = self._row_to_model(row)
        except MALFORMED_ERRORS as exc:
            key = (asset_id, row["updated_at"])
            if key not in self._warned:
                self._warned.add(key)
                logger.warning("Skipping malformed dashboard row %r (%r)", asset_id, exc)
            return None
        return self._models.put(row, model)

    def _row_to_model(self, row: sqlite3.Row) -> AssetModel:
        for key in ("asset_id", "user_id", "title"):
            if not isinstance(row[key], str):
                raise TypeError(f"{key} must be a string, not {type(row[key]).__name__}")
        asset_id = row["asset_id"]
        keys = set(row.keys())
        items_raw = row["items_json"]
        items = [] if items_raw == "[]" else json.loads(items_raw)
        edges_raw = row["edges_json"] if "edges_json" in keys else "[]"
        edges = [] if edges_raw == "[]" else json.loads(edges_raw)
        tile_layout_raw = row["tile_layout_json"] if "tile_layout_json" in keys else "[]"
        tile_layout = [] if tile_layout_raw == "[]" else json.loads(tile_layout_raw)
        breakpoints_raw = row["breakpoints_json"] if "breakpoints_json" in keys else "[]"
        breakpoints = [] if breakpoints_raw == "[]" else json.loads(breakpoints_raw)
        responsive_raw = (
            row["responsive_layouts_json"] if "responsive_layouts_json" in keys else "{}"
        )
        responsive_layouts = {} if responsive_raw == "{}" else json.loads(responsive_raw)
        permission_raw = row["permission_json"] if "permission_json" in keys else "{}"
        permission = (
            _EMPTY_PERMISSION
            if permission_raw == "{}"
            else Permission.from_dict(json.loads(permission_raw))
        )
        reference_raw = row["reference_width_json"] if "reference_width_json" in keys else "null"
        reference_width = None if reference_raw == "null" else json.loads(reference_raw)
        sections, dropped = self._row_sections(row, keys)
        model = AssetModel(
            asset_id=asset_id,
            user_id=row["user_id"],
            title=row["title"],
            version=_migrated(row["version"]),
            items=[AssetItem.from_dict(i, asset_id=asset_id, _copy=False) for i in items],
            edges=[AssetEdge.from_dict(e, _copy=False) for e in edges],
            tile_layout=tile_layout,
            breakpoints=breakpoints,
            responsive_layouts=responsive_layouts,
            reference_width=reference_width,
            permission=permission,
            **sections,
            revision=row["revision"] if "revision" in keys else 0,
            created_at=_parse_sqlite_time(row["created_at"]) if "created_at" in keys else None,
            updated_at=_parse_sqlite_time(row["updated_at"]),
            kind=decode_kind(row["kind"]) if "kind" in keys else DASHBOARD_KIND,
            source=self._row_source(row) if "source_json" in keys else None,
        )
        for name, exc in dropped:
            self._warn_section(row, name, exc)
        return model

    @staticmethod
    def _row_source(row: sqlite3.Row) -> str | None:
        raw = row["source_json"]
        if raw == "null":
            return None
        try:
            return decode_source(json.loads(raw))
        except ValueError:
            return None

    def _row_sections(
        self, row: sqlite3.Row, keys: set[str]
    ) -> tuple[dict[str, Any], list[tuple[str, BaseException]]]:
        """Decode a row's optional sections, returning them and the malformed ones left out."""
        dropped: list[tuple[str, BaseException]] = []
        parsed = {}
        for name in OPTIONAL_SECTIONS:
            column = f"{name}_json"
            if column not in keys:
                continue
            text = row[column]
            if text is None or text == "null" or text == _SECTION_DEFAULTS[name]:
                continue
            try:
                parsed[name] = json.loads(text)
            except MALFORMED_ERRORS as exc:
                dropped.append((name, exc))
        sections = decode_sections(
            parsed, lambda name, exc: dropped.append((name, exc)), fresh=True
        )
        return sections, dropped

    def _warn_section(self, row: sqlite3.Row, name: str, exc: BaseException) -> None:
        """Log (once per revision) that a row's malformed *name* section was dropped."""
        key = (row["asset_id"], row["updated_at"], name)
        if key not in self._warned:
            self._warned.add(key)
            logger.warning(
                "Ignoring malformed %s of dashboard %r (%s)",
                name,
                row["asset_id"],
                type(exc).__name__,
            )
