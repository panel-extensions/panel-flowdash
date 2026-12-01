export function render({ model }) {
  const query = window.matchMedia(`(max-width: ${model.breakpoint - 0.05}px)`)
  const sync = () => {
    if (model.phone !== query.matches) { model.phone = query.matches }
  }
  sync()
  query.addEventListener("change", sync)
  model.on("remove", () => query.removeEventListener("change", sync))
}
