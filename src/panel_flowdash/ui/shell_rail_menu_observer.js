export function render({ model }) {
  const registry = (window.__fdRailMenuObservers = window.__fdRailMenuObservers || new Map())
  const id = model.observer_id
  const previous = registry.get(id)
  if (previous) previous()

  const mql = window.matchMedia(`(max-width: ${model.breakpoint - 0.05}px)`)
  const syncNarrow = () => {
    if (model.narrow !== mql.matches) model.narrow = mql.matches
  }
  syncNarrow()

  const onMsg = (msg) => {
    if (msg && msg.type === "open_url" && typeof msg.url === "string") {
      window.open(msg.url, "_blank", "noopener,noreferrer")
    }
  }

  mql.addEventListener("change", syncNarrow)
  model.on("msg:custom", onMsg)

  let active = true
  const cleanup = () => {
    if (!active) return
    active = false
    mql.removeEventListener("change", syncNarrow)
    model.off("msg:custom", onMsg)
    model.off("remove", cleanup)
    if (registry.get(id) === cleanup) registry.delete(id)
  }
  registry.set(id, cleanup)
  model.on("remove", cleanup)
}
