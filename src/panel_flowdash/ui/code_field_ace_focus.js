import {editorsUnder} from "./code_field_ace_tools.js"

function focus(model, tries = 0) {
  const target = editorsUnder(document).find(
    ([host]) => host && host.classList.contains(model.focus_class) && host.getClientRects().length
  )
  if (target) {
    target[1].navigateFileEnd()
    target[1].focus()
  } else if (tries < 150) {
    setTimeout(() => focus(model, tries + 1), 100)
  }
}

export function render({ el, model }) {
  el.style.display = "none"
  model.on("focus", () => focus(model))
}
