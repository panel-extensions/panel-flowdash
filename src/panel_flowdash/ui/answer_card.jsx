import {useEffect, useRef, useState} from "react"
import {
  Avatar, Box, Button, Chip, CircularProgress as Spinner, Divider, Icon, IconButton, ListItemIcon,
  ListItemText, Menu, MenuItem, ToggleButton, ToggleButtonGroup, Tooltip, Typography,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

const TABS = {
  chart: ["Chart", "bar_chart"],
  number: ["Number", "pin"],
  data: ["Data", "table_rows"],
  sql: ["SQL", "code"],
}

// The window event the hover slot of the Explore feed listens to, see explore.py's DropSlot.
const SLOT_EVENT = "fd-answer-slot"
const COPY_TIMEOUT = 10000

// Joins the split button's two halves into one control.
const MAIN_SX = {
  textTransform: "none", borderTopRightRadius: 0, borderBottomRightRadius: 0, whiteSpace: "nowrap",
}
const CARET_SX = {
  minWidth: "32px", px: 0, borderTopLeftRadius: 0, borderBottomLeftRadius: 0,
  borderLeft: "1px solid", borderLeftColor: "primary.dark",
}
const TEXT_SX = {textTransform: "none", color: "text.secondary", whiteSpace: "nowrap"}
// A text button showing its icon only, as tall as the labelled ones beside it.
const ICON_ONLY_SX = {minWidth: "34px", px: 0.75, color: "text.secondary"}

// The tabs as a segmented control: the picked one filled on a quiet track.
const TABS_SX = {
  bgcolor: "action.hover",
  borderRadius: "8px",
  p: "2px",
  flex: "none",
  "& .MuiToggleButton-root": {
    textTransform: "none", px: 1.5, py: 0.25, border: 0, borderRadius: "6px !important",
    color: "text.secondary",
  },
  "& .MuiToggleButton-root.Mui-selected": {bgcolor: "primary.main", color: "primary.contrastText"},
  "& .MuiToggleButton-root.Mui-selected:hover": {bgcolor: "primary.dark"},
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

// Lets the view fill the body's width as a Panel column would, see panel-material-ui's apply_flex.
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

function MoreMenu({items, onAction}) {
  const [anchor, setAnchor] = useState(null)
  return (
    <>
      <Tip title="More">
        <Button
          className="answer-card-more"
          aria-label="More"
          aria-haspopup="menu"
          aria-expanded={anchor ? "true" : "false"}
          size="small"
          variant="text"
          sx={ICON_ONLY_SX}
          onClick={(event) => setAnchor(event.currentTarget)}
        >
          <MIcon sx={{fontSize: 20}}>more_vert</MIcon>
        </Button>
      </Tip>
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {items.map((item, index) => (item == null ? (
          <Divider key={index} />
        ) : (
          <MenuItem key={index} onClick={() => { setAnchor(null); onAction(index) }}>
            {item.icon && <ListItemIcon><MIcon sx={{fontSize: 20}}>{item.icon}</MIcon></ListItemIcon>}
            <ListItemText>{item.label}</ListItemText>
          </MenuItem>
        )))}
      </Menu>
    </>
  )
}

function download(text, filename) {
  const url = URL.createObjectURL(new Blob([text], {type: "text/csv"}))
  const link = document.createElement("a")
  link.href = url
  link.download = filename
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function render({model, view}) {
  const [title] = model.useState("title")
  const [caption] = model.useState("caption")
  const [kind] = model.useState("kind")
  const [tab, setTab] = model.useState("tab")
  const [tabs] = model.useState("tabs")
  const [compact] = model.useState("compact")
  const [buildsOn] = model.useState("builds_on")
  const [dataHtml] = model.useState("data_html")
  const [sqlHtml] = model.useState("sql_html")
  const [sql] = model.useState("sql")
  const [ran] = model.useState("ran")
  const [openSql] = model.useState("can_open_sql")
  const [hasData] = model.useState("has_data")
  const [refine] = model.useState("can_refine")
  const [add] = model.useState("can_add")
  const [addLabel] = model.useState("add_label")
  const [addMenu] = model.useState("add_menu")
  const [adding] = model.useState("adding")
  const [placed] = model.useState("placed")
  const [more] = model.useState("more_items")
  const [slot] = model.useState("slot")
  const object = model.get_child("object")
  const menu = model.get_child("menu")
  const scroller = model.get_child("scroller")
  const addRef = useRef(null)
  const clipRef = useRef(null)

  useEffect(() => {
    const handler = () => fill(model.object ? view.get_child_view(model.object) : null)
    model.on("lifecycle:update_layout", handler)
    handler()
    return () => model.off("lifecycle:update_layout", handler)
  }, [])
  fill(model.object && tab === kind ? view.get_child_view(model.object) : null)

  useEffect(() => {
    const handler = (msg) => {
      if (msg.type === "copy") {
        const pending = clipRef.current
        clipRef.current = null
        if (pending) {
          clearTimeout(pending.timer)
          if (typeof msg.text === "string") {
            pending.resolve(msg.text)
          } else {
            pending.reject(new Error("No rows to copy"))
          }
        }
      } else if (msg.type === "download") {
        download(msg.text, msg.filename)
      }
    }
    model.on("msg:custom", handler)
    return () => model.off("msg:custom", handler)
  }, [])

  // Where Add to… opens: above the split button, from its left edge.
  const send = (msg) => {
    const box = addRef.current?.getBoundingClientRect()
    model.send_msg(box ? {...msg, anchor: [box.top, box.left]} : msg)
  }

  // The rows are not kept in the page: the clipboard is handed a promise of
  // them within the click, which the browser allows, and the server fills it.
  // A Copy still waiting is dropped, and one the server never answers gives up.
  const copyData = () => {
    const previous = clipRef.current
    if (previous) {
      clearTimeout(previous.timer)
      previous.reject(new Error("Copy replaced"))
    }
    const text = new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (clipRef.current?.timer === timer) {
          clipRef.current = null
        }
        reject(new Error("Copy timed out"))
      }, COPY_TIMEOUT)
      clipRef.current = {resolve, reject, timer}
    })
    send({type: "copy"})
    if (window.ClipboardItem && navigator.clipboard?.write) {
      const blob = text.then((t) => new Blob([t], {type: "text/plain"}))
      navigator.clipboard.write([new ClipboardItem({"text/plain": blob})]).catch(() => {})
    } else {
      text.then((t) => navigator.clipboard?.writeText(t)).catch(() => {})
    }
  }

  const onMore = (index) => {
    const item = more[index]
    if (item?.do === "copy") {
      copyData()
    } else {
      send({type: "more", index})
    }
  }

  // Native listeners: React's synthetic pointerenter does not reach a root in a shadow root.
  const mainRef = useRef(null)
  useEffect(() => {
    const button = mainRef.current
    if (!slot || button == null) {
      return
    }
    const hover = (show) => () => window.dispatchEvent(new CustomEvent(SLOT_EVENT, {detail: {text: slot, show}}))
    const listeners = [["pointerenter", hover(true)], ["pointerleave", hover(false)], ["focusin", hover(true)], ["focusout", hover(false)]]
    listeners.forEach(([name, listener]) => button.addEventListener(name, listener))
    return () => {
      listeners.forEach(([name, listener]) => button.removeEventListener(name, listener))
      hover(false)()
    }
  }, [slot, add])

  const ownTab = tab === kind
  let body
  if (ownTab && model.object) {
    body = object
  } else if (tab === "sql") {
    body = (
      <>
        <div className="answer-card-sql" style={{margin: "4px 16px 8px 16px"}} dangerouslySetInnerHTML={{__html: sqlHtml}} />
        <Box sx={{display: "flex", alignItems: "center", gap: "8px", m: "0 12px 8px 12px"}}>
          <Button
            className="answer-card-copy-sql"
            size="small"
            variant="text"
            startIcon={<MIcon>content_copy</MIcon>}
            sx={{textTransform: "none"}}
            onClick={() => navigator.clipboard?.writeText(sql).catch(() => {})}
          >
            Copy SQL
          </Button>
          {openSql && (
            <Button
              className="answer-card-open-sql"
              size="small"
              variant="text"
              startIcon={<MIcon>open_in_new</MIcon>}
              sx={{textTransform: "none"}}
              onClick={() => send({type: "open_sql"})}
            >
              Open in the SQL editor
            </Button>
          )}
          <Box sx={{flex: "1 1 auto"}} />
          {ran && (
            <Typography className="answer-card-ran" variant="caption" sx={{color: "text.secondary"}}>
              {ran}
            </Typography>
          )}
        </Box>
      </>
    )
  } else if (hasData) {
    body = <div className="answer-card-data" style={{margin: "0 8px 4px 8px"}} dangerouslySetInnerHTML={{__html: dataHtml}} />
  } else {
    body = (
      <Typography variant="body2" sx={{color: "text.secondary", m: "8px 16px"}}>
        No rows to show yet.
      </Typography>
    )
  }

  const showTabs = tabs.length > 1 && !compact
  return (
    <div className="answer-card-inner">
      <div className="answer-card-header">
        <Avatar
          variant="rounded"
          alt={TABS[kind][0]}
          sx={{bgcolor: "action.hover", color: "primary.main", width: 32, height: 32, mt: "2px", mr: "2px", flex: "none"}}
        >
          <MIcon sx={{fontSize: 20}}>{TABS[kind][1]}</MIcon>
        </Avatar>
        <div className="answer-card-heading">
          <Typography className="answer-card-title" variant="subtitle1" sx={{fontWeight: 500, lineHeight: 1.3}}>
            {title}
          </Typography>
          <Typography className="answer-card-caption" variant="caption" sx={{color: "text.secondary"}}>
            {caption}
          </Typography>
          {buildsOn && (
            <Button
              className="answer-card-builds-on"
              size="small"
              variant="text"
              startIcon={<MIcon>subdirectory_arrow_right</MIcon>}
              sx={{textTransform: "none", justifyContent: "flex-start", py: 0, ml: "-6px", mt: "2px", alignSelf: "flex-start"}}
              onClick={() => send({type: "builds_on"})}
            >
              {`Builds on ${buildsOn}`}
            </Button>
          )}
        </div>
        {showTabs && (
          <ToggleButtonGroup
            className="answer-card-tabs answer-card-desktop"
            exclusive
            size="small"
            value={tab}
            onChange={(_event, value) => { if (value != null) { setTab(value) } }}
            sx={TABS_SX}
          >
            {tabs.map((key) => (
              <ToggleButton key={key} value={key}>{TABS[key][0]}</ToggleButton>
            ))}
          </ToggleButtonGroup>
        )}
      </div>
      <div className="answer-card-body">{body}</div>
      <div className="answer-card-footer">
        {add && (
          <span className="answer-card-add-group" ref={addRef}>
            <Button
              className="answer-card-add"
              variant="contained"
              size="small"
              disabled={adding}
              startIcon={adding ? <Spinner size={16} color="inherit" /> : <MIcon>add</MIcon>}
              sx={MAIN_SX}
              ref={mainRef}
              onClick={() => send({type: "add"})}
            >
              {addLabel}
            </Button>
            {addMenu && (
              <Tip title="Other dashboards and reports">
                <Button
                  className="answer-card-add-more"
                  aria-label="Other dashboards and reports"
                  variant="contained"
                  size="small"
                  sx={CARET_SX}
                  onClick={() => send({type: "menu"})}
                >
                  <MIcon sx={{fontSize: 20}}>arrow_drop_down</MIcon>
                </Button>
              </Tip>
            )}
          </span>
        )}
        {placed && (
          <Chip
            className="answer-card-placed"
            label={placed}
            icon={<MIcon sx={{fontSize: 18}}>check</MIcon>}
            size="small"
            color="success"
            variant="outlined"
            onClick={() => send({type: "placed"})}
            sx={{ml: 1}}
          />
        )}
        <Box sx={{flex: "1 1 auto"}} />
        {refine && (
          compact ? (
            <Tip title="Refine">
              <Button className="answer-card-refine" aria-label="Refine" size="small" variant="text" sx={ICON_ONLY_SX} onClick={() => send({type: "refine"})}>
                <MIcon sx={{fontSize: 20}}>edit_note</MIcon>
              </Button>
            </Tip>
          ) : (
            <Button className="answer-card-refine" size="small" variant="text" startIcon={<MIcon>edit_note</MIcon>} sx={TEXT_SX} onClick={() => send({type: "refine"})}>
              Refine
            </Button>
          )
        )}
        {hasData && !compact && (
          <>
            <Tip title="Copy the data">
              <Button className="answer-card-copy answer-card-desktop" aria-label="Copy the data" size="small" variant="text" sx={ICON_ONLY_SX} onClick={copyData}>
                <MIcon sx={{fontSize: 20}}>content_copy</MIcon>
              </Button>
            </Tip>
            <Tip title="Download the data as CSV">
              <Button className="answer-card-download answer-card-desktop" aria-label="Download the data as CSV" size="small" variant="text" sx={ICON_ONLY_SX} onClick={() => send({type: "download"})}>
                <MIcon sx={{fontSize: 20}}>download</MIcon>
              </Button>
            </Tip>
          </>
        )}
        {more.length > 0 && <MoreMenu items={more} onAction={onMore} />}
        <span className="answer-card-overlays">{menu}{scroller}</span>
      </div>
    </div>
  )
}
