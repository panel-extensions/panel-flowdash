import {Box, ListRowView} from "./material_parts"

// Each row on an outlined card of the page's card surface, raised on hover.
const CARD = {
  display: "block", minWidth: 0, overflow: "hidden", border: 1, borderColor: "divider", borderRadius: "4px",
  bgcolor: "var(--fd-surface-card, var(--mui-palette-background-paper))", transition: "box-shadow 0.15s",
  "&:hover": {boxShadow: "0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14)"},
}

export function render({model}) {
  const [items] = model.useState("items")
  const [frame] = model.useState("frame")
  const [dividers] = model.useState("dividers")
  const [size] = model.useState("size")
  const [density] = model.useState("density")
  const [inset] = model.useState("inset")
  const outlined = frame === "outlined"
  const cards = frame === "cards"
  // Rows without an icon keep its room when others have one, so their text lines up.
  const leads = items.filter((row) => row.icon || row.initial)
  const lead = leads.length ? (leads.some((row) => (row.avatar ?? "none") !== "none") ? "tile" : "icon") : false
  if (!items.length) {
    return null
  }
  return (
    <Box
      component="ul"
      className={`fd-list-group fd-list-group-${frame}`}
      sx={{
        listStyle: "none", m: 0, p: 0, width: "100%", boxSizing: "border-box",
        ...(outlined ? {border: 1, borderColor: "divider", borderRadius: "4px", overflow: "hidden"} : {}),
        ...(cards ? {display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 2, alignItems: "start"} : {}),
      }}
    >
      {items.map((row, index) => (
        <Box
          component="li"
          key={row.name}
          sx={cards ? CARD : {display: "block", ...(dividers && index > 0 ? {borderTop: 1, borderColor: "divider"} : {})}}
        >
          <ListRowView
            row={row}
            size={size}
            density={density}
            inset={inset ?? (outlined || cards)}
            lead={lead}
            onClick={row.clickable ? () => model.send_msg({type: "click", row: row.name}) : undefined}
            onAction={(name) => model.send_msg({type: "action", row: row.name, name})}
          />
        </Box>
      ))}
    </Box>
  )
}
