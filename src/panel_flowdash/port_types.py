"""Port type names, their aliases and the subtype rules connections are checked against.

Port types are plain strings: a ``type`` given in ``provides``/``requires``, or
the class name of the Parameter a Viewer port is introspected from. Different
spellings of one type (``"str"`` and ``"String"``, ``"DataFrame"`` and
``"pandas.DataFrame"``) normalize to one canonical name, and a source type
connects to a target type when they are equal or the source is registered as a
subtype of the target (an ``Integer`` output feeds a ``Number`` input).

The static check only rules out connections that can never work. The input's
Parameter still validates every value it receives at runtime.
"""

from __future__ import annotations

import hashlib
import inspect
import math
import numbers
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

ANY = "any"

_LOCK = threading.Lock()
# Lowercased spelling -> canonical name.
_ALIASES: dict[str, str] = {}
# Canonical name -> canonical names it is a direct subtype of.
_SUPERTYPES: dict[str, set[str]] = {}
# Canonical name -> what lists the columns of a value of that type.
_COLUMN_READERS: dict[str, Callable] = {}
# Canonical name -> registered handle color (CSS color string).
_COLORS: dict[str, str] = {}
# Canonical name -> built-in dark-theme handle color, used unless overridden.
_BUILTIN_LIGHT_COLORS: dict[str, str] = {}
_BUILTIN_DARK_COLORS: dict[str, str] = {}
# Canonical name -> the spelling it was first registered under, e.g. "DataFrame".
_NAMES: dict[str, str] = {}
# Canonical source type -> canonical target type -> converter.
_CONVERTERS: dict[str, dict[str, Converter]] = {}

_KNOWN_CUSTOM_COLORS: dict[str, tuple[str, str]] = {
    "lumen.source": ("#6D4C41", "#BCAAA4"),
    "lumen.pipeline": ("#0072B5", "#5AB4EE"),
}

_FALLBACK_PALETTE: tuple[tuple[str, str], ...] = (
    ("#0072B5", "#5AB4EE"),
    ("#2A9D8F", "#3FB8A9"),
    ("#8E24AA", "#CE93D8"),
    ("#D97706", "#F5B041"),
    ("#0284C7", "#38BDF8"),
    ("#4F46E5", "#818CF8"),
    ("#DB2777", "#F472B6"),
    ("#059669", "#34D399"),
    ("#6D4C41", "#BCAAA4"),
    ("#7C3AED", "#A78BFA"),
)


def _key(name: str) -> str:
    return name.strip().lower()


def register_port_type(
    name: str,
    *,
    aliases: Iterable[str] = (),
    subtype_of: Iterable[str] = (),
    columns: Callable | None = None,
    color: str | None = None,
) -> str:
    """Register a port type, its alternative spellings and the types it can feed.

    Registering a name again adds to its aliases and supertypes. Aliases and
    supertypes may be spelled any way that normalizes to a registered type;
    an unknown supertype is registered on the fly.

    Parameters
    ----------
    name
        Canonical name of the type, e.g. ``"Customer"``. Matched case-insensitively.
    aliases
        Other spellings of the same type, e.g. ``["crm.Customer"]``.
    subtype_of
        Types an output of this type may connect to, e.g. ``["Person"]``.
        Subtyping is transitive.
    columns
        For a tabular type that is not a DataFrame, e.g. a lazy query, a
        callable that lists the columns of a value without fetching rows:
        ``columns(value)`` returns column names, ``(name, type)`` pairs or a
        ``{name: type}`` dict. Config fields that offer the columns of an
        input of this type use it, see :class:`~panel_flowdash.Choices`.
        Subtypes inherit it.
    color
        Optional CSS color used for canvas handles of this port type.
        Subtypes inherit it unless they register their own.

    Returns
    -------
    str
        The canonical name ports of this type normalize to.

    Raises
    ------
    ValueError
        If an alias already names a different type, or the rule would make
        ``any`` a subtype of something.
    """
    with _LOCK:
        canonical = _ALIASES.get(_key(name), _key(name))
        if canonical == ANY and list(subtype_of):
            raise ValueError("'any' accepts every type and cannot be a subtype.")
        keys: list[str] = []
        for spelling in (name, *aliases):
            key = _key(spelling)
            existing = _ALIASES.get(key)
            if existing is not None and existing != canonical:
                raise ValueError(
                    f"Port type alias {spelling!r} already names {existing!r}, not {canonical!r}."
                )
            keys.append(key)
        for key in keys:
            _ALIASES[key] = canonical
        _NAMES.setdefault(canonical, name)
        supers = _SUPERTYPES.setdefault(canonical, set())
        for parent in subtype_of:
            parent_key = _ALIASES.setdefault(_key(parent), _key(parent))
            if parent_key != canonical:
                supers.add(parent_key)
        if columns is not None:
            _COLUMN_READERS[canonical] = columns
        if color is not None:
            _COLORS[canonical] = color
    return canonical


def port_type_color(name: str | None, *, dark: bool = False) -> str:
    """Return the handle color for *name*, using dark-mode adjustments when *dark* is True."""
    canonical = normalize_port_type(name)
    if canonical is None:
        canonical = ANY
    with _LOCK:
        registered = _COLORS.get(canonical)
        if registered is not None:
            if dark and registered == _BUILTIN_LIGHT_COLORS.get(canonical):
                return _BUILTIN_DARK_COLORS[canonical]
            return registered
        for parent in sorted(_supertypes(canonical) - {canonical}):
            parent_color = _COLORS.get(parent)
            if parent_color is not None:
                if dark and parent_color == _BUILTIN_LIGHT_COLORS.get(parent):
                    return _BUILTIN_DARK_COLORS[parent]
                return parent_color
    if canonical in _KNOWN_CUSTOM_COLORS:
        return _KNOWN_CUSTOM_COLORS[canonical][1 if dark else 0]
    digest = hashlib.blake2b(canonical.encode("utf-8"), digest_size=4).digest()
    pair = _FALLBACK_PALETTE[int.from_bytes(digest, "big") % len(_FALLBACK_PALETTE)]
    return pair[1 if dark else 0]


def column_reader(name: str | None) -> Callable | None:
    """Return the ``columns`` callable registered for a port type or the nearest supertype."""
    canonical = normalize_port_type(name)
    if canonical is None:
        return None
    with _LOCK:
        if canonical in _COLUMN_READERS:
            return _COLUMN_READERS[canonical]
        supers = sorted(_supertypes(canonical) - {canonical})
        return next((_COLUMN_READERS[s] for s in supers if s in _COLUMN_READERS), None)


def normalize_port_type(name: str | None) -> str | None:
    """Return the canonical name of a port type, or None for an untyped port.

    Unregistered names normalize to themselves, lowercased, so two ports with
    the same custom type name still connect.
    """
    if name is None or not name.strip():
        return None
    key = _key(name)
    return _ALIASES.get(key, key)


def is_registered_port_type(name: str | None) -> bool:
    """Return whether *name* is a registered port type or one of its aliases."""
    with _LOCK:
        return name is not None and _key(name) in _ALIASES


def _supertypes(canonical: str) -> set[str]:
    seen: set[str] = set()
    stack = [canonical]
    while stack:
        for parent in _SUPERTYPES.get(stack.pop(), ()):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def port_types_compatible(source: str | None, target: str | None) -> bool:
    """Return whether an output of type *source* may connect to an input of type *target*.

    An untyped port, or one typed ``any`` (``object``, a bare ``Parameter``,
    a ``Selector`` or ``ClassSelector`` whose value type the name does not
    tell), connects to anything; otherwise the types must be equal or *source*
    a registered subtype of *target*.
    """
    source_type = normalize_port_type(source)
    target_type = normalize_port_type(target)
    if source_type in (None, ANY) or target_type in (None, ANY):
        return True
    if source_type == target_type:
        return True
    with _LOCK:
        return target_type in _supertypes(source_type)


@dataclass(frozen=True)
class Converter:
    """Turns a value of one port type into another, see :func:`register_converter`."""

    source: str
    target: str
    convert: Callable
    describe: Callable | None = None
    _takes_node: bool = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        """Read once whether ``convert`` takes the source ``node``."""
        object.__setattr__(self, "_takes_node", _accepts_keyword(self.convert, "node"))

    def __call__(self, value: Any, node: Any = None) -> Any:
        if value is None:
            return None
        if self._takes_node:
            return self.convert(value, node=node)
        return self.convert(value)


def _accepts_keyword(fn: Callable, name: str) -> bool:
    try:
        parameters = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is p.VAR_KEYWORD for p in parameters)


def register_converter(
    source: str,
    target: str,
    convert: Callable,
    *,
    describe: Callable | None = None,
) -> Converter:
    """Register how an output of type *source* feeds an input of type *target*.

    A node declares one output, its result in its richest form, and FlowDash
    converts it to the type each input it is connected to requires, e.g. a
    query's lazy result to the DataFrame a table shows and on to the number a
    KPI shows. Converters chain, so registering ``A -> B`` lets an ``A``
    output feed every input a ``B`` output can.

    Parameters
    ----------
    source, target
        The port types converted between; spellings normalize as for
        :func:`register_port_type`.
    convert
        ``convert(value)`` returning the value in the target type. It may also
        take ``node``, the source component instance, e.g. to read a setting
        of its editor. Raise ``ValueError`` when the value does not fit the
        target, e.g. a table of many rows for a number: the edge then fails
        with that message instead of carrying nothing. It is not called with
        None.
    describe
        Optional ``describe(value)`` returning how the converted value reads
        to a person as plain text, e.g. ``"it as table `orders`"``, used in the
        line saying what each consumer receives ("**orders_sql** gets it as
        table `orders`"); a span in backticks is shown as code. Without one
        the value is summarized.

    Returns
    -------
    Converter
    """
    source_type, target_type = normalize_port_type(source), normalize_port_type(target)
    if source_type in (None, ANY) or target_type in (None, ANY):
        raise ValueError("Converters connect two named port types, not 'any'.")
    converter = Converter(source_type, target_type, convert, describe)
    with _LOCK:
        _CONVERTERS.setdefault(source_type, {})[target_type] = converter
    return converter


def conversion(source: str | None, target: str | None) -> list[Converter] | None:
    """Return the converters taking an output of type *source* to an input of type *target*.

    An empty list when no conversion is needed, as the types are compatible
    or one of them is untyped, and None when no chain of converters leads
    from one to the other. The shortest chain wins; a converter registered
    for a supertype of *source*, or to a subtype of *target*, applies too.
    Among chains of the same length, one ending at *target* itself wins over
    one ending at a subtype of it, so a source registering both ``DataFrame``
    and ``Queryable`` converters hands a ``Queryable`` input the latter.
    """
    if port_types_compatible(source, target):
        return []
    start, goal = normalize_port_type(source), normalize_port_type(target)
    with _LOCK:
        level: list[tuple[str, list[Converter]]] = [(start, [])]
        seen = {start}
        while level:
            nearest: list[Converter] | None = None
            following: list[tuple[str, list[Converter]]] = []
            for current, chain in level:
                for origin in (current, *sorted(_supertypes(current))):
                    for converter in _CONVERTERS.get(origin, {}).values():
                        step = [*chain, converter]
                        reached = converter.target
                        if reached == goal:
                            return step
                        if nearest is None and goal in _supertypes(reached):
                            nearest = step
                        if reached not in seen:
                            seen.add(reached)
                            following.append((reached, step))
            if nearest is not None:
                return nearest
            level = following
    return None


def conversion_targets(source: str | None) -> list[str]:
    """Return the types an output of type *source* converts to, nearest first, as registered."""
    start = normalize_port_type(source)
    if start in (None, ANY):
        return []
    found: list[str] = []
    with _LOCK:
        queue = deque([start])
        seen = {start}
        while queue:
            current = queue.popleft()
            for origin in (current, *sorted(_supertypes(current))):
                for target in _CONVERTERS.get(origin, {}):
                    if target not in seen:
                        seen.add(target)
                        found.append(_NAMES.get(target, target))
                        queue.append(target)
    return found


def convert_value(value: Any, chain: Iterable[Converter], node: Any = None) -> Any:
    """Run *value* through a chain of converters, as returned by :func:`conversion`."""
    for converter in chain:
        value = converter(value, node)
    return value


def table_conversion(port_type: str | None, target: str = "DataFrame") -> list[Converter] | None:
    """Return the converters reading an output of *port_type* as a table, or None if it is no table.

    Empty for a DataFrame, or a type registered as one, and None for an
    untyped output, which may hold anything. With ``target="Queryable"`` a
    source that converts to a Queryable stays one rather than being fetched.
    """
    if normalize_port_type(port_type) in (None, ANY):
        return None
    return conversion(port_type, target)


def single_number(frame: Any) -> Any:
    """Return the one number of a one-row, one-column table, raising ``ValueError`` otherwise.

    A finite real number only. FlowDash registers no ``DataFrame -> Number``
    converter, so a plain table dropped on a number input offers to pick a
    column and aggregate it; a component whose output is a query, e.g.
    ``SELECT SUM(x) FROM t``, can register ``register_converter("my.Query",
    "Number", lambda query: single_number(query.fetch()))`` to feed a KPI.
    """
    from panel_flowdash.queryable import (
        _implements_queryable,
        _is_pandas_dataframe,
        try_as_queryable,
    )

    if _implements_queryable(frame):
        cols = len(frame.schema())
        if cols != 1:
            raise ValueError(
                f"A number needs a result of one row of one number, got ? rows of {cols} "
                f"column{'' if cols == 1 else 's'}."
            )
        nw_df = frame.to_frame(limit=2)
        rows = len(nw_df)
        if rows != 1:
            raise ValueError(
                f"A number needs a result of one row of one number, got "
                f"{'more than 1 row' if rows > 1 else '0 rows'} of 1 column."
            )
        frame = nw_df.to_pandas()
    elif not _is_pandas_dataframe(frame) and (q := try_as_queryable(frame)) is not None:
        shape = getattr(frame, "shape", None)
        if isinstance(shape, tuple) and len(shape) == 2:
            if shape != (1, 1):
                rows, columns = shape
                raise ValueError(
                    f"A number needs a result of one row of one number, got {rows} row"
                    f"{'' if rows == 1 else 's'} of {columns} column{'' if columns == 1 else 's'}."
                )
            frame = q.to_frame(limit=2).to_pandas()
        else:
            cols = len(q.schema())
            if cols != 1:
                raise ValueError(
                    f"A number needs a result of one row of one number, got ? rows of {cols} "
                    f"column{'' if cols == 1 else 's'}."
                )
            nw_df = q.to_frame(limit=2)
            rows = len(nw_df)
            if rows != 1:
                raise ValueError(
                    f"A number needs a result of one row of one number, got "
                    f"{'more than 1 row' if rows > 1 else '0 rows'} of 1 column."
                )
            frame = nw_df.to_pandas()
    shape = getattr(frame, "shape", None)
    if shape != (1, 1):
        rows, columns = shape if isinstance(shape, tuple) and len(shape) == 2 else ("?", "?")
        raise ValueError(
            f"A number needs a result of one row of one number, got {rows} row"
            f"{'' if rows == 1 else 's'} of {columns} column{'' if columns == 1 else 's'}."
        )
    value = frame.iat[0, 0]
    item = getattr(value, "item", None)
    value = item() if callable(item) and getattr(value, "ndim", None) == 0 else value
    if (
        isinstance(value, bool)
        or not isinstance(value, numbers.Real)
        or not math.isfinite(float(value))
    ):
        raise ValueError(f"A number needs a finite numeric result, got {value!r}.")
    return value


def _queryable_columns(value: Any) -> dict[str, str | None] | None:
    from panel_flowdash.queryable import try_as_queryable

    q = try_as_queryable(value)
    if q is None:
        return None
    return {name: meta.kind or meta.dtype for name, meta in q.schema().items()}


def _register_builtin(
    name: str,
    *,
    aliases: Iterable[str] = (),
    subtype_of: Iterable[str] = (),
    columns: Callable | None = None,
    light: str,
    dark: str,
):
    canonical = register_port_type(
        name, aliases=aliases, subtype_of=subtype_of, columns=columns, color=light
    )
    _BUILTIN_LIGHT_COLORS[canonical] = light
    _BUILTIN_DARK_COLORS[canonical] = dark


def _register_builtin_types():
    _register_builtin(
        ANY,
        aliases=[
            "object",
            "Any",
            "typing.Any",
            "Parameter",
            "Selector",
            "ObjectSelector",
            "ClassSelector",
            "Composite",
            "Dynamic",
        ],
        light="#8A8F98",
        dark="#9AA0A8",
    )
    # Parameters whose values are strings, lists or tuples with extra
    # constraints are aliases rather than subtypes, so that a plain output can
    # feed them; their Parameter checks the constraint on each value.
    _register_builtin(
        "str",
        aliases=[
            "String",
            "builtins.str",
            "Color",
            "Path",
            "Filename",
            "Foldername",
            "FileSelector",
        ],
        light="#0284C7",
        dark="#38BDF8",
    )
    _register_builtin(
        "bytes", aliases=["Bytes", "builtins.bytes"], light="#64748B", dark="#94A3B8"
    )
    _register_builtin(
        "number",
        aliases=["Number", "float", "builtins.float", "Magnitude"],
        light="#4F46E5",
        dark="#818CF8",
    )
    _register_builtin(
        "int",
        aliases=["Integer", "builtins.int"],
        subtype_of=["number"],
        light="#4F46E5",
        dark="#818CF8",
    )
    # bool is an int in Python, but param.Integer and param.Number reject it, so
    # a Boolean output does not feed numeric inputs.
    _register_builtin(
        "bool", aliases=["Boolean", "builtins.bool", "Event"], light="#DB2777", dark="#F472B6"
    )
    _register_builtin(
        "list",
        aliases=["List", "builtins.list", "HookList", "ListSelector", "MultiFileSelector"],
        light="#8E24AA",
        dark="#CE93D8",
    )
    _register_builtin(
        "tuple",
        aliases=[
            "Tuple",
            "builtins.tuple",
            "NumericTuple",
            "XYCoordinates",
            "Range",
            "DateRange",
            "CalendarDateRange",
        ],
        light="#7C3AED",
        dark="#A78BFA",
    )
    _register_builtin("dict", aliases=["Dict", "builtins.dict"], light="#D97706", dark="#F5B041")
    # Names match case-insensitively, so param's Date and Python's date are one
    # type; param.CalendarDate refusing datetimes is left to the runtime check.
    _register_builtin(
        "date",
        aliases=["CalendarDate", "datetime", "datetime.date", "datetime.datetime"],
        light="#B45309",
        dark="#FBBF24",
    )
    _register_builtin("callable", aliases=["Callable", "Action"], light="#059669", dark="#34D399")
    _register_builtin(
        "Queryable",
        aliases=[
            "panel_flowdash.Queryable",
            "panel_flowdash.queryable.Queryable",
            "NarwhalsQueryable",
            "XarrayQueryable",
            "nw.DataFrame",
            "nw.LazyFrame",
            "narwhals.DataFrame",
            "narwhals.LazyFrame",
            "pl.DataFrame",
            "polars.DataFrame",
            "pl.LazyFrame",
            "polars.LazyFrame",
            "pa.Table",
            "pyarrow.Table",
            "duckdb.DuckDBPyRelation",
            "DuckDBPyRelation",
            "ibis.Table",
        ],
        subtype_of=["DataFrame"],
        columns=_queryable_columns,
        light="#2A9D8F",
        dark="#3FB8A9",
    )
    _register_builtin(
        "Dataset",
        aliases=[
            "xr.Dataset",
            "xarray.Dataset",
            "xarray.core.dataset.Dataset",
        ],
        subtype_of=["Queryable"],
        columns=_queryable_columns,
        light="#0284C7",
        dark="#38BDF8",
    )
    _register_builtin(
        "DataArray",
        aliases=[
            "xr.DataArray",
            "xarray.DataArray",
            "xarray.core.dataarray.DataArray",
        ],
        subtype_of=["Dataset"],
        columns=_queryable_columns,
        light="#0284C7",
        dark="#38BDF8",
    )
    _register_builtin(
        "DataFrame",
        aliases=[
            "pd.DataFrame",
            "pandas.DataFrame",
            "pandas.core.frame.DataFrame",
            "DataFrameLike",
        ],
        subtype_of=["Queryable"],
        columns=_queryable_columns,
        light="#2A9D8F",
        dark="#3FB8A9",
    )
    _register_builtin(
        "Series",
        aliases=["pd.Series", "pandas.Series", "pandas.core.series.Series"],
        light="#0D9488",
        dark="#2DD4BF",
    )
    _register_builtin(
        "Array",
        aliases=["ndarray", "np.ndarray", "numpy.ndarray"],
        light="#0D9488",
        dark="#2DD4BF",
    )
    # A Model node's decision, which the gate nodes read.
    _register_builtin("Decision", light="#C2185B", dark="#F06292")


_register_builtin_types()
# Shown as Python's and param's names are spelled.
_NAMES.update({"number": "Number", "int": "Integer", "str": "String", "bool": "Boolean"})
