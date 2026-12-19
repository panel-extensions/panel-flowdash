export function render({ el, model }) {
  el.append(model.get_child("control"))
  // ChatArea handles Enter on the entire input, including its footer.
  el.addEventListener("keydown", event => {
    if (event.key === "Enter") event.stopPropagation()
  })
}
