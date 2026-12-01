function findHosts(root, cls, found = []) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList?.contains(cls)) { found.push(el) }
    if (el.shadowRoot) { findHosts(el.shadowRoot, cls, found) }
  }
  return found
}

// The one on screen where a part was rendered more than once, e.g. in the phone's sheet.
function findHost(root, cls) {
  const hosts = findHosts(root, cls)
  return hosts.find((el) => el.getClientRects().length) ?? hosts[0] ?? null
}

function findInput(root) {
  if (!root) { return null }
  const input = root.querySelector("input")
  if (input) { return input }
  for (const el of root.querySelectorAll("*")) {
    const found = el.shadowRoot && findInput(el.shadowRoot)
    if (found) { return found }
  }
  return null
}

function editable(target) {
  const tag = target?.tagName
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!target?.isContentEditable
}

export function render({ model, el }) {
  const host = (part) => findHost(document, `fd-palette-${part}-${model.uid}`)
  const button = (part) => host(part)?.shadowRoot?.querySelector("button") ?? null

  const buttons = (part) => findHosts(document, `fd-palette-${part}-${model.uid}`)
    .map((el) => el.shadowRoot?.querySelector("button")).filter(Boolean)

  const label = () => {
    const region = host("region")
    const fold = buttons("fold")
    const unfold = buttons("unfold")
    if (!region || !fold.length || !unfold.length) { return false }
    region.id = `fd-component-palette-${model.uid}`
    region.setAttribute("role", "region")
    region.setAttribute("aria-label", "Components")
    for (const b of [...fold, ...unfold]) {
      b.setAttribute("aria-expanded", String(!model.collapsed))
      if ("ariaControlsElements" in b) {
        b.ariaControlsElements = [region]
      } else {
        b.setAttribute("aria-controls", region.id)
      }
    }
    return true
  }

  // Labelled for a few seconds after each change, as the buttons can be rendered
  // anew after they were first found, e.g. when the palette moves back from the
  // phone's sheet.
  let labelling = null
  const relabel = () => {
    clearInterval(labelling)
    const started = performance.now()
    label()
    labelling = setInterval(() => {
      const elapsed = performance.now() - started
      if ((label() && elapsed > 3000) || elapsed > 20000) { clearInterval(labelling) }
    }, 100)
  }

  let focusing = null
  const focus = (target, started = performance.now()) => {
    cancelAnimationFrame(focusing)
    const node = target === "search"
      ? findInput(host("search")?.shadowRoot)
      : button("unfold")
    if (node && node.getClientRects().length) {
      node.focus()
      return
    }
    if (performance.now() - started < 5000) {
      focusing = requestAnimationFrame(() => focus(target, started))
    }
  }

  const onKey = (event) => {
    if (event.key !== "/" || !model.collapsed || event.ctrlKey || event.metaKey || event.altKey) {
      return
    }
    // Only where the folded palette is on screen, e.g. not in the Layout tab.
    if (editable(event.composedPath()[0]) || !el.getClientRects().length) { return }
    event.preventDefault()
    model.send_msg({ type: "open" })
  }

  model.on("collapsed", () => relabel())
  model.on("label_count", () => relabel())
  model.on("focus_count", () => {
    relabel()
    if (model.focus_target) { focus(model.focus_target) }
  })
  document.addEventListener("keydown", onKey)
  model.on("remove", () => {
    clearInterval(labelling)
    cancelAnimationFrame(focusing)
    document.removeEventListener("keydown", onKey)
  })
  relabel()
}
