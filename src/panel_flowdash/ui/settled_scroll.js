function collect(root, cls, found) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains(cls)) {
      found.push(el)
    }
    if (el.shadowRoot) {
      collect(el.shadowRoot, cls, found)
    }
  }
  return found
}

const STEP = 100
const STILL = 3
const GAP = 8

// The height of the sticky bars over the column of *el*, which would cover it at the top.
function covered(el, cls) {
  const box = el.getBoundingClientRect()
  let height = 0
  for (const bar of collect(document, cls, [])) {
    const rect = bar.getBoundingClientRect()
    if (rect.height > 0 && rect.left < box.right && rect.right > box.left &&
        getComputedStyle(bar).position === "sticky") {
      height = Math.max(height, rect.height)
    }
  }
  return height
}

export function render({model}) {
  model.on("msg:custom", (msg) => {
    const start = performance.now()
    let last = null
    let still = 0
    let el = null
    const step = () => {
      // Looked up across the shadow roots until found, then only measured.
      if (!el || !el.isConnected || !el.classList.contains(msg.css_class)) {
        el = collect(document, msg.css_class, [])[0] || null
      }
      if (el) {
        const box = el.getBoundingClientRect()
        const place = [box.left, box.top, box.width, box.height].map(Math.round).join()
        still = place === last && box.height > 0 ? still + 1 : 0
        last = place
      }
      const late = performance.now() - start > msg.timeout
      if (el && (still >= STILL || late)) {
        const cover = msg.sticky_class ? covered(el, msg.sticky_class) : 0
        const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
        // The scroll target is computed when scrollIntoView is called, so the
        // margin only needs to be set for the call itself.
        if (cover) {
          el.style.scrollMarginTop = `${cover + GAP}px`
        }
        el.scrollIntoView({behavior: reduce ? "auto" : "smooth", block: "nearest"})
        if (cover) {
          el.style.scrollMarginTop = ""
        }
      } else if (!late) {
        setTimeout(step, STEP)
      }
    }
    step()
  })
  const span = document.createElement("span")
  span.style.display = "none"
  return span
}
