"""A full garbage collection that is sure to have run, for tests that check what is freed."""

import gc
import threading
import time


def collect_garbage() -> None:
    """Return once a full collection has run from start to finish, so what nothing references is freed.

    ``gc.collect()`` returns without collecting while another thread is
    collecting, e.g. a preview renderer or a server thread an earlier test
    left running. On free-threaded Python that happens often, so a test that
    collects once and then checks a weak reference could fail although
    nothing holds the object. A full collection whose start this function
    observed began after the caller dropped its references, whichever thread
    ran it, so its end is the completion condition. A collection that was
    already running when this started doesn't count. A hang is left to
    pytest's timeout.
    """
    started = threading.Event()
    done = threading.Event()

    def observe(phase, info):
        if info["generation"] != 2:
            return
        if phase == "start":
            started.set()
        elif started.is_set():
            done.set()

    gc.callbacks.append(observe)
    try:
        while True:
            gc.collect()
            if done.is_set():
                return
            if started.is_set():
                done.wait()
                return
            time.sleep(0)  # yield to the thread that is collecting
    finally:
        gc.callbacks.remove(observe)
