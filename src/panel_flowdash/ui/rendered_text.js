export function render({ model, el }) {
  const view = document.createElement("div")
  view.className = "fd-text-view"
  el.append(view)
  const show = () => {
    if (model.html) {
      view.innerHTML = model.html
    } else {
      view.innerHTML = ""
      const empty = document.createElement("p")
      empty.className = "fd-text-empty"
      empty.textContent = model.editable ? model.placeholder : ""
      view.append(empty)
    }
    view.classList.toggle("fd-text-editable", model.editable)
    if (model.editable) {
      view.tabIndex = 0
      view.setAttribute("role", "button")
      view.setAttribute("aria-label", model.label)
    } else {
      view.removeAttribute("tabindex")
      view.removeAttribute("role")
      view.removeAttribute("aria-label")
    }
  }
  const open = () => { if (model.editable) { model.send_msg({ open: true }) } }
  // A press and release in place, rather than a click: a tile grid that
  // drags its tiles swallows the click that follows a press on a tile.
  let press = null
  view.addEventListener("pointerdown", (event) => {
    press = event.button === 0 ? { x: event.clientX, y: event.clientY } : null
  })
  view.addEventListener("pointerup", (event) => {
    const start = press
    press = null
    if (start == null || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) { return }
    if (event.target.closest && event.target.closest("a")) { return }
    const selection = view.getRootNode().getSelection?.() ?? window.getSelection()
    if (selection && !selection.isCollapsed && view.contains(selection.anchorNode)) { return }
    open()
  })
  view.addEventListener("keydown", (event) => {
    if (event.target === view && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault()
      open()
    }
  })
  model.on(["html", "placeholder", "editable", "label"], show)
  model.on("headings", () => view.setAttribute("data-headings", model.headings))
  view.setAttribute("data-headings", model.headings)
  show()
}
