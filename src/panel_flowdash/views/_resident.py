"""Client-side predicate evaluation for Panel maps and HoloViews grids."""

PREDICATE_TESTS = """
const tests = control.tags.map(({field, op, values, closed, types}) => {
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
