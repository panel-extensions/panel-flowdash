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

  dialog.addEventListener("click", event => {
    if (event.target !== dialog || !dialog.matches(":modal")) return
    const { left, right, top, bottom } = dialog.getBoundingClientRect()
    const { clientX: x, clientY: y } = event
    if (x < left || x > right || y < top || y > bottom) model.send_msg("close")
  })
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
    if (!gutter) return
    if (!model.opened) {
      split.classList.remove("fd-divided")
      if (!dialog.open) return
      const restore = dialog.matches(":focus-within") || gutter.matches(":focus")
      dialog.close()
      if (restore && previous?.isConnected) previous.focus({ preventScroll: true })
      previous = null
      return
    }
    if (!split.clientWidth) return
    const wide = split.clientWidth >= 800
    split.classList.toggle("fd-divided", wide)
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
      active?.focus({ preventScroll: true })
    } else close.focus({ preventScroll: true })
  }
  const keepFocus = event => event.preventDefault()
  const resize = event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return
    event.preventDefault()
    event.stopPropagation()
    const current = Number(gutter.getAttribute("aria-valuenow") ?? NaN)
    if (!Number.isFinite(current)) return
    model.send_msg(current + (event.key === "ArrowLeft" ? -5 : 5))
  }
  const observer = new ResizeObserver(() => {
    sync()
    const width = split.clientWidth
    if (!width || !split.classList.contains("fd-divided")) {
      gutter.removeAttribute("aria-valuenow")
      return
    }
    const left = split.firstElementChild.clientWidth + gutter.clientWidth / 2
    gutter.setAttribute("aria-valuenow", Math.round(100 * left / width))
  })
  model.on("opened", sync)
  model.on("_revision", () => {
    if (!dialog.open) return
    // A replacement can remove the focused control before the new view mounts.
    const active = focused()
    if (!dialog.matches(":focus-within") && active && active !== document.body) {
      previous = active
      if (!dialog.matches(":modal") && active.matches("textarea, input")) return
    }
    close.focus({ preventScroll: true })
  })
  model.on("after_layout", () => {
    if (gutter) return
    split = el.getRootNode().host?.closest(".split")
    gutter = split?.querySelector(".gutter")
    if (!gutter) return
    gutter.tabIndex = 0
    gutter.setAttribute("role", "separator")
    gutter.setAttribute("aria-label", "Resize chat")
    gutter.setAttribute("aria-orientation", "vertical")
    gutter.setAttribute("aria-valuemin", "10")
    gutter.setAttribute("aria-valuemax", "90")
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
