import {useEffect, useMemo, useRef, useState} from "react"
import {
  Box, Button, Chip, Divider, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem,
  TextField, ToggleButton, ToggleButtonGroup, Typography,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

function MIcon({sx, fontSize, children, ...props}) {
  const size = fontSize === "small" ? 20 : undefined
  return <Icon baseClassName="fd-icon" {...props} sx={{...ICON_FONT, ...(size ? {fontSize: size} : {}), ...sx}}>{children}</Icon>
}

// A plain glyph, for the many icons in cards where an Icon component each would cost.
function Glyph({children, className = ""}) {
  return <span className={`mi ${className}`} aria-hidden="true">{children}</span>
}

const LIST_COLUMNS = "28px minmax(0, 3fr) minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1.2fr)"

function rootSx(thumbHeight) {
  return (theme) => {
    const p = theme.palette
    const ellipsis = {whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis"}
    return {
      width: "100%",
      fontFamily: theme.typography.fontFamily,
      color: p.text.primary,
      "& .mi": {...ICON_FONT, fontSize: "1.25rem", display: "inline-block"},
      "& .fd-browse-grid": {display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px", alignItems: "start"},
      // The rows drop their secondary columns when the list itself is narrow.
      "& .fd-browse-list": {display: "flex", flexDirection: "column", gap: "8px", containerType: "inline-size"},
      "& .flowdash-dashboard-card": {
        position: "relative", boxSizing: "border-box", border: `1px solid ${p.divider}`,
        borderRadius: `${theme.shape.borderRadius}px`, background: p.background.paper,
        overflow: "hidden", transition: "box-shadow 0.15s",
      },
      "& .flowdash-dashboard-card:hover": {boxShadow: "0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14)"},
      "& .card": {cursor: "pointer", color: p.text.primary, outline: "none", borderRadius: "inherit"},
      "& .card:focus-visible": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
      "& .thumb": {
        position: "relative", height: thumbHeight, overflow: "hidden", boxSizing: "border-box",
        borderBottom: `1px solid ${p.divider}`, background: p.action.hover,
      },
      "& .thumb .inner": {position: "absolute", inset: "38px 10px 10px"},
      "& .thumb .tile": {position: "absolute", boxSizing: "border-box", padding: "4px"},
      "& .thumb .tile > div": {
        width: "100%", height: "100%", boxSizing: "border-box", display: "flex", alignItems: "center",
        justifyContent: "center", background: p.background.paper, border: `1px solid ${p.divider}`,
        borderRadius: "var(--fd-radius-sm, 4px)", color: p.text.secondary, overflow: "hidden",
      },
      "& .thumb .tile.control > div": {background: p.action.selected, borderColor: "transparent"},
      "& .thumb.empty": {
        display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
        gap: "8px", fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary,
      },
      "& .thumb.empty .mi": {fontSize: "1.75rem"},
      "& .thumb .badge": {
        position: "absolute", top: 8, left: 8, zIndex: 1, display: "inline-flex", alignItems: "center",
        gap: "4px", height: 22, padding: "0 8px", borderRadius: "var(--fd-radius-full, 999px)", fontSize: "var(--fd-text-sm, 0.75rem)",
        background: p.background.paper, border: `1px solid ${p.divider}`, color: p.text.secondary,
      },
      "& .thumb .badge .mi": {fontSize: "0.875rem"},
      "& .thumb.page, & .thumb.chat": {display: "flex", justifyContent: "center"},
      "& .thumb.page .sheet": {
        boxSizing: "border-box", width: "72%", marginTop: "32px", padding: "12px",
        background: p.background.paper, border: `1px solid ${p.divider}`, borderBottom: "none",
        borderRadius: "4px 4px 0 0", display: "flex", flexDirection: "column", gap: "8px", overflow: "hidden",
      },
      "& .sheet .ptitle": {fontSize: "var(--fd-text-xs, 0.6875rem)", fontWeight: 500, ...ellipsis},
      "& .sheet .ph": {height: 6, width: "45%", borderRadius: 3, background: p.text.secondary, opacity: 0.5},
      "& .sheet .pl": {height: 4, borderRadius: 2, background: p.divider},
      "& .sheet .pl.short": {width: "70%"},
      "& .sheet .pc": {
        flex: "none", height: 34, border: `1px solid ${p.divider}`, borderRadius: "4px",
        display: "grid", placeItems: "center", color: p.primary.main,
      },
      "& .sheet .pempty": {fontSize: "var(--fd-text-xs, 0.6875rem)", color: p.text.secondary},
      "& .thumb.chat": {flexDirection: "column", alignItems: "stretch", gap: "8px", padding: "32px 12px 0"},
      "& .thumb.chat .bubble": {
        alignSelf: "flex-end", maxWidth: "85%", padding: "4px 8px", borderRadius: "12px", fontSize: "var(--fd-text-xs, 0.6875rem)",
        ...ellipsis, background: p.action.selected, color: p.text.primary,
      },
      "& .thumb.chat .answer": {
        flex: 1, border: `1px solid ${p.divider}`, borderBottom: "none", borderRadius: "var(--fd-radius-sm, 4px) var(--fd-radius-sm, 4px) 0 0",
        background: p.background.paper, display: "grid", placeItems: "center", alignContent: "center",
        gap: "4px", padding: "0 8px", color: p.primary.main, fontSize: "var(--fd-text-xs, 0.6875rem)",
      },
      "& .thumb.chat .answer .mi": {fontSize: "1.75rem"},
      "& .thumb.chat .answer .snippet": {
        color: p.text.secondary, textAlign: "center", display: "-webkit-box", WebkitLineClamp: 2,
        WebkitBoxOrient: "vertical", overflow: "hidden",
      },
      "& .thumb.chat .answer.none": {color: p.text.secondary},
      "& .body": {padding: "12px 48px 12px 16px", minWidth: 0},
      "& .title": {fontSize: "var(--fd-title-sm, 1rem)", fontWeight: 500, lineHeight: "22px", ...ellipsis},
      "& .meta": {fontSize: "var(--fd-text-sm, 0.75rem)", lineHeight: "18px", color: p.text.secondary, ...ellipsis},
      "& .chips": {display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "8px", minHeight: 22},
      "& .chip": {
        display: "inline-flex", alignItems: "center", gap: "4px", height: 22, padding: "0 8px",
        borderRadius: "var(--fd-radius-full, 999px)", fontSize: "var(--fd-text-sm, 0.75rem)", background: p.action.selected, color: p.text.primary,
      },
      "& .chip .mi": {fontSize: "0.875rem"},
      "& .avatar": {
        display: "inline-grid", placeItems: "center", flex: "none", width: 22, height: 22,
        borderRadius: "50%", fontSize: "var(--fd-text-xs, 0.6875rem)", fontWeight: 600, background: p.action.selected, color: p.text.secondary,
      },
      "& .card.row": {
        display: "grid", gridTemplateColumns: LIST_COLUMNS, alignItems: "center", gap: "12px",
        padding: "12px 48px 12px 16px", fontSize: "var(--fd-text-md, 0.8125rem)",
      },
      "& .card.row.head": {cursor: "default", py: 1, fontSize: "var(--fd-text-sm, 0.75rem)", fontWeight: 500, color: p.text.secondary},
      "& .card.row > div": {minWidth: 0, ...ellipsis},
      "& .card.row .kind-icon": {color: p.primary.main, display: "flex"},
      "& .card.row .name": {fontSize: "var(--fd-text-lg, 0.875rem)", fontWeight: 500},
      "& .card.row .muted, & .card.row .who": {color: p.text.secondary},
      "& .card.row .who": {display: "flex", alignItems: "center", gap: "8px"},
      "& .flowdash-card-menu": {position: "absolute", right: 6},
      "@container (max-width: 599.95px)": {
        "& .card.row": {gridTemplateColumns: "28px minmax(0, 1fr)", paddingRight: "48px"},
        "& .card.row .muted, & .card.row .who": {display: "none"},
      },
    }
  }
}

const OUTLINED_SX = {color: "text.primary", borderColor: "divider", height: 34, textTransform: "none"}

function MenuButton({className, label, icon, items, onPick, contained = false}) {
  const [anchor, setAnchor] = useState(null)
  return (
    <>
      <Button
        className={className}
        size="small"
        variant={contained ? "contained" : "outlined"}
        color={contained ? "primary" : "inherit"}
        startIcon={icon ? <MIcon fontSize="small">{icon}</MIcon> : undefined}
        endIcon={<MIcon fontSize="small">arrow_drop_down</MIcon>}
        aria-haspopup="menu"
        aria-expanded={anchor ? "true" : undefined}
        onClick={(event) => setAnchor(event.currentTarget)}
        sx={contained ? {height: 34, textTransform: "none"} : OUTLINED_SX}
      >
        {label}
      </Button>
      <MenuList anchor={anchor} items={items} onClose={() => setAnchor(null)} onPick={onPick}/>
    </>
  )
}

function MenuList({anchor, items, onClose, onPick, right = false}) {
  return (
    <Menu
      anchorEl={anchor}
      open={Boolean(anchor)}
      onClose={onClose}
      onClick={(event) => event.stopPropagation()}
      anchorOrigin={{vertical: "bottom", horizontal: right ? "right" : "left"}}
      transformOrigin={{vertical: "top", horizontal: right ? "right" : "left"}}
    >
      {items.map((item, index) => (item === null ? (
        <Divider key={`divider-${index}`} component="li"/>
      ) : (
        <MenuItem
          key={`${item.label}-${index}`}
          disabled={Boolean(item.disabled)}
          onClick={() => { onClose(); onPick(item) }}
          sx={item.color === "error" ? {color: "error.main"} : undefined}
        >
          {item.icon ? (
            <ListItemIcon sx={item.color === "error" ? {color: "inherit"} : undefined}>
              <MIcon fontSize="small">{item.icon}</MIcon>
            </ListItemIcon>
          ) : null}
          <ListItemText>{item.label}</ListItemText>
        </MenuItem>
      )))}
    </Menu>
  )
}

function Tiles({tiles}) {
  if (!tiles.length) {
    return <><Glyph>space_dashboard</Glyph><span>No components yet</span></>
  }
  return (
    <div className="inner">
      {tiles.map((tile, index) => (
        <div
          key={index}
          className={`tile${tile.control ? " control" : ""}`}
          style={{left: `${tile.left}%`, top: `${tile.top}%`, width: `${tile.width}%`, height: `${tile.height}%`}}
        >
          <div><Glyph>{tile.icon}</Glyph></div>
        </div>
      ))}
    </div>
  )
}

function Page({thumb}) {
  return (
    <div className="sheet">
      <div className="ptitle">{thumb.title}</div>
      {thumb.blocks.length ? thumb.blocks.map((block, index) => {
        if (block.kind === "heading") {
          return <div key={index} className="ph"/>
        }
        if (block.kind === "text") {
          return [<div key={`${index}a`} className="pl"/>, <div key={`${index}b`} className="pl short"/>]
        }
        return <div key={index} className="pc"><Glyph>{block.icon}</Glyph></div>
      }) : <div className="pempty">An empty report</div>}
    </div>
  )
}

function Chat({thumb}) {
  return (
    <>
      <div className="bubble">{thumb.question}</div>
      {thumb.icon ? (
        <div className="answer">
          <Glyph>{thumb.icon}</Glyph>
          {thumb.summary ? <div className="snippet">{thumb.summary}</div> : null}
        </div>
      ) : <div className="answer none">No answers yet</div>}
    </>
  )
}

function Thumbnail({item}) {
  const thumb = item.thumb || {type: "tiles", tiles: []}
  const empty = thumb.type === "tiles" && !thumb.tiles.length
  const type = thumb.type === "tiles" ? "" : ` ${thumb.type}`
  return (
    <div className={`thumb${type}${empty ? " empty" : ""}`} aria-hidden="true">
      <span className="badge"><Glyph>{item.kind_icon}</Glyph>{item.kind_label}</span>
      {thumb.type === "page" ? <Page thumb={thumb}/> : null}
      {thumb.type === "chat" ? <Chat thumb={thumb}/> : null}
      {thumb.type === "tiles" ? <Tiles tiles={thumb.tiles}/> : null}
    </div>
  )
}

function Avatar({item}) {
  return <span className="avatar" title={item.owner}>{item.initials}</span>
}

function CardContent({item, list}) {
  if (list) {
    return (
      <>
        <div className="kind-icon"><Glyph>{item.kind_icon}</Glyph></div>
        <div className="name" title={item.title}>{item.title}</div>
        <div className="muted">{item.kind_label}</div>
        <div className="who"><Avatar item={item}/>{item.owner_label}</div>
        <div className="muted">{item.updated_text}</div>
        <div className="muted">{item.sharing.text}</div>
      </>
    )
  }
  return (
    <>
      <Thumbnail item={item}/>
      <div className="body">
        <div className="title" title={item.title}>{item.title}</div>
        <div className="meta">{item.meta}</div>
        <div className="chips">
          <Avatar item={item}/>
          <span className="chip" title={item.sharing.title}><Glyph>{item.sharing.icon}</Glyph>{item.sharing.text}</span>
        </div>
      </div>
    </>
  )
}

// The number of cards in the grid's first row, which arrow keys move by.
function columnsOf(cards) {
  const first = cards.find(Boolean)
  if (!first) {
    return 1
  }
  const top = first.offsetTop
  return Math.max(1, cards.filter((card) => card && card.offsetTop === top).length)
}

function compareText(a, b) {
  return a < b ? -1 : (a > b ? 1 : 0)
}

export function render({model}) {
  const [items] = model.useState("items")
  const [kinds] = model.useState("kinds")
  const [showKinds] = model.useState("show_kinds")
  const [kind, setKind] = model.useState("kind")
  const [chipSx] = model.useState("chip_sx")
  const [owner, setOwner] = model.useState("owner")
  const [ownerLabels] = model.useState("owner_labels")
  const [search, setSearch] = model.useState("search")
  const [sort, setSort] = model.useState("sort")
  const [sortLabels] = model.useState("sort_labels")
  const [viewMode, setViewMode] = model.useState("view_mode")
  const [newItems] = model.useState("new_items")
  const [showCards] = model.useState("show_cards")
  const [thumbHeight] = model.useState("thumb_height")
  const [query, setQuery] = useState(search)
  const [active, setActive] = useState(0)
  const [menu, setMenu] = useState(null)
  const cards = useRef([])
  const menuButtons = useRef([])

  useEffect(() => setQuery(search), [search])

  const visible = useMemo(() => {
    let kept = items.filter((item) => kind === "all" || item.kind === kind)
    if (owner === "owned") {
      kept = kept.filter((item) => item.owned)
    } else if (owner === "shared") {
      kept = kept.filter((item) => !item.owned)
    }
    const text = query.trim().toLowerCase()
    if (text) {
      kept = kept.filter((item) => item.title.toLowerCase().includes(text))
    }
    if (sort === "name") {
      return [...kept].sort((a, b) => compareText(a.title.toLowerCase(), b.title.toLowerCase()) || compareText(a.id, b.id))
    }
    // Stable, so assets without a timestamp keep the store's order.
    const time = (item) => (item.updated === null || item.updated === undefined ? -Infinity : item.updated)
    return [...kept].sort((a, b) => {
      const ta = time(a)
      const tb = time(b)
      return ta === tb ? 0 : (ta < tb ? 1 : -1)
    })
  }, [items, kind, owner, query, sort])

  useEffect(() => {
    if (active >= visible.length) {
      setActive(Math.max(0, visible.length - 1))
    }
  }, [visible, active])

  const list = viewMode === "list"
  const emit = (msg) => model.send_msg(msg)
  const open = (item) => emit({type: "action", id: item.id, action: item.menu[0]?.action ?? "Open"})

  const onQuery = (value) => {
    setQuery(value)
    setSearch(value)
  }

  const focusCard = (index) => {
    const next = Math.max(0, Math.min(visible.length - 1, index))
    setActive(next)
    cards.current[next]?.focus()
  }

  const onCardKey = (event, index, item) => {
    const step = list ? 1 : columnsOf(cards.current.slice(0, visible.length))
    const moves = {
      ArrowRight: list ? null : 1, ArrowLeft: list ? null : -1, ArrowDown: step, ArrowUp: -step,
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault()
      open(item)
    } else if (moves[event.key]) {
      event.preventDefault()
      focusCard(index + moves[event.key])
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault()
      focusCard(event.key === "Home" ? 0 : visible.length - 1)
    } else if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
      event.preventDefault()
      setMenu({item, anchor: menuButtons.current[index]})
    }
  }

  const kindLabel = kinds.find((k) => k.key === kind)?.label
  const noun = kind === "all" || !kindLabel ? "assets" : kindLabel.toLowerCase()
  const empty = owner === "all" && !query.trim() ? `No ${noun} yet.` : `No ${noun} match this filter.`
  const ownerItems = Object.entries(ownerLabels).map(([key, label]) => ({label, key}))
  const sortItems = Object.entries(sortLabels).map(([key, label]) => ({label, key}))
  cards.current.length = visible.length
  menuButtons.current.length = visible.length

  return (
    <Box className="fd-asset-browser" sx={rootSx(thumbHeight)}>
      <Box className="flowdash-browse-toolbar" sx={{display: "flex", flexWrap: "wrap", alignItems: "center", gap: "8px", mb: 2}}>
        {showKinds && kinds.map((chip) => {
          const selected = chip.key === kind
          return (
            <Chip
              key={chip.key}
              className={`flowdash-browse-kind flowdash-browse-kind-${chip.key}`}
              label={`${chip.label} ${chip.count}`}
              icon={<MIcon sx={{fontSize: "1rem"}}>check</MIcon>}
              size="small"
              variant={selected ? "filled" : "outlined"}
              aria-pressed={selected}
              onClick={() => setKind(chip.key)}
              sx={selected ? chipSx.on : chipSx.off}
            />
          )
        })}
        <Box sx={{flex: "1 1 0"}}/>
        <TextField
          className="flowdash-browse-search"
          size="small"
          placeholder="Search"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape" && query) {
              onQuery("")
            } else if (event.key === "ArrowDown" && visible.length) {
              event.preventDefault()
              focusCard(0)
            }
          }}
          slotProps={{htmlInput: {"aria-label": "Search"}}}
          sx={{width: {xs: "100%", sm: 220}, order: {xs: -1, sm: 0}, "& .MuiInputBase-root": {height: "34px"}}}
        />
        {ownerItems.length ? (
          <MenuButton className="flowdash-browse-owner" label={ownerLabels[owner]} items={ownerItems} onPick={(item) => setOwner(item.key)}/>
        ) : null}
        <MenuButton className="flowdash-browse-sort" label={sortLabels[sort]} icon="sort" items={sortItems} onPick={(item) => setSort(item.key)}/>
        <ToggleButtonGroup
          exclusive
          size="small"
          value={viewMode}
          onChange={(event, value) => value && setViewMode(value)}
          sx={{height: 34}}
        >
          <ToggleButton value="grid" aria-label="Grid view"><MIcon fontSize="small">grid_view</MIcon></ToggleButton>
          <ToggleButton value="list" aria-label="List view"><MIcon fontSize="small">view_list</MIcon></ToggleButton>
        </ToggleButtonGroup>
        <MenuButton className="flowdash-browse-new" label="New" icon="add" contained items={newItems} onPick={(item) => emit({type: "new", new: item.new})}/>
      </Box>
      {showCards && !visible.length ? (
        <Typography variant="body2" className="flowdash-launcher-no-match" sx={{color: "text.secondary", my: 3}}>{empty}</Typography>
      ) : null}
      {showCards && visible.length ? (
        <>
          {list ? (
            <div className="card row head flowdash-browse-list-head">
              <div/><div>Name</div><div>Kind</div><div>Owner</div><div>Last edited</div><div>Shared with</div>
            </div>
          ) : null}
          <div role="list" aria-label="Assets" className={list ? "fd-browse-list" : "fd-browse-grid"}>
            {visible.map((item, index) => (
              <div key={item.id} role="listitem" className={`flowdash-dashboard-card flowdash-${item.kind}-card`}>
                <div
                  ref={(el) => { cards.current[index] = el }}
                  className={list ? "card row" : `card ${item.kind}`}
                  role="button"
                  tabIndex={index === active ? 0 : -1}
                  aria-label={`Open ${item.title}`}
                  onClick={() => { setActive(index); open(item) }}
                  onFocus={() => setActive(index)}
                  onKeyDown={(event) => onCardKey(event, index, item)}
                >
                  <CardContent item={item} list={list}/>
                </div>
                {item.menu.length ? (
                  <span className="flowdash-card-menu" style={{top: list ? "calc(50% - 16px)" : thumbHeight + 8}}>
                    <IconButton
                      ref={(el) => { menuButtons.current[index] = el }}
                      size="small"
                      tabIndex={index === active ? 0 : -1}
                      aria-label={`More actions for ${item.title}`}
                      title={`More actions for ${item.title}`}
                      aria-haspopup="menu"
                      onClick={(event) => { event.stopPropagation(); setActive(index); setMenu({item, anchor: event.currentTarget}) }}
                      sx={{color: "text.secondary"}}
                    >
                      <MIcon sx={{fontSize: "1.25rem"}}>more_vert</MIcon>
                    </IconButton>
                  </span>
                ) : null}
              </div>
            ))}
          </div>
        </>
      ) : null}
      <MenuList
        anchor={menu?.anchor ?? null}
        items={menu?.item.menu ?? []}
        right
        onClose={() => setMenu(null)}
        onPick={(entry) => emit({type: "action", id: menu.item.id, action: entry.action})}
      />
    </Box>
  )
}
