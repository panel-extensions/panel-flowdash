function predicate({field, op, values, closed, types}) {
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
}

function highlightLayers(plot, tests) {
  // Panel has already expanded the local column sources into layer records.
  // Keep the full layers for the next brush and never sync those records back.
  if (plot.layers !== plot._highlighted) plot._original = plot.layers
  if (!plot._original || (!tests.length && !plot._highlighted)) return
  const layers = !tests.length ? plot._original : plot._original.flatMap((layer, i) => {
    const rows = layer.data
    const data = rows.features ? {...rows, features: rows.features.filter(f => tests.every(test => test(f.properties)))}
                               : rows.filter(row => tests.every(test => test(row)))
    return [{...layer, opacity: (layer.opacity ?? 1)*0.25},
            {...layer, id: '__selected_' + i, data}]
  })
  plot._highlighted = layers
  plot.setv({layers}, {sync: false})
}

function maskGrid({control, x, y, variable, xs, ys, values}, tests) {
  // Cover each contiguous run of unselected cells once. All computations and
  // the resulting quads stay local, including when a brush covers no cells.
  const mask = {left: [], right: [], bottom: [], top: []}
  const edge = (a, i) => {
    if (a.length === 1) return a[0] + i - 0.5
    if (i === 0) return a[0] - (a[1] - a[0])/2
    if (i === a.length) return a[i-1] + (a[i-1] - a[i-2])/2
    return (a[i-1] + a[i])/2
  }
  if (tests.length) {
    const row = {}
    for (let j = 0; j < (ys?.length ?? 1); ++j) {
      if (ys) row[y] = ys[j]
      let start = -1
      for (let i = 0; i <= xs.length; ++i) {
        row[x] = xs[i]
        row[variable] = values[j*xs.length+i]
        if (i < xs.length && !tests.every(test => test(row))) {
          if (start < 0) start = i
        } else if (start >= 0) {
          mask.left.push(edge(xs, start))
          mask.right.push(edge(xs, i))
          mask.bottom.push(ys ? edge(ys, j) : -Infinity)
          mask.top.push(ys ? edge(ys, j+1) : Infinity)
          start = -1
        }
      }
    }
  }
  control.setv({data: mask}, {sync: false})
}

export default function highlight(args) {
  const tests = args.control.tags.map(predicate)
  if (args.xs) maskGrid(args, tests)
  else highlightLayers(args.control, tests)
}
