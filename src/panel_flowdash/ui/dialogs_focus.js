const FIELD = [
  "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file])" +
    ":not([type=button]):not([type=range]):not([disabled]):not([readonly])",
  "textarea:not([disabled]):not([readonly]):not(.ace_text-input)",
].join(", ")

// Walks up through shadow roots to the Material UI dialog paper holding this component.
function paperOf(el) {
  let node = el
  while (node) {
    if (node.classList && node.classList.contains("MuiDialog-paper")) {
      return node
    }
    node = node.parentNode || node.host
  }
  return null
}

function firstField(root) {
  for (const el of root.querySelectorAll("*")) {
    if (el.matches(FIELD) && el.getClientRects().length) {
      return el
    }
    if (el.shadowRoot) {
      const found = firstField(el.shadowRoot)
      if (found) {
        return found
      }
    }
  }
  return null
}

function focused() {
  let active = document.activeElement
  while (active && active.shadowRoot && active.shadowRoot.activeElement) {
    active = active.shadowRoot.activeElement
  }
  return active
}

function within(paper, node) {
  while (node) {
    if (node === paper) {
      return true
    }
    node = node.parentNode || node.host
  }
  return false
}

// Each request supersedes the retries of the one before. The focus moves
// only until the person presses a key or clicks, so it is never pulled
// back from wherever they have moved it.
let generation = 0
const handled = new WeakMap()

function request(el) {
  const input = {seen: false, id: String(++generation)}
  el.dataset.focusRequest = input.id
  const seen = () => { input.seen = true }
  for (const type of ["keydown", "pointerdown"]) {
    window.addEventListener(type, seen, {capture: true, once: true})
  }
  focusFirst(el, input)
}

function focusFirst(el, input, tries = 0) {
  if (el.dataset.focusRequest !== input.id || input.seen) {
    return
  }
  const paper = paperOf(el)
  const field = paper && paper.getClientRects().length ? firstField(paper) : null
  if (field == null) {
    // The dialog's content mounts a little after it opens.
    if (tries < 40) {
      setTimeout(() => focusFirst(el, input, tries + 1), 50)
    }
    return
  }
  // Material UI focuses the paper itself; anything else inside it was focused on purpose.
  const active = focused()
  if (active && active !== paper && within(paper, active)) {
    return
  }
  field.focus()
  if (field.tagName === "INPUT" && typeof field.select === "function") {
    field.select()
  }
  keep(el, paper, field, input)
}

// A menu that opened the dialog hands the focus back to its button as it
// closes, after the dialog has opened, so the field takes it back.
function keep(el, paper, field, input, checks = 0) {
  if (checks >= 30) {
    return
  }
  setTimeout(() => {
    if (el.dataset.focusRequest !== input.id || input.seen) {
      return
    }
    if (!field.isConnected || !paper.getClientRects().length) {
      return
    }
    if (!within(paper, focused())) {
      field.focus()
    }
    keep(el, paper, field, input, checks + 1)
  }, 50)
}

export function render({ el, model }) {
  el.style.display = "none"
  // The dialog re-renders its content as it changes while open, which must
  // not move the focus again: each opening is handled once.
  const handle = () => {
    if (handled.get(model) !== model.opened) {
      handled.set(model, model.opened)
      request(el)
    }
  }
  model.on("opened", handle)
  handle()
}
