"""Shared base class and Narwhals/Queryable helpers for built-in FlowDash spec views."""

from __future__ import annotations

import copy
import datetime as dt
import decimal
import logging
import math
import typing as t
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence

import narwhals as nw
import numpy as np
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.config_check import CheckDiagnostic, CheckWarning
from panel_flowdash.dataflow_engine import failure_text
from panel_flowdash.global_filters import (
    _filter_request,
    selection_predicates,
    skipped_selections,
)
from panel_flowdash.queryable import (
    ColumnMeta,
    NarwhalsQueryable,
    Predicate,
    Queryable,
    _duckdb_lock,
    _is_na,
    _unwrap_scalar,
    apply_predicates,
    lazy_method,
    queryable_frame,
    queryable_span,
    try_as_queryable,
    vectorisable,
)
from panel_flowdash.registry import register
from panel_flowdash.report import PlaceholderHint
from panel_flowdash.selection import Selection
from panel_flowdash.spec_settings import problems as spec_settings_problems
from panel_flowdash.util import is_failure

logger = logging.getLogger("panel_flowdash")

#: Default maximum rows materialized by a built-in spec view.
DEFAULT_ROW_LIMIT = 100_000
#: The most rows a spec view may be set to materialize, as each is held in the server's memory.
MAX_ROW_LIMIT = 1_000_000
#: Rows shown in a node card preview.
PREVIEW_ROWS = 50


def spec_param(
    doc: str,
    settings: Sequence[t.Any] | None = None,
    **params: t.Any,
) -> param.Dict:
    """Return a ``param.Dict`` configured for FlowDash's spec editor and curated form."""
    metadata = {
        "flowdash": {
            "widget": "spec",
            "settings": list(settings or []),
            "two_way": True,
        }
    }
    return param.Dict(default={}, doc=doc, metadata=metadata, **params)


def _format_temporal(value: t.Any) -> str:
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="milliseconds")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def _clean_cell(value: t.Any) -> t.Any:
    """Return *value* as a JSON-safe plain Python scalar."""
    value = _unwrap_scalar(value)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return None
        return float(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return _format_temporal(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _column_values(series: nw.Series[t.Any]) -> list[t.Any]:
    """Return *series* as a list of JSON-safe Python values with dtype-specialized fast paths."""
    dtype = series.dtype
    raw = series.to_list()
    if dtype.is_integer() or dtype in (nw.Boolean, nw.String, nw.Categorical, nw.Enum):
        return [None if _is_na(v) else v for v in raw] if series.null_count() else raw
    if dtype.is_float():
        return [None if _is_na(v) or not math.isfinite(v) else v for v in raw]
    if isinstance(dtype, nw.Datetime) or dtype == nw.Datetime or dtype == nw.Date:
        out: list[t.Any] = []
        for v in raw:
            u = _unwrap_scalar(v)
            out.append(None if u is None else _format_temporal(u))
        return out
    return [_clean_cell(v) for v in raw]


def frame_to_columns(frame: nw.DataFrame[t.Any]) -> dict[str, t.Any]:
    """Keep dense numbers in arrays and preserve the JSON cell semantics of chart records."""
    columns = {}
    for series in frame.iter_columns():
        name = str(series.name)
        if name in columns:
            raise ValueError("DataFrame has duplicate column names.")
        dtype = series.dtype
        if vectorisable(dtype) or dtype == nw.Boolean:
            values = series.to_numpy()
            if values.dtype.kind in "biu" or (
                values.dtype.kind == "f" and np.isfinite(values).all()
            ):
                columns[name] = values
                continue
        elif (
            isinstance(dtype, nw.Datetime) and dtype.time_zone is None and not series.null_count()
        ):
            values = series.to_numpy()
            if values.dtype.kind == "M":
                columns[name] = np.datetime_as_string(values, unit="ms").tolist()
                continue
        columns[name] = _column_values(series)
    return columns


def frame_to_records(frame: nw.DataFrame[t.Any]) -> list[dict[str, t.Any]]:
    """Convert an eager Narwhals DataFrame to a list of JSON-safe record dicts without pandas."""
    raw_cols = list(frame.columns)
    cols = [str(c) for c in raw_cols]
    if len(set(cols)) != len(cols):
        raise ValueError("DataFrame has duplicate column names.")
    if not cols or len(frame) == 0:
        return []
    col_lists = [_column_values(series) for series in frame.iter_columns()]
    return [dict(zip(cols, row, strict=True)) for row in zip(*col_lists, strict=True)]


def schema_to_columns(schema: Mapping[str, ColumnMeta]) -> list[str]:
    """Return the column names of *schema* in order."""
    return [str(name) for name in schema]


def check_view_spec(
    config: Mapping[str, t.Any],
    inputs: Mapping[str, t.Any],
    *,
    settings: Sequence[t.Any] = (),
    check: Callable[[dict[str, t.Any], list[str]], t.Any] | None = None,
    warnings: Callable[[dict[str, t.Any]], list[str]] | None = None,
    requires_spec: bool = True,
) -> t.Any:
    """Validate a spec view's ``spec`` config against its declared settings and ``data`` schema."""
    data = inputs.get("data")
    spec = config.get("spec") or {}
    if not spec and requires_spec:
        return None
    if settings and spec:
        found = spec_settings_problems(spec, settings)
        if found:
            return " ".join(found)
    q = try_as_queryable(data) if data is not None and not is_failure(data) else None
    if q is None:
        return None
    columns = schema_to_columns(q.schema())
    if check is not None:
        try:
            check(spec, columns)
        except ValueError as exc:
            return CheckDiagnostic(str(exc), field="spec")
    if warnings is None:
        return None
    warn_list = [CheckWarning(w) for w in warnings(spec)]
    return warn_list or None


def _view_check(
    cls: type[SpecView],
) -> Callable[[Mapping[str, t.Any], Mapping[str, t.Any]], t.Any]:
    settings = (cls.param.spec.metadata or {}).get("flowdash", {}).get("settings") or []

    def check_view(config: Mapping[str, t.Any], inputs: Mapping[str, t.Any]) -> t.Any:
        return check_view_spec(
            config,
            inputs,
            settings=settings,
            check=cls.check_spec,
            warnings=cls.spec_warnings,
            requires_spec=cls.requires_spec,
        )

    check_view.__doc__ = f"Check a {cls.__name__} config against its input's columns."
    return check_view


def register_view(
    *,
    config: Sequence[str] | None = None,
    provides: Sequence[dict[str, t.Any]] | None = None,
    requires: Sequence[dict[str, t.Any]] | None = None,
    check_config: t.Any = None,
    tags: Sequence[str] | None = None,
    **options: t.Any,
) -> Callable[[type[SpecView]], type[SpecView]]:
    """Register a :class:`SpecView` subclass as a FlowDash component."""

    def decorator(cls: type[SpecView]) -> type[SpecView]:
        check = check_config if check_config is not None else _view_check(cls)
        in_ports = (
            list(requires)
            if requires is not None
            else [
                {"key": "data", "label": "Data", "type": "Queryable", "required": False},
            ]
        )
        return register(
            component=True,
            page=False,
            tags=["view", *(tags or ())],
            config=["spec", *(config or ())],
            check_config=check,
            requires=in_ports,
            provides=list(provides or ()),
            **options,
        )(cls)

    return decorator


class SpecView(Viewer):
    """Base class for built-in FlowDash spec views backed by Narwhals and :class:`Queryable`.

    Accepts any Narwhals-compatible frame (pandas, Polars eager/lazy, PyArrow,
    DuckDB, Ibis, ...) or :class:`~panel_flowdash.queryable.Queryable` on
    ``data``. Global filters constrain the source. Linked selections filter
    non-chart views and update highlights on charts without replacing the pane.
    """

    __abstract = True

    data = param.Parameter(
        default=None,
        doc="Tabular or gridded input: any Narwhals-compatible frame or Queryable.",
    )

    spec = spec_param("The view specification, without inline data.")

    row_limit = param.Integer(
        default=DEFAULT_ROW_LIMIT,
        bounds=(1, MAX_ROW_LIMIT),
        label="Row limit",
        doc="Maximum rows materialized from the input Queryable.",
    )

    highlight_selections: t.ClassVar[bool] = False
    highlight_fallback: str | None = None
    _linked_selections: tuple[Selection, ...] = ()
    _global_filters = param.Dict(default={}, precedence=-1)
    _unapplied_filters = param.Dict(default={}, precedence=-1)
    _error = param.String(default="", precedence=-1)
    _rendered = param.Parameter(default=None, precedence=-1)
    _connected = param.Boolean(default=False, precedence=-1)

    requires_spec: t.ClassVar[bool] = True
    themed: t.ClassVar[bool] = False
    labelled: t.ClassVar[bool] = False
    _waiting: t.ClassVar[str] = "Waiting for data"
    _empty: t.ClassVar[str] = "No view yet"
    _placeholder_note: t.ClassVar[str] = (
        "Cite the data or summary output feeding this view rather than the view itself."
    )

    def __init__(self, **params: t.Any) -> None:
        from panel_flowdash.editor import current_dashboard, current_node_id, placement_context

        self._may_default = placement_context() == "new"
        dashboard = current_dashboard()
        self._editor = None if dashboard is None else weakref.ref(dashboard)
        self._node_id = current_node_id()
        self._highlight_errors: Mapping[str, str] = {}
        self._projected_out: set[str] = set()
        self._flag_source: NarwhalsQueryable | None = None
        self._extra_columns: set[str] = set()
        self._last_frame: nw.DataFrame[t.Any] | None = None
        self._last_spec: dict[str, t.Any] | None = None
        self._last_queryable: Queryable | None = None
        self._truncated: int | None = None
        self._container = pn.Column(sizing_mode="stretch_both", margin=0)
        super().__init__(**params)
        editor = self.editor
        settings = getattr(editor, "settings", None)
        ref = weakref.ref(self)

        def refresh(*_events: t.Any) -> None:
            if (view := ref()) is not None:
                view._refresh()

        # The editor releases these subscriptions with the node's wiring.
        if self.themed and settings is not None and "color_scheme" in settings.param:
            settings.param.watch(refresh, "color_scheme")
        if self.labelled and editor is not None and "column_labels" in editor.param:
            editor.param.watch(refresh, "column_labels")
        self._refresh()

    @property
    def editor(self) -> t.Any:
        """The owning FlowDash editor, if mounted in one."""
        return None if self._editor is None else self._editor()

    def node_id(self) -> str | None:
        """Return the instance id of this node in its owning editor, if known."""
        if self._node_id is not None:
            return self._node_id
        editor = self.editor
        if editor is None:
            return None
        for iid, inst in getattr(editor, "_component_instances", {}).items():
            if inst is self:
                self._node_id = iid
                return iid
        return None

    def _color_scheme(self) -> str | None:
        scheme = getattr(getattr(self.editor, "settings", None), "color_scheme", None)
        return scheme if isinstance(scheme, str) and scheme else None

    def _labels_for(self, columns: Iterable[t.Any]) -> dict[str, str]:
        """Return the words the editor's ``column_labels`` labels *columns* with, by column.

        Columns it leaves unlabelled, or labels with their own name, are left out.
        """
        label = getattr(self.editor, "column_labels", None)
        if not callable(label):
            return {}
        found: dict[str, str] = {}
        for column in map(str, columns):
            try:
                text = label(column)
            except Exception as exc:
                logger.debug("column_labels failed for %r: %s", column, exc)
                continue
            if isinstance(text, str) and text.strip() and text.strip() != column:
                found[column] = text.strip()
        return found

    def __flowdash_placeholder_hint__(self) -> PlaceholderHint:
        """Report placeholder hint pointing to this view's data input."""
        return PlaceholderHint(upstream="data", note=self._placeholder_note)

    # Implements panel_flowdash.global_filters.FilterTarget.

    def _input_queryable(self) -> Queryable | None:
        if self.data is None or is_failure(self.data):
            return None
        return try_as_queryable(self.data)

    def __flowdash_columns__(self) -> list[str] | None:
        """Return the columns ``data`` can be filtered on, without materializing lazy inputs.

        Those of its schema, or the ones an input offering ``filterable_columns()``
        names, e.g. a query that also filters the rows it aggregates.
        """
        q = self._input_queryable()
        if q is None:
            return None
        declared = lazy_method(q, "filterable_columns")
        if declared is not None:
            columns = declared()
            return None if columns is None else [str(c) for c in columns]
        return schema_to_columns(q.schema())

    def __flowdash_column_values__(self, column: str) -> t.Any:
        """Return distinct values or numeric/temporal span for *column*.

        An input offering ``filter_values(column)`` answers for itself, e.g. for
        a column it filters on but does not return.
        """
        q = self._input_queryable()
        if q is None:
            return None
        declared = lazy_method(q, "filter_values")
        if declared is not None:
            return declared(column)
        schema = q.schema()
        meta = schema.get(column)
        if meta is None:
            return None
        if meta.kind in ("integer", "number", "datetime", "date"):
            return queryable_span(q, column)
        return q.distinct_values(column, limit=1000)

    _last_render: tuple | None = None

    def _render_key(self):
        return (
            id(self.data),
            copy.deepcopy(self.spec),
            self.row_limit,
            dict(self._global_filters),
            self._linked_selections,
        )

    def __flowdash_apply_filters__(
        self, filters: Mapping[str, Predicate]
    ) -> Mapping[str, str] | None:
        """Apply active global *filters* (already minus opt-outs) via Queryable push-down.

        The input's ``apply_filters`` takes every predicate, including those on
        columns only its ``filterable_columns()`` names, and reports the ones it
        could not apply.
        """
        incoming = dict(filters)
        requested = _filter_request.get() is self
        if requested:
            _filter_request.set(None)
        if (
            requested
            or incoming != self._global_filters
            or self._last_render != self._render_key()
        ):
            self._global_filters = incoming
            self._refresh(from_filters=True)
        return {k: v for k, v in self._unapplied_filters.items() if k in incoming} or None

    def __flowdash_apply_selections__(
        self, selections: Iterable[Selection]
    ) -> Mapping[str, str] | None:
        """Apply the intersection of all brushes alongside the active global filters."""
        incoming = tuple(selections)
        if self._linked_selections != incoming:
            self._linked_selections = incoming
            if self.highlight_selections:
                self._update_highlights()
            else:
                self._selection_changed()
        errors = self._highlight_errors if self.highlight_selections else self._unapplied_filters
        return skipped_selections(incoming, errors) or None

    def _selection_changed(self):
        self._refresh(from_selections=True)

    def _update_highlights(self) -> None:
        raise NotImplementedError

    def _query(self, source, fetch, apply):
        editor = self.editor
        if editor is None or not isinstance(source, NarwhalsQueryable) or not source.is_lazy:
            with _duckdb_lock(source):
                result = fetch()
            apply(result)
            return
        editor._global_filters.queries.submit(editor, self.node_id(), source, fetch, apply)

    # Hooks for subclasses to override.

    @staticmethod
    def check_spec(spec: dict[str, t.Any], columns: list[str]) -> dict[str, t.Any]:
        """Validate *spec* against *columns*, returning a normalized copy or raising ValueError."""
        return copy.deepcopy(spec)

    @staticmethod
    def spec_warnings(spec: dict[str, t.Any]) -> list[str]:
        """Return non-fatal warnings about *spec*."""
        return []

    @staticmethod
    def spec_fields(spec: t.Any) -> set[str]:
        """Return the column names *spec* reads, or an empty set for all columns."""
        return set()

    @staticmethod
    def default_spec(schema: Mapping[str, ColumnMeta]) -> dict[str, t.Any] | None:
        """Return a default spec from *schema*, or None to leave the view empty."""
        return None

    def _needed_columns(
        self, spec: dict[str, t.Any], schema: Mapping[str, ColumnMeta]
    ) -> list[str] | None:
        """Return columns to push down via projection, or None to fetch all columns."""
        return None

    def _sort_order(self, spec: dict[str, t.Any]) -> list[tuple[str, bool]] | None:
        """Return ``(column, descending)`` pairs to sort by before the row limit, or None."""
        return None

    def _materialize(
        self,
        q: Queryable,
        spec: dict[str, t.Any],
        schema: Mapping[str, ColumnMeta],
    ) -> nw.DataFrame[t.Any]:
        """Materialize *q* with projection and row limit push-down."""
        cols = self._needed_columns(spec, schema)
        if self.highlight_selections and cols is not None:
            # Keep brushed columns resident so moving or clearing a brush needs no fetch.
            self._extra_columns.update(
                p.field for p in selection_predicates(self._linked_selections) if p.op != "within"
            )
            keep = set(cols) | self._extra_columns
            cols = [c for c in schema if c in keep]
            self._projected_out = set(schema) - keep
        limit = self.row_limit
        sort = self._sort_order(spec)
        if self._projected_out and not sort and isinstance(q, NarwhalsQueryable):
            # Flags join by position. Check order while loading rows so a brush
            # never waits for the connection lock to read this setting.
            if not q.frame.implementation.is_duckdb() or q._duckdb_scalar(
                "current_setting('preserve_insertion_order')"
            ):
                self._flag_source = q
        if not limit:
            self._truncated = None
            return queryable_frame(q, columns=cols, limit=limit, sort=sort)
        frame = queryable_frame(q, columns=cols, limit=limit + 1, sort=sort)
        if len(frame) > limit:
            self._truncated = limit
            return frame.head(limit)
        self._truncated = None
        return frame

    @property
    def truncation_note(self) -> str | None:
        """Return a sentence saying the view shows only the first rows, or None if it shows all."""
        if self._truncated is None:
            return None
        return (
            f"Showing the first {self._truncated:,} rows; totals and other aggregates "
            "cover those rows only."
        )

    def _build_pane(
        self,
        spec: dict[str, t.Any],
        frame: nw.DataFrame[t.Any],
        queryable: Queryable,
    ) -> t.Any:
        """Build the Panel viewable for *spec* and materialized *frame*."""
        raise NotImplementedError

    def _effective_predicates(self) -> list[Predicate]:
        filters = list(self._global_filters.values())
        if not self.highlight_selections:
            filters.extend(selection_predicates(self._linked_selections))
        return filters

    def _apply_effective_filters(self, q: Queryable) -> tuple[Queryable, dict[str, str]]:
        filters = self._effective_predicates()
        if not filters:
            return q, {}
        filtered, unapplied = apply_predicates(q, filters)
        return filtered, {u.column: u.reason for u in unapplied}

    def _apply_default(self, q: Queryable) -> bool:
        """Populate a default spec on new placement if none is configured."""
        if self.spec:
            self._may_default = False
            return False
        editor = self.editor
        if editor is not None and (editor.preview or editor.read_only or not editor.editable):
            return False
        try:
            schema = q.schema()
        except Exception:
            return False
        if not schema:
            return False
        self._may_default = False
        try:
            default = self.default_spec(schema)
        except Exception:
            return False
        if not default:
            return False
        node_id = self.node_id()
        if editor is not None and node_id is not None:
            editor.set_default(node_id, {"spec": default})
            return bool(self.spec)
        self.spec = default
        return True

    @param.depends("data", "spec", "row_limit", watch=True)
    def _refresh(
        self, *_events: t.Any, from_selections: bool = False, from_filters: bool = False
    ) -> None:
        if self.editor is not None:
            self.editor._global_filters.queries.cancel(self.node_id())
        self._last_render = None
        raw = self.data
        self._projected_out.clear()
        self._flag_source = None
        if not from_selections:
            self._extra_columns.clear()
        self._truncated = None
        self._connected = raw is not None
        if raw is None:
            self._unapplied_filters = {}
            self._error = ""
            self._rendered = None
            self._last_frame = None
            self._last_spec = None
            self._last_queryable = None
            self._sync_container()
            return
        if is_failure(raw):
            self._unapplied_filters = {}
            self._error = f"The input failed: {failure_text(raw)}"
            self._rendered = None
            self._last_frame = None
            self._sync_container()
            return
        q = try_as_queryable(raw)
        if q is None:
            self._unapplied_filters = {}
            self._error = (
                f"Expected a DataFrame, Narwhals frame, or Queryable, got {type(raw).__name__}."
            )
            self._rendered = None
            self._last_frame = None
            self._sync_container()
            return
        if self._may_default and self._apply_default(q):
            return
        if self.requires_spec and not self.spec:
            self._unapplied_filters = {}
            self._error = ""
            self._rendered = None
            self._last_frame = None
            self._sync_container()
            return
        prev_unapplied = dict(self._unapplied_filters)
        try:
            schema = q.schema()
            columns = schema_to_columns(schema)
            checked = self.check_spec(self.spec or {}, columns)
            filtered_q, reported = self._apply_effective_filters(q)
            self._unapplied_filters = reported
            self._last_queryable = filtered_q
            with _duckdb_lock(filtered_q):
                pane = self._resolve_view(checked, filtered_q, schema)
            self._error = ""
            self._rendered = pane
            if self.highlight_selections and self._linked_selections:
                self._update_highlights()
            self._last_render = self._render_key()
        except Exception as exc:
            self._error = str(exc) or type(exc).__name__
            self._rendered = None
            self._last_frame = self._last_spec = self._last_queryable = None
            self._truncated = None
        if (
            not from_filters
            and not from_selections
            and self._unapplied_filters != prev_unapplied
            and (self._global_filters or self._linked_selections)
        ):
            # Filter and selection handovers return their notes directly.
            from panel_flowdash.ui.global_filters import GlobalFilters

            GlobalFilters.request(self)
        self._sync_container()

    def _resolve_view(
        self,
        checked_spec: dict[str, t.Any],
        filtered_q: Queryable,
        schema: Mapping[str, ColumnMeta],
    ) -> t.Any:
        """Materialize data and construct the Panel view; subclasses may override for datasets."""
        frame = self._materialize(filtered_q, checked_spec, schema)
        self._last_frame = frame
        self._last_spec = checked_spec
        return self._build_pane(checked_spec, frame, filtered_q)

    def _empty_state(self) -> pn.viewable.Viewable:
        from panel_flowdash.ui.text import markdown_pane
        from panel_flowdash.ui.tokens import m

        message = markdown_pane(self._empty, margin=m(0, 1))
        editor = self.editor
        if editor is None or not callable(getattr(editor, "edit_spec", None)):
            return pn.Column(
                message,
                sizing_mode="stretch_both",
                styles={"align-items": "center", "justify-content": "center"},
            )
        node_id = self.node_id()
        shown = editor.param.code_panel_node
        button = pn.ui.Button(
            label="Edit spec",
            icon="data_object",
            variant="outlined",
            size="small",
            css_classes=["fd-edit-spec"],
            visible=pn.bind(
                lambda editable, read_only, preview, cur: (
                    editable and not read_only and not preview and (cur is None or cur != node_id)
                ),
                editor.param.editable,
                editor.param.read_only,
                editor.param.preview,
                shown,
            ),
        )
        button.on_click(lambda _event: self.edit_spec())
        return pn.Column(
            message,
            button,
            sizing_mode="stretch_both",
            styles={"align-items": "center", "justify-content": "center"},
        )

    def edit_spec(self) -> bool:
        """Open this view's ``spec`` in the editor's code panel."""
        editor, node_id = self.editor, self.node_id()
        if editor is None or node_id is None:
            return False
        return bool(editor.edit_spec(node_id, "spec"))

    def _error_state(self) -> pn.viewable.Viewable:
        from panel_flowdash.ui.text import alert_pane, escape_markdown

        return alert_pane(
            escape_markdown(self._error), alert_type="danger", sizing_mode="stretch_width"
        )

    def _sync_container(self) -> None:
        if self._error:
            body = self._error_state()
        elif self._rendered is not None:
            body = self._rendered
        elif not self._connected:
            from panel_flowdash.ui.text import markdown_pane
            from panel_flowdash.ui.tokens import m

            body = pn.Column(
                markdown_pane(self._waiting, margin=m(0, 1)),
                sizing_mode="stretch_both",
                styles={"align-items": "center", "justify-content": "center"},
            )
        else:
            body = self._empty_state()
        objects = [body]
        note = self.truncation_note if body is self._rendered else None
        if note:
            from panel_flowdash.ui.text import alert_pane

            current = self._container.objects
            kept = current[1] if len(current) == 2 and current[0] is body else None
            if kept is not None and getattr(kept, "object", None) == note:
                # The pane was updated in place; the same note needs no new model.
                objects.append(kept)
            else:
                objects.append(
                    alert_pane(note, alert_type="warning", sizing_mode="stretch_width", margin=0)
                )
        current = self._container.objects
        if len(current) == len(objects) and all(
            a is b for a, b in zip(current, objects, strict=True)
        ):
            return
        self._container.objects = objects

    def _summary(self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any] | None) -> str:
        title = (
            getattr(getattr(type(self), "__panel_app_metadata__", None), "title", None) or "View"
        )
        if frame is None:
            return title
        n = len(frame)
        if self._truncated:
            return f"{title}, first {n:,} rows (more not shown)"
        return f"{title}, {n:,} row{'' if n == 1 else 's'}"

    def __flowdash_preview__(self, output: str | None = None) -> t.Any:
        """Return a lightweight preview for the node card without rematerializing."""
        if self._error:
            return None
        if self._rendered is None:
            return self._empty if self._connected else self._waiting
        return self._summary(self._last_spec or self.spec, self._last_frame)

    def __panel__(self) -> pn.Column:
        """Return the stable container holding this view's rendered output."""
        return self._container


class ChartView(SpecView):
    """A chart with independent controls for peer selections and its own brush."""

    __abstract = True

    filter_selections = param.Boolean(
        default=False,
        label="Filter instead of highlight",
        doc="""Filter the chart by other views' selections. Its own brush still highlights.""",
    )

    highlight_selections = True

    @param.depends("filter_selections", watch=True)
    def _selection_mode_changed(self) -> None:
        if not self._linked_selections:
            return
        self._update_highlights()
        if self.editor is not None:
            self.editor._global_filters.refresh_selection_notes(
                self.node_id(), self._highlight_errors
            )

    def _update_highlights(self) -> None:
        highlights, filters = [], []
        own = self.node_id()
        for selection in self._linked_selections:
            if self.filter_selections and selection.source != own:
                filters.append(selection)
            else:
                highlights.append(selection)
        predicates = () if self.highlight_fallback else selection_predicates(highlights)
        peers = selection_predicates(filters)
        if any(p.op != "within" and p.field in self._projected_out for p in (*predicates, *peers)):
            self._refresh(from_selections=True)
            return
        self._highlight_errors = self._highlight(predicates, peers)

    def _highlight(
        self, predicates: Sequence[Predicate], filters: Sequence[Predicate]
    ) -> Mapping[str, str]:
        raise NotImplementedError
