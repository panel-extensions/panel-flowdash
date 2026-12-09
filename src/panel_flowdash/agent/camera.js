// Pictures an element of the page as the browser shows it, for an agent that reads images.

const STEP = 100
const STILL = 3

function collect(root, cls, found) {
  for (const el of root.querySelectorAll("*")) {
    if (el.classList.contains(cls)) {
      found.push(el)
    }
    if (el.shadowRoot) {
      collect(el.shadowRoot, cls, found)
    }
  }
  return found
}

function shown(el) {
  const box = el.getBoundingClientRect()
  return box.width > 0 && box.height > 0
}

function parent(el) {
  if (el.parentElement) {
    return el.parentElement
  }
  const root = el.getRootNode()
  return root instanceof ShadowRoot ? root.host : null
}

// The nearest element around *el*, across shadow roots, that scrolls vertically.
function scroller(el) {
  for (let node = parent(el); node && node !== document.body; node = parent(node)) {
    const overflow = getComputedStyle(node).overflowY
    if (overflow === "auto" || overflow === "scroll") {
      return node
    }
  }
  return null
}

// Waits until the element marked with *cls* is shown and keeps its size, at most *timeout* ms.
function settled(cls, timeout) {
  const start = performance.now()
  return new Promise((resolve) => {
    let last = null
    let still = 0
    const step = () => {
      const el = collect(document, cls, []).find(shown) || null
      if (el) {
        const box = el.getBoundingClientRect()
        const size = [box.width, box.height, el.scrollHeight].map(Math.round).join()
        still = size === last ? still + 1 : 0
        last = size
      }
      if (el && still >= STILL) {
        resolve(el)
      } else if (performance.now() - start > timeout) {
        resolve(el)
      } else {
        setTimeout(step, STEP)
      }
    }
    step()
  })
}

// The copy the picture is drawn from is a fraction of a pixel narrower than
// the page, so a line of text that just fits would wrap there. Text on one
// line is kept on one line while the picture is taken. All elements are
// measured before any is changed, so the page is laid out once.
function singleLines(root, found, range) {
  if (root.shadowRoot) {
    singleLines(root.shadowRoot, found, range)
  }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      singleLines(el.shadowRoot, found, range)
    }
    const text = [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim())
    if (!text || getComputedStyle(el).whiteSpace === "nowrap") {
      continue
    }
    range.selectNodeContents(el)
    const tops = new Set([...range.getClientRects()].map((r) => Math.round(r.top)))
    if (tops.size === 1) {
      found.push(el)
    }
  }
  return found
}

function pinLines(root, pinned) {
  for (const el of singleLines(root, [], document.createRange())) {
    pinned.push([el, el.style.whiteSpace])
    el.style.whiteSpace = "nowrap"
  }
}

async function capture(msg) {
  const found = await settled(msg.css_class, msg.settle)
  if (!found) {
    return {error: "it is not on the user's screen, e.g. a tile that is not placed or is hidden."}
  }
  const el = (msg.scroll && scroller(found)) || found
  let library
  try {
    library = await import("modern-screenshot")
  } catch (e) {
    return {error: `The browser could not load the screenshot library (${e.message || e}).`}
  }
  await document.fonts.ready
  const width = Math.max(el.scrollWidth, 1)
  const full = Math.max(el.scrollHeight, 1)
  const scale = Math.min(1, msg.max_width / width)
  const height = Math.min(full, Math.ceil(msg.max_height / scale))
  const pinned = []
  try {
    pinLines(el, pinned)
    const background = getComputedStyle(document.body).backgroundColor
    const data = await library.domToPng(el, {
      scale,
      width,
      height,
      backgroundColor: background,
      style: {height: `${height}px`, maxHeight: "none", overflow: "hidden"},
      timeout: msg.timeout,
    })
    return {data, width, height: full, shown_height: height}
  } finally {
    for (const [node, value] of pinned) {
      node.style.whiteSpace = value
    }
  }
}

export function render({model}) {
  model.on("msg:custom", async (msg) => {
    let reply
    try {
      reply = await capture(msg)
    } catch (e) {
      reply = {error: String(e && e.message ? e.message : e)}
    }
    model.send_msg({id: msg.id, ...reply})
  })
  const span = document.createElement("span")
  span.style.display = "none"
  return span
}
