function findInput(root) {
  if (!root) {
    return null
  }
  const input = root.querySelector("input")
  if (input) {
    return input
  }
  for (const node of root.querySelectorAll("*")) {
    const found = node.shadowRoot && findInput(node.shadowRoot)
    if (found) {
      return found
    }
  }
  return null
}

function editable(target) {
  const tag = target?.tagName
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!target?.isContentEditable
}

export function render({model, el}) {
  const child = model.get_child("search")
  el.append(child)
  const onKey = (event) => {
    const target = event.composedPath()[0]
    const input = findInput(child.shadowRoot || child)
    if (event.key === "Escape" && input && target === input) {
      // Cleared like typing would, so the empty value follows the keystrokes
      // still on their way to the server instead of racing them.
      const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set
      setValue.call(input, "")
      input.dispatchEvent(new Event("input", {bubbles: true}))
      input.blur()
      return
    }
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || editable(target)) {
      return
    }
    // A hidden palette (e.g. in dashboard mode) must not take the key.
    if (!input || !el.getClientRects().length) {
      return
    }
    event.preventDefault()
    input.focus()
  }
  document.addEventListener("keydown", onKey)
  model.on("remove", () => document.removeEventListener("keydown", onKey))
}
