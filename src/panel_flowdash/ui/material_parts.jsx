// The pieces PanelHeader, MetaLine, IconActions, ListRow and ListGroup draw with, so a
// header or a row shows its meta line and actions exactly as the standalone components do.
import * as React from "react"
import {useId, useLayoutEffect, useRef, useState} from "react"
import {
  Box, ButtonBase, Chip, Divider, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, Tooltip, Typography,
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

const CHIP_COLOR = {ok: "success", warning: "warning", error: "error", running: "info"}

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

function MetaItem({item, wrap}) {
  const color = item.status ? STATUS_COLOR[item.status] : TONE_COLOR[item.tone]
  if (item.chip) {
    return (
      <Chip
        className={item.status ? `fd-meta-chip fd-meta-chip-${item.status}` : "fd-meta-chip"}
        label={item.text}
        icon={item.icon ? <MIcon sx={{fontSize: "1rem"}}>{item.icon}</MIcon> : undefined}
        size="small"
        variant="outlined"
        color={CHIP_COLOR[item.status] ?? "default"}
        sx={{
          height: 20, fontSize: "inherit", verticalAlign: "middle", fontFamily: item.mono ? MONO : undefined,
          // Wrapped rows of chips would otherwise touch.
          my: wrap ? 0.25 : undefined,
        }}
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
      {/* An inline icon and a word joiner keep a wrapping line from breaking between the icon and
          its text; Blink ignores the joiner after an inline-block. */}
      {item.icon && <MIcon sx={{display: "inline", fontSize: "1rem", mr: 0.5, verticalAlign: "-0.2em"}}>{item.icon}</MIcon>}
      {item.icon && "\u2060"}
      {item.text}
    </Box>
  )
}

function Separator() {
  // The spaces let a wrapping line break between items rather than inside one.
  return <>{" "}<Box component="span" aria-hidden="true" sx={{mx: 0.5, color: "text.disabled"}}>·</Box>{" "}</>
}

// Secondary text in one line, ellipsised with the full text as a tooltip, or wrapped. A clipped
// line is a focus stop so keyboard users can read the tooltip, unless *focusable* is false
// because the line sits inside a button.
export function MetaLineView({items, tone = "secondary", wrap = false, size = "sm", focusable = true, className = "", sx}) {
  const ref = useRef(null)
  const clipped = useClipped(ref, !wrap, [items])
  if (!items.length) {
    return null
  }
  const line = (
    <Box
      ref={ref}
      className={`fd-meta-line ${className}`}
      tabIndex={clipped && focusable ? 0 : undefined}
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
          {index > 0 && (item.chip && items[index - 1].chip ? " " : <Separator />)}
          <MetaItem item={item} wrap={wrap} />
        </Box>
      ))}
    </Box>
  )
  const full = items.map((item) => item.text).filter(Boolean).join(" · ")
  return (
    <Tooltip title={full} arrow disableInteractive disableHoverListener={!clipped} disableFocusListener={!clipped || !focusable}>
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

// A row's icon and avatar pitch, and its vertical padding and gap in theme spacing units.
const ROW_SIZE = {sm: {icon: 18, tile: 32, tileIcon: 18}, md: {icon: 24, tile: 40, tileIcon: 20}}
const ROW_PADDING = {flush: 0, compact: 0.5, comfortable: 1.5}
const ROW_GAP = {flush: 1.5, compact: 1, comfortable: 1.5}
const ROW_INSET = 2

function RowLead({row, size, lead}) {
  const s = ROW_SIZE[size] ?? ROW_SIZE.md
  const avatar = row.avatar ?? "none"
  if (!row.icon && !row.initial) {
    return <Box aria-hidden="true" sx={{flex: "none", width: lead === "tile" ? s.tile : s.icon}} />
  }
  if (avatar === "none") {
    return (
      <Box
        className="fd-list-row-icon"
        aria-hidden="true"
        sx={{
          display: "flex", flex: "none", width: s.icon, height: s.icon, alignItems: "center", justifyContent: "center",
          color: row.muted ? "text.secondary" : "var(--mui-palette-primary-text, var(--mui-palette-primary-main))",
          typography: "body2", fontWeight: 500,
        }}
      >
        {row.icon ? <MIcon sx={{fontSize: s.icon}}>{row.icon}</MIcon> : row.initial}
      </Box>
    )
  }
  const solid = avatar === "solid"
  return (
    <Box
      className={`fd-list-row-avatar fd-list-row-avatar-${avatar}`}
      aria-hidden="true"
      sx={{
        display: "flex", flex: "none", width: s.tile, height: s.tile, alignItems: "center", justifyContent: "center",
        borderRadius: "8px", typography: "body1", fontWeight: 500,
        ...(solid
          ? {bgcolor: row.color || "grey.700", color: "#fff"}
          : {bgcolor: "action.selected", color: "var(--mui-palette-primary-text, var(--mui-palette-primary-main))"}),
      }}
    >
      {row.icon ? <MIcon sx={{fontSize: s.tileIcon}}>{row.icon}</MIcon> : row.initial}
    </Box>
  )
}

// One row: lead, title, meta line, description and detail, then its actions. A clickable
// row's lead and text are one button, named by its title and described by the lines below.
// With *lead* ("icon" or "tile") a row without an icon keeps that much room, so its text
// lines up with the rows that have one.
export function ListRowView({row, size = "md", density = "comfortable", inset = true, lead = true, onClick, onAction}) {
  const id = useId()
  const meta = row.meta ?? []
  const detail = row.detail ?? []
  const actions = row.actions ?? []
  const py = ROW_PADDING[density] ?? ROW_PADDING.comfortable
  const px = inset ? ROW_INSET : 0
  const lines = Boolean(row.description || detail.length)
  const describedBy = [meta.length && `${id}-meta`, row.description && `${id}-desc`, detail.length && `${id}-detail`]
    .filter(Boolean).join(" ")
  const body = (
    <>
      {(lead || row.icon || row.initial) && <RowLead row={row} size={size} lead={lead} />}
      <Box className="fd-list-row-text" sx={{flex: "1 1 auto", minWidth: 0, textAlign: "left"}}>
        <Typography
          component="div"
          id={`${id}-title`}
          className="fd-list-row-title"
          variant="body2"
          sx={{
            ...(row.wrap ? {overflowWrap: "anywhere"} : ELLIPSIS), lineHeight: "20px",
            ...(row.muted ? {color: "text.secondary"} : {color: "text.primary", fontWeight: 500}),
          }}
        >
          {row.title}
        </Typography>
        {meta.length > 0 && (
          <Box id={`${id}-meta`}>
            <MetaLineView items={meta} wrap={row.meta_wrap} focusable={!onClick} className="fd-list-row-meta" />
          </Box>
        )}
        {row.description && (
          <Typography
            component="div"
            id={`${id}-desc`}
            className="fd-list-row-description"
            sx={{
              color: "text.secondary", fontSize: "var(--fd-text-md, 0.8125rem)", lineHeight: "18px",
              letterSpacing: "0.2px", overflowWrap: "anywhere", mt: 0.25,
            }}
          >
            {row.description}
          </Typography>
        )}
        {detail.length > 0 && (
          <Box id={`${id}-detail`} sx={{mt: 0.5}}>
            <MetaLineView items={detail} wrap className="fd-list-row-detail" />
          </Box>
        )}
      </Box>
    </>
  )
  const mainSx = {
    display: "flex", alignItems: lines ? "flex-start" : "center", gap: ROW_GAP[density] ?? ROW_GAP.comfortable,
    flex: "1 1 auto", minWidth: 0, py, pl: px, pr: actions.length ? 1 : px, boxSizing: "border-box",
  }
  const mainClass = row.class ? `fd-list-row-main ${row.class}` : "fd-list-row-main"
  return (
    <Box
      className={`fd-list-row${row.muted ? " fd-muted" : ""}${onClick ? " fd-clickable" : ""}`}
      data-name={row.name}
      sx={{display: "flex", alignItems: "center", width: "100%", minWidth: 0, color: "text.primary"}}
    >
      {onClick ? (
        <ButtonBase
          className={mainClass}
          aria-labelledby={row.label ? undefined : `${id}-title`}
          aria-label={row.label || undefined}
          aria-describedby={describedBy || undefined}
          onClick={onClick}
          sx={{
            ...mainSx, justifyContent: "flex-start", font: "inherit", color: "inherit",
            "&:hover": {bgcolor: "action.hover"},
            "&.Mui-focusVisible": {outline: "2px solid", outlineColor: "primary.main", outlineOffset: "-2px"},
          }}
        >
          {body}
        </ButtonBase>
      ) : (
        <Box className={mainClass} sx={mainSx}>{body}</Box>
      )}
      {actions.length > 0 && (
        <Box sx={{flex: "none", pr: inset ? 1 : 0, py: 0.5}}>
          <IconActionsView actions={actions} size="sm" onAction={onAction} />
        </Box>
      )}
    </Box>
  )
}

export {Box, Divider, MONO, ELLIPSIS, Typography, DESCRIPTION_DELAY}
