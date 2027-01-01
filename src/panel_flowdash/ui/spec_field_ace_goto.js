import {editorsUnder} from "./code_field_ace_tools.js"

function siblings(el) {
  const host = el.getRootNode().host
  const root = host && host.parentNode
  return root && root.querySelectorAll ? editorsUnder(root).map(([, editor]) => editor) : []
}

function goto(el, model, tries = 0) {
  const editor = siblings(el).find((e) => e.container.offsetParent !== null)
  if (!editor) {
    if (tries < 25) setTimeout(() => goto(el, model, tries + 1), 100)
    return
  }
  const row = model.goto.row || 0
  editor.resize(true)
  editor.scrollToLine(row, true, false, () => {})
  editor.gotoLine(row + 1, 0, false)
  editor.focus()
}

export function render({ el, model }) {
  el.style.display = "none"
  model.on("goto", () => setTimeout(() => goto(el, model), 50))
}
