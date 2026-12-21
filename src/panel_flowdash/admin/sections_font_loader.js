const FONT_ORIGIN = "https://fonts.googleapis.com"

const fontUrl = (href) => {
  try {
    const parsed = new URL(href)
    return parsed.origin === FONT_ORIGIN ? parsed.href : null
  } catch {
    return null
  }
}

export function render({ model }) {
  const sync = () => {
    const href = model.href ? fontUrl(model.href) : null
    if (!href) return
    const loaded = [...document.head.querySelectorAll("link[data-flowdash-font]")]
    if (loaded.some((link) => link.dataset.flowdashFont === href)) return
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
