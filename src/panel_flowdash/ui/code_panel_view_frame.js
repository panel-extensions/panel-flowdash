export function render({ el, model }) {
  el.append(model.get_child("object"))
  let last = null
  let frame = null
  const observer = new ResizeObserver(([entry]) => {
    const { width, height } = entry.contentRect
    const size = `${Math.round(width)}x${Math.round(height)}`
    if (!width || !height || size === last) return
    last = size
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => window.dispatchEvent(new Event("resize")))
  })
  observer.observe(el)
  model.on("remove", () => {
    observer.disconnect()
    cancelAnimationFrame(frame)
  })
}
