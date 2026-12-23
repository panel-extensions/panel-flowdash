"""DuckDB used from several threads at once.

FlowDash never uses duckdb's default connection, takes one lock per connection
around reads of a relation, and on free-threaded Python with the GIL off
serializes every call into the duckdb binding (panel_flowdash.duckdb_guard).
The hammer tests run tests/duckdb_hammer.py in its own interpreter, so a
corrupted binding aborting it fails one test. In the 3.14t CI job they run
with the GIL off, where the binding aborts without the guard.
"""

import ast
import os
import pathlib
import subprocess
import sys
import sysconfig
import textwrap
import threading

import pytest

ROOT = pathlib.Path(__file__).parents[1]
HAMMER = pathlib.Path(__file__).with_name("duckdb_hammer.py")
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def _run(code, *, gil=None, timeout=240):
    env = dict(os.environ)
    if gil is not None:
        env["PYTHON_GIL"] = gil
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def _default_connection_calls(path):
    """Yield ``(line, call)`` for each call that runs on duckdb's default connection."""
    tree = ast.parse(path.read_text(), filename=str(path))
    aliases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(a.asname or a.name for a in node.names if a.name == "duckdb")
        elif isinstance(node, ast.ImportFrom) and node.module == "duckdb":
            for alias in node.names:
                # Classes and expression constructors are capitalized; functions in
                # lowercase other than connect run on the default connection.
                if alias.name[:1].islower() and alias.name != "connect":
                    yield node.lineno, f"from duckdb import {alias.name}"
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in aliases
            and node.func.attr[:1].islower()
            and node.func.attr != "connect"
        ):
            yield node.lineno, f"{node.func.value.id}.{node.func.attr}()"


def test_nothing_uses_the_default_connection():
    """duckdb.sql(), duckdb.read_parquet() and the like share one connection between all threads."""
    paths = [*(ROOT / "src" / "panel_flowdash").rglob("*.py"), *(ROOT / "examples").rglob("*.py")]
    found = [
        f"{path.relative_to(ROOT)}:{line} {call}"
        for path in paths
        for line, call in _default_connection_calls(path)
    ]
    assert not found, "Open a connection with duckdb.connect() instead:\n" + "\n".join(found)


def test_the_default_connection_check_finds_calls(tmp_path):
    source = tmp_path / "source.py"
    source.write_text(
        "import duckdb as dd\nfrom duckdb import sql, ColumnExpression, connect\n"
        "con = dd.connect()\nrel = dd.read_parquet('x.parquet')\ncol = ColumnExpression('a')\n"
    )
    assert sorted(_default_connection_calls(source)) == [
        (2, "from duckdb import sql"),
        (4, "dd.read_parquet()"),
    ]


def test_relations_of_one_connection_share_its_lock():
    duckdb = pytest.importorskip("duckdb")
    from contextlib import nullcontext

    from panel_flowdash.duckdb_guard import guard

    con, other = duckdb.connect(), duckdb.connect()
    rel = con.sql("SELECT 1 AS a")
    lock = guard(rel)
    assert guard(rel.project("a")) is lock
    assert guard(con) is lock
    if hasattr(rel, "_con"):
        assert guard(other.sql("SELECT 1")) is not lock
    else:
        # duckdb 1 relations don't say which connection made them.
        assert guard(other) is lock
    assert isinstance(guard(None), nullcontext)
    assert isinstance(guard([1, 2]), nullcontext)
    with lock, lock:
        assert rel.fetchall() == [(1,)]


def test_one_lock_per_connection_across_threads():
    duckdb = pytest.importorskip("duckdb")
    from panel_flowdash.duckdb_guard import guard

    con = duckdb.connect()
    relations = [con.sql(f"SELECT {i}") for i in range(8)]
    barrier = threading.Barrier(8)
    locks = []

    def work(rel):
        barrier.wait()
        locks.append(guard(rel))

    threads = [threading.Thread(target=work, args=(rel,)) for rel in relations]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({id(lock) for lock in locks}) == 1


def _needs_duckdb_2():
    duckdb = pytest.importorskip("duckdb")
    from panel_flowdash.duckdb_guard import supported

    if not supported(duckdb):
        pytest.skip("the process-wide lock wraps duckdb 2's binding")


def test_install_locks_every_call_into_the_binding():
    _needs_duckdb_2()
    out = _run(
        """
        import duckdb, pandas as pd
        from panel_flowdash import duckdb_guard

        duckdb_guard.install()
        assert duckdb_guard.installed() and duckdb_guard.install() == 0
        assert duckdb.connect.__wrapped__
        assert duckdb.DuckDBPyConnection.cursor.__wrapped__
        assert not hasattr(duckdb.DuckDBPyConnection.interrupt, "__wrapped__")
        con = duckdb.connect()
        rel = con.sql("SELECT 41 AS a").project("a + 1 AS a")
        assert rel.fetchall() == [(42,)] and rel.df().a[0] == 42 and rel.columns == ["a"]
        # DuckDB finds a DataFrame in the caller's locals past the wrapper.
        frame = pd.DataFrame({"x": [1, 2, 3]})
        assert con.sql("SELECT sum(x) FROM frame").fetchall() == [(6,)]
        print("ok")
        """
    )
    assert out.strip() == "ok"


@pytest.mark.parametrize("start", ["threading", "native"])
def test_a_call_waits_while_another_thread_holds_the_lock(start):
    """Threads not started through threading (Polars' own, say) wait for the lock too."""
    _needs_duckdb_2()
    out = _run(
        f"""
        import _thread, threading, duckdb
        from panel_flowdash import duckdb_guard

        duckdb_guard.install()
        con = duckdb.connect()
        done = threading.Event()

        def query():
            con.sql("SELECT 1").fetchall()
            done.set()

        with duckdb_guard._process_lock:
            if {start!r} == "threading":
                threading.Thread(target=query).start()
            else:
                _thread.start_new_thread(query, ())
            assert not done.wait(0.2), "the call ran while another thread held the lock"
        assert done.wait(30), "the call never ran after the lock was released"
        print("ok")
        """,
        timeout=60,
    )
    assert out.strip() == "ok"


def test_freeing_a_binding_object_waits_while_another_thread_holds_the_lock():
    """Freeing updates nanobind's map of live objects, which calls into the binding update too."""
    _needs_duckdb_2()
    out = _run(
        """
        import threading, duckdb
        from panel_flowdash import duckdb_guard

        duckdb_guard.install()
        assert duckdb_guard._patched, "no deallocator was wrapped"
        con = duckdb.connect()
        ready, go, done = threading.Event(), threading.Event(), threading.Event()

        def drop():
            # Created here: free-threaded Python frees an object on the thread that made it.
            held = con.sql("SELECT 1 AS a").dtypes[0]
            ready.set()
            go.wait()
            del held
            done.set()

        threading.Thread(target=drop).start()
        assert ready.wait(30)
        with duckdb_guard._process_lock:
            go.set()
            assert not done.wait(0.2), "the object was freed while another thread held the lock"
        assert done.wait(30), "the object was never freed after the lock was released"

        def unwind():
            rel = con.sql("SELECT 2 AS b")
            types = rel.dtypes
            raise ValueError("in flight")

        try:
            unwind()
        except ValueError as exc:
            assert str(exc) == "in flight"
        else:
            raise AssertionError("the exception was lost while its frame freed binding objects")
        print("ok")
        """,
        timeout=60,
    )
    assert out.strip() == "ok"


def test_deallocators_are_left_alone_unless_the_layout_matches():
    from panel_flowdash import duckdb_guard

    class Plain:
        pass

    assert duckdb_guard._dealloc_slot(Plain) is None
    assert duckdb_guard._dealloc_slot(int) is None
    assert duckdb_guard._lock_deallocation([Plain]) == 0
    assert duckdb_guard._lock_deallocation([]) == 0


def test_scans_and_udfs_on_duckdb_threads_do_not_deadlock():
    """DuckDB's worker threads read Python data and run UDFs while the caller holds the lock."""
    _needs_duckdb_2()
    out = _run(
        """
        import threading, duckdb, pandas as pd, pyarrow as pa
        from panel_flowdash import duckdb_guard

        duckdb_guard.install()
        frame = pd.DataFrame({"x": range(200_000)})
        table = pa.table({"x": range(200_000)})

        def work():
            con = duckdb.connect(config={"threads": 4})
            con.create_function("plus1", lambda v: v + 1, ["BIGINT"], "BIGINT")
            con.register("p", frame)
            con.register("a", table)
            for name in ("p", "a", "frame"):
                assert con.sql(f"SELECT sum(x) FROM {name}").fetchall() == [(19999900000,)]
            assert con.sql("SELECT sum(plus1(x)) FROM range(10000) t(x)").fetchall() == [(50005000,)]

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert not any(thread.is_alive() for thread in threads), "deadlocked"
        print("ok")
        """,
        timeout=120,
    )
    assert out.strip() == "ok"


_CALLBACKS = {
    "polars": """
        import polars
        a, b = duckdb.connect(), duckdb.connect()
        lazy = a.sql("SELECT range AS x FROM range(100000)").pl(lazy=True)
        b.register("lazy", lazy)
        assert b.sql("SELECT count(*) FROM lazy WHERE x > 5").fetchall() == [(99994,)]
    """,
    # DuckDB runs a UDF on one of its workers or on the calling thread, as it
    # pleases, so the UDF also hands the nested call to a thread threading didn't
    # start, as a library's own thread pool would, and waits for it.
    "udf": """
        import _thread
        a, b = duckdb.connect(config={"threads": 4}), duckdb.connect()
        threads = set()

        def select(x, out, done):
            threads.add(type(threading.current_thread()).__name__)
            out.append(b.sql(f"SELECT {x}").fetchall()[0][0])
            done.set()

        def lookup(x):
            if x % 50000:
                return x
            direct, native, done = [], [], threading.Event()
            select(x, direct, threading.Event())
            _thread.start_new_thread(select, (x, native, done))
            assert done.wait(30), "the callback's own thread never got into DuckDB"
            return direct[0] if direct == native else -1

        a.create_function("lookup", lookup, ["BIGINT"], "BIGINT")
        assert a.sql("SELECT sum(lookup(x)) FROM range(300000) t(x)").fetchall() == [(44999850000,)]
        assert "_DummyThread" in threads, threads
    """,
}


@pytest.mark.parametrize("case", list(_CALLBACKS))
def test_callbacks_on_duckdb_threads_can_call_duckdb(case):
    """Python DuckDB runs on its own threads during a call may call DuckDB again."""
    _needs_duckdb_2()
    if case == "polars":
        pytest.importorskip("polars")
    setup = """
        import faulthandler, threading, duckdb
        from panel_flowdash import duckdb_guard

        faulthandler.dump_traceback_later(60, exit=True)
        duckdb_guard.install()
    """
    code = textwrap.dedent(setup) + textwrap.dedent(_CALLBACKS[case]) + 'print("ok")\n'
    out = _run(code, timeout=120)
    assert out.strip() == "ok"


def test_a_query_holding_the_lock_can_be_interrupted():
    _needs_duckdb_2()
    out = _run(
        """
        import threading, duckdb
        from panel_flowdash import duckdb_guard

        duckdb_guard.install()
        con = duckdb.connect()
        errors = []

        def run():
            try:
                con.sql("SELECT count(*) FROM range(1000000000000) a, range(10) b").fetchall()
            except duckdb.InterruptException as exc:
                errors.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        while thread.is_alive():
            con.interrupt()
            thread.join(0.05)
        assert errors, "the query finished instead"
        print("ok")
        """,
        timeout=60,
    )
    assert out.strip() == "ok"


@pytest.mark.skipif(not FREE_THREADED, reason="needs free-threaded Python")
@pytest.mark.parametrize(("gil", "installed"), [("0", True), ("1", False)])
def test_flowdash_installs_the_lock_when_the_gil_is_off(gil, installed):
    _needs_duckdb_2()
    out = _run(
        """
        import panel_flowdash, duckdb
        from panel_flowdash import duckdb_guard
        print(duckdb_guard.installed())
        """,
        gil=gil,
    )
    assert out.strip() == str(installed)


@pytest.mark.parametrize(
    "scenario", ["first_use", "own_connections", "shared_relation", "cursors"]
)
def test_threads_use_duckdb_at_once(scenario):
    pytest.importorskip("duckdb")
    result = subprocess.run(
        [sys.executable, str(HAMMER), scenario, "--rounds", "50", "--deadline", "200"],
        capture_output=True,
        text=True,
        timeout=240,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr[-4000:]
    assert "errors=0" in result.stdout
