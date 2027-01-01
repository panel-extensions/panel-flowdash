"""Process-local reuse for explicitly public, deterministic node computations."""

import hashlib
import pickle
import sys
import threading
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from functools import wraps

_MAX_BYTES = 16 * 1024 * 1024
_MAX_CACHE_BYTES = 256 * 1024 * 1024
_MAX_ENTRIES = 256
_PICKLE_ERRORS = (pickle.PickleError, TypeError, AttributeError, RecursionError, ValueError)
_cache = OrderedDict()
_lock = threading.Lock()


@dataclass(frozen=True, eq=False)
class _Snapshot:
    key: tuple
    payload: bytes


def _setting(value):
    return (
        value is None
        or type(value) in (str, int, float, bool)
        or (type(value) is tuple and all(_setting(item) for item in value))
    )


def _is_pandas_frame(frame):
    return type(frame) is getattr(sys.modules.get("pandas"), "DataFrame", None)


def is_cached_frame(frame):
    return _is_pandas_frame(frame) and "_flowdash_snapshot" in vars(frame)


def _frame_snapshot(frame):
    """Compare pandas' serialized state (including attrs), not arbitrary Python attributes."""
    if not is_cached_frame(frame):
        return None
    ref = vars(frame).get("_flowdash_snapshot")
    if not isinstance(ref, weakref.ReferenceType) or not isinstance(parent := ref(), _Snapshot):
        return None
    try:
        unchanged = pickle.dumps(frame, protocol=5) == parent.payload
    except _PICKLE_ERRORS:
        # Session edits can include unpicklable values, e.g. a callback in attrs.
        unchanged = False
    return parent if unchanged else None


def _touch(snapshot):
    # Keep every ancestor newer than its children so eviction always removes a leaf.
    while isinstance(snapshot, _Snapshot):
        _cache.move_to_end(snapshot.key)
        _, snapshot, _ = snapshot.key


def _remember(key, payload):
    _, source, _ = key
    with _lock:
        # The parent could have been evicted while we computed the child.
        if isinstance(source, _Snapshot) and _cache.get(source.key) is not source:
            return None
        snapshot = _cache.setdefault(key, _Snapshot(key, payload))
        _touch(snapshot)
        size = sum(len(item.payload) for item in _cache.values())
        while size > _MAX_CACHE_BYTES or len(_cache) > _MAX_ENTRIES:
            _, oldest = _cache.popitem(last=False)
            size -= len(oldest.payload)
        return snapshot


def _reuse(component, source, settings, compute):
    key = (component, source, settings)
    with _lock:
        snapshot = _cache.get(key)
        if snapshot is not None:
            _touch(snapshot)
    if snapshot is not None:
        result = pickle.loads(snapshot.payload)
    else:
        original = compute()
        try:
            payload = pickle.dumps(original, protocol=5)
            if len(payload) > _MAX_BYTES:
                return original
            result = pickle.loads(payload)
            if _is_pandas_frame(result):
                # Pandas may change block layout on the first round trip.
                payload = pickle.dumps(result, protocol=5)
        except _PICKLE_ERRORS:
            return original
        if len(payload) > _MAX_BYTES or (snapshot := _remember(key, payload)) is None:
            return original
    if _is_pandas_frame(result):
        # Not a column or DataFrame.attrs: the marker must not propagate to derived frames.
        vars(result)["_flowdash_snapshot"] = weakref.ref(snapshot)
    return result


def cached_output(compute):
    """Reuse a pure function's output across sessions in the same process.

    Decorate a trusted function of public file bytes or an unchanged pandas
    DataFrame returned by another decorated function. Pass every setting
    positionally as a str, int, float, bool, None or tuple of these. Other
    inputs, keyword arguments and unpicklable results bypass the cache.

    Each call gets its own copy of the pickled result. Use DataFrame.attrs
    for metadata, since pandas does not serialize custom Python attributes.
    Only decorate computations whose inputs completely determine the result
    for every user. Keep permission checks, session state, time and random
    values outside the decorated function.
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
            parent,
            config,
            lambda: compute(pickle.loads(parent.payload), *settings),
        )

    return run
