function focused() {
  let node = document.activeElement
  while (node?.shadowRoot?.activeElement) node = node.shadowRoot.activeElement
  return node
}

export function render({ el, model }) {
  // Keep the same child in the top layer on a phone. A second Drawer would
  // have to unmount the host's view each time the viewport crosses the breakpoint.
  const dialog = document.createElement("dialog")
  const header = document.createElement("header")
  const title = document.createElement("h2")
  const close = document.createElement("button")
  close.type = "button"
  close.setAttribute("aria-label", "Close inspector")
  close.textContent = "×"
  close.onclick = () => model.send_msg("close")
  header.append(title, close)
  const body = document.createElement("div")
  body.className = "body"
  body.append(model.get_child("body"))
  dialog.append(header, body)
  el.append(dialog)
  const label = () => {
    title.textContent = model.title
    dialog.setAttribute("aria-label", model.title)
  }
  model.on("title", label)
  label()

  dialog.addEventListener("cancel", event => {
    event.preventDefault()
    model.send_msg("close")
  })
  dialog.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault()
      event.stopPropagation()
      model.send_msg("close")
    }
  })

  let split, gutter, previous
  const sync = () => {
    if (!split) return
    const wide = split.clientWidth >= 800
    split.classList.toggle("fd-divided", model.opened && wide)
    if (!model.opened) {
      if (!dialog.open) return
      const restore = dialog.matches(":focus-within") || gutter.matches(":focus")
      dialog.close()
      if (restore && previous?.isConnected) previous.focus({ preventScroll: true })
      previous = null
      return
    }
    const modal = !wide
    if (dialog.open && dialog.matches(":modal") === modal) return
    const active = focused()
    const keep = dialog.matches(":focus-within")
    if (!dialog.open) previous = active
    else dialog.close()
    dialog.setAttribute("aria-modal", String(modal))
    if (modal) dialog.showModal()
    else dialog.show()
    if (keep || (wide && active?.matches("textarea, input"))) {
      active.focus({ preventScroll: true })
    } else close.focus({ preventScroll: true })
  }
  const keepFocus = event => event.preventDefault()
  const resize = event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return
    event.preventDefault()
    event.stopPropagation()
    const current = Number(gutter.getAttribute("aria-valuenow"))
    model.send_msg(current + (event.key === "ArrowLeft" ? -5 : 5))
  }
  const observer = new ResizeObserver(() => {
    sync()
    const width = split.clientWidth
    const left = split.firstElementChild.clientWidth + gutter.clientWidth / 2
    if (width) gutter.setAttribute("aria-valuenow", Math.round(100 * left / width))
  })
  model.on("opened", sync)
  model.on("after_layout", () => {
    if (split) return
    split = el.getRootNode().host.closest(".split")
    gutter = split.querySelector(".gutter")
    gutter.tabIndex = 0
    gutter.setAttribute("role", "separator")
    gutter.setAttribute("aria-label", "Resize chat")
    gutter.setAttribute("aria-orientation", "vertical")
    gutter.addEventListener("mousedown", keepFocus)
    gutter.addEventListener("keydown", resize)
    observer.observe(split)
    observer.observe(split.firstElementChild)
    sync()
  })
  model.on("remove", () => {
    observer.disconnect()
    gutter?.removeEventListener("mousedown", keepFocus)
    gutter?.removeEventListener("keydown", resize)
    dialog.close()
  })
}
