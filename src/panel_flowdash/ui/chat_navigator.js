// Find in the conversation and the turn rail, both read from the feed's DOM.
//
// The chat renders every entry it holds, so what is on the page is the whole
// thread. Hits are marked with the CSS Custom Highlight API rather than by
// wrapping text, which would fight the components that own that DOM.

const MIN_TURNS = 4
const MIN_WIDTH = 440
const COMPACT_BELOW = 720
const HIT = "fd-find-hit"
const CURRENT = "fd-find-current"

const USER_SCROLLS = ["wheel", "touchmove", "pointerdown", "keydown"]

const KIND_LABELS = {chart: "Chart", table: "Table", text: "Answer"}

function deepAll(root, selector, out = []) {
  if (!root) return out
  out.push(...root.querySelectorAll(selector))
  for (const node of root.querySelectorAll("*")) {
    if (node.shadowRoot) deepAll(node.shadowRoot, selector, out)
  }
  return out
}

function deepFirst(root, selector) {
  if (!root) return null
  const found = root.querySelector(selector)
  if (found) return found
  for (const node of root.querySelectorAll("*")) {
    const inner = node.shadowRoot && deepFirst(node.shadowRoot, selector)
    if (inner) return inner
  }
  return null
}

function hostAncestor(node, match) {
  while (node) {
    if (node.nodeType === 1 && match(node)) return node
    node = node.parentNode || node.host
  }
  return null
}

function focused() {
  let node = document.activeElement
  while (node?.shadowRoot?.activeElement) node = node.shadowRoot.activeElement
  return node
}

function editable(node) {
  const tag = node?.tagName
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!node?.isContentEditable
}

function input(child) {
  return deepFirst(child.shadowRoot || child, "input")
}

function scheme(log) {
  const root = document.documentElement
  if (root.getAttribute("data-mui-color-scheme") === "dark" || root.classList.contains("dark")) return "dark"
  return log?.shadowRoot?.querySelector(".mui-dark") ? "dark" : "light"
}

const sheets = {}

function highlightSheet(dark) {
  const key = dark ? "dark" : "light"
  if (!sheets[key]) {
    const sheet = new CSSStyleSheet()
    const hit = dark ? "rgb(255 193 7 / 32%)" : "rgb(255 213 79 / 65%)"
    sheet.replaceSync(`
      ::highlight(${HIT}) { background-color: ${hit}; color: inherit; }
      ::highlight(${CURRENT}) { background-color: #ffb300; color: #1f1300; }
      [data-fd-find-current] { box-shadow: inset 0 0 0 2px #ffb300; border-radius: inherit; }
    `)
    sheets[key] = sheet
  }
  return sheets[key]
}

function adopt(root, sheet) {
  if (!root || !("adoptedStyleSheets" in root)) return
  const others = root.adoptedStyleSheets.filter(s => s !== sheets.dark && s !== sheets.light)
  if (others.length + 1 !== root.adoptedStyleSheets.length || !root.adoptedStyleSheets.includes(sheet)) {
    root.adoptedStyleSheets = [...others, sheet]
  }
}

function textOf(host) {
  const message = deepFirst(host.shadowRoot, ".message")
  return message ? textNodes(message, []).map(n => n.data).join("").trim() : ""
}

function kindOf(cards) {
  const kinds = cards.map(card => {
    for (const cls of card.classList) {
      const match = /^(?:pa-)?answer-card-kind-(\w+)$/.exec(cls)
      if (match) return match[1]
    }
    return ""
  })
  if (kinds.some(k => k === "chart" || k === "number")) return "chart"
  if (kinds.includes("data")) return "table"
  return "text"
}

// Where find looks in one feed entry: the words of a question or an answer,
// and the titles and column headers of answer cards. Not the steps, SQL or
// text drawn inside a chart.
function searchRoots(host) {
  const classes = host.classList
  if (classes.contains("fd-what-i-did-message") || classes.contains("fd-run-failed")) return []
  const roots = []
  for (const card of deepAll(host.shadowRoot, ".pa-answer-card")) {
    const shadow = card.shadowRoot
    const title = shadow?.querySelector(".pa-answer-card-title")
    if (title) roots.push(title)
    const body = shadow?.querySelector(".pa-answer-card-body")
    if (body) roots.push(...deepAll(body, "th, .tabulator-col-title"))
  }
  if (!classes.contains("run-artifacts-message")) {
    roots.push(...deepAll(host.shadowRoot, ".message"))
  }
  return roots
}

function textNodes(root, out) {
  const visit = node => {
    if (node.nodeType === 3) {
      if (node.data.trim()) out.push(node)
      return
    }
    if (node.nodeType !== 1 && node.nodeType !== 11) return
    if (node.nodeType === 1) {
      const tag = node.tagName
      if (tag === "STYLE" || tag === "SCRIPT" || tag === "svg" || tag === "CANVAS") return
      if (node.checkVisibility && !node.checkVisibility()) return
    }
    if (node.shadowRoot) visit(node.shadowRoot)
    for (const child of node.childNodes) visit(child)
  }
  visit(root)
  return out
}

function thumbnail(cards) {
  for (const card of cards) {
    const body = card.shadowRoot?.querySelector(".pa-answer-card-body")
    if (!body) continue
    const graphics = deepAll(body, "canvas, svg")
      .filter(g => g.checkVisibility?.() !== false)
      .map(g => [g, g.getBoundingClientRect()])
      .filter(([, r]) => r.width > 80 && r.height > 40)
      .sort((a, b) => b[1].width * b[1].height - a[1].width * a[1].height)
    if (!graphics.length) continue
    const [graphic, rect] = graphics[0]
    const width = 248
    const height = Math.round(Math.min(120, width * rect.height / rect.width))
    if (graphic.tagName === "CANVAS") {
      const canvas = document.createElement("canvas")
      canvas.width = width * 2
      canvas.height = height * 2
      canvas.style.width = `${width}px`
      canvas.style.height = `${height}px`
      try {
        canvas.getContext("2d").drawImage(graphic, 0, 0, canvas.width, canvas.height)
      } catch {
        continue
      }
      return canvas
    }
    const svg = graphic.cloneNode(true)
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`)
    svg.setAttribute("width", width)
    svg.setAttribute("height", height)
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet")
    return svg
  }
  return null
}

export function render({model, el}) {
  const field = model.get_child("field")
  const toggle = model.get_child("toggle")
  const prev = model.get_child("prev")
  const next = model.get_child("next")
  const close = model.get_child("close")
  const count = document.createElement("span")
  count.className = "count"
  count.setAttribute("aria-live", "polite")
  const bar = document.createElement("div")
  bar.className = "bar"
  bar.setAttribute("role", "search")
  bar.append(field, count, prev, next, close)
  el.append(toggle, bar)

  const rail = document.createElement("nav")
  rail.className = "rail"
  rail.setAttribute("aria-label", "Turns in this chat")
  const band = document.createElement("div")
  band.className = "band"
  const marks = document.createElement("div")
  marks.className = "marks"
  const position = document.createElement("div")
  position.className = "position"
  rail.append(band, marks, position)
  const card = document.createElement("div")
  card.className = "card"
  card.setAttribute("role", "tooltip")
  el.append(rail, card)

  const host = el.getRootNode().host
  let open = false
  let hits = []
  let current = -1
  let turns = []
  let active = -1
  let previous = null
  let ringed = null
  let hovered = -1

  const explore = () => hostAncestor(host, n => n.classList?.contains("flowdash-explore"))
  const feedLog = () => deepFirst(explore()?.shadowRoot, ".chat-feed-log")
  const shown = () => el.getClientRects().length > 0 || host?.getClientRects().length > 0

  const readTurns = () => {
    const log = feedLog()
    const hosts = log?.shadowRoot ? [...log.shadowRoot.querySelectorAll(".child-wrapper > *")] : []
    const found = []
    for (const entry of hosts) {
      if (entry.classList.contains("fd-question")) {
        found.push({question: entry, hosts: [entry]})
      } else if (found.length) {
        found[found.length - 1].hosts.push(entry)
      }
    }
    for (const turn of found) {
      turn.cards = turn.hosts.flatMap(h => deepAll(h.shadowRoot, ".pa-answer-card"))
      turn.kind = kindOf(turn.cards)
    }
    return found
  }

  // ---------------------------------------------------------------- find

  const clearRing = () => {
    ringed?.removeAttribute("data-fd-find-current")
    ringed = null
  }

  const paint = () => {
    if (!("highlights" in CSS)) return
    CSS.highlights.delete(HIT)
    CSS.highlights.delete(CURRENT)
    clearRing()
    if (!open || !hits.length) return
    const sheet = highlightSheet(scheme(feedLog()) === "dark")
    const roots = new Set()
    for (const hit of hits) roots.add(hit.range.startContainer.getRootNode())
    for (const root of roots) adopt(root, sheet)
    CSS.highlights.set(HIT, new Highlight(...hits.map(h => h.range)))
    const hit = hits[current]
    if (hit) {
      CSS.highlights.set(CURRENT, new Highlight(hit.range))
      const cardHost = hostAncestor(hit.range.startContainer, n => n.classList?.contains("pa-answer-card"))
      const inner = cardHost?.shadowRoot?.querySelector(".pa-answer-card-inner")
      if (inner) {
        adopt(cardHost.shadowRoot, sheet)
        inner.setAttribute("data-fd-find-current", "")
        ringed = inner
      }
    }
  }

  // Brings *entry*, one of the feed's entries, to the top of the view and then
  // moves by what *shift* returns. The feed keeps following its latest entry
  // through scrolls it did not see from the user, so the server scrolls to the
  // entry too, which stops that, and the position is held until it has.
  let settling = 0
  // A key this component handled, e.g. Alt+Down, is not the reader scrolling.
  const stopSettling = event => {
    if (!event.defaultPrevented) settling++
  }
  const scrollFeed = (entry, shift) => {
    const log = feedLog()
    const wrapper = entry && hostAncestor(entry, n => n.hasAttribute?.("data-feed-child-id"))
    if (!log || !wrapper) return
    model.send_msg({jump: wrapper.getAttribute("data-feed-child-id")})
    const token = ++settling
    const started = performance.now()
    const settle = () => {
      if (token !== settling || !entry.isConnected) return
      const offset = entry.getBoundingClientRect().top - log.getBoundingClientRect().top + shift()
      const top = Math.max(0, Math.min(log.scrollTop + offset, log.scrollHeight - log.clientHeight))
      if (Math.abs(log.scrollTop - top) > 1) log.scrollTop = top
      if (performance.now() - started < 1000) requestAnimationFrame(settle)
    }
    settle()
  }

  const entryOf = node => {
    const root = feedLog()?.shadowRoot
    return hostAncestor(node, n => n.getRootNode() === root && n.parentElement?.classList.contains("child-wrapper"))
  }

  const reveal = () => {
    const hit = hits[current]
    const log = feedLog()
    if (!hit || !log) return
    const box = hit.range.getBoundingClientRect()
    const view = log.getBoundingClientRect()
    if (box.top >= view.top + 24 && box.bottom <= view.bottom - 24) return
    const entry = entryOf(hit.range.startContainer)
    scrollFeed(entry, () => hit.range.getBoundingClientRect().top - entry.getBoundingClientRect().top - log.clientHeight / 3)
  }

  const search = (keep = false) => {
    const query = (input(field)?.value || "").trim().toLocaleLowerCase()
    const at = hits[current]?.range
    hits = []
    if (open && query) {
      turns = readTurns()
      turns.forEach((turn, index) => {
        for (const entry of turn.hosts) {
          for (const root of searchRoots(entry)) {
            for (const node of textNodes(root, [])) {
              const text = node.data.toLocaleLowerCase()
              let start = text.indexOf(query)
              while (start !== -1) {
                const range = new Range()
                range.setStart(node, start)
                range.setEnd(node, start + query.length)
                hits.push({range, turn: index})
                start = text.indexOf(query, start + query.length)
              }
            }
          }
        }
      })
    }
    if (keep && at) {
      const same = hits.findIndex(h => h.range.startContainer === at.startContainer && h.range.startOffset === at.startOffset)
      current = same === -1 ? Math.min(current, hits.length - 1) : same
    } else {
      current = hits.length ? 0 : -1
    }
    count.textContent = query ? (hits.length ? `${current + 1} of ${hits.length}` : "No results") : ""
    paint()
    drawRail()
    if (!keep) reveal()
  }

  const step = delta => {
    if (!hits.length) return
    current = (current + delta + hits.length) % hits.length
    count.textContent = `${current + 1} of ${hits.length}`
    paint()
    drawRail()
    reveal()
  }

  const setOpen = value => {
    if (open === value) return
    open = value
    host?.toggleAttribute("data-open", open)
    toggle.style.display = open ? "none" : ""
    bar.style.display = open ? "" : "none"
    if (open) {
      previous = focused()
      requestAnimationFrame(() => {
        const box = input(field)
        box?.focus()
        box?.select()
        search()
      })
    } else {
      hits = []
      current = -1
      count.textContent = ""
      paint()
      drawRail()
      if (previous?.isConnected) previous.focus({preventScroll: true})
      previous = null
    }
  }

  bar.style.display = "none"
  toggle.addEventListener("click", () => setOpen(true))
  close.addEventListener("click", () => setOpen(false))
  prev.addEventListener("click", () => step(-1))
  next.addEventListener("click", () => step(1))
  field.addEventListener("input", () => search())
  field.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      event.preventDefault()
      event.stopPropagation()
      step(event.shiftKey ? -1 : 1)
    } else if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
    }
  }, true)

  // ---------------------------------------------------------------- rail

  const inside = node => {
    const root = explore()
    return !!root && !!hostAncestor(node, n => n === root)
  }

  const turnTops = log => {
    const view = log.getBoundingClientRect()
    return turns.map(t => t.question.getBoundingClientRect().top - view.top)
  }

  const jump = index => {
    const log = feedLog()
    const turn = turns[index]
    if (!log || !turn) return
    scrollFeed(turn.question, () => -8)
    active = index
    drawRail()
  }

  const hideCard = () => {
    hovered = -1
    card.classList.remove("shown")
    card.replaceChildren()
  }

  const showCard = (index, mark) => {
    const turn = turns[index]
    if (!turn) return
    hovered = index
    const head = document.createElement("div")
    head.className = "card-head"
    head.textContent = `Turn ${index + 1} of ${turns.length} · ${KIND_LABELS[turn.kind]}`
    const question = document.createElement("div")
    question.className = "card-question"
    question.textContent = textOf(turn.question)
    const parts = [head, question]
    const picture = thumbnail(turn.cards)
    if (picture) {
      const frame = document.createElement("div")
      frame.className = "card-thumb"
      frame.append(picture)
      parts.push(frame)
    }
    const title = turn.cards
      .map(c => c.shadowRoot?.querySelector(".pa-answer-card-title")?.textContent?.trim())
      .find(Boolean)
    if (title) {
      const caption = document.createElement("div")
      caption.className = "card-title"
      caption.textContent = title
      parts.push(caption)
    }
    const hint = document.createElement("div")
    hint.className = "card-hint"
    hint.textContent = "Click to jump · Alt+↑/↓ steps through turns"
    parts.push(hint)
    card.replaceChildren(...parts)
    card.classList.add("shown")
    const box = mark.getBoundingClientRect()
    const width = card.offsetWidth
    const height = card.offsetHeight
    card.style.left = `${Math.max(8, box.left - width - 8)}px`
    card.style.top = `${Math.max(8, Math.min(window.innerHeight - height - 8, box.top + box.height / 2 - 24))}px`
  }

  // The rail keeps a gutter of its own at the feed's right edge, so it never
  // covers a card; a centred reading column only moves over by half of it.
  let padded = null
  const gutter = (log, width) => {
    if (padded && padded !== log) {
      padded.style.paddingRight = ""
      padded = null
    }
    if (!log) return
    const value = width ? `${width}px` : ""
    if (log.style.paddingRight !== value) log.style.paddingRight = value
    padded = width ? log : null
  }

  function drawRail() {
    const log = feedLog()
    const width = log?.clientWidth || 0
    if (!log || turns.length < MIN_TURNS || width < MIN_WIDTH || !shown()) {
      rail.classList.remove("shown")
      hideCard()
      gutter(log, 0)
      return
    }
    const compact = width < COMPACT_BELOW
    const railWidth = compact ? 22 : 30
    gutter(log, railWidth + (compact ? 6 : 12))
    rail.classList.add("shown")
    rail.classList.toggle("compact", compact)
    const view = log.getBoundingClientRect()
    const tops = turnTops(log)
    const height = view.height
    // At the end of the feed the last turn is the one being read, however short.
    const end = log.scrollTop + log.clientHeight >= log.scrollHeight - 2
    const lit = end ? tops.length - 1 : tops.findLastIndex(top => top <= height / 3)
    active = lit === -1 ? 0 : lit
    const visible = tops
      .map((top, i) => [top, i < tops.length - 1 ? tops[i + 1] : log.scrollHeight - log.scrollTop])
      .map(([top, bottom], i) => (bottom > 0 && top < height ? i : -1))
      .filter(i => i !== -1)
    const withHits = new Set(hits.map(h => h.turn))
    const pitch = Math.max(6, Math.min(compact ? 13 : 18, (height - 72) / turns.length))
    if (marks.children.length !== turns.length) {
      marks.replaceChildren(...turns.map((_, i) => {
        const mark = document.createElement("button")
        mark.type = "button"
        mark.className = "mark"
        mark.append(document.createElement("i"))
        mark.addEventListener("click", () => jump(i))
        mark.addEventListener("pointerenter", () => showCard(i, mark))
        mark.addEventListener("pointerleave", hideCard)
        mark.addEventListener("focus", () => showCard(i, mark))
        mark.addEventListener("blur", hideCard)
        return mark
      }))
    }
    turns.forEach((turn, i) => {
      const mark = marks.children[i]
      mark.style.height = `${pitch}px`
      mark.dataset.kind = turn.kind
      mark.classList.toggle("current", i === active)
      mark.classList.toggle("hit", withHits.has(i))
      mark.setAttribute("aria-label", `Turn ${i + 1}: ${textOf(turn.question)}`)
      if (i === active) mark.setAttribute("aria-current", "true")
      else mark.removeAttribute("aria-current")
    })
    if (visible.length) {
      band.style.display = ""
      band.style.top = `${8 + visible[0] * pitch}px`
      band.style.height = `${(visible[visible.length - 1] - visible[0] + 1) * pitch}px`
    } else {
      band.style.display = "none"
    }
    position.textContent = `${active + 1}/${turns.length}`
    rail.style.left = `${view.left + log.clientWidth - railWidth - (compact ? 2 : 6)}px`
    rail.style.top = `${view.top + (compact ? 12 : 18)}px`
    if (hovered !== -1 && marks.children[hovered]) showCard(hovered, marks.children[hovered])
  }

  // ------------------------------------------------------------ keyboard

  const onKey = event => {
    if (!shown() || event.defaultPrevented) return
    const target = focused()
    const mine = target === input(field)
    const here = inside(target) || (model.main_view && !hostAncestor(target, n => n.tagName === "DIALOG" || n.getAttribute?.("role") === "dialog"))
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "f") {
      // A second press while our field has focus is the browser's own find.
      if (mine || !here) return
      event.preventDefault()
      if (open) {
        const box = input(field)
        box?.focus()
        box?.select()
      } else {
        setOpen(true)
      }
      return
    }
    if (event.altKey && !event.ctrlKey && !event.metaKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
      if (!here || (editable(target) && !mine)) return
      turns = readTurns()
      if (!turns.length) return
      event.preventDefault()
      drawRail()
      jump(Math.max(0, Math.min(turns.length - 1, active + (event.key === "ArrowUp" ? -1 : 1))))
    }
  }
  document.addEventListener("keydown", onKey, true)

  // --------------------------------------------------------------- updates

  let frame = 0
  const schedule = () => {
    if (frame) return
    frame = requestAnimationFrame(() => {
      frame = 0
      drawRail()
    })
  }
  let observed = null
  const observer = new MutationObserver(() => refresh())
  const onScroll = () => schedule()
  const refresh = () => {
    const log = feedLog()
    if (log !== observed) {
      for (const type of USER_SCROLLS) observed?.removeEventListener(type, stopSettling)
      observed?.removeEventListener("scroll", onScroll)
      observer.disconnect()
      observed = log
      if (log) {
        for (const type of USER_SCROLLS) log.addEventListener(type, stopSettling, {passive: true})
        log.addEventListener("scroll", onScroll, {passive: true})
        if (log.shadowRoot) observer.observe(log.shadowRoot, {childList: true, subtree: true})
      }
    }
    turns = readTurns()
    if (open) search(true)
    else schedule()
  }
  // Cards render their content after they are added, inside shadow roots the
  // observer cannot see, so the rail and the hits are read again now and then.
  const timer = setInterval(() => {
    if (shown() || open) refresh()
  }, 1500)
  window.addEventListener("resize", schedule)
  refresh()

  model.on("remove", () => {
    clearInterval(timer)
    observer.disconnect()
    for (const type of USER_SCROLLS) observed?.removeEventListener(type, stopSettling)
    observed?.removeEventListener("scroll", onScroll)
    window.removeEventListener("resize", schedule)
    document.removeEventListener("keydown", onKey, true)
    if (open && "highlights" in CSS) {
      CSS.highlights.delete(HIT)
      CSS.highlights.delete(CURRENT)
    }
    clearRing()
    gutter(null, 0)
  })
}
