"""Hide the page being left and show that the next one is loading, starting in the browser."""

from __future__ import annotations

import json
import typing as t

import param
from panel.custom import JSComponent

# What starts a navigation when clicked: in-app links (the breadcrumb's
# segments and links in content), the rail's items and the asset cards of
# Browse and the asset pages.
NAVIGATION_TARGETS = ", ".join(
    (
        "a[href]",
        ".pmui-rail-item",
        ".flowdash-dashboard-card > [role=button]",
    )
)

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

  const navigating = () => model.page_loading || model.requests > model.acknowledged
  const sync = () => navigating() ? show() : hide()

  function retry() {
    overlay.classList.remove("slow")
    startTimers()
    overlay.classList.add("waiting")
    model.send_msg({type: "retry"})
  }

  const begin = () => {
    model.requests = model.requests + 1
    sync()
  }

  const navigates = (target) => {
    if (target.matches('[aria-current="page"], .Mui-selected, [aria-haspopup], [aria-expanded], [disabled], [aria-disabled="true"]')) {
      return false
    }
    if (target.tagName !== "A") { return true }
    const href = target.getAttribute("href")
    if (!href || href.startsWith("#") || target.hasAttribute("download")) { return false }
    if (target.target && target.target !== "_self") { return false }
    const url = new URL(target.href, window.location.href)
    if (url.origin !== window.location.origin) { return false }
    return url.pathname !== window.location.pathname || url.search !== window.location.search
  }

  const targetOf = (event) => {
    for (const node of event.composedPath()) {
      if (node === overlay) { return null }
      if (node instanceof Element && node.matches(model.targets)) {
        return navigates(node) ? node : null
      }
    }
    return null
  }

  // Captured, so a handler stopping the event cannot hide it, and started after
  // the event's own handlers: the click reaches the server before the request.
  const onClick = (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) { return }
    if (targetOf(event) !== null) { setTimeout(begin) }
  }
  const onKey = (event) => {
    if (event.key !== "Enter" || event.repeat) { return }
    const target = targetOf(event)
    // Links and buttons turn Enter into a click; the cards handle the key.
    if (target !== null && !["A", "BUTTON"].includes(target.tagName)) { setTimeout(begin) }
  }
  const onPopState = () => setTimeout(begin)

  document.addEventListener("click", onClick, true)
  document.addEventListener("keydown", onKey, true)
  window.addEventListener("popstate", onPopState)
  model.on(["page_loading", "acknowledged", "requests"], sync)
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
""".replace("__CSS__", json.dumps(_CSS))


class NavigationProgress(JSComponent):
    """Hides the page being left and shows the next one loading, from the click on.

    The browser starts it at once when a click, a key or the browser's back
    and forward lead somewhere else in the app, and counts each start in
    ``requests``. The server confirms each start once it has handled the event
    behind it, in ``acknowledged``, and holds ``page_loading`` while a navigation's
    page builds, so it ends when the latest page has shown, or at once when an
    event did not navigate after all.
    """

    requests = param.Integer(default=0, doc="Navigations started in the browser.")

    acknowledged = param.Integer(default=0, doc="The last of ``requests`` the server handled.")

    page_loading = param.Boolean(
        default=False, doc="Whether the server is building the next page."
    )

    targets = param.String(
        default=NAVIGATION_TARGETS,
        constant=True,
        doc="""
        CSS selector of the elements whose click navigates.""",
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

    def __init__(self, on_retry: t.Callable[[], object] | None = None, **params):
        super().__init__(width=0, height=0, margin=0, styles={"display": "none"}, **params)
        self._on_retry = on_retry

    def _handle_msg(self, msg) -> None:
        if isinstance(msg, dict) and msg.get("type") == "retry" and self._on_retry is not None:
            self._on_retry()
