import {Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState} from "react"
import {Box, Drawer, Icon, InputBase, Popover, Tooltip} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

function MIcon({size = 20, sx, className, children}) {
  return <Icon baseClassName="fd-icon" className={className} aria-hidden="true" sx={{...ICON_FONT, fontSize: size, ...sx}}>{children}</Icon>
}

// A menu longer than this opens with a search field.
const SEARCH_ABOVE = 8
const TIP_DELAY = 500
const ROW_HEIGHT = 36
const VISIBLE_ROWS = 10
// The ladder's steps as the bar runs out of room: 1 hides the app name,
// 2 shortens the middle segments, 3 folds them into one, 4 lets the current
// one shrink. Should the trail still not fit, as beside a dashboard's actions
// in a narrow window, it takes the narrow form at its step 2.
const WIDE_STEPS = 4
// The narrow form's steps: 1 drops the parent's label, 2 lets the current
// segment shrink, 3 drops the way up, leaving the current segment alone. In
// edit mode, where the bar is full of the editor's tools, the way up goes
// before the current segment shrinks.
const NARROW_STEPS = 3
const SHORT = 8
const CURRENT_MIN = 120
// The room the top bar keeps for the current segment, whatever else it holds.
const CURRENT_FLOOR = 64

function short(label) {
  return label.length > SHORT + 1 ? `${label.slice(0, SHORT)}…` : label
}

// Whether a click should be left to the browser: a new tab or window.
function modified(event) {
  return event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey
}

function Highlight({text, query}) {
  if (!query) {
    return text
  }
  const parts = []
  const lower = text.toLowerCase()
  const q = query.toLowerCase()
  let at = 0
  let i = lower.indexOf(q)
  while (i >= 0) {
    if (i > at) {
      parts.push(text.slice(at, i))
    }
    parts.push(<b key={i}>{text.slice(i, i + q.length)}</b>)
    at = i + q.length
    i = lower.indexOf(q, at)
  }
  parts.push(text.slice(at))
  return parts
}

function rootSx(theme) {
  const p = theme.palette
  const ellipsis = {whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis"}
  return {
    display: "flex", alignItems: "center", minWidth: 0, maxWidth: "100%", overflow: "hidden",
    height: 40, fontFamily: theme.typography.fontFamily, fontSize: "var(--fd-text-lg, 0.875rem)",
    "& .sep": {color: p.text.secondary, px: "2px", flex: "0 0 auto", userSelect: "none"},
    "& .seg": {
      display: "inline-flex", alignItems: "center", minWidth: 0, height: 32, px: 1, border: 0,
      borderRadius: `${theme.shape.borderRadius}px`, background: "none", font: "inherit",
      color: p.text.secondary, textDecoration: "none", cursor: "pointer", flex: "0 0 auto",
      outline: "none", boxSizing: "border-box",
    },
    "& .seg:hover": {background: p.action.hover, color: p.text.primary},
    "& .seg.static, & .seg.static:hover": {background: "none", color: p.text.secondary, cursor: "default"},
    "& .seg:focus-visible, & .chev:focus-visible": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
    "& .seg .text": {...ellipsis, display: "block", minWidth: 0},
    "& .seg .MuiIcon-root": {flexShrink: 0},
    "& .seg.current": {color: p.text.primary, fontWeight: 500, cursor: "default"},
    "& .seg.current.menu": {cursor: "pointer", pr: "4px"},
    "& .seg.current.menu.open, & .chev.open": {background: p.action.selected},
    "& .seg.current.shrink": {flex: "0 1 auto", minWidth: CURRENT_MIN},
    "& .seg.up": {px: "2px", color: p.text.secondary},
    "&.narrow .seg.current": {pl: "4px"},
    "&.narrow .seg.current.menu": {pr: "2px"},
    "&.narrow .seg.current .MuiIcon-root": {ml: 0},
    "& .chev": {
      display: "inline-flex", alignItems: "center", justifyContent: "center", width: 24, height: 32,
      ml: "-4px", border: 0, borderRadius: `${theme.shape.borderRadius}px`, background: "none",
      color: p.text.secondary, cursor: "pointer", flex: "0 0 auto", outline: "none", p: 0,
    },
    "& .chev:hover": {background: p.action.hover, color: p.text.primary},
    "&.narrow .seg.current.shrink": {minWidth: CURRENT_FLOOR},
  }
}

function menuSx(theme) {
  const p = theme.palette
  return {
    fontFamily: theme.typography.fontFamily, color: p.text.primary, outline: "none",
    "& .head": {
      px: 1.5, pt: 1.5, pb: 0.5, fontSize: "0.6875rem", fontWeight: 500, letterSpacing: "0.08em",
      textTransform: "uppercase", color: p.text.secondary,
    },
    "& .search": {
      display: "flex", alignItems: "center", gap: 1, mx: 1, my: 0.5, px: 1, height: 36,
      border: `1px solid ${p.divider}`, borderRadius: `${theme.shape.borderRadius}px`,
    },
    "& .search:focus-within": {borderColor: p.primary.main, boxShadow: `inset 0 0 0 1px ${p.primary.main}`},
    "& .search .count": {color: p.text.secondary, fontSize: "0.75rem", whiteSpace: "nowrap"},
    "& .rows": {maxHeight: ROW_HEIGHT * VISIBLE_ROWS, overflowY: "auto", py: 0.5},
    "& .group": {
      px: 1.5, pt: 1, pb: 0.5, fontSize: "0.75rem", color: p.text.secondary, letterSpacing: "0.03em",
    },
    "& .row": {
      display: "flex", alignItems: "center", gap: 1.5, height: ROW_HEIGHT, mx: 0.5, px: 1,
      borderRadius: `${theme.shape.borderRadius}px`, color: p.text.primary, textDecoration: "none",
      fontSize: "0.875rem", cursor: "pointer", boxSizing: "border-box", outline: "none",
    },
    "& .row:hover": {background: p.action.hover},
    "&.keyboard .row.hi": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
    "& .row.current": {background: `rgba(var(--mui-palette-primary-mainChannel) / 0.12)`, color: p.primary.main},
    "& .row .icon": {color: p.text.secondary, flex: "0 0 auto"},
    "& .row.current .icon, & .row .check": {color: p.primary.main},
    "& .row .label": {flex: "1 1 auto", minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis"},
    "& .row .meta": {flex: "0 0 auto", color: p.text.secondary, fontSize: "0.75rem"},
    "& .empty": {px: 1.5, py: 1, color: p.text.secondary, fontSize: "0.875rem"},
    "& .divider": {borderTop: `1px solid ${p.divider}`, my: 0.5},
  }
}

// The rows of a segment's menu with its search field and keyboard handling,
// shared by the menu and the narrow screen's sheet.
function MenuBody({menu, emit, onClose, onNeighbour, autoFocus = true, keyboard = false}) {
  const items = menu.items
  const searchable = items.length > SEARCH_ABOVE
  const [query, setQuery] = useState("")
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    return q ? items.filter((item) => item.label.toLowerCase().includes(q)) : items
  }, [items, query])
  const currentIndex = shown.findIndex((item) => item.current)
  const [hi, setHi] = useState(currentIndex >= 0 ? currentIndex : 0)
  const bodyRef = useRef(null)
  const inputRef = useRef(null)
  const rowRefs = useRef([])
  const typed = useRef({text: "", at: 0})
  // The highlighted row is outlined once the keyboard moves it, as a mouse has its own hover.
  const [usingKeys, setUsingKeys] = useState(keyboard)

  useLayoutEffect(() => {
    if (!autoFocus) {
      return
    }
    const target = searchable ? inputRef.current : bodyRef.current
    if (target) {
      target.focus()
    }
  }, [])
  useEffect(() => {
    if (hi >= shown.length) {
      setHi(Math.max(0, shown.length - 1))
    }
  }, [shown.length])
  useEffect(() => {
    const row = rowRefs.current[hi]
    if (row && row.scrollIntoView) {
      row.scrollIntoView({block: "nearest"})
    }
  }, [hi, shown])

  // The current row goes there too: in edit mode that leaves for view mode.
  const pick = (item) => {
    onClose(false)
    emit({type: "navigate", path: item.path})
  }

  const onKeyDown = (event) => {
    const key = event.key
    if (!usingKeys && key !== "Escape" && key !== "Tab") {
      setUsingKeys(true)
    }
    const inInput = event.target === inputRef.current
    if (key === "ArrowDown" || key === "ArrowUp") {
      event.preventDefault()
      if (shown.length) {
        setHi((hi + (key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length)
      }
    } else if ((key === "Home" || key === "End") && !(inInput && query)) {
      event.preventDefault()
      setHi(key === "Home" ? 0 : Math.max(0, shown.length - 1))
    } else if (key === "Enter") {
      event.preventDefault()
      if (shown[hi]) {
        pick(shown[hi])
      }
    } else if (key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      onClose(true)
    } else if ((key === "ArrowLeft" || key === "ArrowRight") && !(inInput && query) && onNeighbour) {
      event.preventDefault()
      onNeighbour(key === "ArrowLeft" ? -1 : 1)
    } else if (key === "Tab") {
      onClose(false)
    } else if (key.length === 1 && !event.metaKey && !event.ctrlKey && !event.altKey) {
      if (searchable) {
        if (!inInput && inputRef.current) {
          inputRef.current.focus()
        }
        return
      }
      // Type-ahead in a short menu: jump to the first row starting with what was typed.
      const now = Date.now()
      const text = (now - typed.current.at < 700 ? typed.current.text : "") + key.toLowerCase()
      typed.current = {text, at: now}
      const index = shown.findIndex((item) => item.label.toLowerCase().startsWith(text))
      if (index >= 0) {
        setHi(index)
      }
    }
  }

  rowRefs.current = []
  let group = null
  return (
    <Box ref={bodyRef} tabIndex={-1} sx={menuSx} onKeyDown={onKeyDown} className={`fd-breadcrumb-menu${usingKeys ? " keyboard" : ""}`}>
      {menu.title ? <div className="head">{menu.title}</div> : null}
      {searchable ? (
        <div className="search">
          <MIcon size={18} sx={{color: "text.secondary"}}>search</MIcon>
          <InputBase
            inputRef={inputRef}
            value={query}
            placeholder="Search"
            onChange={(event) => { setQuery(event.target.value); setHi(0) }}
            inputProps={{"aria-label": `Search ${menu.title || ""}`.trim()}}
            sx={{flex: 1, fontSize: "0.875rem"}}
          />
          {query ? <span className="count">{shown.length} of {items.length}</span> : null}
        </div>
      ) : null}
      <div className="rows" role="menu" aria-label={menu.title || undefined}>
        {shown.length ? shown.map((item, index) => {
          const heading = item.group && item.group !== group ? item.group : null
          group = item.group || null
          return (
            <Fragment key={`${item.path}-${index}`}>
              {heading ? <div className="group" role="presentation">{heading}</div> : null}
              <a
                ref={(el) => { rowRefs.current[index] = el }}
                className={`row${item.current ? " current" : ""}${index === hi ? " hi" : ""}`}
                role="menuitem"
                tabIndex={-1}
                href={item.href || undefined}
                title={item.label}
                aria-current={item.current && !menu.fold ? "page" : undefined}
                onMouseMove={() => index !== hi && setHi(index)}
                onClick={(event) => {
                  if (item.href && modified(event)) {
                    return
                  }
                  event.preventDefault()
                  pick(item)
                }}
              >
                {item.icon ? <MIcon className="icon" sx={{color: item.current ? "primary.main" : "text.secondary"}}>{item.icon}</MIcon> : null}
                <span className="label"><Highlight text={item.label} query={query.trim()}/></span>
                {item.meta ? <span className="meta">{item.meta}</span> : null}
                {item.current && !menu.fold ? <MIcon size={18} sx={{color: "primary.main"}}>check</MIcon> : null}
              </a>
            </Fragment>
          )
        }) : (
          <div className="empty">No match</div>
        )}
      </div>
    </Box>
  )
}

export function render({model}) {
  const [segments] = model.useState("segments")
  const [root] = model.useState("root")
  const [compact] = model.useState("compact")
  const [narrowWidth] = model.useState("narrow_width")
  const emit = (msg) => model.send_msg(msg)

  const navRef = useRef(null)
  const segRefs = useRef([])
  const [narrowScreen, setNarrowScreen] = useState(() => window.innerWidth < narrowWidth)
  const narrow = compact || narrowScreen
  const [width, setWidth] = useState(0)
  const key = `${JSON.stringify(segments.map((s) => s.label))}|${narrow}|${width}`
  const [fit, setFit] = useState({key: "", level: 0})
  const level = fit.key === key ? fit.level : 0
  const [open, setOpen] = useState(null)
  const [focusIndex, setFocusIndex] = useState(-1)

  useEffect(() => {
    const query = window.matchMedia(`(max-width: ${narrowWidth - 0.05}px)`)
    const update = () => setNarrowScreen(query.matches)
    update()
    query.addEventListener("change", update)
    return () => query.removeEventListener("change", update)
  }, [narrowWidth])

  // The bar's width and the items beside the trail decide how far down the ladder it goes.
  useEffect(() => {
    const host = navRef.current && navRef.current.getRootNode().host
    const bar = host && (host.closest(".MuiToolbar-root") || host.parentElement)
    const update = () => setWidth(bar ? Math.round(bar.getBoundingClientRect().width) : window.innerWidth)
    update()
    if (!bar || typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", update)
      return () => window.removeEventListener("resize", update)
    }
    const observer = new ResizeObserver(update)
    observer.observe(bar)
    // Observe siblings alongside the trail (in its flex row and in the toolbar),
    // unwrapping display:contents wrappers and skipping flex-growing spacers and
    // the brand box whose title step 1 hides, so the trail steps back up when a
    // sibling narrows or leaves.
    const containers = []
    for (let el = host && host.parentElement; el; el = el.parentElement) {
      if (getComputedStyle(el).display !== "contents") {
        containers.push(el)
      }
      if (el === bar) {
        break
      }
    }
    const flexItems = (parent) => {
      const out = []
      for (const child of parent.children) {
        if (getComputedStyle(child).display === "contents") {
          out.push(...flexItems(child))
        } else {
          out.push(child)
        }
      }
      return out
    }
    const seenWidths = new Map()
    const watched = new Set()
    const reset = () => setFit({key: "", level: 0})
    const siblingObserver = new ResizeObserver((entries) => {
      let changed = false
      for (const entry of entries) {
        const next = Math.round(entry.target.getBoundingClientRect().width)
        const prev = seenWidths.get(entry.target)
        seenWidths.set(entry.target, next)
        if (prev !== undefined && prev !== next) {
          changed = true
        }
      }
      if (changed) {
        reset()
      }
    })
    const syncSiblings = (notify) => {
      const current = new Set()
      for (const parent of containers) {
        for (const child of flexItems(parent)) {
          if (child === host || child.contains(host)) {
            continue
          }
          if (child.classList.contains("title") || child.querySelector(".title")) {
            continue
          }
          if (parseFloat(getComputedStyle(child).flexGrow) > 0) {
            continue
          }
          current.add(child)
        }
      }
      for (const el of watched) {
        if (!current.has(el)) {
          siblingObserver.unobserve(el)
          seenWidths.delete(el)
          watched.delete(el)
        }
      }
      for (const el of current) {
        if (!watched.has(el)) {
          watched.add(el)
          seenWidths.set(el, Math.round(el.getBoundingClientRect().width))
          siblingObserver.observe(el)
        }
      }
      if (notify) {
        reset()
      }
    }
    syncSiblings(false)
    const mutations = typeof MutationObserver !== "undefined"
      ? containers.map((parent) => {
        const mo = new MutationObserver(() => syncSiblings(true))
        mo.observe(parent, {childList: true})
        for (const child of parent.children) {
          if (getComputedStyle(child).display === "contents") {
            mo.observe(child, {childList: true})
          }
        }
        return mo
      })
      : []
    return () => {
      observer.disconnect()
      siblingObserver.disconnect()
      mutations.forEach((mo) => mo.disconnect())
    }
  }, [])

  // Step 1 of the ladder hides the app's name in the top bar; the logo stays as the root.
  const hideTitle = !narrow && level >= 1 && segments.length > 0
  useLayoutEffect(() => {
    const host = navRef.current && navRef.current.getRootNode().host
    const bar = host && host.closest(".MuiToolbar-root")
    if (!bar) {
      return
    }
    bar.classList.toggle("fd-breadcrumb-hide-title", hideTitle)
    return () => bar.classList.remove("fd-breadcrumb-hide-title")
  }, [hideTitle])

  // The top bar keeps room for the current segment, as the items beside it give way first.
  useLayoutEffect(() => {
    const host = navRef.current && navRef.current.getRootNode().host
    if (host) {
      host.style.setProperty("min-width", segments.length ? `${CURRENT_FLOOR}px` : "0px", "important")
    }
  }, [segments.length])

  useLayoutEffect(() => {
    const nav = navRef.current
    const maxLevel = narrow ? NARROW_STEPS : WIDE_STEPS + NARROW_STEPS - 1
    if (nav && level < maxLevel && nav.scrollWidth > nav.clientWidth + 1) {
      setFit({key, level: level + 1})
    }
  })

  if (!segments.length) {
    // The same element as with a trail, so the observers above keep watching it.
    return <><Box ref={navRef} component="nav" aria-label="Breadcrumb" className="fd-breadcrumb" sx={rootSx}/></>
  }

  const last = segments.length - 1
  const current = segments[last]

  // Past its own steps the wide trail takes the narrow form, from its step 2.
  const asNarrow = narrow || level > WIDE_STEPS
  const step = narrow ? level : level - WIDE_STEPS + 1

  // The segments shown, each with the index of the segment it stands for.
  let shown
  if (asNarrow) {
    const target = [root, ...segments.slice(0, last)].reverse().find((s) => s && s.path) || null
    const isRoot = target === root
    shown = [
      ...(target && step < (compact ? 2 : 3) ? [{
        up: true, label: target.label, path: target.path,
        href: target.href, hideLabel: isRoot || step >= 1, index: last - 1,
      }] : []),
      {...current, index: last},
    ]
  } else if (level >= 3 && last > 1) {
    const middles = segments.slice(0, last)
    const foldItems = middles
      .filter((s) => Boolean(s.path))
      .map((s, i) => ({label: s.label, path: s.path, href: s.href, icon: s.icon, current: false, depth: i}))
    shown = [
      {label: "…", fold: true, index: -1, menu: foldItems.length ? {
        title: "Path", fold: true, items: foldItems,
      } : null},
      {...current, index: last},
    ]
  } else {
    shown = segments.map((s, i) => ({...s, index: i, short: i < last && level >= 2 ? short(s.label) : null}))
  }

  // The parent's label drops before the current segment truncates.
  const shrinkCurrent = asNarrow ? step >= (compact ? 3 : 2) : level >= WIDE_STEPS
  const focusable = shown.map(
    (s, i) => i === shown.length - 1 || (s.fold && Boolean(s.menu && s.menu.items.length)) || Boolean(s.path)
  )
  const focusAt = focusIndex >= 0 && focusIndex < shown.length ? focusIndex : shown.length - 1

  const focusSegment = (i) => {
    setFocusIndex(i)
    const el = segRefs.current[i]
    if (el) {
      el.focus()
    }
  }

  const openMenu = (i, keyboard = false) => {
    const seg = shown[i]
    if (!seg || !seg.menu || !seg.menu.items.length) {
      return false
    }
    const anchor = segRefs.current[i]
    setFocusIndex(i)
    setOpen({index: i, anchor, keyboard, sheet: narrowScreen && i === shown.length - 1})
    return true
  }

  const closeMenu = (refocus) => {
    const i = open ? open.index : -1
    setOpen(null)
    if (refocus && i >= 0) {
      setTimeout(() => focusSegment(i), 0)
    }
  }

  const neighbour = (step) => {
    if (!open) {
      return
    }
    let i = open.index + step
    while (i >= 0 && i < shown.length && !(shown[i].menu && shown[i].menu.items.length)) {
      i += step
    }
    if (i < 0 || i >= shown.length) {
      return
    }
    setOpen(null)
    setTimeout(() => openMenu(i, true), 0)
  }

  const onNavKeyDown = (event) => {
    if (open) {
      // Keys pressed before focus has moved into the menu that just opened.
      if (event.key === "Escape") {
        event.preventDefault()
        closeMenu(true)
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault()
        neighbour(event.key === "ArrowLeft" ? -1 : 1)
      }
      return
    }
    const i = segRefs.current.indexOf(event.target)
    if (i < 0) {
      return
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault()
      const step = event.key === "ArrowLeft" ? -1 : 1
      let j = i + step
      while (j >= 0 && j < shown.length && !focusable[j]) {
        j += step
      }
      if (j >= 0 && j < shown.length) {
        focusSegment(j)
      }
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault()
      focusSegment(event.key === "Home" ? focusable.indexOf(true) : shown.length - 1)
    } else if (event.key === "ArrowDown" || (event.key === " " && shown[i].menu)) {
      if (openMenu(i, true)) {
        event.preventDefault()
      }
    }
  }

  const follow = (seg) => (event) => {
    if (seg.href && modified(event)) {
      return
    }
    event.preventDefault()
    if (seg.path) {
      emit({type: "navigate", path: seg.path})
    }
  }

  const parts = []
  // The full name, as the bar may shorten it.
  const tip = (title, el) => parts.push(
    <Tooltip key={el.key} title={title} enterDelay={TIP_DELAY} enterNextDelay={TIP_DELAY}>{el}</Tooltip>
  )
  if (!asNarrow) {
    parts.push(<span key="lead" className="sep" aria-hidden="true">/</span>)
  }
  shown.forEach((seg, i) => {
    const isCurrent = i === shown.length - 1
    const hasMenu = Boolean(seg.menu && seg.menu.items.length)
    const isOpen = open && open.index === i
    const tabIndex = i === focusAt ? 0 : -1
    const ref = (el) => { segRefs.current[i] = el }
    // Without the parent's label the way up stands for it, so no separator follows it.
    if (i > 0 && !shown[i - 1].hideLabel) {
      parts.push(<span key={`sep-${i}`} className="sep" aria-hidden="true">/</span>)
    }
    if (seg.up) {
      tip(seg.label, <a
          key="up"
          ref={ref}
          className="seg up"
          href={seg.href || undefined}
          tabIndex={tabIndex}
          aria-label={`Up to ${seg.label}`}
          onClick={follow(seg)}
          onFocus={() => setFocusIndex(i)}
        >
          <MIcon size={20}>chevron_left</MIcon>
          {seg.hideLabel ? null : <span className="text" style={{marginLeft: 2}}>{seg.label}</span>}
        </a>)
      return
    }
    if (seg.fold && !hasMenu) {
      tip(segments.slice(0, last).map((s) => s.label).join(" / "), <span key={`seg-${i}`} className="seg static">
          <span className="text">{seg.label}</span>
        </span>)
      return
    }
    if (isCurrent || seg.fold) {
      const className = `seg current${hasMenu ? " menu" : ""}${isOpen ? " open" : ""}${shrinkCurrent ? " shrink" : ""}`
      if (!hasMenu) {
        tip(seg.label, <span key={`seg-${i}`} ref={ref} className={className} tabIndex={tabIndex} aria-current="page" onFocus={() => setFocusIndex(i)}>
            <span className="text">{seg.label}</span>
          </span>)
        return
      }
      tip(seg.fold ? segments.slice(0, last).map((s) => s.label).join(" / ") : seg.label, <button
          key={`seg-${i}`}
          ref={ref}
          type="button"
          className={seg.fold ? `seg menu${isOpen ? " open" : ""}` : className}
          tabIndex={tabIndex}
          aria-current={seg.fold ? undefined : "page"}
          aria-label={seg.fold ? "Path" : undefined}
          aria-haspopup={narrowScreen && isCurrent ? "dialog" : "menu"}
          aria-expanded={Boolean(isOpen)}
          onClick={(event) => (isOpen ? closeMenu(false) : openMenu(i, event.detail === 0))}
          onFocus={() => setFocusIndex(i)}
        >
          <span className="text">{seg.label}</span>
          <MIcon size={20} sx={{ml: "2px"}}>expand_more</MIcon>
        </button>)
      return
    }
    if (!seg.path && !hasMenu) {
      // A name for where things are grouped, not a place to go, e.g. Pages.
      tip(seg.label, <span key={`seg-${i}`} className="seg static"><span className="text">{seg.short || seg.label}</span></span>)
      return
    }
    tip(seg.label, <a
        key={`seg-${i}`}
        ref={ref}
        className="seg"
        href={seg.href || undefined}
        tabIndex={tabIndex}
        onClick={follow(seg)}
        onFocus={() => setFocusIndex(i)}
      >
        <span className="text">{seg.short || seg.label}</span>
      </a>)
    if (hasMenu) {
      parts.push(
        <button
          key={`chev-${i}`}
          type="button"
          className={`chev${isOpen ? " open" : ""}`}
          tabIndex={-1}
          aria-label={`${seg.menu.title || seg.label} menu`}
          aria-haspopup="menu"
          aria-expanded={Boolean(isOpen)}
          onClick={(event) => (isOpen ? closeMenu(false) : openMenu(i, event.detail === 0))}
        >
          <MIcon size={20}>expand_more</MIcon>
        </button>
      )
    }
  })

  const openSeg = open ? shown[open.index] : null
  const goUpItems = [root, ...segments.slice(0, last)]
    .filter((s) => Boolean(s && s.path))
    .map((s) => ({label: s.label, path: s.path, href: s.href, icon: s.icon, current: false}))
  return (
    <>
      <Box
        ref={navRef}
        component="nav"
        aria-label="Breadcrumb"
        className={`fd-breadcrumb${asNarrow ? " narrow" : ""}`}
        data-level={level}
        sx={rootSx}
        onKeyDown={onNavKeyDown}
      >
        {parts}
      </Box>
      {openSeg && !open.sheet ? (
        <Popover
          open
          anchorEl={open.anchor}
          onClose={() => closeMenu(true)}
          anchorOrigin={{vertical: "bottom", horizontal: "left"}}
          transformOrigin={{vertical: "top", horizontal: "left"}}
          disableAutoFocus
          disableRestoreFocus
          slotProps={{paper: {sx: {minWidth: 280, maxWidth: 360, mt: 0.5, pb: 0.5}, className: "fd-breadcrumb-popover"}}}
        >
          <MenuBody menu={openSeg.menu} emit={emit} onClose={closeMenu} onNeighbour={asNarrow ? null : neighbour} keyboard={open.keyboard}/>
        </Popover>
      ) : null}
      {openSeg && open.sheet ? (
        <Drawer
          anchor="bottom"
          open
          onClose={() => closeMenu(true)}
          disableAutoFocus
          disableRestoreFocus
          slotProps={{paper: {sx: {borderTopLeftRadius: "var(--fd-radius-lg, 12px)", borderTopRightRadius: "var(--fd-radius-lg, 12px)", maxHeight: "85vh", pb: 1}, className: "fd-breadcrumb-sheet"}}}
        >
          <Box role="dialog" aria-label={openSeg.label}>
            <Box sx={{width: 32, height: 4, borderRadius: 2, bgcolor: "action.disabled", mx: "auto", mt: 1}}/>
            {goUpItems.length ? (
              <>
                <MenuBody
                  menu={{title: "Go up", items: goUpItems, fold: true}}
                  emit={emit}
                  onClose={closeMenu}
                  autoFocus={false}
                />
                <Box sx={{borderTop: 1, borderColor: "divider", my: 0.5}}/>
              </>
            ) : null}
            <MenuBody menu={openSeg.menu} emit={emit} onClose={closeMenu}/>
          </Box>
        </Drawer>
      ) : null}
    </>
  )
}
