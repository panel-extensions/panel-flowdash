import * as React from "react"
import {Icon, Tooltip} from "@mui/material"

// A compiled component's shadow root lacks the material-icons class.
export const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

export function MIcon({sx, fontSize, children, ...props}) {
  const size = fontSize === "small" ? 18 : "1.25rem"
  return <Icon baseClassName="fd-icon" {...props} sx={{...ICON_FONT, fontSize: size, ...sx}}>{children}</Icon>
}

// Plain spans avoid mounting a Material UI component for every glyph on every card.
export function Glyph({children}) {
  return <span className="mi" aria-hidden="true">{children}</span>
}

// Match panel-material-ui's description tooltips when tabbing past a control.
const DESCRIPTION_DELAY = 1000

export function Tip({title, children}) {
  return (
    <Tooltip title={title} arrow enterDelay={DESCRIPTION_DELAY} enterNextDelay={DESCRIPTION_DELAY}>
      {children}
    </Tooltip>
  )
}

export const ELLIPSIS = {overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap"}

export const GRID = {
  display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px",
  alignItems: "start",
}

export function cardSx(theme, selector) {
  const p = theme.palette
  return {
    fontFamily: theme.typography.fontFamily,
    color: p.text.primary,
    "& .mi": {...ICON_FONT, fontSize: "1.25rem", display: "inline-block"},
    [selector]: {
      boxSizing: "border-box", border: `1px solid ${p.divider}`, borderRadius: `${theme.shape.borderRadius}px`,
      background: `var(--fd-surface-card, ${p.background.paper})`, overflow: "hidden",
      transition: "box-shadow 0.15s, border-color 0.15s",
    },
    [`${selector}:hover`]: {boxShadow: "0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14)"},
    "& .card": {cursor: "pointer", color: p.text.primary, outline: "none", borderRadius: "inherit"},
    "& .card:focus-visible": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
  }
}
