"""Tool nodes: a call to an MCP tool or a host-registered Python tool as a node of the graph.

A Tool node calls one tool with arguments from its config and its inputs. An
argument whose value is a placeholder takes it from an input port:
``{{ data }}`` is the table on ``data``, ``{{ data.gene }}`` that table's
``gene`` column as a list, ``{{ context }}`` the text on ``context`` and
``{{ value }}`` (or ``{{ value.key }}``) whatever arrives on ``value``. The
result is published by its kind: a table on ``table``, text on ``text``, a
figure on ``figure``, and always as it came on ``result``.

The tools are those of the project's MCP servers (``mcp`` in the project
file, see :mod:`panel_flowdash.mcp`), named ``mcp_<server>__<tool>`` as the
assistant names them and connected the same way, with the same access rules,
and the Python tools a host registers with :func:`register_tool`::

    from panel_flowdash.tool_node import register_tool

    @register_tool(result="table", title="Leiden clusters")
    def leiden(data: pd.DataFrame, resolution: float = 1.0) -> pd.DataFrame:
        '''Cluster the rows of a table with the Leiden algorithm.'''
        ...

A call that needs approval waits for it on the node, as an approval card with
the arguments: calls to MCP tools not ``auto_approve``-d by their server,
calls matching the app's approval rules (``agent_approval_rules`` and the
project file's ``permissions.approval_rules``), tools registered with
``approval=True`` and every call of a node set to ask every run. "Approve for
this dashboard" keeps the approval with the dashboard, for this tool, until
someone revokes it. Every call, approval and denial goes to the audit log.

As for a Model node, the result is stored with the dashboard and cached by
the tool and its arguments, and the refresh policy decides what happens when
the inputs change. A run has a time cap, and a host tool that takes a ``ctx``
argument is given a :class:`~panel_flowdash.decisions.DecisionContext` that
counts and audits its model calls and stops it at the node's cost cap.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import html
import inspect
import io
import itertools
import json
import logging
import re
import time
import typing as t
import uuid
import weakref
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.model_node import (
    REFRESH,
    ModelNodeVisibility,
    ModelRefused,
    ModelService,
    _AutoRefresh,
    dollars,
)
from panel_flowdash.registry import register
from panel_flowdash.ui.choice_widgets import ARGUMENTS_WIDGET
from panel_flowdash.ui.compiled import AssetHTML, AssetSheet, stylesheet
from panel_flowdash.ui.text import escape_markdown, markdown_pane
from panel_flowdash.util import is_failure

if t.TYPE_CHECKING:
    from panel_flowdash.mcp import MCPServerConfig

logger = logging.getLogger(__name__)

#: The key of the editor's ``context`` that holds the session's :class:`ToolService`.
CONTEXT_KEY = "flowdash.tools"

INPUTS = ("data", "context", "value")
RESULT_KINDS = {"As the tool says": "auto", "Table": "table", "Text": "text", "Figure": "figure"}
KINDS = ("table", "text", "figure", "json")
APPROVAL = {"By the app's rules": "rules", "Every run": "always"}
DEFAULT_TIMEOUT = 60.0
_CACHE_SIZE = 128
_MAX_STORED_TEXT = 20_000
_MAX_STORED_ROWS = 500
_LOG_ENTRIES = 5

_LOG_SCAN = 200
PLACEHOLDER = re.compile(r"\{\{\s*(data|context|value)(?:\.([^}\s]+))?\s*\}\}")
_WHOLE = re.compile(r"^\s*\{\{\s*(data|context|value)(?:\.([^}\s]+))?\s*\}\}\s*$")


class ToolRefused(ModelRefused):
    """A tool node may not run: no such tool, not allowed, denied, over a cap, or the call failed."""


# --------------------------------------------------------------------------
# Host tools
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeTool:
    """A Python tool a host registered for Tool nodes, see :func:`register_tool`."""

    name: str
    func: Callable[..., t.Any]
    title: str
    description: str = ""
    schema: Mapping[str, t.Any] = field(default_factory=dict)
    result: str = "auto"
    approval: bool = False
    per_user: bool = False

    @property
    def takes_context(self) -> bool:
        """Whether the function takes a ``ctx`` argument for its model calls."""
        try:
            return "ctx" in inspect.signature(self.func).parameters
        except (TypeError, ValueError):
            return False


_TOOLS: dict[str, NodeTool] = {}


def _doc(func: Callable) -> str:
    doc = inspect.getdoc(func) or ""
    return doc.split("\n\n", 1)[0].replace("\n", " ").strip()


def _arg_schema(annotation: t.Any) -> dict[str, t.Any]:
    if annotation is inspect.Parameter.empty:
        return {}
    try:
        from pydantic import TypeAdapter

        schema = TypeAdapter(annotation).json_schema()
    except Exception:
        # A table, chart or other object comes from an input, not the form.
        name = getattr(annotation, "__name__", str(annotation))
        return {"description": f"A {name}, from an input."}
    return {k: v for k, v in schema.items() if k != "title"}


def function_schema(func: Callable) -> dict[str, t.Any]:
    """Return the JSON schema of *func*'s arguments, from its signature, without ``ctx``."""
    properties: dict[str, t.Any] = {}
    required = []
    for name, p in inspect.signature(func).parameters.items():
        if name in ("ctx", "self") or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        prop = _arg_schema(p.annotation)
        if p.default is inspect.Parameter.empty:
            required.append(name)
        else:
            try:
                json.dumps(p.default)
            except TypeError:
                pass
            else:
                prop["default"] = p.default
        properties[name] = prop
    schema: dict[str, t.Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def register_tool(
    func: Callable | None = None,
    *,
    name: str | None = None,
    title: str | None = None,
    description: str | None = None,
    schema: Mapping[str, t.Any] | None = None,
    result: str = "auto",
    approval: bool = False,
    per_user: bool = False,
):
    """Register a Python function as a tool Tool nodes can call, in every session of this process.

    Use it as a decorator, with or without arguments, or call it with the
    function. Returns the function unchanged.

    Parameters
    ----------
    func
        The tool, sync or async. It is called with the node's arguments as
        keywords, inputs bound by placeholders as they arrive (a table as a
        DataFrame). A sync function runs on a worker thread. One taking a
        ``ctx`` argument gets a :class:`~panel_flowdash.decisions.DecisionContext`
        to report model calls through.
    name
        The id nodes store, by default the function's name. It must not
        start with ``mcp_``, which MCP tools use.
    title
        How the tool is listed, by default its name.
    description
        What it does, by default the first paragraph of its docstring.
    schema
        The JSON schema of its arguments, by default read from its signature.
    result
        What it returns: ``"table"``, ``"text"``, ``"figure"``, ``"json"`` or
        ``"auto"`` to tell from the value.
    approval
        Whether every call needs a person's approval, e.g. for a tool with
        side effects.
    per_user
        Whether its result depends on who calls it, so a cached result is
        never reused for someone else. A tool taking ``ctx`` always is.
    """

    def add(fn: Callable) -> Callable:
        tool_name = name or fn.__name__
        if tool_name.startswith("mcp_"):
            raise ValueError(f"Tool name {tool_name!r} may not start with 'mcp_'.")
        if result not in (*KINDS, "auto"):
            raise ValueError(f"result must be one of {(*KINDS, 'auto')}, not {result!r}.")
        _TOOLS[tool_name] = NodeTool(
            name=tool_name,
            func=fn,
            title=title or tool_name,
            description=description if description is not None else _doc(fn),
            schema=dict(schema) if schema is not None else function_schema(fn),
            result=result,
            approval=approval,
            per_user=per_user,
        )
        return fn

    return add(func) if func is not None else add


def unregister_tool(name: str) -> None:
    """Remove the tool registered as *name*, if any."""
    _TOOLS.pop(name, None)


def registered_tools() -> dict[str, NodeTool]:
    """Return the tools registered in this process, by name."""
    return dict(_TOOLS)


# --------------------------------------------------------------------------
# MCP tools
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolInfo:
    """What a Tool node shows and checks of a tool: its name, label, description and schema."""

    name: str
    title: str
    description: str = ""
    schema: Mapping[str, t.Any] = field(default_factory=dict)
    result: str = "auto"
    approval: bool = False
    server: str | None = None


#: The tools of each MCP server as last listed, by project scope, server name and,
#: for a server each person connects to with their own account (OAuth), the person.
_MCP_TOOLS: dict[tuple[str, str, str], dict[str, ToolInfo]] = {}


def clear_mcp_tools(server_name: str, project_key: str = "", user: str | None = None) -> None:
    """Forget the tools listed from *server_name* in the project, so they are listed again.

    With *user*, only that person's listing of an OAuth server goes;
    without, every listing of the server does.
    """
    for key in list(_MCP_TOOLS):
        if key[:2] == (project_key, server_name) and (user is None or key[2] == user):
            _MCP_TOOLS.pop(key, None)


def _mcp_infos(config: MCPServerConfig, tools: Sequence[t.Any]) -> dict[str, ToolInfo]:
    from panel_flowdash.mcp import is_valid_mcp_tool_name, mcp_tool_name

    infos = {}
    for tool in tools:
        if not is_valid_mcp_tool_name(config.name, tool.name):
            continue
        name = mcp_tool_name(config.name, tool.name)
        infos[name] = ToolInfo(
            name=name,
            title=f"{config.name} · {tool.name}",
            description=getattr(tool, "description", None) or "",
            schema=dict(
                getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
            ),
            server=config.name,
        )
    return infos


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------


def _is_frame(value: t.Any) -> bool:
    return hasattr(value, "columns") and hasattr(value, "dtypes") and hasattr(value, "to_dict")


def _json_ready(value: t.Any) -> t.Any:
    """Return *value* as JSON can carry it: a table as records, a series as a list."""
    if _is_frame(value):
        return json.loads(value.to_json(orient="records", date_format="iso"))
    if hasattr(value, "tolist") and callable(value.tolist):
        return value.tolist()
    if isinstance(value, Mapping):
        return {str(k): _json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(v) for v in value]
    return value


_SHOWN_ITEMS = 10


def shown_arguments(args: Mapping[str, t.Any]) -> dict[str, t.Any]:
    """Return a call's arguments as an approval card and the audit log show them.

    A table is named by its size and columns, and a long list keeps its first
    items, so a wired table is neither sent to the browser nor logged in full.
    """

    def shown(value: t.Any) -> t.Any:
        if _is_frame(value):
            columns = ", ".join(str(c) for c in list(value.columns)[:_SHOWN_ITEMS])
            more = ", …" if len(value.columns) > _SHOWN_ITEMS else ""
            return f"(a table of {len(value):,} rows; columns: {columns}{more})"
        value = _json_ready(value)
        if isinstance(value, Mapping):
            return {k: shown(v) for k, v in value.items()}
        if isinstance(value, list):
            items = [shown(v) for v in value[:_SHOWN_ITEMS]]
            if len(value) > _SHOWN_ITEMS:
                items.append(f"(… {len(value) - _SHOWN_ITEMS:,} more)")
            return items
        return value

    return {k: shown(v) for k, v in args.items()}


def _lookup(value: t.Any, key: str | None) -> t.Any:
    if key is None or value is None:
        return value
    if _is_frame(value):
        if key not in value.columns:
            raise ToolRefused(f"The table has no column `{key}`.")
        return value[key].tolist()
    if isinstance(value, Mapping):
        return value.get(key)
    if key.startswith("_"):
        raise ToolRefused(f"`{key}` is not a field an argument can take.")
    return getattr(value, key, None)


def bind_arguments(
    arguments: Mapping[str, t.Any], inputs: Mapping[str, t.Any], *, json_only: bool = False
) -> tuple[dict[str, t.Any], tuple[str, ...]]:
    """Return *arguments* with their placeholders filled from *inputs*, and the ports still missing.

    An argument that is a placeholder alone takes the input itself; one in
    longer text takes it as text. *json_only* turns tables and arrays into
    plain lists and records, as an MCP tool takes them.
    """
    missing: list[str] = []

    def fill(value: t.Any) -> t.Any:
        if isinstance(value, str):
            whole = _WHOLE.match(value)
            if whole:
                port, key = whole.group(1), whole.group(2)
                if inputs.get(port) is None:
                    missing.append(port)
                    return None
                found = _lookup(inputs[port], key)
                return _json_ready(found) if json_only else found

            def text(match: re.Match) -> str:
                port, key = match.group(1), match.group(2)
                if inputs.get(port) is None:
                    missing.append(port)
                    return ""
                return str(_lookup(inputs[port], key))

            return PLACEHOLDER.sub(text, value)
        if isinstance(value, Mapping):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        return value

    bound = {k: fill(v) for k, v in arguments.items()}
    return bound, tuple(dict.fromkeys(missing))


def wired_ports(arguments: Mapping[str, t.Any]) -> dict[str, str]:
    """Return the arguments bound to an input, as ``{argument: "port"}`` or ``"port.key"``."""
    wired = {}
    for name, value in arguments.items():
        if isinstance(value, str) and (match := _WHOLE.match(value)):
            wired[name] = ".".join(p for p in match.groups() if p)
    return wired


#: Keys of calls the process cache never shares start with this: those whose
#: arguments only identity tells apart, and those whose result depends on the
#: session calling.
LOCAL_KEY = "local-"

#: Mixed into identity tokens so a key made from one never matches one saved by another process.
_PROCESS = uuid.uuid4().hex
_IDENTITIES: dict[int, tuple[t.Any, int]] = {}
_IDENTITY_COUNTER = itertools.count(1)


class _Held:
    """Holds an object that can't be weakly referenced, with its identity token, while a key uses it."""

    __slots__ = ("__weakref__", "number", "value")

    def __init__(self, value: t.Any, number: int) -> None:
        self.value, self.number = value, number


#: The held objects of the keys in use, by address. An entry lives as long as
#: someone holds its :class:`_Held` (a Tool node does for its current call), so
#: the address can't be reused meanwhile and every later object gets a new number.
_HELD: weakref.WeakValueDictionary[int, _Held] = weakref.WeakValueDictionary()

#: Marks the typed values in a fingerprint; a mapping with a key starting with it is escaped.
_TAG = "\x00"


def _identity(value: t.Any, hold: list[_Held]) -> list[t.Any]:
    """Return a token for *value* that no other object gets while *value* is alive, in this process only.

    An object that can't be weakly referenced keeps its token only while
    something holds what is added to *hold*.
    """
    address = id(value)
    entry = _IDENTITIES.get(address)
    if entry is not None and entry[0]() is value:
        return [_PROCESS, entry[1]]
    held = _HELD.get(address)
    if held is not None and held.value is value:
        hold.append(held)
        return [_PROCESS, held.number]
    number = next(_IDENTITY_COUNTER)
    try:
        ref = weakref.ref(value, lambda _, address=address: _IDENTITIES.pop(address, None))
    except TypeError:
        held = _HELD[address] = _Held(value, number)
        hold.append(held)
    else:
        _IDENTITIES[address] = (ref, number)
    return [_PROCESS, number]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _type_name(value: t.Any) -> str:
    return f"{type(value).__module__}.{type(value).__qualname__}"


def _arrow_digest(table: t.Any) -> str:
    import pyarrow as pa

    sink = pa.BufferOutputStream()
    table = table.combine_chunks()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return _digest(sink.getvalue().to_pybytes())


def _sort_key(value: t.Any) -> str:
    return json.dumps(value, sort_keys=True)


class _Inexact(Exception):
    """Raised while encoding a value the key can't encode exactly."""


#: NumPy dtype kinds whose bytes, with the dtype, are the values: bool,
#: integers, floats, complex, datetime64 and timedelta64.
_EXACT_KINDS = frozenset("biufcmM")


def _approximate(value: t.Any) -> str | None:
    """Return a hash of a NumPy or pandas value's contents that only tells a changed value from the same one.

    It may confuse different values, so it only goes into keys the cache
    never shares, to tell when a value changed in place.
    """
    import numpy as np
    import pandas as pd

    try:
        if isinstance(value, np.ndarray) and not value.dtype.hasobject:
            return _digest(np.ascontiguousarray(value).tobytes())
        if isinstance(value, (pd.DataFrame, pd.Series, pd.Index)):
            hashes = pd.util.hash_pandas_object(value, index=not isinstance(value, pd.Index))
            labels = repr(list(value.columns)) if isinstance(value, pd.DataFrame) else ""
            return _digest(labels.encode() + np.asarray(hashes).tobytes())
    except Exception:
        logger.debug("Could not hash a %s", _type_name(value), exc_info=True)
    return None


class _Fingerprint:
    """Turns call arguments into JSON whose hash tells calls apart, noting what only identity tells apart.

    Plain JSON (str, int, float, bool, None, lists and dicts with string keys)
    is kept as it is; every other value becomes ``{_TAG: type, ...}``, so no
    plain argument encodes the same as a typed one.

    Only these are encoded by their contents, so the cache may share their
    results: Python scalars, str, bytes, None, dates, times and timedeltas,
    enums, decimals, UUIDs and paths; lists, tuples, sets, dicts and
    OrderedDicts of these; NumPy scalars and arrays of bool, numbers,
    datetime64 and timedelta64 (masked ones too), and object arrays of the
    above; pandas DataFrames, Series and indexes whose dtypes are those,
    timezone-aware datetimes or categoricals of those, with their labels,
    names and frequency; Arrow tables and Polars frames and series. Anything
    else, such as a period, interval, sparse or other extension column, is
    keyed by its identity (see :meth:`local`), as a whole: its call runs
    rather than share a result.
    """

    def __init__(self, hold: list[_Held] | None = None) -> None:
        self.shared = True
        self.exact = False
        self.hold = hold if hold is not None else []

    def local(self, value: t.Any, **payload: t.Any) -> dict[str, t.Any]:
        """Encode *value* by its identity, which no other call shares.

        While encoding the contents of a NumPy or pandas value, raises
        :class:`_Inexact` instead: its parts may be made afresh for each key,
        so the identity of the whole value is used.
        """
        if self.exact:
            raise _Inexact(_type_name(value))
        self.shared = False
        return self.typed(value, identity=_identity(value, self.hold), **payload)

    def typed(self, value: t.Any, /, **payload: t.Any) -> dict[str, t.Any]:
        return {_TAG: _type_name(value), **payload}

    def __call__(self, value: t.Any) -> t.Any:
        kind = type(value)
        if value is None or kind in (bool, int, float, str):
            return value
        if kind is list:
            return [self(v) for v in value]
        if kind is dict and all(type(k) is str and not k.startswith(_TAG) for k in value):
            return {k: self(v) for k, v in value.items()}
        if kind is dict:
            items = sorted(
                ([self(k), self(v)] for k, v in value.items()), key=lambda kv: _sort_key(kv[0])
            )
            return self.typed(value, items=items)
        if kind is OrderedDict:
            # Unlike a dict, an OrderedDict's order counts towards equality.
            return self.typed(value, items=[[self(k), self(v)] for k, v in value.items()])
        if isinstance(value, Mapping):
            return self.local(value)
        if isinstance(value, (list, tuple)):
            return self.typed(value, items=[self(v) for v in value])
        if isinstance(value, (set, frozenset)):
            return self.typed(value, items=sorted((self(v) for v in value), key=_sort_key))
        if isinstance(value, memoryview):
            return self.typed(
                value,
                format=value.format,
                shape=list(value.shape or ()),
                digest=_digest(value.tobytes()),
            )
        if isinstance(value, (bytes, bytearray)):
            return self.typed(value, digest=_digest(bytes(value)))
        try:
            return self._value(value)
        except _Inexact:
            raise
        except Exception:
            logger.debug("Could not fingerprint a %s", _type_name(value), exc_info=True)
            return self.local(value)

    def _exactly(self, encode: Callable[[t.Any], t.Any], value: t.Any) -> t.Any:
        """Encode a NumPy or pandas *value* with *encode*, or by its identity if it can't be exactly."""
        if self.exact:
            return encode(value)
        self.exact = True
        try:
            return encode(value)
        except Exception as exc:
            logger.debug("Keying a %s by identity: %s", _type_name(value), exc)
        finally:
            self.exact = False
        return self.local(value, contents=_approximate(value))

    def _value(self, value: t.Any) -> t.Any:
        import decimal
        import enum
        import pathlib

        if isinstance(value, enum.Enum):
            return self.typed(value, value=self(value.value))
        if isinstance(value, (decimal.Decimal, uuid.UUID, pathlib.PurePath)):
            return self.typed(value, value=str(value))
        import numpy as np
        import pandas as pd

        if value is pd.NaT:
            return self.typed(value)
        if isinstance(value, (pd.Timestamp, pd.Timedelta)):
            return self.typed(
                value, value=value.value, unit=value.unit, tz=str(getattr(value, "tz", None))
            )
        if isinstance(value, (dt.datetime, dt.time)):
            return self.typed(value, value=value.isoformat(), tz=str(value.tzinfo))
        if isinstance(value, dt.date):
            return self.typed(value, value=value.isoformat())
        if isinstance(value, dt.timedelta):
            return self.typed(value, value=[value.days, value.seconds, value.microseconds])
        if isinstance(value, np.ndarray):
            return self._exactly(self._array, value)
        if isinstance(value, np.generic):
            return self._exactly(lambda v: self.typed(v, value=self._array(np.asarray(v))), value)
        if isinstance(value, pd.DataFrame):
            return self._exactly(self._frame, value)
        if isinstance(value, pd.Series):
            return self._exactly(self._series, value)
        if isinstance(value, pd.Index):
            return self._exactly(self._index, value)
        if isinstance(value, (bool, int, float, str)):
            base = next(b for b in (bool, int, float, str) if isinstance(value, b))
            return self.typed(value, value=base(value))
        return self._native(value)

    def _frame(self, frame: t.Any) -> dict[str, t.Any]:
        return self.typed(
            frame,
            columns=self._index(frame.columns),
            index=self._index(frame.index),
            data=[self._column(frame.iloc[:, i]) for i in range(frame.shape[1])],
        )

    def _series(self, series: t.Any) -> dict[str, t.Any]:
        return self.typed(
            series,
            name=self(series.name),
            index=self._index(series.index),
            data=self._column(series),
        )

    def _array(self, value: t.Any) -> dict[str, t.Any]:
        import numpy as np

        if value.dtype.hasobject and value.dtype.kind == "O":
            data = self(value.tolist())
        elif value.dtype.kind in _EXACT_KINDS:
            data = _digest(np.ascontiguousarray(value).tobytes())
        else:
            raise _Inexact(str(value.dtype))
        fields = {"dtype": str(value.dtype), "shape": list(value.shape), "data": data}
        if isinstance(value, np.ma.MaskedArray):
            fields["data"] = self._array(np.asarray(value.data))
            fields["mask"] = _digest(np.ascontiguousarray(np.ma.getmaskarray(value)).tobytes())
            fields["fill_value"] = self(value.fill_value)
        return self.typed(value, **fields)

    def _column(self, values: t.Any) -> list[t.Any]:
        """Return the dtype and contents of a series or index, without its labels."""
        import numpy as np
        import pandas as pd

        dtype = values.dtype
        if isinstance(dtype, np.dtype):
            data = self._array(np.asarray(values))
        elif isinstance(dtype, pd.DatetimeTZDtype):
            data = self._array(np.asarray(values.array.asi8))
        elif isinstance(dtype, pd.CategoricalDtype):
            codes = values.cat.codes if isinstance(values, pd.Series) else values.codes
            data = [
                self._index(dtype.categories),
                bool(dtype.ordered),
                self._array(np.asarray(codes)),
            ]
        else:
            raise _Inexact(str(dtype))
        return [str(dtype), data]

    def _index(self, index: t.Any) -> dict[str, t.Any]:
        import numpy as np
        import pandas as pd

        if isinstance(index, pd.RangeIndex):
            return self.typed(
                index, range=[index.start, index.stop, index.step], name=self(index.name)
            )
        if isinstance(index, pd.MultiIndex):
            # Each level as it is and its codes: the values per level lose the
            # level's dtype when a code is missing (-1).
            levels = [self._index(level) for level in index.levels]
            codes = [self._array(np.asarray(c)) for c in index.codes]
            return self.typed(index, names=self(list(index.names)), levels=levels, codes=codes)
        return self.typed(
            index, name=self(index.name), freq=self._freq(index), data=self._column(index)
        )

    def _freq(self, index: t.Any) -> t.Any:
        # freqstr alone conflates offsets with parameters, such as business
        # days with different holidays ("C"), so the parameters count too,
        # and a custom business calendar by the working days and holidays
        # it holds, which the parameters may not show.
        freq = getattr(index, "freq", None)
        if freq is None:
            return None
        kwds = {k: v for k, v in freq.kwds.items() if k != "calendar"}
        calendar = getattr(freq, "calendar", None)
        if calendar is not None:
            calendar = [self._array(calendar.weekmask), self._array(calendar.holidays)]
        return self.typed(
            freq,
            freqstr=freq.freqstr,
            n=freq.n,
            normalize=freq.normalize,
            kwds=self(kwds),
            calendar=calendar,
        )

    def _native(self, value: t.Any) -> t.Any:
        from panel_flowdash.queryable import NarwhalsQueryable

        if isinstance(value, NarwhalsQueryable):
            if value.is_lazy:
                return self.typed(
                    value, identity=self.local(value), query=_query_text(value.to_native())
                )
            return self.typed(value, data=self(value.to_native()))
        if hasattr(value, "apply_filters") and hasattr(value, "to_frame"):
            return self.local(value)
        import narwhals as nw

        frame = nw.from_native(value, eager_only=True, pass_through=True)
        if isinstance(frame, nw.DataFrame):
            return self.typed(value, table=_arrow_digest(frame.to_arrow()))
        series = nw.from_native(value, series_only=True, pass_through=True)
        if isinstance(series, nw.Series):
            import pyarrow as pa

            column = series.to_arrow()
            return self.typed(
                value, series=_arrow_digest(pa.table({"values": column})), name=self(series.name)
            )
        return self.local(value)


def _query_text(native: t.Any) -> str | None:
    """Return the query a lazy frame runs, when it can tell without running it."""
    for read in (
        lambda: native.sql_query(),
        lambda: native.explain(optimized=False),
        lambda: native.compile(),
    ):
        try:
            return str(read())
        except Exception:
            continue
    return None


def call_key(
    tool: str,
    args: Mapping[str, t.Any],
    scope: str = "",
    shared: bool = True,
    hold: list[t.Any] | None = None,
) -> str:
    """Return the key a call's result is cached and stored under: a hash of the tool and its arguments.

    Tables, series and arrays count by their contents. An argument only its
    identity tells apart (a lazy query, an object of an unknown type), or
    *shared* False for a call whose result depends on the session calling,
    makes a key starting with :data:`LOCAL_KEY`, which the process cache
    never shares. *scope* tells apart calls whose result depends on more
    than these, such as the project whose MCP server answers them or who calls.
    Identity tokens of objects that can't be weakly referenced stay the same
    only while the caller keeps what is added to *hold*.
    """
    fingerprint = _Fingerprint(hold)
    call = {"tool": tool, "args": fingerprint(dict(args)), **({"scope": scope} if scope else {})}
    text = json.dumps(call, sort_keys=True)
    digest = hashlib.sha256(text.encode()).hexdigest()[:32]
    return digest if fingerprint.shared and shared else LOCAL_KEY + digest


def result_kind(value: t.Any, declared: str = "auto") -> str:
    """Return the kind of a tool's *value*: the *declared* one, or as told from the value."""
    if declared != "auto":
        return declared
    if _is_frame(value):
        return "table"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list) and value and all(isinstance(v, Mapping) for v in value):
        return "table"
    if isinstance(value, Mapping) and value and all(isinstance(v, list) for v in value.values()):
        return "table"
    if _is_image(value) or hasattr(value, "to_dict") or hasattr(value, "savefig"):
        return "figure"
    return "json"


def _is_image(value: t.Any) -> bool:
    media = getattr(value, "media_type", None)
    return isinstance(media, str) and media.startswith("image/") and hasattr(value, "data")


def as_table(value: t.Any) -> t.Any:
    """Return *value* as a DataFrame, None when it cannot be one."""
    if _is_frame(value):
        return value
    try:
        import pandas as pd

        if isinstance(value, Mapping) and "rows" in value and isinstance(value["rows"], list):
            value = value["rows"]
        return pd.DataFrame(value)
    except Exception:
        return None


def as_text(value: t.Any) -> str:
    """Return *value* as text: itself if it is text, else as JSON."""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(_json_ready(value), indent=2, default=str)
    except (TypeError, ValueError):
        return str(value)


def as_figure(value: t.Any) -> t.Any:
    """Return *value* as something a view shows: an image the tool returned as a pane.

    None for text and plain data, which a view must show as text: rendered
    as a figure, a tool's string would be markup.
    """
    if _is_image(value):
        return pn.pane.Image(io.BytesIO(value.data), sizing_mode="stretch_width")
    if value is None or isinstance(value, (str, bytes, Mapping, list, tuple, int, float, bool)):
        return None
    return value


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class ToolResult:
    """What a tool node's run produced, as kept with the dashboard."""

    tool: str
    key: str
    kind: str
    at: str
    value: t.Any = None
    seconds: float | None = None
    by: str | None = None
    cost: float | None = None

    def to_data(self) -> dict[str, t.Any]:
        """Return the result as JSON-ready data; a value too large to keep is left out."""
        data = {
            "tool": self.tool,
            "key": self.key,
            "kind": self.kind,
            "at": self.at,
            "seconds": self.seconds,
            "by": self.by,
            "cost": self.cost,
        }
        value = self.value
        if self.kind == "table":
            frame = as_table(value)
            if frame is not None and len(frame) <= _MAX_STORED_ROWS:
                data["value"] = json.loads(frame.to_json(orient="split", date_format="iso"))
        elif self.kind in ("text", "json"):
            try:
                text = json.dumps(_json_ready(value))
            except (TypeError, ValueError):
                text = None
            if text is not None and len(text) <= _MAX_STORED_TEXT:
                data["value"] = _json_ready(value)
        return {k: v for k, v in data.items() if v is not None}

    @classmethod
    def from_data(cls, data: t.Any) -> ToolResult | None:
        """Return the result stored as *data*, None when it is not one."""
        if not isinstance(data, Mapping):
            return None
        try:
            kind = str(data["kind"])
            value = data.get("value")
            if kind == "table" and isinstance(value, Mapping):
                import pandas as pd

                value = pd.DataFrame(**{k: value[k] for k in ("data", "columns", "index")})
            return cls(
                tool=str(data["tool"]),
                key=str(data["key"]),
                kind=kind,
                at=str(data["at"]),
                value=value,
                seconds=data.get("seconds"),
                by=data.get("by"),
                cost=data.get("cost"),
            )
        except (KeyError, TypeError, ValueError):
            return None

    @property
    def kept(self) -> bool:
        """Whether the value is held: a result stored without its value is not."""
        return self.value is not None or self.kind in ("text", "json")

    @property
    def time(self) -> str:
        """Return when the tool ran, as HH:MM in local time."""
        try:
            return dt.datetime.fromisoformat(self.at).astimezone().strftime("%H:%M")
        except ValueError:
            return self.at

    def caption(self, title: str) -> str:
        """Return the line naming the tool, when it ran, for whom, how long it took and what it cost."""
        parts = [f"{title} ran at {self.time}"]
        if self.by:
            parts[0] += f" for {self.by}"
        if self.seconds is not None:
            parts.append(f"{self.seconds:.1f} s")
        if self.cost:
            parts.append(dollars(self.cost))
        return " · ".join(parts)


_CACHE: OrderedDict[str, ToolResult] = OrderedDict()


def cached(key: str) -> ToolResult | None:
    """Return the result cached under *key* in this process, None if there is none."""
    if key.startswith(LOCAL_KEY):
        return None
    result = _CACHE.get(key)
    if result is not None:
        _CACHE.move_to_end(key)
    return result


def remember(result: ToolResult) -> None:
    """Cache *result* under its key for the nodes of every session of this process."""
    if result.key.startswith(LOCAL_KEY):
        return
    _CACHE[result.key] = result
    _CACHE.move_to_end(result.key)
    while len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)


# --------------------------------------------------------------------------
# The session's tools
# --------------------------------------------------------------------------


@dataclass
class ToolService:
    """The tools a session's Tool nodes may call, who calls them and what needs approval.

    Parameters
    ----------
    tools
        The host tools offered, by name; None offers those registered with
        :func:`register_tool`.
    mcp_servers
        Returns the configured MCP servers (see
        :func:`panel_flowdash.mcp.configured_servers`).
    connect
        Returns a new, not yet entered connection to an MCP server (a
        pydantic-ai ``MCPToolset``), with the app's stdio and secret policies.
    server_allowed
        Called with an MCP server's config; False keeps the server from this
        person: it is neither connected to nor listed. None allows every
        server.
    authorize
        Called with a tool's name; False keeps the tool from this person,
        e.g. the MCP server's or tool's access rules and the app's
        ``tool_authorize``. None allows every tool.
    approval_rules
        Returns the app's ``panel_agents.ApprovalRule`` objects, which Tool
        nodes apply to their calls as the assistant does.
    models
        The session's models, for a host tool's ``ctx`` to count and audit
        model calls in.
    user
        Who calls, recorded on approvals and in the audit log.
    audit
        Called as ``audit(kind, **fields)`` for every call, approval and denial;
        returns the entry written.
    history
        Called as ``history(limit)``, returns the audit log's latest *limit*
        entries (all of them for None): each node's own log, and the record
        a standing approval is checked against.
    asset
        Returns the id of the dashboard open in the session, as the audit
        log names it.
    project_key
        Scopes the tools listed from MCP servers, and the cached results, to
        the project.
    """

    tools: Mapping[str, NodeTool] | None = None
    mcp_servers: Callable[[], Sequence[MCPServerConfig]] | None = None
    connect: Callable[[MCPServerConfig], t.Any] | None = None
    server_allowed: Callable[[MCPServerConfig], bool] | None = None
    authorize: Callable[[str], bool] | None = None
    approval_rules: Callable[[], Sequence[t.Any]] | None = None
    models: ModelService | None = None
    user: str | None = None
    audit: Callable[..., t.Any] | None = None
    history: Callable[[int | None], Sequence[Mapping[str, t.Any]]] | None = None
    asset: Callable[[], str | None] | None = None
    project_key: str = ""

    def _users(self) -> set[str]:
        """Return the IDs the session names its person by: the tool user and the models' user."""
        users = (self.user, self.models.user if self.models is not None else None)
        return {u for u in users if u is not None}

    def caller(self) -> str | None:
        """Return the signed-in person known to call, exactly as the session names them.

        None when nobody is named, the name is a placeholder (blank,
        anonymous or guest), or the tool user and the person the session's
        models spend for disagree.
        """
        from panel_flowdash.auth import ANONYMOUS_USER

        users = self._users()
        if len(users) != 1:
            return None
        (name,) = users
        return None if str(name).strip().lower() in ("", ANONYMOUS_USER, "guest") else name

    def scope(self, name: str) -> str:
        """Return what the result of a call to the tool *name* depends on beyond its arguments.

        A tool may answer each person differently (their own account, their
        own data), so one person's result is never handed to another.
        """
        users = self._users()
        return json.dumps((self.project_key, next(iter(users)) if len(users) == 1 else None))

    def shares(self, name: str) -> bool:
        """Return whether results of the tool *name* may be shared with other sessions of this process.

        A tool taking ``ctx`` never is: its result may depend on anything the
        context carries (the person, the dashboard, the node). Nor is any tool
        when the session names its person inconsistently, nor an MCP tool or
        one registered ``per_user`` when no signed-in person is known to call.
        """
        from panel_flowdash.mcp import is_mcp_tool

        if len(self._users()) > 1:
            return False
        tool = self._host().get(name)
        if tool is not None and tool.takes_context:
            return False
        per_user = is_mcp_tool(name) or (tool is not None and tool.per_user)
        return not per_user or self.caller() is not None

    def asset_id(self) -> str | None:
        """Return the id of the dashboard open in the session, None if unknown."""
        if self.asset is None:
            return None
        try:
            return self.asset()
        except Exception:
            logger.exception("Could not read the dashboard open in the session")
            return None

    def _host(self) -> Mapping[str, NodeTool]:
        return self.tools if self.tools is not None else _TOOLS

    def _servers(self) -> dict[str, MCPServerConfig]:
        if self.mcp_servers is None:
            return {}
        try:
            configs = self.mcp_servers()
        except Exception:
            logger.exception("Could not read the MCP servers for Tool nodes")
            return {}
        return {c.name: c for c in configs if c.offered("nodes") and self._server_allowed(c)}

    def _server_allowed(self, config: MCPServerConfig) -> bool:
        if self.server_allowed is None:
            return True
        try:
            return bool(self.server_allowed(config))
        except Exception:
            logger.exception("Authorizing MCP server %r failed; denying it", config.name)
            return False

    def _listing(self, config: MCPServerConfig) -> tuple[str, str, str] | None:
        """Return the key of *config*'s tools in :data:`_MCP_TOOLS`.

        None for an OAuth server when no one is signed in: its tools are
        those of a person's own account, so they are neither listed nor kept.
        """
        if not config.is_oauth:
            return (self.project_key, config.name, "")
        return (self.project_key, config.name, self.user) if self.user else None

    def _listed(self, config: MCPServerConfig | None) -> Mapping[str, ToolInfo]:
        key = self._listing(config) if config is not None else None
        return _MCP_TOOLS.get(key, {}) if key is not None else {}

    def allowed(self, name: str) -> bool:
        """Whether this person may call the tool *name*."""
        if self.authorize is None:
            return True
        try:
            return bool(self.authorize(name))
        except Exception:
            logger.exception("Authorizing tool %r failed; denying it", name)
            return False

    def offered(self) -> dict[str, ToolInfo]:
        """Return the tools this person may call, by name: the host's, then those of MCP servers listed so far."""
        tools = {
            name: ToolInfo(
                name=name,
                title=tool.title,
                description=tool.description,
                schema=tool.schema,
                result=tool.result,
                approval=tool.approval,
            )
            for name, tool in self._host().items()
        }
        for config in self._servers().values():
            tools.update(self._listed(config))
        return {name: info for name, info in tools.items() if self.allowed(name)}

    def info(self, name: str) -> ToolInfo | None:
        """Return what is known of the tool *name*, None if it is not offered or not listed yet."""
        tool = self._host().get(name)
        if tool is not None:
            info = ToolInfo(
                name=name,
                title=tool.title,
                description=tool.description,
                schema=tool.schema,
                result=tool.result,
                approval=tool.approval,
            )
        else:
            from panel_flowdash.mcp import parse_mcp_tool_name

            parsed = parse_mcp_tool_name(name)
            config = self._servers().get(parsed[0]) if parsed else None
            info = self._listed(config).get(name)
        return info if info is not None and self.allowed(name) else None

    async def discover(self, timeout: float | None = None) -> dict[str, ToolInfo]:
        """List the tools of every MCP server not listed yet, then return :meth:`offered`.

        A server that cannot be reached is skipped, and asked again next time.
        """
        servers = [
            c
            for c in self._servers().values()
            if (key := self._listing(c)) is not None and key not in _MCP_TOOLS
        ]
        if servers and self.connect is not None:
            await asyncio.gather(*(self._list(c, timeout) for c in servers))
        return self.offered()

    async def _list(self, config: MCPServerConfig, timeout: float | None) -> None:
        key = self._listing(config)
        if key is None:
            return
        try:
            connection = self.connect(config)
            async with connection:
                tools = await asyncio.wait_for(
                    connection.list_tools(), timeout=timeout or config.timeout
                )
        except Exception as exc:
            from panel_flowdash.value_text import error_text

            logger.warning(
                "Could not list the tools of MCP server %r: %s", config.name, error_text(exc)
            )
            return
        _MCP_TOOLS[key] = _mcp_infos(config, tools)

    def approval_rule(self, name: str, args: Mapping[str, t.Any]) -> t.Any:
        """Return the rule that makes a call to *name* with *args* need approval, None if none does."""
        from panel_agents import ApprovalPolicy, ApprovalRule

        rules = list(self.approval_rules()) if self.approval_rules is not None else []
        rule = ApprovalPolicy(rules).rule_for(name, dict(args))
        if rule is not None:
            return rule
        tool = self._host().get(name)
        if tool is not None and tool.approval:
            return ApprovalRule(name)
        from panel_flowdash.mcp import parse_mcp_tool_name

        parsed = parse_mcp_tool_name(name)
        if parsed is not None:
            config = self._servers().get(parsed[0])
            if config is None or not config.is_auto_approved(parsed[1]):
                return ApprovalRule(name)
        return None

    async def call(
        self,
        name: str,
        args: Mapping[str, t.Any],
        *,
        timeout: float | None,
        ctx: t.Any = None,
    ) -> t.Any:
        """Call the tool *name* with *args* and return what it returns.

        Raises :class:`ToolRefused` when the tool is not offered, takes longer
        than *timeout* seconds or fails.
        """
        if not self.allowed(name):
            raise ToolRefused(f"You may not use the tool `{name}`.")
        tool = self._host().get(name)
        if tool is not None:
            return await self._call_host(tool, args, timeout, ctx)
        from panel_flowdash.mcp import parse_mcp_tool_name

        parsed = parse_mcp_tool_name(name)
        config = self._servers().get(parsed[0]) if parsed is not None else None
        if parsed is None or config is None or self.connect is None:
            raise ToolRefused(f"No tool `{name}` is available here.")
        try:
            connection = self.connect(config)
        except Exception as exc:
            raise ToolRefused(_error(f"MCP server {config.name!r} is unavailable", exc)) from exc
        if not hasattr(connection, "direct_call_tool"):
            raise ToolRefused(f"MCP server {config.name!r} cannot be called from a Tool node.")
        limit = timeout if timeout else config.timeout

        async def run():
            async with connection:
                return await connection.direct_call_tool(parsed[1], dict(args))

        return await _within(run(), limit, name)

    async def _call_host(
        self, tool: NodeTool, args: Mapping[str, t.Any], timeout: float | None, ctx: t.Any
    ) -> t.Any:
        kwargs = dict(args)
        if tool.takes_context:
            kwargs["ctx"] = ctx
        if inspect.iscoroutinefunction(tool.func):
            work = tool.func(**kwargs)
        else:
            work = asyncio.to_thread(tool.func, **kwargs)
        return await _within(work, timeout, tool.name)


def _error(prefix: str, exc: BaseException) -> str:
    from panel_flowdash.value_text import error_text

    return f"{prefix}: {error_text(exc)}"


async def _within(work: t.Awaitable, timeout: float | None, name: str) -> t.Any:
    try:
        if timeout:
            return await asyncio.wait_for(work, timeout=timeout)
        return await work
    except TimeoutError as exc:
        raise ToolRefused(
            f"The tool `{name}` took longer than the node's cap of {timeout:g} s."
        ) from exc
    except ModelRefused:
        raise
    except Exception as exc:
        logger.warning("Tool %r failed", name, exc_info=True)
        raise ToolRefused(_error(f"The tool `{name}` failed", exc)) from exc


def app_tool_service(app: t.Any, models: ModelService | None = None) -> ToolService:
    """Return the :class:`ToolService` of a ``FlowDashApp`` session: its MCP servers, rules and audit log."""
    from pathlib import Path

    from panel_flowdash.mcp import (
        mcp_server_authorized,
        mcp_tool_authorized,
        parse_mcp_tool_name,
        project_check_key,
    )

    def directory():
        project = app._settings_project()
        if project.directory is not None:
            return project.directory
        return Path(app.project_dir) if app.project_dir is not None else None

    def servers():
        return [c for c in app._mcp_configs() if c.offered("nodes")]

    def connect(config):
        from panel_flowdash.agent.mcp import _create_raw_toolset

        oauth_manager = (
            app._oauth_manager() if config.is_oauth and hasattr(app, "_oauth_manager") else None
        )
        return _create_raw_toolset(
            config,
            allowed_stdio=app._allowed_stdio_commands(),
            allowed_stdio_env=app._allowed_stdio_env(),
            allowed_secret_env=app._allowed_secret_env_vars(),
            directory=directory(),
            identity=getattr(app, "_identity", None),
            oauth_manager=oauth_manager,
        )

    def is_admin() -> bool:
        # Admin status is read fresh, so a demoted admin loses what it allowed at once.
        if hasattr(app, "_authorize_admin"):
            return app._authorize_admin(fresh=True)
        return bool(getattr(app, "is_admin", False))

    def server_allowed(config) -> bool:
        return mcp_server_authorized(config, app._identity, is_admin=is_admin())

    def authorize(name: str) -> bool:
        parsed = parse_mcp_tool_name(name)
        if parsed is not None:
            config = {c.name: c for c in servers()}.get(parsed[0])
            if config is None:
                return False
            if not mcp_tool_authorized(config, parsed[1], app._identity, is_admin=is_admin()):
                return False
        return app._tool_authorized(name)

    def rules():
        from panel_flowdash.permissions import approval_rules

        permissions = getattr(app, "_permissions", None) or {}
        return [*app.agent_approval_rules, *approval_rules(permissions)]

    try:
        project = app._settings_project()
        key = project_check_key(project, directory())
    except Exception:
        key = ""
    return ToolService(
        mcp_servers=servers,
        connect=connect,
        server_allowed=server_allowed,
        authorize=authorize,
        approval_rules=rules,
        models=models,
        user=app._user_id,
        audit=app._audit,
        history=lambda limit: app._audit_trail().entries(limit=limit),
        asset=lambda: (app._audit_asset() or {}).get("id"),
        project_key=key,
    )


# --------------------------------------------------------------------------
# The component
# --------------------------------------------------------------------------


async def _tool_choices(config: Mapping[str, t.Any], inputs: Mapping[str, t.Any]) -> dict:
    from panel_flowdash.config_choices import Choices
    from panel_flowdash.editor import current_dashboard

    editor = current_dashboard()
    service = editor.context.get(CONTEXT_KEY) if editor is not None else None
    if not isinstance(service, ToolService):
        return {}
    tools = await service.discover()
    choices = {"tool": Choices({info.title: name for name, info in tools.items()})}
    info = tools.get(config.get("tool") or "")
    choices["arguments"] = Choices([], schema=dict(info.schema) if info is not None else None)
    return choices


_APPROVAL_LABELS = {"approve": "Approve and run", "approved": "Approved"}
_ids = itertools.count()

#: The node's input ports.
_INPUTS = ("data", "context", "value")


@register(
    page=False,
    component=True,
    title="Tool",
    icon="build",
    tags=["tool", "mcp"],
    description=(
        "Calls an MCP tool or a tool the app registers with arguments from its config "
        "and inputs and outputs the result as a table, text or figure. Arguments take an "
        "input with a placeholder such as `{{ data }}` or `{{ data.gene }}`. Calls with "
        "side effects wait for a person's approval."
    ),
    summary=(
        "Calls an MCP or app tool with arguments from its inputs; outputs a table, text or figure."
    ),
    config=[
        "tool",
        "arguments",
        "result_kind",
        "approval",
        "refresh",
        "timeout",
        "cost_cap",
        "standing",
        "output",
    ],
    config_choices=_tool_choices,
    requires=[
        {
            "key": "data",
            "label": "Table",
            "type": "DataFrame",
            "required": False,
            "blocking": False,
        },
        {"key": "context", "label": "Text", "type": "str", "required": False, "blocking": False},
        {"key": "value", "label": "Value", "required": False, "blocking": False},
    ],
    provides=[
        {"key": "table", "label": "Table", "type": "DataFrame"},
        {"key": "text", "label": "Text", "type": "str"},
        {"key": "figure", "label": "Figure"},
        {"key": "result", "label": "Result"},
    ],
    default_size={"height": 340},
)
class Tool(_AutoRefresh, Viewer):
    """A call to a tool with arguments from the node's config and inputs, its result published by kind."""

    data = param.Parameter(default=None, doc="A table an argument may take with `{{ data }}`.")

    context = param.Parameter(default=None, doc="Text an argument may take with `{{ context }}`.")

    value = param.Parameter(default=None, doc="A value an argument may take with `{{ value }}`.")

    table = param.Parameter(default=None, doc="The result, when it is a table.")

    text = param.String(default="", doc="The result as text.")

    figure = param.Parameter(default=None, doc="The result, when it is a figure or image.")

    result = param.Parameter(default=None, doc="The result as the tool returned it.")

    tool = param.String(
        default="",
        label="Tool",
        doc="The tool to call: an MCP tool, `mcp_<server>__<tool>`, or one the app registers.",
    )

    arguments = param.Dict(
        default={},
        label="Arguments",
        doc=(
            "The tool's arguments. A value `{{ data }}`, `{{ data.column }}`, `{{ context }}` "
            "or `{{ value }}` takes it from an input."
        ),
        metadata={"flowdash": {"widget": ARGUMENTS_WIDGET}},
    )

    result_kind = param.Selector(
        default="auto",
        objects=RESULT_KINDS,
        label="Result",
        doc="What the result is published as, by default as the tool says or as it looks.",
    )

    approval = param.Selector(
        default="rules",
        objects=APPROVAL,
        label="Ask for approval",
        doc=(
            "Whether a call waits for a person's approval as the app's rules say (MCP tools "
            "not auto-approved by their server, and the approval rules) or on every run."
        ),
    )

    refresh = param.Selector(
        default="manual",
        objects=REFRESH,
        label="Refresh",
        doc=(
            "When the inputs change: keep the result, marked stale, until someone runs it "
            "again (Manual); run again once they settle (On change); or only while the "
            "tile is on screen (When shown)."
        ),
    )

    timeout = param.Number(
        default=DEFAULT_TIMEOUT,
        bounds=(0, None),
        allow_None=True,
        label="Time cap per run (s)",
        doc="A call that takes longer than this many seconds is stopped. Empty: the server's own.",
    )

    cost_cap = param.Number(
        default=0.05,
        bounds=(0, None),
        allow_None=True,
        label="Cost cap per run ($)",
        doc=(
            "A tool that calls models through its context is stopped once they cost more "
            "than this many US dollars. Empty: no cap."
        ),
    )

    standing = param.Dict(
        default=None,
        allow_None=True,
        precedence=-1,
        doc=(
            "A person's approval of every call of the tool on this dashboard, for themselves "
            "alone: the tool, who, when and a hash of the call it covers."
        ),
        metadata={"flowdash": {"two_way": True, "agent": False}},
    )

    output = param.Dict(
        default=None,
        allow_None=True,
        precedence=-1,
        doc="The last result, with the key of the call it answers, stored with the dashboard.",
        metadata={"flowdash": {"two_way": True, "agent": False}},
    )

    stale = param.Boolean(default=False, doc="Whether the inputs changed since the result.")

    running = param.Boolean(default=False, doc="Whether the tool is being called.")

    waiting = param.Boolean(default=False, doc="Whether a call waits for approval.")

    message = param.String(default="", doc="Why the node did not run, or how its run failed.")

    def __init__(self, **params):
        super().__init__(**params)
        from panel_flowdash.editor import current_dashboard

        editor = current_dashboard()
        self._editor = None if editor is None else weakref.ref(editor)
        self._result = ToolResult.from_data(self.output)
        self._key: str | None = None
        # What the identity tokens in the current key need kept alive, and the
        # result of this node's own last run, with what its tokens need.
        self._held: list[t.Any] = []
        self._live: tuple[ToolResult, list[t.Any]] | None = None
        self._storing = False
        self._approval: tuple[t.Any, t.Any, asyncio.Future] | None = None
        self._card = self._standing_button = None
        self._known: ToolInfo | None = None
        self._log_entries: tuple[tuple[str | None, str | None], list] | None = None
        self._shown = ModelNodeVisibility(height=1, margin=0, sizing_mode="stretch_width")
        self._shown.param.watch(self._on_shown, "shown")
        self._build_view()
        if self._result is not None:
            self._publish(self._result)
        self._check()

    @property
    def service(self) -> ToolService | None:
        """The session's tools, from the editor's context; None when it has none."""
        editor = self._editor() if self._editor is not None else None
        service = editor.context.get(CONTEXT_KEY) if editor is not None else None
        return service if isinstance(service, ToolService) else None

    @property
    def can_run(self) -> bool:
        """Whether the person may call the tool: only people who may edit the dashboard."""
        editor = self._editor() if self._editor is not None else None
        return editor is not None and not editor.read_only

    def _info(self) -> ToolInfo | None:
        """Return what the session knows of the node's tool, kept per tool once found."""
        if self._known is not None and self._known.name == self.tool:
            return self._known
        service = self.service
        info = service.info(self.tool) if service is not None and self.tool else None
        self._known = info
        return info

    def _title(self) -> str:
        info = self._info()
        return info.title if info is not None else (self.tool or "No tool")

    def _inputs(self) -> dict[str, t.Any]:
        return {
            port: value
            for port in INPUTS
            if (value := getattr(self, port)) is not None and not is_failure(value)
        }

    def _bind(self) -> tuple[dict[str, t.Any], tuple[str, ...]]:
        """Return the call's arguments, with the inputs and the schema's defaults filled in, and the inputs missing."""
        from panel_flowdash.mcp import is_mcp_tool

        args, missing = bind_arguments(
            self.arguments or {}, self._inputs(), json_only=is_mcp_tool(self.tool)
        )
        info = self._info()
        for name, prop in (
            (info.schema if info is not None else {}).get("properties") or {}
        ).items():
            if name not in args and isinstance(prop, Mapping) and "default" in prop:
                args[name] = prop["default"]
        return args, missing

    def key(self) -> str | None:
        """Return the key of the call the current config and inputs make, None when it cannot be made."""
        if not self.tool:
            return None
        try:
            args, missing = self._bind()
        except ToolRefused:
            return None
        return None if missing else self._call_key(args)

    def _call_key(self, args: Mapping[str, t.Any]) -> str:
        service = self.service
        hold: list[t.Any] = []
        if service is None:
            key = call_key(self.tool, args, hold=hold)
        else:
            key = call_key(
                self.tool, args, service.scope(self.tool), service.shares(self.tool), hold
            )
        self._held = hold
        return key

    def _current(self, result: ToolResult, key: str) -> bool:
        """Whether *result* is that of the call *key*.

        A key starting with :data:`LOCAL_KEY` only matches the result of a
        call this node ran itself: output restored from a saved dashboard or
        copied from another node may come from an object since changed in
        place, another dashboard or another person.
        """
        if result.key != key:
            return False
        return not key.startswith(LOCAL_KEY) or (
            self._live is not None and self._live[0] is result
        )

    def _instance_id(self) -> str | None:
        """Return the node's id in the editor, None outside one."""
        editor = self._editor() if self._editor is not None else None
        if editor is None:
            return None
        for instance_id, instance in getattr(editor, "_component_instances", {}).items():
            if instance is self:
                return instance_id
        return None

    def _node_name(self) -> str | None:
        instance_id = self._instance_id()
        if instance_id is None:
            return None
        try:
            from panel_flowdash.agent.yaml_format import node_names
        except ImportError:
            return instance_id
        return node_names(self._editor()._tile_items).get(instance_id) or instance_id

    @param.depends("data", "context", "value", "tool", "arguments", watch=True)
    def _check(self):
        """Use the result of the current call if there is one, else mark it stale and maybe run."""
        self._cancel_pending()
        self._key = key = self.key()
        if self._approval is not None and self._approval[1] != key:
            self._drop_approval()
        if key is None:
            self.stale = False
        elif self._result is not None and self._current(self._result, key):
            self.stale = False
        elif (
            self.can_run
            and self.service is not None
            and self.service.allowed(self.tool)
            and self._can_reuse(self.service, self._bind()[0])
            and (hit := cached(key)) is not None
        ):
            self._use(hit)
        else:
            self.stale = self._result is not None
            if self.refresh == "on_change" or (self.refresh == "when_shown" and self._shown.shown):
                self._schedule(2.0)
        if hasattr(self, "_view"):
            self._update_view()

    @param.depends("output", watch=True)
    def _on_output(self):
        if self._storing:
            return
        stored = ToolResult.from_data(self.output)
        if stored is None or stored == self._result:
            return
        if self._result is not None and stored.key != self._key:
            return
        self._result = stored
        self._publish(stored)
        self._check()

    @param.depends("result_kind", watch=True)
    def _on_result_kind(self):
        if self._result is not None:
            self._publish(self._result)

    def _on_shown(self, event):
        if event.new and self.refresh == "when_shown" and (self.stale or self._result is None):
            self._schedule(0)

    async def _refresh(self):
        if self._key is not None and self._key == self.key():
            await self.run()

    def dispose(self):
        super().dispose()
        self._drop_approval()

    def _use(self, result: ToolResult, store: bool = True):
        self._result = result
        self.param.update(stale=False, message="")
        self._publish(result)
        if store:
            self._storing = True
            try:
                self.output = result.to_data()
            finally:
                self._storing = False

    def _publish(self, result: ToolResult):
        value = result.value
        kind = self.result_kind if self.result_kind != "auto" else result.kind
        table = as_table(value) if kind == "table" and value is not None else None
        self.param.update(
            result=value,
            table=table,
            text=as_text(value) if value is not None else "",
            figure=as_figure(value) if kind == "figure" and value is not None else None,
        )

    def _audit(self, kind: str, **fields: t.Any) -> Mapping[str, t.Any] | None:
        service = self.service
        if service is None or service.audit is None:
            return None
        name = self._node_name()
        try:
            entry = service.audit(kind, node=name, source="tool_node", **fields)
        except Exception:
            logger.exception("Could not write a Tool node's audit entry")
            return None
        if isinstance(entry, Mapping) and self._log_entries is not None:
            if self._log_entries[0] == (service.asset_id(), name):
                self._log_entries[1].append(entry)
                del self._log_entries[1][:-_LOG_ENTRIES]
        return entry

    async def run(self, force: bool = False) -> ToolResult | None:
        """Call the tool on the current inputs, unless the result of that call is cached.

        *force* calls it even then, e.g. when someone runs it again. Returns
        the result, or None when the node may not run or the call was denied
        or failed, with the reason in ``message``.
        """
        if self._calling or self._disposed:
            return None
        self._cancel_pending()
        key = self.key()
        self._calling = True
        try:
            return await self._run(force)
        except ToolRefused as exc:
            if not self._disposed:
                self.message = str(exc)
            return None
        finally:
            self._calling = False
            self.param.update(running=False, waiting=False)
            if not self._disposed and self.key() != key:
                self._check()
                if self._key is not None and self._result is None:
                    self.stale = True
            else:
                self._update_view()

    def _can_reuse(self, service, args):
        return self.approval != "always" and service.approval_rule(self.tool, args) is None

    async def _run(self, force: bool) -> ToolResult | None:
        service = self.service
        if service is None:
            raise ToolRefused("No tools are configured for this app.")
        if not self.can_run:
            raise ToolRefused("Only people who may edit this dashboard can run it.")
        if not self.tool:
            raise ToolRefused("Pick a tool to call.")
        if not service.allowed(self.tool):
            raise ToolRefused(f"You may not use the tool `{self.tool}`.")
        args, missing = self._bind()
        if missing:
            raise ToolRefused(f"Connect {', '.join(missing)}: an argument takes it.")
        key = self._call_key(args)
        if not force and self._can_reuse(service, args) and (hit := cached(key)) is not None:
            self._use(hit)
            return hit
        info = self._info()
        if info is None:
            # After a restart an MCP server's tools are listed again before the first call.
            await service.discover()
            self._known = None
            info = self._info()
            args, missing = self._bind()
            key = self._call_key(args)
        if info is not None and (problem := _missing_required(info.schema, args)):
            raise ToolRefused(problem)
        if self._disposed:
            return None
        args = await self._approve(service, args, key)
        if self._disposed or key != self.key():
            return None
        self.param.update(running=True, message="")
        ctx = None
        if service.models is not None:
            ctx = service.models.decision_context(
                self._node_name(), self.cost_cap, self.tool, who="The tool"
            )
        started = time.monotonic()
        try:
            value = await service.call(self.tool, args, timeout=self.timeout, ctx=ctx)
            if ctx is not None and ctx.refused is not None:
                raise ToolRefused(ctx.refused)
        except ModelRefused as exc:
            self._audit(
                "tool_call",
                tool=self.tool,
                status="failed",
                args=shown_arguments(args),
                error=str(exc),
                seconds=round(time.monotonic() - started, 3),
            )
            raise ToolRefused(str(exc)) from exc
        seconds = round(time.monotonic() - started, 3)
        self._audit(
            "tool_call",
            tool=self.tool,
            status="success",
            args=shown_arguments(args),
            seconds=seconds,
        )
        declared = info.result if info is not None else "auto"
        result = ToolResult(
            tool=self.tool,
            key=key,
            kind=result_kind(value, declared),
            at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            value=value,
            seconds=seconds,
            by=service.user,
            cost=ctx.spent if ctx is not None and ctx.calls else None,
        )
        if self._disposed or key != self.key():
            return None
        remember(result)
        self._live = (result, self._held)
        self._use(result)
        return result

    # ----------------------------------------------------------------------
    # Approval
    # ----------------------------------------------------------------------

    def _standing_for(self, tool: str) -> bool:
        """Whether the node holds a standing approval of *tool* that still covers its call."""
        standing = self.standing or {}
        return (
            bool(standing)
            and standing.get("tool") == tool
            and standing.get("config") == self._call_config()
        )

    def _wiring(self) -> list[tuple[t.Any, ...]] | None:
        """Return where the node's inputs come from: its incoming edges and literal inputs.

        None when the node is not in an editor, so nothing can be said of them.
        """
        instance_id = self._instance_id()
        if instance_id is None:
            return None
        edges = sorted(
            (
                (e["target_port"], e["source"], e["source_port"], e["transform"])
                for e in self._editor()._dataflow_graph.edges
                if e["target"] == instance_id
            ),
            key=lambda edge: json.dumps(edge, sort_keys=True, default=str),
        )
        wired = {edge[0] for edge in edges}
        literal = [
            (port, "literal", getattr(self, port))
            for port in _INPUTS
            if port not in wired and getattr(self, port) is not None
        ]
        return [*edges, *literal]

    def _call_config(self) -> str:
        """Return a hash of what the node calls and when.

        It covers the tool, its arguments as written (placeholders and all),
        the refresh mode and where each input comes from, so a standing
        approval covers the values flowing in along the approved wiring but
        lapses once someone edits the call, rewires an input or lets it run
        by itself.
        """
        spec = json.dumps(
            {
                "tool": self.tool,
                "arguments": self.arguments or {},
                "refresh": self.refresh,
                "wiring": self._wiring(),
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(spec.encode()).hexdigest()[:32]

    def _standing_grant(self, service: ToolService) -> Mapping[str, t.Any] | None:
        """Return the audit entry that granted the node's standing approval, None if there is none.

        The spec's ``standing`` only says which grant to look for: anyone who
        writes the spec could forge it, so a grant counts only when the audit
        log records the person calling now approving this call (the tool
        with these arguments) on this node of this dashboard at that time,
        not revoked since. One person's standing approval never runs a tool
        for another, who may be connected to it with their own account.
        """
        standing = self.standing or {}
        if not service.user or not self._standing_for(self.tool) or service.history is None:
            return None
        if standing.get("by") != service.user:
            return None
        name, asset = self._node_name(), service.asset_id()
        if name is None or asset is None:
            return None
        try:
            entries = service.history(None)
        except Exception:
            logger.exception("Could not read the audit log to check a standing approval")
            return None
        grant = None
        for entry in entries:
            if (
                entry.get("source") != "tool_node"
                or entry.get("kind") != "approval"
                or entry.get("node") != name
                or entry.get("asset") != asset
                or entry.get("tool") != self.tool
            ):
                continue
            decision = entry.get("decision")
            if (
                decision == "approved"
                and entry.get("standing") is True
                and entry.get("time") == standing.get("at")
                and entry.get("decided_by") == service.user
                and entry.get("config") == standing.get("config")
            ):
                grant = entry
            elif decision == "revoked" and grant is not None:
                grant = None
        return grant

    async def _approve(
        self, service: ToolService, args: dict[str, t.Any], key: str
    ) -> dict[str, t.Any]:
        """Return the arguments to call with once approved, raising :class:`ToolRefused` if denied."""
        rule = service.approval_rule(self.tool, args)
        if rule is None and self.approval != "always":
            return args
        # A rule naming who may approve asks them every time: a standing
        # approval, which any editor can write into the spec, does not count.
        standing_ok = (
            bool(service.user)
            and self.approval != "always"
            and (rule is None or rule.approvers is None)
        )
        if standing_ok and (grant := self._standing_grant(service)) is not None:
            self._audit(
                "approval",
                tool=self.tool,
                decision="approved",
                decided_by=grant.get("decided_by"),
                by_standing=grant.get("time"),
                args=shown_arguments(args),
            )
            return args
        from panel_agents import ApprovalRule, RunState, events as ev

        rule = rule or ApprovalRule(self.tool)
        state = RunState()
        call_id = f"tool-node-{next(_ids)}"
        info = self._info()
        shown_args = shown_arguments(args)
        config = self._call_config()
        user = service.user

        def check(request, who, final, approved):
            if not self.can_run:
                return "Only people who may edit this dashboard can decide."
            if not rule.permits(request, who):
                return "You are not permitted to approve or deny this tool call."
            if approved and final is not None and final != request.args:
                return "Invalid: a Tool node's call is approved with its own arguments."
            return None

        state._decision_check = check
        state.apply(
            ev.ApprovalRequested(
                tool_call_id=call_id,
                tool_name=self.tool,
                args=shown_args,
                schema=dict(info.schema) if info is not None else None,
                description=info.description if info is not None else None,
                labels=_APPROVAL_LABELS,
            )
        )
        request = state.approvals[call_id]
        future: asyncio.Future = asyncio.get_running_loop().create_future()

        def decided(event):
            if not future.done():
                future.set_result(event.new)

        request.param.watch(decided, "status")
        self._approval = (state, key, future)
        self.param.update(waiting=True, message="")
        self._show_approval(state, request, user, rule, standing_ok)
        try:
            status = await future
        except asyncio.CancelledError:
            raise ToolRefused("The inputs changed before the call was approved.") from None
        finally:
            if self._approval is not None and self._approval[2] is future:
                self._approval = None
            self._hide_approval()
        standing = standing_ok and getattr(request, "_flowdash_standing", False)
        entry = self._audit(
            "approval",
            tool=self.tool,
            decision=status,
            decided_by=request.user,
            reason=request.reason,
            standing=standing or None,
            config=config if standing else None,
            args=shown_args,
        )
        if status != "approved":
            self._audit(
                "tool_call",
                tool=self.tool,
                status="denied",
                args=shown_args,
                reason=request.reason,
            )
            who = f" by {request.user}" if request.user else ""
            why = f": {request.reason}" if request.reason else "."
            raise ToolRefused(f"Denied{who}{why}")
        if standing and entry is not None:
            self.standing = {
                "tool": self.tool,
                "by": request.user,
                "at": entry.get("time"),
                "config": config,
            }
        return args

    def _drop_approval(self):
        if self._approval is None:
            return
        _state, _key, future = self._approval
        self._approval = None
        if not future.done():
            future.cancel()

    def _show_approval(self, state, request, user, rule, standing_ok):
        from panel_agents.components import ApprovalCard

        card = ApprovalCard(
            request=request,
            state=state,
            user=user,
            can_approve=lambda req, who: self.can_run and rule.permits(req, who),
            require_reason="deny",
        )
        card._edit_toggle.visible = False
        self._card, self._standing_button = card, None
        self._approval_holder[:] = [card]
        self._approval_holder.visible = True
        if not standing_ok:
            return
        standing = pn.ui.Button(
            label="Approve for me on this dashboard",
            variant="text",
            size="small",
            margin=(0, 4),
            disabled=not card.permitted,
        )

        def approve_standing(_event):
            request._flowdash_standing = True
            card.approve()

        standing.on_click(approve_standing)
        self._standing_button = standing
        self._approval_holder.append(standing)

    def _hide_approval(self):
        self._card = self._standing_button = None
        self._approval_holder[:] = []
        self._approval_holder.visible = False

    def revoke(self):
        """Withdraw the dashboard's standing approval of the tool, so each call asks again."""
        if self.standing:
            self._audit("approval", tool=self.tool, decision="revoked", decided_by=self._who())
        self.standing = None

    def _who(self) -> str | None:
        service = self.service
        return service.user if service is not None else None

    # ----------------------------------------------------------------------
    # The view
    # ----------------------------------------------------------------------

    def _build_view(self):
        self._stale_text = pn.pane.HTML("", margin=0, sizing_mode="stretch_width")
        self._stale_button = pn.ui.Button(
            label="Run again",
            icon="refresh",
            variant="outlined",
            color="warning",
            size="small",
            margin=0,
            on_click=self._on_run,
        )
        self._stale_bar = pn.Row(
            self._stale_text,
            self._stale_button,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-tool-stale"],
            stylesheets=[stylesheet("tool-result")],
        )
        self._approval_holder = pn.Column(margin=0, sizing_mode="stretch_width", visible=False)
        self._progress = pn.ui.LinearProgress(
            variant="indeterminate", visible=False, sizing_mode="stretch_width", margin=0
        )
        self._body = pn.Column(margin=0, sizing_mode="stretch_width")
        self._caption = AssetHTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[AssetSheet("tool-result")]
        )
        self._run_button = pn.ui.Button(
            label="Run",
            icon="play_arrow",
            variant="text",
            size="small",
            margin=0,
            on_click=self._on_run,
        )
        self._revoke_button = pn.ui.Button(
            label="Revoke approval",
            variant="text",
            size="small",
            margin=0,
            on_click=lambda _e: self.revoke(),
        )
        self._note = AssetHTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[AssetSheet("tool-result")]
        )
        self._log = AssetHTML(
            "", margin=0, sizing_mode="stretch_width", stylesheets=[AssetSheet("tool-result")]
        )
        self._view = pn.Column(
            self._stale_bar,
            self._approval_holder,
            self._progress,
            self._body,
            pn.Row(
                self._caption,
                self._run_button,
                self._revoke_button,
                margin=0,
                sizing_mode="stretch_width",
            ),
            self._note,
            self._log,
            self._shown,
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["fd-tool-node"],
            stylesheets=[stylesheet("tool-result")],
        )
        self._shown_value = None
        self._update_view()

    async def _on_run(self, _event=None):
        await self.run(force=True)

    def _body_objects(self) -> list:
        result = self._result
        if result is None or not result.kept:
            if self.running:
                waiting = "Calling the tool…"
            elif self.waiting:
                waiting = "Waiting for approval."
            elif not self.tool:
                waiting = "Pick a tool to call."
            elif self.service is None:
                waiting = "No tools are configured for this app."
            elif result is not None:
                waiting = "The result was too large to keep with the dashboard. Run it again."
            elif not self.can_run:
                waiting = "Not run yet. An editor can run it."
            else:
                waiting = "Not run yet."
            return [markdown_pane(f"*{waiting}*", margin=0, sizing_mode="stretch_width")]
        if self.table is not None:
            frame = self.table
            return [
                pn.pane.DataFrame(
                    frame.head(20), index=False, margin=0, sizing_mode="stretch_width"
                ),
                markdown_pane(
                    f"*{len(frame):,} rows*" if len(frame) > 20 else "",
                    margin=0,
                    sizing_mode="stretch_width",
                ),
            ]
        if self.figure is not None:
            return [pn.panel(self.figure, sizing_mode="stretch_width")]
        # A tool's text may echo anything, so it is shown as text, never as markup.
        return [
            markdown_pane(
                escape_markdown(self.text[:_MAX_STORED_TEXT]),
                margin=0,
                sizing_mode="stretch_width",
            )
        ]

    def _log_html(self) -> str:
        service = self.service
        if service is None or service.history is None:
            return ""
        name = self._node_name()
        if name is None:
            return ""
        place = (service.asset_id(), name)
        if self._log_entries is None or self._log_entries[0] != place:
            try:
                history = service.history(_LOG_SCAN)
            except Exception:
                logger.exception("Could not read the audit log for a Tool node")
                history = []
            self._log_entries = (
                place,
                [
                    e
                    for e in history
                    if e.get("source") == "tool_node"
                    and e.get("node") == name
                    and e.get("asset") == place[0]
                ],
            )
        entries = self._log_entries[1][-_LOG_ENTRIES:]
        if not entries:
            return ""
        items = []
        for entry in reversed(entries):
            when = str(entry.get("time", ""))[11:16]
            if entry.get("kind") == "approval":
                decision = entry.get("decision", "")
                who = entry.get("decided_by") or entry.get("person") or "someone"
                standing = entry.get("standing") or entry.get("by_standing")
                reason = f": {entry['reason']}" if entry.get("reason") else ""
                cls = ' class="fd-denied"' if decision == "denied" else ""
                if standing and decision == "approved":
                    text = f"{when} Approved for {who} on this dashboard{reason}"
                else:
                    text = f"{when} {decision.capitalize()} by {who}{reason}"
            else:
                status = entry.get("status", "")
                cls = ' class="fd-denied"' if status in ("failed", "denied") else ""
                text = f"{when} Call {status}"
            items.append(f"<li{cls}>{html.escape(text)}</li>")
        return f'<ul class="fd-tool-log" aria-label="Run log">{"".join(items)}</ul>'

    @param.depends(
        "text", "table", "figure", "stale", "running", "waiting", "message", "standing", watch=True
    )
    def _update_view(self):
        result = self._result
        can_run = self.can_run and self.service is not None
        stale = self.stale and result is not None
        self._stale_bar.visible = stale
        if stale:
            who = "" if can_run else " · an editor can run it again"
            self._stale_text.object = f"<b>Stale: inputs changed</b>{who}"
            self._stale_button.param.update(visible=can_run, disabled=self.running or self.waiting)
        shown = (result.key if result is not None else None, self.running, self.waiting, self.tool)
        if shown != self._shown_value or result is None:
            self._shown_value = shown
            self._body[:] = self._body_objects()
        self._body.css_classes = ["fd-tool-faded"] if stale else []
        if result is not None:
            kept = " · kept from the last run" if stale else ""
            self._caption.object = (
                '<span class="fd-tool-caption"><span class="fd-tool-mark" aria-hidden="true">'
                f"⚒</span> {html.escape(result.caption(self._title()))}{kept}</span>"
            )
        self._caption.visible = result is not None
        self._run_button.param.update(
            visible=can_run and bool(self.tool) and not stale,
            label="Run" if result is None else "Run again",
            disabled=self.running or self.waiting,
        )
        self._revoke_button.visible = (
            can_run
            and self._standing_for(self.tool)
            and (self.standing or {}).get("by") == self._who()
        )
        self._progress.visible = self.running
        classes = "fd-tool-note fd-tool-error" if self.message else "fd-tool-note"
        self._note.object = (
            f'<span class="{classes}">{html.escape(self.message)}</span>' if self.message else ""
        )
        self._note.visible = bool(self.message)
        self._log.object = self._log_html()
        self._log.visible = bool(self._log.object)

    def __flowdash_preview__(self) -> str:
        """Return the state of the call and its result, for the node's card."""
        if self.waiting:
            return f"{self._title()}: waiting for approval."
        if self.message and (self._result is None or self.stale):
            return f"{self._title()}: {self.message}"
        if self._result is None:
            return f"{self._title()}: not run yet."
        prefix = "Stale: inputs changed. " if self.stale else ""
        if self.table is not None:
            return f"{prefix}{self._title()}: {len(self.table):,} rows."
        return prefix + (self.text[:200] if self.text else f"{self._title()} ran.")

    def __export__(self, ctx):
        """Return the result and its caption for a report export."""
        from panel_flowdash.export import Text
        from panel_flowdash.export.build import table_block

        if self._result is None:
            return Text("*Not run yet.*")
        stale = " (stale: the inputs changed since)" if self.stale else ""
        caption = f"{self._result.caption(self._title())}{stale}"
        if self.table is not None:
            return table_block(self.table, caption=caption)
        return Text(f"{escape_markdown(self.text)}\n\n*{escape_markdown(caption)}*")

    def __panel__(self):
        """Return the result with its caption, an approval card while a call waits, and the run log."""
        return self._view


def _missing_required(schema: Mapping[str, t.Any], args: Mapping[str, t.Any]) -> str | None:
    missing = [
        name
        for name in schema.get("required") or ()
        if args.get(name) is None or (isinstance(args.get(name), str) and not args[name])
    ]
    if not missing:
        return None
    return f"Set {', '.join(f'`{m}`' for m in missing)}: the tool needs it."


TOOL_COMPONENTS = {"Tools/Tool": Tool}

__all__ = [
    "CONTEXT_KEY",
    "TOOL_COMPONENTS",
    "NodeTool",
    "Tool",
    "ToolInfo",
    "ToolRefused",
    "ToolResult",
    "ToolService",
    "app_tool_service",
    "bind_arguments",
    "call_key",
    "function_schema",
    "register_tool",
    "registered_tools",
    "unregister_tool",
]
