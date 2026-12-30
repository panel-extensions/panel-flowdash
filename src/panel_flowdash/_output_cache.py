"""Process-local reuse for explicitly public, deterministic node computations."""

import hashlib
import pickle
import threading
import weakref
from dataclasses import dataclass
from functools import wraps

import pandas as pd

from panel_flowdash.util import ResultCache

# At most 256 MiB of snapshots. Keys retain neither the inputs nor the component.
_MAX_BYTES = 16 * 1024 * 1024
_cache = ResultCache(16)
_lock = threading.Lock()


@dataclass(frozen=True, eq=False)
class _Snapshot:
    payload: bytes


def _setting(value):
    return (
        value is None
        or type(value) in (str, int, float, bool)
        or (type(value) is tuple and all(_setting(item) for item in value))
    )


def is_cached_frame(frame):
    return type(frame) is pd.DataFrame and "_flowdash_snapshot" in vars(frame)


def _frame_snapshot(frame):
    """Return the immutable source only while the session's copy still matches it."""
    if not is_cached_frame(frame):
        return None
    ref = vars(frame).get("_flowdash_snapshot")
    if not isinstance(ref, weakref.ReferenceType) or not isinstance(parent := ref(), _Snapshot):
        return None
    try:
        unchanged = pickle.dumps(frame, protocol=5) == parent.payload
    except (pickle.PickleError, TypeError, AttributeError, RecursionError):
        # Session edits can include unpicklable values, e.g. a callback in attrs.
        unchanged = False
    return parent if unchanged else None


def _reuse(component, source, settings, compute):
    key = (component, source, settings)
    with _lock:
        snapshot = _cache.get(key)
    if snapshot is None:
        result = compute()
        payload = pickle.dumps(result, protocol=5)
        if type(result) is pd.DataFrame and len(payload) <= _MAX_BYTES:
            # Compare like with like: pandas may change block layout on the first round trip.
            payload = pickle.dumps(pickle.loads(payload), protocol=5)
        if len(payload) > _MAX_BYTES:
            return result
        snapshot = _Snapshot(payload)
        with _lock:
            _cache.put(key, snapshot)
    result = pickle.loads(snapshot.payload)
    if type(result) is pd.DataFrame:
        # Not a column or DataFrame.attrs: the marker must not propagate to derived frames.
        vars(result)["_flowdash_snapshot"] = weakref.ref(snapshot)
    return result


def cached_output(compute):
    """Opt a pure function of public file bytes or another cached frame into reuse.

    Pass every setting positionally. Never decorate a component method, a permission
    check or a computation that reads session, time, random or other external state.
    Only unpickle snapshots made here from the trusted producer's result.
    """
    component = object()

    @wraps(compute)
    def run(*args, **kwargs):
        if not args or kwargs or not _setting(args[1:]):
            return compute(*args, **kwargs)
        data, *settings = args
        config = pickle.dumps(settings, protocol=5)
        if len(config) > 1024:
            return compute(*args)
        if type(data) is bytes:
            return _reuse(component, hashlib.sha256(data).digest(), config, lambda: compute(*args))
        parent = _frame_snapshot(data)
        if parent is None:
            return compute(*args)
        # Never publish data another callback could have edited after the comparison.
        return _reuse(
            component,
            weakref.ref(parent),
            config,
            lambda: compute(pickle.loads(parent.payload), *settings),
        )

    return run
