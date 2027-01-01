import {deepFind} from "./_dom.js"

export function render({ model }) {
  const focusInput = () => {
    if (!model.active) { return }
    requestAnimationFrame(() => {
      const bar = deepFind(document, ".fd-report-insert-bar")
      const field = bar && deepFind(bar.shadowRoot ?? bar, ".fd-insert-ask-input")
      const input = field && deepFind(field.shadowRoot ?? field, "input")
      if (input) { input.focus() }
    })
  }
  const onKey = (event) => {
    if (!model.active || event.key !== "Escape") { return }
    const path = event.composedPath()
    if (path.some((el) => el.classList?.contains("MuiMenu-root")
        || el.classList?.contains("MuiPopover-root")
        || el.classList?.contains("pa-model-menu"))) {
      return
    }
    if (path.some((el) => el.classList?.contains("fd-report-insert-bar"))) {
      event.preventDefault()
      event.stopPropagation()
      model.send_msg({ cancel: true })
    }
  }
  document.addEventListener("keydown", onKey, true)
  model.on("active", focusInput)
  model.on("remove", () => document.removeEventListener("keydown", onKey, true))
  focusInput()
}
