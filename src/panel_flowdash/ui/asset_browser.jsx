import {useEffect, useMemo, useRef, useState} from "react"
import {
  Box, Button, ButtonGroup, Chip, Divider, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem,
  TextField, ToggleButton, ToggleButtonGroup,
} from "@mui/material"

// Spelled out, as the shadow root of a compiled component lacks the
// stylesheet that defines the material-icons class.
const ICON_FONT = {
  fontFamily: "'Material Icons'", fontWeight: "normal", fontStyle: "normal", lineHeight: 1,
  letterSpacing: "normal", textTransform: "none", whiteSpace: "nowrap", wordWrap: "normal",
  direction: "ltr", fontFeatureSettings: "'liga'", WebkitFontSmoothing: "antialiased",
}

function MIcon({sx, fontSize, children, ...props}) {
  const size = fontSize === "small" ? 18 : undefined
  return <Icon baseClassName="fd-icon" {...props} sx={{...ICON_FONT, ...(size ? {fontSize: size} : {}), ...sx}}>{children}</Icon>
}

// A plain glyph, for the many icons in cards where an Icon component each would cost.
function Glyph({children, className = ""}) {
  return <span className={`mi ${className}`} aria-hidden="true">{children}</span>
}

// The list's columns after the icon and the name, and the ⋮ column last.
const COLUMN_LABELS = {kind: "Kind", answers: "Answers", owner: "Owner", edited: "Last edited", sharing: "Sharing"}
const COLUMN_WIDTHS = {kind: "110px", answers: "110px", owner: "160px", edited: "130px", sharing: "150px"}
const CONTROL = 32
const BADGED_TOP = 38

function listColumns(columns) {
  return ["24px", "minmax(0, 1fr)", ...columns.map((key) => COLUMN_WIDTHS[key] || "120px"), `${CONTROL}px`].join(" ")
}

function rootSx(thumbHeight, columns) {
  return (theme) => {
    const p = theme.palette
    const ellipsis = {whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis"}
    const dark = p.mode === "dark"
    const fill = dark ? "rgba(255, 255, 255, 0.08)" : "rgba(0, 0, 0, 0.07)"
    const card = `var(--fd-surface-card, ${p.background.paper})`
    // A thumbnail's tiles and sheet are surfaces on the card. In light mode the
    // preview is a tinted well holding paper-white tiles; in dark mode a lighter
    // surface means raised, so the well goes and the tiles are lighter than the card.
    const thumbBg = dark ? "transparent" : p.action.hover
    const raised = dark ? `var(--fd-surface-overlay, ${p.background.paper})` : p.background.paper
    const tint = `color-mix(in srgb, ${p.primary.main} 12%, transparent)`
    return {
      width: "100%",
      containerType: "inline-size",
      fontFamily: theme.typography.fontFamily,
      color: p.text.primary,
      "& .mi": {...ICON_FONT, fontSize: "1.25rem", display: "inline-block"},
      "& .fd-browse-header": {display: "flex", alignItems: "center", gap: "8px", minHeight: 40},
      "& .fd-browse-title": {fontSize: "var(--fd-title-md, 1.25rem)", lineHeight: "28px", fontWeight: 500, margin: 0, ...ellipsis},
      "& .fd-browse-count": {fontSize: "var(--fd-title-md, 1.25rem)", lineHeight: "28px", color: p.text.secondary},
      "& .fd-browse-grid": {
        display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px",
        alignItems: "start", marginTop: "16px",
      },
      "& .flowdash-dashboard-card": {position: "relative"},
      "& .fd-browse-grid > .flowdash-dashboard-card": {
        boxSizing: "border-box", border: `1px solid ${p.divider}`,
        borderRadius: `${theme.shape.borderRadius}px`, background: card,
        overflow: "hidden", transition: "box-shadow 0.15s",
      },
      "& .fd-browse-grid > .flowdash-dashboard-card:hover": {boxShadow: "0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14)"},
      "& .card": {cursor: "pointer", color: p.text.primary, outline: "none", borderRadius: "inherit"},
      "& .card:focus-visible": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
      // The preview draws fills only, so the card's outline is its only border.
      "& .thumb": {
        position: "relative", height: thumbHeight, overflow: "hidden", boxSizing: "border-box",
        borderBottom: `1px solid ${p.divider}`, background: thumbBg,
      },
      "& .thumb .inner": {position: "absolute", inset: "12px"},
      "& .thumb.badged .inner": {top: BADGED_TOP},
      "& .thumb .tile": {position: "absolute", boxSizing: "border-box", padding: "4px"},
      "& .thumb .tile > div": {
        width: "100%", height: "100%", boxSizing: "border-box", display: "flex", alignItems: "center",
        justifyContent: "center", background: raised,
        borderRadius: "var(--fd-radius-sm, 4px)", color: p.text.secondary, overflow: "hidden",
      },
      "& .thumb .tile .mi": {fontSize: "1rem"},
      "& .thumb .tile.control > div": {background: fill},
      "& .thumb.empty": {
        display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
        gap: "8px", fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary,
      },
      "& .thumb.empty .mi": {fontSize: "1.75rem"},
      "& .thumb .badge": {
        position: "absolute", top: 8, left: 8, zIndex: 1, display: "inline-flex", alignItems: "center",
        gap: "4px", height: 22, padding: "0 8px", borderRadius: "var(--fd-radius-full, 999px)", fontSize: "var(--fd-text-sm, 0.75rem)",
        background: raised, border: `1px solid ${p.divider}`, color: p.text.secondary, boxSizing: "border-box",
      },
      "& .thumb .badge .mi": {fontSize: "0.875rem"},
      "& .thumb .sheet": {
        position: "absolute", left: "14%", right: "14%", top: 16, bottom: 0, boxSizing: "border-box", padding: "12px",
        background: raised, borderRadius: "4px 4px 0 0",
        display: "flex", flexDirection: "column", gap: "8px", overflow: "hidden",
      },
      "& .thumb.badged .sheet": {top: 36},
      "& .sheet > *": {flex: "none"},
      "& .sheet .ptitle": {fontSize: "var(--fd-text-xs, 0.6875rem)", fontWeight: 500, ...ellipsis},
      "& .sheet .ph": {height: 6, width: "45%", borderRadius: 3, background: p.text.secondary, opacity: 0.45},
      "& .sheet .pl": {height: 4, borderRadius: 2, background: p.divider},
      "& .sheet .pl.short": {width: "70%"},
      "& .sheet .pc": {
        height: 30, borderRadius: "4px", background: `color-mix(in srgb, ${p.primary.main} 10%, transparent)`,
        display: "grid", placeItems: "center", color: p.primary.main,
      },
      "& .sheet .pc .mi": {fontSize: "1rem"},
      "& .sheet .pempty": {fontSize: "var(--fd-text-xs, 0.6875rem)", color: p.text.secondary},
      "& .thumb .chat": {position: "absolute", inset: "12px 12px 0", display: "flex", flexDirection: "column", gap: "8px"},
      "& .thumb.badged .chat": {top: 34},
      "& .chat .bubble": {
        alignSelf: "flex-end", maxWidth: "85%", padding: "4px 8px", borderRadius: "12px", fontSize: "var(--fd-text-xs, 0.6875rem)",
        ...ellipsis, background: fill, color: p.text.primary, flex: "none",
      },
      "& .chat .answer": {
        flex: 1, borderRadius: "var(--fd-radius-sm, 4px) var(--fd-radius-sm, 4px) 0 0",
        background: raised, display: "flex", flexDirection: "column", alignItems: "center",
        justifyContent: "center", gap: "4px", padding: "0 12px", textAlign: "center",
        color: p.primary.main, fontSize: "var(--fd-text-xs, 0.6875rem)", minHeight: 0,
      },
      "& .chat .answer .mi": {fontSize: "1.75rem"},
      "& .chat .answer .snippet": {
        color: p.text.secondary, lineHeight: "15px", display: "-webkit-box", WebkitLineClamp: 2,
        WebkitBoxOrient: "vertical", overflow: "hidden",
      },
      "& .chat .answer.none": {color: p.text.secondary},
      "& .body": {padding: "12px 48px 12px 16px", minWidth: 0},
      "& .title": {fontSize: "var(--fd-title-sm, 1rem)", fontWeight: 500, lineHeight: "22px", ...ellipsis},
      "& .meta": {fontSize: "var(--fd-text-sm, 0.75rem)", lineHeight: "18px", minHeight: 18, color: p.text.secondary, ...ellipsis},
      "& .who": {
        display: "flex", alignItems: "center", gap: "8px", marginTop: "8px", minWidth: 0,
        fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary,
      },
      "& .who .owner-name": {minWidth: 0, ...ellipsis},
      "& .chip": {
        display: "inline-flex", alignItems: "center", gap: "4px", height: 22, padding: "0 8px", flex: "none",
        borderRadius: "var(--fd-radius-full, 999px)", fontSize: "var(--fd-text-sm, 0.75rem)", background: fill, color: p.text.primary,
      },
      "& .chip .mi": {fontSize: "0.875rem"},
      "& .avatar": {
        display: "inline-grid", placeItems: "center", flex: "none", width: 22, height: 22,
        borderRadius: "50%", fontSize: "var(--fd-text-xs, 0.6875rem)", fontWeight: 600, background: fill, color: p.text.secondary,
      },
      // One list: a header row and dividers, no outline per row.
      "& .fd-browse-list": {marginTop: "16px"},
      "& .row": {
        display: "grid", gridTemplateColumns: listColumns(columns), alignItems: "center", gap: "12px",
        boxSizing: "border-box", height: 52, borderBottom: `1px solid ${p.divider}`,
        fontSize: "var(--fd-text-md, 0.8125rem)", color: p.text.secondary,
      },
      "& .card.row:hover": {background: p.action.hover},
      "& .row.head": {height: 36, cursor: "default", fontSize: "var(--fd-text-sm, 0.75rem)", fontWeight: 500},
      "& .row > div": {minWidth: 0, ...ellipsis},
      "& .row .kind-icon": {color: p.primary.main, display: "flex"},
      "& .row .name": {color: p.text.primary, fontSize: "var(--fd-text-lg, 0.875rem)", fontWeight: 500},
      "& .row .name .sub": {display: "none"},
      "& .row .who": {marginTop: 0, fontSize: "inherit"},
      "& .flowdash-card-menu": {position: "absolute", right: 6},
      "& .fd-browse-list .flowdash-card-menu": {right: 0},
      "& .fd-browse-empty": {
        display: "flex", flexDirection: "column", alignItems: "center", textAlign: "center",
        marginTop: "48px", padding: "48px 16px",
      },
      "& .fd-browse-empty.small": {marginTop: "32px", padding: "32px 16px"},
      "& .fd-browse-empty .em": {
        width: 64, height: 64, borderRadius: "50%", background: tint, color: p.primary.main,
        display: "grid", placeItems: "center", marginBottom: "16px",
      },
      "& .fd-browse-empty .em .mi": {fontSize: "1.75rem"},
      "& .fd-browse-empty.small .em": {width: 48, height: 48, background: p.action.hover, color: p.text.secondary},
      "& .fd-browse-empty.small .em .mi": {fontSize: "1.5rem"},
      "& .fd-browse-empty .et": {fontSize: "var(--fd-title-sm, 1rem)", fontWeight: 500, lineHeight: "24px"},
      "& .fd-browse-empty .es": {fontSize: "var(--fd-text-md, 0.8125rem)", color: p.text.secondary, marginTop: "4px", maxWidth: 420},
      "@container (max-width: 599.95px)": {
        "& .fd-browse-grid": {gridTemplateColumns: "minmax(0, 1fr)"},
        "& .row.head": {display: "none"},
        "& .row": {gridTemplateColumns: `24px minmax(0, 1fr) ${CONTROL}px`, height: 60},
        "& .row .wide": {display: "none"},
        "& .row .name .sub": {
          display: "block", fontSize: "var(--fd-text-sm, 0.75rem)", fontWeight: 400, color: p.text.secondary,
          lineHeight: "18px", ...ellipsis,
        },
      },
    }
  }
}

const OUTLINED_SX = {color: "text.primary", borderColor: "divider", height: CONTROL, textTransform: "none", fontSize: "var(--fd-text-md, 0.8125rem)"}

function MenuButton({className, label, icon, items, onPick}) {
  const [anchor, setAnchor] = useState(null)
  return (
    <>
      <Button
        className={className}
        size="small"
        variant="outlined"
        color="inherit"
        startIcon={icon ? <MIcon fontSize="small" sx={{color: "text.secondary"}}>{icon}</MIcon> : undefined}
        endIcon={<MIcon fontSize="small" sx={{color: "text.secondary"}}>arrow_drop_down</MIcon>}
        aria-haspopup="menu"
        aria-expanded={anchor ? "true" : undefined}
        onClick={(event) => setAnchor(event.currentTarget)}
        sx={OUTLINED_SX}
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
              <MIcon sx={{fontSize: "1.25rem"}}>{item.icon}</MIcon>
            </ListItemIcon>
          ) : null}
          {!item.icon && items.some((other) => other && other.icon) ? <ListItemIcon/> : null}
          <ListItemText>{item.label}</ListItemText>
        </MenuItem>
      )))}
    </Menu>
  )
}

// Drops leading, trailing and doubled dividers, left behind by items taken out.
function tidy(items) {
  const kept = []
  for (const item of items) {
    if (item === null && (!kept.length || kept[kept.length - 1] === null)) {
      continue
    }
    kept.push(item)
  }
  while (kept.length && kept[kept.length - 1] === null) {
    kept.pop()
  }
  return kept
}

// The page's primary action: the kind it makes, with its other ways to start in a menu.
function NewButton({label, primary, items, onPick}) {
  const [menu, setMenu] = useState({anchor: null, all: false})
  const main = primary ? items.find((item) => item && item.new === primary) : null
  const rest = tidy(items.filter((item) => item !== main))
  const openMenu = (all) => (event) => setMenu({anchor: event.currentTarget, all})
  const menuProps = {"aria-haspopup": "menu", "aria-expanded": menu.anchor ? "true" : undefined}
  const sx = {height: CONTROL, textTransform: "none", fontSize: "var(--fd-text-md, 0.8125rem)", boxShadow: "none"}
  let wide
  if (main && rest.length) {
    wide = (
      <ButtonGroup variant="contained" disableElevation className="flowdash-browse-new-group" sx={{height: CONTROL}}>
        <Button className="flowdash-browse-new" startIcon={<MIcon fontSize="small">add</MIcon>} onClick={() => onPick(main)} sx={sx}>
          {label}
        </Button>
        <Button
          className="flowdash-browse-new-more"
          size="small"
          aria-label={`More ways to start a ${label.replace(/^New /, "").toLowerCase()}`}
          {...menuProps}
          onClick={openMenu(false)}
          sx={{...sx, px: 0.5, minWidth: "32px !important"}}
        >
          <MIcon fontSize="small">arrow_drop_down</MIcon>
        </Button>
      </ButtonGroup>
    )
  } else if (main) {
    wide = (
      <Button className="flowdash-browse-new" variant="contained" disableElevation startIcon={<MIcon fontSize="small">add</MIcon>} onClick={() => onPick(main)} sx={sx}>
        {label}
      </Button>
    )
  } else {
    wide = (
      <Button
        className="flowdash-browse-new"
        variant="contained"
        disableElevation
        startIcon={<MIcon fontSize="small">add</MIcon>}
        endIcon={<MIcon fontSize="small">arrow_drop_down</MIcon>}
        {...menuProps}
        onClick={openMenu(false)}
        sx={sx}
      >
        {label}
      </Button>
    )
  }
  // On phones the action is a round + that offers every way to start, or makes the one kind.
  const phoneMenu = !main || rest.length
  return (
    <>
      <Box sx={{display: {xs: "none", sm: "flex"}}}>{wide}</Box>
      <IconButton
        className="flowdash-browse-new-round"
        aria-label={label}
        title={label}
        {...(phoneMenu ? menuProps : {})}
        onClick={(event) => (phoneMenu ? openMenu(true)(event) : onPick(main))}
        sx={{
          display: {xs: "inline-flex", sm: "none"}, width: 40, height: 40, bgcolor: "primary.main",
          color: "primary.contrastText", "&:hover": {bgcolor: "primary.dark"},
        }}
      >
        <MIcon sx={{fontSize: "1.25rem"}}>add</MIcon>
      </IconButton>
      <MenuList
        anchor={menu.anchor}
        items={menu.all ? tidy(items) : rest}
        right
        onClose={() => setMenu((prev) => ({...prev, anchor: null}))}
        onPick={onPick}
      />
    </>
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
    <div className="chat">
      <div className="bubble">{thumb.question}</div>
      {thumb.icon ? (
        <div className="answer">
          <Glyph>{thumb.icon}</Glyph>
          {thumb.summary ? <div className="snippet">{thumb.summary}</div> : null}
        </div>
      ) : <div className="answer none">No answers yet</div>}
    </div>
  )
}

function Thumbnail({item, badge}) {
  const thumb = item.thumb || {type: "tiles", tiles: []}
  const empty = thumb.type === "tiles" && !thumb.tiles.length
  const classes = ["thumb", thumb.type === "tiles" ? "" : thumb.type, empty ? "empty" : "", badge ? "badged" : ""]
  return (
    <div className={classes.filter(Boolean).join(" ")} aria-hidden="true">
      {badge ? <span className="badge"><Glyph>{item.kind_icon}</Glyph>{item.kind_label}</span> : null}
      {thumb.type === "page" ? <Page thumb={thumb}/> : null}
      {thumb.type === "chat" ? <Chat thumb={thumb}/> : null}
      {thumb.type === "tiles" ? <Tiles tiles={thumb.tiles}/> : null}
    </div>
  )
}

function Avatar({item}) {
  return <span className="avatar" title={item.owner}>{item.initials}</span>
}

function Owner({item}) {
  return <><Avatar item={item}/><span className="owner-name">{item.owner_label}</span></>
}

function cell(item, key) {
  if (key === "kind") {
    return item.kind_label
  }
  if (key === "answers") {
    return item.answers ?? ""
  }
  if (key === "owner") {
    return <Owner item={item}/>
  }
  if (key === "edited") {
    return item.updated_text
  }
  return item.sharing.text
}

function CardContent({item, list, columns, badge, ownerRow}) {
  if (list) {
    return (
      <>
        <div className="kind-icon"><Glyph>{item.kind_icon}</Glyph></div>
        <div className="name" title={item.title}>{item.title}<span className="sub">{item.meta}</span></div>
        {columns.map((key) => (
          <div key={key} className={`wide col-${key}${key === "owner" ? " who" : ""}`}>{cell(item, key)}</div>
        ))}
        <div/>
      </>
    )
  }
  return (
    <>
      <Thumbnail item={item} badge={badge}/>
      <div className="body">
        <div className="title" title={item.title}>{item.title}</div>
        <div className="meta">{item.meta}</div>
        {ownerRow ? (
          <div className="who">
            <Owner item={item}/>
            <span className="chip" title={item.sharing.title}><Glyph>{item.sharing.icon}</Glyph>{item.sharing.text}</span>
          </div>
        ) : null}
      </div>
    </>
  )
}

function Empty({icon, title, text, small, children}) {
  return (
    <div className={`fd-browse-empty${small ? " small flowdash-launcher-no-match" : " flowdash-launcher-empty"}`}>
      <div className="em"><Glyph>{icon}</Glyph></div>
      <div className="et">{title}</div>
      {text ? <div className="es">{text}</div> : null}
      {children}
    </div>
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
  const [title] = model.useState("title")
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
  const [newLabel] = model.useState("new_label")
  const [newPrimary] = model.useState("new_primary")
  const [columns] = model.useState("columns")
  const [empty] = model.useState("empty")
  const [thumbHeight] = model.useState("thumb_height")
  const [query, setQuery] = useState(search)
  const [active, setActive] = useState(0)
  const [menu, setMenu] = useState(null)
  const cards = useRef([])
  const menuButtons = useRef([])

  useEffect(() => setQuery(search), [search])

  // The owner filter is offered only where it can change what is listed.
  const ownerShown = Object.keys(ownerLabels).length > 0 && items.some((item) => item.owned) && items.some((item) => !item.owned)
  useEffect(() => {
    if (!ownerShown && owner !== "all") {
      setOwner("all")
    }
  }, [ownerShown, owner])

  const visible = useMemo(() => {
    let kept = items.filter((item) => kind === "all" || item.kind === kind)
    if (ownerShown && owner === "owned") {
      kept = kept.filter((item) => item.owned)
    } else if (ownerShown && owner === "shared") {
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
  }, [items, kind, owner, ownerShown, query, sort])

  useEffect(() => {
    if (active >= visible.length) {
      setActive(Math.max(0, visible.length - 1))
    }
  }, [visible, active])

  const list = viewMode === "list"
  // The kind badge and the owner row say something only where cards differ in them.
  const badge = showKinds && new Set(items.map((item) => item.kind)).size > 1
  const ownerRow = new Set(items.map((item) => `${item.owner}\u0000${item.sharing.text}`)).size > 1
  const emit = (msg) => model.send_msg(msg)
  const open = (item) => emit({type: "open", id: item.id})

  const onQuery = (value) => {
    setQuery(value)
    setSearch(value)
  }

  const clearFilters = () => {
    onQuery("")
    setOwner("all")
    if (showKinds) {
      setKind("all")
    }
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
    } else if ((event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) && item.menu.length) {
      event.preventDefault()
      setMenu({item, anchor: menuButtons.current[index]})
    }
  }

  const ownerItems = Object.entries(ownerLabels).map(([key, label]) => ({label, key}))
  const sortItems = Object.entries(sortLabels).map(([key, label]) => ({label, key}))
  const filtered = (ownerShown && owner !== "all") || (showKinds && kind !== "all")
  const text = query.trim()
  cards.current.length = visible.length
  menuButtons.current.length = visible.length

  let content
  if (!items.length) {
    content = <Empty icon={empty.icon || "inbox"} title={empty.title || "Nothing here yet"} text={empty.text}/>
  } else if (!visible.length) {
    content = (
      <Empty
        small
        icon="search_off"
        title={text ? `Nothing matches “${text}”` : "Nothing matches these filters"}
        text={text ? `Search looks at titles.${filtered ? " The filters apply too." : ""}` : "Try another kind or owner."}
      >
        <Button className="flowdash-browse-clear" size="small" onClick={clearFilters} sx={{mt: 1, textTransform: "none"}}>
          {filtered && text ? "Clear search and filters" : (text ? "Clear search" : "Clear filters")}
        </Button>
      </Empty>
    )
  } else {
    content = (
      <>
        <div role="list" aria-label={title || "Assets"} className={list ? "fd-browse-list" : "fd-browse-grid"}>
          {list ? (
            <div className="row head flowdash-browse-list-head" aria-hidden="true">
              <div/><div>Name</div>{columns.map((key) => <div key={key}>{COLUMN_LABELS[key]}</div>)}<div/>
            </div>
          ) : null}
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
                <CardContent item={item} list={list} columns={columns} badge={badge} ownerRow={ownerRow}/>
              </div>
              {item.menu.length ? (
                <span className="flowdash-card-menu" style={{top: list ? `calc(50% - ${CONTROL / 2}px)` : thumbHeight + 8}}>
                  <IconButton
                    ref={(el) => { menuButtons.current[index] = el }}
                    size="small"
                    tabIndex={index === active ? 0 : -1}
                    aria-label={`More actions for ${item.title}`}
                    title={`More actions for ${item.title}`}
                    aria-haspopup="menu"
                    onClick={(event) => { event.stopPropagation(); setActive(index); setMenu({item, anchor: event.currentTarget}) }}
                    sx={{color: "text.secondary", width: CONTROL, height: CONTROL}}
                  >
                    <MIcon sx={{fontSize: "1.25rem"}}>more_vert</MIcon>
                  </IconButton>
                </span>
              ) : null}
            </div>
          ))}
        </div>
      </>
    )
  }

  return (
    <Box className="fd-asset-browser" sx={rootSx(thumbHeight, columns)}>
      <div className="fd-browse-header flowdash-browse-header">
        <h1 className="fd-browse-title">{title}</h1>
        <span className="fd-browse-count flowdash-browse-count">{items.length}</span>
        <Box sx={{flex: "1 1 0"}}/>
        {newItems.length ? (
          <NewButton label={newLabel} primary={newPrimary} items={newItems} onPick={(item) => emit({type: "new", new: item.new})}/>
        ) : null}
      </div>
      {items.length ? (
        <Box className="flowdash-browse-toolbar" sx={{display: "flex", flexWrap: "wrap", alignItems: "center", gap: "8px", mt: 1.5}}>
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
            slotProps={{
              htmlInput: {"aria-label": "Search"},
              input: {
                startAdornment: <MIcon fontSize="small" sx={{color: "text.secondary", mr: 1}}>search</MIcon>,
                endAdornment: query ? (
                  <IconButton size="small" aria-label="Clear search" onClick={() => onQuery("")} sx={{mr: -1}}>
                    <MIcon fontSize="small">close</MIcon>
                  </IconButton>
                ) : null,
              },
            }}
            sx={{
              width: {xs: "100%", sm: 280},
              "& .MuiInputBase-root": {height: `${CONTROL}px`, fontSize: "var(--fd-text-md, 0.8125rem)", pl: 1.5},
            }}
          />
          {showKinds && kinds.length ? (
            <Box
              className="flowdash-browse-kinds"
              sx={{
                display: "contents",
                "@container (max-width: 599.95px)": {
                  display: "flex", gap: "8px", overflowX: "auto", width: "100%", scrollbarWidth: "none",
                },
              }}
            >
              {kinds.map((chip) => {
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
                    sx={{...(selected ? chipSx.on : chipSx.off), height: CONTROL, flex: "none"}}
                  />
                )
              })}
            </Box>
          ) : null}
          {ownerShown ? (
            <MenuButton className="flowdash-browse-owner" label={ownerLabels[owner]} items={ownerItems} onPick={(item) => setOwner(item.key)}/>
          ) : null}
          <MenuButton className="flowdash-browse-sort" label={sortLabels[sort]} icon="sort" items={sortItems} onPick={(item) => setSort(item.key)}/>
          <Box sx={{flex: "1 1 0"}}/>
          <ToggleButtonGroup
            exclusive
            size="small"
            value={viewMode}
            onChange={(event, value) => value && setViewMode(value)}
            sx={{height: CONTROL, "& .MuiToggleButton-root": {width: 34, color: "text.secondary"}}}
          >
            <ToggleButton value="grid" aria-label="Grid view"><MIcon fontSize="small">grid_view</MIcon></ToggleButton>
            <ToggleButton value="list" aria-label="List view"><MIcon fontSize="small">view_list</MIcon></ToggleButton>
          </ToggleButtonGroup>
        </Box>
      ) : null}
      {content}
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
