function editorsUnder(root, found = []) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains("ace_editor") && el.env && el.env.editor) {
      found.push([root.host, el.env.editor])
    }
    if (el.shadowRoot) editorsUnder(el.shadowRoot, found)
  }
  return found
}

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
