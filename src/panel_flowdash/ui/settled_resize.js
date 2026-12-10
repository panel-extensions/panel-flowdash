const STEP = 100
const STILL = 3

// The boxes of the views under each element carrying a class in *classes*, as one string.
function boxes(classes) {
  const out = []
  const walk = (root, inside) => {
    for (const el of root.querySelectorAll("*")) {
      const here = inside || classes.some((cls) => el.classList.contains(cls))
      if (here && el.shadowRoot) {
        const box = el.getBoundingClientRect()
        out.push([box.left, box.top, box.width, box.height].map(Math.round).join())
      }
      if (el.shadowRoot) {
        walk(el.shadowRoot, here)
      }
    }
  }
  walk(document, false)
  return out.join(";")
}

export function render({model}) {
  let run = 0
  model.on("msg:custom", (msg) => {
    const id = ++run
    const start = performance.now()
    let last = null
    let still = 0
    const step = () => {
      if (id !== run) {
        return
      }
      const now = boxes(msg.css_classes)
      const changed = now !== last
      still = changed ? 0 : still + 1
      last = now
      // Right away, so a chart is not left drawn at its old size for long, and
      // again once the boxes have settled, should a chart have been busy drawing.
      if (now && (changed || still === STILL)) {
        window.dispatchEvent(new Event("resize"))
      }
      if (performance.now() - start < msg.timeout) {
        setTimeout(step, STEP)
      }
    }
    step()
  })
  const span = document.createElement("span")
  span.style.display = "none"
  return span
}
