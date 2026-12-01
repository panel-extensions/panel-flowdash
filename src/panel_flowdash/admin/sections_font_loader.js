export function render({ model }) {
  const sync = () => {
    const href = model.href
    if (!href || document.head.querySelector(`link[data-flowdash-font="${href}"]`)) return
    const link = document.createElement("link")
    link.rel = "stylesheet"
    link.href = href
    link.dataset.flowdashFont = href
    document.head.appendChild(link)
  }
  sync()
  model.on("href", sync)
  return document.createElement("span")
}
