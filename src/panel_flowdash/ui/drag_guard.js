const CLICK_SLOP = 4
const GRID_BACKGROUND = [
  ".muuri-grid:not(.muuri-no-handles) > .muuri-grid-item",
  ".muuri-grid:not(.muuri-no-handles)",
  ".tile-grid:has(.muuri-grid:not(.muuri-no-handles))",
].join(", ")

function editable(node) {
  const tag = node?.tagName
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!node?.isContentEditable
}

function startsDrag(path, handles) {
  if (editable(path[0])) { return false }
  // A tile's resize edge, which some browsers report as the tile itself, and the
  // edited grid around the tiles, where WebKit starts a selection despite the CSS.
  if (path[0]?.matches?.(GRID_BACKGROUND)) { return true }
  for (const node of path) {
    if (!node.matches) { continue }
    if (node.classList.contains("nodrag")) { return false }
    if (handles.some((selector) => node.matches(selector))) { return true }
  }
  return false
}

function shadowRoots(root = document, found = []) {
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      found.push(el.shadowRoot)
      shadowRoots(el.shadowRoot, found)
    }
  }
  return found
}

// The ends of the selected range in the shadow roots holding them, where the
// document's selection only gives their hosts. Older WebKit takes the roots
// as arguments, older Chromium has no composed ranges.
function rangeOf(selection, roots) {
  if (!selection || selection.type !== "Range") { return null }
  let range = null
  try {
    range = selection.getComposedRanges?.({ shadowRoots: roots })[0]
  } catch {
    try { range = selection.getComposedRanges(...roots)[0] } catch {}
  }
  range ??= selection.getRangeAt(0)
  return [range.startContainer, range.startOffset, range.endContainer, range.endOffset]
}

// One guard per document, shared by every DragGuard rendered on the page, so
// a second one never takes the first one's "none" for the body's own value.
function install(handles) {
  const state = {
    users: 0, saved: null, kept: null, roots: [], pointers: new Set(), native: false, press: null,
  }

  const hold = () => {
    if (state.saved !== null) { return }
    const style = document.body.style
    state.saved = [style.userSelect, style.webkitUserSelect]
    style.userSelect = "none"
    style.webkitUserSelect = "none"
    const selection = document.getSelection()
    if (selection?.type === "Range") {
      state.roots = shadowRoots()
      state.kept = rangeOf(selection, state.roots)
    }
  }
  const release = (force = false) => {
    if (!force && (state.pointers.size || state.native)) { return }
    state.pointers.clear()
    state.native = false
    if (state.saved === null) { return }
    const style = document.body.style
    ;[style.userSelect, style.webkitUserSelect] = state.saved
    state.saved = state.kept = state.press = null
    state.roots = []
  }

  const onDown = (event) => {
    if (event.button !== 0 || !startsDrag(event.composedPath(), handles)) { return }
    state.pointers.add(event.pointerId)
    state.press ??= [event.clientX, event.clientY]
    hold()
  }
  // A click, which moved less than a drag would, dismisses the selection like a
  // click elsewhere on the page, which these areas no longer do by themselves.
  const onUp = (event) => {
    state.pointers.delete(event.pointerId)
    const { press } = state
    if (press && !state.native && Math.hypot(event.clientX - press[0], event.clientY - press[1]) < CLICK_SLOP) {
      document.getSelection()?.removeAllRanges()
    }
    release()
  }
  // A native drag cancels the pointer as it starts, and ends with dragend or drop.
  const onCancel = (event) => {
    state.pointers.delete(event.pointerId)
    release()
  }
  // Not for dragging selected text or an image, which needs its selection.
  const onDragStart = (event) => {
    if (!startsDrag(event.composedPath(), handles)) { return }
    state.native = true
    hold()
  }
  // Some browsers (WebKit) send no pointerup or pointercancel after a native drag.
  const onDragEnd = () => release(true)
  const onBlur = () => release(true)
  // WebKit extends a selection into selectable text whatever the body's style.
  const onSelectionChange = () => {
    if (state.saved === null) { return }
    const selection = document.getSelection()
    const range = rangeOf(selection, state.roots)
    const { kept } = state
    if (range && !(kept && range.every((part, i) => part === kept[i]))) {
      selection.removeAllRanges()
    }
  }

  const listeners = [
    [document, "pointerdown", onDown],
    [document, "pointerup", onUp],
    [document, "pointercancel", onCancel],
    [document, "dragstart", onDragStart],
    [document, "dragend", onDragEnd],
    [document, "drop", onDragEnd],
    [window, "blur", onBlur],
    [document, "selectionchange", onSelectionChange],
  ]
  for (const [target, type, listener] of listeners) { target.addEventListener(type, listener, true) }
  state.uninstall = () => {
    for (const [target, type, listener] of listeners) { target.removeEventListener(type, listener, true) }
    release(true)
  }
  return state
}

export function render({ model, data }) {
  const state = window.__flowdashDragGuard ??= install(data.esm_constants.handles)
  state.users += 1
  model.on("remove", () => {
    state.users -= 1
    if (state.users <= 0) {
      state.uninstall()
      if (window.__flowdashDragGuard === state) { delete window.__flowdashDragGuard }
    }
  })
}
