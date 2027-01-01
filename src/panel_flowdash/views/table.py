"""Built-in Table spec view backed by Narwhals, :class:`Queryable`, and Panel's Tabulator.

The node renders out of the box with an empty spec. The spec holds a curated
subset of Tabulator options validated against the input schema, with typed
built-in formatters (``FORMATTERS``) restricted to plain-value renderers that
never interpret cell data or formatter parameters as raw HTML.
"""

from __future__ import annotations

import copy
import typing as t
from collections.abc import Collection, Mapping

import narwhals as nw
import numpy as np
import panel as pn
from panel.io.model import JSCode

from panel_flowdash.queryable import ColumnMeta, NarwhalsQueryable, Predicate, Queryable
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.ui.number_widgets import CSS_COLOR
from panel_flowdash.views._geo import geometry_to_wkt, is_geodataframe
from panel_flowdash.views.base import PREVIEW_ROWS, SpecView, register_view, spec_param

TABLE_ID = "Views/Table"

LAYOUTS = {
    "Fit data": "fit_data_fill",
    "Fill tile": "fit_columns",
    "Stretch last column": "fit_data_stretch",
}

TABULATOR_LAYOUTS = (
    "fit_data",
    "fit_data_fill",
    "fit_data_stretch",
    "fit_data_table",
    "fit_columns",
)

FORMATTER_PARAMS: dict[str, tuple[str, ...]] = {
    "number": ("decimals",),
    "money": ("symbol", "symbolAfter", "decimals", "thousand", "decimal", "negativeSign"),
    "plaintext": (),
    "textarea": (),
    "progress": ("min", "max", "color", "legend", "legendColor", "legendAlign"),
    "star": ("stars",),
    "tickCross": ("allowEmpty", "allowTruthy"),
    "traffic": ("min", "max"),
    "color": (),
}

FORMATTERS = tuple(FORMATTER_PARAMS)
_COLOR_PARAMS = frozenset({"color", "legendColor"})

# Tabulator's formatters of numbers draw a missing value, which reaches the browser as NaN, as
# "NaN", an empty bar or no stars; each is wrapped to leave the cell empty instead. The wrapper
# calls ``lookupFormatter``, an internal of Tabulator's Format module (present in 6.x).
_EMPTY_WHEN_MISSING = {
    name: JSCode(
        "function(cell, params, onRendered) {"
        " const value = cell.getValue();"
        " if (value == null || (typeof value === 'number' && isNaN(value))) { return ''; }"
        f" return this.lookupFormatter({name!r}).call(this, cell, params, onRendered);"
        " }"
    )
    for name in ("money", "progress", "star", "traffic")
}
NUMBER_HINT = 'for thousands separators and decimals use {"type": "number", "decimals": 1}'
DIRECTIONS = ("asc", "desc")
#: The most rows a table page may show.
MAX_PAGE_SIZE = 10_000

OPTIONS = {
    "page_size": (
        f"rows per page, at most {MAX_PAGE_SIZE:,}; without it the table scrolls, and Panel "
        "pages more than 200 rows itself"
    ),
    "show_index": "whether to show the index column (default false)",
    "layout": f"how columns are sized: {', '.join(TABULATOR_LAYOUTS)}",
    "header_filters": "whether each column header has a filter",
    "frozen_columns": "columns kept in view while scrolling sideways",
    "hidden_columns": "columns not shown",
    "sorters": 'the initial sort, e.g. [{"field": "amount", "dir": "desc"}]; dir defaults to "asc"',
    "formatters": (
        'a formatter per column, a name or {"type": name, ...params}: '
        + "; ".join(
            f"{name} ({', '.join(params)})" if params else name
            for name, params in FORMATTER_PARAMS.items()
        )
    ),
    "titles": "a header per column",
    "widths": "a width in pixels per column",
}

DEFAULTS: dict[str, t.Any] = {"show_index": False, "layout": "fit_data_fill"}

_COLUMN_KEYS = ("frozen_columns", "hidden_columns", "sorters", "formatters", "titles", "widths")


def _is_int(value: t.Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _plain(value: t.Any) -> bool:
    """Return whether *value* contains no HTML delimiter characters."""
    return not isinstance(value, str) or not any(c in value for c in "<>&")


def _columns_of(spec: Mapping[str, t.Any], key: str) -> list[str]:
    value = spec.get(key)
    if key in ("frozen_columns", "hidden_columns"):
        return list(value) if isinstance(value, list) else []
    if key == "sorters":
        return (
            [s["field"] for s in value if isinstance(s, dict) and "field" in s]
            if isinstance(value, list)
            else []
        )
    return list(value) if isinstance(value, dict) else []


def table_fields(spec: t.Any) -> set[str]:
    """Return the column names explicitly referenced by a table *spec*."""
    if not isinstance(spec, dict):
        return set()
    return {str(c) for key in _COLUMN_KEYS for c in _columns_of(spec, key)}


def _check_formatter(column: str, formatter: t.Any) -> None:
    name = formatter.get("type") if isinstance(formatter, dict) else formatter
    if name not in FORMATTERS:
        raise ValueError(
            f"The formatter of {column!r} is {name!r}; use one of {', '.join(FORMATTERS)}, "
            f'as a name or as {{"type": name, ...params}}; {NUMBER_HINT}.'
        )
    if isinstance(formatter, dict):
        allowed = FORMATTER_PARAMS[name]
        for key, value in formatter.items():
            if key == "type":
                continue
            if key not in allowed:
                takes = f"takes {', '.join(allowed)}" if allowed else "takes no params"
                raise ValueError(
                    f"The {name} formatter of {column!r} {takes}, not {key!r}; {NUMBER_HINT}."
                )
            if not isinstance(value, (str, int, float, bool)) or not _plain(value):
                raise ValueError(
                    f"The formatter of {column!r} has {key}={value!r}; params are numbers, "
                    "true/false or text without HTML."
                )
            if key in _COLOR_PARAMS and not (
                isinstance(value, str) and CSS_COLOR.fullmatch(value.strip())
            ):
                raise ValueError(
                    f"{key} of {column!r} is {value!r}; it must be a CSS color such as "
                    '"steelblue", "#4682b4" or "rgb(70, 130, 180)".'
                )
            if key == "decimals" and (not _is_int(value) or not 0 <= value <= 10):
                raise ValueError(
                    f"decimals of {column!r} is {value!r}; it must be a whole number from 0 to 10."
                )


def check_table(spec: dict[str, t.Any] | None, columns: list[str]) -> dict[str, t.Any]:
    """Validate a table *spec* against *columns*, returning a copy or raising ``ValueError``."""
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise ValueError("A table spec is an object of Tabulator options.")
    unknown = [key for key in spec if key not in OPTIONS]
    if unknown:
        listed = "; ".join(f"{key}: {text}" for key, text in OPTIONS.items())
        raise ValueError(
            f"Unknown table option(s) {', '.join(map(repr, unknown))}. The options are {listed}."
        )
    page_size = spec.get("page_size")
    if page_size is not None and (not _is_int(page_size) or not 1 <= page_size <= MAX_PAGE_SIZE):
        raise ValueError(
            f"page_size is {page_size!r}; it must be a whole number of rows, from 1 to "
            f"{MAX_PAGE_SIZE:,}."
        )
    for key in ("show_index", "header_filters"):
        if key in spec and not isinstance(spec[key], bool):
            raise ValueError(f"{key} is {spec[key]!r}; it must be true or false.")
    if "layout" in spec and spec["layout"] not in TABULATOR_LAYOUTS:
        raise ValueError(
            f"layout is {spec['layout']!r}; it must be one of {', '.join(TABULATOR_LAYOUTS)}."
        )
    for key in ("frozen_columns", "hidden_columns"):
        if key in spec and not (
            isinstance(spec[key], list) and all(isinstance(c, str) for c in spec[key])
        ):
            raise ValueError(f"{key} must be a list of column names.")
    for key in ("formatters", "titles", "widths"):
        if key in spec and not isinstance(spec[key], dict):
            raise ValueError(f"{key} must map column names to values.")
    sorters = spec.get("sorters", [])
    if not isinstance(sorters, list) or not all(
        isinstance(s, dict)
        and isinstance(s.get("field"), str)
        and s.get("dir", "asc") in DIRECTIONS
        and set(s) <= {"field", "dir"}
        for s in sorters
    ):
        raise ValueError(
            'sorters must be a list like [{"field": "amount", "dir": "desc"}], dir "asc" or "desc".'
        )
    for column, formatter in (spec.get("formatters") or {}).items():
        _check_formatter(column, formatter)
    for column, title in (spec.get("titles") or {}).items():
        if not isinstance(title, str) or not _plain(title):
            raise ValueError(f"The title of {column!r} must be text without HTML.")
    titles = spec.get("titles") or {}
    names = set(columns)
    seen: dict[str, str] = {}
    for column, title in titles.items():
        if title in names and title != column:
            raise ValueError(f"The title of {column!r} is {title!r}, which is already a column.")
        if title in seen and seen[title] != column:
            raise ValueError(
                f"The titles of {seen[title]!r} and {column!r} are both {title!r}; "
                "each column needs its own title."
            )
        seen[title] = column
    for column, width in (spec.get("widths") or {}).items():
        if not _is_int(width) or width < 1:
            raise ValueError(
                f"The width of {column!r} is {width!r}; it must be a whole number of pixels."
            )
    if columns:
        missing = sorted(table_fields(spec) - set(columns))
        if missing:
            raise ValueError(
                f"No column(s) {', '.join(map(repr, missing))} in the input; "
                f"its columns are {', '.join(columns)}."
            )
    return copy.deepcopy(spec)


def _tabulator_formatter(formatter: t.Any, whole: bool) -> t.Any:
    params = dict(formatter) if isinstance(formatter, dict) else {"type": formatter}
    if params["type"] == "number":
        params = {
            "type": "money",
            "symbol": "",
            "precision": params.pop("decimals", 0 if whole else 2),
        }
    if params["type"] == "money" and "decimals" in params:
        params["precision"] = params.pop("decimals")
    if params["type"] in _EMPTY_WHEN_MISSING:
        return {**params, "type": _EMPTY_WHEN_MISSING[params["type"]]}
    return params if isinstance(formatter, dict) else formatter


def tabulator_options(
    spec: Mapping[str, t.Any],
    whole_columns: Collection[str] = (),
) -> dict[str, t.Any]:
    """Convert a checked table *spec* into ``pn.widgets.Tabulator`` constructor kwargs."""
    options: dict[str, t.Any] = {**DEFAULTS, **copy.deepcopy(dict(spec))}
    if options.get("formatters"):
        options["formatters"] = {
            column: _tabulator_formatter(formatter, column in whole_columns)
            for column, formatter in options["formatters"].items()
        }
    if options.get("sorters"):
        options["sorters"] = [{"dir": "asc", **sorter} for sorter in options["sorters"]]
    if options.get("page_size"):
        options["pagination"] = "remote"
    else:
        options.pop("page_size", None)
    return options


def frozen_column(spec: dict[str, t.Any]) -> t.Any:
    """Return the first frozen column; the setting edits one column only."""
    frozen = spec.get("frozen_columns")
    return frozen[0] if isinstance(frozen, list) and frozen else None


def set_frozen_column(spec: dict[str, t.Any], value: t.Any) -> None:
    """Write a single frozen column into *spec*, removing the key when None."""
    if value is None:
        spec.pop("frozen_columns", None)
    else:
        spec["frozen_columns"] = [value]


TABLE_SETTINGS: list[SpecSetting] = [
    SpecSetting(
        "page_size",
        label="Rows per page",
        widget="integer",
        group="Table",
        doc=(
            f"Show the rows in pages of this many, at most {MAX_PAGE_SIZE:,}. Left empty, the "
            "table scrolls in its tile, and Panel pages more than 200 rows by itself."
        ),
    ),
    SpecSetting(
        "layout",
        label="Column widths",
        widget="select",
        options=LAYOUTS,
        default=DEFAULTS["layout"],
        group="Table",
        restrict=False,
    ),
    SpecSetting(
        "frozen_columns",
        label="Freeze column",
        widget="select",
        group="Table",
        choices="columns",
        of="data",
        restrict=False,
        get=frozen_column,
        set=set_frozen_column,
        doc="A column kept in view while the table scrolls sideways. Only one can be set here.",
    ),
    SpecSetting(
        "show_index",
        label="Index column",
        widget="switch",
        default=DEFAULTS["show_index"],
        group="Table",
    ),
    SpecSetting(
        "header_filters",
        label="Column filters",
        widget="switch",
        default=False,
        group="Table",
        doc="A filter under each column header.",
    ),
]


def _whole_columns_from_frame(frame: nw.DataFrame[t.Any]) -> tuple[str, ...]:
    return tuple(str(c) for c in frame.columns if frame[c].dtype.is_integer())


#: The tag of a view that shows its input rows as they are, so an answer can show them on its Data tab.
ROWS_TAG = "rows"


def shows_rows(tags: t.Iterable[t.Any]) -> bool:
    """Whether a view's component *tags* mark it as one that shows its input rows, only sorted and trimmed.

    A view that reshapes its rows (groups, picks or renames columns) must not
    carry the tag: its answer would show the rows it was fed, not its own.
    """
    return any(str(tag).strip().lower() == ROWS_TAG for tag in tags)


def _lowered(values: t.Any) -> t.Any:
    """Return a column's values to sort by: strings lower-cased, as Tabulator sorts them."""
    if values.dtype.kind in "OSU":
        return values.map(lambda v: v.lower() if isinstance(v, str) else v)
    return values


def table_frame(frame: t.Any, spec: Mapping[str, t.Any] | None) -> t.Any:
    """Return a pandas *frame* as a Table view with *spec* shows it: sorted, without its hidden columns."""
    import pandas as pd

    if not spec or not isinstance(frame, pd.DataFrame):
        return frame
    columns = {str(c): c for c in frame.columns}
    sorters = [
        s
        for s in spec.get("sorters") or ()
        if isinstance(s, Mapping) and s.get("field") in columns
    ]
    if sorters:
        try:
            frame = frame.sort_values(
                [columns[s["field"]] for s in sorters],
                ascending=[s.get("dir", "asc") != "desc" for s in sorters],
                kind="stable",
                key=_lowered,
            )
        except (TypeError, ValueError):
            pass
    hidden = [columns[c] for c in spec.get("hidden_columns") or () if c in columns]
    return frame.drop(columns=hidden) if hidden else frame


def table_labels(
    spec: Mapping[str, t.Any] | None, labels: t.Callable[[str], str | None] | None
) -> t.Callable[[str], str | None] | None:
    """Return the column labels of a Table view: its spec's ``titles``, else *labels*."""
    titles = (spec or {}).get("titles")
    if not isinstance(titles, Mapping) or not titles:
        return labels

    def label(name: str) -> str | None:
        title = titles.get(name)
        if isinstance(title, str) and title.strip():
            return title
        return labels(name) if labels is not None else None

    return label


def _table_values(frame):
    pdf = frame.to_pandas()
    return geometry_to_wkt(pdf) if is_geodataframe(pdf) else pdf


def _page(q, page, size, order, filters, count=None):
    if filters:
        predicates = [
            Predicate(f["field"], "contains" if f["type"] == "like" else "eq", f["value"])
            for f in filters
        ]
        q, _ = q.apply_filters(predicates)
    if count is None:
        count = int(q.frame.select(nw.len().alias("n")).collect()["n"][0])
    page = min(page, max(1, (count + size - 1) // size))
    if order:
        q = q.sorted(order)
    relation = q.to_native().limit(size, (page - 1) * size)
    return NarwhalsQueryable(relation).to_frame(), count, page


def _page_size(size: t.Any, row_limit: int) -> int:
    size = size if _is_int(size) and size >= 1 else 25
    return min(size, MAX_PAGE_SIZE, row_limit)


def _has_live_query(table) -> bool:
    return bool(table.sorters or table.filters)


def _opaque_values(pdf) -> bool:
    """Whether a column or the index holds values a dtype comparison cannot tell apart.

    Object and extension columns can change type under an unchanged dtype, which breaks
    a sorter or filter the browser still holds, so those tables are rebuilt.
    """
    dtypes = [*pdf.dtypes, pdf.index.dtype]
    return any(not isinstance(d, np.dtype) or d.kind == "O" for d in dtypes)


class _PagedTable(pn.widgets.Tabulator):
    """Tabulator with a server-side count and an already paged value."""

    def __init__(self, value, count, **params):
        self.count = count
        self.count_valid = True
        super().__init__(value, pagination="remote", **params)

    @property
    def _length(self):
        return self.count

    def _get_data(self):
        return self._process_df_and_convert_to_cds(self.value)


@register_view(
    title="Table",
    icon="table_view",
    extensions=["tabulator"],
    description=(
        "A Tabulator table over any Narwhals frame or Queryable with global filter and row-limit "
        "push-down, paging, sorting, frozen/hidden columns, and typed safe formatters."
    ),
    summary="Paged, sortable table with typed column formatters.",
    tags=["table", ROWS_TAG],
    config=["row_limit"],
    default_size={"height": 400},
    min_size={"height": 200},
)
class Table(SpecView):
    """Built-in Tabulator table view over any Narwhals frame or :class:`Queryable`."""

    labelled = True

    spec = spec_param(
        "Tabulator options for the table; an empty spec shows every column. The options are "
        + "; ".join(f"{key}: {text}" for key, text in OPTIONS.items())
        + ".",
        settings=TABLE_SETTINGS,
    )

    requires_spec = False
    _empty = "No table yet"

    check_spec = staticmethod(check_table)
    spec_fields = staticmethod(table_fields)

    def _plan_view(self, spec, source, schema):
        if (
            not isinstance(source, NarwhalsQueryable)
            or not source.frame.implementation.is_duckdb()
        ):
            return super()._plan_view(spec, source, schema)
        size = _page_size(spec.get("page_size"), self.row_limit)
        order = self._sort_order(spec)
        cols = self._needed_columns(spec, schema)

        def read(q):
            return _page(q.select(cols) if cols else q, 1, size, order, [])

        def build(q, result):
            frame, count, _ = result
            self._last_frame, self._last_spec = frame, spec
            table = self._build_pane(spec, frame, q, count=count, size=size)
            table.param.watch(self._load_page, ["page", "page_size", "sorters", "filters"])
            return table

        return read, build

    def _selection_changed(self):
        table = self._rendered
        if isinstance(table, _PagedTable):
            self._load_page()
        elif isinstance(self._last_queryable, NarwhalsQueryable) and self._last_queryable.is_lazy:
            super()._selection_changed()
        elif isinstance(table, pn.widgets.Tabulator):
            q, self._unapplied_filters = self._apply_effective_filters(
                self._input_queryable(), self._effective_predicates()
            )
            self._last_queryable = q
            previous = self._truncated
            cols = self._needed_columns(self._last_spec, q.schema())
            frame = self._materialize(q, cols, self.row_limit, self._sort_order(self._last_spec))
            self._truncated = self.row_limit if len(frame) > self.row_limit else None
            self._last_frame = frame.head(self.row_limit) if self._truncated else frame
            table.param.update(value=_table_values(self._last_frame), page=1)
            if self._truncated != previous:
                self._sync_container()
        else:
            super()._selection_changed()

    def _load_page(self, *events):
        table = self._rendered
        if (
            self._loading_page
            or self._refresh_pending
            or not isinstance(table, _PagedTable)
            or (events and events[0].obj is not table)
        ):
            return
        source = self._input_queryable()
        predicates = self._effective_predicates()
        cols = self._needed_columns(self._last_spec, source.schema())
        page = table.page if events and events[0].name == "page" else 1
        # The browser may set the table's page size, so it is bounded here too.
        size = _page_size(table.page_size, self.row_limit)
        order = [(s["field"], s["dir"] == "desc") for s in table.sorters]
        filters = table.filters
        # A page turn can supersede an in-flight filter or selection query.
        if not events or any(event.name == "filters" for event in events):
            table.count_valid = False
        count = table.count if table.count_valid else None

        def fetch():
            q, errors = self._apply_effective_filters(source, predicates)
            return (
                q,
                errors,
                _page(q.select(cols) if cols else q, page, size, order, filters, count),
            )

        def display(result):
            self._last_queryable, self._unapplied_filters, data = result
            self._last_frame, table.count, number = data
            table.count_valid = True
            if self.editor is not None and self._linked_selections:
                self.editor._global_filters.refresh_selection_notes(
                    self.node_id(), self._unapplied_filters
                )
            self._loading_page = True
            try:
                table.param.update(value=_table_values(self._last_frame), page=number)
            finally:
                self._loading_page = False

        self._query(source, fetch, display)

    _loading_page = False

    def _needed_columns(
        self, spec: dict[str, t.Any], schema: Mapping[str, ColumnMeta]
    ) -> list[str] | None:
        hidden = set(spec.get("hidden_columns") or ())
        if not hidden:
            return None
        # Keep hidden columns that a sorter or frozen column still needs.
        pinned = set(spec.get("frozen_columns") or ()) | {
            s["field"] for s in spec.get("sorters") or () if isinstance(s, dict) and "field" in s
        }
        droppable = hidden - pinned
        if not droppable:
            return None
        keep = [c for c in schema if c not in droppable]
        return keep or None

    def _sort_order(self, spec: dict[str, t.Any]) -> list[tuple[str, bool]] | None:
        return [
            (s["field"], s.get("dir", "asc") == "desc")
            for s in spec.get("sorters") or ()
            if isinstance(s, dict) and "field" in s
        ] or None

    @property
    def truncation_note(self) -> str | None:
        """Say that sorting and column filters only see the rows that were loaded."""
        if self._truncated is None:
            return None
        return (
            f"Showing the first {self._truncated:,} rows; sorting and column filters "
            "apply to those rows only."
        )

    def _build_pane(
        self,
        spec: dict[str, t.Any],
        frame: nw.DataFrame[t.Any],
        queryable: Queryable,
        *,
        count=None,
        size=None,
    ) -> pn.widgets.Tabulator:
        whole = _whole_columns_from_frame(frame)
        opts = tabulator_options(spec, whole)
        titles = self._titles(spec, frame)
        if titles:
            opts["titles"] = titles
        # Drop pruned hidden columns from Tabulator's hidden_columns list so it never warns on missing ones.
        if opts.get("hidden_columns"):
            present = set(frame.columns)
            remaining = [c for c in opts["hidden_columns"] if c in present]
            if remaining:
                opts["hidden_columns"] = remaining
            else:
                opts.pop("hidden_columns", None)
        pdf = _table_values(frame)
        if count is not None:
            opts.pop("pagination", None)
            opts["page_size"] = size
            return _PagedTable(pdf, count, disabled=True, sizing_mode="stretch_both", **opts)
        # Sorters, header filters and formatters on screen refer to columns by name.
        layout = (
            opts,
            tuple(pdf.columns),
            tuple(pdf.dtypes),
            tuple(pdf.index.names),
            pdf.index.dtype,
        )
        shown = self._rendered
        if (
            type(shown) is pn.ui.Tabulator
            and getattr(shown, "_fd_layout", None) == layout
            and not (_has_live_query(shown) and _opaque_values(pdf))
        ):
            # Same schema and options: only the rows change in the table on screen.
            shown.param.update(value=pdf, page=1)
            return shown
        table = pn.ui.Tabulator(pdf, disabled=True, sizing_mode="stretch_both", **opts)
        table._fd_layout = layout
        return table

    def _display_frame(
        self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]
    ) -> nw.DataFrame[t.Any]:
        hidden = set(spec.get("hidden_columns") or ())
        keep = [c for c in frame.columns if c not in hidden]
        out = frame.select(keep) if keep and len(keep) != len(frame.columns) else frame
        titles = self._titles(spec, out)
        rename = {c: titles[c] for c in out.columns if c in titles and titles[c] != c}
        return out.rename(rename) if rename else out

    def _titles(self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any]) -> dict[str, str]:
        """Return each column's header: its title in *spec*, else the editor's label for it.

        A label that would repeat another column's name or header is left out.
        """
        titles = {str(c): str(title) for c, title in (spec.get("titles") or {}).items()}
        columns = [str(c) for c in frame.columns]
        labels = self._labels_for(c for c in columns if c not in titles)
        taken = set(columns) | set(titles.values())
        for column, label in labels.items():
            if label not in taken:
                titles[column] = label
                taken.add(label)
        return titles

    def _summary(self, spec: dict[str, t.Any], frame: nw.DataFrame[t.Any] | None) -> str:
        if frame is None:
            return "Table"
        shown = [c for c in frame.columns if c not in set(spec.get("hidden_columns") or ())]
        rows = len(frame)
        cols = f"{len(shown)} column{'' if len(shown) == 1 else 's'}"
        if self._truncated:
            return f"Table, first {rows:,} rows (more not shown), {cols}"
        return f"Table, {rows:,} row{'' if rows == 1 else 's'}, {cols}"

    def __export__(self, ctx: t.Any) -> t.Any:
        """Export the visible table columns with their configured titles via Narwhals."""
        if self._error:
            return ctx.failed()
        if self._last_frame is None:
            return None
        display = self._display_frame(self._last_spec or self.spec or {}, self._last_frame)
        return ctx.table(display, caption=self.truncation_note or "")

    def __flowdash_preview__(self, output: str | None = None) -> t.Any:
        """Return a bounded preview of the visible columns with configured titles."""
        if self._error:
            return None
        if self._rendered is None:
            return self._empty if self._connected else self._waiting
        if self._last_frame is None:
            return "Table"
        display = self._display_frame(
            self._last_spec or self.spec or {},
            self._last_frame.head(PREVIEW_ROWS),
        )
        return display.to_pandas()


__all__ = [
    "DEFAULTS",
    "DIRECTIONS",
    "FORMATTERS",
    "FORMATTER_PARAMS",
    "LAYOUTS",
    "NUMBER_HINT",
    "OPTIONS",
    "TABLE_ID",
    "TABLE_SETTINGS",
    "TABULATOR_LAYOUTS",
    "Table",
    "check_table",
    "frozen_column",
    "set_frozen_column",
    "table_fields",
    "tabulator_options",
]
