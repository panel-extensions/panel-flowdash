import gc
import threading
import types
import weakref

import tests._helpers.collect as collect_module
from tests._helpers.collect import collect_garbage


class Cycle:
    def __init__(self):
        self.self = self


def test_frees_a_cycle_when_another_thread_was_collecting(monkeypatch):
    worker_collecting = threading.Event()
    release = threading.Event()
    worker = None

    collections_during_pause = []
    finished_collections = []

    def pause_worker(phase, info):
        if info["generation"] != 2:
            return
        if phase == "stop":
            finished_collections.append(threading.current_thread())
        elif threading.current_thread() is worker:
            worker_collecting.set()
            release.wait()
        elif not release.is_set():
            collections_during_pause.append(threading.current_thread())

    calls = []

    def collect():
        result = gc.collect()
        calls.append(release.is_set())
        release.set()
        return result

    monkeypatch.setattr(
        collect_module, "gc", types.SimpleNamespace(collect=collect, callbacks=gc.callbacks)
    )

    gc.callbacks.append(pause_worker)
    try:
        worker = threading.Thread(target=gc.collect)
        worker.start()
        worker_collecting.wait()
        ref = weakref.ref(Cycle())
        collect_garbage()
        finished_before_return = len(finished_collections)
    finally:
        release.set()
        gc.callbacks.remove(pause_worker)
        worker.join()

    # The first call ran while the worker was paused mid-collection, so it was skipped.
    assert calls[0] is False
    assert collections_during_pause == []
    # The helper returned only after a full collection, the worker's or its own, had finished.
    assert finished_before_return >= 1
    assert ref() is None
