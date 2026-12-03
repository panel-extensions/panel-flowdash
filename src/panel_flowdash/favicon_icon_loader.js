const RELS = { favicon: "icon", apple_touch_icon: "apple-touch-icon" }

export function render({ model }) {
  for (const [name, rel] of Object.entries(RELS)) {
    model.on(name, () => {
      const href = model[name]
      const links = document.head.querySelectorAll(`link[rel="${rel}"]`)
      if (!href) {
        links.forEach((link) => link.remove())
        return
      }
      if (links.length === 0) {
        const link = document.createElement("link")
        link.rel = rel
        link.href = href
        document.head.appendChild(link)
        return
      }
      // Browsers only notice a new icon when its link changes, not its href alone.
      links.forEach((link) => {
        const fresh = link.cloneNode()
        fresh.href = href
        link.replaceWith(fresh)
      })
    })
  }
  return document.createElement("span")
}
