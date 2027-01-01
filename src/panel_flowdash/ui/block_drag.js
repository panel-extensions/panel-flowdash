import {deepFind} from "./_dom.js"
import {orderedBlocks} from "./report_blocks.js"

export function render({ model }) {
  const blocks = () => orderedBlocks(model.list_class, model.block_class)
  const handleOf = (event) => event.composedPath().find(
    (el) => el.classList?.contains(model.handle_class)
  )
  const blockOf = (handle) => {
    const all = blocks()
    return all.findIndex((block) => block === handle || block.shadowRoot?.contains(handle) ||
      deepFind(block.shadowRoot ?? block, `.${model.handle_class}`) === handle)
  }
  const line = document.createElement("div")
  line.className = "fd-report-drop-line"
  Object.assign(line.style, {
    position: "fixed", height: "3px", borderRadius: "var(--fd-radius-full, 999px)", pointerEvents: "none", zIndex: "2000",
    background: "var(--mui-palette-primary-main, #0072b5)", display: "none",
  })
  document.body.appendChild(line)

  // Moves are announced to screen readers through a polite live region.
  const live = document.createElement("div")
  live.className = "fd-report-move-status"
  live.setAttribute("role", "status")
  live.setAttribute("aria-live", "polite")
  Object.assign(live.style, {
    position: "fixed", width: "1px", height: "1px", overflow: "hidden",
    clip: "rect(0 0 0 0)", whiteSpace: "nowrap", left: "0", top: "0",
  })
  document.body.appendChild(live)
  // Emptied first, so the same words said again, after an undo, are announced again.
  let announced = 0
  model.on("msg:custom", (msg) => {
    if (typeof msg?.announce !== "string") { return }
    const n = ++announced
    live.textContent = ""
    setTimeout(() => { if (n === announced) { live.textContent = msg.announce } }, 100)
  })

  // The moved block's handle takes the focus back once the server has
  // re-rendered the blocks in their new order: focusing it any earlier
  // lands on the block about to move away, and the re-render drops it.
  // Until then the block's index is `focusAfter.to`, not where the stale
  // DOM shows it, so a second quick press moves it on from there. Once the
  // DOM shows it there, the DOM is right again, as an undo can move it on.
  let focusAfter = null
  const handleButton = (block) => deepFind(block.shadowRoot ?? block, `.${model.handle_class}`)
    ?.shadowRoot?.querySelector("button")
  const owns = (block, handle) => block === handle || block.shadowRoot?.contains(handle) ||
    deepFind(block.shadowRoot ?? block, `.${model.handle_class}`) === handle
  let refocusing = false
  const refocus = (started = performance.now()) => {
    if (focusAfter === null) { refocusing = false; return }
    refocusing = true
    const now = performance.now()
    const shown = blocks()[focusAfter.to] === focusAfter.block
    focusAfter.settled ||= shown
    const button = shown && handleButton(focusAfter.block)
    if (button) {
      const lost = !document.activeElement || document.activeElement === document.body
      if (focusAfter.placed === undefined || lost) {
        button.focus()
        focusAfter.placed ??= now
      }
      // Keep it for a moment, as the last re-render can still replace the button.
      if (now - focusAfter.placed > 300) { focusAfter = null; refocusing = false; return }
    }
    if (now - started < 10000) {
      requestAnimationFrame(() => refocus(started))
    } else {
      focusAfter = null
      refocusing = false
    }
  }

  const onDown = (event) => {
    // A click moves the focus on purpose: the handle no longer takes it back,
    // and an arrow key on the page scrolls rather than moving the block.
    focusAfter = null
    if (!model.enabled || event.button !== 0) { return }
    const handle = handleOf(event)
    if (!handle) { return }
    const all = blocks()
    const index = blockOf(handle)
    if (index < 0) { return }
    event.preventDefault()
    const dragged = all[index]
    dragged.style.opacity = "0.45"
    let target = null
    const move = (e) => {
      // The gap nearest the pointer: before block i, or after the last one.
      const boxes = all.map((block) => block.getBoundingClientRect())
      let best = boxes.length
      for (let i = 0; i < boxes.length; i++) {
        if (e.clientY < boxes[i].top + boxes[i].height / 2) { best = i; break }
      }
      target = best === index || best === index + 1 ? null : best
      if (target === null) { line.style.display = "none"; return }
      const ref = boxes[Math.min(target, boxes.length - 1)]
      const y = target < boxes.length ? ref.top - 14 : ref.bottom + 12
      Object.assign(line.style, {
        display: "block", top: `${y}px`, left: `${ref.left}px`, width: `${ref.width}px`,
      })
    }
    const up = (e) => {
      document.removeEventListener("pointermove", move, true)
      document.removeEventListener("pointerup", up, true)
      document.removeEventListener("pointercancel", up, true)
      dragged.style.opacity = ""
      line.style.display = "none"
      if (target !== null && e.type === "pointerup") {
        model.send_msg({ index, to: target > index ? target - 1 : target })
      }
    }
    document.addEventListener("pointermove", move, true)
    document.addEventListener("pointerup", up, true)
    document.addEventListener("pointercancel", up, true)
  }
  const onKey = (event) => {
    if (!model.enabled || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) { return }
    const handle = handleOf(event)
    const lost = !document.activeElement || document.activeElement === document.body
    let index, block
    if (focusAfter !== null && (handle ? owns(focusAfter.block, handle) : lost)) {
      block = focusAfter.block
      index = focusAfter.settled ? blocks().indexOf(block) : focusAfter.to
    } else if (handle) {
      index = blockOf(handle)
      block = blocks()[index]
    } else {
      return
    }
    const to = index + (event.key === "ArrowUp" ? -1 : 1)
    if (index < 0 || to < 0 || to >= blocks().length) { return }
    event.preventDefault()
    focusAfter = { block, to }
    model.send_msg({ index, to })
    if (!refocusing) { refocus() }
  }
  document.addEventListener("pointerdown", onDown, true)
  document.addEventListener("keydown", onKey, true)
  model.on("remove", () => {
    document.removeEventListener("pointerdown", onDown, true)
    document.removeEventListener("keydown", onKey, true)
    line.remove()
    live.remove()
  })
}
