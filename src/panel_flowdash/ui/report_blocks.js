export function find(root, selector) {
  const found = root.querySelector(selector)
  if (found) { return found }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      const inner = find(el.shadowRoot, selector)
      if (inner) { return inner }
    }
  }
  return null
}

function orderOf(el) {
  const value = parseInt(getComputedStyle(el).order, 10)
  return Number.isNaN(value) ? 0 : value
}
export function orderedBlocks(listClass, blockClass) {
  const list = find(document, `.${listClass}`)
  const root = list?.shadowRoot
  return root
    ? [...root.children]
        .filter((el) => el.classList.contains(blockClass))
        .sort((a, b) => orderOf(a) - orderOf(b))
    : []
}
