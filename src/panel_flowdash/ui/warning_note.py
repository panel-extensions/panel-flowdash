"""The note a tile shows when a provenance warns about its numbers, e.g. that a row limit cut them."""

from __future__ import annotations

import param
from panel.custom import JSComponent

#: Below this tile width the note shows only its icon.
NARROW_TILE_WIDTH = 240

#: The widest the note's label gets, in pixels, and as a share of the tile's width.
LABEL_MAX_WIDTH = 220
LABEL_MAX_SHARE = 50


class WarningNote(JSComponent):
    """A warning icon and its short ``label``, which a click or tap discloses the ``detail`` of.

    It is a button named "Warning: <label>", described by the detail, which
    opens on hover, on keyboard focus and on a click or tap, and closes on
    a second click, Escape or a click elsewhere. One note is open at a
    time, and an Escape that closes one goes no further, so it does not
    also leave edit mode. Its label is ellipsised at
    half the tile's width and hidden on a tile narrower than
    :data:`NARROW_TILE_WIDTH`, which the tile's container query tells.
    """

    label = param.String(default="", doc="The short label, e.g. 'First 100,000 rows'.")

    detail = param.String(default="", doc="The sentence the note discloses.")

    icon = param.String(default="warning", doc="A Material icon name.")

    _esm = """
let counter = 0
// The close function of the note open now, so that opening another closes it.
let current = null

function render({ model, el }) {
  const id = `fd-warning-detail-${++counter}`
  const button = document.createElement("button")
  button.type = "button"
  button.className = "note"
  const icon = document.createElement("span")
  icon.className = "mi"
  icon.setAttribute("aria-hidden", "true")
  const label = document.createElement("span")
  label.className = "label"
  button.append(icon, label)
  const detail = document.createElement("div")
  detail.id = id
  detail.className = "detail"
  detail.setAttribute("role", "tooltip")
  detail.setAttribute("popover", "manual")
  el.append(button, detail)

  let pinned = false
  let hovered = false
  let focused = false

  function place() {
    const rect = button.getBoundingClientRect()
    const width = detail.offsetWidth
    const left = Math.max(8, Math.min(rect.left + rect.width / 2 - width / 2, window.innerWidth - width - 8))
    let top = rect.bottom + 6
    if (top + detail.offsetHeight > window.innerHeight - 8) {
      top = Math.max(8, rect.top - detail.offsetHeight - 6)
    }
    detail.style.left = `${left}px`
    detail.style.top = `${top}px`
  }

  function escape(event) {
    if (event.key === "Escape" && detail.matches(":popover-open")) {
      event.stopPropagation()
      close()
    }
  }

  function update() {
    const open = Boolean(model.detail) && (pinned || hovered || focused)
    button.setAttribute("aria-expanded", open ? "true" : "false")
    if (open === detail.matches(":popover-open")) {
      if (open) { place() }
      return
    }
    if (open) {
      if (current && current !== close) { current() }
      current = close
      detail.showPopover()
      place()
      document.addEventListener("keydown", escape, true)
    } else {
      if (current === close) { current = null }
      detail.hidePopover()
      document.removeEventListener("keydown", escape, true)
    }
  }

  function close() {
    pinned = hovered = focused = false
    update()
  }

  function sync() {
    icon.textContent = model.icon || "warning"
    label.textContent = model.label
    detail.textContent = model.detail
    button.setAttribute("aria-label", `Warning: ${model.label}`)
    if (model.detail) {
      button.setAttribute("aria-describedby", id)
    } else {
      button.removeAttribute("aria-describedby")
    }
    update()
  }

  button.addEventListener("click", (event) => {
    event.stopPropagation()
    // Safari does not focus a button on click.
    button.focus({preventScroll: true})
    // The first click keeps a note open that hover or focus opened, the second closes it.
    if (pinned) {
      pinned = hovered = focused = false
    } else {
      pinned = true
    }
    update()
  })
  button.addEventListener("pointerenter", (event) => {
    if (event.pointerType === "mouse") { hovered = true; update() }
  })
  button.addEventListener("pointerleave", (event) => {
    if (event.pointerType === "mouse") { hovered = false; update() }
  })
  button.addEventListener("focus", () => {
    if (button.matches(":focus-visible")) { focused = true; update() }
  })
  button.addEventListener("blur", () => { focused = false; update() })
  function outside(event) {
    if (!event.composedPath().includes(el)) { close() }
  }
  function moved() {
    if (detail.matches(":popover-open")) { close() }
  }
  document.addEventListener("pointerdown", outside, true)
  window.addEventListener("scroll", moved, true)
  window.addEventListener("resize", moved)
  model.on("remove", () => {
    if (current === close) { current = null }
    document.removeEventListener("keydown", escape, true)
    document.removeEventListener("pointerdown", outside, true)
    window.removeEventListener("scroll", moved, true)
    window.removeEventListener("resize", moved)
  })

  sync()
  model.on(["label", "detail", "icon"], sync)
}
export default { render }
"""

    _stylesheets = [  # noqa: RUF012
        f"""
:host {{ display: flex; min-width: 0; }}
.note {{
  align-items: center; background: transparent; border: none; border-radius: 4px;
  box-sizing: border-box; color: var(--mui-palette-text-secondary, rgba(0, 0, 0, 0.6)); cursor: pointer;
  display: inline-flex; font: inherit; font-size: 13px; gap: 4px; line-height: 1;
  margin: 0; min-height: 24px; min-width: 24px; padding: 0 3px;
}}
.note:hover {{ background: var(--mui-palette-action-hover, rgba(0, 0, 0, 0.04)); }}
.note:focus {{ outline: none; }}
.note:focus-visible {{ outline: 2px solid var(--mui-palette-warning-main, #ed6c02); outline-offset: 0; }}
.mi {{
  color: var(--mui-palette-warning-main, #ed6c02); flex: none; font-family: 'Material Icons'; font-weight: normal; font-style: normal; font-size: 18px;
  line-height: 1; letter-spacing: normal; text-transform: none; white-space: nowrap;
  -webkit-font-smoothing: antialiased; font-feature-settings: 'liga';
}}
.label {{
  max-width: min({LABEL_MAX_SHARE}cqi, {LABEL_MAX_WIDTH}px); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap;
}}
@container (max-width: {NARROW_TILE_WIDTH - 0.02}px) {{
  .label {{ display: none; }}
}}
.detail {{
  background: rgba(97, 97, 97, 0.94); border: none; border-radius: 4px; color: #fff;
  font-family: var(--mui-typography-fontFamily, Roboto, Helvetica, Arial, sans-serif);
  font-size: 12px; inset: auto; line-height: 1.4; margin: 0; max-width: 300px;
  padding: 4px 8px; position: fixed;
}}
"""
    ]

    @property
    def estimated_width(self) -> str:
        """A CSS length for the note's width, for laying out the tile's hover actions beside it."""
        text = round(len(self.label) * 7)
        return f"calc(29px + min({text}px, {LABEL_MAX_SHARE}cqi, {LABEL_MAX_WIDTH}px))"


__all__ = ["NARROW_TILE_WIDTH", "WarningNote"]
