export function render({ model }) {
  // A copy asked from the server, e.g. by a menu item, right after the click that asked for it.
  model.on("msg:custom", () => navigator.clipboard?.writeText(model.text).catch(() => {}))
}
