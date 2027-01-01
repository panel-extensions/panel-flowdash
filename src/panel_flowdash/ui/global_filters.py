"""The editor's global filters: which views they reach, the filter bar and the notes on tiles.

:class:`GlobalFilters` keeps the dashboard's filters (see
:mod:`panel_flowdash.global_filters`) and their current values, and hands
every view the dashboard shows the predicates that reach it: a component
implementing :class:`~panel_flowdash.global_filters.FilterTarget` gets them
through ``__flowdash_apply_filters__``, any other ``Viewer`` has the
DataFrames at its inputs filtered. :class:`FilterBar` shows one widget per
filter above the tiles and, in edit mode, adds and removes filters. Each
tile shows the Filter nodes feeding it as chips, and the active filters that
do not reach it as a "Not filtered by ..." hint.

The values are what the person viewing the dashboard chose; only a filter's
starting ``value`` is saved with the dashboard.
"""

from __future__ import annotations

import datetime as dt
import logging
import typing as t
import weakref
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import replace

import narwhals as nw
import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash._output_cache import is_cached_frame
from panel_flowdash.config_choices import columns_of
from panel_flowdash.dataflow_engine import exception_text
from panel_flowdash.global_filters import (
    MAX_OPTIONS,
    FilterError,
    QueryableFilterTarget,
    _distinct,
    accepts_filters,
    check_filters,
    check_value,
    column_options,
    comparable_span,
    filter_frame_checked,
    filter_label,
    frame_columns,
    hint_detail,
    hint_text,
    may_select,
    needs_input_filtering,
    plain_value,
    predicate,
    resolve_view,
    selection_predicates,
    skipped_filters,
    skipped_selections,
    widget_for,
)
from panel_flowdash.port_types import column_reader, normalize_port_type
from panel_flowdash.queryable import (
    ColumnMeta,
    NarwhalsQueryable,
    Predicate,
    Queryable,
    _implements_queryable,
    _port_adapts_queryable,
    _to_datetime,
    _to_number,
    deliver_inputs,
    is_queryable,
    queryable_dataset,
    queryable_span,
    try_as_queryable,
)
from panel_flowdash.selection import Selection
from panel_flowdash.selection_queries import SelectionQueries
from panel_flowdash.ui.chips import chip as role_chip
from panel_flowdash.ui.column_types import column_label, column_type
from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.controls_bar import compact_inputs
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.multi_choice import OneLineMultiChoice

logger = logging.getLogger(__name__)

_FILTER_WIDTH = 240

# The port types of a number worked out upstream, such as a KPI shows.
_NUMBER_TYPES = ("number", "int")


class _EditorQueryable(NarwhalsQueryable):
    """Share scans of an immutable frame across its views, not across editors."""

    def __init__(self, frame):
        super().__init__(frame)
        self._options = {}
        self._spans = {}
        self._filtered = {}

    def distinct_values(self, col, limit=200):
        key = col, limit
        if key not in self._options:
            native = self.to_native()
            self._options[key] = (
                _distinct(native, col, limit)
                if is_cached_frame(native)
                else super().distinct_values(col, limit)
            )
        return self._options[key].copy()

    def column_span(self, col):
        if col not in self._spans:
            self._spans[col] = super().column_span(col)
        return self._spans[col]

    def apply_filters(self, predicates):
        # Keep only the current slice, not a frame for every slider position.
        predicates = tuple(predicates)
        key = tuple((p, tuple(map(type, p.values))) for p in predicates)
        try:
            cached = self._filtered.get(key)
        except TypeError:
            return super().apply_filters(predicates)
        if cached is None:
            filtered, errors = super().apply_filters(predicates)
            self._filtered = {key: (None if filtered is self else filtered, errors)}
        else:
            filtered, errors = cached
        return self if filtered is None else filtered, errors.copy()


class GlobalFilters(param.Parameterized):
    """The global filters of a :class:`~panel_flowdash.editor.FlowDash` editor and the views they reach."""

    # Every live instance, so request() finds the editors showing a component.
    _live: t.ClassVar[weakref.WeakSet] = weakref.WeakSet()

    filters = param.List(
        default=[], doc="The dashboard's filters, views they exclude by instance id."
    )

    selections = param.List(default=[], doc="Linked selection groups, with exclusions by node id.")

    values = param.Dict(default={}, doc="The current value of each filter, by column.")

    revision = param.Integer(
        default=0, doc="Bumped when the data of a view changes, so filter choices are read again."
    )

    shared = param.List(
        default=[],
        doc="""
        The Filter nodes feeding every view, as (instance id, title). The
        filter bar shows them once instead of a chip on each tile.""",
    )

    def __init__(self, editor, **params):
        super().__init__(**params)
        self._editor = weakref.ref(editor)
        # The predicates handed to each view, by instance id.
        self._applied: dict[str, dict[str, Predicate]] = {}
        self.queries = SelectionQueries()
        self._queryables = weakref.WeakValueDictionary()
        self.selection_sources: set[str] = set()
        self._published: dict[str, Selection] = {}
        self._linked: dict[str, tuple[Selection, ...]] = {}
        self._selection_errors: dict[str, dict[str, str]] = {}
        self._notes: dict[str, tuple] = {}
        # Why a filter could not be applied to an input of a view, by view, input and column.
        self._mismatched: dict[str, dict[str, dict[str, str]]] = {}
        # The filters a view applying them itself reported it could not apply, by view and column.
        self._reported: dict[str, dict[str, str]] = {}
        # The columns each view applying filters itself declared when last asked.
        self._declared: dict[str, set[str] | None] = {}
        # Views whose hand-over is running, those that requested their filters during it,
        # and those being handed them once more for that request, which ignore further ones.
        self._handing: set[str] = set()
        self._deferred: set[str] = set()
        self._replaying: set[str] = set()
        # What apply() last worked out, which the notes of a single view reuse.
        self._active: dict[str, Predicate] = {}
        self._targets: set[str] = set()
        self._chips: dict[str, list[tuple[str, str]]] = {}
        # The views _sync_chips last looked at, those of them with columns,
        # and those whose inputs changed since, so their columns are read again.
        self._chip_views: frozenset[str] = frozenset()
        self._data_views: set[str] = set()
        self._chip_stale: set[str] = set()
        self._hold_depth = 0
        self._held_revision = False
        self._held_chips = False
        self._held_notes: set[str] = set()
        self._held_bar_sync = False
        self._syncing_bars_now = False
        self._bars: weakref.WeakSet[FilterBar] = weakref.WeakSet()
        self._batch_filter_cache: dict[t.Any, tuple[t.Any, t.Any, dict[str, str]]] | None = None
        self._batch_items: dict[str, dict[str, t.Any]] | None = None
        self.param.watch(lambda *_: self.apply(), ["filters", "values", "selections"])
        GlobalFilters._live.add(self)

    @contextmanager
    def hold(self):
        """Coalesce filter-bar scans, tile notes, and shared input filtering across a batch load."""
        outer = self._hold_depth == 0
        self._hold_depth += 1
        owns_cache = outer and self._batch_filter_cache is None
        if owns_cache:
            self._batch_filter_cache = {}
            self._batch_items = None
        try:
            yield
        except BaseException:
            self._hold_depth -= 1
            if outer:
                self._held_chips = False
                self._held_notes.clear()
                self._held_revision = False
                self._held_bar_sync = False
            raise
        else:
            self._hold_depth -= 1
            if owns_cache:
                self._batch_filter_cache = None
                self._batch_items = None
            if outer:
                self._flush_held()
        finally:
            if owns_cache:
                self._batch_filter_cache = None
                self._batch_items = None

    def _flush_held(self):
        editor = self.editor
        had_chips = self._held_chips
        pending_notes = list(self._held_notes)
        had_rev = self._held_revision
        had_bar = self._held_bar_sync
        self._held_chips = False
        self._held_notes.clear()
        self._held_revision = False
        self._held_bar_sync = False
        if had_chips and editor is not None:
            prev_shared = self.shared
            self._syncing_bars_now = True
            try:
                self._sync_chips(list(self._targets))
            finally:
                self._syncing_bars_now = False
            if self.shared != prev_shared:
                had_bar = True
        if pending_notes and editor is not None:
            for iid in pending_notes:
                if iid in self._targets or iid in self._notes:
                    self._sync_notes(iid)
        if had_bar:
            if had_rev:
                self._syncing_bars_now = True
                try:
                    self.revision += 1
                finally:
                    self._syncing_bars_now = False
            for bar in list(self._bars):
                bar._pending = False
                bar.sync()
        elif had_rev:
            self.revision += 1

    @classmethod
    def request(cls, component) -> bool:
        """Read the columns of *component* again and hand it its filters anew, wherever it is shown.

        See :func:`panel_flowdash.global_filters.request_filters`.
        """
        found = False
        for filters in list(cls._live):
            editor = filters.editor
            if editor is None:
                continue
            for iid, instance in list(editor._component_instances.items()):
                if instance is component:
                    found = True
                    filters.refresh(iid)
        return found

    @property
    def editor(self):
        return self._editor()

    # ------------------------------------------------------------------
    # Filters and values
    # ------------------------------------------------------------------

    def load(self, filters: list[dict]):
        """Show *filters*, keeping the current value of each filter whose starting value is the same."""
        filters = check_filters(filters)
        before = {f["column"]: f for f in self.filters}
        values = {}
        for entry in filters:
            column = entry["column"]
            old = before.get(column)
            if (
                old is not None
                and old.get("value") == entry.get("value")
                and column in self.values
            ):
                values[column] = self.values[column]
            else:
                values[column] = entry.get("value")
        with param.parameterized.batch_call_watchers(self):
            self.filters = filters
            self.values = values

    def set_value(self, column: str, value: t.Any):
        """Change the current value of the filter on *column*, e.g. as the viewer chose it.

        Raises
        ------
        KeyError
            If the dashboard has no filter on *column*.
        FilterError
            If *value* is not one the filter's widget takes.
        """
        entry = self.entry(column)
        if entry is None:
            raise KeyError(f"The dashboard has no filter on {column!r}.")
        value = check_value(value, self.widget(entry), f"filters.{column}.value")
        if self.values.get(column) != value:
            self.values = {**self.values, column: value}

    def entry(self, column: str) -> dict | None:
        return next((f for f in self.filters if f["column"] == column), None)

    def widget(self, entry: dict, schemas: dict[str, ColumnMeta] | None = None) -> str:
        """Return the widget of *entry*: its own, or the one the type of its column gives.

        *schemas*, from :meth:`column_schemas`, saves reading the views' schemas again.
        """
        if entry.get("widget"):
            return entry["widget"]
        column = entry["column"]
        meta = schemas.get(column) if schemas is not None else self.column_meta(column)
        return widget_for(entry, meta)

    def column_meta(self, column: str) -> ColumnMeta | None:
        """Return what the first view's data holding *column* says of it, None if none does."""
        for q, _ in self._unique_queryables():
            schema = q.schema()
            if column in schema:
                return schema[column]
        return None

    def column_schemas(self) -> dict[str, ColumnMeta]:
        """Return what the first view's data holding each column says of it, by column."""
        schemas: dict[str, ColumnMeta] = {}
        for q, _ in self._unique_queryables():
            for column, meta in q.schema().items():
                schemas.setdefault(column, meta)
        return schemas

    def column_types(self, schemas: dict[str, ColumnMeta] | None = None) -> dict[str, t.Any]:
        """Return what tells the type of each column the views' data holds, by column.

        That is its :class:`ColumnMeta` from *schemas* (see :meth:`column_schemas`), else
        the type a view applying filters itself declares for it, as a SQL tile does for
        the columns of its own result, else the type the ``columns`` reader of the port
        type it arrives at gives, as for a view declaring only names from data that is no
        Queryable, e.g. a pipeline.
        """
        types: dict[str, t.Any] = dict(self.column_schemas() if schemas is None else schemas)
        undeclared = []
        for iid in self.targets():
            declared = self._declared_types(iid)
            if declared is None:
                undeclared.append(iid)
                continue
            for name, kind in declared.items():
                types.setdefault(name, kind)
        for iid in undeclared:
            for port, value in self._port_values(iid):
                if value is None or is_queryable(value) or column_reader(port.type) is None:
                    continue
                try:
                    columns = columns_of(value, port.type) or []
                except Exception as exc:
                    logger.warning("Reading the column types of %r failed: %s", iid, exc)
                    continue
                for name, kind in columns:
                    if kind:
                        types.setdefault(name, kind)
        return types

    def active(self) -> dict[str, Predicate]:
        """Return the predicates of the filters with a value, by column."""
        active = {}
        for entry in self.filters:
            try:
                p = predicate(entry, self.values.get(entry["column"]), self.widget(entry))
            except (TypeError, ValueError) as exc:
                logger.warning("Ignoring the filter on %r: %s", entry["column"], exc)
                continue
            if p is not None:
                active[entry["column"]] = p
        return active

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------

    def targets(self) -> list[str]:
        """Return the instance ids of the views the dashboard shows, which global filters reach."""
        from panel_flowdash.ui import tile_layout

        editor = self.editor
        if editor is None:
            return []
        ids = [item["instance_id"] for item in tile_layout.grid_tiles(editor)]
        for area in (tile_layout.TOP, tile_layout.SIDEBAR):
            ids += [item["instance_id"] for item in tile_layout.area_items(editor, area)]
        return list(dict.fromkeys(ids))

    def _tile_item(self, editor, instance_id: str) -> dict[str, t.Any] | None:
        if editor is None:
            return None
        if self._batch_filter_cache is not None:
            items = self._batch_items
            if items is None or instance_id not in items:
                items = self._batch_items = {i["instance_id"]: i for i in editor._tile_items}
            return items.get(instance_id)
        return next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)

    def _inputs(self, instance_id: str) -> dict[str, t.Any]:
        """Return the values at the inputs of a node, as they arrive, before any global filter."""
        return {port.name: value for port, value in self._port_values(instance_id)}

    def _port_values(self, instance_id: str) -> list[tuple[t.Any, t.Any]]:
        """Return each input port of a node with the value arriving at it."""
        editor = self.editor
        state = editor._dataflow_graph.get_state(instance_id, outputs=False)
        item = self._tile_item(editor, instance_id)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        if state is None or spec is None:
            return []
        return [(p, getattr(state, p.name, None)) for p in spec.inputs if p.name in state.param]

    def _declare(self, instance_id: str) -> tuple[bool, t.Any]:
        """Return whether a view declares its columns, and what ``__flowdash_columns__`` returned."""
        instance = self.editor._component_instances.get(instance_id)
        declare = getattr(instance, "__flowdash_columns__", None)
        if not callable(declare):
            return False, None
        try:
            return True, declare()
        except Exception as exc:
            logger.warning("__flowdash_columns__ of %r failed: %s", instance_id, exc)
            return True, None

    def _declared_types(self, instance_id: str) -> dict[str, t.Any] | None:
        """Return the types a view gives the columns it declares, None if it names them only.

        A column it gives no type (None) is left out.
        """
        _, declared = self._declare(instance_id)
        if not isinstance(declared, Mapping):
            return None
        return {str(c): kind for c, kind in declared.items() if kind is not None}

    def columns(self, instance_id: str) -> set[str] | None:
        """Return the columns a view can be filtered on, None while it does not know them."""
        declares, declared = self._declare(instance_id)
        if declares:
            return None if declared is None else {str(c) for c in declared}
        values = list(self._inputs(instance_id).values())
        if not any(is_queryable(v) for v in values):
            return None
        return frame_columns(values)

    def summarizes(self, instance_id: str) -> bool:
        """Return whether a view shows numbers worked out upstream, e.g. a KPI, rather than rows.

        Such a view has a number arriving along an edge at one of its inputs, and no
        DataFrame at any: a global filter cannot reach the rows the number came
        from. A number set on the view itself is not worked out from rows.
        """
        editor = self.editor
        instance = editor._component_instances.get(instance_id)
        if instance is None or accepts_filters(instance):
            return False
        item = self._tile_item(editor, instance_id)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        graph = editor._dataflow_graph
        state = graph.get_state(instance_id, outputs=False)
        if spec is None or state is None:
            return False
        found = False
        for port in spec.inputs:
            value = getattr(state, port.name, None) if port.name in state.param else None
            if is_queryable(value):
                return False
            if (
                value is not None
                and normalize_port_type(port.type) in _NUMBER_TYPES
                and not isinstance(value, param.ReactiveError)
                and graph.is_wired(instance_id, port.name)
            ):
                found = True
        return found

    def queryable_for(self, value) -> Queryable | None:
        """Return the editor's adapter while any view still holds this frame."""
        native = value
        if type(value) is NarwhalsQueryable or isinstance(value, (nw.DataFrame, nw.LazyFrame)):
            native = value.to_native()
        cached = self._queryables.get(id(native))
        if cached is not None and cached.to_native() is native:
            return cached
        q = try_as_queryable(value)
        if type(q) is not NarwhalsQueryable:
            return q
        shared = _EditorQueryable(q.frame)
        self._queryables[id(native)] = shared
        return shared

    def _unique_queryables(self) -> list[tuple[Queryable, int]]:
        # Views sharing an upstream frame otherwise re-scan the same rows once per view.
        by_id: dict[int, list[t.Any]] = {}
        for iid in self.targets():
            for v in self._inputs(iid).values():
                vid = id(v)
                entry = by_id.get(vid)
                if entry is not None:
                    if entry[1] is not None:
                        entry[2] += 1
                    continue
                q = self.queryable_for(v)
                by_id[vid] = [v, q, 1]
        return [(q, count) for _v, q, count in by_id.values() if q is not None]

    def _declared_values(self, column: str, counted: set[Queryable]) -> list:
        """Return what self-filtering views report beyond their ordinary inputs."""
        reported = []
        for iid in self.targets():
            instance = self.editor._component_instances.get(iid)
            values = getattr(instance, "__flowdash_column_values__", None)
            if not callable(values):
                continue
            adapter = getattr(instance, "_input_adapter", None)
            if (
                isinstance(adapter, _EditorQueryable)
                and adapter in counted
                and getattr(values, "__func__", None)
                is QueryableFilterTarget.__flowdash_column_values__
            ):
                continue
            try:
                result = values(column)
            except Exception as exc:
                logger.warning("__flowdash_column_values__ of %r failed: %s", iid, exc)
                continue
            if result is not None:
                reported.append(result)
        return reported

    def options(self, column: str) -> list:
        """Return the values a select filter on *column* offers."""
        unique_qs = [q for q, _ in self._unique_queryables()]
        options = dict.fromkeys(column_options(unique_qs, column))
        counted = {q for q in unique_qs if isinstance(q, _EditorQueryable)}
        for values in self._declared_values(column, counted):
            options.update(dict.fromkeys(values))
        try:
            options = sorted(options)
        except TypeError:
            options = sorted(options, key=str)
        return options[:MAX_OPTIONS]

    def span(self, column: str) -> tuple | None:
        """Return the smallest and largest value a range filter on *column* spans.

        Views whose column cannot be compared with the others', e.g. text
        where most hold numbers, are left out.
        """
        spans: list[tuple | None] = []
        counted = set()
        for q, count in self._unique_queryables():
            if isinstance(q, _EditorQueryable):
                counted.add(q)
            s = queryable_span(q, column)
            if s is not None:
                spans.extend([s] * count)
        spans += [tuple(v) for v in self._declared_values(column, counted) if len(v) == 2]
        return comparable_span(spans)

    def available_columns(self) -> list[str]:
        """Return the columns of the views' data that have no filter yet, for adding one."""
        taken = {f["column"] for f in self.filters}
        columns: set[str] = set()
        for iid in self.targets():
            columns |= self.columns(iid) or set()
        return sorted(c for c in columns if c not in taken)

    def publish(self, instance_id: str, selection: t.Any):
        """Publish the current output, including for components that omit the source id."""
        if isinstance(selection, Selection) and not selection.empty:
            if selection.source != instance_id:
                selection = replace(selection, source=instance_id)
            self._published[instance_id] = selection
        elif self._published.pop(instance_id, None) is None:
            return
        if instance_id not in self._targets:
            return
        # Interrupt superseded reads before preparing any new filter on the
        # same connection, regardless of which tile receives the brush first.
        for iid in self.queries.pending_nodes:
            if self._selections_for(iid) != self._linked.get(iid, ()):
                self.queries.cancel(iid)
        for iid in self._targets:
            instance = self.editor._component_instances.get(iid)
            if instance is not None and self._update(iid, instance, self.predicates_for(iid)):
                self._sync_notes(iid)

    def can_link(self, iid: str) -> bool:
        """Only views and selection producers participate, never upstream transforms."""
        if iid in self.selection_sources:
            return True
        item = self._tile_item(self.editor, iid)
        return item is not None and self.editor._node_role(item["component_id"]) == "view"

    def selection_may_reach(self, iid: str) -> bool:
        """Whether a selection can reach a shown view, from itself or a linked source.

        Answers True unless every source that could reach it says it cannot select.
        """
        editor = self.editor
        targets = set(self.targets())
        if editor is None or iid not in targets or not self.can_link(iid):
            return True
        instances = editor._component_instances
        return any(
            source in targets
            and self._shares_group(source, iid)
            and may_select(instances.get(source))
            for source in self.selection_sources
        )

    def _shares_group(self, source: str, iid: str) -> bool:
        """Whether a selection group links *source* to view *iid*, neither excluded."""
        return any(
            iid not in group.get("exclude", ()) and source not in group.get("exclude", ())
            for group in self.selections or [{}]
        )

    def _selections_for(self, iid: str) -> tuple[Selection, ...]:
        if not self._published or iid not in self._targets or not self.can_link(iid):
            return ()
        return tuple(
            sel
            for source, sel in self._published.items()
            if source in self._targets and self._shares_group(source, iid)
        )

    def _apply_selections(self, iid: str, instance, incoming: tuple[Selection, ...]):
        self._selection_errors.pop(iid, None)
        apply = getattr(instance, "__flowdash_apply_selections__", None)
        if not callable(apply):
            return
        sources = [sel.source for sel in incoming]
        try:
            skipped = skipped_filters(apply(incoming), sources)
        except Exception as exc:
            logger.error("Applying selections to %r failed: %s", iid, exc)
            skipped = dict.fromkeys(sources, f"failed: {exception_text(exc)}")
        if skipped:
            self._selection_errors[iid] = skipped

    def predicates_for(self, instance_id: str) -> dict[str, Predicate]:
        """Return the predicates a view gets now: the active filters it has not opted out of."""
        if instance_id not in self._applied:
            return {}
        return self._applied[instance_id]

    def _filtered(
        self, instance_id: str, values: dict[str, t.Any], predicates: dict[str, Predicate]
    ) -> dict[str, t.Any]:
        """Filter the DataFrames among *values*, noting the filters a view's column cannot take."""
        mismatched = self._mismatched.setdefault(instance_id, {})
        filtered = {}
        editor = self.editor
        instance = editor._component_instances.get(instance_id) if editor else None
        item = self._tile_item(editor, instance_id)
        spec = editor._component_specs.get(item["component_id"]) if item and editor else None
        extra = (
            selection_predicates(self._linked.get(instance_id, ()))
            if needs_input_filtering(instance)
            else ()
        )
        cache = self._batch_filter_cache
        pred_key: tuple[Predicate, ...] | None = None
        if cache is not None:
            try:
                pred_key = (*predicates.values(), *extra)
                hash(pred_key)
            except TypeError:
                pred_key = None
        for name, value in values.items():
            try:
                # Sibling views sharing an upstream frame and predicates share the
                # resulting filtered frame object, matching unfiltered inputs.
                cached_entry = (
                    cache.get((id(value), pred_key))
                    if (cache is not None and pred_key is not None)
                    else None
                )
                if cached_entry is not None and cached_entry[0] is value:
                    _, filtered_val, problems = cached_entry
                else:
                    q = self.queryable_for(value)
                    filtered_val, problems = filter_frame_checked(
                        q if isinstance(q, _EditorQueryable) else value,
                        predicates,
                        unwrap=False,
                        selection_predicates=extra,
                    )
                    if filtered_val is q:
                        filtered_val = value
                    if not _implements_queryable(value) and isinstance(
                        filtered_val, NarwhalsQueryable
                    ):
                        filtered_val = (
                            filtered_val.frame
                            if isinstance(value, (nw.DataFrame, nw.LazyFrame))
                            else filtered_val.to_native()
                        )
                    if cache is not None and pred_key is not None:
                        cache[(id(value), pred_key)] = (value, filtered_val, problems)
                if (
                    not _implements_queryable(value)
                    and _implements_queryable(filtered_val)
                    and (
                        getattr(filtered_val, "_cell_mask", None) is None
                        or not _port_adapts_queryable(instance, name, spec)
                    )
                ):
                    if (dataset := queryable_dataset(filtered_val)) is not None:
                        filtered_val = dataset
                filtered[name] = filtered_val
            except Exception as exc:
                logger.error("Filtering input %r of %r failed: %s", name, instance_id, exc)
                filtered[name] = value
                problems = dict.fromkeys(predicates, "could not be filtered by the data source")
            if problems:
                mismatched[name] = problems
            else:
                mismatched.pop(name, None)
        if not mismatched:
            self._mismatched.pop(instance_id, None)
        return filtered

    def mismatched(self, instance_id: str) -> dict[str, str]:
        """Return why the filters a view's data cannot be compared with were not applied, by column."""
        reasons: dict[str, str] = {}
        for problems in self._mismatched.get(instance_id, {}).values():
            for column, reason in problems.items():
                reasons.setdefault(column, reason)
        return reasons

    def filter_inputs(self, instance_id: str, values: dict[str, t.Any]) -> dict[str, t.Any]:
        """Return the input *values* of a view with its global filters applied to its DataFrames.

        A filter a column cannot be compared with, e.g. a range of numbers on
        text, is left out for that view, whose tile then says so.
        """
        predicates = self._applied.get(instance_id)
        if not predicates and instance_id not in self._linked:
            return values
        instance = self.editor._component_instances.get(instance_id)
        if accepts_filters(instance):
            return values
        return self._filtered(instance_id, values, predicates or {})

    def inputs_changed(self, instance_id: str, names: t.Iterable[str]):
        """Note that new values arrived at a view's inputs, which may change its columns and notes.

        A view applying filters itself is asked for its columns again, since
        any input, e.g. a query, can change them.
        """
        self._chip_stale.add(instance_id)
        if not self.filters and instance_id not in self._linked:
            return
        instance = self.editor._component_instances.get(instance_id)
        if accepts_filters(instance) and self.columns(instance_id) != self._declared.get(
            instance_id
        ):
            # The input already refreshed the view. Sending an empty set of
            # filters when there was nothing to clear would run its query again.
            self.refresh(
                instance_id, force=instance_id in self._applied or instance_id in self._linked
            )
            return
        state = self.editor._dataflow_graph.get_state(instance_id, outputs=False)
        if state is None:
            return
        if not any(is_queryable(getattr(state, n, None)) for n in names):
            # A number arriving at a KPI may give it the hint, or take it away.
            if instance_id in self._targets and (
                instance_id in self._notes or self.summarizes(instance_id)
            ):
                if self._hold_depth > 0:
                    self._held_notes.add(instance_id)
                else:
                    self._sync_notes(instance_id)
            return
        if self._hold_depth > 0:
            self._held_revision = True
            if instance_id in self._targets:
                self._held_notes.add(instance_id)
            return
        self.revision += 1
        if instance_id in self._targets:
            self._sync_notes(instance_id)

    def _reaching(self, instance_id: str, instance, targets: set[str]) -> dict[str, Predicate]:
        """Return the active filters that reach a view, reading the columns of one filtering itself."""
        reaching = {}
        if instance_id in targets:
            reaching = {
                c: p
                for c, p in self._active.items()
                if instance_id not in (self.entry(c) or {}).get("exclude", ())
            }
        if accepts_filters(instance):
            columns = self._declared[instance_id] = self.columns(instance_id)
            reaching = {c: p for c, p in reaching.items() if c in (columns or ())}
        return reaching

    def _update(self, instance_id: str, instance, reaching: dict[str, Predicate], force=False):
        incoming = self._selections_for(instance_id)
        filters_changed = force or reaching != self._applied.get(instance_id, {})
        linked_changed = incoming != self._linked.get(instance_id, ()) or (
            force and bool(incoming)
        )
        if not filters_changed and not linked_changed:
            return False
        if incoming:
            self._linked[instance_id] = incoming
        else:
            self._linked.pop(instance_id, None)
        if reaching:
            self._applied[instance_id] = reaching
        else:
            self._applied.pop(instance_id, None)
        self._handing.add(instance_id)
        try:
            if filters_changed or needs_input_filtering(instance):
                self._hand_over(instance_id, instance, reaching)
            if linked_changed:
                self._apply_selections(instance_id, instance, incoming)
        finally:
            self._handing.discard(instance_id)
        if instance_id in self._deferred:
            # The view asked for its filters while taking them: hand them over once more.
            self._deferred.discard(instance_id)
            self._replaying.add(instance_id)
            try:
                targets = set(self.targets()) if self.filters else set()
                self._update(
                    instance_id, instance, self._reaching(instance_id, instance, targets), True
                )
            finally:
                self._replaying.discard(instance_id)
        return True

    def apply(self, only: t.Collection[str] | None = None):
        """Hand every view the predicates that reach it now, and update the notes on its tile.

        With *only*, just the views among those nodes, for an edit that cannot
        change what reaches any other view, such as one changing the config
        of *only*'s upstream nodes.
        """
        editor = self.editor
        if editor is None:
            return
        owns_cache = self._batch_filter_cache is None
        if owns_cache:
            self._batch_filter_cache = {}
            self._batch_items = None
        try:
            self._active = self.active()
            shown = self.targets()
            self._targets = set(shown)
            targets = self._targets if self.filters else set()
            for iid, instance in list(editor._component_instances.items()):
                if only is None or iid in only:
                    self._update(iid, instance, self._reaching(iid, instance, targets))
            for kept in (self._applied, self._reported, self._declared):
                for iid in [i for i in kept if i not in editor._component_instances]:
                    del kept[iid]
            if self._hold_depth > 0:
                self._held_chips = True
                self._held_notes.update(set(self._notes) | self._targets)
            else:
                chips = self._chips
                self._sync_chips(shown, only)
                for iid in set(self._notes) | self._targets:
                    if only is None or iid in only or chips.get(iid) != self._chips.get(iid):
                        self._sync_notes(iid)
        finally:
            if owns_cache:
                self._batch_filter_cache = None
                self._batch_items = None

    def refresh(self, instance_id: str, *, force: bool = True):
        """Read a view's columns again. By default, reapply even unchanged filters."""
        editor = self.editor
        instance = editor._component_instances.get(instance_id) if editor else None
        if instance is None:
            return
        if instance_id in self._handing:
            if instance_id not in self._replaying:
                self._deferred.add(instance_id)
            return
        if not self._active and self.filters:
            self._active = self.active()
        targets = set(self._targets) if self.filters else set()
        self._update(instance_id, instance, self._reaching(instance_id, instance, targets), force)
        # New columns may offer new filter choices, chips and notes.
        if self._hold_depth > 0:
            self._held_revision = True
            self._held_chips = True
            if instance_id in self._targets or instance_id in self._notes:
                self._held_notes.add(instance_id)
            return
        self.revision += 1
        self._sync_chips(list(self._targets))
        if instance_id in self._targets or instance_id in self._notes:
            self._sync_notes(instance_id)

    def _hand_over(self, instance_id: str, instance, predicates: dict[str, Predicate]):
        editor = self.editor
        if accepts_filters(instance):
            try:
                result = instance.__flowdash_apply_filters__(dict(predicates))
                skipped = skipped_filters(result, predicates)
            except Exception as exc:
                logger.error("Applying the global filters to %r failed: %s", instance_id, exc)
                skipped = dict.fromkeys(predicates, f"failed: {exception_text(exc)}")
            if skipped:
                self._reported[instance_id] = skipped
            else:
                self._reported.pop(instance_id, None)
            return
        inputs = {
            name: value
            for name, value in self._inputs(instance_id).items()
            if is_queryable(value) and name in instance.param
        }
        if not inputs:
            self._mismatched.pop(instance_id, None)
            return
        values = self._filtered(instance_id, inputs, predicates)
        item = self._tile_item(editor, instance_id)
        spec = editor._component_specs.get(item["component_id"]) if item else None
        delivered: dict[str, t.Any] = {}
        for name, value in values.items():
            try:
                delivered[name] = deliver_inputs(instance, {name: value}, spec)[name]
            except Exception as exc:
                editor._report_input_error(instance_id, name, exc)
        if not delivered:
            return
        try:
            instance.param.update(delivered)
        except Exception as exc:
            if len(delivered) == 1:
                name = next(iter(delivered))
                editor._report_input_error(instance_id, name, exc)
            else:
                for name, value in delivered.items():
                    try:
                        setattr(instance, name, value)
                    except Exception as err:
                        editor._report_input_error(instance_id, name, err)

    def forget(self, instance_id: str):
        """Drop what is kept about a node that went away."""
        self._applied.pop(instance_id, None)
        self.queries.cancel(instance_id)
        self.selection_sources.discard(instance_id)
        self._published.pop(instance_id, None)
        self._linked.pop(instance_id, None)
        self._selection_errors.pop(instance_id, None)
        self._notes.pop(instance_id, None)
        self._mismatched.pop(instance_id, None)
        self._reported.pop(instance_id, None)
        self._declared.pop(instance_id, None)
        self._chips.pop(instance_id, None)
        self._data_views.discard(instance_id)
        self._chip_stale.discard(instance_id)
        self._chip_views = frozenset()

    # ------------------------------------------------------------------
    # Notes on tiles
    # ------------------------------------------------------------------

    def _sources(self) -> dict[str, list[str]]:
        sources: dict[str, list[str]] = {}
        for edge in self.editor._dataflow_graph.edges:
            sources.setdefault(edge["target"], []).append(edge["source"])
        return sources

    def local_filters(
        self, instance_id: str, sources: dict[str, list[str]] | None = None
    ) -> list[str]:
        """Return the instance ids of the Filter nodes upstream of a view, nearest first.

        A Filter node is a transform tagged ``filter``, such as the built-in filter by selection.
        """
        editor = self.editor
        items = {i["instance_id"]: i for i in editor._tile_items}
        sources = self._sources() if sources is None else sources
        found, seen, queue = [], {instance_id}, list(sources.get(instance_id, ()))
        while queue:
            iid = queue.pop(0)
            if iid in seen:
                continue
            seen.add(iid)
            queue += sources.get(iid, ())
            item = items.get(iid)
            spec = editor._component_specs.get(item["component_id"]) if item else None
            if spec is None or editor._node_role(item["component_id"]) != "transform":
                continue
            if "filter" in (spec.tags or ()):
                found.append(iid)
        return found

    def _sync_chips(self, shown: list[str], only: t.Collection[str] | None = None):
        """Work out the Filter nodes of each view, and those every view with data shares.

        A Filter node feeding every view would put the same chip on each
        tile, so the filter bar shows it once instead. With *only*, the
        columns of the other views are taken to be as they were last time,
        unless their inputs changed since.
        """
        editor = self.editor
        sources = self._sources()
        chips = {}
        for iid in shown:
            chips[iid] = [(n, editor._instance_title(n)) for n in self.local_filters(iid, sources)]
        views = frozenset(shown)
        if only is None or views != self._chip_views:
            only = views
        else:
            only = {*only, *self._chip_stale}
        known = self._data_views
        data_views = [
            iid
            for iid in shown
            if (self.columns(iid) is not None if iid in only else iid in known)
        ]
        self._chip_views, self._data_views = views, set(data_views)
        self._chip_stale.clear()
        shared: list[tuple[str, str]] = []
        if len(data_views) > 1:
            first = chips[data_views[0]]
            shared = [c for c in first if all(c in chips[iid] for iid in data_views[1:])]
        self._chips = {iid: [c for c in found if c not in shared] for iid, found in chips.items()}
        if shared != self.shared:
            self.shared = shared

    def notes(self, instance_id: str) -> tuple[list[tuple[str, str]], str, str]:
        """Return the chips of a view's own Filter nodes (id, title), its hint and the hint's detail.

        Filter nodes every view shares are left out, see :attr:`shared`.
        Reuses what :meth:`apply` last worked out, so a tile costs no more than its own view.
        """
        chips = self._chips.get(instance_id, [])
        hint = detail = ""
        if instance_id in self._targets:
            columns = self.columns(instance_id)
            instance = self.editor._component_instances.get(instance_id)
            summary = columns is None and self.summarizes(instance_id)
            if columns is not None or summary or accepts_filters(instance):
                mismatched = self.mismatched(instance_id)
                reported = self._reported.get(instance_id, {})
                _, skipped = resolve_view(
                    self.filters,
                    self._active,
                    instance_id,
                    columns,
                    mismatched,
                    reported,
                    summary=summary,
                )
                hint = hint_text(self.filters, skipped)
                detail = hint_detail(self.filters, skipped, mismatched, reported)
            missed = self._selection_errors.get(instance_id, {})
            linked = self._linked.get(instance_id)
            if linked and needs_input_filtering(instance):
                if summary:
                    missed = {
                        s.source: "this view shows a number worked out before the filters"
                        for s in linked
                    }
                elif columns is not None:
                    missed = skipped_selections(linked, self.mismatched(instance_id), columns)
            fallback = getattr(instance, "highlight_fallback", None)
            filter_peers = getattr(instance, "filter_selections", False)
            if (
                linked
                and fallback
                and (not filter_peers or any(s.source == instance_id for s in linked))
            ):
                hint = "; ".join(filter(None, (hint, "Not highlighted")))
                detail = "; ".join(filter(None, (detail, fallback)))
            skipped_by_action = {}
            for source, reason in missed.items():
                label = f"{self.editor.node_name(source)} selection"
                highlight = getattr(instance, "highlight_selections", False) and not (
                    filter_peers and source != instance_id
                )
                verb = "highlighted" if highlight else "filtered"
                skipped_by_action.setdefault(verb, []).append(label)
                detail = "; ".join(filter(None, (detail, f"{label}: {reason}")))
            for verb, labels in skipped_by_action.items():
                message = f"Not {verb} by {', '.join(labels)}"
                hint = "; ".join(filter(None, (hint, message)))
        return chips, hint, detail

    def refresh_filter_notes(self, instance_id: str, errors: Mapping[str, str]):
        """Record an asynchronous filter result without asking the view to read again."""
        skipped = skipped_filters(errors, self.predicates_for(instance_id))
        if skipped:
            self._reported[instance_id] = skipped
        else:
            self._reported.pop(instance_id, None)
        self._sync_notes(instance_id)

    def refresh_selection_notes(self, instance_id: str, errors: Mapping[str, str]):
        """Update skipped selections when a chart changes mode with a brush active."""
        linked = self._linked.get(instance_id, ())
        self._selection_errors[instance_id] = skipped_selections(linked, errors)
        self._sync_notes(instance_id)

    def _sync_notes(self, instance_id: str):
        editor = self.editor
        tile = editor._inspect_tiles.get(instance_id)
        notes = self.notes(instance_id)
        if not any(notes[:2]):
            self._notes.pop(instance_id, None)
        else:
            self._notes[instance_id] = notes
        if tile is not None:
            tile.set_filters(*notes)
        if (controls := getattr(editor, "_view_controls", None)) is not None:
            controls.sync_notes([instance_id])

    def shown_notes(self, instance_id: str) -> tuple[list[tuple[str, str]], str, str]:
        """Return the notes a view shows now, as :meth:`notes` last worked them out; empty without any."""
        return self._notes.get(instance_id, ([], "", ""))


class FilterBar(Viewer):
    """A widget for each global filter of a :class:`GlobalFilters`, and in edit mode a way to add and remove them."""

    filters = param.ClassSelector(class_=GlobalFilters, doc="The filters the bar shows.")

    editable = param.Boolean(default=False, doc="Whether filters can be added and removed.")

    has_content = param.Boolean(default=False, doc="Whether the bar shows anything.")

    def __init__(self, **params):
        super().__init__(**params)
        self._widgets: dict[str, tuple[t.Any, pn.Column]] = {}
        self._syncing = False
        self._pending = False
        self._chips: dict[tuple[str, str], pn.ui.Chip] = {}
        self._add = pn.ui.MenuButton(
            label="Add filter",
            icon="filter_alt",
            items=[],
            size="small",
            variant="text",
            margin=(10, 10),
            align="center",
            sx={"textTransform": "none"},
            css_classes=["fd-filter-add"],
            stylesheets=[*menu_stylesheets(), stylesheet("column-icon")],
        )
        self._add.on_click(self._on_add)
        # Its widgets are laid out in the row of controls the bar is shown in.
        self._row = pn.FlexBox(
            margin=0,
            css_classes=["fd-filter-bar"],
            stylesheets=[stylesheet("controls-inline")],
        )
        self.filters._bars.add(self)
        self.filters.param.watch(self._on_filters, ["filters", "revision", "shared"])
        self.filters.param.watch(self._on_values, "values")
        self.sync()

    def __panel__(self):
        """Render the bar."""
        return self._row

    @param.depends("editable", watch=True)
    def _on_editable(self):
        self.sync()

    def _on_filters(self, *events):
        # New data arrives at every view in turn, so the choices are read again once for all.
        if self.filters._syncing_bars_now:
            return
        if self.filters._hold_depth > 0:
            if any(e.name in ("filters", "shared") for e in events):
                self.filters._held_bar_sync = True
            else:
                self.filters._held_revision = True
            return
        if any(e.name in ("filters", "shared") for e in events):
            self.sync()
            return
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            self.sync()
        elif not self._pending:
            self._pending = True
            doc.add_next_tick_callback(self._sync_pending)

    def _sync_pending(self):
        self._pending = False
        self.sync()

    def _on_values(self, _event):
        self._syncing = True
        try:
            for column, (widget, _) in self._widgets.items():
                try:
                    self._show_value(widget, self.filters.values.get(column))
                except (TypeError, ValueError) as exc:
                    logger.warning("Cannot show the filter on %r: %s", column, exc)
        finally:
            self._syncing = False

    @pn.io.hold()
    def sync(self):
        """Build a widget for each filter, reusing those whose filter is unchanged."""
        state = self.filters
        objects = []
        live = set()
        schemas = state.column_schemas()
        types = state.column_types(schemas)
        for entry in state.filters:
            column = entry["column"]
            live.add(column)
            kind = state.widget(entry, schemas)
            dtype = types.get(column)
            key = (kind, filter_label(entry), column_type(dtype))
            cached = self._widgets.get(column)
            if cached is None or getattr(cached[0], "_fd_key", None) != key:
                widget = self._make_widget(entry, kind, dtype)
                widget._fd_key = key
                remove = pn.ui.IconButton(
                    icon="close",
                    description=f"Remove the {filter_label(entry)} filter",
                    size="small",
                    margin=0,
                    css_classes=["fd-filter-remove"],
                    stylesheets=[stylesheet("filter-remove")],
                )
                remove.on_click(lambda _event, c=column: self._remove(c))
                wrapper = pn.Column(
                    widget,
                    remove,
                    margin=0,
                    width=_FILTER_WIDTH + 20,
                    styles={"position": "relative"},
                    css_classes=["fd-filter", "fd-control-full"],
                    # On a phone a filter takes the row, as the controls beside it do.
                    stylesheets=[stylesheet("control-row")],
                )
                cached = self._widgets[column] = (widget, wrapper)
            widget, wrapper = cached
            wrapper[1].visible = self.editable
            self._syncing = True
            try:
                self._update_choices(widget, entry, kind)
                self._show_value(widget, state.values.get(column))
            except (TypeError, ValueError) as exc:
                # One filter whose values do not suit its widget must not take the bar down.
                logger.warning("Cannot show the filter on %r: %s", column, exc)
            finally:
                self._syncing = False
            objects.append(wrapper)
        for column in [c for c in self._widgets if c not in live]:
            del self._widgets[column]
        available = state.available_columns() if self.editable else []
        self._add.items = [self._add_item(column, types.get(column)) for column in available]
        self._add.visible = bool(available)
        # Once rendered, Add filter stays mounted while hidden, e.g. in view mode,
        # so switching modes does not build its menu again.
        if self._add.visible or (self._add._models and any(obj is self._add for obj in self._row)):
            objects.append(self._add)
        objects += self._shared_chips(state.shared)
        if list(self._row) != objects:
            self._row[:] = objects
        self.has_content = any(obj is not self._add or obj.visible for obj in objects)

    def _add_item(self, column: str, dtype: t.Any) -> dict:
        """Return the Add filter menu's item for *column*, its type's icon before it."""
        # No tooltip: MUI names a menu item by its tooltip while it shows, so
        # moving through the menu would read out types instead of columns.
        return {"label": column_label(column, dtype), "column": column}

    def _shared_chips(self, shared: list) -> list:
        """Return a chip for each Filter node feeding every view, reusing those already made."""
        chips = []
        for iid, title in shared:
            chip = self._chips.get((iid, title))
            if chip is None:
                chip = self._chips[(iid, title)] = role_chip(
                    f"{title} · all views",
                    "value",
                    icon="filter_alt",
                    description=f"Every view is filtered by {title}",
                    margin=(10, 10),
                    align="center",
                    css_classes=["fd-filter-shared"],
                )
            chips.append(chip)
        self._chips = {key: c for key, c in self._chips.items() if key in set(map(tuple, shared))}
        return chips

    def _make_widget(self, entry: dict, kind: str, dtype: t.Any):
        column = entry["column"]
        label = column_label(filter_label(entry), dtype)
        if kind == "range":
            span = self.filters.span(column)
            dates = span is not None and isinstance(span[0], dt.date)
            cls = pn.ui.DateRangeSlider if dates else pn.ui.RangeSlider
            # A date slider needs its bounds from the start.
            bounds = {"start": span[0], "end": span[1], "value": span} if dates else {}
            widget = cls(
                label=label, sizing_mode="stretch_width", margin=(10, 10), size="small", **bounds
            )
            widget.param.watch(lambda event: self._on_widget(column, event), "value_throttled")
        else:
            widget = OneLineMultiChoice(
                label=label,
                placeholder="All",
                max_items=MAX_OPTIONS,
                # As wide as its wrapper: a select's width, or the row on a phone.
                sizing_mode="stretch_width",
                # Material UI's own margin, as the selects among the controls have.
                margin=(5, 10),
                visual_size="small",
            )
            widget.param.watch(lambda event: self._on_widget(column, event), "value")
        widget.css_classes = [*widget.css_classes, "fd-filter-widget"]
        widget.stylesheets = [*widget.stylesheets, stylesheet("column-icon")]
        compact_inputs(widget)
        return widget

    def _update_choices(self, widget, entry: dict, kind: str):
        column = entry["column"]
        if kind == "range":
            span = self.filters.span(column)
            if span is None:
                widget.disabled = True
                return
            start, end = span
            if isinstance(start, pd.Timestamp):
                start, end = start.to_pydatetime(), end.to_pydatetime()
            elif hasattr(start, "item"):
                start, end = start.item(), end.item()
            if start == end:
                end = start + (dt.timedelta(days=1) if isinstance(start, dt.date) else 1)
            update = {"start": start, "end": end, "disabled": False}
            if isinstance(start, int) and isinstance(end, int):
                update["step"] = 1
            widget.param.update(update)
        else:
            options = self.filters.options(column)
            current = self.filters.values.get(column) or []
            widget.options = list(dict.fromkeys([*options, *current]))

    def _show_value(self, widget, value):
        if isinstance(widget, pn.ui.MultiChoice):
            value = list(value or [])
            if widget.value != value:
                widget.value = value
            return
        start, end = widget.start, widget.end
        if widget.disabled or start is None or end is None:
            return
        target = (start, end)
        if value is not None:
            try:
                lo, hi = value
                if isinstance(widget, pn.ui.DateRangeSlider):
                    bounds = (_to_datetime(lo, None), _to_datetime(hi, None))
                else:
                    bounds = (_to_number(lo), _to_number(hi))
            except (TypeError, ValueError):
                bounds = (None, None)
            target = tuple(
                limit if bound is None else min(max(bound, start), end)
                for bound, limit in zip(bounds, (start, end), strict=True)
            )
        if tuple(widget.value or ()) != target:
            widget.value = target

    def _on_widget(self, column: str, event):
        if self._syncing:
            return
        value = event.new
        if isinstance(event.obj, pn.ui.MultiChoice):
            value = list(value or []) or None
        elif value is not None:
            lo, hi = value
            start, end = event.obj.start, event.obj.end
            value = None if (lo, hi) == (start, end) else [plain_value(lo), plain_value(hi)]
        try:
            self.filters.set_value(column, value)
        except FilterError as exc:
            logger.warning("Ignoring the value of the filter on %r: %s", column, exc)
            if pn.state.notifications is not None:
                pn.state.notifications.warning(exc.reason)
            self._syncing = True
            try:
                self._show_value(event.obj, self.filters.values.get(column))
            finally:
                self._syncing = False

    def _on_add(self, item):
        column = item.get("column") if isinstance(item, dict) else None
        editor = self.filters.editor
        if column is None or editor is None:
            return
        entry = {"column": column}
        entry["widget"] = self.filters.widget(entry)
        editor.set_filters([*editor.filters, entry], label=f"Added the {column} filter")

    def _remove(self, column: str):
        editor = self.filters.editor
        if editor is None:
            return
        editor.set_filters(
            [f for f in editor.filters if f["column"] != column],
            label=f"Removed the {column} filter",
        )
