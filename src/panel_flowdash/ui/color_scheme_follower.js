export function render({ model, data }) {
  const KEY = data.esm_constants.key
  try {
    const stored = window.localStorage.getItem(KEY)
    if (stored === "light" || stored === "dark") { model.choice = stored }
  } catch (e) {}
  const query = window.matchMedia("(prefers-color-scheme: dark)")
  model.system_dark = query.matches
  const onChange = (event) => { model.system_dark = event.matches }
  query.addEventListener("change", onChange)
  model.on("choice", () => {
    if (model.choice == null) { return }
    try { window.localStorage.setItem(KEY, model.choice) } catch (e) {}
  })
  model.on("remove", () => query.removeEventListener("change", onChange))
}
