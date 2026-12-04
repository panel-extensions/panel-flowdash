export function render({ el, model }) {
  el.append(model.get_child("object"))
  const enter = () => { model.hovered = true }
  const leave = () => { model.hovered = false }
  el.addEventListener("pointerenter", enter)
  el.addEventListener("pointerleave", leave)
  el.addEventListener("focusin", enter)
  el.addEventListener("focusout", leave)
}
