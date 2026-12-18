import {useEffect, useState} from "react"
import {
  Badge, Box, Chip, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, Tooltip, Typography,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

const ELLIPSIS = {overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap"}

const ACTION_SX = {color: "text.secondary", flex: "none"}

// Notes are quiet icons with their text as the tooltip, so they take no line of
// their own; the label stays for screen readers. The size is tile.py's _NOTE_SIZE,
// which places the notes of an untitled tile; change both together.
const NOTE_SX = {
  height: 22,
  width: 22,
  border: "none",
  backgroundColor: "transparent",
  color: "text.secondary",
  cursor: "default",
  "&.MuiChip-clickable:hover, &.MuiChip-clickable:active": {backgroundColor: "transparent"},
  "& .MuiTouchRipple-root": {display: "none"},
  "& .MuiChip-label": {
    position: "absolute", width: "1px", height: "1px", padding: 0, overflow: "hidden",
    clip: "rect(0 0 0 0)", whiteSpace: "nowrap",
  },
  "& .MuiChip-icon": {fontSize: "1.25rem", color: "text.secondary", m: 0},
}

// As panel-material-ui's description tooltips, so tabbing past an action does not open one.
const DESCRIPTION_DELAY = 1000

function Tip({title, children}) {
  return (
    <Tooltip title={title} arrow enterDelay={DESCRIPTION_DELAY} enterNextDelay={DESCRIPTION_DELAY}>
      {children}
    </Tooltip>
  )
}

function MIcon({sx, children, ...props}) {
  return <Icon baseClassName="fd-icon" {...props} sx={{...ICON_FONT, ...sx}}>{children}</Icon>
}

// The tinted chip with a leading dot of panel_flowdash.ui.tile.status_chip_sx.
function statusSx(color) {
  const main = `var(--mui-palette-${color}-main)`
  return {
    alignItems: "center",
    bgcolor: `color-mix(in srgb, ${main} 16%, transparent)`,
    borderRadius: "12px",
    color: "text.primary",
    display: "inline-flex",
    flex: "none",
    fontSize: "0.75rem",
    fontWeight: 500,
    gap: "8px",
    lineHeight: "20px",
    px: 1,
    whiteSpace: "nowrap",
    "&::before": {bgcolor: `${color}.main`, borderRadius: "50%", content: '""', height: 8, width: 8},
  }
}

function px(margin) {
  return (margin || [0, 0, 0, 0]).map((m) => `${m}px`).join(" ")
}

// Lets the view fill the body as a Panel column would, see panel-material-ui's apply_flex.
function fill(view) {
  if (view == null) {
    return
  }
  const sizing = view.box_sizing()
  const basis = sizing.height != null ? `${sizing.height}px` : "auto"
  const flex = {auto: `0 0 ${basis}`, fixed: `0 0 ${basis}`, fit: "1 1 auto", min: "0 1 auto", max: "1 0 0px"}[sizing.height_policy]
  const align_self = sizing.width_policy === "max" ? "stretch" : sizing.halign
  view.parent_style.replace(":host", {flex, align_self})
  if (sizing.width_policy === "max") {
    view.parent_style.append(":host", {width: "auto"})
  }
}

const COUNT_SX = {
  "& .MuiBadge-badge": {fontSize: "var(--fd-text-xs, 0.6875rem)", height: 14, minWidth: 14, px: "2px", top: 2, right: 2},
}

function Note({note, warning, send}) {
  if (note.kind === "warning") {
    return warning
  }
  const icon = <MIcon sx={note.count ? {fontSize: "1.25rem"} : undefined}>{note.icon}</MIcon>
  const chip = (
    <Chip
      className={(note.classes || []).join(" ")}
      label={note.label}
      icon={note.count ? <Badge badgeContent={note.count} color="primary" sx={COUNT_SX}>{icon}</Badge> : icon}
      size="small"
      variant="outlined"
      aria-label={note.description || note.label}
      onClick={note.action ? () => send({type: "note", action: note.action}) : () => {}}
      sx={note.action ? {...NOTE_SX, cursor: "pointer"} : NOTE_SX}
    />
  )
  return note.description ? <Tip title={note.description}>{chip}</Tip> : chip
}

function MoreMenu({items, label, onAction}) {
  const [anchor, setAnchor] = useState(null)
  return (
    <>
      <Tip title={`More for ${label}`}>
        <IconButton
          aria-label={`More for ${label}`}
          aria-haspopup="menu"
          aria-expanded={anchor ? "true" : "false"}
          size="small"
          sx={ACTION_SX}
          onClick={(event) => setAnchor(event.currentTarget)}
        >
          <MIcon sx={{fontSize: "1.25rem"}}>more_vert</MIcon>
        </IconButton>
      </Tip>
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {items.map((item, index) => (
          <MenuItem
            key={index}
            onClick={() => { setAnchor(null); onAction(item.action) }}
          >
            {item.icon && <ListItemIcon><MIcon sx={{fontSize: "1.25rem"}}>{item.icon}</MIcon></ListItemIcon>}
            {!item.icon && items.some((other) => other.icon) ? <ListItemIcon/> : null}
            <ListItemText>{item.label}</ListItemText>
          </MenuItem>
        ))}
      </Menu>
    </>
  )
}

// Bokeh sizes the plot and its canvas from their transformed bounds. Use
// the CSS size instead so it doesn't shrink them a second time in Split.
function plotElements(view, plots) {
  if (view?.canvas_view) {
    plots.add(view.el)
    plots.add(view.canvas_view.el)
  } else {
    for (const child of view?.child_views ?? []) { plotElements(child, plots) }
  }
}

function plotBox() {
  const box = Element.prototype.getBoundingClientRect.call(this)
  if (Math.round(box.width) === this.offsetWidth) { return box }
  return new DOMRect(box.x, box.y, this.offsetWidth, this.offsetHeight)
}

export function render({model, view}) {
  const [title] = model.useState("title")
  const [subtitle] = model.useState("subtitle")
  const [label] = model.useState("label")
  const [titled] = model.useState("titled")
  const [chrome] = model.useState("chrome")
  const [status] = model.useState("status_color")
  const [statusLabel] = model.useState("status_label")
  const [stale] = model.useState("stale")
  const [inspectable] = model.useState("inspectable")
  const [menu] = model.useState("menu")
  const [notes] = model.useState("notes")
  const [headerMargin] = model.useState("header_margin")
  const [notesMargin] = model.useState("notes_margin")
  const [bodyMargin] = model.useState("body_margin")
  const [expanded] = model.useState("expanded")
  const object = model.get_child("object")
  const warning = model.get_child("warning")
  const dialog = model.get_child("dialog")

  useEffect(() => {
    let plots = new Set()
    const handler = () => {
      const child = view.get_child_view(model.object)
      fill(child)
      if (chrome || !view.el.closest(".muuri-grid-item")) { return }
      const current = new Set()
      plotElements(child, current)
      for (const el of current) {
        if (!plots.has(el)) { el.getBoundingClientRect = plotBox }
      }
      for (const el of plots) {
        if (!current.has(el)) { delete el.getBoundingClientRect }
      }
      plots = current
    }
    // TileGrid can mount a plot before Layout has a height. Its host then
    // grows with the grid but Bokeh needs to measure the canvas again.
    const resize = () => view.schedule_layout()
    model.on("lifecycle:update_layout", handler)
    model.on("lifecycle:resize", resize)
    handler()
    resize()
    return () => {
      for (const el of plots) { delete el.getBoundingClientRect }
      model.off("lifecycle:update_layout", handler)
      model.off("lifecycle:resize", resize)
    }
  }, [chrome])
  fill(model.object ? view.get_child_view(model.object) : null)

  const send = (msg) => model.send_msg(msg)

  const notesBox = notes.length > 0 && (
    <div className="flowdash-tile-filters" style={{margin: px(notesMargin)}}>
      {notes.map((note, index) => <Note key={`${note.kind}-${index}`} note={note} warning={warning} send={send} />)}
    </div>
  )

  return (
    <div className="fd-tile">
      <div className="flowdash-tile-header" hidden={!chrome} style={{margin: px(headerMargin)}}>
        {titled && (
          <div className="flowdash-tile-titles">
            <Typography variant="subtitle1" sx={{fontWeight: 500, lineHeight: 1.4, ...ELLIPSIS}}>
              {title}
            </Typography>
            {subtitle && (
              <Typography variant="caption" sx={{color: "text.secondary", display: "block", ...ELLIPSIS}}>
                {subtitle}
              </Typography>
            )}
          </div>
        )}
        {titled && notesBox}
        <Box
          component="span"
          className="flowdash-tile-status"
          hidden={!status}
          sx={{...statusSx(status || "info"), mx: "4px", "&[hidden]": {display: "none"}}}
        >
          {status ? statusLabel : ""}
        </Box>
        {inspectable && (
          <Tip title={`Inspect data for ${label}`}>
            <IconButton
              aria-label={`Inspect data for ${label}`}
              size="small"
              sx={ACTION_SX}
              onClick={() => send({type: "inspect"})}
            >
              <MIcon sx={{fontSize: "1.25rem"}}>data_object</MIcon>
            </IconButton>
          </Tip>
        )}
        <Tip title={`Expand ${label}`}>
          <IconButton
            aria-label={`Expand ${label}`}
            size="small"
            sx={ACTION_SX}
            onClick={() => send({type: "expand"})}
          >
            <MIcon sx={{fontSize: "1.25rem"}}>open_in_full</MIcon>
          </IconButton>
        </Tip>
        {menu.length > 0 && (
          <MoreMenu items={menu} label={label} onAction={(action) => send({type: "menu", action})} />
        )}
      </div>
      {!titled && notesBox}
      <div className="flowdash-tile-body" style={{padding: px(bodyMargin)}}>
        {expanded ? (
          <Typography variant="body2" sx={{color: "text.secondary", m: "16px"}}>
            Shown in full screen
          </Typography>
        ) : object}
      </div>
      {stale && (
        <Box
          component="span"
          className="flowdash-tile-stale-mark"
          sx={{
            ...statusSx("warning"),
            bgcolor: "color-mix(in srgb, var(--mui-palette-warning-main) 16%, var(--mui-palette-background-paper, #fff))",
          }}
        >
          {stale}
        </Box>
      )}
      {dialog}
    </div>
  )
}
