const ICONS = {
  back: "M20 11H7.83l5.59-5.59L12 4l-8 8 8 8 1.41-1.41L7.83 13H20z",
  close: "M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z",
}
const OVERLAY_WIDTH = 460
// Narrower than this beside a docked panel, the overlay opens from the window's edge instead.
const OVERLAY_MIN = 360

// Finds the first element with *cls* in the document or any shadow root.
function findDeep(cls) {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    const found = roots[i].querySelector(`.${cls}`)
    if (found) return found
    for (const node of roots[i].querySelectorAll("*")) {
      if (node.shadowRoot) roots.push(node.shadowRoot)
    }
  }
  return null
}

function focused() {
  let node = document.activeElement
  while (node?.shadowRoot?.activeElement) node = node.shadowRoot.activeElement
  return node
}

// One control closes it: a back arrow at the start of a phone's sheet, a cross elsewhere.
function closeButton() {
  const button = document.createElement("button")
  button.type = "button"
  button.className = "close"
  button.setAttribute("aria-label", "Close inspector")
  button.innerHTML = Object.entries(ICONS).map(
    ([name, path]) => `<svg class="${name}" viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`
  ).join("")
  return button
}

export function render({ el, model }) {
  // One dialog for every placement, so the view inside is never unmounted
  // when the window crosses a breakpoint.
  const dialog = document.createElement("dialog")
  const header = document.createElement("header")
  const titles = document.createElement("div")
  titles.className = "titles"
  const caption = document.createElement("p")
  caption.className = "caption"
  const title = document.createElement("h2")
  titles.append(caption, title)
  const wide = document.createElement("div")
  wide.className = "actions wide"
  wide.append(model.get_child("actions"))
  const compact = document.createElement("div")
  compact.className = "actions compact"
  compact.append(model.get_child("compact_actions"))
  const close = closeButton()
  header.append(titles, wide, compact, close)
  const body = document.createElement("div")
  body.className = "body"
  body.append(model.get_child("body"))
  dialog.append(header, body)
  el.append(dialog)

  const dismiss = () => model.send_msg("close")
  close.onclick = dismiss
  const label = () => {
    title.textContent = model.title
    caption.textContent = model.caption
    caption.hidden = !model.caption
    dialog.setAttribute("aria-label", model.title)
    dialog.classList.toggle("headless", model.headless)
    dialog.classList.toggle("edge", model.anchor === "edge")
    dialog.style.setProperty("--fd-sheet-height", model.sheet_height)
  }
  model.on(["title", "caption", "headless", "sheet_height", "anchor"], label)
  label()

  dialog.addEventListener("click", event => {
    if (event.target !== dialog || !dialog.matches(":modal")) return
    const { left, right, top, bottom } = dialog.getBoundingClientRect()
    const { clientX: x, clientY: y } = event
    if (x < left || x > right || y < top || y > bottom) dismiss()
  })
  // A modal dialog gets the close requests: Escape, and a phone's Back.
  dialog.addEventListener("cancel", event => {
    event.preventDefault()
    dismiss()
  })
  dialog.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault()
      event.stopPropagation()
      dismiss()
    }
  })

  let split = null
  let gutter = null
  let beside = null
  const besidePanel = () => {
    if (!model.beside) return null
    if (!beside?.isConnected) {
      beside = findDeep(model.beside)
      // Opening, closing or dragging the panel changes the page's region.
      if (beside) observer.observe(beside)
    }
    return beside
  }
  // The element laying out the slot's host: the docked panel for a dock anchor.
  const region = () => el.getRootNode().host?.getRootNode()?.host ?? null
  const place = () => {
    if (model.docked) return "docked"
    if (window.innerWidth < model.compact_below) return "sheet"
    let room = 0
    if (model.anchor === "split") room = split?.clientWidth ?? 0
    else if (model.anchor === "edge") {
      const host = el.getRootNode().host
      // A panel docked beside the page, such as Ask, takes its width from the page's region.
      const panel = besidePanel()
      const start = Math.max(
        0, host?.getBoundingClientRect().left ?? 0, panel?.getBoundingClientRect().right ?? 0
      )
      room = window.innerWidth - start
    }
    return room >= model.column_from ? "column" : "overlay"
  }
  const position = placement => {
    dialog.style.left = dialog.style.right = dialog.style.width = ""
    if (placement !== "overlay") return
    const width = window.innerWidth
    const box = model.anchor === "dock" ? region()?.getBoundingClientRect() : null
    if (box?.width) {
      const leftRoom = box.left
      const rightRoom = width - box.right
      if (rightRoom >= leftRoom && rightRoom >= OVERLAY_MIN) {
        dialog.style.left = `${box.right}px`
        dialog.style.width = `${Math.min(OVERLAY_WIDTH, rightRoom)}px`
        return
      }
      if (leftRoom >= OVERLAY_MIN) {
        dialog.style.right = `${width - box.left}px`
        dialog.style.width = `${Math.min(OVERLAY_WIDTH, leftRoom)}px`
        return
      }
    }
    dialog.style.right = "0px"
  }

  let previous = null
  const shut = () => {
    split?.classList.remove("fd-divided")
    if (!dialog.open) return
    const restore = dialog.matches(":focus-within") || gutter?.matches(":focus")
    dialog.close()
    delete dialog.dataset.placement
    if (restore && previous?.isConnected) previous.focus({ preventScroll: true })
    previous = null
  }
  const sync = () => {
    if (!model.opened) {
      shut()
      return
    }
    if (!model.docked && model.anchor === "split" && !split) return
    const placement = place()
    if (model.placement !== placement) model.placement = placement
    split?.classList.toggle("fd-divided", placement === "column")
    position(placement)
    const modal = placement === "overlay" || placement === "sheet"
    const same = dialog.open && dialog.matches(":modal") === modal
    dialog.dataset.placement = placement
    const active = focused()
    if (same) return
    const keep = dialog.matches(":focus-within")
    if (!dialog.open) previous = active
    else dialog.close()
    dialog.setAttribute("aria-modal", String(modal))
    if (modal) dialog.showModal()
    else dialog.show()
    if (keep || (!modal && active?.matches("textarea, input"))) {
      active?.focus({ preventScroll: true })
    } else if (model.docked) {
      // A docked sheet follows a tap on the page; the page keeps the focus.
      if (active && active !== document.body) active.focus({ preventScroll: true })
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
    if (!gutter) return
    const width = split.clientWidth
    if (!width || !split.classList.contains("fd-divided")) {
      gutter.removeAttribute("aria-valuenow")
      return
    }
    const left = split.firstElementChild.clientWidth + gutter.clientWidth / 2
    gutter.setAttribute("aria-valuenow", Math.round(100 * left / width))
  })
  const onWindow = () => sync()
  window.addEventListener("resize", onWindow)
  model.on(["opened", "docked", "anchor"], sync)
  model.on("_revision", () => {
    if (!dialog.open || model.docked) return
    // A replacement can remove the focused control before the new view mounts.
    const active = focused()
    if (!dialog.matches(":focus-within") && active && active !== document.body) {
      previous = active
      if (!dialog.matches(":modal") && active.matches("textarea, input")) return
    }
    close.focus({ preventScroll: true })
  })
  model.on("after_layout", () => {
    if (model.docked || model.anchor !== "split" || gutter) {
      sync()
      return
    }
    split = el.getRootNode().host?.closest(".split") ?? null
    gutter = split?.querySelector(".gutter") ?? null
    if (!gutter) {
      split = null
      return
    }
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
    window.removeEventListener("resize", onWindow)
    gutter?.removeEventListener("mousedown", keepFocus)
    gutter?.removeEventListener("keydown", resize)
    dialog.close()
  })
}
