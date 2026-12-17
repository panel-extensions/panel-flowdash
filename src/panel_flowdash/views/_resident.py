"""Evaluate linked selections on resident chart rows."""

from panel_flowdash.queryable import NarwhalsQueryable

PREDICATE_TESTS = """
function within(shape) {
  const {type, coordinates, radius} = shape
  if (type === 'Circle') {
    const [cx, cy] = coordinates
    return (x, y) => (x-cx)**2 + (y-cy)**2 <= radius**2
  }
  if (type === 'Box') {
    const [[a,b], [c,d]] = coordinates
    return (x, y) => x >= a && x <= c && y >= b && y <= d
  }
  const rings = type === 'Polygon' ? coordinates : coordinates.map(p => p[0])
  const parts = rings.map(ring => {
    const xs = ring.map(p => p[0]), ys = ring.map(p => p[1])
    const left = Math.min(...xs), right = Math.max(...xs)
    const bottom = Math.min(...ys), top = Math.max(...ys)
    return (x, y) => {
      if (x <= left || x >= right || y <= bottom || y >= top) return false
      let inside = false
      for (let i = 1; i < ring.length; i++) {
        const [a,b] = ring[i-1], [c,d] = ring[i]
        if (y < Math.min(b,d) || y > Math.max(b,d)) continue
        const cross = (x-a)*(d-b) - (y-b)*(c-a)
        if (cross === 0 && x >= Math.min(a,c) && x <= Math.max(a,c)) return false
        if ((b > y) !== (d > y) && (cross < 0) === (d > b)) inside = !inside
      }
      return inside
    }
  })
  return (x, y) => parts.some(test => test(x, y))
}
const tests = control.tags.map(({field, y, op, values, closed, types}) => {
  if (op === 'mask') return (_, i) => values[i]
  if (op === 'within') {
    const contains = within(values[0])
    return row => Number.isFinite(row[field]) && Number.isFinite(row[y]) && contains(row[field], row[y])
  }
  const convert = v => types && v != null ? Date.parse(v) : v
  const args = values.map(convert), [a, b] = args
  const members = new Set(args)
  return row => {
    const v = convert(row[field])
    switch (op) {
      case 'in': return members.has(v)
      case 'not_in': return v != null && !members.has(v)
      case 'eq': return v === a
      case 'ne': return v != null && v !== a
      case 'is_null': return v == null
      case 'is_not_null': return v != null
      case 'contains': return v != null && v.includes(a)
      case 'lt': return v != null && v < a
      case 'le': return v != null && v <= a
      case 'gt': return v != null && v > a
      case 'ge': return v != null && v >= a
      case 'range': return v != null &&
        (a == null || (closed === 'both' || closed === 'left' ? v >= a : v > a)) &&
        (b == null || (closed === 'both' || closed === 'right' ? v <= b : v < b))
    }
  }
})
"""


def prepare_highlights(view, predicates):
    """Validate resident predicates before queuing any asynchronous flag query."""
    resident = NarwhalsQueryable(view._last_frame)
    local, remote = [], []
    for p in predicates:
        if p.op == "within" and any(f in view._projected_out for f in p.fields):
            remote.append(p)
        else:
            local.append(p)
    prepared, errors = resident._prepare_predicates(local)
    return [p for p, _ in prepared], remote, {e.column: e.reason for e in errors}


def highlight_rows(view, remote, update):
    """Query just a flag for the displayed prefix when coordinates aren't resident."""
    if not remote:
        update(None)
        return {}
    source = view._last_queryable
    # The flag is joined by position. Views with a _sort_order (Table) must
    # not use the unsorted source prefix, even if the source order is stable.
    if (
        not isinstance(source, NarwhalsQueryable)
        or view._sort_order(view._last_spec)
        or (
            source.frame.implementation.is_duckdb()
            and not source._duckdb_scalar("current_setting('preserve_insertion_order')")
        )
    ):
        update(None)
        return {p.field: "this source cannot supply a selection flag" for p in remote}

    limit = len(view._last_frame)
    flags, skipped = source._prepare_predicates(remote)

    def fetch():
        prefix = NarwhalsQueryable(source.frame.head(limit))
        frame, selected = prefix._match_frame(flags)
        matches = frame.select(selected.fill_null(False).alias("__selected"))
        if prefix.is_lazy:
            matches = matches.collect()
        return matches["__selected"].to_list()

    if flags:
        view._query(source, fetch, update)
    else:
        update(None)
    return {e.column: e.reason for e in skipped}
