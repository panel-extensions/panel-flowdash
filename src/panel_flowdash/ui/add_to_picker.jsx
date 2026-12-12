import {useEffect, useLayoutEffect, useMemo, useRef, useState} from "react"
import {
  Box, Divider, Drawer, Icon, IconButton, InputBase, ListItemButton, ListItemIcon, ListItemText, Popover,
  Typography,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

function MIcon({sx, children}) {
  return <Icon baseClassName="fd-icon" sx={{...ICON_FONT, fontSize: "1.25rem", ...sx}}>{children}</Icon>
}

const TRIGGER = "button, [role=button], a[href]"

function deepActive() {
  let el = document.activeElement
  while (el && el.shadowRoot && el.shadowRoot.activeElement) {
    el = el.shadowRoot.activeElement
  }
  return el
}

function within(node, ancestor) {
  for (; node; node = node.parentNode || node.host) {
    if (node === ancestor) { return true }
  }
  return false
}

function deepFind(root, selector) {
  if (root == null) { return null }
  const found = root.querySelector(selector)
  if (found) { return found }
  for (const el of root.querySelectorAll("*")) {
    if (el.shadowRoot) {
      const inner = deepFind(el.shadowRoot, selector)
      if (inner) { return inner }
    }
  }
  return null
}

// The button that opened the picker: the one holding the focus inside an
// ancestor view (crossing any zero-size overlay wrapper), which a click on it
// gives it (the ancestor may draw the button itself, as a compiled card does),
// else the first button of a sibling view.
function findTrigger(view) {
  const active = deepActive()
  if (active && active !== document.body) {
    for (let parent = view.parent; parent; parent = parent.parent) {
      if (parent.el && within(active, parent.el)) {
        return active.closest(TRIGGER) ?? active
      }
    }
  }
  for (const sibling of (view.parent?.child_views ?? []).filter((v) => v !== view)) {
    const button = deepFind(sibling.el.shadowRoot ?? sibling.el, TRIGGER)
    if (button) { return button }
  }
  // view.el is 0x0, so the popover would open at the view's corner.
  console.warn("AddToPicker: no trigger button found, anchoring to the picker itself")
  return view.el
}

function slug(text) {
  return text.toLowerCase().replace(/\s+/g, "-")
}

// The groups shown for *query*: every item while searching, else the New
// items and the first *recentShown* of each other group.
function groupsFor(items, query, recentShown) {
  const words = query.trim().toLowerCase()
  const groups = []
  items.forEach((item, index) => {
    if (words ? item.new || !item.title.toLowerCase().includes(words) : false) {
      return
    }
    let group = groups.find((g) => g.name === item.group)
    if (group == null) {
      group = {name: item.group, items: []}
      groups.push(group)
    }
    if (words || item.new || group.items.length < recentShown) {
      group.items.push({...item, index})
    }
  })
  return groups
}

function Body({items, query, setQuery, recentShown, onPick, onClose, autoFocus, fixHeight}) {
  const groups = useMemo(() => groupsFor(items, query, recentShown), [items, query, recentShown])
  const flat = groups.flatMap((group) => group.items)
  const [active, setActive] = useState(-1)
  const root = useRef(null)
  const rows = useRef([])

  // The popover places its paper as it opens, upwards from the button, so
  // it keeps the height it opened with while the search narrows the list.
  useLayoutEffect(() => {
    const paper = fixHeight ? root.current?.closest(".MuiPopover-paper") : null
    if (paper) {
      paper.style.height = `${paper.offsetHeight}px`
    }
  }, [])

  useEffect(() => setActive(-1), [query])

  const move = (index) => {
    const next = Math.max(0, Math.min(flat.length - 1, index))
    setActive(next)
    rows.current[next]?.scrollIntoView({block: "nearest"})
  }

  const onKeyDown = (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault()
      move(active + 1)
    } else if (event.key === "ArrowUp") {
      event.preventDefault()
      move(active - 1)
    } else if (event.key === "Home" && active >= 0) {
      event.preventDefault()
      move(0)
    } else if (event.key === "End" && active >= 0) {
      event.preventDefault()
      move(flat.length - 1)
    } else if (event.key === "Enter") {
      const item = flat[active >= 0 ? active : (flat.length === 1 ? 0 : -1)]
      if (item) {
        event.preventDefault()
        onPick(item)
      }
    } else if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      if (query) {
        setQuery("")
      } else {
        onClose()
      }
    }
  }

  rows.current.length = flat.length
  let position = -1
  return (
    <Box ref={root} sx={{display: "flex", flexDirection: "column", minHeight: 0, flex: "1 1 auto", height: "100%"}}>
      <Box
        className="fd-add-to-lists"
        role="listbox"
        aria-label="Add to"
        sx={{flex: "1 1 auto", minHeight: 0, overflowY: "auto", overscrollBehavior: "contain"}}
      >
        {groups.map((group, g) => (
          <Box key={group.name} className={`fd-add-to-${slug(group.name)}`} role="group" aria-label={group.name}>
            {g ? <Divider sx={{my: "4px"}}/> : null}
            <Typography
              variant="overline"
              component="div"
              sx={{color: "text.secondary", lineHeight: 2, px: 2, pt: "4px"}}
            >
              {group.name.toUpperCase()}
            </Typography>
            {group.items.map((item) => {
              position += 1
              const here = position
              return (
                <ListItemButton
                  key={item.index}
                  ref={(el) => { rows.current[here] = el }}
                  role="option"
                  aria-selected={here === active}
                  selected={here === active}
                  dense
                  tabIndex={-1}
                  className="fd-add-to-item"
                  onMouseMove={() => active !== here && setActive(here)}
                  onClick={() => onPick(item)}
                  sx={{py: "4px", ...(item.primary ? {color: "primary.main"} : {})}}
                >
                  <ListItemIcon sx={{minWidth: 36, color: item.primary ? "primary.main" : undefined}}>
                    <MIcon>{item.icon}</MIcon>
                  </ListItemIcon>
                  <ListItemText
                    primary={item.title}
                    secondary={item.detail || undefined}
                    slotProps={{primary: {noWrap: true}, secondary: {noWrap: true}}}
                  />
                </ListItemButton>
              )
            })}
          </Box>
        ))}
        {flat.length ? null : (
          <Typography variant="body2" sx={{color: "text.secondary", px: 2, py: 1}}>
            No dashboard or report matches.
          </Typography>
        )}
      </Box>
      <Box className="fd-add-to-search" sx={{flex: "none", px: "12px", pt: "4px", pb: "8px"}}>
        <InputBase
          value={query}
          autoFocus={autoFocus}
          placeholder="Find another dashboard or report…"
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={onKeyDown}
          inputProps={{
            "aria-label": "Find another dashboard or report",
            role: "combobox",
            "aria-expanded": true,
            "aria-autocomplete": "list",
          }}
          sx={{
            width: "100%", px: 1.5, py: "2px", fontSize: "var(--fd-text-lg, 0.875rem)", borderRadius: 1,
            border: 1, borderColor: "divider", "&.Mui-focused": {borderColor: "primary.main"},
          }}
        />
      </Box>
    </Box>
  )
}

export function render({model, view}) {
  const [items] = model.useState("items")
  const [open, setOpen] = model.useState("open")
  const [phone] = model.useState("phone")
  const [offer] = model.useState("offer")
  const [recentShown] = model.useState("recent_shown")
  const [query, setQuery] = useState("")
  const [anchor, setAnchor] = useState(null)

  useEffect(() => setQuery(""), [offer])

  useEffect(() => {
    if (open && !phone) {
      setAnchor(findTrigger(view))
    }
  }, [open, phone, offer])

  const close = () => setOpen(false)
  const pick = (item) => {
    setOpen(false)
    model.send_msg({type: "pick", offer, index: item.index})
  }
  const returnFocus = () => {
    const active = deepActive()
    if (anchor?.isConnected && (active == null || active === document.body || !active.isConnected)) {
      anchor.focus()
    }
  }
  const body = (fixHeight) => (
    <Body
      items={items}
      query={query}
      setQuery={setQuery}
      recentShown={recentShown}
      onPick={pick}
      onClose={close}
      autoFocus={!phone}
      fixHeight={fixHeight}
    />
  )

  if (phone) {
    return (
      <Drawer
        anchor="bottom"
        open={open}
        onClose={close}
        className="fd-add-to-sheet"
        slotProps={{paper: {sx: {borderTopLeftRadius: 12, borderTopRightRadius: 12, maxHeight: "85dvh", display: "flex", flexDirection: "column"}}}}
      >
        <Box sx={{display: "flex", alignItems: "center", justifyContent: "space-between", pl: 2, pr: 1}}>
          <Typography variant="subtitle1" sx={{fontWeight: 500}}>Add to</Typography>
          <IconButton aria-label="Close" title="Close" onClick={close} sx={{width: 44, height: 44}}>
            <MIcon>close</MIcon>
          </IconButton>
        </Box>
        {body(false)}
      </Drawer>
    )
  }
  return (
    <Popover
      open={open && anchor != null}
      anchorEl={anchor}
      onClose={close}
      className="fd-add-to-menu"
      anchorOrigin={{vertical: "top", horizontal: "left"}}
      transformOrigin={{vertical: "bottom", horizontal: "left"}}
      slotProps={{
        transition: {onExited: returnFocus},
        paper: {
          "aria-label": "Add to",
          sx: {
            mb: 1, py: 1, width: "min(360px, calc(100vw - 32px))", maxHeight: "calc(100vh - 96px)",
            overflow: "hidden", borderRadius: "12px", display: "flex", flexDirection: "column",
          },
        },
      }}
    >
      {body(true)}
    </Popover>
  )
}
