// A select's menu opens in a popover outside the sidebar.
const POPUPS = ["MuiPopover-root", "MuiPopper-root", "MuiModal-root"]

const find = (root, selector, found = []) => {
  for (const node of root.querySelectorAll("*")) {
    if (node.matches(selector)) { found.push(node) }
    if (node.shadowRoot) { find(node.shadowRoot, selector, found) }
  }
  return found
}

export function render({ model, el }) {
  const query = window.matchMedia(`(max-width: ${model.breakpoint - 0.05}px)`)
  const sync = () => {
    if (model.phone !== query.matches) { model.phone = query.matches }
  }
  // The toggle the sidebar shows once it has re-rendered: Hide while open, Show while not.
  const focusToggle = (tries = 30) => {
    const row = el.getRootNode().host?.getRootNode() ?? document
    const selector = `button[aria-expanded="${model.open}"]`
    const button = [...row.querySelectorAll(`.${model.area}`)]
      .flatMap((area) => find(area.shadowRoot ?? area, selector))
      .find((node) => node.getClientRects().length > 0)
    if (button) { button.focus() } else if (tries > 0) {
      requestAnimationFrame(() => focusToggle(tries - 1))
    }
  }
  const within = (event, classes) => event.composedPath().some(
    (node) => node.classList && classes.some((name) => node.classList.contains(name))
  )
  const dismiss = (event, inside) => {
    if (!model.open || !query.matches || within(event, inside)) { return false }
    model.open = false
    return true
  }
  // An autocomplete's list is open while its combobox says so. Seen before
  // MUI handles the key, which closes the list and prevents the default.
  let listOpen = false
  const onKeyDown = (event) => {
    listOpen = event.key === "Escape" && event.composedPath().some(
      (node) => node.matches?.('[role="combobox"][aria-expanded="true"]')
    )
  }
  // Escape from inside the sidebar closes it too, but not when it closes a menu or a list.
  const onKey = (event) => {
    if (event.key !== "Escape" || event.defaultPrevented || listOpen) { return }
    // The round trip re-renders the sidebar before the Show toggle appears.
    if (dismiss(event, POPUPS)) { focusToggle(120) }
  }
  const onTap = (event) => dismiss(event, [model.area, ...POPUPS])
  model.on("msg:custom", (msg) => { if (msg.focus) { focusToggle() } })
  sync()
  query.addEventListener("change", sync)
  document.addEventListener("keydown", onKeyDown, true)
  document.addEventListener("keydown", onKey)
  document.addEventListener("pointerdown", onTap)
  model.on("remove", () => {
    query.removeEventListener("change", sync)
    document.removeEventListener("keydown", onKeyDown, true)
    document.removeEventListener("keydown", onKey)
    document.removeEventListener("pointerdown", onTap)
  })
}
