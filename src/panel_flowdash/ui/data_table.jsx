import {useEffect, useMemo, useRef, useState} from "react"
import {
  Autocomplete, Avatar, Box, Checkbox, Chip, Icon, IconButton, InputAdornment, ListItemIcon,
  ListItemText, Menu, MenuItem, Switch, TablePagination, TableSortLabel, TextField, Tooltip,
} from "@mui/material"

const AVATAR_COLORS = ["#00796b", "#5e35b1", "#c2185b", "#ef6c00", "#1565c0", "#6d4c41", "#2e7d32"]
const MIN_FR_WIDTH = 56
const GAP = 12
const PAD_X = 12
const INTERACTIVE = new Set(["switch", "tags", "actions", "button", "link"])
const CHIP_TONES = {
  "": {bgcolor: "rgba(var(--mui-palette-text-primaryChannel) / 0.08)", color: "text.primary"},
  outlined: {bgcolor: "transparent", borderColor: "divider", color: "text.primary"},
  success: {bgcolor: "rgba(var(--mui-palette-success-mainChannel) / 0.14)", color: (theme) => theme.palette.success[theme.palette.mode === "dark" ? "light" : "dark"]},
  error: {bgcolor: "rgba(var(--mui-palette-error-mainChannel) / 0.12)", color: "error.main"},
  warning: {bgcolor: "rgba(var(--mui-palette-warning-mainChannel) / 0.14)", color: (theme) => theme.palette.warning[theme.palette.mode === "dark" ? "light" : "dark"]},
  primary: {bgcolor: "rgba(var(--mui-palette-primary-mainChannel) / 0.12)", color: "primary.main"},
}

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

function cssKey(key) {
  return String(key).replace(/[^A-Za-z0-9]/g, "-").replace(/^-+|-+$/g, "").toLowerCase()
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

function asList(value) {
  if (value === null || value === undefined || value === "") {
    return []
  }
  return Array.isArray(value) ? value : [value]
}

function initials(name) {
  const parts = String(name).replace(/[._@]/g, " ").split(/\s+/).filter(Boolean)
  return parts.slice(0, 2).map((p) => p[0]).join("").toUpperCase() || "?"
}

function avatarColor(name) {
  let sum = 0
  for (const c of String(name)) {
    sum += c.charCodeAt(0)
  }
  return AVATAR_COLORS[sum % AVATAR_COLORS.length]
}

function stripTags(markup) {
  return String(markup).replace(/<[^>]*>/g, " ").replace(/&nbsp;/g, " ").replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#x27;/g, "'")
}

function chipLabel(item) {
  return isObject(item) ? (item.label ?? item.lock ?? item.text ?? "") : String(item)
}

// The text a cell is searched by.
function cellText(column, value) {
  if (value === null || value === undefined) {
    return ""
  }
  const kind = column.kind || "text"
  if (kind === "html") {
    return stripTags(value)
  }
  if (kind === "chip" || kind === "icons") {
    return asList(value).map((item) => (isObject(item) ? (item.label ?? item.lock ?? item.text ?? item.title ?? "") : String(item))).join(" ")
  }
  if (kind === "tags") {
    return [...asList(value.fixed), ...asList(value.value)].join(" ")
  }
  if (kind === "actions" || kind === "switch" || kind === "button") {
    return ""
  }
  if (isObject(value)) {
    return [value.text ?? value.name ?? value.value ?? "", value.secondary ?? "", ...asList(value.badges).map(chipLabel)].join(" ")
  }
  return String(value)
}

// The value a cell is sorted by: a number where there is one, otherwise lower-case text.
function sortValue(column, value) {
  if (value === null || value === undefined) {
    return null
  }
  if (isObject(value) && value.sort !== undefined) {
    return value.sort
  }
  const kind = column.kind || "text"
  if (kind === "switch") {
    return isObject(value) ? Boolean(value.value) : Boolean(value)
  }
  if (kind === "number") {
    const number = isObject(value) ? value.value : value
    return typeof number === "number" ? number : Number(number)
  }
  if (kind === "date") {
    const when = isObject(value) ? value.value : value
    const time = Date.parse(when)
    return Number.isNaN(time) ? null : time
  }
  return cellText(column, value).trim().toLowerCase()
}

function compare(a, b) {
  if (a === b) {
    return 0
  }
  if (a === null || a === "" || (typeof a === "number" && Number.isNaN(a))) {
    return 1
  }
  if (b === null || b === "" || (typeof b === "number" && Number.isNaN(b))) {
    return -1
  }
  if (typeof a === "string" && typeof b === "string") {
    return a.localeCompare(b, undefined, {numeric: true})
  }
  return a < b ? -1 : 1
}

function gridTemplate(columns, selectable) {
  const tracks = columns.map((column) => {
    const width = String(column.width || "1fr")
    if (width.endsWith("fr")) {
      const share = parseFloat(width)
      return `minmax(${Math.round(share * MIN_FR_WIDTH)}px, ${share}fr)`
    }
    return width
  })
  return (selectable ? ["40px", ...tracks] : tracks).join(" ")
}

function minWidth(columns, selectable) {
  let total = 2 * PAD_X + (selectable ? 40 + GAP : 0) + GAP * Math.max(0, columns.length - 1)
  for (const column of columns) {
    const width = String(column.width || "1fr")
    const size = parseFloat(width) || 0
    total += width.endsWith("fr") ? size * MIN_FR_WIDTH : (width.endsWith("px") ? size : 0)
  }
  return Math.round(total)
}

function toneSx(tone) {
  if (tone === "error") {
    return {color: "error.main"}
  }
  if (tone === "warning") {
    return {color: "warning.main"}
  }
  if (tone === "success") {
    return {color: "success.main"}
  }
  if (tone === "primary") {
    return {color: "primary.main"}
  }
  return {color: "text.secondary"}
}

function Chips({items}) {
  return asList(items).map((item, index) => {
    if (isObject(item) && item.lock !== undefined) {
      return (
        <Tooltip key={index} title={item.title || "Set in code"}>
          <Box component="span" className="fd-lock" sx={{display: "inline-flex", alignItems: "center", gap: "3px", fontSize: "0.75rem", color: "text.secondary", whiteSpace: "nowrap", mr: 0.5}}>
            <MIcon sx={{fontSize: 14}}>lock</MIcon>{item.lock}
          </Box>
        </Tooltip>
      )
    }
    if (isObject(item) && item.text !== undefined) {
      return <Box key={index} component="span" sx={{color: "text.secondary", mr: 0.5}}>{item.text}</Box>
    }
    const label = chipLabel(item)
    const tone = isObject(item) ? item.tone || "" : ""
    const chip = (
      <Chip
        key={index}
        label={label}
        size="small"
        variant={tone === "outlined" ? "outlined" : "filled"}
        className={`fd-chip${tone ? ` fd-chip-${tone}` : ""}`}
        sx={{height: 22, fontSize: "0.75rem", letterSpacing: "0.3px", mr: 0.5, my: "1px", maxWidth: "100%", ...(CHIP_TONES[tone] ?? CHIP_TONES[""])}}
      />
    )
    return isObject(item) && item.title ? <Tooltip key={index} title={item.title}>{chip}</Tooltip> : chip
  })
}

function Lines({value, mono, align}) {
  const main = isObject(value) ? (value.text ?? value.value ?? "") : value
  const secondary = isObject(value) ? value.secondary : null
  const style = isObject(value) && value.mono ? "mono" : (isObject(value) && value.code ? "code" : mono)
  const muted = isObject(value) && value.muted
  const badges = isObject(value) ? value.badges : null
  const title = isObject(value) ? value.title : undefined
  const content = (
    <Box sx={{minWidth: 0, flex: "1 1 auto", textAlign: align}}>
      <Box
        component="span"
        className="fd-main"
        sx={{
          display: "block", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
          color: isObject(value) && value.tone ? toneSx(value.tone).color : (muted ? "text.secondary" : "text.primary"),
          ...(style === "mono" || style === "code" ? {fontFamily: '"Roboto Mono", ui-monospace, monospace', fontSize: "0.8125rem"} : {}),
        }}
      >
        {main === null || main === undefined || main === "" ? "-" : String(main)}
        {badges ? <Box component="span" sx={{ml: 1}}><Chips items={badges}/></Box> : null}
      </Box>
      {isObject(value) && value.bar ? (
        <Box className="fd-bar" sx={{height: 4, borderRadius: 2, mt: 0.5, overflow: "hidden", bgcolor: "action.selected"}}>
          <Box sx={{height: "100%", width: `${Math.round(Math.min(1, Math.max(0, value.bar.share || 0)) * 100)}%`, bgcolor: value.bar.tone === "error" ? "error.main" : (value.bar.tone === "warning" ? "warning.main" : "primary.main")}}/>
        </Box>
      ) : null}
      {secondary ? (
        <Box component="span" className="fd-secondary" sx={{display: "block", fontSize: "0.75rem", letterSpacing: "0.4px", color: "text.secondary", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", ...(isObject(value) && value.mono_secondary ? {fontFamily: '"Roboto Mono", ui-monospace, monospace'} : {})}}>
          {secondary}
        </Box>
      ) : null}
    </Box>
  )
  const icon = isObject(value) ? value.icon : null
  const body = icon ? (
    <Box sx={{display: "flex", alignItems: "center", gap: 1.5, minWidth: 0, flex: "1 1 auto", opacity: muted ? 0.6 : 1}}>
      <MIcon sx={{fontSize: 20, color: "primary.main", flex: "0 0 auto"}}>{icon}</MIcon>
      {content}
    </Box>
  ) : content
  return title ? <Tooltip title={title} placement="bottom-start">{body}</Tooltip> : body
}

function ActionMenu({items, label, onAction}) {
  const [anchor, setAnchor] = useState(null)
  if (!items.length) {
    return null
  }
  return (
    <>
      <IconButton
        size="small"
        aria-label={label}
        title={label}
        className="fd-table-menu"
        onClick={(event) => { event.stopPropagation(); setAnchor(event.currentTarget) }}
        sx={{color: "text.secondary"}}
      >
        <MIcon sx={{fontSize: 20}}>more_vert</MIcon>
      </IconButton>
      <Menu
        anchorEl={anchor}
        open={Boolean(anchor)}
        onClose={() => setAnchor(null)}
        onClick={(event) => event.stopPropagation()}
        anchorOrigin={{vertical: "bottom", horizontal: "right"}}
        transformOrigin={{vertical: "top", horizontal: "right"}}
      >
        {items.map((item) => (
          <MenuItem
            key={item.action ?? item.label}
            disabled={Boolean(item.disabled)}
            className={`fd-table-menu-item fd-table-menu-item-${cssKey(item.action ?? item.label)}`}
            onClick={() => { setAnchor(null); onAction(item.action ?? item.label) }}
          >
            {item.icon ? <ListItemIcon><MIcon fontSize="small">{item.icon}</MIcon></ListItemIcon> : null}
            <ListItemText>{item.label}</ListItemText>
          </MenuItem>
        ))}
      </Menu>
    </>
  )
}

function Cell({column, value, row, emit, local, setLocal}) {
  const kind = column.kind || "text"
  const align = column.align || (kind === "number" ? "right" : "left")
  const rowId = row.__key
  if (kind === "text" || kind === "number" || kind === "date") {
    if (kind === "number" && typeof value === "number") {
      value = value.toLocaleString()
    } else if (kind === "date" && typeof value === "string") {
      const time = Date.parse(value)
      value = Number.isNaN(time) ? value : new Date(time).toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"})
    }
    return <Lines value={value} align={align} mono={column.mono ? "mono" : null}/>
  }
  if (kind === "chip") {
    return <Box sx={{display: "flex", flexWrap: "wrap", alignItems: "center", minWidth: 0}}><Chips items={value}/></Box>
  }
  if (kind === "icons") {
    return (
      <Box sx={{display: "flex", gap: "4px", alignItems: "center", justifyContent: align === "right" ? "flex-end" : "flex-start"}}>
        {asList(value).map((item, index) => {
          const spec = isObject(item) ? item : {icon: item}
          return (
            <Tooltip key={index} title={spec.title || ""}>
              <Box component="span" className={`fd-table-icon fd-table-icon-${cssKey(spec.icon)}`} sx={{display: "inline-flex", alignItems: "center", gap: "4px", mr: spec.label !== undefined ? 1 : 0, fontSize: "0.8125rem", whiteSpace: "nowrap", ...(spec.tone ? toneSx(spec.tone) : {color: "text.secondary"}), opacity: spec.off ? 0.3 : 1}}>
                <MIcon sx={{fontSize: 18}}>{spec.icon}</MIcon>
                {spec.label !== undefined ? spec.label : null}
              </Box>
            </Tooltip>
          )
        })}
      </Box>
    )
  }
  if (kind === "person") {
    if (!value) {
      return null
    }
    const spec = isObject(value) ? value : {name: value}
    return (
      <Box sx={{display: "flex", alignItems: "center", gap: 1.5, minWidth: 0}}>
        <Avatar sx={{width: 32, height: 32, fontSize: "0.8125rem", fontWeight: 500, color: "#fff", bgcolor: spec.color || avatarColor(spec.name)}}>
          {spec.initials || initials(spec.name)}
        </Avatar>
        <Lines value={{text: spec.name, secondary: spec.secondary}}/>
      </Box>
    )
  }
  if (kind === "status") {
    const spec = isObject(value) ? value : {text: value}
    const dot = spec.tone === "error" ? "error.main" : (spec.tone === "warning" ? "warning.main" : "success.main")
    return (
      <Tooltip title={spec.title || ""}>
        <Box component="span" className={`fd-status${spec.tone ? ` fd-status-${spec.tone}` : ""}`} sx={{display: "inline-flex", alignItems: "center", gap: "6px", fontSize: "0.875rem"}}>
          <Box component="span" sx={{width: 8, height: 8, borderRadius: "50%", bgcolor: dot, flex: "0 0 auto"}}/>
          {spec.text}
        </Box>
      </Tooltip>
    )
  }
  if (kind === "switch") {
    if (value === null || value === undefined) {
      return null
    }
    const spec = isObject(value) ? value : {value}
    const id = `${rowId}\u0000${column.key}`
    const checked = id in local ? local[id] : Boolean(spec.value)
    return (
      <Tooltip title={spec.title || ""}>
        <span>
          <Switch
            size="small"
            checked={checked}
            disabled={Boolean(spec.disabled)}
            slotProps={{input: {"aria-label": spec.label || column.label || column.key}}}
            onClick={(event) => event.stopPropagation()}
            onChange={(event) => {
              const next = event.target.checked
              setLocal({...local, [id]: next})
              emit({type: "edit", row: rowId, key: column.key, value: next})
            }}
          />
        </span>
      </Tooltip>
    )
  }
  if (kind === "tags") {
    const spec = isObject(value) ? value : {value: asList(value)}
    const id = `${rowId}\u0000${column.key}`
    const chosen = id in local ? local[id] : asList(spec.value)
    return (
      <Box sx={{minWidth: 0, width: "100%"}} onClick={(event) => event.stopPropagation()}>
        {asList(spec.fixed).length ? <Box sx={{mb: 0.5}}><Chips items={spec.fixed}/></Box> : null}
        <Autocomplete
          multiple
          freeSolo
          size="small"
          disableClearable
          options={asList(spec.options)}
          value={chosen}
          disabled={Boolean(spec.disabled)}
          onChange={(_event, next) => {
            setLocal({...local, [id]: next})
            emit({type: "edit", row: rowId, key: column.key, value: next})
          }}
          renderTags={(tags, getTagProps) => tags.map((tag, index) => {
            const {key, ...props} = getTagProps({index})
            return <Chip key={key} label={tag} size="small" {...props} sx={{height: 22, fontSize: "0.75rem"}}/>
          })}
          renderInput={(params) => (
            <TextField {...params} variant="standard" placeholder={chosen.length ? "" : (spec.placeholder || "Add")}/>
          )}
        />
      </Box>
    )
  }
  if (kind === "button") {
    if (!value) {
      return null
    }
    const spec = isObject(value) ? value : {icon: value}
    return (
      <Tooltip title={spec.title || ""}>
        <span>
          <IconButton
            size="small"
            aria-label={spec.title || spec.action || spec.icon}
            disabled={Boolean(spec.disabled)}
            color={spec.color || "default"}
            className={`fd-table-button fd-table-button-${cssKey(spec.action ?? spec.icon)}`}
            onClick={(event) => { event.stopPropagation(); emit({type: "action", row: rowId, action: spec.action ?? spec.icon}) }}
          >
            <MIcon sx={{fontSize: 20}}>{spec.icon}</MIcon>
          </IconButton>
        </span>
      </Tooltip>
    )
  }
  if (kind === "link") {
    const spec = isObject(value) ? value : {text: value}
    return (
      <Box
        component="button"
        type="button"
        className="fd-table-link"
        title={spec.title}
        onClick={(event) => { event.stopPropagation(); emit({type: "action", row: rowId, action: spec.action ?? column.key}) }}
        sx={{all: "unset", cursor: "pointer", minWidth: 0, display: "block", width: "100%", borderRadius: 1, "&:hover .fd-main": {textDecoration: "underline"}, "&:focus-visible": {outline: "2px solid", outlineColor: "primary.main"}}}
      >
        <Lines value={{...spec, title: undefined}} mono={column.mono ? "mono" : null}/>
      </Box>
    )
  }
  if (kind === "actions") {
    return <ActionMenu items={asList(value)} label={`More actions for ${row.__label}`} onAction={(action) => emit({type: "action", row: rowId, action})}/>
  }
  return <Lines value={value}/>
}

export function render({model}) {
  const [rows] = model.useState("rows")
  const [allColumns] = model.useState("columns")
  const [rowKey] = model.useState("row_key")
  const [labelKey] = model.useState("label_key")
  const [search, setSearch] = model.useState("search")
  const [searchable] = model.useState("searchable")
  const [placeholder] = model.useState("search_placeholder")
  const [sort, setSort] = model.useState("sort")
  const [page, setPage] = model.useState("page")
  const [pageSize] = model.useState("page_size")
  const [selectable] = model.useState("selectable")
  const [selection, setSelection] = model.useState("selection")
  const [clickable] = model.useState("clickable")
  const [empty] = model.useState("empty")
  const [rowClass] = model.useState("row_class")
  const [outlined] = model.useState("outlined")
  const [query, setQuery] = useState(search)
  const root = useRef(null)
  const [width, setWidth] = useState(null)
  const [local, setLocal] = useState({})

  const emit = (msg) => model.send_msg(msg)

  useEffect(() => {
    if (!root.current || typeof ResizeObserver === "undefined") {
      return undefined
    }
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(root.current)
    return () => observer.disconnect()
  }, [])

  const columns = useMemo(() => allColumns.filter(
    (c) => !c.hide_below || width === null || width >= c.hide_below
  ), [allColumns, width])

  useEffect(() => setQuery(search), [search])
  // A fresh set of rows from Python replaces what was toggled here, and so
  // does a reset, which Python sends when it refuses an edit and the rows
  // stay the same.
  useEffect(() => setLocal({}), [rows])
  useEffect(() => {
    const onMsg = (msg) => {
      if (msg && msg.type === "reset") {
        setLocal({})
      }
    }
    model.on("msg:custom", onMsg)
    return () => model.off("msg:custom", onMsg)
  }, [])

  const keyed = useMemo(() => rows.map((row, index) => ({
    ...row,
    __key: String(row[rowKey] ?? index),
    __label: String(row[labelKey] ?? row[rowKey] ?? index),
  })), [rows, rowKey, labelKey])

  const searchIndex = useMemo(() => {
    const searched = allColumns.filter((c) => c.searchable !== false)
    return keyed.map((row) => [...searched.map((c) => cellText(c, row[c.key])), row._search ?? ""].join("\u0001").toLowerCase())
  }, [keyed, allColumns])

  const visible = useMemo(() => {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
    let kept = keyed.map((row, index) => ({row, index}))
    if (terms.length) {
      kept = kept.filter(({index}) => terms.every((term) => searchIndex[index].includes(term)))
    }
    if (sort && sort.length === 2) {
      const column = columns.find((c) => c.key === sort[0])
      if (column) {
        const sign = sort[1] === "desc" ? -1 : 1
        const values = new Map(kept.map(({row, index}) => [index, sortValue(column, row[column.key])]))
        kept = [...kept].sort((a, b) => {
          const va = values.get(a.index)
          const vb = values.get(b.index)
          const blankA = va === null || va === ""
          const blankB = vb === null || vb === ""
          if (blankA || blankB) {
            return blankA === blankB ? a.index - b.index : (blankA ? 1 : -1)
          }
          return sign * compare(va, vb) || a.index - b.index
        })
      }
    }
    return kept.map(({row}) => row)
  }, [keyed, searchIndex, query, sort, columns])

  // Rows the search hides drop out of the selection, so an action on the
  // selection never reaches a row that can't be seen.
  useEffect(() => {
    if (!query.trim() || !selection.length) {
      return
    }
    const kept = new Set(visible.map((row) => row.__key))
    const next = selection.filter((key) => kept.has(String(key)))
    if (next.length !== selection.length) {
      setSelection(next)
    }
  }, [visible])

  const paged = Boolean(pageSize)
  const pages = paged ? Math.max(1, Math.ceil(visible.length / pageSize)) : 1
  const current = Math.min(page, pages - 1)
  const shown = paged ? visible.slice(current * pageSize, (current + 1) * pageSize) : visible
  const chosen = new Set(selection.map(String))
  const shownKeys = shown.map((row) => row.__key)
  const allShown = shownKeys.length > 0 && shownKeys.every((key) => chosen.has(key))
  const someShown = shownKeys.some((key) => chosen.has(key))

  useEffect(() => {
    if (current !== page) {
      setPage(current)
    }
  }, [current, page])

  const template = gridTemplate(columns, selectable)
  const rowSx = {
    display: "grid",
    gridTemplateColumns: template,
    columnGap: `${GAP}px`,
    alignItems: "center",
    px: `${PAD_X}px`,
    borderBottom: "1px solid",
    borderColor: "divider",
    minWidth: `${minWidth(columns, selectable)}px`,
    boxSizing: "border-box",
  }

  const toggleSort = (key) => {
    if (sort && sort[0] === key) {
      setSort(sort[1] === "asc" ? [key, "desc"] : [])
    } else {
      setSort([key, "asc"])
    }
  }

  const toggleRow = (key, on) => {
    const next = new Set(chosen)
    if (on) {
      next.add(key)
    } else {
      next.delete(key)
    }
    setSelection([...next])
  }

  const togglePage = (on) => {
    const next = new Set(chosen)
    for (const key of shownKeys) {
      if (on) {
        next.add(key)
      } else {
        next.delete(key)
      }
    }
    setSelection([...next])
  }

  const onQuery = (value) => {
    setQuery(value)
    setSearch(value)
    if (page !== 0) {
      setPage(0)
    }
  }

  return (
    <Box ref={root} role="table" className="fd-data-table" sx={{width: "100%", boxSizing: "border-box", ...(outlined ? {border: "1px solid", borderColor: "divider", borderRadius: 1, overflow: "hidden"} : {}), fontSize: "0.875rem", lineHeight: 1.43, letterSpacing: "0.15px", color: "text.primary"}}>
      {searchable ? (
        <Box className="fd-table-search" sx={{px: `${PAD_X}px`, py: 1, borderBottom: "1px solid", borderColor: "divider"}}>
          <TextField
            size="small"
            value={query}
            placeholder={placeholder}
            onChange={(event) => onQuery(event.target.value)}
            sx={{width: "100%", maxWidth: 320}}
            slotProps={{htmlInput: {"aria-label": placeholder}, input: {
              startAdornment: <InputAdornment position="start"><MIcon fontSize="small">search</MIcon></InputAdornment>,
              endAdornment: query ? (
                <InputAdornment position="end">
                  <IconButton size="small" aria-label="Clear search" onClick={() => onQuery("")}><MIcon fontSize="small">close</MIcon></IconButton>
                </InputAdornment>
              ) : null,
            }}}
          />
        </Box>
      ) : null}
      {model.get_child("toolbar")}
      <Box role="rowgroup" className="fd-table-body" sx={{overflowX: "auto", overflowY: "hidden"}}>
        <Box role="row" className="fd-table-header" sx={{...rowSx, py: selectable ? "4px" : "14px", fontWeight: 500}}>
          {selectable ? (
            <Checkbox
              size="small"
              checked={allShown}
              indeterminate={someShown && !allShown}
              disabled={!shownKeys.length}
              slotProps={{input: {"aria-label": "Select the rows on this page"}}}
              onChange={(event) => togglePage(event.target.checked)}
              sx={{p: "6px"}}
            />
          ) : null}
          {columns.map((column) => {
            const align = column.align || ((column.kind || "text") === "number" ? "right" : "left")
            const sortable = column.sortable ?? !INTERACTIVE.has(column.kind || "text")
            const active = sort && sort[0] === column.key
            return (
              <Box key={column.key} role="columnheader" aria-sort={sortable && column.label ? (active ? (sort[1] === "desc" ? "descending" : "ascending") : "none") : undefined} className={`fd-table-head fd-table-head-${cssKey(column.key)}`} sx={{minWidth: 0, display: "flex", alignItems: "center", justifyContent: align === "right" ? "flex-end" : (align === "center" ? "center" : "flex-start"), whiteSpace: "nowrap", overflow: "hidden", minHeight: 24}}>
                {sortable && column.label ? (
                  <TableSortLabel
                    active={Boolean(active)}
                    direction={active ? sort[1] : "asc"}
                    onClick={() => toggleSort(column.key)}
                    sx={{flexDirection: align === "right" ? "row-reverse" : "row"}}
                  >
                    {column.label}
                  </TableSortLabel>
                ) : column.label}
              </Box>
            )
          })}
        </Box>
        {shown.length ? shown.map((row) => (
          <Box
            role="row"
            key={row.__key}
            className={`${rowClass} ${rowClass}-${cssKey(row.__key)}${chosen.has(row.__key) ? " fd-selected" : ""}`}
            onClick={clickable ? () => emit({type: "click", row: row.__key}) : undefined}
            sx={{
              ...rowSx,
              py: "10px",
              ...(chosen.has(row.__key) ? {bgcolor: "action.selected"} : {}),
              ...(clickable ? {cursor: "pointer", "&:hover": {bgcolor: "action.hover"}} : {}),
            }}
          >
            {selectable ? (
              <Checkbox
                size="small"
                checked={chosen.has(row.__key)}
                slotProps={{input: {"aria-label": `Select ${row.__label}`}}}
                onClick={(event) => event.stopPropagation()}
                onChange={(event) => toggleRow(row.__key, event.target.checked)}
                sx={{p: "6px", my: "-6px"}}
              />
            ) : null}
            {columns.map((column) => (
              <Box key={column.key} role="cell" className={`fd-cell fd-cell-${cssKey(column.key)}`} sx={{minWidth: 0, display: "flex", alignItems: "center", justifyContent: (column.align || ((column.kind || "text") === "number" ? "right" : "left")) === "right" ? "flex-end" : ((column.align === "center") ? "center" : "flex-start")}}>
                <Cell column={column} value={row[column.key]} row={row} emit={emit} local={local} setLocal={setLocal}/>
              </Box>
            ))}
          </Box>
        )) : (
          <Box className="fd-table-empty" sx={{px: `${PAD_X}px`, py: "14px", color: "text.secondary"}}>
            {query.trim() && keyed.length ? `Nothing matches "${query.trim()}".` : empty}
          </Box>
        )}
      </Box>
      {paged && visible.length > pageSize ? (
        <TablePagination
          component="div"
          className="fd-table-pager"
          count={visible.length}
          page={current}
          rowsPerPage={pageSize}
          rowsPerPageOptions={[]}
          onPageChange={(_event, next) => setPage(next)}
          sx={{borderBottom: "1px solid", borderColor: "divider"}}
        />
      ) : null}
      {model.get_child("footer")}
    </Box>
  )
}
