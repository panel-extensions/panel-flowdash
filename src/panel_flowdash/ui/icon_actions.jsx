import {useRef} from "react"
import {Box, IconActionsView, useWidth} from "./material_parts"

export function render({model}) {
  const [actions] = model.useState("actions")
  const [size] = model.useState("size")
  const [touch] = model.useState("touch")
  const [overflowBelow] = model.useState("overflow_below")
  const [menuLabel] = model.useState("menu_label")
  const ref = useRef(null)
  const width = useWidth(ref)
  const folded = Boolean(overflowBelow) && width != null && width < overflowBelow
  return (
    <Box ref={ref} sx={{display: "flex", justifyContent: "flex-end", width: "100%", minWidth: 0}}>
      <IconActionsView
        actions={actions}
        size={size}
        touch={touch}
        folded={folded}
        menuLabel={menuLabel}
        onAction={(name) => model.send_msg({type: "action", name})}
      />
    </Box>
  )
}
