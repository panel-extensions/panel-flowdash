import {MetaLineView} from "./material_parts"

export function render({model}) {
  const [items] = model.useState("items")
  const [tone] = model.useState("tone")
  const [wrap] = model.useState("wrap")
  const [size] = model.useState("size")
  return <MetaLineView items={items} tone={tone} wrap={wrap} size={size} />
}
