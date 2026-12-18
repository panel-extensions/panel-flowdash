const KEY_ROLES = new Set([
  "combobox", "listbox", "option", "menu", "menuitem", "textbox", "spinbutton", "slider",
])
const FULLSCREEN_LABELS = new Set(["Full screen", "Exit full screen"])

function typing(target) {
  const tag = target?.tagName
  return (
    tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!target?.isContentEditable ||
    KEY_ROLES.has(target?.getAttribute?.("role"))
  )
}

function inDialog(path) {
  return path.some((node) => node instanceof Element && (
    node.getAttribute("role") === "dialog" || node.getAttribute("aria-modal") === "true"
  ))
}

function inCodePanel(path) {
  return path.some((node) => node instanceof Element && node.classList.contains("fd-code-panel"))
}

function findDeep(selector, root = document) {
  const hit = root.querySelector(selector)
  if (hit) { return hit }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      const inner = findDeep(selector, el.shadowRoot)
      if (inner) { return inner }
    }
  }
  return null
}

function canvasSelection(root = document) {
  for (const el of root.querySelectorAll(".react-flow__node.selected, .react-flow__edge.selected")) {
    if (el.getClientRects().length) {
      return true
    }
  }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot && canvasSelection(el.shadowRoot)) {
      return true
    }
  }
  return false
}

function isFullscreenLabel(el) {
  const label = el?.querySelector?.(".MuiTypography-body2")?.textContent?.trim()
  return FULLSCREEN_LABELS.has(label)
}

export function render({model}) {
  let selectedAtEscape = false
  let clearedInert = []
  let pendingEnter = false

  const cancelPending = () => {
    pendingEnter = false
  }

  const runPending = (tries = 10) => {
    if (!pendingEnter) { return }
    const dlg = findDeep(".pmui-command-palette-dialog")
    const chosen = dlg?.querySelector('.pmui-command-palette-item[aria-selected="true"]')
    if (chosen) {
      pendingEnter = false
      chosen.click()
    } else if (model.palette_open && tries > 0) {
      requestAnimationFrame(() => runPending(tries - 1))
    }
  }

  const onItemsLoaded = () => {
    if (model.items_loaded && pendingEnter) {
      // Wait a tick for React to re-render the new items and highlight the top match.
      requestAnimationFrame(() => requestAnimationFrame(() => runPending()))
    }
  }

  const restoreInert = () => {
    const inFullscreen = Boolean(findDeep("[data-pmui-fullscreen]"))
    if (inFullscreen) {
      for (const node of clearedInert) {
        node.inert = true
      }
    }
    clearedInert = []
  }

  // While a dashboard is in full screen, Fullscreen marks the page header
  // inert, which makes the palette's portaled dialog inside the header
  // unfocusable. Release inert on its ancestors while the dialog is open.
  const releaseInertForDialog = (tries = 20) => {
    const dlg = findDeep(".pmui-command-palette-dialog")
    if (!dlg) {
      if (model.palette_open && tries > 0) {
        requestAnimationFrame(() => releaseInertForDialog(tries - 1))
      }
      return
    }
    for (let node = dlg; node && node !== document.body; node = node.parentNode ?? node.host) {
      if (node instanceof HTMLElement && node.inert) {
        node.inert = false
        clearedInert.push(node)
      }
    }
    if (clearedInert.length) {
      dlg.querySelector('input[role="combobox"]')?.focus()
    }
  }

  const onPaletteOpen = () => {
    if (model.palette_open) {
      releaseInertForDialog()
    } else {
      cancelPending()
      restoreInert()
    }
  }

  const onCaptureKey = (event) => {
    if (event.key === "Escape") {
      selectedAtEscape = model.editing && canvasSelection()
      cancelPending()
      return
    }
    if (event.key === "Enter") {
      const path = event.composedPath()
      const dlg = path.find((n) => n instanceof Element && n.classList.contains("pmui-command-palette-dialog"))
      if (dlg) {
        if (!model.items_loaded) {
          // Pressed Enter before on_open returned items; wait for them instead of
          // running a premature fallback (or doing nothing).
          const input = dlg.querySelector('input[role="combobox"]')
          if (input?.value) {
            event.preventDefault()
            event.stopPropagation()
            pendingEnter = true
            input.addEventListener("input", cancelPending, {once: true})
          }
          return
        }
        const active = dlg.querySelector('.pmui-command-palette-item[aria-selected="true"]')
        if (isFullscreenLabel(active)) {
          document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
        }
      }
    }
  }

  const onCaptureClick = (event) => {
    const path = event.composedPath()
    const item = path.find((n) => n instanceof Element && n.classList.contains("pmui-command-palette-item"))
    if (isFullscreenLabel(item)) {
      document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
    }
  }

  const onDocumentKey = (event) => {
    if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) {
      return
    }
    const path = event.composedPath()
    if (typing(path[0]) || inDialog(path)) {
      return
    }
    const key = (event.key || "").toLowerCase()
    if (key === "f" && !event.shiftKey && !model.editing) {
      document.dispatchEvent(new CustomEvent("pmui:fullscreen-toggle", {cancelable: true}))
    } else if (event.key === "Escape" && !event.shiftKey && model.editing) {
      if (inCodePanel(path)) {
        path[0].blur?.()
      } else {
        model.send_msg({type: "shortcut", name: selectedAtEscape ? "deselect" : "escape"})
      }
    }
  }

  model.on("palette_open", onPaletteOpen)
  model.on("items_loaded", onItemsLoaded)
  window.addEventListener("keydown", onCaptureKey, true)
  window.addEventListener("click", onCaptureClick, true)
  document.addEventListener("keydown", onDocumentKey)
  model.on("remove", () => {
    cancelPending()
    restoreInert()
    model.off("palette_open", onPaletteOpen)
    model.off("items_loaded", onItemsLoaded)
    window.removeEventListener("keydown", onCaptureKey, true)
    window.removeEventListener("click", onCaptureClick, true)
    document.removeEventListener("keydown", onDocumentKey)
  })
}
