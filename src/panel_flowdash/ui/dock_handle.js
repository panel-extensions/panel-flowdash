export function render({ el, model }) {
  const vertical = model.orientation === "vertical"
  // Dragging away from the layout's docked side grows it.
  const grow = vertical && model.edge === "end" ? 1 : -1
  const bar = document.createElement("div")
  bar.className = vertical ? "fd-dock-handle vertical" : "fd-dock-handle"
  bar.tabIndex = 0
  bar.setAttribute("role", "separator")
  // A separator's orientation is that of the line it draws, across the resize.
  bar.setAttribute("aria-orientation", vertical ? "vertical" : "horizontal")
  bar.setAttribute("aria-label", model.label)
  el.appendChild(bar)
  function dock() {
    const host = el.getRootNode().host
    return host && host.getRootNode().host
  }
  function extent(rect) {
    return vertical ? rect.width : rect.height
  }
  function container(target) {
    // A Material layout wraps each child in a display: contents element with no box.
    let parent = target.parentElement || target.getRootNode().host
    while (parent && getComputedStyle(parent).display === "contents") {
      parent = parent.parentElement || parent.getRootNode().host
    }
    return parent
  }
  function highest(target) {
    const parent = container(target)
    let room = vertical ? window.innerWidth : window.innerHeight
    // The node editor leaves a strip of workspace; Ask uses a share of the window.
    if (parent && (model.reserve != null || !vertical)) room = extent(parent.getBoundingClientRect())
    if (model.reserve != null) return Math.max(model.min_size, Math.floor(room - model.reserve))
    return Math.round(Math.min(room * model.max_ratio, model.max_size == null ? Infinity : model.max_size))
  }
  function clamp(size, maximum) {
    return Math.round(Math.max(model.min_size, Math.min(size, maximum)))
  }
  function describe(size, maximum) {
    bar.setAttribute("aria-valuemin", String(model.min_size))
    bar.setAttribute("aria-valuemax", String(maximum))
    if (size != null) bar.setAttribute("aria-valuenow", String(Math.round(size)))
  }
  function label(target) {
    if (!model.region || !target) return
    target.setAttribute("role", "region")
    target.setAttribute("aria-label", model.region)
    // An id cannot reach out of the bar's shadow root, but the layout holding it can be referenced as an element.
    if ("ariaControlsElements" in bar) bar.ariaControlsElements = [target]
  }
  let start = null
  let pending = null
  // Hidden, the layout measures nothing: it is described once shown.
  function measure() {
    if (start) return
    const target = dock()
    const size = target ? extent(target.getBoundingClientRect()) : 0
    if (size > 0) describe(size, highest(target))
    label(target)
  }
  const observer = new ResizeObserver(measure)
  const frame = requestAnimationFrame(() => {
    const target = dock()
    if (target) {
      observer.observe(target)
      const parent = container(target)
      if (model.reserve != null && parent) observer.observe(parent)
    }
    measure()
  })
  window.addEventListener("resize", measure)
  model.on("remove", () => {
    cancelAnimationFrame(frame)
    if (pending != null) cancelAnimationFrame(pending)
    observer.disconnect()
    window.removeEventListener("resize", measure)
  })
  function resize(target, size, maximum) {
    describe(size, maximum)
    if (model.reserve != null) {
      // CSS caps the preferred size on reload and when the workspace shrinks.
      target.style[vertical ? "width" : "height"] = `${size}px`
    } else if (vertical) {
      // Within its share of the window as the window narrows, as dragging keeps it.
      const width = `clamp(${model.min_size}px, ${size}px, ${model.max_ratio * 100}vw)`
      target.style.width = width
      target.style.minWidth = width
    } else {
      target.style.height = `${size}px`
    }
  }
  bar.addEventListener("pointerdown", (event) => {
    const target = dock()
    if (!target || start) return
    start = {
      at: vertical ? event.clientX : event.clientY,
      size: extent(target.getBoundingClientRect()),
      maximum: highest(target),
      target,
    }
    bar.setPointerCapture(event.pointerId)
    bar.classList.add("dragging")
    event.preventDefault()
  })
  bar.addEventListener("pointermove", (event) => {
    if (!start) return
    const at = vertical ? event.clientX : event.clientY
    start.last = clamp(start.size + grow * (at - start.at), start.maximum)
    if (pending == null) pending = requestAnimationFrame(applyMove)
  })
  function applyMove() {
    pending = null
    resize(start.target, start.last, start.maximum)
  }
  function end() {
    if (!start) return
    if (pending != null) {
      cancelAnimationFrame(pending)
      applyMove()
    }
    bar.classList.remove("dragging")
    if (start.last != null) model.size = start.last
    start = null
  }
  bar.addEventListener("pointerup", end)
  bar.addEventListener("pointercancel", end)
  bar.addEventListener("keydown", (event) => {
    const keys = vertical
      ? {ArrowLeft: -24 * grow, ArrowRight: 24 * grow}
      : {ArrowUp: 24, ArrowDown: -24}
    const step = keys[event.key]
    const target = dock()
    if (!target) return
    const maximum = highest(target)
    let size
    if (step) {
      // A server round trip can still be applying an earlier key repeat to the layout.
      const current = model.reserve != null && model.size != null
        ? clamp(model.size, maximum) : extent(target.getBoundingClientRect())
      size = clamp(current + step, maximum)
    } else if (model.reserve != null && event.key === "Home") size = model.min_size
    else if (model.reserve != null && event.key === "End") size = maximum
    else return
    event.preventDefault()
    resize(target, size, maximum)
    model.size = size
  })
}
