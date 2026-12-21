function editorsUnder(root, found = []) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains("ace_editor") && el.env && el.env.editor) found.push(el.env.editor)
    if (el.shadowRoot) editorsUnder(el.shadowRoot, found)
  }
  return found
}

function siblings(el) {
  // Material layouts wrap each child, so climb to the spec field's own column
  // and look no further: another field's editor is never this one's.
  let node = el.getRootNode().host
  while (node) {
    if (node.classList && node.classList.contains("fd-spec-text")) {
      return node.shadowRoot ? editorsUnder(node.shadowRoot) : []
    }
    const root = node.parentNode
    node = root && (root.host || root)
    if (node && node.nodeType === 9) break
  }
  return []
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
