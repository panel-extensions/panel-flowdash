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

function predicate({field, y, op, values, closed, types}) {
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
}

function highlightLayers(plot, tests) {
  // Panel has already expanded the local column sources into layer records.
  // Keep the full layers for the next brush and never sync those records back.
  if (plot.layers !== plot._highlighted) plot._original = plot.layers
  if (!plot._original || (!tests.length && !plot._highlighted)) return
  const layers = !tests.length ? plot._original : plot._original.flatMap((layer, i) => {
    const rows = layer.data
    const data = rows.features ? {...rows, features: rows.features.filter((f, j) => tests.every(test => test(f.properties, j)))}
                               : rows.filter((row, j) => tests.every(test => test(row, j)))
    // DeckGL emits no brush of its own, so all predicates share one mode.
    if (plot.tags[0].filter) return [{...layer, data}]
    return [{...layer, opacity: (layer.opacity ?? 1)*0.25},
            {...layer, id: '__selected_' + i, data}]
  })
  plot._highlighted = layers
  plot.setv({layers}, {sync: false})
}

function maskGrid({control, x, y, variable, kind, source, glyph, xs, ys, values, xrange, yrange, mapper}, tests) {
  if (kind === 'image') values = source.data.image[0]
  else if (kind === 'quadmesh') values = source.data[glyph.fill_color.field]
  else if (kind === 'line') {
    xs = source.data[glyph.x.field]
    values = source.data[glyph.y.field]
  }
  // Cover each contiguous run of unselected cells once. All computations and
  // the resulting quads stay local, including when a brush covers no cells.
  const mask = {left: [], right: [], bottom: [], top: [], alpha: []}
  const filters = tests.filter((_, i) => control.tags[i].filter)
  const highlights = tests.filter((_, i) => !control.tags[i].filter)
  let xmin = Infinity, xmax = -Infinity, ymin = Infinity, ymax = -Infinity
  let low = Infinity, high = -Infinity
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
      let start = 0, alpha = 0
      for (let i = 0; i <= xs.length; ++i) {
        row[x] = xs[i]
        // QuadMesh flattens each column in turn; Image flattens rows.
        row[variable] = values[kind === 'quadmesh' ? i*ys.length+j : j*xs.length+i]
        const keep = i < xs.length && filters.every(test => test(row))
        if (filters.length && keep) {
          xmin = Math.min(xmin, i)
          xmax = Math.max(xmax, i)
          ymin = Math.min(ymin, j)
          ymax = Math.max(ymax, j)
          if (Number.isFinite(row[variable])) {
            low = Math.min(low, row[variable])
            high = Math.max(high, row[variable])
          }
        }
        // Hide filtered cells completely, but only dim cells outside our own box.
        const next = i === xs.length ? 0 : !keep ? 1 : highlights.every(test => test(row)) ? 0 : 0.75
        if (next === alpha) continue
        if (alpha) {
          mask.alpha.push(alpha)
          mask.left.push(edge(xs, start))
          mask.right.push(edge(xs, i))
          mask.bottom.push(ys ? edge(ys, j) : -Infinity)
          mask.top.push(ys ? edge(ys, j+1) : Infinity)
        }
        start = i
        alpha = next
      }
    }
  }
  control.setv({data: mask}, {sync: false})
  // Keep the full grid resident and restore the original axes when the last peer clears.
  const fit = (range, a, b) => {
    if (!range._unfiltered) range._unfiltered = {start: range.start, end: range.end}
    if (xmin > xmax || !Number.isFinite(a) || !Number.isFinite(b)) {
      range.setv(range._unfiltered, {sync: false})
      delete range._unfiltered
      return
    }
    const pad = a === b ? 0.5 : 0
    range.setv({start: Math.min(a,b)-pad, end: Math.max(a,b)+pad}, {sync: false})
  }
  if (filters.length || control._filtered) {
    control._filtered = filters.length > 0
    fit(xrange, edge(xs, xmin), edge(xs, xmax+1))
    if (ys) fit(yrange, edge(ys, ymin), edge(ys, ymax+1))
    else fit(yrange, low, high)
    if (mapper) {
      if (!mapper._unfiltered) mapper._unfiltered = {low: mapper.low, high: mapper.high}
      mapper.setv(low < high ? {low, high} : mapper._unfiltered, {sync: false})
    }
  }
}

function maskVega({control, rows}, tests) {
  const fields = new Set(control.tags.flatMap(t => t.op === 'within' ? [t.field, t.y] : []))
  const row = {}
  const matching = predicates => {
    if (!predicates.length) return null
    return Array.from({length: rows.get_length()}, (_, i) => {
      for (const f of fields) row[f] = rows.data[f]?.[i] ?? rows.data.properties?.[i]?.[f]
      return predicates.every(test => test(row, i))
    })
  }
  const mask = matching(tests.filter((_, i) => !control.tags[i].filter))
  const filterMask = matching(tests.filter((_, i) => control.tags[i].filter))
  control.setv({data: {unit: [0], mask: [mask], filterMask: [filterMask]}}, {sync: false})
}

export default function highlight(args) {
  const tests = args.control.tags.map(predicate)
  if (args.rows) maskVega(args, tests)
  else if (args.source) maskGrid(args, tests)
  else highlightLayers(args.control, tests)
}
