import {deepFind} from "./_dom.js"
import {orderedBlocks} from "./report_blocks.js"

export function render({ model }) {
  const blocks = () => orderedBlocks(model.list_class, model.block_class)
  const has = (cls) => (el) => el.classList?.contains(cls)
  // The block a handle belongs to, its index and the part of it that takes the height,
  // which is missing for a moment while the block re-renders after an edit.
  const target = (event) => {
    const path = event.composedPath()
    if (!path.find(has(model.handle_class))) { return null }
    const block = path.find(has(model.block_class))
    const index = block ? blocks().indexOf(block) : -1
    if (index < 0) { return null }
    const sized = deepFind(block.shadowRoot ?? block, `.${model.sized_class}`)
    return { block, index, sized }
  }
  // The height last asked for by a key, as the block's re-render can show an older one.
  const asked = new WeakMap()
  const fit = (height) => Math.max(model.min_height, Math.round(height))
  // Bokeh sizes a fixed-height layout by its flex basis as well as its height.
  const preview = (sized, height) => {
    const value = height === null ? "" : `${height}px`
    sized.style.height = value
    sized.style.flexBasis = value
    // A table that fits its content scrolls once it is dragged shorter than it.
    sized.style.overflowY = height === null ? "" : "auto"
  }

  let dragging = null
  const onDown = (event) => {
    if (!model.enabled || event.button !== 0) { return }
    const found = target(event)
    if (!found?.sized) { return }
    event.preventDefault()
    const { block, index, sized } = found
    asked.delete(block)
    const start = sized.getBoundingClientRect().height
    const y = event.clientY
    let height = start
    const cursor = document.body.style.cursor
    document.body.style.cursor = "ns-resize"
    const move = (e) => {
      height = fit(start + e.clientY - y)
      preview(sized, height)
    }
    const end = (commit) => {
      document.removeEventListener("pointermove", move, true)
      document.removeEventListener("pointerup", up, true)
      document.removeEventListener("pointercancel", cancel, true)
      document.body.style.cursor = cursor
      dragging = null
      if (commit && height !== start) {
        model.send_msg({ index, height })
      } else {
        preview(sized, null)
      }
    }
    const up = () => end(true)
    const cancel = () => end(false)
    dragging = cancel
    document.addEventListener("pointermove", move, true)
    document.addEventListener("pointerup", up, true)
    document.addEventListener("pointercancel", cancel, true)
  }
  const onKey = (event) => {
    if (event.key === "Escape" && dragging) {
      event.preventDefault()
      event.stopPropagation()
      dragging()
      return
    }
    if (!model.enabled || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) { return }
    const found = target(event)
    if (!found) { return }
    event.preventDefault()
    event.stopPropagation()
    const { block, index, sized } = found
    const step = event.key === "ArrowUp" ? -model.step : model.step
    const last = asked.get(block)
    const now = performance.now()
    const recent = last && (now - last.at < 2000 || !sized)
    const from = recent ? last.height : sized?.getBoundingClientRect().height
    if (from === undefined) { return }
    const height = fit(from + step)
    asked.set(block, { height, at: now })
    // Shown at once, so a quick second press grows the block on from there.
    if (sized) { preview(sized, height) }
    model.send_msg({ index, height, key: true })
  }
  const onDouble = (event) => {
    if (!model.enabled) { return }
    const found = target(event)
    if (!found?.sized) { return }
    event.preventDefault()
    asked.delete(found.block)
    model.send_msg({ index: found.index, height: null })
  }
  document.addEventListener("pointerdown", onDown, true)
  document.addEventListener("keydown", onKey, true)
  document.addEventListener("dblclick", onDouble, true)
  model.on("remove", () => {
    if (dragging) { dragging() }
    document.removeEventListener("pointerdown", onDown, true)
    document.removeEventListener("keydown", onKey, true)
    document.removeEventListener("dblclick", onDouble, true)
  })
}
