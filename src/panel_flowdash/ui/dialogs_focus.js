import {closestShadow, deepActive, walk, withinShadow} from "./_dom.js"

const FIELD = [
  "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file])" +
    ":not([type=button]):not([type=range]):not([disabled]):not([readonly])",
  "textarea:not([disabled]):not([readonly]):not(.ace_text-input)",
].join(", ")


const handled = new WeakMap()

function request(el, model) {
  const pending = {opened: model.opened, timer: null, stopped: false, stop}
  handled.set(model, pending)
  function stop() {
    pending.stopped = true
    clearTimeout(pending.timer)
    window.removeEventListener("keydown", stop, true)
    window.removeEventListener("pointerdown", stop, true)
  }
  // Never take focus back after the user has moved it.
  for (const type of ["keydown", "pointerdown"]) {
    window.addEventListener(type, stop, {capture: true, once: true})
  }
  focusFirst(el, pending)
}

function focusFirst(el, pending, tries = 0) {
  const paper = closestShadow(el, node => node.classList.contains("MuiDialog-paper"))
  const field = paper && paper.getClientRects().length ?
    walk(paper, node => node.matches(FIELD) && node.getClientRects().length) : null
  if (field == null) {
    // The dialog's content mounts a little after it opens.
    if (tries < 40) {
      pending.timer = setTimeout(() => focusFirst(el, pending, tries + 1), 50)
    } else {
      pending.stop()
    }
    return
  }
  // Material UI focuses the paper itself; anything else inside it was focused on purpose.
  const active = deepActive()
  if (active && active !== paper && withinShadow(active, paper)) {
    pending.stop()
    return
  }
  field.focus()
  if (pending.stopped) {
    return
  }
  if (field.tagName === "INPUT" && typeof field.select === "function") {
    field.select()
  }
  keep(paper, field, pending)
}

// A menu that opened the dialog hands the focus back to its button as it
// closes, after the dialog has opened, so the field takes it back.
function keep(paper, field, pending, checks = 0) {
  if (pending.stopped) {
    return
  }
  if (checks >= 30) {
    pending.stop()
    return
  }
  pending.timer = setTimeout(() => {
    if (!field.isConnected || !paper.getClientRects().length) {
      pending.stop()
      return
    }
    if (!withinShadow(deepActive(), paper)) {
      field.focus()
    }
    keep(paper, field, pending, checks + 1)
  }, 50)
}

export function render({ el, model }) {
  el.style.display = "none"
  // The dialog re-renders its content as it changes while open, which must
  // not move the focus again: each opening is handled once.
  const handle = () => {
    const previous = handled.get(model)
    if (model.opened > 0 && previous?.opened !== model.opened) {
      previous?.stop()
      request(el, model)
    }
  }
  model.on("opened", handle)
  model.on("remove", () => handled.get(model)?.stop())
  handle()
}
