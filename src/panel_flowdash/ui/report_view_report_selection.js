import {closestShadow, deepFind} from "./_dom.js"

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

function keyFromElement(node) {
  if (!node?.classList) { return null }
  for (const cls of node.classList) {
    if (cls.startsWith(KEY_PREFIX)) { return cls }
  }
  return null
}


export function render({ model, el }) {
  let scroller = null
  let scrollFrame = null
  let attachFrame = null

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

  const attach = () => {
    attachFrame = null
    if (!el.isConnected) { return }
    const found = closestShadow(el, node => node.classList.contains("fd-report-scroll"))
    if (found === scroller) { return }
    if (scroller) { scroller.removeEventListener("click", onClick) }
    scroller = found
    if (scroller) { scroller.addEventListener("click", onClick) }
  }

  const scrollToSelected = () => {
    scrollFrame = null
    const key = model.scroll_target?.key
    if (typeof key !== "string" || !key.startsWith(KEY_PREFIX)) { return }
    if (!el.isConnected) { return }
    attach()
    const root = scroller || document
    const escaped = CSS.escape(key)
    const target = deepFind(root, `.${escaped}`)
    if (!target) { return }
    if (scroller) {
      const sRect = scroller.getBoundingClientRect()
      const tRect = target.getBoundingClientRect()
      if (tRect.top >= sRect.top && tRect.bottom <= sRect.bottom) { return }
    }
    target.scrollIntoView({ behavior: "smooth", block: "nearest" })
  }

  model.on("scroll_target", () => {
    if (scrollFrame !== null) { cancelAnimationFrame(scrollFrame) }
    scrollFrame = requestAnimationFrame(scrollToSelected)
  })
  model.on("after_layout", attach)
  attach()
  attachFrame = requestAnimationFrame(attach)
  model.on("remove", () => {
    if (scroller) { scroller.removeEventListener("click", onClick) }
    scroller = null
    if (scrollFrame !== null) { cancelAnimationFrame(scrollFrame); scrollFrame = null }
    if (attachFrame !== null) { cancelAnimationFrame(attachFrame); attachFrame = null }
  })
}
