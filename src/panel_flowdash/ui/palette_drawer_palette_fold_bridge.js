// Looked up in Bokeh's view tree, which is far cheaper than walking every shadow root
// on the page while relabelling.
function findHosts(view, cls) {
  return [...view.owner.query((v) => v.model.css_classes?.includes(cls) ?? false)].map((v) => v.el)
}

// The one on screen where a part was rendered more than once, e.g. in the phone's sheet.
function findHost(view, cls) {
  const hosts = findHosts(view, cls)
  return hosts.find((el) => el.isConnected && el.getClientRects().length) ?? hosts.find((el) => el.isConnected) ?? null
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

export function render({ model, el, view }) {
  const host = (part) => findHost(view, `fd-palette-${part}-${model.uid}`)
  const button = (part) => host(part)?.shadowRoot?.querySelector("button") ?? null

  const buttons = (part) => findHosts(view, `fd-palette-${part}-${model.uid}`)
    .filter((el) => el.isConnected).map((el) => el.shadowRoot?.querySelector("button")).filter(Boolean)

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

  // Labelled once the buttons are on the page, and again whenever they are rendered
  // anew inside their hosts. Hosts made anew, e.g. when the palette moves back from
  // the phone's sheet, bump label_count.
  let labelling = null
  const observer = new MutationObserver(() => label())
  const relabel = (started = performance.now()) => {
    cancelAnimationFrame(labelling)
    if (label()) {
      observer.disconnect()
      for (const part of ["fold", "unfold"]) {
        for (const el of findHosts(view, `fd-palette-${part}-${model.uid}`)) {
          if (el.isConnected && el.shadowRoot) {
            observer.observe(el.shadowRoot, { childList: true, subtree: true })
          }
        }
      }
    } else if (performance.now() - started < 5000) {
      labelling = requestAnimationFrame(() => relabel(started))
    }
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
    cancelAnimationFrame(labelling)
    observer.disconnect()
    cancelAnimationFrame(focusing)
    document.removeEventListener("keydown", onKey)
  })
  relabel()
}
