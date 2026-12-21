// Theme values copied from the page, which defines them on its own root.
const THEME = [
  ["--fd-nav-primary", "--mui-palette-primary-main"],
  ["--fd-nav-primary-text", "--mui-palette-primary-text"],
  ["--fd-nav-text", "--mui-palette-text-secondary"],
]

// Stands for the destination of a click on another section's rail item, menu
// item or drawer row, whose path the browser cannot tell but which is in no
// section shown.
const LEAVING = "\0"

// The section a path belongs to: its first segment, as sections own `/<route>/...`.
const sectionOf = (path) => (path ?? "").split("/").filter(Boolean)[0] ?? ""

// The elements under *node* with *className*, looking into shadow roots.
const findAll = (node, className, observer = null, found = []) => {
  observer?.observe(node, {childList: true, subtree: true})
  for (const el of node.querySelectorAll("*")) {
    if (el.classList.contains(className)) { found.push(el) }
    if (el.shadowRoot) { findAll(el.shadowRoot, className, observer, found) }
  }
  return found
}

const UNRENDERED = new Set(["STYLE", "LINK", "SCRIPT", "TEMPLATE"])

// What shares *content* with *navs*: the siblings of each element from a
// navigation up to *content*, across shadow roots. Hiding them leaves the
// navigations in view, which hiding an ancestor could not: `opacity` cannot be
// undone below it, and Panel's panes set `visibility: visible` on their own.
const besides = (navs, content, observer = null) => {
  const path = new Set()
  for (const nav of navs) {
    let node = nav
    while (node && node !== content) {
      path.add(node)
      node = node.parentElement ?? node.getRootNode().host
    }
    if (node !== content) { return [] }
  }
  const found = new Set()
  for (const node of path) {
    observer?.observe(node.parentNode, {childList: true})
    for (const sibling of node.parentNode.children) {
      if (!path.has(sibling) && !UNRENDERED.has(sibling.tagName)) { found.add(sibling) }
    }
  }
  return [...found]
}

export function render({ model, el, data }) {
  const { NAV_LIST_CLASS, SECTION_NAV_CLASS } = data.esm_constants
  let root = null
  let overlay = null
  let observer = null
  let shown = false
  let spinnerTimer = null
  let slowTimer = null
  // The path of the page on screen, recorded while no navigation is under way,
  // and where the browser saw the latest navigation it started go, if it knows.
  let shownPath = window.location.pathname
  let destination = null
  // The section navigation kept in view while another page of its section
  // loads, and what is hidden beside it, with the inline styles to restore.
  let keptNav = []
  let hiddenBeside = new Map()

  // The page's shadow root: the first one up from here holding the main view.
  const pageRoot = () => {
    if (root !== null && root.host?.isConnected) { return root }
    root = null
    let node = el
    while (node) {
      const candidate = node.getRootNode()
      if (candidate.host && candidate.querySelector(".main-scroll")) {
        root = candidate
        break
      }
      node = candidate.host ?? null
    }
    return root
  }

  const build = (target) => {
    if (overlay !== null && overlay.getRootNode() === target) { return }
    overlay?.remove()
    overlay = document.createElement("div")
    overlay.className = "fd-nav-progress"
    overlay.setAttribute("role", "status")
    overlay.setAttribute("aria-live", "polite")
    overlay.innerHTML = `
      <div class="fd-nav-bar" aria-hidden="true"></div>
      <div class="fd-nav-indicator">
        <div class="fd-nav-spinner" aria-hidden="true"></div>
        <div class="fd-nav-label">Loading…</div>
        <div class="fd-nav-slow">
          <p>Still loading. The server is slow to respond.</p>
          <button type="button">Retry</button>
        </div>
      </div>`
    overlay.querySelector("button").addEventListener("click", retry)
    target.appendChild(overlay)
  }

  // Covers the main view, less a section navigation kept beside it, with the
  // bar against the top bar's lower edge.
  const place = () => {
    const scroll = root?.querySelector(".main-scroll")
    if (!scroll || overlay === null) { return }
    const rect = scroll.getBoundingClientRect()
    let left = rect.left
    let right = rect.right
    for (const nav of keptNav) {
      const box = nav.getBoundingClientRect()
      if (box.width === 0) { continue }
      if (box.left + box.width / 2 < rect.left + rect.width / 2) {
        left = Math.max(left, box.right)
      } else {
        right = Math.min(right, box.left)
      }
    }
    const header = root.querySelector(".MuiAppBar-root")
    const headerBottom = header?.getBoundingClientRect().bottom
    const barTop = headerBottom !== undefined && headerBottom <= rect.top ? headerBottom - rect.top : 0
    Object.assign(overlay.style, {
      top: `${rect.top}px`,
      left: `${left}px`,
      width: `${Math.max(0, right - left)}px`,
      height: `${rect.height}px`,
    })
    overlay.style.setProperty("--fd-nav-bar-top", `${barTop}px`)
  }

  // Where the latest navigation goes: the server names it once it handles it.
  // A click the server has not acknowledged yet is newer than the path it names.
  const target = () => {
    if (destination !== null && model.requests > model.acknowledged) { return destination }
    return model.loading_page > 0 ? model.loading_path : destination
  }

  const restore = (el) => {
    const [opacity, visibility, transition] = hiddenBeside.get(el)
    el.style.transition = "opacity 150ms ease-out"
    el.style.opacity = opacity
    el.style.visibility = visibility
    hiddenBeside.delete(el)
    setTimeout(() => {
      if (!hiddenBeside.has(el)) { el.style.transition = transition }
    }, 150)
  }

  // Whether the section shown has been searched for a navigation, so a section
  // without one is not searched on every sync.
  let navSearched = false
  const search = (content) => {
    navSearched = true
    return findAll(content, SECTION_NAV_CLASS)
  }

  // A section can replace its whole row before the server ends the loading
  // state. Watch the path to its navigation across the intervening shadow roots.
  const sectionChanges = new MutationObserver(() => {
    if (keptNav.some(nav => !nav.isConnected)) {
      // Watch the whole subtree while Panel mounts the new row in stages.
      // Once the nav reappears, keepSectionNav narrows the watch to its path.
      const content = root.querySelector(".main-content")
      if (!content) { return }
      const navs = findAll(content, SECTION_NAV_CLASS, sectionChanges)
      if (!navs.length) { return }
      for (const nav of keptNav) { observer?.unobserve(nav) }
      keptNav = navs
      for (const nav of keptNav) { observer?.observe(nav) }
    }
    keepSectionNav()
    place()
  })

  // A section's own navigation stays in view while another of its pages loads,
  // so only the page beside it is hidden.
  const keepSectionNav = () => {
    const next = target()
    const content = root?.querySelector(".main-content")
    const within = next !== null && content != null && sectionOf(next) === sectionOf(shownPath)
    const navs = !within ? [] : keptNav.length && keptNav.every((nav) => nav.isConnected) ? keptNav : navSearched ? [] : search(content)
    sectionChanges.disconnect()
    const hide = navs.length ? besides(navs, content, sectionChanges) : []
    keptNav = hide.length ? navs : []
    for (const el of [...hiddenBeside.keys()]) {
      if (!hide.includes(el)) { restore(el) }
    }
    for (const el of hide) {
      if (hiddenBeside.has(el)) { continue }
      hiddenBeside.set(el, [el.style.opacity, el.style.visibility, el.style.transition])
      el.style.opacity = "0"
      el.style.visibility = "hidden"
    }
    if (keptNav.length) {
      root.host.setAttribute("data-fd-keep-section-nav", "")
    } else {
      root?.host.removeAttribute("data-fd-keep-section-nav")
    }
  }

  const applyTheme = () => {
    const page = root.querySelector(".mui-light, .mui-dark") || root.host
    const computed = getComputedStyle(page)
    for (const [name, source] of THEME) {
      const value = computed.getPropertyValue(source).trim()
      if (value) { overlay.style.setProperty(name, value) } else { overlay.style.removeProperty(name) }
    }
    overlay.style.setProperty("--fd-nav-font", computed.fontFamily)
  }

  const startTimers = () => {
    clearTimeout(spinnerTimer)
    clearTimeout(slowTimer)
    spinnerTimer = setTimeout(() => overlay?.classList.add("waiting"), model.spinner_delay)
    slowTimer = setTimeout(() => overlay?.classList.add("slow"), model.slow_after)
  }

  const show = () => {
    if (shown) {
      keepSectionNav()
      place()
      return
    }
    const page = pageRoot()
    if (page === null) { return }
    build(page)
    applyTheme()
    keepSectionNav()
    place()
    shown = true
    page.host.setAttribute("data-fd-navigating", "")
    overlay.classList.add("active")
    startTimers()
    observer = new ResizeObserver(place)
    const scroll = page.querySelector(".main-scroll")
    if (scroll) { observer.observe(scroll) }
    for (const nav of keptNav) { observer.observe(nav) }
    window.addEventListener("resize", place)
  }

  const hide = () => {
    if (!shown) { return }
    shown = false
    clearTimeout(spinnerTimer)
    clearTimeout(slowTimer)
    observer?.disconnect()
    sectionChanges.disconnect()
    observer = null
    window.removeEventListener("resize", place)
    for (const el of [...hiddenBeside.keys()]) { restore(el) }
    keptNav = []
    navSearched = false
    destination = null
    shownPath = window.location.pathname
    root?.host.removeAttribute("data-fd-navigating")
    root?.host.removeAttribute("data-fd-keep-section-nav")
    overlay?.classList.remove("active", "waiting", "slow")
  }

  const navigating = () => model.loading_page > 0 || model.requests > model.acknowledged
  const sync = () => navigating() ? show() : hide()

  // Names the load it retries, so the server only repeats that one while it is
  // still the latest and pending, never a load that ended or a click it held back.
  function retry() {
    overlay.classList.remove("slow")
    startTimers()
    overlay.classList.add("waiting")
    model.send_msg({type: "retry", navigation: model.loading_page})
  }

  // *path* is where the navigation goes, if the browser can tell.
  // The start also goes to the server as a message: a property change can be
  // held back with others on the server and never reach its watchers there.
  const begin = (path) => {
    destination = path
    model.requests = model.requests + 1
    model.send_msg({type: "request", request: model.requests})
    sync()
  }

  // The rail item whose menu was opened last: that menu's items are its destinations.
  let railMenu = null

  // Elements inside a target that act on their own, such as a card's menu button.
  const CONTROLS = "[aria-haspopup], [aria-expanded], input, textarea, select, [role=checkbox], [role=switch], [role=tab]"

  // The selected destination opens nothing when the URL is already its path, but
  // does from a deeper route of its section (an open chat -> Chats) or with a query.
  const leavesPageAsIs = (target) =>
    target.matches('[aria-current="page"], .Mui-selected') &&
    window.location.search === "" && model.idle_paths.includes(window.location.pathname)

  const navigates = (target, ancestors) => {
    if (target.matches('[aria-haspopup], [aria-expanded], [disabled], [aria-disabled="true"]')) {
      return false
    }
    if (target.tagName === "A") {
      const href = target.getAttribute("href")
      if (!href || href.startsWith("#") || target.hasAttribute("download")) { return false }
      if (target.target && target.target !== "_self") { return false }
      const url = new URL(target.href, window.location.href)
      if (url.origin !== window.location.origin) { return false }
      return url.pathname !== window.location.pathname || url.search !== window.location.search
    }
    if (target.matches("[role=menuitem]")) {
      const menu = target.closest("[role=menu]")
      return menu !== null && railMenu !== null && railMenu.isConnected &&
        railMenu.getAttribute("aria-expanded") === "true" &&
        railMenu.getAttribute("aria-controls") === menu.id
    }
    if (target.matches(".MuiListItemButton-root")) {
      // Only the drawer's rows, and not a group's, which expands it.
      return ancestors.some((node) => node instanceof Element && node.classList.contains(NAV_LIST_CLASS)) &&
        !target.querySelector(":scope > .MuiIconButton-root") && !leavesPageAsIs(target)
    }
    return !leavesPageAsIs(target)
  }

  // Where activating *target* goes, if the browser can tell: a link's path, or
  // for the selected rail destination, somewhere in the section shown.
  const destinationOf = (target) => {
    if (target.tagName === "A") { return new URL(target.href, window.location.href).pathname }
    if (target.matches('.pmui-rail-item:is([aria-current="page"], .Mui-selected)')) { return shownPath }
    if (target.matches(".pmui-rail-item:not([aria-haspopup])")) { return LEAVING }
    if (target.matches("[role=menuitem], .MuiListItemButton-root")) {
      const row = target.matches("[role=menuitem]") ? railMenu : target
      return row?.matches('[aria-current="page"], .Mui-selected') ? shownPath : LEAVING
    }
    return null
  }

  const targetOf = (event) => {
    const path = event.composedPath()
    for (let i = 0; i < path.length; i++) {
      const node = path[i]
      if (node === overlay) { return null }
      if (!(node instanceof Element)) { continue }
      if (node.matches(model.targets)) {
        return navigates(node, path.slice(i + 1)) ? node : null
      }
      if (node.matches(CONTROLS)) { return null }
    }
    return null
  }

  const noteRailMenu = (event) => {
    const opener = event.composedPath().find(
      (node) => node instanceof Element && node.matches(".pmui-rail-item[aria-haspopup]")
    )
    if (opener !== undefined) { railMenu = opener }
  }

  // Captured, so a handler stopping the event cannot hide it, and started after
  // the event's own handlers: the click reaches the server before the request.
  const onClick = (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) { return }
    const target = targetOf(event)
    noteRailMenu(event)
    if (target !== null) {
      const path = destinationOf(target)
      setTimeout(() => begin(path))
    }
  }
  const onKey = (event) => {
    if ((event.key !== "Enter" && event.key !== " ") || event.repeat) { return }
    const target = targetOf(event)
    noteRailMenu(event)
    // Focused links and buttons turn the key into a click; cards, menu items
    // and the drawer's rows act on it themselves.
    const focused = event.composedPath()[0]
    if (target !== null && !["A", "BUTTON"].includes(focused?.tagName)) {
      const path = destinationOf(target)
      setTimeout(() => begin(path))
    }
  }
  const onPopState = () => {
    const path = window.location.pathname
    setTimeout(() => begin(path))
  }

  document.addEventListener("click", onClick, true)
  document.addEventListener("keydown", onKey, true)
  window.addEventListener("popstate", onPopState)
  model.on(["loading_page", "loading_path", "acknowledged", "requests"], sync)
  model.on("remove", () => {
    hide()
    overlay?.remove()
    overlay = null
    document.removeEventListener("click", onClick, true)
    document.removeEventListener("keydown", onKey, true)
    window.removeEventListener("popstate", onPopState)
  })
  // Set up as soon as the page is in the document, so the first navigation
  // finds the styles and overlay in place.
  let attempts = 0
  const attach = () => {
    const target = pageRoot()
    if (target !== null) {
      build(target)
      sync()
    } else if (attempts++ < 100) {
      requestAnimationFrame(attach)
    }
  }
  attach()
}
