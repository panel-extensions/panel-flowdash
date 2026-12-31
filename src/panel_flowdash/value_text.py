"""Text for arbitrary values shown to a user or an agent, never an object's own repr.

A ``param.Parameterized`` repr lists every parameter, so a data source
would show its connection URI with the password, its tokens and the like.
Only plain data (strings, numbers, dates and the like) is written out; any
other object is named by its type, and a Parameterized by its name too.
"""

from __future__ import annotations

import datetime as dt
import decimal
import enum
import errno
import fractions
import math
import numbers
import pathlib
import re
import reprlib
import typing as t
import uuid

import param

_PLAIN_TYPES = (
    str,
    bytes,
    bool,
    numbers.Number,
    dt.date,
    dt.time,
    dt.timedelta,
    decimal.Decimal,
    fractions.Fraction,
    uuid.UUID,
    pathlib.PurePath,
    enum.Enum,
)
_CONTAINERS = (list, tuple, set, frozenset, dict)
_MAX_NAME = 60
_URL_PASSWORD = re.compile(r"(\b[a-zA-Z][\w+.-]*://[^\s:/@]*:)[^\s@/]+@")
_SECRET_KEY = r"\b\w*?(?:password|passwd|pwd|secret|token|api[_-]?key)"
_SECRET_PARAM = re.compile(rf"({_SECRET_KEY}=)[^\s&;,'\"]+", re.IGNORECASE)
# A quoted value of a secret key, as JSON, a dict repr or keyword arguments write it.
_SECRET_QUOTED = re.compile(
    rf"""(["']?{_SECRET_KEY}["']?\s*[:=]\s*)(["'])(?:\\.|(?!\2).)*?\2""", re.IGNORECASE
)
# An unquoted header-style value. Authorization may also be a keyword argument or a dict
# value, and its value may follow its scheme. The value after Bearer or Basic is always
# masked; a word like "required" after the header or "token" is English, as in
# "Authorization: token required", and stays.
_HEADER_WORD = (
    r"(?:required|missing|invalid|expired|needed|denied|rejected|failed|empty|header"
    r"|is|was|not|must)(?![^\s\"',;}&])"
)
_SECRET_HEADER = re.compile(
    r"""(\b(?:(?:x-)?api[_-]?key["']?\s*:|authorization["']?\s*[:=])\s*"""
    r"""(?:["'](?:(?:bearer|basic|token)\s+)?|(?:bearer|basic)\s+"""
    rf"""|token\s+(?!{_HEADER_WORD})|(?!(?:bearer|basic|token)\s)(?!{_HEADER_WORD})))"""
    r"""(?![*"'])[^\s"',;}&]+""",
    re.IGNORECASE,
)
# An unquoted "password: value" takes one word, and none that starts a sentence such as
# "Password: must be set"; "token: expired" is never masked.
_PASSWORD_PLAIN = re.compile(
    r"""(\b\w*?(?:password|passwd|pwd)\s*:\s*)(?![*"'])[^\s"',;}&]+(?![^\s"',;}&])(?!\s+(?-i:[a-z]))""",
    re.IGNORECASE,
)
# Only a credential-like word after "Bearer": one with a digit or inner token punctuation, or
# a long run of letters, so text like "Bearer token required." stays readable.
_BEARER = re.compile(
    r"\b(bearer\s+)(?=[\w~+/.-]*(?:\d|[~+/.][\w~+/-])|\w{16})[\w~+/.-]+=*", re.IGNORECASE
)


def is_finite_number(value: t.Any) -> bool:
    """Whether *value* is a finite ``int`` or ``float`` (not a ``bool`` or oversized int)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # JSON integers can exceed the float64 range.
        return False


def is_plain(value: t.Any) -> bool:
    """Whether *value* is plain data whose text is the data itself, not an object's internals."""
    if value is None or isinstance(value, _PLAIN_TYPES):
        return True
    # numpy and pandas scalars (np.datetime64, pd.NaT, pd.NA) print as their value.
    module = type(value).__module__.split(".")[0]
    if module not in ("numpy", "pandas") or getattr(value, "ndim", 0) != 0:
        return False
    # A 0-d object array prints the object it holds.
    return getattr(getattr(value, "dtype", None), "kind", None) != "O"


def _auto_name(obj: param.Parameterized, name: str) -> bool:
    """Whether *name* is one param generated, like ``FileSource00012``."""
    prefix = name.rstrip("0123456789")
    return len(name) - len(prefix) >= 5 and any(
        prefix == cls.__name__ for cls in type(obj).__mro__
    )


def object_label(value: t.Any) -> str:
    """Name *value* by its type, and a Parameterized by its own name too, e.g. ``FileSource · turbines``."""
    kind = type(value).__name__
    if isinstance(value, param.Parameterized):
        name = getattr(value, "name", None)
        if isinstance(name, str) and name.strip() and not _auto_name(value, name):
            name = name.strip()
            if len(name) > _MAX_NAME:
                name = name[:_MAX_NAME] + "…"
            return f"{kind} · {name}"
    return kind


def held_table_names(value: t.Any) -> list[str] | None:
    """Return the table names a source already holds, never calling ``get_tables()``, which may query it."""
    tables = getattr(value, "tables", None)
    if isinstance(tables, dict) and tables:
        return [str(k) for k in tables]
    if isinstance(tables, (list, tuple)) and tables and all(isinstance(x, str) for x in tables):
        return list(tables)
    return None


def error_text(exc: BaseException) -> str:
    """Return an exception's message with its credentials masked, to show a user or an agent."""
    return redact_secrets(str(exc))


# What a refused failure reads as anywhere it is described: naming the
# resource, or quoting the error, would tell the viewer what they may not see.
RESTRICTED_ERROR_TEXT = "Restricted: you do not have access to this data."


def is_restricted(error: BaseException | None) -> bool:
    """Return whether *error* is a refusal of access: a ``PermissionError``, or one caused by it.

    Takes the ``param.ReactiveError`` a failed output carries too. A component
    that wraps a failure of its input in an error of its own keeps the refusal
    recognisable by raising it ``from`` the original; an error raised while
    handling one with the context suppressed (``raise ... from None``) is not a
    refusal. A ``PermissionError`` the OS raised, whose ``errno`` is a real OS
    error number (``EACCES``, ``EPERM``), is a fault of the deployment, such as
    an unreadable file, and not a refusal either; one whose first argument is
    some other number, e.g. ``PermissionError(403, "Forbidden")``, is a refusal.
    An exception group is a refusal when any of its members is.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, param.ReactiveError):
            error = error.exception
            continue
        if isinstance(error, PermissionError):
            return error.errno not in errno.errorcode
        if isinstance(error, BaseExceptionGroup) and any(
            is_restricted(member) for member in error.exceptions
        ):
            return True
        if error.__cause__ is not None:
            error = error.__cause__
        elif not error.__suppress_context__:
            error = error.__context__
        else:
            error = None
    return False


def redact_secrets(text: str) -> str:
    """Mask a URL's password, secret keys' values and bearer tokens, e.g. in an error message."""
    text = _URL_PASSWORD.sub(r"\1***@", text)
    text = _SECRET_QUOTED.sub(r"\1\2***\2", text)
    text = _SECRET_PARAM.sub(r"\1***", text)
    text = _SECRET_HEADER.sub(r"\1***", text)
    text = _PASSWORD_PLAIN.sub(r"\1***", text)
    return _BEARER.sub(r"\1***", text)


def _safe_labels(index: t.Any) -> t.Any:
    """Return a pandas *index* whose labels and level names that are not plain data show their text.

    The *index* itself is returned when nothing needs to change.
    """
    import pandas as pd

    names = [n if is_plain(n) else safe_repr(n) for n in index.names]
    renamed = any(new is not old for new, old in zip(names, index.names, strict=True))
    if isinstance(index, pd.MultiIndex):
        values = [index.get_level_values(i) for i in range(index.nlevels)]
        levels = [_safe_labels(v) for v in values]
        if not renamed and all(new is old for new, old in zip(levels, values, strict=True)):
            return index
        return pd.MultiIndex.from_arrays(levels, names=names)
    if index.dtype.kind == "O" and not all(is_plain(v) for v in index):
        return pd.Index([v if is_plain(v) else safe_repr(v) for v in index], name=names[0])
    return index.rename(names[0]) if renamed else index


def safe_frame(frame: t.Any) -> t.Any:
    """Return a pandas *frame* whose objects that are not plain data show their text.

    That covers object cells, index values, column labels and level names. The
    frame is copied only when one of them needs to change, so pass only the rows
    to show.
    """
    import pandas as pd

    if not isinstance(frame, pd.DataFrame):
        return frame
    index, labels = _safe_labels(frame.index), _safe_labels(frame.columns)
    columns = [
        i
        for i, dtype in enumerate(frame.dtypes)
        if dtype.kind == "O" and not all(is_plain(v) for v in frame.iloc[:, i])
    ]
    if not columns and index is frame.index and labels is frame.columns:
        return frame
    frame = frame.copy()
    for i in columns:
        frame.isetitem(i, frame.iloc[:, i].map(lambda v: v if is_plain(v) else safe_repr(v)))
    frame.index, frame.columns = index, labels
    return frame


def safe_str(value: t.Any) -> str:
    """Return ``str(value)`` for plain data and the object's label for anything else."""
    return str(value) if is_plain(value) else object_label(value)


def safe_repr(value: t.Any) -> str:
    """Return ``repr(value)`` for plain data and containers of it, labelling any other object."""
    if is_plain(value):
        return repr(value)
    if isinstance(value, _CONTAINERS):
        return _SAFE_REPR.repr(value)
    return object_label(value)


class SafeRepr(reprlib.Repr):
    """A ``reprlib.Repr`` that writes containers out but names any other object by its label."""

    def repr_instance(self, x: t.Any, level: int) -> str:
        if isinstance(x, dict):
            return self.repr_dict(x, level)
        if isinstance(x, list):
            return self.repr_list(x, level)
        if isinstance(x, tuple):
            return self.repr_tuple(x, level)
        if isinstance(x, (set, frozenset)):
            return self.repr_set(x, level)
        if not is_plain(x):
            return object_label(x)
        return super().repr_instance(x, level)


_SAFE_REPR = SafeRepr()
_SAFE_REPR.maxstring = _SAFE_REPR.maxother = 2000
_SAFE_REPR.maxlevel = 3


def ago(
    when: dt.datetime | str,
    now: dt.datetime | None = None,
    *,
    long: bool = False,
    just_now: str = "just now",
    recent: float = 60,
    days: int | None = 7,
    yesterday: bool = True,
    year: bool | None = None,
) -> str:
    """Say how long before *now* *when* was, e.g. "just now", "5 min ago" or "3 days ago".

    *when* may be an ISO 8601 string, which is returned as it is when it isn't
    one; a time without a timezone is read as UTC. Within *recent* seconds it
    is *just_now*. Minutes and hours are written "min" and "h", or as words
    with *long*. Less than *days* days back (any number for None) it is
    "yesterday" (with *yesterday*) or "3 days ago", where *long* counts
    calendar days in local time. Older, it is the date, "5 Mar" or with *long*
    "on Mar 5", with the year when *year* is True or, for None, when it isn't
    this year.
    """
    if isinstance(when, str):
        try:
            when = dt.datetime.fromisoformat(when)
        except ValueError:
            return when
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    now = now or dt.datetime.now(dt.UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.UTC)
    seconds = (now - when).total_seconds()
    if seconds < recent:
        return just_now
    if seconds < 3600:
        minutes = max(1, int(seconds // 60))
        if long:
            return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
        return f"{minutes} min ago"
    if seconds < 86400:
        hours = int(seconds // 3600)
        if long:
            return f"{hours} hour{'s' if hours != 1 else ''} ago"
        return f"{hours} h ago"
    if long:
        when, now = when.astimezone(), now.astimezone()
        count = (now.date() - when.date()).days
    else:
        count = int(seconds // 86400)
    if days is None or count < days:
        if count <= 1 and yesterday:
            return "yesterday"
        return f"{count} day{'s' if count != 1 else ''} ago"
    with_year = when.year != now.year if year is None else year
    if long:
        return f"on {when:%b} {when.day}, {when.year}" if with_year else f"on {when:%b} {when.day}"
    return f"{when.day} {when:%b %Y}" if with_year else f"{when.day} {when:%b}"
