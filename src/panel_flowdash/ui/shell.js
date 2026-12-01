export function render({ model }) {
  const registry = (window.__fdRailMenuObservers = window.__fdRailMenuObservers || new Map())
  const id = model.observer_id
  const previous = registry.get(id)
  if (previous) previous()

  // Native <button> synthesises a click event for Enter and Space, so a single
  // capture-phase click listener covers mouse, touch and keyboard activation once.
  const notify = (event) => {
    const path = event.composedPath ? event.composedPath() : []
    const btn = path.find(
      (el) =>
        el instanceof HTMLElement &&
        el.tagName === "BUTTON" &&
        el.getAttribute("aria-haspopup") === "menu"
    )
    if (!btn || btn.getAttribute("aria-expanded") === "true") return
    const host = path.find(
      (el) =>
        el instanceof HTMLElement &&
        [...el.classList].some((c) => c.startsWith("fd-rail-menu-"))
    )
    if (!host) return
    const cls = [...host.classList].find((c) => c.startsWith("fd-rail-menu-"))
    if (cls) model.send_msg({ type: "opened", key: cls.slice("fd-rail-menu-".length) })
  }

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

  document.addEventListener("click", notify, true)
  mql.addEventListener("change", syncNarrow)
  model.on("msg:custom", onMsg)

  let active = true
  const cleanup = () => {
    if (!active) return
    active = false
    document.removeEventListener("click", notify, true)
    mql.removeEventListener("change", syncNarrow)
    model.off("msg:custom", onMsg)
    model.off("remove", cleanup)
    if (registry.get(id) === cleanup) registry.delete(id)
  }
  registry.set(id, cleanup)
  model.on("remove", cleanup)
}
