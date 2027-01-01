// Find in the conversation and the turn rail, both read from the feed's DOM.
//
// The feed shows the latest page of a long thread; the requests paged out above
// it are counted and paged in by the server, which alone holds them. Hits are
// marked with the CSS Custom Highlight API rather than by wrapping text, which
// would fight the components that own that DOM.

const MIN_TURNS = 4
const MIN_WIDTH = 440
const COMPACT_BELOW = 720
// The phone layout of the chat bar, see chat-bar.css.
const PHONE = "(max-width: 599.95px)"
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

// Lower-cases *text* one character at a time, as fold() in explore.py does for
// the requests paged out above the feed, so both match alike. A character whose
// lower case is longer, e.g. "İ", stays as it is: the folded text keeps the
// original's length, and a match's offsets are those of the text node.
function fold(text) {
  let out = ""
  for (const char of text) {
    const lower = char.toLowerCase()
    out += lower.length === char.length && [...lower].length === 1 ? lower : char
  }
  return out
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
  const older = model.get_child("older")
  const count = document.createElement("span")
  count.className = "count"
  count.setAttribute("aria-live", "polite")
  const bar = document.createElement("div")
  bar.className = "bar"
  bar.setAttribute("role", "search")
  bar.append(field, count, older, prev, next, close)
  el.append(toggle, bar)

  const rail = document.createElement("nav")
  rail.className = "rail"
  rail.setAttribute("aria-label", "Turns in this chat")
  const band = document.createElement("div")
  band.className = "band"
  const marks = document.createElement("div")
  marks.className = "marks"
  marks.append(band)
  const scroller = document.createElement("div")
  scroller.className = "marks-scroll"
  scroller.append(marks)
  const position = document.createElement("div")
  position.className = "position"
  rail.append(scroller, position)
  let markEls = []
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
  // The question a jump or a find went to, which is the turn being read until
  // the reader scrolls. Held by its element, as paging in older requests
  // renumbers the turns.
  let held = null
  // The Earlier asked for: its query, the first turn shown then and, once the
  // server has paged them in, how many questions came in above it. The latest
  // hit above that turn is current once they are all on the page.
  let pending = null
  let asked = null

  const explore = () => hostAncestor(host, n => n.classList?.contains("flowdash-explore"))
  const feedLog = () => deepFirst(explore()?.shadowRoot, ".chat-feed-log")
  const shown = () => el.getClientRects().length > 0 || host?.getClientRects().length > 0
  const phone = window.matchMedia(PHONE)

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
    if (event.defaultPrevented) return
    settling++
    held = null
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
    const turn = turns[hit.turn]
    if (turn && held !== turn.question) {
      held = turn.question
      drawRail()
    }
    const box = hit.range.getBoundingClientRect()
    const view = log.getBoundingClientRect()
    if (box.top >= view.top + 24 && box.bottom <= view.bottom - 24) return
    const entry = entryOf(hit.range.startContainer)
    scrollFeed(entry, () => hit.range.getBoundingClientRect().top - entry.getBoundingClientRect().top - log.clientHeight / 3)
  }

  const query = () => (input(field)?.value || "").trim()

  // Says where the current hit is, and offers the requests paged out above
  // the feed when the server found the query in them.
  const status = () => {
    const text = query()
    const more = open && text && model.older_query.trim() === text ? model.older_hits : 0
    // Hiding the focused Earlier button would drop focus to the page, and Escape with it.
    if (!more && older.style.display !== "none" && hostAncestor(focused(), n => n === older)) {
      input(field)?.focus({preventScroll: true})
    }
    older.style.display = more ? "" : "none"
    if (more) {
      const label = deepFirst(older.shadowRoot || older, "button")
      if (label) label.setAttribute("aria-label", `Show the latest of ${more} earlier ${more === 1 ? "request that matches" : "requests that match"}`)
    }
    if (!text) count.textContent = ""
    else if (hits.length) count.textContent = `${current + 1} of ${hits.length}${more ? ` · ${more} earlier` : ""}`
    else count.textContent = more ? `${more} earlier` : "No results"
    fit()
  }

  // Where the bar has no room for everything on one line, the count and
  // Earlier move to a second line below the field and its buttons.
  const fit = () => {
    bar.classList.remove("stacked")
    if (!open) return
    const right = Math.min(window.innerWidth, bar.getBoundingClientRect().right)
    const overflows = bar.scrollWidth > bar.clientWidth + 1 || close.getBoundingClientRect().right > right + 1
    bar.classList.toggle("stacked", overflows)
  }

  const askOlder = text => {
    if (!model.earlier && !model.older_hits) return
    if (text === asked) return
    asked = text
    model.send_msg({find_older: text})
  }

  // The latest hit paged in by Earlier, once its page is in; -1 while it is
  // not, and null when there is none or Earlier was given up.
  const pagedIn = text => {
    if (!pending) return null
    if (pending.query !== text || !open || (pending.top && !pending.top.isConnected)) {
      pending = null
      return null
    }
    if (pending.added === null) return -1
    const above = pending.top ? turns.findIndex(t => t.question === pending.top) : turns.length
    if (above < pending.added) return -1
    // The server pages in from the latest entry that matches, or from a page
    // before it, so the hit is in the turn after those it says come ahead.
    // The feed renders its entries a few at a time and their questions before
    // their text, so wait for that hit rather than settling on the first one rendered.
    const target = above - pending.added + pending.ahead
    const index = hits.findIndex(h => h.turn === target)
    if (index === -1) return -1
    pending = null
    return index
  }

  // Case-insensitive on the original text, see fold().
  const search = (keep = false, read = true) => {
    const text = open ? query() : ""
    const at = hits[current]?.range
    hits = []
    if (text) {
      if (read) turns = readTurns()
      const needle = fold(text)
      turns.forEach((turn, index) => {
        for (const entry of turn.hosts) {
          for (const root of searchRoots(entry)) {
            for (const node of textNodes(root, [])) {
              const hay = fold(node.data)
              for (let i = hay.indexOf(needle); i !== -1; i = hay.indexOf(needle, i + needle.length)) {
                const range = new Range()
                range.setStart(node, i)
                range.setEnd(node, i + needle.length)
                hits.push({range, turn: index})
              }
            }
          }
        }
      })
    }
    const found = pagedIn(text)
    if (found !== null && found !== -1) {
      current = found
      keep = false
    } else if (keep && at) {
      const same = hits.findIndex(h => h.range.startContainer === at.startContainer && h.range.startOffset === at.startOffset)
      current = same === -1 ? Math.min(current, hits.length - 1) : same
    } else {
      current = hits.length ? 0 : -1
    }
    if (open) askOlder(text)
    status()
    paint()
    drawRail()
    if (!keep) reveal()
  }

  const step = delta => {
    if (!hits.length) return
    pending = null
    current = (current + delta + hits.length) % hits.length
    status()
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
      pending = null
      status()
      paint()
      drawRail()
      if (previous?.isConnected) previous.focus({preventScroll: true})
      previous = null
    }
  }

  bar.style.display = "none"
  older.style.display = "none"
  let requests = 0
  older.addEventListener("click", () => {
    const text = query()
    // A second activation while the page is on its way would replace the first.
    if (pending && pending.query === text) return
    pending = {query: text, id: ++requests, top: turns[0]?.question || null, added: null}
    model.send_msg({show_older: text, id: pending.id})
  })
  model.on("msg:custom", msg => {
    // Earlier's page is in on the server, or nothing came in for it.
    if (typeof msg?.paged === "string" && pending?.id === msg.id && pending.query === msg.paged) {
      if (msg.added > 0) {
        pending.added = msg.added
        pending.ahead = msg.ahead || 0
        if (open) search(true)
      } else {
        pending = null
      }
    }
    // The server scrolled the feed to an entry, e.g. for the outline: that is the turn being read now.
    if (Array.isArray(msg?.scrolled)) followed(msg.scrolled)
  })
  model.on(["older_hits", "older_query"], status)
  model.on("earlier", () => {
    asked = null
    drawRail()
  })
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

  // The turn being read: the one a jump went to until the reader scrolls,
  // else the last one starting in the top third of the view, or the last
  // turn at the end of the feed, however short.
  const reading = (log, tops) => {
    const index = held ? turns.findIndex(t => t.question === held) : -1
    if (index !== -1) return index
    held = null
    if (log.scrollTop + log.clientHeight >= log.scrollHeight - 2) return tops.length - 1
    const lit = tops.findLastIndex(top => top <= log.clientHeight / 3)
    return lit === -1 ? 0 : lit
  }

  const jump = index => {
    const log = feedLog()
    const turn = turns[index]
    if (!log || !turn) return
    scrollFeed(turn.question, () => -8)
    held = turn.question
    active = index
    drawRail()
  }

  // Takes the turn of the entry the server scrolled to as the one being read,
  // and stops settling on the turn a jump or find went to before.
  const followed = ids => {
    settling++
    turns = readTurns()
    const root = feedLog()?.shadowRoot
    const wrapper = ids.map(id => root?.querySelector(`[data-feed-child-id="${CSS.escape(String(id))}"]`)).find(Boolean)
    const turn = wrapper && turns.find(t => t.hosts.some(h => hostAncestor(h, n => n === wrapper)))
    held = turn ? turn.question : null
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
    head.textContent = `Turn ${model.earlier + index + 1} of ${model.earlier + turns.length} · ${KIND_LABELS[turn.kind]}`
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
    placeCard(mark)
  }

  const placeCard = mark => {
    const box = mark.getBoundingClientRect()
    const width = card.offsetWidth
    const height = card.offsetHeight
    card.style.left = `${Math.max(8, box.left - width - 8)}px`
    card.style.top = `${Math.max(8, Math.min(window.innerHeight - height - 8, box.top + box.height / 2 - 24))}px`
  }

  // The rail keeps a gutter of its own at the feed's right edge, so it never
  // covers a card; a centred reading column only moves over by half of it.
  // The composer takes the same gutter, so it keeps the turns' left and right edges.
  // Its own padding is an inline style of Panel's, so that is put back when the rail goes.
  let padded = new Map()
  let gutterWidth = 0
  const gutter = (log, width) => {
    const nodes = log && width
      ? [log, deepFirst(explore()?.shadowRoot, ".chat-interface-input-container")].filter(Boolean)
      : []
    if (width === gutterWidth && nodes.length === padded.size && nodes.every(n => padded.has(n))) return
    for (const [node, inline] of padded) node.style.paddingRight = inline
    padded = new Map()
    for (const node of nodes) {
      const inline = node.style.paddingRight
      // Keep an inline expression such as var(--fd-gutter) live, so a breakpoint still moves it.
      const base = inline || `${parseFloat(getComputedStyle(node).paddingRight) || 0}px`
      node.style.paddingRight = `calc(${base} + ${width}px)`
      padded.set(node, inline)
    }
    gutterWidth = width
  }

  // A mark per turn, with what the turn is and asks; done when the feed's
  // content changes rather than on every scroll.
  const updateMarks = () => {
    if (markEls.length !== turns.length) {
      for (const mark of markEls) mark.remove()
      markEls = turns.map((_, i) => {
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
      })
      marks.append(...markEls)
    }
    turns.forEach((turn, i) => {
      const mark = markEls[i]
      if (mark.dataset.kind !== turn.kind) mark.dataset.kind = turn.kind
      const label = `Turn ${model.earlier + i + 1}: ${textOf(turn.question)}`
      if (mark.getAttribute("aria-label") !== label) mark.setAttribute("aria-label", label)
    })
  }

  // What the marks were last scrolled for; the reader may scroll them freely in between.
  let scrolledFor = ""
  function drawRail() {
    const log = feedLog()
    const width = log?.clientWidth || 0
    if (!log || turns.length < MIN_TURNS || width < MIN_WIDTH || phone.matches || !shown()) {
      rail.classList.remove("shown")
      hideCard()
      gutter(log, 0)
      scrolledFor = ""
      return
    }
    const compact = width < COMPACT_BELOW
    const railWidth = compact ? 22 : 30
    gutter(log, railWidth + (compact ? 6 : 12))
    rail.classList.add("shown")
    rail.classList.toggle("compact", compact)
    if (markEls.length !== turns.length) updateMarks()
    const view = log.getBoundingClientRect()
    const tops = turnTops(log)
    const height = view.height
    const last = active
    active = reading(log, tops)
    const visible = tops
      .map((top, i) => [top, i < tops.length - 1 ? tops[i + 1] : log.scrollHeight - log.scrollTop])
      .map(([top, bottom], i) => (bottom > 0 && top < height ? i : -1))
      .filter(i => i !== -1)
    const withHits = new Set(hits.map(h => h.turn))
    const pitch = Math.max(6, Math.min(compact ? 13 : 18, (height - 72) / turns.length))
    markEls.forEach((mark, i) => {
      const value = `${pitch}px`
      if (mark.style.height !== value) mark.style.height = value
      mark.classList.toggle("current", i === active)
      mark.classList.toggle("hit", withHits.has(i))
      if (i === active) mark.setAttribute("aria-current", "true")
      else mark.removeAttribute("aria-current")
    })
    if (visible.length) {
      band.style.display = ""
      band.style.top = `${visible[0] * pitch}px`
      band.style.height = `${(visible[visible.length - 1] - visible[0] + 1) * pitch}px`
    } else {
      band.style.display = "none"
    }
    position.textContent = `${model.earlier + active + 1}/${model.earlier + turns.length}`
    const offset = compact ? 12 : 18
    rail.style.left = `${view.left + log.clientWidth - railWidth - (compact ? 2 : 6)}px`
    rail.style.top = `${view.top + offset}px`
    // The rail stays within the feed; past that its marks scroll, keeping the turn being read in sight.
    scroller.style.maxHeight = `${Math.max(3 * pitch, height - offset - 40)}px`
    const geometry = `${active} ${turns.length} ${pitch} ${scroller.clientHeight}`
    if (active !== last || geometry !== scrolledFor) {
      scrolledFor = geometry
      const top = active * pitch
      if (top < scroller.scrollTop) scroller.scrollTop = top
      else if (top + pitch > scroller.scrollTop + scroller.clientHeight) scroller.scrollTop = top + pitch - scroller.clientHeight
    }
    if (hovered !== -1 && markEls[hovered]) placeCard(markEls[hovered])
  }

  // ------------------------------------------------------------ keyboard

  const onKey = event => {
    if (!shown() || event.defaultPrevented) return
    const target = focused()
    // Anywhere in the open find bar, the field or one of its buttons.
    const mine = open && !!hostAncestor(target, n => n === bar)
    // A dialog, e.g. the inspector's sheet on a phone, keeps its keys even inside Explore.
    const modal = !hostAncestor(target, n => n === el) && !!hostAncestor(target, n => (
      n.tagName === "DIALOG" ? n.matches(":modal") : n.getAttribute?.("role") === "dialog" || n.getAttribute?.("aria-modal") === "true"
    ))
    const here = !modal && (inside(target) || model.main_view)
    if (mine && event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
      return
    }
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "f") {
      // A second press while our bar has focus is the browser's own find.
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
      const log = feedLog()
      if (!log || !here || (editable(target) && target !== input(field))) return
      turns = readTurns()
      if (!turns.length) return
      event.preventDefault()
      // Read from the feed's view, whether or not the rail is drawn.
      const from = reading(log, turnTops(log))
      jump(Math.max(0, Math.min(turns.length - 1, from + (event.key === "ArrowUp" ? -1 : 1))))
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
    if (held && !turns.some(t => t.question === held)) held = null
    updateMarks()
    if (open) search(true, false)
    else schedule()
  }
  // Cards render their content after they are added, inside shadow roots the
  // observer cannot see, so the rail and the hits are read again now and then.
  const timer = setInterval(() => {
    if (shown() || open) refresh()
  }, 1500)
  window.addEventListener("resize", schedule)
  // A drawer or header resizing changes the bar's room without resizing the window.
  const sizer = new ResizeObserver(() => open && fit())
  if (host) sizer.observe(host)
  phone.addEventListener("change", schedule)
  refresh()

  model.on("remove", () => {
    clearInterval(timer)
    observer.disconnect()
    for (const type of USER_SCROLLS) observed?.removeEventListener(type, stopSettling)
    observed?.removeEventListener("scroll", onScroll)
    window.removeEventListener("resize", schedule)
    sizer.disconnect()
    phone.removeEventListener("change", schedule)
    document.removeEventListener("keydown", onKey, true)
    if (open && "highlights" in CSS) {
      CSS.highlights.delete(HIT)
      CSS.highlights.delete(CURRENT)
    }
    clearRing()
    gutter(null, 0)
  })
}
