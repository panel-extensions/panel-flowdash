import gc
import threading
import weakref

from tests._helpers.collect import collect_garbage


class Cycle:
    def __init__(self):
        self.self = self


def test_frees_a_cycle_while_another_thread_collects():
    stop = threading.Event()

    def collect_in_a_loop():
        while not stop.is_set():
            garbage = [Cycle() for _ in range(1000)]
            del garbage
            gc.collect()

    thread = threading.Thread(target=collect_in_a_loop)
    thread.start()
    try:
        alive = []
        for _ in range(50):
            ref = weakref.ref(Cycle())
            collect_garbage()
            alive.append(ref() is not None)
    finally:
        stop.set()
        thread.join()
    assert not any(alive)
