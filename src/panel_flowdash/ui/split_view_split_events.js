export function render({ model, el }) {
  let timer = null
  function report() {
    clearTimeout(timer)
    timer = setTimeout(() => {
      if (model.active) { model.send_msg({type: "resize"}) }
    }, 200)
  }
  const observer = new ResizeObserver(([entry]) => {
    if (entry.contentRect.width) {
      observer.disconnect()
      report()
    }
  })
  observer.observe(el)
  // The component sits in the pane's Column, whose host is as large as the pane.
  const pane = el.getRootNode()?.host?.getRootNode()?.host
  let sizeTimer = null
  const sizeObserver = new ResizeObserver(([entry]) => {
    clearTimeout(sizeTimer)
    sizeTimer = setTimeout(() => {
      const size = [Math.round(entry.contentRect.width), Math.round(entry.contentRect.height)]
      if (size[0] && (size[0] !== model.pane_size[0] || size[1] !== model.pane_size[1])) {
        model.pane_size = size
      }
    }, 100)
  })
  if (pane) { sizeObserver.observe(pane) }
  // The grid and the splitter dispatch resize events of their own, at an unchanged width.
  let windowWidth = window.innerWidth
  function onWindowResize() {
    if (window.innerWidth !== windowWidth) {
      windowWidth = window.innerWidth
      report()
    }
  }
  window.addEventListener("resize", onWindowResize)
  model.on("remove", () => {
    clearTimeout(timer)
    clearTimeout(sizeTimer)
    observer.disconnect()
    sizeObserver.disconnect()
    window.removeEventListener("resize", onWindowResize)
  })
}
