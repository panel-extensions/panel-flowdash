import gc
import types
import weakref

import tests._helpers.collect as collect_module
from tests._helpers.collect import collect_garbage


class Cycle:
    def __init__(self):
        self.self = self


def test_collects_again_after_skipped_calls(monkeypatch):
    calls = []

    def collect():
        """Collect nothing the first two times, as when another thread is collecting."""
        calls.append(None)
        return gc.collect() if len(calls) > 2 else 0

    monkeypatch.setattr(
        collect_module, "gc", types.SimpleNamespace(collect=collect, callbacks=gc.callbacks)
    )
    callbacks = list(gc.callbacks)
    ref = weakref.ref(Cycle())
    gc.disable()
    try:
        collect_garbage()
    finally:
        gc.enable()
    assert len(calls) == 3
    assert ref() is None
    assert gc.callbacks == callbacks
