"""Transform steps that reshape the value carried along an edge.

A transform is stored as a list of plain step dicts such as
``{"op": "aggregate", "how": "sum"}``, never as code, so loading a dashboard
cannot execute anything arbitrary. Each operation is a Parameterized class
whose params declare and validate the arguments of its step.
"""

from __future__ import annotations

import numbers
import operator
import re
import typing as t

import pandas as pd
import param

from panel_flowdash.queryable import (
    NarwhalsQueryable,
    Predicate,
    as_queryable,
    is_queryable,
    lazy_method,
    queryable_frame,
    to_pandas_frame,
)
from panel_flowdash.util import is_failure

TRANSFORMS: dict[str, type[Transform]] = {}


class StepInputError(TypeError):
    """Raised when a step is applied to a kind of value it does not accept."""


def _is_frame(value) -> bool:
    return isinstance(value, pd.DataFrame) or is_queryable(value)


def _as_pandas(value):
    return value if isinstance(value, pd.DataFrame) else to_pandas_frame(value)


def _lazy(value):
    """Return a table that is not a pandas DataFrame as a Queryable, None for a pandas one.

    The steps push their work down into a Queryable instead of fetching every
    row, so a lazy source only computes the rows the step returns.
    """
    return None if isinstance(value, pd.DataFrame) else as_queryable(value)


def _require(q, *columns: str | None) -> None:
    """Raise KeyError for the first of *columns* that *q* lacks, as pandas does."""
    schema = q.schema()
    for column in columns:
        if column not in schema:
            raise KeyError(column)


def _is_sequence(value) -> bool:
    return isinstance(value, (pd.Series, list, tuple))


def _is_number(value) -> bool:
    return isinstance(value, numbers.Number) and not isinstance(value, bool)


def _scalar(value):
    """Unwrap a numpy scalar, so downstream ports receive plain Python values."""
    item = getattr(value, "item", None)
    return item() if callable(item) and getattr(value, "ndim", None) == 0 else value


def _copy_on_write() -> bool:
    # pandas 3 always copies on write and deprecates reading the option.
    if int(pd.__version__.split(".", 1)[0]) >= 3:
        return True
    return pd.options.mode.copy_on_write is True


def _detached(value):
    """Return a pandas *value* that edits to the original cannot reach, and vice versa.

    Selecting a column or the first rows hands out a view of the input, and a
    filter without a value hands out the input itself, so a consumer editing
    the result in place would silently change the source and every other
    consumer of it. Under copy-on-write (always on in pandas 3) a shallow copy
    is already isolated and costs nothing until written to. Without it, on
    pandas < 3, this is a deep copy, so every hop through such a transform
    costs time and memory proportional to the size of the data; enable
    ``pd.options.mode.copy_on_write`` to avoid that.
    """
    return value.copy(deep=not _copy_on_write())


class Transform(param.Parameterized):
    """One step of an edge transform.

    Subclasses set ``op`` to register themselves under that name and implement
    :meth:`apply`. ``accepts`` tells the editor which values a step can follow.
    """

    op: t.ClassVar[str] = ""
    label: t.ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs):
        """Register the subclass under its ``op``."""
        super().__init_subclass__(**kwargs)
        if cls.op:
            TRANSFORMS[cls.op] = cls

    @classmethod
    def accepts(cls, value) -> bool:
        """Return whether this step can be applied to *value*."""
        return True

    @classmethod
    def arguments(cls) -> list[str]:
        """Names of the arguments a step of this operation stores."""
        return [name for name in cls.param if name != "name"]

    def apply(self, value):
        """Return *value* transformed by this step."""
        raise NotImplementedError

    def __call__(self, value):
        """Apply the step, refusing values it does not accept.

        An unset value stays unset, and a failure is passed on untouched since
        there is no value for the step to work on.
        """
        if value is None or is_failure(value):
            return value
        if not self.accepts(value):
            raise StepInputError(f"{self.label} cannot be applied to a {type(value).__name__}.")
        return self.apply(value)

    def summary(self) -> str:
        """Return a few words describing the step, for the label on an edge."""
        return self.label.lower() or self.op

    def to_dict(self) -> dict[str, t.Any]:
        """Serialize the step to the dict it is stored as."""
        return {"op": self.op, **{name: getattr(self, name) for name in self.arguments()}}


class As(Transform):
    """Convert the output to a port type, for an input that does not say which type it takes.

    Only meaningful as the first step of an edge: the dataflow graph turns
    it into the converters from the output's type, see
    :func:`~panel_flowdash.port_types.register_converter`. An edge into a
    typed input converts without it. A dashboard saved when the output had
    a port of that type, e.g. a SQL node's ``value``, loads with this step
    on edges into untyped inputs, so they keep receiving that form.
    """

    op = "as"
    label = "As"

    type = param.String(default="", doc="The port type the output is converted to.")

    @classmethod
    def accepts(cls, value) -> bool:
        # Never offered as a step to add; the graph applies it.
        return False

    def __call__(self, value):
        return value

    def apply(self, value):
        return value

    def summary(self) -> str:
        return f"as {self.type}"


class Column(Transform):
    """Select a single column of a DataFrame."""

    op = "column"
    label = "Column"

    column = param.String(default="", doc="Name of the column to select.")

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_frame(value)

    def apply(self, value):
        q = _lazy(value)
        if q is None:
            return _detached(value[self.column])
        _require(q, self.column)
        return queryable_frame(q, columns=[self.column])[self.column].to_pandas()

    def summary(self) -> str:
        return self.column


_PREDICATE_OPS = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge", "in": "in"}

_COMPARISONS: dict[str, t.Callable[[t.Any, t.Any], t.Any]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "in": lambda series, values: series.isin(values),
}


class Filter(Transform):
    """Keep the rows of a DataFrame whose column compares true against a value.

    Without a value every row is kept, so a filter that was just added to an
    edge does not empty it before a value has been entered.

    On a Queryable the comparison becomes a :class:`Predicate` the source
    applies, so a lazy source stays lazy; as with global filters, ``!=`` then
    drops missing values too. A comparison the source cannot apply falls back
    to comparing the fetched rows.
    """

    op = "filter"
    label = "Filter rows"

    column = param.String(default="", doc="Column to compare.")
    comparison = param.Selector(default="==", objects=list(_COMPARISONS))
    value = param.Parameter(default=None, doc="Value to compare against; a list for 'in'.")

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_frame(value)

    def apply(self, value):
        q = _lazy(value)
        if q is not None:
            if self.value is None:
                return q
            _require(q, self.column)
            filtered = self._push_down(q)
            if filtered is not None:
                return filtered
        frame = _as_pandas(value)
        if self.value is None:
            return _detached(frame)
        return frame[_COMPARISONS[self.comparison](frame[self.column], self.value)]

    def _push_down(self, q):
        try:
            predicate = Predicate(self.column, _PREDICATE_OPS[self.comparison], self.value)
        except ValueError:
            return None
        filtered, unapplied = q.apply_filters([predicate])
        return None if unapplied else filtered

    def summary(self) -> str:
        return f"{self.column} {self.comparison} {self.value!r}"


class Sort(Transform):
    """Sort a DataFrame by a column, or a Series or list by its values."""

    op = "sort"
    label = "Sort"

    column = param.String(default=None, allow_None=True, doc="Column to sort a DataFrame by.")
    ascending = param.Boolean(default=True)

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_frame(value) or _is_sequence(value)

    def apply(self, value):
        if _is_frame(value):
            q = _lazy(value)
            if q is not None:
                _require(q, self.column)
                sorter = lazy_method(q, "sorted")
                if sorter is not None:
                    return sorter([(self.column, not self.ascending)])
            return _as_pandas(value).sort_values(self.column, ascending=self.ascending)
        if isinstance(value, pd.Series):
            return value.sort_values(ascending=self.ascending)
        return sorted(value, reverse=not self.ascending)

    def summary(self) -> str:
        arrow = "↑" if self.ascending else "↓"
        return f"sort {self.column} {arrow}" if self.column else f"sort {arrow}"


class Head(Transform):
    """Keep the first rows of a DataFrame or the first items of a sequence."""

    op = "head"
    label = "First rows"

    n = param.Integer(default=5, bounds=(0, None))

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_frame(value) or _is_sequence(value)

    def apply(self, value):
        if isinstance(value, (pd.DataFrame, pd.Series)):
            return _detached(value.head(self.n))
        if is_queryable(value):
            return NarwhalsQueryable(as_queryable(value).to_frame(limit=self.n))
        return list(value[: self.n])

    def summary(self) -> str:
        return f"first {self.n}"


class Aggregate(Transform):
    """Reduce a Series or list to a single value.

    ``count`` counts the values that are set, ``size`` every value including
    missing ones (the rows of a column), and ``last`` takes the last value,
    None if empty.
    """

    op = "aggregate"
    label = "Aggregate"

    how = param.Selector(
        default="sum", objects=["sum", "mean", "min", "max", "count", "size", "nunique", "last"]
    )

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_sequence(value)

    def apply(self, value):
        series = value if isinstance(value, pd.Series) else pd.Series(list(value))
        if self.how == "last":
            return _scalar(series.iloc[-1]) if len(series) else None
        if self.how == "size":
            return len(series)
        return _scalar(getattr(series, self.how)())

    def summary(self) -> str:
        return self.how


class Group(Transform):
    """Total a column of a DataFrame per value of another, largest first, e.g. capacity per state."""

    op = "group"
    label = "Group and total"

    by = param.String(default="", doc="Column whose values become the rows.")
    column = param.String(default="", doc="Column to total per row.")
    how = param.Selector(default="sum", objects=["sum", "mean", "min", "max", "count", "size"])
    top = param.Integer(
        default=0, bounds=(0, None), doc="Keep the largest this many; 0 keeps all."
    )

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_frame(value)

    def apply(self, value):
        q = _lazy(value)
        if q is None:
            frame = value
        else:
            _require(q, self.by, self.column)
            grouper = lazy_method(q, "grouped")
            if grouper is not None:
                return grouper(self.by, self.column, self.how, self.top)
            frame = queryable_frame(q, columns=[self.by, self.column]).to_pandas()
        grouped = frame.groupby(self.by, sort=False, dropna=True, observed=True)[self.column]
        totals = getattr(grouped, self.how)().sort_values(ascending=False)
        if self.top:
            totals = totals.head(self.top)
        return totals.reset_index()

    def summary(self) -> str:
        top = f", top {self.top}" if self.top else ""
        return f"{self.how} of {self.column} by {self.by}{top}"


class Unique(Transform):
    """Collect the distinct values of a Series or list, in order of appearance."""

    op = "unique"
    label = "Unique values"

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_sequence(value)

    def apply(self, value):
        if isinstance(value, pd.Series):
            return [_scalar(v) for v in value.dropna().unique()]
        return list(dict.fromkeys(value))


class Round(Transform):
    """Round a number, or every value of a Series, to a number of digits."""

    op = "round"
    label = "Round"

    digits = param.Integer(default=0, bounds=(0, None))

    @classmethod
    def accepts(cls, value) -> bool:
        return _is_number(value) or isinstance(value, pd.Series)

    def apply(self, value):
        if isinstance(value, pd.Series):
            return value.round(self.digits)
        return round(value, self.digits) if self.digits else round(value)

    def summary(self) -> str:
        return f"round {self.digits}"


# Python's format spec mini-language; anything else (a strftime pattern for a
# date) produces output no longer than the spec itself.
_STANDARD_SPEC = re.compile(
    r"(?:.?[<>=^])?[+\- ]?z?#?0?(?P<width>\d*)[,_]?(?:\.(?P<precision>\d*))?[,_]?[a-zA-Z%]?\Z",
    re.DOTALL,
)
# A stored spec comes from a dashboard file anyone with edit access can write,
# so cap the padding and digits it may ask for.
MAX_FORMAT_WIDTH = 1000
MAX_FORMAT_PRECISION = 100


def format_spec_bound_problem(spec: str) -> str | None:
    """Return why *spec* asks for more padding or digits than a format may, or None."""
    match = _STANDARD_SPEC.match(spec)
    if match is None:
        return None
    if _exceeds(match["width"], MAX_FORMAT_WIDTH):
        return f"Format spec width {_number(match['width'])} exceeds the maximum of {MAX_FORMAT_WIDTH}."
    if _exceeds(match["precision"], MAX_FORMAT_PRECISION):
        return (
            f"Format spec precision {_number(match['precision'])} exceeds the maximum of "
            f"{MAX_FORMAT_PRECISION}."
        )
    return None


def _exceeds(digits: str | None, limit: int) -> bool:
    # Python refuses to read more than 4,300 digits as a number, so compare lengths first.
    digits = (digits or "").lstrip("0")
    return len(digits) > len(str(limit)) or (bool(digits) and int(digits) > limit)


def _number(digits: str) -> str:
    digits = digits.lstrip("0") or "0"
    return digits if len(digits) <= 20 else f"of {len(digits):,} digits"


class FormatSpec(param.String):
    """A format spec whose width and precision are bounded."""

    def _validate_value(self, val, allow_None):
        super()._validate_value(val, allow_None)
        if val is None:
            return
        if (problem := format_spec_bound_problem(val)) is not None:
            raise ValueError(problem)


class Format(Transform):
    """Format a value as a string with a format spec, prefix and suffix.

    Only a format spec is accepted, not a template, because a template
    such as ``{value.__class__}`` could reach attributes of the value.
    """

    op = "format"
    label = "Format"

    spec = FormatSpec(default="", doc="Format spec, for example ',.2f' or '.0%'.")
    prefix = param.String(default="")
    suffix = param.String(default="")

    def apply(self, value):
        return f"{self.prefix}{format(value, self.spec)}{self.suffix}"


def parse_transform(steps: t.Iterable[dict[str, t.Any]] | None) -> list[Transform]:
    """Build the steps of a stored transform, raising ValueError if one is invalid."""
    parsed = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict) or "op" not in step:
            raise ValueError(f"Transform step {index + 1} must be a dict with an 'op'.")
        args = dict(step)
        op = args.pop("op")
        cls = TRANSFORMS.get(op)
        if cls is None:
            raise ValueError(f"Unknown transform '{op}'.")
        unknown = set(args) - set(cls.arguments())
        if unknown:
            raise ValueError(
                f"Transform '{op}' got unknown arguments: {', '.join(sorted(unknown))}."
            )
        try:
            parsed.append(cls(**args))
        except Exception as exc:
            raise ValueError(f"Transform '{op}': {exc}") from exc
    return parsed


def apply_transform(steps: t.Iterable[Transform], value):
    """Run *value* through *steps*; an unset value stays unset."""
    for step in steps:
        value = step(value)
    return value


def summarize_transform(steps: t.Iterable[Transform], max_length: int = 40) -> str | None:
    """Describe *steps* in a few words, or return None for an empty transform or only an ``as`` step."""
    # The ``as`` step of a former output's form converts, as typed edges do unsaid.
    text = " › ".join(step.summary() for step in steps if not isinstance(step, As))  # noqa: RUF001
    if not text:
        return None
    return text if len(text) <= max_length else text[: max_length - 1] + "…"


def available_transforms(value) -> list[type[Transform]]:
    """Return the operations that can follow a step producing *value*."""
    return [cls for cls in TRANSFORMS.values() if cls.accepts(value)]
