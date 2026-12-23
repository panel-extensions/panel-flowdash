"""Shared state that sessions on several threads reach at once.

Each test lines threads up on a barrier and runs the same operation many times,
so a race shows up as an exception or a duplicate rather than depending on
timing. They pass with the GIL too, and catch the races on free-threaded
Python, where the 3.14t CI job runs them with the GIL off.
"""

import contextvars
import importlib
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

THREADS = 8
ROUNDS = 200


def hammer(work, *, threads=THREADS, rounds=ROUNDS, before=None, after=None):
    """Run ``work(thread_index)`` on *threads* threads at once, *rounds* times.

    *before* runs alone ahead of each round and *after* alone after it, with
    the round's results. Exceptions in a thread are raised here.
    """
    barrier = threading.Barrier(threads)

    def run(index):
        barrier.wait()
        return work(index)

    with ThreadPoolExecutor(threads) as pool:
        for _ in range(rounds):
            if before is not None:
                before()
            results = [f.result() for f in [pool.submit(run, i) for i in range(threads)]]
            if after is not None:
                after(results)


def test_row_cache_evicts_while_sessions_read(monkeypatch):
    from panel_flowdash import decisions

    monkeypatch.setattr(decisions, "_ROW_CACHE_SIZE", 4)
    monkeypatch.setattr(decisions, "_ROW_CACHE", decisions.OrderedDict())
    answer = object()

    def work(index):
        for i in range(50):
            key = f"k{(index + i) % 12}"
            decisions.remember_answer(key, answer, scope="s")
            decisions.cached_answer(key, scope="s")

    hammer(work, rounds=50)
    assert len(decisions._ROW_CACHE) <= 4


def test_clearing_mcp_checks_while_others_are_stored(monkeypatch):
    from panel_flowdash import mcp

    monkeypatch.setattr(mcp, "MCP_CHECKS", {})
    check = object()

    def work(index):
        for i in range(100):
            if index % 2:
                mcp.set_mcp_check("srv", check, project_key="p", user=f"u{index}-{i}")
            else:
                mcp.clear_mcp_check("srv", project_key="p")

    hammer(work, rounds=50)


SHARED_POOLS = pytest.mark.parametrize(
    ("module", "pool", "factory"),
    [
        ("panel_flowdash.auth", "_GRAPH_EXECUTOR", "_entra_graph_executor"),
        ("panel_flowdash.config_check", "_POOL", "_executor"),
        ("panel_flowdash.ui.home", "_suggest_pool", "_suggest_executor"),
        ("panel_flowdash.ui.node_preview", "_POOL", "_executor"),
    ],
)


@SHARED_POOLS
def test_one_executor_for_concurrent_first_callers(monkeypatch, module, pool, factory):
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, pool, None)
    created = []

    def reset():
        executor = getattr(mod, pool)
        if executor is not None:
            created.append(executor)
        setattr(mod, pool, None)

    def check(results):
        assert len({id(r) for r in results}) == 1

    try:
        hammer(lambda _: getattr(mod, factory)(), before=reset, after=check)
    finally:
        reset()
        for executor in created:
            executor.shutdown(wait=False)


def test_one_exploration_editor_class_per_base():
    from panel_flowdash.agent import exploration

    bases = []

    def before():
        bases.append(type("Base", (), {}))

    def check(results):
        assert len(set(results)) == 1
        assert exploration._EDITOR_CLASSES.pop(bases[-1]) is results[0]

    hammer(lambda _: exploration._editor_class(bases[-1]), before=before, after=check)


def test_component_directory_added_to_sys_path_once(monkeypatch, tmp_path):
    from panel_flowdash import component_library

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(component_library, "build_registry", lambda path: {})
    directory = str(tmp_path.resolve())

    def before():
        while directory in sys.path:
            sys.path.remove(directory)

    def check(_):
        assert sys.path.count(directory) == 1

    hammer(lambda _: component_library._scan_directory(tmp_path), before=before, after=check)


def test_text_model_loaded_once(monkeypatch):
    from panel_flowdash import projection

    loads = []

    class StaticModel:
        @classmethod
        def from_pretrained(cls, name):
            loads.append(name)
            return cls()

    monkeypatch.setitem(sys.modules, "model2vec", types.SimpleNamespace(StaticModel=StaticModel))

    # The cached loader behind _text_model, or _text_model itself where it is the cache.
    cached = getattr(projection, "_load_text_model", projection._text_model)

    def before():
        cached.cache_clear()
        loads.clear()

    def check(results):
        assert len(loads) == 1
        assert len({id(r) for r in results}) == 1

    try:
        hammer(lambda _: projection._text_model(), before=before, after=check)
    finally:
        cached.cache_clear()


SESSION = contextvars.ContextVar("session", default=None)


@SHARED_POOLS
def test_shared_pool_threads_start_without_the_submitters_context(
    monkeypatch, module, pool, factory
):
    mod = importlib.import_module(module)
    monkeypatch.setattr(mod, pool, None)
    executor = getattr(mod, factory)()
    try:
        # Each session's task may be the one that starts a thread of the pool.
        for session in range(8):
            token = SESSION.set(session)
            try:
                assert executor.submit(SESSION.get).result() is None
            finally:
                SESSION.reset(token)
    finally:
        executor.shutdown(wait=False)
