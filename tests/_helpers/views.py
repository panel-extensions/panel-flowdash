from __future__ import annotations

import typing as t
from collections.abc import Sequence

import narwhals as nw
import pandas as pd

from panel_flowdash import NarwhalsQueryable, Predicate, UnappliedFilter

ROWS = pd.DataFrame(
    {
        "state": ["CA", "TX", "TX", "TX", "IA"],
        "year": [1999, 2001, 2010, 2010, 2015],
        "capacity": [3.0, 1.5, 2.0, 2.5, 1.0],
    }
)


class Aggregated:
    """A Queryable summing ``capacity`` by ``by``, filtered on the rows it sums, like a metric."""

    def __init__(self, rows: pd.DataFrame, by: Sequence[str] = ()):
        self._rows = rows
        self._by = list(by)

    def _result(self) -> pd.DataFrame:
        if not self._by:
            return pd.DataFrame({"capacity": [self._rows["capacity"].sum()]})
        return self._rows.groupby(self._by, as_index=False)["capacity"].sum()

    def schema(self):
        return NarwhalsQueryable(nw.from_native(self._result())).schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        return NarwhalsQueryable(nw.from_native(self._result())).distinct_values(col, limit)

    def filterable_columns(self) -> list[str]:
        return list(dict.fromkeys([*self._by, "capacity", *self._rows.columns]))

    def filter_values(self, column: str) -> list[t.Any] | None:
        if column not in self._rows:
            return None
        values = self._rows[column]
        if column == "year":
            return values.min().item(), values.max().item()
        return sorted(values.unique().tolist())

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[Aggregated, list[UnappliedFilter]]:
        filtered, unapplied = NarwhalsQueryable(nw.from_native(self._rows)).apply_filters(
            predicates
        )
        return Aggregated(filtered.to_frame().to_pandas(), self._by), unapplied

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[t.Any]:
        frame = nw.from_native(self._result())
        return frame if limit is None else frame.head(limit)


class SpyQueryable:
    """Custom Queryable recording every filter, projection, and limit pushed down."""

    def __init__(
        self,
        frame: nw.DataFrame[t.Any],
        *,
        log: list[tuple[str, t.Any]] | None = None,
        reject_columns: set[str] | None = None,
    ) -> None:
        self._inner = NarwhalsQueryable(frame)
        self.log: list[tuple[str, t.Any]] = log if log is not None else []
        self._reject = set(reject_columns or ())

    def schema(self):
        return self._inner.schema()

    def distinct_values(self, col: str, limit: int = 200) -> list[t.Any]:
        self.log.append(("distinct", (col, limit)))
        return self._inner.distinct_values(col, limit=limit)

    def apply_filters(
        self, predicates: Sequence[Predicate]
    ) -> tuple[SpyQueryable, list[UnappliedFilter]]:
        self.log.append(("apply_filters", tuple(predicates)))
        kept: list[Predicate] = []
        rejected: list[UnappliedFilter] = []
        for p in predicates:
            if p.column in self._reject:
                rejected.append(UnappliedFilter(p.column, "rejected by backend"))
            else:
                kept.append(p)
        filtered, unapplied = self._inner.apply_filters(kept)
        return (
            SpyQueryable(filtered.to_frame(), log=self.log, reject_columns=self._reject),
            [*rejected, *unapplied],
        )

    def select(self, columns: Sequence[str]) -> SpyQueryable:
        cols = tuple(columns)
        self.log.append(("select", cols))
        return SpyQueryable(
            self._inner.select(cols).to_frame(), log=self.log, reject_columns=self._reject
        )

    def to_frame(self, *, limit: int | None = None) -> nw.DataFrame[t.Any]:
        self.log.append(("to_frame", limit))
        return self._inner.to_frame(limit=limit)
