// Search each tree with native selectors before descending into its open shadow roots.
export function* shadowRoots(root = document) {
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      yield el.shadowRoot
      yield* shadowRoots(el.shadowRoot)
    }
  }
}

export function deepFind(root, selector) {
  if (!root) return null
  if (root.shadowRoot) {
    const inside = deepFind(root.shadowRoot, selector)
    if (inside) return inside
  }
  const hit = root.querySelector(selector)
  if (hit) return hit
  for (const shadow of shadowRoots(root)) {
    const inner = shadow.querySelector(selector)
    if (inner) return inner
  }
  return null
}

// Focus and drag targets need document order, interleaving shadow content with
// light DOM siblings. Stop at the first match when the visitor returns true.
export function walk(root, visit, observer) {
  observer?.observe(root, {childList: true, subtree: true})
  for (const el of root.querySelectorAll("*")) {
    if (visit(el)) return el
    if (el.shadowRoot) {
      const hit = walk(el.shadowRoot, visit, observer)
      if (hit) return hit
    }
  }
  return null
}

export function deepFindAll(root, match, observer) {
  const found = []
  if (!root) return found
  const test = typeof match === "string" ? el => el.matches(match) : match
  walk(root, el => { if (test(el)) found.push(el) }, observer)
  return found
}

export function deepActive() {
  let node = document.activeElement
  while (node?.shadowRoot?.activeElement) node = node.shadowRoot.activeElement
  return node
}

export function closestShadow(node, match) {
  for (; node; node = node.parentNode || node.host) {
    if (node.nodeType === 1 && match(node)) return node
  }
  return null
}

export function withinShadow(node, ancestor) {
  return closestShadow(node, el => el === ancestor) !== null
}
