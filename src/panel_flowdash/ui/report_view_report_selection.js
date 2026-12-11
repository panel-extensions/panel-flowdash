const KEY_PREFIX = "fd-report-node-key-"
const INTERACTIVE = [
  "button",
  "a",
  "input",
  "textarea",
  "select",
  "[role='button']",
  "[role='menuitem']",
  ".fd-report-handle",
  ".fd-report-resize",
  ".fd-report-block-menu",
  ".fd-report-insert",
].join(",")

function find(root, selector) {
  if (root.shadowRoot) {
    const inside = find(root.shadowRoot, selector)
    if (inside) { return inside }
  }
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

function findScroller(el) {
  let node = el
  while (node) {
    if (node.classList?.contains("fd-report-scroll")) { return node }
    node = node.parentNode || node.host
  }
  return find(document, ".fd-report-scroll")
}

function keyFromElement(node) {
  if (!node?.classList) { return null }
  for (const cls of node.classList) {
    if (cls.startsWith(KEY_PREFIX)) { return cls }
  }
  return null
}

export function render({ model, el }) {
  const scrollToSelected = () => {
    const key = model.scroll_target?.key
    if (!key) { return }
    const scroller = findScroller(el)
    const root = scroller || document
    const target = find(root, `.${key}`)
    if (!target) { return }
    if (scroller) {
      const sRect = scroller.getBoundingClientRect()
      const tRect = target.getBoundingClientRect()
      if (tRect.top >= sRect.top && tRect.bottom <= sRect.bottom) { return }
    }
    target.scrollIntoView({ behavior: "smooth", block: "nearest" })
  }

  model.on("scroll_target", () => {
    requestAnimationFrame(scrollToSelected)
  })

  const scroller = findScroller(el)
  const onClick = (event) => {
    if (!model.active) { return }
    for (const node of event.composedPath()) {
      if (node === scroller) { break }
      if (!(node instanceof Element)) { continue }
      if (node.matches(INTERACTIVE)) { return }
      const key = keyFromElement(node)
      if (key) {
        model.send_msg({ type: "select", key })
        return
      }
    }
  }

  if (scroller) { scroller.addEventListener("click", onClick) }
  model.on("remove", () => {
    if (scroller) { scroller.removeEventListener("click", onClick) }
  })
}
