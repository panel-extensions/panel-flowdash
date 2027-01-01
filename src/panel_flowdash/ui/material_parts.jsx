// The pieces PanelHeader, MetaLine and IconActions draw with, so a header shows
// its meta line and actions exactly as the standalone components do.
import * as React from "react"
import {useLayoutEffect, useRef, useState} from "react"
import {
  Box, Chip, Divider, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, Tooltip, Typography,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

const MONO = '"Roboto Mono", ui-monospace, monospace'

const ELLIPSIS = {overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap"}

// As panel-material-ui's description tooltips, so tabbing past a button does not open one.
const DESCRIPTION_DELAY = 1000

export const STATUS_COLOR = {
  ok: "success.main", warning: "warning.main", error: "error.main", running: "info.main", idle: "text.disabled",
}

const TONE_COLOR = {secondary: "text.secondary", primary: "text.primary"}

// The button and icon pitch of each action size; sm matches a close button in a panel's bar.
const ACTION_SIZE = {sm: {box: 28, icon: 18}, md: {box: 36, icon: 20}}

const TOUCH_TARGET = 44

export function MIcon({sx, children, ...props}) {
  return <Icon baseClassName="fd-icon" aria-hidden="true" {...props} sx={{...ICON_FONT, ...sx}}>{children}</Icon>
}

export function Tip({title, delay = DESCRIPTION_DELAY, children}) {
  // Not interactive, so a tooltip over the next button never takes its click.
  return (
    <Tooltip title={title} arrow disableInteractive enterDelay={delay} enterNextDelay={delay}>
      {children}
    </Tooltip>
  )
}

// Focusable and named, so the status is not only in a hover tooltip.
export function StatusDot({status, label}) {
  return (
    <Tooltip title={label} arrow disableInteractive>
      <Box
        component="span"
        className={`fd-status-dot fd-status-${status}`}
        tabIndex={0}
        role="img"
        aria-label={`Status: ${label}`}
        sx={{
          display: "block", flex: "none", width: 8, height: 8, m: 0.5, borderRadius: "50%",
          bgcolor: STATUS_COLOR[status] ?? STATUS_COLOR.idle,
          "&:focus-visible": {outline: "2px solid", outlineColor: "primary.main", outlineOffset: "2px"},
        }}
      />
    </Tooltip>
  )
}

function useClipped(ref, active, deps) {
  const [clipped, setClipped] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current
    if (!active || el == null) {
      setClipped(false)
      return
    }
    const check = () => setClipped(el.scrollWidth > el.clientWidth + 1)
    check()
    const observer = new ResizeObserver(check)
    observer.observe(el)
    return () => observer.disconnect()
  }, [active, ...deps])
  return clipped
}

function MetaItem({item}) {
  const color = item.status ? STATUS_COLOR[item.status] : TONE_COLOR[item.tone]
  if (item.chip) {
    return (
      <Chip
        className="fd-meta-chip"
        label={item.text}
        icon={item.icon ? <MIcon sx={{fontSize: "1rem"}}>{item.icon}</MIcon> : undefined}
        size="small"
        variant="outlined"
        sx={{height: 20, fontSize: "inherit", verticalAlign: "middle", fontFamily: item.mono ? MONO : undefined}}
      />
    )
  }
  return (
    <Box
      component="span"
      className={item.status ? `fd-meta-status fd-meta-status-${item.status}` : "fd-meta-item"}
      sx={{color, fontWeight: item.status ? 500 : undefined, fontFamily: item.mono ? MONO : undefined}}
    >
      {item.status && (
        <Box
          component="span"
          aria-hidden="true"
          sx={{
            display: "inline-block", width: 8, height: 8, mr: 1, borderRadius: "50%",
            bgcolor: STATUS_COLOR[item.status], verticalAlign: "0.05em",
          }}
        />
      )}
      {item.icon && <MIcon sx={{fontSize: "1rem", mr: 0.5, verticalAlign: "-0.2em"}}>{item.icon}</MIcon>}
      {item.text}
    </Box>
  )
}

function Separator() {
  return <Box component="span" aria-hidden="true" sx={{mx: 1, color: "text.disabled"}}>·</Box>
}

// Secondary text in one line, ellipsised with the full text as a tooltip, or wrapped.
export function MetaLineView({items, tone = "secondary", wrap = false, size = "sm", className = "", sx}) {
  const ref = useRef(null)
  const clipped = useClipped(ref, !wrap, [items])
  if (!items.length) {
    return null
  }
  const line = (
    <Box
      ref={ref}
      className={`fd-meta-line ${className}`}
      tabIndex={clipped ? 0 : undefined}
      sx={{
        minWidth: 0,
        color: TONE_COLOR[tone],
        typography: size === "md" ? "body2" : "caption",
        lineHeight: size === "md" ? "20px" : "18px",
        ...(wrap ? {overflowWrap: "anywhere"} : ELLIPSIS),
        ...sx,
      }}
    >
      {items.map((item, index) => (
        <Box component="span" key={index}>
          {index > 0 && <Separator />}
          <MetaItem item={item} />
        </Box>
      ))}
    </Box>
  )
  const full = items.map((item) => item.text).filter(Boolean).join(" · ")
  return (
    <Tooltip title={full} arrow disableInteractive disableHoverListener={!clipped} disableFocusListener={!clipped}>
      {line}
    </Tooltip>
  )
}

function ActionButton({action, size, touch, onAction}) {
  const pitch = ACTION_SIZE[size] ?? ACTION_SIZE.sm
  const box = touch ? TOUCH_TARGET : pitch.box
  const button = (
    <IconButton
      aria-label={action.label}
      className={`fd-action fd-action-${action.name} ${action.class ?? ""}`}
      disabled={action.disabled}
      size="small"
      onClick={() => onAction(action.name)}
      sx={{
        flex: "none", width: box, height: box, minWidth: box, p: 0,
        color: action.danger ? "error.main" : "text.secondary",
      }}
    >
      <MIcon sx={{fontSize: pitch.icon}}>{action.icon}</MIcon>
    </IconButton>
  )
  // A disabled button fires no events, so its tooltip needs a wrapper to hover.
  return (
    <Tip title={action.label}>
      {action.disabled ? <span>{button}</span> : button}
    </Tip>
  )
}

function OverflowMenu({items, label, size, touch, className, onAction}) {
  const [anchor, setAnchor] = useState(null)
  const pitch = ACTION_SIZE[size] ?? ACTION_SIZE.sm
  const box = touch ? TOUCH_TARGET : pitch.box
  const safe = items.filter((item) => !item.danger)
  const danger = items.filter((item) => item.danger)
  const withIcons = items.some((item) => item.icon)
  const entry = (item) => (
    <MenuItem
      key={item.name}
      className={`fd-action-item fd-action-${item.name}`}
      disabled={item.disabled}
      onClick={() => { setAnchor(null); onAction(item.name) }}
      sx={{minHeight: 36, color: item.danger ? "error.main" : undefined}}
    >
      {withIcons && (
        <ListItemIcon sx={{minWidth: 36, color: item.danger ? "error.main" : "action.active"}}>
          {item.icon && <MIcon sx={{fontSize: "1.25rem"}}>{item.icon}</MIcon>}
        </ListItemIcon>
      )}
      <ListItemText>{item.label}</ListItemText>
    </MenuItem>
  )
  return (
    <Box component="span" className={className} sx={{display: "inline-flex", flex: "none"}}>
      <Tip title={label}>
        <IconButton
          aria-label={label}
          aria-haspopup="menu"
          aria-expanded={anchor ? "true" : "false"}
          className="fd-actions-menu"
          size="small"
          onClick={(event) => setAnchor(event.currentTarget)}
          sx={{flex: "none", width: box, height: box, minWidth: box, p: 0, color: "text.secondary"}}
        >
          <MIcon sx={{fontSize: pitch.icon}}>more_vert</MIcon>
        </IconButton>
      </Tip>
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {safe.map(entry)}
        {safe.length > 0 && danger.length > 0 && <Divider />}
        {danger.map(entry)}
      </Menu>
    </Box>
  )
}

// One icon button per action; menu actions, and all but pinned ones when folded, go in an overflow menu.
export function IconActionsView({
  actions, size = "sm", touch = false, folded = false, menuLabel = "More actions", menuClass = "", onAction,
}) {
  const inMenu = (action) => action.menu || (folded && !action.pin)
  const buttons = actions.filter((action) => !inMenu(action))
  const items = actions.filter(inMenu)
  if (!actions.length) {
    return null
  }
  return (
    <Box className="fd-icon-actions" sx={{display: "flex", alignItems: "center", flex: "none", gap: "4px"}}>
      {buttons.filter((action) => !action.pin).map((action) => (
        <ActionButton key={action.name} action={action} size={size} touch={touch} onAction={onAction} />
      ))}
      {items.length > 0 && (
        <OverflowMenu
          items={items} label={menuLabel} size={size} touch={touch} className={menuClass} onAction={onAction}
        />
      )}
      {buttons.filter((action) => action.pin).map((action) => (
        <ActionButton key={action.name} action={action} size={size} touch={touch} onAction={onAction} />
      ))}
    </Box>
  )
}

// The width of the element *ref* points at, followed as it resizes.
export function useWidth(ref) {
  const [width, setWidth] = useState(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (el == null) {
      return
    }
    const observer = new ResizeObserver(() => setWidth(el.clientWidth))
    setWidth(el.clientWidth)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return width
}

export {Box, Divider, MONO, ELLIPSIS, Typography, DESCRIPTION_DELAY}
