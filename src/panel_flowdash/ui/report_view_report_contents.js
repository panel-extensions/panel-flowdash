function find(root, selector) {
  const found = root.querySelector(selector)
  if (found) { return found }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      const inner = find(el.shadowRoot, selector)
      if (inner) { return inner }
    }
  }
  return null
}

function anchor(key) { return find(document, `.fd-report-anchor-${key}`) }

export function render({ model, el }) {
  const root = document.createElement("nav")
  root.setAttribute("aria-label", "Contents")
  root.className = `fd-contents fd-contents-${model.variant}`
  el.appendChild(root)
  let links = []
  let open = false

  const go = (key) => {
    const target = anchor(key)
    if (target) { target.scrollIntoView({ behavior: "smooth", block: "start" }) }
    if (model.variant === "chip") { toggle(false) }
  }

  const list = document.createElement("div")
  list.className = "fd-contents-list"
  // The chip's row scrolls sideways, which would clip a list hanging below it, so the
  // list is a fixed popup placed under the chip and kept there while it is open.
  let placing = null
  let origin = null
  const place = () => {
    placing = null
    if (!open || !chip || !chip.isConnected) { return }
    if (origin === null) {
      // A transformed or contained ancestor, not the viewport, may place a fixed element.
      list.style.left = "0px"
      list.style.top = "0px"
      const at = list.getBoundingClientRect()
      origin = { left: at.left, top: at.top }
    }
    const box = chip.getBoundingClientRect()
    const left = Math.max(8, Math.min(box.left, window.innerWidth - list.offsetWidth - 8))
    list.style.left = `${left - origin.left}px`
    list.style.top = `${box.bottom + 6 - origin.top}px`
    placing = requestAnimationFrame(place)
  }
  const toggle = (value) => {
    open = value
    list.hidden = !open
    if (chip) { chip.setAttribute("aria-expanded", String(open)) }
    if (placing !== null) { cancelAnimationFrame(placing); placing = null }
    origin = null
    if (open && chip) { place() }
  }
  let chip = null
  if (model.variant === "chip") {
    chip = document.createElement("button")
    chip.type = "button"
    chip.className = "fd-contents-chip"
    chip.textContent = "Contents"
    chip.setAttribute("aria-haspopup", "true")
    chip.addEventListener("click", () => toggle(!open))
    root.appendChild(chip)
    toggle(false)
  } else {
    const label = document.createElement("span")
    label.className = "fd-contents-label"
    label.textContent = "Contents"
    root.appendChild(label)
  }
  root.appendChild(list)

  const draw = () => {
    list.replaceChildren()
    links = model.items.map((item, i) => {
      const link = document.createElement("a")
      link.href = "#"
      link.className = "fd-contents-item" + (i === 0 ? " fd-active" : "")
      link.textContent = item.label
      if (item.badge) {
        const badge = document.createElement("span")
        badge.className = "fd-contents-badge"
        badge.textContent = item.badge
        link.appendChild(badge)
      }
      link.addEventListener("click", (event) => { event.preventDefault(); go(item.key) })
      list.appendChild(link)
      return link
    })
    root.hidden = !model.items.length
  }
  draw()
  model.on("items", () => { anchors = null; draw() })

  let frame = null
  // The headings, found once per set of items, and again only while one is missing
  // from the page, e.g. before it has rendered or after a rebuild.
  let anchors = null
  const follow = () => {
    frame = null
    if (model.variant !== "list" || !links.length || !el.isConnected) { return }
    if (anchors === null || anchors.some((a) => a === null || !a.isConnected)) {
      anchors = model.items.map((item) => anchor(item.key))
    }
    const top = scroller ? scroller.getBoundingClientRect().top : 0
    let active = 0
    anchors.forEach((target, i) => {
      if (target && target.getBoundingClientRect().top - top < 100) { active = i }
    })
    // The last sections may never reach the top: at the end, the last one is being read.
    if (scroller && scroller.scrollTop > 0 &&
        scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2) {
      active = links.length - 1
    }
    links.forEach((link, i) => link.classList.toggle("fd-active", i === active))
    // A list longer than the space beside the report scrolls to keep the marked section in view.
    if (side && side.scrollHeight > side.clientHeight) {
      const box = side.getBoundingClientRect()
      const item = links[active].getBoundingClientRect()
      if (item.top < box.top) { side.scrollTop -= box.top - item.top }
      else if (item.bottom > box.bottom) { side.scrollTop += item.bottom - box.bottom }
    }
  }
  const onScroll = () => { if (frame === null) { frame = requestAnimationFrame(follow) } }
  // A scroll event does not leave the shadow root of the element scrolled, so the
  // listener goes on the report's scroll container, found once the list is on the page.
  let scroller = null
  let side = null
  const attach = () => {
    if (model.variant !== "list" || !el.isConnected) { return }
    let node = el
    while (node) {
      node = node.parentNode instanceof ShadowRoot ? node.parentNode.host : node.parentNode
      if (!(node instanceof HTMLElement)) { continue }
      if (node.classList.contains("fd-report-side")) { side = node }
      if (node.classList.contains("fd-report-scroll")) { break }
    }
    if (node === scroller) { return }
    if (scroller) { scroller.removeEventListener("scroll", onScroll) }
    scroller = node || null
    if (scroller) { scroller.addEventListener("scroll", onScroll, { passive: true }) }
  }
  model.on("after_layout", attach)
  requestAnimationFrame(attach)
  model.on("remove", () => {
    if (scroller) { scroller.removeEventListener("scroll", onScroll) }
    if (placing !== null) { cancelAnimationFrame(placing) }
  })
}
