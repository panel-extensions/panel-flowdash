"""A full garbage collection that is sure to have run, for tests that check what is freed."""

import gc
import threading

_ATTEMPTS = 100_000


def collect_garbage() -> None:
    """Run a full collection in this thread, so what nothing references is freed.

    ``gc.collect()`` returns without collecting while another thread is
    collecting, e.g. a preview renderer or a server thread an earlier test
    left running. On free-threaded Python that happens often, so a test that
    collects once and then checks a weak reference could fail although
    nothing holds the object. This calls ``gc.collect()`` until a full
    collection started by this thread has finished.
    """
    me = threading.get_ident()
    done = threading.Event()

    def finished(phase, info):
        if phase == "stop" and info["generation"] == 2 and threading.get_ident() == me:
            done.set()

    gc.callbacks.append(finished)
    try:
        for _ in range(_ATTEMPTS):
            gc.collect()
            if done.is_set():
                return
    finally:
        gc.callbacks.remove(finished)
    raise AssertionError(f"Another thread kept collecting through {_ATTEMPTS} gc.collect() calls.")
