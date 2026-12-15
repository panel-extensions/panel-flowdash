"""Hide the page being left and show that the next one is loading, starting in the browser."""

from __future__ import annotations

import json
import typing as t

import param
from panel.custom import JSComponent

from panel_flowdash.sidebar import SECTION_NAV_CLASS

# What starts a navigation when activated: in-app links (the breadcrumb's
# segments and menus, links in content), the rail's destinations and the items
# of its menus, the rows of the narrow-screen drawer, and the asset and page
# cards of Browse and the asset pages. `navigates` in the script below tells
# destinations from the menu and group openers among them.
NAVIGATION_TARGETS = ", ".join(
    (
        "a[href]",
        ".pmui-rail-item",
        "[role=menuitem]",
        ".MuiListItemButton-root",
        ".flowdash-dashboard-card > [role=button]",
        ".flowdash-page-card",
    )
)

# The class of the drawer's list, whose rows are destinations.
NAV_LIST_CLASS = "flowdash-nav-list"

# While a section's navigation stays in view, the script hides what is beside
# it instead of the whole main view.
_CSS = """
.main-content {
  transition: opacity 150ms ease-out;
}
:host([data-fd-navigating]:not([data-fd-keep-section-nav])) .main-content {
  opacity: 0;
  visibility: hidden;
  transition: none;
}
.fd-nav-progress {
  position: fixed;
  z-index: 1150;
  display: none;
  cursor: progress;
  color: var(--fd-nav-text, rgba(0, 0, 0, 0.6));
  font-family: var(--fd-nav-font, inherit);
}
.fd-nav-progress.active {
  display: block;
}
.fd-nav-bar {
  position: absolute;
  top: var(--fd-nav-bar-top, 0px);
  left: 0;
  right: 0;
  height: 3px;
  overflow: hidden;
  background: color-mix(in srgb, var(--fd-nav-primary, #0072B5) 18%, transparent);
}
.fd-nav-bar::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 40%;
  background: var(--fd-nav-primary, #0072B5);
  animation: fd-nav-slide 1.4s cubic-bezier(0.4, 0, 0.2, 1) infinite;
}
@keyframes fd-nav-slide {
  from { transform: translateX(-100%); }
  to { transform: translateX(250%); }
}
.fd-nav-indicator {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  opacity: 0;
  visibility: hidden;
  font-size: 0.875rem;
}
.fd-nav-progress.waiting .fd-nav-indicator {
  opacity: 1;
  visibility: visible;
  transition: opacity 200ms ease-out;
}
.fd-nav-spinner {
  width: 32px;
  height: 32px;
  box-sizing: border-box;
  border-radius: 50%;
  border: 3px solid color-mix(in srgb, var(--fd-nav-primary, #0072B5) 18%, transparent);
  border-top-color: var(--fd-nav-primary, #0072B5);
  animation: fd-nav-spin 0.9s linear infinite;
}
@keyframes fd-nav-spin {
  to { transform: rotate(360deg); }
}
.fd-nav-slow {
  display: none;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  max-width: 320px;
  text-align: center;
}
.fd-nav-progress.slow .fd-nav-slow {
  display: flex;
}
.fd-nav-progress.slow .fd-nav-label {
  display: none;
}
.fd-nav-slow p {
  margin: 0;
}
.fd-nav-slow button {
  cursor: pointer;
  font: inherit;
  font-weight: 500;
  padding: 4px 16px;
  border-radius: 4px;
  border: 1px solid color-mix(in srgb, var(--fd-nav-primary, #0072B5) 50%, transparent);
  background: transparent;
  color: var(--fd-nav-primary-text, var(--fd-nav-primary, #0072B5));
}
.fd-nav-slow button:hover {
  background: color-mix(in srgb, var(--fd-nav-primary, #0072B5) 8%, transparent);
}
.fd-nav-slow button:focus-visible {
  outline: 2px solid var(--fd-nav-primary, #0072B5);
  outline-offset: 2px;
}
@media (prefers-reduced-motion: reduce) {
  .main-content,
  .fd-nav-progress.waiting .fd-nav-indicator {
    transition: none;
  }
  .fd-nav-bar::before {
    animation: none;
    width: 100%;
    opacity: 0.6;
  }
  .fd-nav-spinner {
    animation: none;
  }
}
"""

_ESM = """
const CSS = __CSS__

// Theme values copied from the page, which defines them on its own root.
const THEME = [
  ["--fd-nav-primary", "--mui-palette-primary-main"],
  ["--fd-nav-primary-text", "--mui-palette-primary-text"],
  ["--fd-nav-text", "--mui-palette-text-secondary"],
]

const NAV_LIST_CLASS = __NAV_LIST_CLASS__
const SECTION_NAV_CLASS = __SECTION_NAV_CLASS__

// Stands for the destination of a click on another section's rail item, menu
// item or drawer row, whose path the browser cannot tell but which is in no
// section shown.
const LEAVING = "\0"

// The section a path belongs to: its first segment, as sections own `/<route>/...`.
const sectionOf = (path) => (path ?? "").split("/").filter(Boolean)[0] ?? ""

// The elements under *node* with *className*, looking into shadow roots.
const findAll = (node, className, found = []) => {
  for (const el of node.querySelectorAll("*")) {
    if (el.classList.contains(className)) { found.push(el) }
    if (el.shadowRoot) { findAll(el.shadowRoot, className, found) }
  }
  return found
}

const UNRENDERED = new Set(["STYLE", "LINK", "SCRIPT", "TEMPLATE"])

// What shares *content* with *navs*: the siblings of each element from a
// navigation up to *content*, across shadow roots. Hiding them leaves the
// navigations in view, which hiding an ancestor could not: `opacity` cannot be
// undone below it, and Panel's panes set `visibility: visible` on their own.
const besides = (navs, content) => {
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
    for (const sibling of node.parentNode.children) {
      if (!path.has(sibling) && !UNRENDERED.has(sibling.tagName)) { found.add(sibling) }
    }
  }
  return [...found]
}

export function render({ model, el }) {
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
    const style = document.createElement("style")
    style.textContent = CSS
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
    overlay.prepend(style)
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

  // A section's own navigation stays in view while another of its pages loads,
  // so only the page beside it is hidden.
  const keepSectionNav = () => {
    const next = target()
    const content = root?.querySelector(".main-content")
    const within = next !== null && content != null && sectionOf(next) === sectionOf(shownPath)
    const navs = !within ? [] : keptNav.length && keptNav.every((nav) => nav.isConnected) ? keptNav : navSearched ? [] : search(content)
    const hide = navs.length ? besides(navs, content) : []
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
"""
_ESM = (
    _ESM.replace("__CSS__", json.dumps(_CSS))
    .replace("__NAV_LIST_CLASS__", json.dumps(NAV_LIST_CLASS))
    .replace("__SECTION_NAV_CLASS__", json.dumps(SECTION_NAV_CLASS))
)


class NavigationProgress(JSComponent):
    """Hides the page being left and shows the next one loading, from the click on.

    The browser starts it at once when a click, a key or the browser's back
    and forward lead somewhere else in the app, counts each start in
    ``requests`` and reports it to *on_request*. The server confirms each start
    once it has handled the event behind it, in ``acknowledged``, and names the navigation whose page it builds
    in ``loading_page``, so it ends when the latest page has shown, or at once when an
    event did not navigate after all. Retry asks to load that navigation's page again.

    A navigation within a section keeps that section's own navigation, marked
    with :data:`~panel_flowdash.sidebar.SECTION_NAV_CLASS`, in view: only the
    page beside it is hidden and shows loading.
    """

    requests = param.Integer(default=0, doc="Navigations started in the browser.")

    acknowledged = param.Integer(default=0, doc="The last of ``requests`` the server handled.")

    loading_page = param.Integer(
        default=0, doc="The navigation whose page the server is building, 0 when none."
    )

    loading_path = param.String(
        default="",
        doc="""
        The path of the page of ``loading_page``. While it is in the section
        shown, that section's navigation stays in view.""",
    )

    targets = param.String(
        default=NAVIGATION_TARGETS,
        constant=True,
        doc="""
        CSS selector of the elements whose click navigates.""",
    )

    idle_paths = param.List(
        default=[],
        item_type=str,
        doc="""
        Paths of the selected rail and drawer destinations: clicking one while
        the URL is exactly that path, without a query, opens nothing.""",
    )

    spinner_delay = param.Integer(
        default=300,
        doc="""
        Milliseconds before a spinner shows, so quick navigations don't flash it.""",
    )

    slow_after = param.Integer(
        default=15000,
        doc="""
        Milliseconds before saying the server is slow and offering a retry.""",
    )

    _esm = _ESM

    def __init__(
        self,
        on_retry: t.Callable[[int], object] | None = None,
        on_request: t.Callable[[int], object] | None = None,
        **params,
    ):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)
        self._on_retry = on_retry
        self._on_request = on_request

    def _handle_msg(self, msg) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "retry":
            callback, number = self._on_retry, msg.get("navigation")
        elif kind == "request":
            callback, number = self._on_request, msg.get("request")
        else:
            return
        if (
            callback is not None
            and isinstance(number, int)
            and not isinstance(number, bool)
            and number > 0
        ):
            callback(number)
