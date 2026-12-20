// What a click keeps in view: the answer card it was in, else its chat message.
const UNITS = [".pa-answer-card-inner", ".chat-message"]
// How long after a click its unit is followed. A tab's content comes from the
// server, so the size change lands a round trip later, and a chat that has just
// received an answer keeps pinning its end for a few seconds after that.
const FOLLOW = 8000
const SETTLE = 120
// When to check again that a reveal held: the chat pinning its end cancels a
// smooth scroll without a scroll event.
const RETRY = 500
const GAP = 8
const SCROLL_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "])

function scroller(path, from) {
  for (let i = from + 1; i < path.length; i++) {
    const node = path[i]
    if (node instanceof Element && /(auto|scroll)/.test(getComputedStyle(node).overflowY)) {
      return node
    }
  }
  return null
}

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false
}

// Scroll *box* as little as needed to show all of *unit*, or its top when it
// is taller than the box. Returns whether it scrolled.
function reveal(unit, box) {
  const view = box.getBoundingClientRect()
  const rect = unit.getBoundingClientRect()
  if (!rect.height || !view.height || (rect.top >= view.top - 1 && rect.bottom <= view.bottom + 1)) {
    return false
  }
  let delta = 0
  if (rect.top < view.top + GAP || rect.height + 2 * GAP > view.height) {
    delta = rect.top - view.top - GAP
  } else if (rect.bottom > view.bottom - GAP) {
    delta = rect.bottom - view.bottom + GAP
  }
  if (Math.abs(delta) < 1) {
    return false
  }
  // An absolute target, so checking again mid-scroll aims at the same place.
  box.scrollTo({top: box.scrollTop + delta, behavior: reducedMotion() ? "auto" : "smooth"})
  return true
}

export function render({model}) {
  let active = null

  const stop = () => {
    if (active) {
      active.observer.disconnect()
      clearTimeout(active.timer)
      clearTimeout(active.end)
      for (const [name, fn] of active.listeners) {
        active.box.removeEventListener(name, fn)
      }
      active = null
    }
  }

  const follow = (unit, box) => {
    const unitHeight = () => unit.getBoundingClientRect().height
    let height = unitHeight()
    let changed = false
    // The chat's and the unit's heights at the last check: when the chat grew
    // while the unit did not, an answer is streaming in and the chat is the
    // feed's to scroll.
    let seen = null
    const state = {box, timer: null}
    const check = () => {
      const now = [box.scrollHeight, height]
      if (!unit.isConnected || !box.isConnected ||
          (seen && seen[1] === now[1] && Math.abs(seen[0] - now[0]) > 2)) {
        stop()
        return
      }
      seen = now
      if (reveal(unit, box)) {
        clearTimeout(state.timer)
        state.timer = setTimeout(check, RETRY)
      }
    }
    // Checked once the chat stops moving, and again after each reveal, so a
    // feed pinning its end after an answer arrived does not undo it.
    const schedule = () => {
      if (changed) {
        clearTimeout(state.timer)
        state.timer = setTimeout(check, SETTLE)
      }
    }
    state.observer = new ResizeObserver(() => {
      const now = unitHeight()
      if (Math.abs(now - height) >= 1) {
        height = now
        changed = true
        schedule()
      }
    })
    state.observer.observe(unit)
    // The reader's own scrolling wins.
    const cancel = (e) => {
      if (e.type !== "pointerdown" || e.composedPath()[0] === box) {
        stop()
      }
    }
    state.listeners = [
      ["wheel", cancel], ["touchstart", cancel], ["pointerdown", cancel], ["scroll", schedule],
    ]
    for (const [name, fn] of state.listeners) {
      box.addEventListener(name, fn, {passive: true})
    }
    state.end = setTimeout(stop, FOLLOW)
    return state
  }

  const onClick = (event) => {
    // Every feed on the page listens; the first one follows the click.
    if (event.fdKeepInView) {
      return
    }
    const path = event.composedPath()
    let index = -1
    for (const selector of UNITS) {
      index = path.findIndex((node) => node instanceof Element && node.matches(selector))
      if (index >= 0) {
        break
      }
    }
    const box = index < 0 ? null : scroller(path, index)
    if (!box) {
      return
    }
    event.fdKeepInView = true
    stop()
    active = follow(path[index], box)
  }

  const onKey = (event) => {
    if (active && SCROLL_KEYS.has(event.key) && !event.composedPath().some(
      (node) => node instanceof Element && node.matches("input, textarea, [contenteditable]")
    )) {
      stop()
    }
  }

  document.addEventListener("click", onClick, true)
  document.addEventListener("keydown", onKey, true)
  model.on("remove", () => {
    stop()
    document.removeEventListener("click", onClick, true)
    document.removeEventListener("keydown", onKey, true)
  })
}
