"""Hide the page being left and show that the next one is loading, starting in the browser."""

from __future__ import annotations

import json
import typing as t

import param
from panel.custom import JSComponent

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

_CSS = """
.main-content {
  transition: opacity 150ms ease-out;
}
:host([data-fd-navigating]) .main-content {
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
  inset: 0 0 auto 0;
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

export function render({ model, el }) {
  let root = null
  let overlay = null
  let observer = null
  let shown = false
  let spinnerTimer = null
  let slowTimer = null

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

  const place = () => {
    const scroll = root?.querySelector(".main-scroll")
    if (!scroll || overlay === null) { return }
    const rect = scroll.getBoundingClientRect()
    Object.assign(overlay.style, {
      top: `${rect.top}px`,
      left: `${rect.left}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
    })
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
    if (shown) { return }
    const target = pageRoot()
    if (target === null) { return }
    build(target)
    applyTheme()
    place()
    shown = true
    target.host.setAttribute("data-fd-navigating", "")
    overlay.classList.add("active")
    startTimers()
    observer = new ResizeObserver(place)
    const scroll = target.querySelector(".main-scroll")
    if (scroll) { observer.observe(scroll) }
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
    root?.host.removeAttribute("data-fd-navigating")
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

  const begin = () => {
    model.requests = model.requests + 1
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
    if (target !== null) { setTimeout(begin) }
  }
  const onKey = (event) => {
    if ((event.key !== "Enter" && event.key !== " ") || event.repeat) { return }
    const target = targetOf(event)
    noteRailMenu(event)
    // Focused links and buttons turn the key into a click; cards, menu items
    // and the drawer's rows act on it themselves.
    const focused = event.composedPath()[0]
    if (target !== null && !["A", "BUTTON"].includes(focused?.tagName)) { setTimeout(begin) }
  }
  const onPopState = () => setTimeout(begin)

  document.addEventListener("click", onClick, true)
  document.addEventListener("keydown", onKey, true)
  window.addEventListener("popstate", onPopState)
  model.on(["loading_page", "acknowledged", "requests"], sync)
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
""".replace("__CSS__", json.dumps(_CSS)).replace("__NAV_LIST_CLASS__", json.dumps(NAV_LIST_CLASS))


class NavigationProgress(JSComponent):
    """Hides the page being left and shows the next one loading, from the click on.

    The browser starts it at once when a click, a key or the browser's back
    and forward lead somewhere else in the app, and counts each start in
    ``requests``. The server confirms each start once it has handled the event
    behind it, in ``acknowledged``, and names the navigation whose page it builds
    in ``loading_page``, so it ends when the latest page has shown, or at once when an
    event did not navigate after all. Retry asks to load that navigation's page again.
    """

    requests = param.Integer(default=0, doc="Navigations started in the browser.")

    acknowledged = param.Integer(default=0, doc="The last of ``requests`` the server handled.")

    loading_page = param.Integer(
        default=0, doc="The navigation whose page the server is building, 0 when none."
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

    def __init__(self, on_retry: t.Callable[[int], object] | None = None, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)
        self._on_retry = on_retry

    def _handle_msg(self, msg) -> None:
        if not isinstance(msg, dict) or msg.get("type") != "retry" or self._on_retry is None:
            return
        navigation = msg.get("navigation")
        if isinstance(navigation, int) and not isinstance(navigation, bool) and navigation > 0:
            self._on_retry(navigation)
