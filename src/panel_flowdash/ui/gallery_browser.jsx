import {useEffect, useMemo, useRef, useState} from "react"
import {
  Box, Button, Chip, Divider, Icon, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, MenuList,
  TextField, Typography,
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

// A plain glyph, for the icons in cards where an Icon component each would cost.
function Glyph({children}) {
  return <span className="mi" aria-hidden="true">{children}</span>
}

const ROUNDED = {textTransform: "none", borderRadius: "var(--fd-radius-full, 999px)"}

function rootSx(theme) {
  const p = theme.palette
  const ellipsis = {whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis"}
  return {
    display: "flex", width: "100%", height: "100%", minWidth: 0, minHeight: 0,
    fontFamily: theme.typography.fontFamily, color: p.text.primary,
    "& .mi": {...ICON_FONT, fontSize: "1.25rem", display: "inline-block"},
    "& .fd-gallery-main": {
      flex: "1 1 auto", minWidth: 0, minHeight: 0, overflowY: "auto", boxSizing: "border-box",
      padding: "24px 0 48px",
    },
    // The page's one centred column: the wide width inside the gutters, as
    // tokens.page_column("wide"); the fallbacks are WIDTH["wide"] and GUTTER["wide"].
    "& .fd-gallery-column": {
      boxSizing: "border-box", width: "100%", margin: "0 auto", padding: "0 var(--fd-gutter, 24px)",
      maxWidth: "calc(var(--fd-width-wide, 1280px) + 2 * var(--fd-gutter, 24px))",
    },
    "& .fd-gallery-grid": {
      display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px",
      alignItems: "start",
    },
    "& .flowdash-gallery-card": {
      boxSizing: "border-box", border: `1px solid ${p.divider}`, borderRadius: `${theme.shape.borderRadius}px`,
      background: `var(--fd-surface-card, ${p.background.paper})`, overflow: "hidden",
      transition: "box-shadow 0.15s, border-color 0.15s",
    },
    "& .flowdash-gallery-card:hover": {boxShadow: "0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14)"},
    "& .flowdash-gallery-card.selected": {borderColor: p.primary.main, boxShadow: `0 0 0 1px ${p.primary.main}`},
    "& .card": {cursor: "pointer", outline: "none", borderRadius: "inherit"},
    "& .card:focus-visible": {boxShadow: `inset 0 0 0 2px ${p.primary.main}`},
    "& .preview": {
      height: 96, display: "grid", placeItems: "center", borderBottom: `1px solid ${p.divider}`,
      background: p.action.hover, color: p.text.secondary,
    },
    "& .preview .mi": {fontSize: "1.75rem"},
    "& .body": {padding: "12px 16px", minWidth: 0},
    "& .head": {display: "flex", alignItems: "center", gap: "8px", minWidth: 0},
    "& .head .mi": {color: p.primary.main},
    "& .title": {flex: 1, minWidth: 0, fontSize: "var(--fd-title-sm, 1rem)", fontWeight: 500, lineHeight: "22px", ...ellipsis},
    // The palette's namespace chip: an icon and the namespace's name.
    "& .namespace": {
      flex: "none", display: "inline-flex", alignItems: "center", gap: "2px", height: 20, padding: "0 8px",
      borderRadius: "var(--fd-radius-full, 999px)", fontSize: "0.6875rem", background: p.action.selected, color: p.text.secondary,
    },
    "& .namespace .mi": {fontSize: "0.875rem", color: "inherit"},
    "& .role": {flex: "none", fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary},
    "& .description": {margin: "4px 0 8px", fontSize: "var(--fd-text-md, 0.8125rem)", lineHeight: "20px", color: p.text.secondary, ...ellipsis},
    "& .badges": {display: "flex", flexWrap: "wrap", gap: "4px"},
    "& .badge": {
      display: "inline-flex", alignItems: "center", height: 20, padding: "0 8px", borderRadius: "4px",
      fontSize: "var(--fd-text-sm, 0.75rem)", lineHeight: "20px", whiteSpace: "nowrap", background: p.action.selected, color: p.text.primary,
    },
    "& .badge.out": {background: `rgba(${p.primary.mainChannel} / 0.14)`},
    "& .usage": {marginTop: "8px", fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary},
    "& .flowdash-gallery-detail": {
      flex: "0 0 400px", width: 400, height: "100%", overflowY: "auto", boxSizing: "border-box",
      borderLeft: `1px solid ${p.divider}`, background: p.background.paper,
    },
    "& .section": {padding: "16px 24px", borderBottom: `1px solid ${p.divider}`, display: "flex", flexDirection: "column", gap: "8px"},
    "& .box": {
      flex: "none", width: 44, height: 44, borderRadius: "var(--fd-radius-md, 8px)", display: "grid", placeItems: "center",
      color: p.primary.main, background: `rgba(${p.primary.mainChannel} / 0.12)`,
    },
    "& .box .mi": {fontSize: "1.25rem"},
    "& table": {width: "100%", borderCollapse: "collapse", fontSize: "var(--fd-text-md, 0.8125rem)"},
    "& th": {
      textAlign: "left", fontWeight: 500, fontSize: "var(--fd-text-sm, 0.75rem)", color: p.text.secondary, padding: "0 8px 8px 0",
      borderBottom: `1px solid ${p.divider}`,
    },
    "& td": {verticalAlign: "top", padding: "8px 8px 8px 0", borderBottom: `1px solid ${p.divider}`},
    "& td .mi": {fontSize: "1rem", color: p.text.secondary, verticalAlign: "-3px"},
    "& td.name": {fontWeight: 500, whiteSpace: "nowrap"},
    "& .muted": {color: p.text.secondary},
    "@media (max-width: 599.95px)": {"& .fd-gallery-main": {padding: "16px 0 48px"}},
    // Beside the cards on wide screens, over the whole page on narrow ones.
    "@media (max-width: 899.95px)": {
      "& .flowdash-gallery-detail": {position: "fixed", inset: 0, width: "100vw", height: "100vh", zIndex: 1300},
    },
  }
}

function columnsOf(cards) {
  const first = cards.find(Boolean)
  if (!first) {
    return 1
  }
  const top = first.offsetTop
  return Math.max(1, cards.filter((card) => card && card.offsetTop === top).length)
}

function matches(entry, words) {
  return words.every((word) => entry.search.includes(word))
}

function accepts(entry, type) {
  return type === null || type === undefined || entry.input_types.includes(type)
}

function Card({entry}) {
  return (
    <>
      <div className="preview"><Glyph>{entry.icon}</Glyph></div>
      <div className="body">
        <div className="head">
          <Glyph>{entry.icon}</Glyph>
          <span className="title">{entry.title}</span>
          {entry.namespace ? (
            <span className="namespace" title={entry.id}><Glyph>inventory_2</Glyph><span className="name">{entry.namespace}</span></span>
          ) : null}
          <span className="role">{entry.role_name}</span>
        </div>
        <div className="description" title={entry.description || ""}>{entry.description || " "}</div>
        {entry.inputs.length || entry.outputs.length ? (
          <div className="badges">
            {entry.inputs.map((port) => <span key={`in-${port.name}`} className="badge">in: {port.label || port.name}</span>)}
            {entry.outputs.map((port) => <span key={`out-${port.name}`} className="badge out">out: {port.label || port.name}</span>)}
          </div>
        ) : null}
        <div className="usage">{entry.usage}</div>
      </div>
    </>
  )
}

function Ports({entry}) {
  const ports = [
    ...entry.inputs.map((port) => ["input", port]),
    ...entry.outputs.map((port) => ["output", port]),
  ]
  if (!ports.length) {
    return <div className="muted">{entry.ports_known ? "No ports" : "Ports are listed once it has loaded"}</div>
  }
  const labelled = ports.some(([, port]) => port.label)
  return (
    <table>
      <thead>
        <tr><th>Port</th><th>Type</th><th>Required</th>{labelled ? <th>Label</th> : null}</tr>
      </thead>
      <tbody>
        {ports.map(([direction, port]) => (
          <tr key={`${direction}-${port.name}`}>
            <td className="name" title={direction}><Glyph>{direction}</Glyph> {port.name}</td>
            <td>{port.type || "any"}</td>
            <td>{port.required === null || port.required === undefined ? "–" : (port.required ? "Required" : "Optional")}</td>
            {labelled ? <td className="muted">{port.label || ""}</td> : null}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function MenuButton({label, icon, items, onPick, sx, variant = "outlined", color = "inherit", className}) {
  const [anchor, setAnchor] = useState(null)
  return (
    <>
      <Button
        className={className}
        variant={variant}
        color={color}
        startIcon={icon ? <MIcon>{icon}</MIcon> : undefined}
        aria-haspopup="menu"
        aria-expanded={anchor ? "true" : undefined}
        onClick={(event) => setAnchor(event.currentTarget)}
        sx={sx}
      >
        {label}
      </Button>
      <Menu
        anchorEl={anchor}
        open={Boolean(anchor)}
        onClose={() => setAnchor(null)}
        anchorOrigin={{vertical: "bottom", horizontal: "left"}}
        transformOrigin={{vertical: "top", horizontal: "left"}}
      >
        {items.map((item, index) => (item === null ? (
          <Divider key={`divider-${index}`} component="li"/>
        ) : (
          <MenuItem key={`${item.label}-${index}`} onClick={() => { setAnchor(null); onPick(item, index) }}>
            {item.icon ? <ListItemIcon><MIcon sx={{fontSize: "1.25rem"}}>{item.icon}</MIcon></ListItemIcon> : null}
            {!item.icon && items.some((other) => other && other.icon) ? <ListItemIcon/> : null}
            <ListItemText>{item.label}</ListItemText>
          </MenuItem>
        )))}
      </Menu>
    </>
  )
}

function Detail({entry, addItems, emit, onClose}) {
  const meta = `${entry.role_name}, ${entry.usage.charAt(0).toLowerCase()}${entry.usage.slice(1)}`
  return (
    <div className="flowdash-gallery-detail" role="complementary" aria-label={`${entry.title} details`}>
      <div className="section" style={{paddingTop: 24, gap: 12}}>
        <Box sx={{display: "flex", gap: 1.5, alignItems: "flex-start"}}>
          <div className="box"><Glyph>{entry.icon}</Glyph></div>
          <Box sx={{flex: 1, minWidth: 0}}>
            <Typography variant="h6" sx={{lineHeight: 1.3}}>{entry.title}</Typography>
            <Typography variant="caption" component="div" sx={{color: "text.secondary", wordBreak: "break-all"}}>
              {entry.module || entry.id}
            </Typography>
          </Box>
          <IconButton size="small" aria-label="Close details" title="Close details" onClick={onClose}>
            <MIcon>close</MIcon>
          </IconButton>
        </Box>
        <Typography variant="body2" sx={{color: entry.description ? "text.primary" : "text.secondary"}}>
          {entry.description || "No description."}
        </Typography>
        <Typography variant="caption" sx={{color: "text.secondary"}}>{meta}</Typography>
        <Box sx={{display: "flex", gap: 1, flexWrap: "wrap"}}>
          <MenuButton
            label="Add to…"
            icon="add"
            variant="contained"
            color="primary"
            items={addItems}
            sx={ROUNDED}
            onPick={(item, index) => emit({type: "add", id: entry.id, index})}
          />
          {entry.page ? (
            <Button
              variant="outlined"
              startIcon={<MIcon>open_in_new</MIcon>}
              sx={ROUNDED}
              onClick={() => emit({type: "page", id: entry.id})}
            >
              Open as page
            </Button>
          ) : null}
        </Box>
      </div>
      <div className="section">
        <Typography variant="subtitle2">Ports</Typography>
        <Ports entry={entry}/>
      </div>
      <div className="section">
        <Typography variant="subtitle2">Used in</Typography>
        {entry.used_in.length ? (
          <MenuList dense aria-label="Used in" sx={{p: 0}}>
            {entry.used_in.map((ref) => (
              <MenuItem key={ref.path} onClick={() => emit({type: "open", id: entry.id, path: ref.path})}>
                <ListItemIcon><MIcon>{ref.icon}</MIcon></ListItemIcon>
                <ListItemText>{ref.title}</ListItemText>
              </MenuItem>
            ))}
          </MenuList>
        ) : (
          <Typography variant="body2" sx={{color: "text.secondary"}}>
            Not used in any dashboard or report you can open yet.
          </Typography>
        )}
      </div>
    </div>
  )
}

export function render({model}) {
  const [entries] = model.useState("entries")
  const [roleLabels] = model.useState("role_labels")
  const [chipSx] = model.useState("chip_sx")
  const [types] = model.useState("input_types")
  const [addItems] = model.useState("add_items")
  const [description] = model.useState("description")
  const [search, setSearch] = model.useState("query")
  const [role, setRole] = model.useState("role")
  const [acceptsType, setAccepts] = model.useState("accepts")
  const [selected, setSelected] = model.useState("selected")
  const [query, setQuery] = useState(search)
  const [active, setActive] = useState(0)
  const cards = useRef([])

  useEffect(() => setQuery(search), [search])

  const words = useMemo(() => query.toLowerCase().split(/\s+/).filter(Boolean), [query])
  const passing = useMemo(
    () => entries.filter((entry) => matches(entry, words) && accepts(entry, acceptsType)),
    [entries, words, acceptsType],
  )
  const visible = useMemo(
    () => (role === "all" ? passing : passing.filter((entry) => entry.role === role)),
    [passing, role],
  )
  const counts = useMemo(() => {
    const out = {all: passing.length}
    for (const entry of passing) {
      out[entry.role] = (out[entry.role] ?? 0) + 1
    }
    return out
  }, [passing])

  useEffect(() => {
    if (active >= visible.length) {
      setActive(Math.max(0, visible.length - 1))
    }
  }, [visible, active])

  const emit = (msg) => model.send_msg(msg)
  const onQuery = (value) => {
    setQuery(value)
    setSearch(value)
  }
  const focusCard = (index) => {
    const next = Math.max(0, Math.min(visible.length - 1, index))
    setActive(next)
    cards.current[next]?.focus()
  }
  const onCardKey = (event, index, entry) => {
    const step = columnsOf(cards.current.slice(0, visible.length))
    const moves = {ArrowRight: 1, ArrowLeft: -1, ArrowDown: step, ArrowUp: -step}
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault()
      setSelected(entry.id)
    } else if (moves[event.key]) {
      event.preventDefault()
      focusCard(index + moves[event.key])
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault()
      focusCard(event.key === "Home" ? 0 : visible.length - 1)
    } else if (event.key === "Escape" && selected) {
      event.preventDefault()
      setSelected(null)
    }
  }

  const typeLabel = types.find((type) => type.key === acceptsType)?.label ?? acceptsType
  const acceptsItems = [{label: "Any type", key: null}, ...types.map((type) => ({label: type.label, key: type.key}))]
  const detail = entries.find((entry) => entry.id === selected)
  cards.current.length = visible.length

  return (
    <Box className="fd-component-gallery" sx={rootSx}>
      <div className="fd-gallery-main flowdash-gallery">
        <div className="fd-gallery-column">
          <Box sx={{mb: 3}}>
            <Typography variant="h4" sx={{fontWeight: 400}}>Components</Typography>
            <Typography variant="body1" sx={{color: "text.secondary", mt: "4px"}}>{description}</Typography>
          </Box>
          <Box className="flowdash-gallery-toolbar" sx={{display: "flex", flexWrap: "wrap", gap: 1, alignItems: "center", mb: 3}}>
            <TextField
              size="small"
              placeholder="Search by name, description, tag or port"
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
              slotProps={{htmlInput: {"aria-label": "Search components"}}}
              sx={{flex: "1 1 240px", minWidth: 200, maxWidth: 340, "& .MuiOutlinedInput-root": {borderRadius: 2, bgcolor: "action.hover"}}}
            />
            {Object.entries(roleLabels).map(([key, label]) => {
              const on = key === role
              const count = counts[key] ?? 0
              if (!(key === "all" || count > 0 || on)) {
                return null
              }
              return (
                <Chip
                  key={key}
                  className={`role-${key}`}
                  label={`${label} ${count}`}
                  icon={on ? <MIcon>check</MIcon> : undefined}
                  size="small"
                  variant={on ? "filled" : "outlined"}
                  aria-pressed={on}
                  onClick={() => setRole(key)}
                  sx={on ? chipSx.on : chipSx.off}
                />
              )
            })}
            {types.length ? (
              <MenuButton
                className="flowdash-gallery-accepts"
                label={acceptsType ? `Accepts ${typeLabel}` : "Accepts"}
                icon="input"
                variant={acceptsType ? "contained" : "outlined"}
                color={acceptsType ? "primary" : "inherit"}
                items={acceptsItems}
                onPick={(item) => setAccepts(item.key)}
                sx={{textTransform: "none", borderRadius: 4, ...(acceptsType ? {} : {color: "text.primary", borderColor: "divider"})}}
              />
            ) : null}
          </Box>
          {visible.length ? (
            <div className="fd-gallery-grid" role="list" aria-label="Components">
              {visible.map((entry, index) => (
                <div
                  key={entry.id}
                  role="listitem"
                  className={`flowdash-gallery-card${entry.id === selected ? " selected" : ""}`}
                >
                  <div
                    ref={(el) => { cards.current[index] = el }}
                    className="card"
                    role="button"
                    tabIndex={index === active ? 0 : -1}
                    aria-label={`Show ${entry.title}`}
                    aria-pressed={entry.id === selected}
                    onClick={() => { setActive(index); setSelected(entry.id) }}
                    onFocus={() => setActive(index)}
                    onKeyDown={(event) => onCardKey(event, index, entry)}
                  >
                    <Card entry={entry}/>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Typography variant="body2" sx={{color: "text.secondary", my: 2}}>
              {entries.length ? "No components match." : "No components available."}
            </Typography>
          )}
        </div>
      </div>
      {detail ? (
        <Detail entry={detail} addItems={addItems} emit={emit} onClose={() => setSelected(null)}/>
      ) : null}
    </Box>
  )
}
