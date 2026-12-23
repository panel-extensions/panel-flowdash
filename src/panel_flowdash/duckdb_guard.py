"""Locks that keep DuckDB's Python binding safe to call from several threads.

A DuckDB connection runs one call at a time: a second call on it, or on any of
its relations, from another thread while one runs fails with "connection is
busy". :func:`guard` therefore gives one lock per connection, which FlowDash
holds around reads of a relation, so sessions sharing one (a point map over
declared data, a project-wide source) take turns on it.

With the GIL off (free-threaded Python run with ``PYTHON_GIL=0``) that is not
enough. The released duckdb binding is built on nanobind without nanobind's
free-threaded mode, so the state it keeps for the whole process (nanobind's
map of live objects and its type cache, and the binding's cache of the
pandas, NumPy, PyArrow and Polars objects it converts with) has no lock of
its own and relies on the GIL. Two threads calling the binding at once, even
on different connections, can corrupt it and abort the interpreter.

So on such a run :func:`enable` wraps every function and method of the
binding (the ``_duckdb`` extension module, which duckdb's Python layer calls
into) in one re-entrant process-wide lock as soon as duckdb is imported,
whoever imports it, and from whichever thread it is called. Calls into the
binding then run one at a time while the rest of the program runs in
parallel. Unlike the GIL, which duckdb releases while a query executes, the
lock is held for the whole call, so a running query blocks every other call
into DuckDB in the process, on any connection, until it finishes; the query
itself still runs on DuckDB's own worker threads. The lock is only ever taken
around a single call into the binding, never around other code, so it cannot
be taken out of order with another lock. ``interrupt`` stays unlocked so a
running query can still be cancelled.

Freeing an object of the binding updates nanobind's map of live objects too,
and happens wherever its last reference goes, outside any call. So the lock
also wraps the deallocator of the binding's types, through a ctypes callback
in their ``tp_dealloc`` slot. That is only done when the type objects have the
layout it expects; otherwise objects are freed unlocked, as before.

DuckDB, and Polars when DuckDB reads a lazy frame, run Python on threads of
their own while a call is in progress: scans of pandas, Arrow or Polars data,
UDFs, and a Polars frame that DuckDB itself produces. That Python can call
back into the binding while the thread that started the call still holds the
lock. So a thread ``threading`` did not start that calls in while some thread
is inside a binding call takes a second lock instead, which lets such
callbacks run alongside the call they serve. The same applies to any such
thread that calls in at that moment, which is the one overlap the lock allows.
"""

from __future__ import annotations

import atexit
import builtins
import ctypes
import importlib.abc
import os
import sys
import threading
import types
import warnings
import weakref
from contextlib import nullcontext

#: Binding functions left unlocked: cancelling a query must not wait for it.
UNLOCKED = frozenset({"interrupt"})

_process_lock = threading.RLock()
_callback_lock = threading.RLock()
# How many wrapped calls the holder of _process_lock is inside; only it writes.
_calls = [0]
_connection_locks: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_registry_lock = threading.Lock()
_install_lock = threading.Lock()
_installed = False


def gil_disabled() -> bool:
    """Whether this interpreter runs without the GIL right now."""
    is_enabled = getattr(sys, "_is_gil_enabled", None)
    return is_enabled is not None and not is_enabled()


def installed() -> bool:
    """Whether calls into the duckdb binding are serialized process-wide."""
    return _installed


def is_duckdb(obj) -> bool:
    """Whether *obj* is a DuckDB connection or relation."""
    duckdb = sys.modules.get("duckdb")
    return duckdb is not None and isinstance(
        obj, (duckdb.DuckDBPyRelation, duckdb.DuckDBPyConnection)
    )


def _connection_key(obj):
    # A relation and all its projections share the connection that made them.
    # duckdb 1 doesn't expose it, so there every connection shares one lock.
    if type(obj).__name__ == "DuckDBPyConnection":
        relation = getattr(sys.modules.get("duckdb"), "DuckDBPyRelation", None)
        return id(obj) if hasattr(relation, "_con") else id(None)
    return id(getattr(obj, "_con", None))


def connection_lock(obj):
    """Return the re-entrant lock of the connection DuckDB relation or connection *obj* uses."""
    key = _connection_key(obj)
    with _registry_lock:
        return _connection_locks.setdefault(key, threading.RLock())


def guard(obj=None):
    """Return the lock to hold around a sequence of calls on DuckDB object *obj*.

    *obj* is a DuckDB relation or connection. Its lock keeps other threads
    off the connection, which runs one call at a time, until the sequence
    (building a relation, running it, converting the result) is done.
    Anything else gets a no-op context. The lock is re-entrant.
    """
    if obj is None or not is_duckdb(obj):
        return nullcontext()
    return connection_lock(obj)


def _is_native(obj) -> bool:
    return type(obj).__name__ in ("nb_func", "nb_method")


def _make_locked(func, process_lock, callback_lock, calls, current_thread, foreign):
    def locked(*args, **kwargs):
        # A thread threading didn't start (DuckDB's or Polars' workers) calling in
        # while another thread is inside a call runs Python for that call, whose
        # caller holds the process lock until it returns.
        if calls[0] and isinstance(current_thread(), foreign) and not process_lock._is_owned():
            with callback_lock:
                return func(*args, **kwargs)
        with process_lock:
            calls[0] += 1
            try:
                return func(*args, **kwargs)
            finally:
                calls[0] -= 1

    return locked


# DuckDB looks up the names a query reads (a DataFrame in a local variable) in
# the frames of whoever called it, skipping its own package's frames by module
# name. The wrapper's frames must read as the package's too.
_make_locked = types.FunctionType(
    _make_locked.__code__,
    {"__name__": "duckdb._flowdash_guard", "__builtins__": builtins},
    "_make_locked",
)


def _locked(func):
    locked = _make_locked(
        func,
        _process_lock,
        _callback_lock,
        _calls,
        threading.current_thread,
        threading._DummyThread,
    )
    for attr in ("__name__", "__qualname__", "__doc__"):
        value = getattr(func, attr, None)
        if isinstance(value, str):
            setattr(locked, attr, value)
    locked.__wrapped__ = func
    return locked


def _wrap_class(cls) -> int:
    count = 0
    for name, member in list(vars(cls).items()):
        if name in UNLOCKED or name.startswith("__nb"):
            continue
        if _is_native(member):
            wrapped = _locked(member)
            setattr(cls, name, staticmethod(wrapped) if name == "__new__" else wrapped)
        elif isinstance(member, property) and _is_native(member.fget):
            setter = _locked(member.fset) if _is_native(member.fset) else member.fset
            setattr(cls, name, property(_locked(member.fget), setter, member.fdel, member.__doc__))
        elif name == "__init__" and type(member).__name__ == "wrapper_descriptor":
            setattr(cls, name, _locked(member))
        else:
            continue
        count += 1
    return count


_POINTER = ctypes.sizeof(ctypes.c_void_p)
# PyTypeObject starts with a PyVarObject (a PyObject and ob_size), then tp_name,
# tp_basicsize, tp_itemsize and tp_dealloc.
_TP_NAME = object.__basicsize__ + _POINTER
_TP_DEALLOC = object.__basicsize__ + 4 * _POINTER
_DEALLOC = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
# Calls the original without releasing the GIL or detaching the thread state.
_NATIVE_DEALLOC = ctypes.PYFUNCTYPE(None, ctypes.c_void_p)
# Original deallocator address -> (original, its locked wrapper, the wrapper's
# address). The callbacks must outlive every object of the types they free.
_deallocators: dict[int, tuple] = {}
# (slot, original address) of every slot pointed at a wrapper, to undo at exit.
_patched: list = []


def _dealloc_slot(cls):
    """Return the ``tp_dealloc`` slot of nanobind type *cls*, or None if its layout is unexpected."""
    if type(cls).__name__ != "nb_type" or not cls.__flags__ & (1 << 9):  # Py_TPFLAGS_HEAPTYPE
        return None
    name = ctypes.c_char_p.from_address(id(cls) + _TP_NAME).value
    if name is None or name.decode(errors="replace").rpartition(".")[2] != cls.__name__:
        return None
    slot = ctypes.c_void_p.from_address(id(cls) + _TP_DEALLOC)
    return slot if slot.value else None


def _lock_deallocation(classes) -> int:
    """Point the ``tp_dealloc`` of *classes* at wrappers that hold the lock while they free.

    Changes nothing unless every class has the expected layout. Returns the
    number of slots changed.
    """
    slots = [(cls, _dealloc_slot(cls)) for cls in classes]
    if not slots or any(slot is None for _, slot in slots):
        return 0
    wrappers = {entry[2] for entry in _deallocators.values()}
    count = 0
    for _, slot in slots:
        address = slot.value
        if address in wrappers:
            continue
        if address not in _deallocators:
            original = _NATIVE_DEALLOC(address)
            wrapper = _DEALLOC(_locked(original))
            _deallocators[address] = (
                original,
                wrapper,
                ctypes.cast(wrapper, ctypes.c_void_p).value,
            )
        slot.value = _deallocators[address][2]
        _patched.append((slot, address))
        count += 1
    return count


@atexit.register
def _restore_deallocation():
    # Objects still alive when the interpreter tears down are freed after the
    # threading machinery the wrappers use has gone.
    while _patched:
        slot, address = _patched.pop()
        slot.value = address


def supported(duckdb) -> bool:
    """Whether :func:`install` can wrap this duckdb's binding.

    duckdb 2 binds with nanobind, and the replacement scans that read a
    DataFrame from the caller's variables skip frames of the duckdb package,
    which the wrappers' frames pose as. duckdb 1 binds with pybind11 and
    reads only the innermost frame, which would be the wrapper's.
    """
    major = getattr(duckdb, "__version__", "0").partition(".")[0]
    return major.isdigit() and int(major) >= 2 and "_duckdb" in sys.modules


def install() -> int:
    """Serialize every call into the duckdb binding with one process-wide lock.

    Wraps the functions and the methods, properties, constructors and
    deallocators of the classes of the ``_duckdb`` extension module, and
    points every reference to a wrapped module function, in any loaded module,
    at its wrapper. Returns the number of wrapped callables; calling it again, or with a
    duckdb it does not support, does nothing.
    """
    global _installed
    import duckdb

    with _install_lock:
        if _installed:
            return 0
        if not supported(duckdb):
            warnings.warn(
                f"duckdb {duckdb.__version__} is not safe to use with the GIL off, and FlowDash "
                "cannot guard it; install duckdb 2 or run with the GIL on.",
                RuntimeWarning,
                skip_file_prefixes=(os.path.dirname(__file__),),
            )
            return 0
        native = [
            module
            for name, module in list(sys.modules.items())
            if module is not None and (name == "_duckdb" or name.startswith("_duckdb."))
        ]
        functions = {}
        classes = []
        count = 0
        for module in native:
            for name, value in list(vars(module).items()):
                if isinstance(value, type):
                    if value.__module__.partition(".")[0] == "_duckdb" and not issubclass(
                        value, BaseException
                    ):
                        count += _wrap_class(value)
                        classes.append(value)
                elif _is_native(value) and name not in UNLOCKED:
                    functions[id(value)] = (value, _locked(value))
        count += _lock_deallocation([cls for cls in classes if type(cls).__name__ == "nb_type"])
        for module in list(sys.modules.values()):
            namespace = getattr(module, "__dict__", None)
            if namespace is None:
                continue
            for name, value in list(namespace.items()):
                entry = functions.get(id(value))
                if entry is not None and entry[0] is value:
                    namespace[name] = entry[1]
        _installed = True
        return count + len(functions)


class _InstallAfterImport(importlib.abc.MetaPathFinder):
    """Install the lock once duckdb finishes importing, before anyone can call it."""

    def find_spec(self, fullname, path, target=None):
        if fullname != "duckdb":
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None:
                break
        else:
            return None
        loader = spec.loader
        exec_module = getattr(loader, "exec_module", None)
        if exec_module is None:
            return spec

        def exec_and_install(module):
            exec_module(module)
            sys.meta_path[:] = [f for f in sys.meta_path if f is not self]
            # Without PYTHON_GIL=0 importing the binding turned the GIL on, which protects it.
            if gil_disabled():
                install()

        loader.exec_module = exec_and_install
        return spec


_finder = _InstallAfterImport()


def enable() -> None:
    """Serialize calls into the duckdb binding when this run has the GIL off.

    Does nothing with the GIL on. Installs the lock now if duckdb is already
    imported, otherwise as soon as it is.
    """
    if _installed or not gil_disabled():
        return
    if "duckdb" in sys.modules:
        install()
    elif _finder not in sys.meta_path:
        sys.meta_path.insert(0, _finder)
