"""Use DuckDB from several threads at once, the way FlowDash sessions do.

Run as a script by tests/test_duckdb_guard.py, in its own interpreter, so that
a corrupted binding aborting the process fails one test rather than the run.
With the GIL off (free-threaded Python, ``PYTHON_GIL=0``) importing
panel_flowdash serializes calls into duckdb (see panel_flowdash.duckdb_guard).
Run against a FlowDash without that module, it shows what the binding does
unguarded.

The guard does not lock the freeing of binding objects (see its docstring),
so with it installed a rare abort can be that known gap rather than a call
the guard missed, and test_duckdb_guard.py treats an abort as an expected
failure.

Usage: python duckdb_hammer.py SCENARIO [--rounds N] [--deadline SECONDS]
"""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
import faulthandler
import importlib
import sys
import threading
import uuid
from contextlib import nullcontext

THREADS = 8

SQL = """SELECT range::INT AS i, range * 1.5 AS f, 'v' || (range % 7) AS s,
DATE '2024-01-02' + range::INT AS d, TIMESTAMP '2024-01-02 03:04:05' AS ts,
TIMESTAMPTZ '2024-01-02 03:04:05+00' AS tz, TIME '01:02:03' AS t, 1.25::DECIMAL(5,2) AS dec,
[range, 2] AS l, {'x': range} AS st, 'b'::BLOB AS b, (range % 2)::BOOLEAN AS flag
FROM range(50)"""


def hammer(work, rounds):
    """Run ``work(thread, round)`` on THREADS threads lined up on a barrier."""
    barrier = threading.Barrier(THREADS)
    errors = []

    def run(index):
        barrier.wait()
        try:
            for r in range(rounds):
                work(index, r)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}".splitlines()[0])

    threads = [threading.Thread(target=run, args=(i,)) for i in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def first_use(rounds):
    """Each thread opens a connection and converts its first results at once."""
    import duckdb
    import pandas as pd
    import pyarrow as pa

    try:
        import polars as pl
    except ImportError:
        pl = None

    def work(index, r):
        con = duckdb.connect()
        rel = con.sql(SQL)
        rel.fetchall()
        rel.df()
        rel.arrow()
        rel.fetchnumpy()
        if pl is not None:
            rel.pl()
        params = [dt.datetime(2024, 1, 2), decimal.Decimal("1.5"), uuid.uuid4(), dt.timedelta(1)]
        con.execute("SELECT ?, ?, ?, ?", params).fetchall()
        con.register("frame", pd.DataFrame({"a": [index, r], "b": ["x", None]}))
        con.register("tbl", pa.table({"a": [index, r]}))
        assert con.sql("SELECT sum(a) FROM frame").fetchall() == [(index + r,)]
        assert con.sql("SELECT sum(a) FROM tbl").fetchall() == [(index + r,)]
        con.close()

    return work


def own_connections(rounds):
    """Each thread queries its own connection through FlowDash's Queryable."""
    import duckdb
    import narwhals as nw

    from panel_flowdash.queryable import NarwhalsQueryable, Predicate, queryable_aggregate

    connections = [duckdb.connect() for _ in range(THREADS)]

    def work(index, r):
        con = connections[index]
        if r % 25 == 24:
            # Close while the other threads query theirs.
            con.close()
            con = connections[index] = duckdb.connect()
        q = NarwhalsQueryable(nw.from_native(con.sql(SQL)))
        q.schema()
        filtered, unapplied = q.apply_filters([Predicate("i", "ge", (r % 40,))])
        assert not unapplied
        frame = filtered.to_frame(columns=["i", "s", "d"])
        assert len(frame) == 50 - r % 40
        assert filtered.distinct_values("s")
        assert filtered.column_span("i") == (r % 40, 49)
        assert queryable_aggregate(filtered, "i", "sum") == sum(range(r % 40, 50))
        native = filtered.to_native()
        # Generic code probes values for attributes; on a relation that rebinds it.
        getattr(native, "param", None)
        assert native.columns == [
            "i",
            "f",
            "s",
            "d",
            "ts",
            "tz",
            "t",
            "dec",
            "l",
            "st",
            "b",
            "flag",
        ]
        native.arrow()

    return work


def shared_relation(rounds):
    """Every thread filters and reads one relation, as sessions sharing a source do."""
    import duckdb
    import narwhals as nw

    from panel_flowdash.queryable import NarwhalsQueryable, Predicate, _duckdb_lock

    con = duckdb.connect()
    shared = NarwhalsQueryable(nw.from_native(con.sql(SQL)))

    def work(index, r, con=con):
        # duckdb 1 relations don't keep their connection open.
        low = (index + r) % 40
        filtered, _ = shared.apply_filters([Predicate("i", "ge", (low,))])
        with _duckdb_lock(filtered):
            frame = filtered.to_frame(columns=["i"])
        assert len(frame) == 50 - low
        assert shared.column_span("i") == (0, 49)

    return work


def cursors(rounds):
    """Threads register, query and drop data on cursors of one shared connection."""
    import duckdb
    import pandas as pd

    guard = getattr(_guard_module(), "guard", lambda obj: nullcontext())
    con = duckdb.connect()

    def work(index, r):
        with guard(con):
            cursor = con.cursor()
        name = f"frame_{index}"
        cursor.register(name, pd.DataFrame({"a": [index, r]}))
        assert cursor.sql(f"SELECT sum(a) FROM {name}").fetchall() == [(index + r,)]
        cursor.unregister(name)
        with guard(con):
            cursor.close()

    return work


def _guard_module():
    try:
        return importlib.import_module("panel_flowdash.duckdb_guard")
    except ImportError:
        return None


SCENARIOS = {
    "first_use": first_use,
    "own_connections": own_connections,
    "shared_relation": shared_relation,
    "cursors": cursors,
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=sorted(SCENARIOS))
    parser.add_argument("--rounds", type=int, default=100)
    parser.add_argument(
        "--deadline",
        type=float,
        default=240,
        help="Dump the stacks and exit after this many seconds",
    )
    args = parser.parse_args()
    faulthandler.enable()
    faulthandler.dump_traceback_later(args.deadline, exit=True)
    import panel_flowdash  # noqa: F401

    errors = hammer(SCENARIOS[args.scenario](args.rounds), args.rounds)
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    guarded = getattr(_guard_module(), "installed", lambda: False)()
    print(f"gil={gil} guarded={guarded} errors={len(errors)}")  # noqa: T201
    for error in sorted(set(errors))[:5]:
        print(error)  # noqa: T201
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
