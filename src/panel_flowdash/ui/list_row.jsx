import {ListRowView} from "./material_parts"

export function render({model}) {
  const row = {}
  for (const key of ["title", "icon", "initial", "avatar", "color", "meta", "description", "detail", "actions", "label", "muted", "wrap", "meta_wrap"]) {
    [row[key]] = model.useState(key)
  }
  const [clickable] = model.useState("clickable")
  const [size] = model.useState("size")
  const [density] = model.useState("density")
  const [inset] = model.useState("inset")
  return (
    <ListRowView
      row={row}
      size={size}
      density={density}
      inset={inset}
      lead={false}
      onClick={clickable ? () => model.send_msg({type: "click"}) : undefined}
      onAction={(name) => model.send_msg({type: "action", name})}
    />
  )
}
