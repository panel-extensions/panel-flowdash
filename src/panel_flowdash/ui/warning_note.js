let counter = 0
// The close function of the note open now, so that opening another closes it.
let current = null

function render({ model, el }) {
  const id = `fd-warning-detail-${++counter}`
  const button = document.createElement("button")
  button.type = "button"
  button.className = "note"
  const icon = document.createElement("span")
  icon.className = "mi"
  icon.setAttribute("aria-hidden", "true")
  const label = document.createElement("span")
  label.className = "label"
  button.append(icon, label)
  const detail = document.createElement("div")
  detail.id = id
  detail.className = "detail"
  detail.setAttribute("role", "tooltip")
  detail.setAttribute("popover", "manual")
  el.append(button, detail)

  let pinned = false
  let hovered = false
  let focused = false

  function place() {
    const rect = button.getBoundingClientRect()
    const width = detail.offsetWidth
    const left = Math.max(8, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 8))
    let top = rect.bottom + 6
    if (top + detail.offsetHeight > window.innerHeight - 8) {
      top = Math.max(8, rect.top - detail.offsetHeight - 6)
    }
    detail.style.left = `${left}px`
    detail.style.top = `${top}px`
  }

  function escape(event) {
    if (event.key === "Escape" && detail.matches(":popover-open")) {
      event.stopPropagation()
      close()
    }
  }

  function update() {
    const open = Boolean(model.detail) && (pinned || hovered || focused)
    button.setAttribute("aria-expanded", open ? "true" : "false")
    if (open === detail.matches(":popover-open")) {
      if (open) { place() }
      return
    }
    if (open) {
      if (current && current !== close) { current() }
      current = close
      detail.showPopover()
      place()
      document.addEventListener("keydown", escape, true)
    } else {
      if (current === close) { current = null }
      detail.hidePopover()
      document.removeEventListener("keydown", escape, true)
    }
  }

  function close() {
    pinned = hovered = focused = false
    update()
  }

  function sync() {
    icon.textContent = model.icon || "warning"
    label.textContent = model.label
    detail.textContent = model.detail
    button.setAttribute("aria-label", `Warning: ${model.label}`)
    if (model.detail) {
      button.setAttribute("aria-describedby", id)
    } else {
      button.removeAttribute("aria-describedby")
    }
    update()
  }

  button.addEventListener("click", (event) => {
    event.stopPropagation()
    // Safari does not focus a button on click.
    button.focus({preventScroll: true})
    // The first click keeps a note open that hover or focus opened, the second closes it.
    if (pinned) {
      pinned = hovered = focused = false
    } else {
      pinned = true
    }
    update()
  })
  button.addEventListener("pointerenter", (event) => {
    if (event.pointerType === "mouse") { hovered = true; update() }
  })
  button.addEventListener("pointerleave", (event) => {
    if (event.pointerType === "mouse") { hovered = false; update() }
  })
  button.addEventListener("focus", () => {
    if (button.matches(":focus-visible")) { focused = true; update() }
  })
  button.addEventListener("blur", () => { focused = false; update() })
  function outside(event) {
    if (!event.composedPath().includes(el)) { close() }
  }
  function moved() {
    if (detail.matches(":popover-open")) { close() }
  }
  document.addEventListener("pointerdown", outside, true)
  window.addEventListener("scroll", moved, true)
  window.addEventListener("resize", moved)
  model.on("remove", () => {
    if (current === close) { current = null }
    document.removeEventListener("keydown", escape, true)
    document.removeEventListener("pointerdown", outside, true)
    window.removeEventListener("scroll", moved, true)
    window.removeEventListener("resize", moved)
  })

  sync()
  model.on(["label", "detail", "icon"], sync)
}
export default { render }
