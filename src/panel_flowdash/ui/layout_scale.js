// Capture before TileGrid registers its window listeners. Changing the scale
// must not move coordinate mapping behind its resize threshold checks.
const mappers = new Set()
function mapPointer(event) {
  for (const map of mappers) { map(event) }
}
for (const type of ["pointerdown", "pointermove", "pointerup", "pointercancel"]) {
  window.addEventListener(type, mapPointer, true)
}

// Muuri measures its cells with getBoundingClientRect, interact.js with
// getClientRects. Both need the same unscaled pixels as the grid's CSS and
// saved layout. Only adapt the grid and its direct cells, not tile contents.
function layoutCoordinates(grid, scale) {
  const rect = Element.prototype.getBoundingClientRect
  function layoutBox() {
    const box = rect.call(this)
    const zoom = scale()
    if (zoom === 1) { return box }
    const {left, top} = rect.call(grid)
    // Inverting the transform can leave a fraction of a pixel on a row
    // boundary. Recover the layout size, including fractional column widths.
    const width = parseFloat(getComputedStyle(this).width)
    return new DOMRect(left + (box.left - left) / zoom, top + (box.top - top) / zoom,
      width, this.offsetHeight)
  }
  function adapt(node) {
    node.getBoundingClientRect = layoutBox
    node.getClientRects = () => scale() === 1 || !node.offsetWidth
      ? Element.prototype.getClientRects.call(node) : [layoutBox.call(node)]
  }
  function restore(node) {
    delete node.getBoundingClientRect
    delete node.getClientRects
  }
  adapt(grid)
  const cells = () => grid.querySelectorAll(":scope > .muuri-grid-item")
  cells().forEach(adapt)
  const items = new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node.classList?.contains("muuri-grid-item")) { adapt(node) }
      }
    }
  })
  items.observe(grid, {childList: true})

  // Keep the handle's coordinate system until release, even outside the
  // frame. The cross-area drop overlay uses the original viewport x and y.
  let pointer = null
  function map(event) {
    if (event.type === "pointerdown") {
      const handle = event.composedPath().find(node => node.matches?.(".muuri-handle:is(.drag,.resize)"))
      if (!handle || !grid.contains(handle)) { return }
      pointer = event.pointerId
    }
    if (event.pointerId !== pointer) { return }
    if (event.type === "pointerup" || event.type === "pointercancel") { pointer = null }
    const zoom = scale()
    if (zoom === 1) { return }
    const {left, top} = rect.call(grid)
    const x = left + (event.clientX - left) / zoom
    const y = top + (event.clientY - top) / zoom
    Object.defineProperties(event, {
      clientX: {value: x}, clientY: {value: y},
      pageX: {value: x + window.scrollX}, pageY: {value: y + window.scrollY},
    })
  }
  // Bokeh subtracts the hit area's page offset from pageX/Y, without
  // accounting for a scaled canvas. SVG charts already map their hits.
  function hover(event) {
    if (pointer !== null || scale() === 1) { return }
    const area = event.composedPath().find(node => node.classList?.contains("bk-events"))
    if (!area) { return }
    const {left, top} = area.getBoundingClientRect()
    Object.defineProperties(event, {
      pageX: {value: left + (event.clientX - left) / scale() + window.scrollX},
      pageY: {value: top + (event.clientY - top) / scale() + window.scrollY},
    })
  }
  grid.addEventListener("pointermove", hover, true)
  mappers.add(map)
  return () => {
    mappers.delete(map)
    grid.removeEventListener("pointermove", hover, true)
    items.disconnect()
    cells().forEach(restore)
    restore(grid)
  }
}

export function render({model, el, view}) {
  // The picker lives in the sticky header immediately preceding TileGrid.
  let header = view.parent
  while (header && !header.el?.classList.contains("fd-controls-sticky")) {
    header = header.parent
  }
  const bar = header?.el
  const frame = header?.parent?.el
  if (!bar || !frame) { return }
  let grid, restore
  let scale = 1
  function clear() {
    restore?.()
    restore = null
    frame.classList.remove("fd-layout-frame")
    frame.style.removeProperty("--fd-screen-width")
    frame.style.removeProperty("--fd-screen-scale")
    frame.style.removeProperty("--fd-screen-edges")
    grid?.parentElement?.style.removeProperty("--fd-screen-height")
    grid?.parentElement?.classList.remove("fd-screen", "fd-screen-inset")
    el.textContent = ""
  }
  function fit() {
    const width = model.screen_width
    if (!Number.isFinite(width) || width <= 0) {
      clear()
      return
    }
    const viewport = grid?.parentElement
    if (!viewport?.clientWidth) { return }
    frame.classList.add("fd-layout-frame")
    viewport.classList.add("fd-screen")
    // TileGrid saves clientWidth, but its transparent gutter borders must fit too.
    const outer = width + (grid.offsetWidth - grid.clientWidth)
    const available = viewport.getBoundingClientRect().width
    scale = Math.min(1, available / outer)
    if (scale < 1 && !restore) {
      restore = layoutCoordinates(grid, () => scale)
    } else if (scale === 1 && restore) {
      restore()
      restore = null
    }
    const inset = available > outer
    viewport.classList.toggle("fd-screen-inset", inset)
    frame.style.setProperty("--fd-screen-edges", inset
      ? "-1px 0 var(--mui-palette-divider), 1px 0 var(--mui-palette-divider)" : "none")
    frame.style.setProperty("--fd-screen-width", `${outer}px`)
    frame.style.setProperty("--fd-screen-scale", scale)
    viewport.style.setProperty("--fd-screen-height", `${Math.ceil(grid.offsetHeight * scale)}px`)
    const label = `${width}px · ${Math.round(scale * 100)}%`
    if (el.textContent !== label) { el.textContent = label }
  }
  const observer = new ResizeObserver(fit)
  // The header can render before the grid's module has loaded.
  const mounting = new MutationObserver(mount)
  function mount() {
    // A Material Column wraps each child, so the grid is in the wrapper after the bar's.
    let next = bar
    while (next && !next.nextElementSibling) { next = next.parentElement }
    const after = next?.nextElementSibling
    const root = (after?.shadowRoot ? after : after?.querySelector("*"))?.shadowRoot
    grid = root?.querySelector(".muuri-grid")
    if (!grid) {
      mounting.observe(root ?? frame.shadowRoot ?? frame, {childList: true, subtree: true})
      return
    }
    mounting.disconnect()
    observer.observe(grid.parentElement)
    observer.observe(grid)
    fit()
  }
  mount()
  model.on("screen_width", fit)
  model.on("remove", () => {
    mounting.disconnect()
    observer.disconnect()
    clear()
  })
}
