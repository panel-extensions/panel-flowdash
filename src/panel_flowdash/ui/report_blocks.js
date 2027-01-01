import {deepFind} from "./_dom.js"

function orderOf(el) {
  const value = parseInt(getComputedStyle(el).order, 10)
  return Number.isNaN(value) ? 0 : value
}
export function orderedBlocks(listClass, blockClass) {
  const list = deepFind(document, `.${listClass}`)
  const root = list?.shadowRoot
  return root
    ? [...root.children]
        .filter((el) => el.classList.contains(blockClass))
        .sort((a, b) => orderOf(a) - orderOf(b))
    : []
}
